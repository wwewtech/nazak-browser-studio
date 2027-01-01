"""
CDP Stealth Injector — audit fix P0-1 (plan Stage 1).

Branded Google Chrome 137+ ignores ``--load-extension``, so the generated
stealth extension (and its proxy-auth service worker) never loads. This module
applies the same protection directly over the Chrome DevTools Protocol after
profile launch, which works on any Chrome/Chromium build:

- ``Page.addScriptToEvaluateOnNewDocument`` + generated ``stealth.js`` source
  (all page-world shields: webdriver cloaking, canvas/audio noise, media/battery
  spoof, WebGPU, WebRTC sanitizer, screen/hardware overrides, ...);
- ``Emulation.setTimezoneOverride`` — real JS timezone spoof (the
  ``--time-zone-for-testing`` flag was proven dead in the audit);
- ``Emulation.setUserAgentOverride`` with ``userAgentMetadata`` rebuilt from the
  *actual* running Chrome version — kills the UA/Client-Hints mismatch
  (UA said 133 while brands said 153);
- ``Fetch.authRequired`` — answers proxy 407 challenges with profile
  credentials (replacement for the never-loading ``onAuthRequired`` worker);
- ``Runtime.addBinding`` channel for future synchronizer event forwarding.

The injector lives in a daemon thread with its own event loop so it can start
from any context (FastAPI loop, Qt worker thread, CLI).
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

try:
    import websockets
except ImportError:  # pragma: no cover - dependency guard
    websockets = None  # type: ignore[assignment]

CHROME_VERSION_RE = re.compile(r"Chrome/\d+(?:\.\d+)*")

# A-138 (live, plain-Chrome control): Chromium does NOT pick the GREASE brand,
# its version, or the brand order at random.  `GetGreasedUserAgentBrandVersion`
# and `ShuffleBrandList` in components/embedder_support/user_agent_utils.cc
# derive all three deterministically from the MAJOR version (the seed):
#   brand   = "Not" + chars[seed % 11] + "A" + chars[(seed + 1) % 11] + "Brand"
#   version = ["8", "99", "24"][seed % 3]
#   order   = six fixed permutations[seed % 6], written back inverted
#             (`shuffled[order[i]] = items[i]`) over [grease, Chromium, brand]
# Measured live: Chrome 158 -> Chromium/158, Not.A/Brand/24, Google Chrome/158;
# Chrome 159 -> Google Chrome/159, Not/A)Brand/8, Chromium/159.  Both match the
# formula exactly.  The old code hardcoded the 158 shape and generated the
# grease brand/version randomly, so on Chrome 159 it emitted a brand list and
# order no real Chrome produces.
_GREASE_CHARS = (" ", "(", ":", "-", ".", "/", ")", ";", "=", "?", "_")
_GREASE_VERSIONS = ("8", "99", "24")
_GREASE_ORDERS = (
    (0, 1, 2),
    (0, 2, 1),
    (1, 0, 2),
    (1, 2, 0),
    (2, 0, 1),
    (2, 1, 0),
)


def greased_brand_version(major: int) -> tuple[str, str]:
    """Return Chromium's deterministic GREASE ``(brand, version)`` for a major."""
    seed = int(major)
    brand = (
        "Not"
        + _GREASE_CHARS[seed % len(_GREASE_CHARS)]
        + "A"
        + _GREASE_CHARS[(seed + 1) % len(_GREASE_CHARS)]
        + "Brand"
    )
    return brand, _GREASE_VERSIONS[seed % len(_GREASE_VERSIONS)]


def stock_client_hints_brands(
    version: str, product: str = "Google Chrome", grease: tuple[str, str] | None = None
) -> list[dict[str, str]]:
    """Return the brand list stock Chrome emits for ``version``'s major.

    A-138: brand, version AND order derive deterministically from the major
    (`GetGreasedUserAgentBrandVersion` / `ShuffleBrandList` in Chromium's
    components/embedder_support/user_agent_utils.cc). ``grease`` is an escape
    hatch for callers that deliberately pin a pair; the profile path does NOT
    use it — a stale pair from an older major is a non-native shape.
    """
    major_str = str(version or "").split(".")[0]
    major = int(major_str) if major_str.isdigit() else 0
    grease_name, grease_version = greased_brand_version(major)
    if grease is not None:
        grease_name, grease_version = grease
    items = [
        {"brand": grease_name, "version": grease_version},
        {"brand": "Chromium", "version": str(major)},
        {"brand": product, "version": str(major)},
    ]
    order = _GREASE_ORDERS[major % len(_GREASE_ORDERS)]
    out: list[dict[str, str] | None] = [None, None, None]
    for i, pos in enumerate(order):
        out[pos] = items[i]
    return [item for item in out if item is not None]


# Audit R3-round2 (security + stealth):
#  * the binding name used to be "__nazak_sync_event" — any page saw a function
#    whose name identifies the product in a single if. The name is now neutral.
#  * Runtime.addBinding is installed for EVERY attached session, so third-party
#    iframes could send gestures as well: the event is now accepted only from the
#    main-world context of the top-level page's main frame (see
#    _binding_event_allowed) and only with an active arming check.
#  * the payload is bounded in size and rate (anti-flood: handling is
#    moved into a task so it does not block the CDP read loop).
# Anti-detect (audit F-05): a STATIC binding name is a dictionary-lookup
# tell for every profile of the product. The name is now randomized per
# injector instance (marker + per-run token), indistinguishable from the
# runtime-generated names Chromium itself installs.
# Hunt A-40: the constant is kept only for backward-compatible imports in
# tests/legacy code — it is no longer a PREFIX of any generated name and
# must never be matched with startsWith() by new code (a greppable,
# farm-wide constant was the rebrowser cdpBindingGlobals tell).
SYNC_BINDING_NAME = "__nse_ev"
MAX_BINDING_PAYLOAD_BYTES = 4096
BINDING_RATE_LIMIT_PER_SEC = 60.0
BINDING_RATE_BURST = 120.0

_SYNC_BINDING_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789"


def random_sync_binding_name() -> str:
    """A per-run binding name with NO structure to fingerprint.

    Hunt A-40 (the rebrowser cdpBindingGlobals class): Runtime.addBinding
    inevitably creates an unnamed native-looking function on window — their
    detector catches that per se (a hint, rating 0.5) — but the OLD name
    carried a unique, greppable pattern (`__nse_ev_<rand>`: a fingerprint
    dictionary matches it with `startsWith('__nse')`, and every profile in
    the farm shared the same prefix). The name is now PURE random
    alphanumeric — impossible to attribute to a tool by pattern, unique
    per profile (16 chars of the base36 alphabet, ~8e24 combos).
    """
    suffix = "".join(random.choice(_SYNC_BINDING_ALPHABET) for _ in range(16))
    return suffix


def legacy_sync_binding_name() -> str:
    """Fallback name for handles with no injector (A-40: also unstructured)."""
    return "".join(random.choice(_SYNC_BINDING_ALPHABET) for _ in range(16))


class _TokenBucket:
    """Simple rate limiter (pure, testable)."""

    def __init__(self, rate_per_sec: float, burst: float) -> None:
        self.rate = max(0.0, float(rate_per_sec))
        self.capacity = max(1.0, float(burst))
        self.tokens = self.capacity
        self.updated = time.monotonic()

    def allow(self, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        self.tokens = min(self.capacity, self.tokens + max(0.0, now - self.updated) * self.rate)
        self.updated = now
        if self.tokens < 1.0:
            return False
        self.tokens -= 1.0
        return True


def build_runtime_user_agent(user_agent: str, chrome_version: str) -> str:
    """Replace the (stale) Chrome version inside a UA template with the real one.

    ``build_chrome_args`` still passes ``--user-agent`` with the profile's
    stored value; this CDP override wins at runtime and must agree with
    ``navigator.userAgentData`` brands derived from the same version.
    """
    if not chrome_version:
        return user_agent
    return CHROME_VERSION_RE.sub(f"Chrome/{chrome_version}", user_agent)


def build_user_agent_metadata(fp: Any, chrome_version: str) -> dict[str, Any]:
    """Build CDP ``UserAgentMetadata`` consistent with the runtime UA string.

    A-71 (live-measured against stock Chrome 158): real Chrome reports
    brands ordered Chromium → grease → Google Chrome, the grease brand is
    ``Not.A/Brand`` version ``24`` (``24.0.0.0`` in fullVersionList), NOT
    the old hardcoded ``Not(A:Brand`` ``99`` pinned last. A profile may
    carry its own grease entry in ``fp.brands`` — that wins verbatim;
    otherwise the stock shape for this major is synthesised so both the
    CDP surface and the JS shield (which reads the same builder via
    ``_fingerprint_with_runtime_chrome_version``) agree by construction.
    """
    major = chrome_version.split(".")[0] if chrome_version else "0"
    platform_str = "Windows"
    pf = str(getattr(fp, "platform", "Win32")).lower()
    if pf.startswith("mac"):
        platform_str = "macOS"
    elif "linux" in pf:
        platform_str = "Linux"
    full = chrome_version or major
    # A-138 (live + Chromium source): the stock GREASE brand, its version and
    # the brand ORDER all derive from the RUNTIME major version. Earlier the
    # shield honoured a profile-authored grease entry verbatim and combined it
    # with the new major's order — measured output on Chrome 158 with a
    # 142-major profile was `Chromium/158, Not?A?Brand/99, Google Chrome/158`,
    # a shape real Chrome never emits (it reports `Not.A/Brand` "24" for 158).
    # So when the runtime version is known, the stock list is authoritative;
    # the profile's brands are used only when no version could be read.
    if chrome_version:
        brands = stock_client_hints_brands(chrome_version)
    else:
        profile_brands = [
            {"brand": str(b.get("brand", "")), "version": str(b.get("version", ""))}
            for b in (getattr(fp, "brands", []) or [])
            if isinstance(b, dict) and b.get("brand")
        ]
        brands = profile_brands or stock_client_hints_brands(f"{major}.0.0.0")
    grease_name = next(b["brand"] for b in brands if b["brand"] not in ("Google Chrome", "Chromium"))
    grease_ver = next(b["version"] for b in brands if b["brand"] == grease_name)
    grease_full = grease_ver if grease_ver.count(".") >= 3 else f"{grease_ver}.0.0.0"
    full_list = [
        {
            "brand": b["brand"],
            "version": (grease_full if b["brand"] == grease_name else full),
        }
        for b in brands
    ]
    return {
        "brands": brands,
        "fullVersionList": full_list,
        "platform": platform_str,
        "platformVersion": str(getattr(fp, "platform_version", "19.0.0") or "19.0.0"),
        "architecture": str(getattr(fp, "architecture", "x86")),
        "model": str(getattr(fp, "model", "")),
        "mobile": bool(getattr(fp, "mobile", False)),
        "bitness": str(getattr(fp, "bitness", "64")),
        "uaFullVersion": chrome_version or major,
        "fullVersion": chrome_version or major,
    }


def build_accept_language_header(languages: list[str] | None) -> str:
    """Build the Accept-Language header the way Chrome itself does.

    Hunt A-38: the injector fed only the FIRST locale (e.g. ``fr-FR``) into
    ``Emulation.setUserAgentOverride.acceptLanguage`` — a header a real
    Chrome never produces (measured: the native browser sends the FULL
    list with q-weights, ``fr-FR,fr;q=0.9,en;q=0.8``). A page comparing the
    HTTP header with ``navigator.languages`` saw one tag against three —
    the header/JS coherence break the apify fingerprint-suite community
    pinned as a headless signal (PR #542 / issue #178).

    The tags are passed CLEAN (no ``q=``): Chrome adds the weights itself,
    and a pre-weighted tag gets a doubled ``;q=0.9;q=0.9`` suffix
    (measured).
    """
    if not languages:
        return "en-US,en"
    clean = [lang.split(";")[0].strip() for lang in languages if lang.strip()]
    return ",".join(clean) if clean else "en-US,en"


def pick_auth_challenge_response(source: str | None, username: str | None, password: str | None) -> dict[str, str]:
    """Decide the ``Fetch.authRequired`` answer (pure, unit-testable).

    Only proxy challenges with stored credentials receive ``ProvideCredentials``;
    everything else is cancelled so Chrome never shows a blocking native dialog.
    """
    if source == "Proxy" and username and password:
        return {"response": "ProvideCredentials", "username": username, "password": password}
    return {"response": "CancelAuth"}


def _devtools_active_ws(user_data_dir: Path, timeout_sec: float = 6.0) -> str | None:
    """Read ``ws://`` debugger URL from Chromium's DevToolsActivePort file."""
    port_file = user_data_dir / "DevToolsActivePort"
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        try:
            if port_file.exists():
                lines = [ln.strip() for ln in port_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
                if len(lines) >= 2:
                    return f"ws://127.0.0.1:{lines[0]}{lines[1]}"
        except OSError:
            pass
        time.sleep(0.15)
    return None


def _json_version_ws(port: int, timeout_sec: float = 5.0) -> str | None:
    """Resolve ``webSocketDebuggerUrl`` from ``/json/version``."""
    deadline = time.time() + timeout_sec
    url = f"http://127.0.0.1:{port}/json/version"
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.5) as resp:  # nosec B310 - loopback CDP endpoint
                data = json.loads(resp.read().decode("utf-8"))
                ws = data.get("webSocketDebuggerUrl")
                if ws:
                    return ws
        except Exception:
            pass
        time.sleep(0.2)
    return None


def read_chrome_version_from_ws_info(ws_url: str | None, timeout_sec: float = 3.0) -> str | None:
    """Best-effort real Chrome version ('153.0.8010.53') from /json/version."""
    if not ws_url:
        return None
    try:
        port = ws_url.split("/")[2].split(":")[1]
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=timeout_sec) as resp:  # nosec B310
            browser = json.loads(resp.read().decode("utf-8")).get("Browser", "")
        m = re.search(r"(\d+(?:\.\d+)+)", browser)
        return m.group(1) if m else None
    except Exception:
        return None


def _hide_binding_js(name: str) -> str:
    """Return the JS expression that re-wraps the CDP binding global.

    Kept as a pure string builder (and NOT inlined into ``StealthInjector
    ._hide_binding``) so that the emitted source can be asserted in unit
    tests and executed verbatim by the live CDP probes — the hunt is full
    of escaping traps (see the docstring of ``StealthInjector._hide_binding``):

    * an f-string head ``{{`` emits ONE ``{`` while a plain-string tail keeps
      ``}}`` LITERAL (i.e. two closing braces) — mixing the two silently
      produces a ``SyntaxError`` in the page, which ``Runtime.evaluate``
      only reports as an ``exceptionDetails``;
    * ``const repl = function(){}`` and ``{value: function(){}}`` both make
      V8 INFER ``fn.name`` — the replacement must be an anonymous function
      expression passed DIRECTLY as the ``value`` argument.

    Returns one of ``'hidden'``, ``'already'``, ``'not-data'``,
    ``'not-function'``, ``'not-configurable'``, ``'err'``.
    """
    # NOTE (name-inference trap, measured in Chrome 156): V8 runs NamedEvaluation
    # on an object-literal property whose value is an anonymous
    # FunctionExpression, so ``{ value: function () {} }`` already yields
    # ``fn.name === 'value'`` (measured). Wrapping the function in parentheses
    # does NOT help either — the parenthesized form still yields 'value'.
    # The comma operator ``(0, function () {})`` is NOT an
    # AssignmentExpression target of NamedEvaluation, so ``fn.name`` stays ''.
    # The wrapper is therefore written through the comma operator below.
    ident = json.dumps(name)
    return (
        f"(() => {{ try {{ const d = Object.getOwnPropertyDescriptor(window, {ident});"
        " if (!d || !('value' in d)) return 'not-data';"
        " if (typeof d.value !== 'function') return 'not-function';"
        " if (!d.configurable) return 'not-configurable';"
        # Idempotency: an already-wrapped binding is a user closure whose body
        # is not [native code] — wrapping it again is pointless AND would
        # deepen the call chain on every injection round.
        " const s = Function.prototype.toString.call(d.value);"
        r" if (!/\{\s*\[native code\]\s*\}\s*$/.test(s)) return 'already';"
        f" const orig = d.value;"
        f" Object.defineProperty(window, {ident}, {{ value: (0, function () {{"
        " return orig.apply(this, arguments); }), writable: true,"
        " configurable: true, enumerable: false });"
        f" const repl = window[{ident}];"
        " Object.getOwnPropertySymbols(orig).forEach((key) => {"
        " const state = orig[key]; if (state && state.binding === orig) {"
        " state.binding = repl; Object.defineProperty(repl, key, {value: state, configurable: true});"
        " delete orig[key]; } }); return 'hidden';"
        " } catch (e) { return 'err'; } })()"
    )


@dataclass
class InjectorOptions:
    ws_endpoint: str
    user_agent: str
    user_agent_metadata: dict[str, Any]
    timezone: str
    accept_language: str
    proxy_username: str | None = None
    proxy_password: str | None = None
    stealth_source: str = ""
    # A-56/A-57: browser-owned fingerprint state. ``Emulation.
    # setDeviceMetricsOverride`` with width=0/height=0 sets ONLY the physical
    # screen size + DPR (viewport untouched); ``setLocaleOverride`` sets the
    # browser locale. Zero values disable the respective override.
    locale: str = ""
    screen_width: int = 0
    screen_height: int = 0
    device_pixel_ratio: float = 0.0
    mobile: bool = False
    # Audit fix P0-2: owner profile + gesture sink for the synchronizer.
    # Anti-detect (F-05): the window binding name is randomized per profile
    # (see random_sync_binding_name); a static name was a dictionary-lookup
    # tell shared by every profile of the product.
    profile_id: str = ""
    event_sink: Callable[[str, dict[str, Any]], None] | None = None
    binding_name: str = ""


class StealthInjector:
    """Persistent CDP session applying stealth to every page/frameset."""

    def __init__(self, opts: InjectorOptions):
        self.opts = opts
        # Anti-detect (F-05): randomized per-run binding name (falls back to
        # the legacy constant when the caller did not supply one). Since hunt
        # S-02 the caller ALWAYS supplies one (generated eagerly on the handle
        # in start_stealth_injector), so the name never changes after launch.
        self._binding_name = opts.binding_name or random_sync_binding_name()
        self._event_sink_provider: Callable[[], Callable[[str, dict[str, Any]], None] | None] | None = None
        self.sync_client_source = ""
        self.applied = False
        self.sessions_applied = 0
        self.last_error: str | None = None
        self.auth_challenges = 0
        self.auth_errors = 0
        self.requests_paused = 0
        self.requests_continued = 0
        self.binding_events_accepted = 0
        self.binding_events_rejected = 0
        self.binding_events_throttled = 0
        self.immediate_inject_skipped = 0
        # Hunt A-13: how many worker scopes the shield reached.
        self.worker_sessions_applied = 0
        # Hunt A-15: how many CDP bindings were hidden from Object.keys.
        self.binding_hidden = 0
        # Hunt A-31: how many navigated documents the shield was re-injected into.
        self.reinjections_applied = 0
        self._ws: Any = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._next_id = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._stop_event: asyncio.Event | None = None
        # --- receiving sync gestures (audit R3-round2) -------------------
        # sessionId -> whether the target is a top-level page.  Target ids let
        # us reject duplicate delivery when Chrome exposes the same page via
        # both auto-attach and an explicit attach (A-47).
        self._session_is_page: dict[str, bool] = {}
        self._page_target_by_session: dict[str, str] = {}
        self._sync_session_by_target: dict[str, str] = {}
        self.sync_client_provider: Callable[[], str] | None = None
        # sessionId -> id of this session's main frame
        self._main_frame: dict[str, str | None] = {}
        # (sessionId, executionContextId) -> (frameId, isDefault).
        # Context IDs are only unique inside one CDP session.  A-52 measured
        # id=1 simultaneously in an extension worker and the main page; a
        # global int map let the worker overwrite the page and reject clicks
        # as isolated-world.
        self._contexts: dict[tuple[str, int], tuple[str | None, bool]] = {}
        # documents already applied: (sessionId, loaderId)
        self._injected_docs: set[tuple[str, str]] = set()
        # Hunt A-31: loaderIds of main-frame documents awaiting their load event
        self._pending_nav_docs: dict[str, str] = {}
        self._binding_bucket = _TokenBucket(BINDING_RATE_LIMIT_PER_SEC, BINDING_RATE_BURST)
        self._binding_tasks: set[asyncio.Task] = set()

    def set_event_sink(self, sink: Callable[[str, dict[str, Any]], None] | None) -> None:
        """Update a live injector on its own event loop (A-47).

        The synchronizer normally starts after Chrome.  Previously only future
        launches received the sink, so no binding was ever installed in the
        already-running master.  Existing page sessions are upgraded now.
        """
        self.opts.event_sink = sink
        if sink:
            for session_id, is_page in list(self._session_is_page.items()):
                if is_page:
                    asyncio.ensure_future(self._enable_sync_binding(session_id))
        else:
            for session_id, is_page in list(self._session_is_page.items()):
                if is_page:
                    # A-55: the binding never needs a live Runtime domain;
                    # explicitly removing it guarantees no session keeps one.
                    asyncio.ensure_future(self._remove_sync_binding(session_id))

    def request_stop(self) -> None:
        """Thread-safe-ish stop request (must run on the injector loop)."""
        if self._stop_event is not None:
            self._stop_event.set()
        ws = self._ws
        if ws is not None:
            asyncio.ensure_future(ws.close())

    async def run(self) -> None:
        """Connect to the browser WS endpoint and keep stealth applied forever."""
        if websockets is None:
            raise RuntimeError("websockets package is not installed — stealth injector unavailable")
        self._loop = asyncio.get_running_loop()
        self._stop_event = asyncio.Event()
        self._ws = await websockets.connect(
            self.opts.ws_endpoint,
            max_size=2**22,
            open_timeout=10,
            close_timeout=3,
            ping_interval=20,
            ping_timeout=20,
        )
        pump = asyncio.create_task(self._pump_loop())
        try:
            # Auto-attach to every current and future target (pages, OOPIF...).
            # Hunt A-13: waitForDebuggerOnStart is ON for the browser-level
            # auto-attach so a WORKER target is paused at start — the shield
            # must be in place BEFORE the worker's own code reads the
            # navigator, otherwise the worker captures the host's values
            # before we can inject anything. The worker is released with
            # Runtime.runIfWaitingForDebugger right after the injection.
            await self._command(
                "Target.setAutoAttach",
                {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True},
            )
            res = await self._command("Target.getTargets", {})
            for info in res.get("targetInfos", []):
                if info.get("type") in ("page", "worker", "shared_worker", "service_worker"):
                    try:
                        await self._command("Target.attachToTarget", {"targetId": info["targetId"], "flatten": True})
                    except Exception as exc:  # pragma: no cover - defensive
                        logger.debug("attachToTarget failed for %s: %s", info.get("targetId"), exc)
            await self._stop_event.wait()
        finally:
            pump.cancel()
            try:
                await self._ws.close()
            except Exception:
                pass

    async def _command(self, method: str, params: dict[str, Any], session_id: str | None = None) -> dict[str, Any]:
        assert self._ws is not None, "injector not connected"
        self._next_id += 1
        msg: dict[str, Any] = {"id": self._next_id, "method": method, "params": params}
        if session_id:
            msg["sessionId"] = session_id
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[self._next_id] = fut
        await self._ws.send(json.dumps(msg))
        try:
            reply = await asyncio.wait_for(fut, timeout=12)
        except asyncio.TimeoutError:
            self._pending.pop(self._next_id, None)
            logger.debug("CDP command timeout: %s", method)
            return {}
        if "error" in reply:
            logger.debug("CDP command error %s: %s", method, reply["error"])
            return {}
        return reply.get("result", {})

    async def _pump_loop(self) -> None:
        assert self._ws is not None
        try:
            async for raw in self._ws:
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if "id" in msg:
                    fut = self._pending.pop(msg["id"], None)
                    if fut is not None and not fut.done():
                        fut.set_result(msg)
                else:
                    method = msg.get("method", "")
                    params = msg.get("params", {})
                    sid = msg.get("sessionId")
                    if method == "Target.attachedToTarget":
                        asyncio.create_task(self._on_attached(params))
                    elif method == "Fetch.requestPaused":
                        # Fetch.enable pauses every request until continued —
                        # auto-continue so navigation never stalls.
                        asyncio.create_task(self._continue_paused(params, sid))
                    elif method == "Runtime.bindingCalled":
                        # Audit R3-round2: parsing the payload (up to 4 KiB) is moved
                        # into a task — it used to run inline in the read loop and
                        # page flooding delayed Fetch.continueRequest.
                        task = asyncio.create_task(self._on_binding_called(params, sid))
                        self._binding_tasks.add(task)
                        task.add_done_callback(self._binding_tasks.discard)
                    elif method == "Runtime.executionContextCreated":
                        self._on_context_created(params, sid)
                    elif method == "Runtime.executionContextsCleared":
                        if sid:
                            for key in [key for key in self._contexts if key[0] == sid]:
                                self._contexts.pop(key, None)
                    elif method == "Page.frameNavigated":
                        self._on_frame_navigated(params, sid)
                    elif method == "Page.loadEventFired":
                        # Hunt A-31: the deferred shield state (the @font-face
                        # alias install above all) dies with the document it
                        # was registered in; loadEventFired marks the new
                        # document as ready (head/body exist, fonts loaded) —
                        # the right moment to re-run the shield in it.
                        self._on_load_event(sid)
                    elif method == "Fetch.authRequired":
                        # A-75: never await inline in the pump — while the
                        # auth round-trip is in flight the read loop would
                        # stall every subsequent binding/attach event (the
                        # bindingCalled path was already task-ified in
                        # R3-round2 for exactly this reason).
                        task = asyncio.create_task(self._on_auth_required_guarded(params, sid))
                        self._binding_tasks.add(task)
                        task.add_done_callback(self._binding_tasks.discard)
        finally:
            if self._stop_event is not None:
                self._stop_event.set()

    async def _on_attached(self, params: dict[str, Any]) -> None:
        info = params.get("targetInfo", {})
        target_type = info.get("type")
        session_id = params.get("sessionId")
        # Hunt A-13: a WORKER target is a separate global scope — the page can
        # read the real navigator/Intl/Date values there. The shield must be
        # injected there too, otherwise the whole spoofing is bypassable with
        # a three-line Worker probe. The worker scope has no `window`, so the
        # generated script skips the DOM sections there (see the __hasDom
        # guard in extension_generator).
        if target_type in ("worker", "shared_worker", "service_worker"):
            if session_id:
                self._session_is_page[session_id] = False
                await self._apply_worker_session(session_id)
            return
        if target_type not in ("page", "iframe", "other", "webview"):
            return
        if target_type == "page" and self._event_sink_provider is not None:
            self.opts.event_sink = self._event_sink_provider()
        if target_type == "page" and self.sync_client_provider is not None:
            self.sync_client_source = self.sync_client_provider()
        # A page can arrive twice: Target.getTargets + explicit attach and the
        # simultaneous auto-attach event.  Install its binding only once.
        if session_id:
            is_page = target_type == "page"
            self._session_is_page[session_id] = is_page
            if is_page:
                target_id = str(info.get("targetId") or session_id)
                self._page_target_by_session[session_id] = target_id
                owner = self._sync_session_by_target.get(target_id)
                if owner and owner != session_id:
                    return
                self._sync_session_by_target[target_id] = session_id
        await self._apply_session(session_id)

    async def _collect_runtime_contexts(self, session_id: str, settle_sec: float = 0.05) -> None:
        """Bounded Runtime.enable window that only harvests context IDs (A-55).

        ``Runtime.enable`` replays ``executionContextCreated`` for every
        existing context. A short settle lets those events land in the pump
        loop, then the domain is disabled immediately. The permanent-domain
        leak the rebrowser detector family reads is the *continuous* enabled
        state, not this sub-second burst (measured live on Chrome 158:
        contexts replay, evaluate works with the domain off, and
        ``bindingCalled`` is delivered with Runtime disabled).
        """
        await self._command("Runtime.enable", {}, session_id=session_id)
        if settle_sec > 0:
            await asyncio.sleep(settle_sec)
        await self._command("Runtime.disable", {}, session_id=session_id)

    async def _enable_sync_binding(self, session_id: str) -> None:
        """Install/reinstall the transport required by a live synchronizer.

        A-55: ``Runtime.addBinding`` does NOT require a live Runtime domain
        (verified live: ``bindingCalled`` arrives after ``Runtime.disable``
        and after navigation once the binding is re-added). The binding is
        installed and hidden, and Runtime is left DISABLED — the old code
        left it enabled for the page's whole lifetime (runtimeEnableLeak).
        Context validation needs known context IDs though, so a bounded
        enable/disable burst harvests them first.
        """
        if not self.opts.event_sink:
            return
        await self._collect_runtime_contexts(session_id)
        await self._command("Runtime.addBinding", {"name": self._binding_name}, session_id=session_id)
        await self._hide_binding(session_id)

    async def _remove_sync_binding(self, session_id: str) -> None:
        """Drop the binding global when the synchronizer sink goes away."""
        await self._command("Runtime.removeBinding", {"name": self._binding_name}, session_id=session_id)

    async def _hide_binding(self, session_id: str) -> None:
        """Make the CDP binding undetectable to window-scanning detectors.

        Hunt A-42 (the rebrowser-patches ``cdpBindingGlobals`` detector,
        reb_bot_detector_index.js:2110-2210, rating 0.5): the detector walks
        ``Object.getOwnPropertyNames(window)`` and flags every own property
        whose descriptor ``value`` is a function with

            fn.name === '' && /\\{\\s*\\[native code\\]\\s*\\}\\s*$/.test(fn.toString())

        i.e. an UNNAMED NATIVE-looking function. ``enumerable`` is never
        consulted — so the A-15 ``enumerable: false`` rewrite that closed
        ``Object.keys(window)`` left the binding fully visible to this
        predicate. Measured live on Chrome 156.0.8078.81 (diag probe):
        ``Runtime.addBinding`` installs a plain DATA property
        ``{writable:true, enumerable:true, configurable:true}`` whose value is
        ``function () { [native code] }`` with ``name === ''`` and
        ``length === 0`` — an exact predicate match
        (``scan_before: ["__nzakD"]``).

        The descriptor cannot be repaired into an accessor either: the CDP
        runtime invokes the binding through the function OBJECT, and a getter
        returns a fresh function on every ``window[name]`` — measured
        non-callable / handshake-broken.

        What works, measured end-to-end in the same live context: replacing the
        native function with an ANONYMOUS function expression that forwards to
        the original, written through the comma operator so V8's NamedEvaluation
        does NOT infer a name ('value') for it:

            Object.defineProperty(window, name, {
                value: (0, function () { return orig.apply(this, arguments); }),
                writable: true, configurable: true, enumerable: false,
            })

        * ``Function.prototype.toString`` of a user closure is its source, so
          the ``[native code]`` branch is gone (``scan_after: []``);
        * the comma operator keeps ``fn.name === ''`` — a parenthesized
          expression does NOT (measured: still 'value'); a named binding
          (``const repl = function(){}``) makes V8 infer ``fn.name === 'repl'``
          (measured). The expression is therefore passed through the comma
          operator, never through a variable;
        * the forwarding call keeps the transport alive — measured:
          ``Runtime.bindingCalled`` still delivered (``call_delta: 1``,
          ``executionContextId`` = the main world);
        * the descriptor keeps ``writable/configurable`` so a later
          re-application (navigation re-injection, or the immediate per-loader
          injection) can re-wrap safely. Re-wrapping a wrapper is idempotent
          in effect: the second ``orig`` is already a non-native closure and
          the predicate still does not match.

        Accessor-based and prototype-based rewrites were considered and
        rejected on live measurement (getter: not callable; prototype
        pollution: no effect — the binding is an OWN property).
        """
        expr = _hide_binding_js(self._binding_name)
        try:
            res = await self._command(
                "Runtime.evaluate",
                {"expression": expr, "returnByValue": True, "awaitPromise": False},
                session_id=session_id,
            )
            # _command already unwraps to reply.get("result", {}) — so res IS the
            # result object; a second res.get("result") would always be None and
            # binding_hidden would never increment (hunt A-42).
            value = res.get("value")
            if value == "hidden":
                self.binding_hidden += 1
        except Exception:  # pragma: no cover - defensive
            pass

    async def _apply_worker_session(self, session_id: str) -> None:
        """Inject the shield into a worker target's global scope.

        A worker has no Page domain, so the script is evaluated directly in
        its runtime. The evaluation must happen BEFORE the worker's own code
        runs to be useful — with ``waitForDebuggerOnStart`` the worker is
        paused at start, and ``Runtime.runIfWaitingForDebugger`` releases it.
        """
        src = self.opts.stealth_source
        if not src:
            return
        try:
            # A-151: `Runtime.evaluate` MUST be the first command sent on a
            # worker session.  A SharedWorker created while Playwright is
            # connected over CDP (the synchronizer/uploader path) loses a
            # release race: Playwright auto-attaches with
            # `waitForDebuggerOnStart`, and its `_onAttachedToTarget` keeps
            # only type == "worker" — for `shared_worker` it calls
            # `session.detach()`, which sends `Runtime.runIfWaitingForDebugger`
            # and releases the paused worker immediately.  The old A-55
            # context burst (`Runtime.enable` + `Runtime.disable`) added two
            # round-trips before the evaluate; the worker ran its top-level
            # script first and captured the HOST hardwareConcurrency /
            # deviceMemory / language (measured 4/4 leaked with the burst,
            # 0/4 without).  A worker session never carries a binding
            # (`binding_event_allowed` rejects non-page sessions) and its
            # context IDs are never consulted, so the burst served no purpose
            # here.  Skipping it is strictly better for A-39/A-55 as well:
            # Runtime is never enabled on a worker session at all.
            res = await self._command(
                "Runtime.evaluate",
                {"expression": src, "returnByValue": True, "awaitPromise": False},
                session_id=session_id,
            )
            if res.get("exceptionDetails"):
                logger.debug("worker stealth injection failed: %s", res.get("exceptionDetails"))
            else:
                self.worker_sessions_applied += 1
        except Exception as exc:  # pragma: no cover - defensive
            logger.debug("worker stealth injection error: %s", exc)
        finally:
            # Release a worker that was paused at start (waitForDebuggerOnStart).
            try:
                await self._command("Runtime.runIfWaitingForDebugger", {}, session_id=session_id)
            except Exception:
                pass

    async def _apply_session(self, session_id: str | None) -> None:
        if not session_id:
            return
        try:
            await self._command(
                "Target.setAutoAttach",
                {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True},
                session_id=session_id,
            )
            await self._command("Page.enable", {}, session_id=session_id)
            src = self.opts.stealth_source
            # A-72: the target sits PAUSED (waitForDebuggerOnStart) until the
            # finally-block releases it, so every sequential round-trip here
            # is frozen-page time a timing probe can measure. The emulation
            # overrides and the document script registration are mutually
            # independent and idempotent — fire them concurrently; only
            # Page.enable (frame events) and the Runtime burst/binding below
            # keep their order.
            parallel_cmds: list[tuple[str, dict[str, Any]]] = []
            if src:
                parallel_cmds.append(("Page.addScriptToEvaluateOnNewDocument", {"source": src}))
            if self.opts.timezone:
                parallel_cmds.append(("Emulation.setTimezoneOverride", {"timezoneId": self.opts.timezone}))
            # A-156 (live, plain-Chrome control): the shield's A-58 hook forces
            # matchMedia('(prefers-color-scheme: dark)') to false (profile
            # default light), but CSS @media (prefers-color-scheme: dark) is
            # evaluated by the ENGINE from the HOST theme and cannot be hooked.
            # On a dark host a shielded page therefore saw CSS dark + JS light
            # at once: an impossible pair a one-line coherence probe reads, and
            # the same split applies to prefers-reduced-motion (JS forces
            # no-preference while CSS followed the host). Emulate the profile's
            # media preferences natively so both worlds answer light/no-
            # preference, matching the JS hook exactly. The feature list is a
            # standard Emulation call, not a JS patch — no new JS surface.
            parallel_cmds.append(
                (
                    "Emulation.setEmulatedMedia",
                    {
                        "features": [
                            {"name": "prefers-color-scheme", "value": "light"},
                            {"name": "prefers-reduced-motion", "value": "no-preference"},
                        ]
                    },
                )
            )
            # A-56: native screen/DPR. width=0/height=0 keeps the real
            # viewport (innerWidth/innerHeight stay the window's own); only
            # screenWidth/screenHeight + deviceScaleFactor are overridden,
            # so Chrome itself reports the profile's physical screen and
            # DPR instead of JS getter proxies. The shield keeps avail*,
            # colour depth and the derived window geometry (A-11), which
            # CDP does not cover.
            if self.opts.screen_width > 0 and self.opts.screen_height > 0:
                parallel_cmds.append(
                    (
                        "Emulation.setDeviceMetricsOverride",
                        {
                            "width": 0,
                            "height": 0,
                            "deviceScaleFactor": float(self.opts.device_pixel_ratio or 1.0),
                            "mobile": bool(self.opts.mobile),
                            "screenWidth": int(self.opts.screen_width),
                            "screenHeight": int(self.opts.screen_height),
                        },
                    )
                )
            # A-57: browser-level locale (navigator.language / Intl default
            # locale owned by Chrome, no JS getter replacement for the
            # default-locale surface). The shield's explicit-locale Intl
            # hooks stay — they only rewrite UNspecified-locale calls.
            if self.opts.locale:
                parallel_cmds.append(("Emulation.setLocaleOverride", {"locale": self.opts.locale}))
            parallel_cmds.append(
                (
                    "Emulation.setUserAgentOverride",
                    {
                        "userAgent": self.opts.user_agent,
                        "userAgentMetadata": self.opts.user_agent_metadata,
                        "acceptLanguage": self.opts.accept_language,
                    },
                )
            )
            if parallel_cmds:
                await asyncio.gather(
                    *(self._command(m, p, session_id=session_id) for m, p in parallel_cmds),
                    return_exceptions=True,
                )
            # Hunt A-39 / A-55 (the Runtime.enable leak): a LIVE Runtime domain
            # is the CDP signal Cloudflare/DataDome read (the rebrowser-patches
            # project's #1 finding). The domain is enabled ONLY for the bounded
            # context-collection burst and disabled right after — for EVERY
            # session, including synchronizer ones: measured live on Chrome
            # 158, Runtime.bindingCalled is delivered with the domain OFF, so
            # no session needs it permanently (the A-39 premise that
            # bindingCalled is gated on Runtime.enable was wrong).
            await self._collect_runtime_contexts(session_id)
            # Anti-detect (F-05): per-profile random binding name.
            # Hunt A-15: the binding is an ENUMERABLE own property of the
            # window, so `Object.keys(window)` revealed it (measured: the real
            # Chrome had 1234 own properties, the shielded one 1237). Two
            # changes: the property is redefined as non-enumerable right after
            # the install, and the binding is only installed at all when a
            # synchronizer sink exists — without one the binding could never
            # be accepted anyway (binding_event_allowed -> "no-sink"), so it
            # was pure fingerprinting.
            if self.opts.event_sink:
                await self._enable_sync_binding(session_id)
            # Proxy 407 challenges are answered via CDP (extension SW never loads).
            # handleAuthRequests is REQUIRED: without it Chrome never emits
            # Fetch.authRequired and the credential answer below stays dead.
            # Hunt A-32: the old call passed patterns: [{"urlPattern": "*"}],
            # which PAUSES every network request for a Python round-trip —
            # measured on a localhost page: responseStart 58 ms (vs 3 ms in a
            # plain Chrome), domInteractive 189 ms (vs 13 ms). That is a
            # server-visible timing signature on every navigation. With
            # handleAuthRequests alone (no patterns) Chrome still emits
            # Fetch.authRequired for proxy challenges — the patterns list only
            # controls which requests get paused.
            await self._command(
                "Fetch.enable",
                {"handleAuthRequests": True},
                session_id=session_id,
            )
            if src:
                # Apply immediately to the *current* document (addScript covers
                # future ones). Audit R3-round2: we apply it exactly once per
                # document — otherwise the script was installed twice and had to be
                # guarded by a flag visible to the page, window.__nazakShieldApplied.
                frame_tree = await self._command("Page.getFrameTree", {}, session_id=session_id)
                tree_frame = (frame_tree.get("frameTree") or {}).get("frame") or {}
                main_frame_id = tree_frame.get("id")
                if main_frame_id:
                    self._main_frame[session_id] = str(main_frame_id)
                doc_key = (session_id, str(tree_frame.get("loaderId") or main_frame_id or ""))
                if doc_key[1] and doc_key not in self._injected_docs:
                    self._injected_docs.add(doc_key)
                    await self._command(
                        "Runtime.evaluate",
                        {"expression": src, "awaitPromise": False, "returnByValue": False},
                        session_id=session_id,
                    )
                else:
                    self.immediate_inject_skipped += 1
            self.sessions_applied += 1
            self.applied = True
        except Exception as exc:  # pragma: no cover - defensive
            self.last_error = str(exc)
            logger.warning("stealth apply failed for session %s: %s", session_id, exc)
        finally:
            # Hunt A-13: the auto-attach uses waitForDebuggerOnStart, so a
            # freshly attached target is PAUSED until it is released. The
            # shield is in place by now — release the target, otherwise the
            # page (or a worker) would never run.
            try:
                await self._command("Runtime.runIfWaitingForDebugger", {}, session_id=session_id)
            except Exception:
                pass

    async def _continue_paused(self, params: dict[str, Any], session_id: str | None) -> None:
        self.requests_paused += 1
        try:
            await self._command("Fetch.continueRequest", {"requestId": params["requestId"]}, session_id=session_id)
            self.requests_continued += 1
        except Exception as exc:
            logger.debug("continueRequest failed: %s", exc)

    def _on_context_created(self, params: dict[str, Any], session_id: str | None = None) -> None:
        if not session_id:
            return
        ctx = params.get("context", {})
        ctx_id = ctx.get("id")
        aux = ctx.get("auxData", {}) or {}
        if isinstance(ctx_id, int):
            self._contexts[(session_id, ctx_id)] = (aux.get("frameId"), bool(aux.get("isDefault", False)))

    def _on_frame_navigated(self, params: dict[str, Any], session_id: str | None) -> None:
        frame = params.get("frame", {}) or {}
        # The session's main frame is the one without a parentId.
        if session_id and not frame.get("parentId") and frame.get("id"):
            self._main_frame[session_id] = str(frame["id"])
            # Hunt A-31: remember the loaderId of the incoming main-frame
            # document; the actual shield re-injection happens on
            # Page.loadEventFired (the commit moment is too early — the
            # document has no head/body yet and the fonts are not loaded,
            # so the deferred alias install cannot measure anything).
            self._pending_nav_docs[session_id] = str(frame.get("loaderId") or frame["id"])

    def _on_load_event(self, session_id: str | None) -> None:
        """Re-inject the shield into the freshly loaded main document (A-31).

        The whole deferred machinery of the shield (the @font-face alias
        install with its fonts.ready / DOMContentLoaded callbacks, the
        deferred measurement passes) is registered by the ONE
        Runtime.evaluate the injector performed at attach time — in the
        about:blank document that is current then. Those callbacks fire in
        THAT document and die with it: every later navigation leaves the
        page without them (measured: navigating the injector's own tab, all
        six claimed-but-missing mac families still rendered as the fallback
        while the getter spoofing kept working — the getters are installed
        once and survive; the deferred passes are not). loadEventFired marks
        the new document as ready: re-running the shield there restores
        them; the script's per-context idempotency flag makes the re-run a
        no-op inside one document while running fresh in the new one.
        """
        if not session_id:
            return
        src = self.opts.stealth_source
        if not src and not self.opts.event_sink:
            return
        doc_key = self._pending_nav_docs.pop(session_id, None)
        key = (session_id, doc_key or "")
        if key in self._injected_docs:
            return
        self._injected_docs.add(key)
        asyncio.ensure_future(self._reinject_into(session_id, src))

    async def _reinject_into(self, session_id: str, src: str) -> None:
        """Run the shield in the current document of the session (A-31).

        A-42 remainder: after a navigation Chrome re-installs the CDP binding
        global (the native, predicate-matching one), so the hide must be
        re-applied here — otherwise the page is exposed to the
        cdpBindingGlobals detector again in the new document. Guarded by the
        event_sink because without it no binding was ever installed
        (``_apply_session`` 645-647).

        A-55: navigation also drops the binding (Chrome clears it when the
        new document has no live Runtime) and invalidates the old context
        map entries. ``_enable_sync_binding`` re-adds the binding and its
        bounded context burst repopulates ``_contexts`` for the new main
        world — otherwise ``binding_event_allowed`` rejects real gestures
        as ``unknown-context``.
        """
        try:
            if src:
                await self._command(
                    "Runtime.evaluate",
                    {"expression": src, "awaitPromise": False, "returnByValue": False},
                    session_id=session_id,
                )
                self.reinjections_applied += 1
            if self.opts.event_sink:
                await self._enable_sync_binding(session_id)
            if self.sync_client_source:
                await self._command(
                    "Runtime.evaluate",
                    {"expression": self.sync_client_source, "awaitPromise": False, "returnByValue": False},
                    session_id=session_id,
                )
        except Exception as exc:  # pragma: no cover - defensive
            logger.debug("shield re-injection failed for %s: %s", session_id, exc)

    def binding_event_allowed(self, params: dict[str, Any], session_id: str | None) -> tuple[bool, str]:
        """Pure check: whether this binding call may be accepted.

        Returns (allowed, rejection_reason). Kept separate so it can be
        covered by tests without a browser.
        """
        if params.get("name") != self._binding_name:
            return False, "wrong-binding"
        sink = self.opts.event_sink
        if not sink or not self.opts.profile_id:
            return False, "no-sink"
        if not session_id or not self._session_is_page.get(session_id, False):
            return False, "not-a-top-level-page"
        target_id = self._page_target_by_session.get(session_id)
        if target_id and self._sync_session_by_target.get(target_id) != session_id:
            return False, "duplicate-page-session"
        ctx_id = params.get("executionContextId")
        ctx = self._contexts.get((session_id, ctx_id)) if isinstance(ctx_id, int) else None
        if ctx is None:
            # Context unknown (executionContextCreated never arrived) — reject.
            return False, "unknown-context"
        frame_id, is_default = ctx
        if not is_default:
            # Isolated world (content script / extension) — not the page.
            return False, "isolated-world"
        main_frame = self._main_frame.get(session_id)
        if main_frame and frame_id != main_frame:
            # Subframe/iframe inside the same session.
            return False, "subframe"
        payload = params.get("payload", "")
        if not isinstance(payload, str) or len(payload.encode("utf-8", "ignore")) > MAX_BINDING_PAYLOAD_BYTES:
            return False, "payload-too-large"
        return True, ""

    async def _on_binding_called(self, params: dict[str, Any], session_id: str | None = None) -> None:
        """Forward page-side gesture events to the synchronizer sink.

        Audit R3-round2: the binding is installed in every attached session, so a
        page (including an ad iframe) could dictate clicks in the browsers of
        other profiles. Now only gestures from the main world of the top-level
        page's main frame are accepted, with size and rate limits.
        """
        allowed, reason = self.binding_event_allowed(params, session_id)
        if not allowed:
            self.binding_events_rejected += 1
            if reason not in ("wrong-binding",):
                logger.debug("binding event rejected (%s)", reason)
            return
        if not self._binding_bucket.allow():
            self.binding_events_throttled += 1
            return
        try:
            event = json.loads(params.get("payload", "{}"))
        except ValueError:
            self.binding_events_rejected += 1
            return
        if not isinstance(event, dict) or not event.get("type") or not isinstance(event.get("type"), str):
            self.binding_events_rejected += 1
            return
        sink = self.opts.event_sink
        if sink is None:  # pragma: no cover - already checked in binding_event_allowed
            return
        self.binding_events_accepted += 1
        try:
            sink(self.opts.profile_id, event)
        except Exception as exc:
            logger.debug("sync event sink failed: %s", exc)

    async def _on_auth_required_guarded(self, params: dict[str, Any], session_id: str | None) -> None:
        """Pump-safe wrapper: log and swallow, exactly like the old inline path."""
        try:
            await self._on_auth_required(params, session_id)
        except Exception as exc:
            logger.debug("authRequired handling failed: %s", exc)

    async def _on_auth_required(self, params: dict[str, Any], session_id: str | None) -> None:
        self.auth_challenges += 1
        challenge = params.get("authChallenge", {})
        resp = pick_auth_challenge_response(
            challenge.get("source"),
            self.opts.proxy_username,
            self.opts.proxy_password,
        )
        try:
            await self._command(
                "Fetch.continueWithAuth",
                {"requestId": params["requestId"], "authChallengeResponse": resp},
                session_id=session_id,
            )
        except Exception as exc:
            self.auth_errors += 1
            logger.warning("continueWithAuth failed: %s", exc)


@dataclass
class InjectorHandle:
    """Handle for a running injector thread (start from any caller context)."""

    ws_endpoint: str = ""
    injector: StealthInjector | None = None
    thread: threading.Thread | None = None
    last_error: str | None = None
    # Hunt S-02: the per-profile sync binding name, generated EAGERLY at launch
    # (synchronously, before the daemon thread starts). The injector thread only
    # assigns the StealthInjector object later (after the WS endpoint resolves,
    # up to the resolve timeout), so any earlier reader sees "" and must not
    # fall back to a static name: it would not match the binding the injector
    # actually installs. Synchronizer._install_sync_client waits for this.
    binding_name: str = ""
    event_sink_provider: Callable[[], Callable[[str, dict[str, Any]], None] | None] | None = None
    sync_client_source: str = ""

    @property
    def applied(self) -> bool:
        return bool(self.injector and self.injector.applied)

    @property
    def alive(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def status(self) -> dict[str, Any]:
        inj = self.injector
        return {
            "applied": self.applied,
            "sessions": inj.sessions_applied if inj else 0,
            "workers": inj.worker_sessions_applied if inj else 0,
            "reinjections": inj.reinjections_applied if inj else 0,
            "auth_challenges": inj.auth_challenges if inj else 0,
            "auth_errors": inj.auth_errors if inj else 0,
            "requests_paused": inj.requests_paused if inj else 0,
            "requests_continued": inj.requests_continued if inj else 0,
            "ws_endpoint": self.ws_endpoint,
            "error": self.last_error or (inj.last_error if inj else None),
        }

    def wait_applied(self, timeout: float = 10.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.applied:
                return True
            time.sleep(0.1)
        return self.applied

    def stop(self, timeout: float = 3.0) -> None:
        inj = self.injector
        if inj is not None and inj._loop is not None and inj._loop.is_running():
            try:
                inj._loop.call_soon_threadsafe(inj.request_stop)
            except RuntimeError:
                pass
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=timeout)


def load_stealth_source(ext_path: str | None) -> str:
    """Read generated stealth.js (shared with the extension code path)."""
    if not ext_path:
        return ""
    try:
        return (Path(ext_path) / "stealth.js").read_text(encoding="utf-8")
    except OSError:
        return ""


def start_stealth_injector(
    *,
    fingerprint: Any,
    proxy: Any | None = None,
    ws_endpoint: str | None = None,
    user_data_dir: Path | None = None,
    port: int | None = None,
    ext_path: str | None = None,
    profile_id: str = "",
    event_sink: Callable[[str, dict[str, Any]], None] | None = None,
    resolve_timeout_sec: float = 6.0,
) -> InjectorHandle | None:
    """Start the injector in a daemon thread; returns ``None`` if unavailable.

    The thread resolves the CDP WebSocket endpoint (``DevToolsActivePort``
    first, ``/json/version`` as fallback), reads the *real* running Chrome
    version to rebuild UA/Client-Hints consistently, then keeps the stealth
    session alive for the whole profile lifetime.
    """
    if websockets is None:
        logger.warning("websockets not installed — CDP stealth injector disabled")
        return None

    handle = InjectorHandle(
        ws_endpoint=ws_endpoint or "",
        # Hunt S-02: draw the per-profile binding name HERE, synchronously, so
        # it is stable and readable from the moment the launch call returns —
        # long before the daemon thread finishes resolving the CDP endpoint.
        binding_name=random_sync_binding_name(),
    )
    stealth_src = load_stealth_source(ext_path)

    def _thread_main() -> None:
        try:
            ws = handle.ws_endpoint
            if not ws and user_data_dir is not None:
                ws = _devtools_active_ws(Path(user_data_dir), resolve_timeout_sec)
            if not ws and port:
                ws = _json_version_ws(port, resolve_timeout_sec)
            if not ws:
                handle.last_error = "CDP endpoint could not be resolved"
                logger.warning("stealth injector: %s", handle.last_error)
                return
            handle.ws_endpoint = ws
            chrome_version = read_chrome_version_from_ws_info(ws) or ""
            ua = build_runtime_user_agent(str(fingerprint.user_agent), chrome_version)
            opts = InjectorOptions(
                ws_endpoint=ws,
                user_agent=ua,
                user_agent_metadata=build_user_agent_metadata(fingerprint, chrome_version),
                timezone=str(getattr(fingerprint, "timezone", "") or ""),
                accept_language=build_accept_language_header(list(getattr(fingerprint, "languages", []) or [])),
                proxy_username=getattr(proxy, "username", None),
                proxy_password=getattr(proxy, "password", None),
                stealth_source=stealth_src,
                # A-56/A-57: native screen/DPR/locale from the same profile
                # the shield is generated from (single source of truth).
                locale=str(
                    (getattr(fingerprint, "languages", []) or [""])[0] or getattr(fingerprint, "language", "") or ""
                )
                .split(";")[0]
                .strip(),
                screen_width=int(getattr(fingerprint, "screen_width", 0) or 0),
                screen_height=int(getattr(fingerprint, "screen_height", 0) or 0),
                device_pixel_ratio=float(getattr(fingerprint, "device_pixel_ratio", 0.0) or 0.0),
                mobile=bool(getattr(fingerprint, "mobile", False)),
                profile_id=profile_id,
                event_sink=event_sink,
                # Hunt S-02: use the SAME name drawn on the handle above — the
                # injector installs exactly this binding, and late readers of
                # the handle see a stable name instead of a stale fallback.
                binding_name=handle.binding_name,
            )
            inj = StealthInjector(opts)
            inj._event_sink_provider = handle.event_sink_provider
            inj.sync_client_provider = lambda: handle.sync_client_source
            inj.sync_client_source = handle.sync_client_source
            handle.injector = inj
            asyncio.run(inj.run())
        except Exception as exc:
            handle.last_error = str(exc)
            logger.warning("stealth injector stopped: %s", exc)

    thread = threading.Thread(target=_thread_main, daemon=True, name="NazakStealthInjector")
    handle.thread = thread
    thread.start()
    return handle
