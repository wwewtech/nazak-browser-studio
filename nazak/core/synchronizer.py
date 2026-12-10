# Synchronizer
import asyncio
import ctypes
import json
import logging
import queue
import random
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

# Audit R3-round2: bounds for the synchronizer.
#  * MAX_PENDING_EVENTS — the master-gesture queue: without maxsize a dead/slow
#    pump piled up events in memory indefinitely.
#  * MAX_DELAY_MS — the jitter interval: a negative value went into
#    time.sleep outside try and killed the pump thread (ValueError), while
#    session.active stayed True, i.e. the client saw an active session with a dead pump.
#  * MAX_SYNC_NAVIGATE_WAIT_SEC — how long to wait for the pump's reply during navigation.
MAX_PENDING_EVENTS = 5000
MAX_PENDING_COMMANDS = 16
MAX_COORDINATE_JITTER_PX = 50
MAX_DELAY_MS = 60_000
MAX_SYNC_NAVIGATE_WAIT_SEC = 45.0


def _clamp_delay_range(delay_range_ms: Any) -> tuple[int, int]:
    """Normalizes the delay interval: non-negative, ordered, within bounds."""
    try:
        low = int(delay_range_ms[0])
        high = int(delay_range_ms[1])
    except (TypeError, ValueError, IndexError):
        return (20, 80)
    low = max(0, min(low, MAX_DELAY_MS))
    high = max(0, min(high, MAX_DELAY_MS))
    if high < low:
        low, high = high, low
    return (low, high)


# Sync client for master pages: captures user gestures and forwards them through
# the Runtime binding registered by the CDP injector.
# Idempotency lives on the CDP binding under a per-session Symbol, never under
# a fixed window property (the old __nse_c was a farm-wide detector).  The
# binding-hiding wrapper preserves that state when CDP replaces the function.
SYNC_CLIENT_JS_TEMPLATE = """
(() => {{
  const binding = window[{binding}];
  if (typeof binding !== 'function') return;
  // A-61: an ordinary Symbol, NOT the registry form — that one publishes
  // the token process-wide where page code can recover it via keyFor.
  // Reinstall finds prior state by scanning own symbols.
  const findState = (fn) => {{
    try {{
      for (const k of Object.getOwnPropertySymbols(fn)) {{
        const s = fn[k];
        if (s && s.__nseSyncState === true) return {{key: k, state: s}};
      }}
    }} catch (e) {{}}
    return null;
  }};
  const prior = findState(binding);
  const key = Symbol('nse');
  const current = prior ? prior.state : null;
  if (current && current.binding === binding && !current.disposed) return;
  if (prior) {{ try {{ delete binding[prior.key]; }} catch (e) {{}} }}
  if (current && typeof current.dispose === 'function') current.dispose();

  const state = {{binding, disposed: false, dispose: null, __nseSyncState: true}};
  const send = (type, data) => {{
    try {{
      if (!state.disposed) {{
        binding(JSON.stringify(Object.assign({{type}}, data)));
      }}
    }} catch (e) {{}}
  }};
  const onClick = (e) => {{
    send('click', {{x: e.clientX, y: e.clientY, button: e.button === 2 ? 'right' : 'left'}});
  }};
  const onKeydown = (e) => send('keydown', {{key: e.key}});
  let lastScroll = 0;
  const onScroll = () => {{
    const now = Date.now();
    if (now - lastScroll < 250) return;
    lastScroll = now;
    send('scroll', {{x: window.scrollX, y: window.scrollY}});
  }};
  const onInput = (e) => {{
    const el = e.target;
    send('input', {{value: (el && 'value' in el) ? String(el.value).slice(-64) : ''}});
  }};
  state.dispose = () => {{
    if (state.disposed) return;
    state.disposed = true;
    document.removeEventListener('click', onClick, true);
    document.removeEventListener('keydown', onKeydown, true);
    document.removeEventListener('scroll', onScroll, true);
    document.removeEventListener('input', onInput, true);
    if (state.binding[key] === state) delete state.binding[key];
  }};
  document.addEventListener('click', onClick, true);
  document.addEventListener('keydown', onKeydown, true);
  document.addEventListener('scroll', onScroll, {{capture: true, passive: true}});
  document.addEventListener('input', onInput, true);
  Object.defineProperty(binding, key, {{value: state, configurable: true}});
}})();
"""


def sync_client_js(binding_name: str, guard_key: str | None = None) -> str:
    """Render the client without adding a guard property to ``window``."""
    token = guard_key or "".join(random.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(32))
    return SYNC_CLIENT_JS_TEMPLATE.format(binding=json.dumps(binding_name), guard_key=json.dumps(token))


def dispose_sync_client_js(binding_name: str, guard_key: str) -> str:
    """Dispose only the listeners belonging to this synchronizer session.

    A-61: state is found by scanning own symbols for the marker (the guard
    token no longer lives in the global Symbol registry; ``guard_key`` is
    kept in the signature for call-site compatibility).
    """
    return f"""
(() => {{
  const binding = window[{json.dumps(binding_name)}];
  if (typeof binding !== 'function') return;
  for (const key of Object.getOwnPropertySymbols(binding)) {{
    const state = binding[key];
    if (state && state.__nseSyncState === true && typeof state.dispose === 'function') {{
      state.dispose();
      break;
    }}
  }}
}})();
"""


def _jittered_point(x: float, y: float, jitter_px: int) -> tuple[int, int]:
    """Apply human-like coordinate jitter (pure, unit-testable)."""
    if jitter_px <= 0:
        return int(x), int(y)
    return int(x) + random.randint(-jitter_px, jitter_px), int(y) + random.randint(-jitter_px, jitter_px)


def _bezier_path(
    start: tuple[float, float], end: tuple[float, float], humanize: bool = True
) -> list[tuple[float, float]]:
    """Curved pointer path from ``start`` to ``end`` (A-59/A-67; pure, unit-testable).

    Quadratic Bezier with a perpendicular-offset control point, ease-in-out
    parameterisation, a step count derived from distance, and sub-pixel
    jitter on intermediate points. The final point is EXACTLY ``end``.
    Without ``humanize`` a short fixed linear walk is returned (the
    deterministic mode used by tests / jitter-off sessions).

    A-67 (AgentCake whole-pixel rule): intermediate points stay FRACTIONAL
    — at DPR>=2 real trackpad/mouse positions are fractional, and an
    all-integer trajectory is itself a scored signal. Only the landing
    point is exact (an integer click target is legitimate there).
    """
    x0, y0 = float(start[0]), float(start[1])
    x1, y1 = float(end[0]), float(end[1])
    dist = ((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5
    if dist < 1.0:
        return [(x1, y1)]
    if not humanize:
        steps = 5
        return [(x0 + (x1 - x0) * (i / steps), y0 + (y1 - y0) * (i / steps)) for i in range(1, steps + 1)]
    steps = max(6, min(28, int(dist / 18) + 6))
    # Control point: midpoint pushed perpendicular to the travel direction.
    mx, my = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    dx, dy = x1 - x0, y1 - y0
    length = dist or 1.0
    perp_x, perp_y = -dy / length, dx / length
    offset = random.uniform(0.06, 0.22) * dist * random.choice((-1.0, 1.0))
    cx, cy = mx + perp_x * offset, my + perp_y * offset
    points: list[tuple[float, float]] = []
    for i in range(1, steps + 1):
        t_raw = i / steps
        # Ease-in-out (smoothstep) so velocity peaks mid-travel.
        t = t_raw * t_raw * (3.0 - 2.0 * t_raw)
        u = 1.0 - t
        px = u * u * x0 + 2.0 * u * t * cx + t * t * x1
        py = u * u * y0 + 2.0 * u * t * cy + t * t * y1
        if i < steps:
            px += random.uniform(-0.6, 0.6)
            py += random.uniform(-0.6, 0.6)
            points.append((round(px, 2), round(py, 2)))
        else:
            points.append((x1, y1))
    return points


def _page_visible_and_focused(page: Any) -> bool:
    """A-60 gate: trusted input only into a visible, focused document.

    Returns True when the page reports ``visibilityState === 'visible'``
    and ``document.hasFocus()``. An explicit hidden/unfocused answer is
    fail-closed: dispatching trusted pointer/key events into a hidden
    document is a hard automation signal, and focus emulation is not an
    acceptable workaround (it creates the hidden+focused contradiction
    detectors score). A probe that cannot produce a dict at all (fakes in
    unit tests, a page mid-teardown) is treated as unverifiable and
    allowed — real Playwright pages always answer with a dict here.
    """
    try:
        state = page.evaluate("() => ({v: document.visibilityState, f: document.hasFocus()})")
    except Exception:
        return True
    if not isinstance(state, dict):
        return True
    return state.get("v") == "visible" and bool(state.get("f"))


_KEY_PRESS_FALLBACK = {
    " ": "Space",
    "ArrowUp": "ArrowUp",
    "ArrowDown": "ArrowDown",
    "ArrowLeft": "ArrowLeft",
    "ArrowRight": "ArrowRight",
    "Enter": "Enter",
    "Tab": "Tab",
    "Escape": "Escape",
    "Backspace": "Backspace",
}


@dataclass
class SynchronizerEvent:
    event_type: str
    data: dict[str, Any]
    timestamp: float = field(default_factory=time.time)


class SynchronizerSession:
    def __init__(
        self,
        master_profile_id: str,
        worker_profile_ids: list[str],
        humanize_jitter: bool = True,
        delay_range_ms: tuple[int, int] = (20, 80),
        coordinate_jitter_px: int = 2,
    ):
        self.master_profile_id = master_profile_id
        self.worker_profile_ids = [w for w in worker_profile_ids if w != master_profile_id]
        self.humanize_jitter = humanize_jitter
        # Audit R3-round2: the interval is normalized here because a negative
        # delay went into time.sleep outside try -> ValueError killed the pump thread,
        # while session.active stayed True (the client saw "active" with a dead pump).
        self.delay_range_ms = _clamp_delay_range(delay_range_ms)
        self.coordinate_jitter_px = max(0, min(int(coordinate_jitter_px), MAX_COORDINATE_JITTER_PX))
        self.active = False
        self.total_replicated_events = 0
        self.dropped_events = 0
        self.last_error: str | None = None
        self.started_at: float | None = None
        # Thread-safe event queue: the CDP injector (its own thread) appends
        # master gestures here, the mirror pump thread consumes them.
        # maxsize is mandatory: without it a dead/slow pump accumulated memory.
        self.events: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=MAX_PENDING_EVENTS)
        # Control commands (mirror_navigation) executed by the pump thread so
        # every CDP session is opened on ONE thread (Playwright requirement).
        # Hunt X-11: this queue used to be UNBOUNDED — with a pump stuck in a
        # blocking Playwright call (the exact S-01 scenario), every navigate
        # call parked its waiter for up to MAX_SYNC_NAVIGATE_WAIT_SEC while
        # the commands piled up; the pump then executed them ALL LATER,
        # driving the workers to URLs nobody was waiting for. Bounded + a
        # session-active check on dequeue (stale commands are dropped).
        self.commands: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=MAX_PENDING_COMMANDS)
        # Hunt S-01: the worker page cache is SESSION-scoped. It used to live
        # on the manager, so the late finally-block of a STUCK pump (one that
        # missed the 2 s join window) wiped the cache of the NEW session the
        # user had started in the meantime — closing its pages and stopping
        # its Playwright driver. A dying session can now only clean up itself.
        self.worker_pages: dict[str, dict[str, Any]] = {}
        # A-59: last cursor position per worker page object (id(page) ->
        # (x, y)) so replicated pointer paths start where the previous
        # gesture ended, not at (0,0) every time.
        self.cursor_positions: dict[int, tuple[float, float]] = {}
        self.worker_pw_driver: Any = None
        self.sync_binding_name = ""
        self.sync_guard_key = "".join(random.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(32))
        self.sync_install_thread: threading.Thread | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "master_profile_id": self.master_profile_id,
            "worker_profile_ids": self.worker_profile_ids,
            "humanize_jitter": self.humanize_jitter,
            "delay_range_ms": self.delay_range_ms,
            "coordinate_jitter_px": self.coordinate_jitter_px,
            "active": self.active,
            "total_replicated_events": self.total_replicated_events,
            "dropped_events": self.dropped_events,
            "last_error": self.last_error,
            "started_at": self.started_at,
        }


def tile_windows_win32(pids: list[int], cols: int | None = None) -> bool:
    if sys.platform != "win32" or not pids:
        return False
    try:
        user32 = ctypes.windll.user32

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]

        work_rect = RECT()
        user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(work_rect), 0)
        screen_w = work_rect.right - work_rect.left
        screen_h = work_rect.bottom - work_rect.top
        hwnds = []

        def enum_windows_callback(hwnd, extra):
            if user32.IsWindowVisible(hwnd):
                lpdw_pid = ctypes.c_ulong()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(lpdw_pid))
                if lpdw_pid.value in pids:
                    length = user32.GetWindowTextLengthW(hwnd)
                    if length > 0:
                        hwnds.append(hwnd)
            return True

        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        cb = WNDENUMPROC(enum_windows_callback)
        user32.EnumWindows(cb, 0)
        if not hwnds:
            return False
        total = len(hwnds)
        # Audit R3-round2: cols comes from the API/CLI. A negative value
        # produced a ZeroDivisionError or negative window geometry (swallowed by the
        # generic except and looking like "it did not work"), hence the 1..8 range.
        default_cols = 2 if total <= 4 else (3 if total <= 9 else 4)
        try:
            num_cols = max(1, min(int(cols), 8)) if cols is not None else default_cols
        except (TypeError, ValueError):
            num_cols = default_cols
        num_rows = (total + num_cols - 1) // num_cols
        cell_w = screen_w // num_cols
        cell_h = screen_h // num_rows
        flags = 0x0004 | 0x0040
        for i, hwnd in enumerate(hwnds):
            r = i // num_cols
            c = i % num_cols
            x = work_rect.left + c * cell_w
            y = work_rect.top + r * cell_h
            user32.SetWindowPos(hwnd, 0, x, y, cell_w, cell_h, flags)
        return True
    except Exception:
        return False


class SynchronizerManager:
    def __init__(self, browser_launcher):
        self.browser_launcher = browser_launcher
        self.current_session: SynchronizerSession | None = None
        self._pump_thread: threading.Thread | None = None

    def start_session(
        self,
        master_profile_id: str,
        worker_profile_ids: list[str],
        humanize_jitter: bool = True,
        delay_range_ms: tuple[int, int] = (20, 80),
        coordinate_jitter_px: int = 2,
    ) -> SynchronizerSession:
        self.stop_session()
        session = SynchronizerSession(
            master_profile_id=master_profile_id,
            worker_profile_ids=worker_profile_ids,
            humanize_jitter=humanize_jitter,
            delay_range_ms=delay_range_ms,
            coordinate_jitter_px=coordinate_jitter_px,
        )
        session.active = True
        session.started_at = time.time()
        self.current_session = session
        self._pump_thread = threading.Thread(
            target=self._mirror_pump, args=(session,), daemon=True, name="NazakSyncPump"
        )
        self._pump_thread.start()
        self._install_sync_client(session)
        return session

    def stop_session(self) -> SynchronizerSession | None:
        session = self.current_session
        if session:
            session.active = False
        self.current_session = None
        if session:
            install_thread = session.sync_install_thread
            if install_thread and install_thread.is_alive():
                install_thread.join(timeout=2.0)
            self._install_sync_client(session, dispose=True)
        thread = self._pump_thread
        self._pump_thread = None
        if thread and thread.is_alive():
            # The pump's finally-block owns _detach_workers(): Playwright objects
            # are thread-affine and closing them from this thread raises
            # greenlet "Cannot switch to a different thread" errors.
            thread.join(timeout=2.0)
        if thread is None or not thread.is_alive():
            self._detach_workers(session)
        else:
            # Hunt S-01: the pump did NOT stop within the join window (stuck in
            # a blocking Playwright call). Its finally-block will still run
            # LATER — and it used to wipe the MANAGER-level worker cache,
            # killing the pages of whatever NEW session was started in the
            # meantime. The worker cache now lives on the SESSION object, so
            # the late cleanup can only touch its own (already dead) session.
            logger.warning("synchronizer pump did not stop in time; its late cleanup is session-scoped")
        return session

    # ------------------------------------------------------------ event source
    def submit_event(self, profile_id: str, event: dict[str, Any]) -> bool:
        """Called by the CDP injector binding thread for a master gesture."""
        session = self.current_session
        if session is None or not session.active or profile_id != session.master_profile_id:
            return False
        if not isinstance(event, dict) or "type" not in event:
            return False
        try:
            # Audit R3-round2: a bounded queue plus an explicit dropped-event
            # counter instead of unbounded memory growth.
            session.events.put_nowait({"profile_id": profile_id, "event": event, "ts": time.time()})
        except queue.Full:
            session.dropped_events += 1
            if session.dropped_events % 100 == 1:
                logger.warning(
                    "synchronizer event queue full (%d pending); dropped %d events so far",
                    session.events.maxsize,
                    session.dropped_events,
                )
            return False
        return True

    def _install_sync_client(self, session: SynchronizerSession | str, dispose: bool = False) -> None:
        """Install or dispose this session's page listeners (best effort)."""
        if isinstance(session, str):
            session_id = session
            session = self.current_session
            if session is None or session.master_profile_id != session_id:
                return
        master_profile_id = session.master_profile_id
        if session.active is False and not dispose:
            return
        with getattr(self.browser_launcher, "_registry_lock", __import__("contextlib").nullcontext()):
            handle = getattr(self.browser_launcher, "_injectors", {}).get(master_profile_id)
        injector = getattr(handle, "injector", None) if handle else None
        if dispose:
            # Stop future CDP-side restoration even when the browser endpoint
            # is already gone and the page-level dispose cannot be delivered.
            if handle is not None:
                handle.sync_client_source = ""
            if injector is not None:
                injector.sync_client_source = ""
        cdp_info = None
        try:
            cdp_info = self.browser_launcher.get_cdp_info(master_profile_id)
        except Exception:
            cdp_info = None
        if not cdp_info:
            logger.warning(
                "synchronizer: master %s has no CDP endpoint; gesture capture unavailable", master_profile_id
            )
            return
        # Anti-detect (F-05): render the client with the SAME per-profile
        # binding name the injector installed (read from its options).
        # The binding name is drawn eagerly at launch and is stable even while
        # the injector thread starts.  Cleanup reuses the session's resolved
        # name rather than drawing a new, unrelated fallback.
        binding_name = session.sync_binding_name
        if not binding_name and injector is not None:
            binding_name = getattr(injector, "_binding_name", "") or ""
        elif not binding_name and handle is not None:
            binding_name = getattr(handle, "binding_name", "") or ""
        if not isinstance(binding_name, str) or not binding_name:
            # No handle at all (injector unavailable — e.g. websockets missing):
            # a random unstructured name keeps direct-injection setups working
            # (Hunt A-40: no tool-attributable prefix).
            from .cdp_injector import legacy_sync_binding_name

            logger.warning(
                "synchronizer: master %s has no injector handle; using legacy binding name", master_profile_id
            )
            binding_name = legacy_sync_binding_name()
        session.sync_binding_name = binding_name
        client_js = (
            dispose_sync_client_js(binding_name, session.sync_guard_key)
            if dispose
            else sync_client_js(binding_name, session.sync_guard_key)
        )
        if handle is not None:
            handle.sync_client_source = "" if dispose else client_js
        if injector is not None:
            injector.sync_client_source = "" if dispose else client_js

        async def _install() -> None:
            # Import inside try: without playwright the thread must not die from an
            # unhandled exception (audit R3-round2). A-55: patched driver in
            # default addBinding mode — stock playwright would re-enable the
            # Runtime domain on the master page we are about to measure.
            from rebrowser_playwright.async_api import async_playwright

            endpoint = cdp_info.get("http_endpoint") if isinstance(cdp_info, dict) else None
            if not endpoint:
                return
            pw = await async_playwright().start()
            try:
                browser = await pw.chromium.connect_over_cdp(endpoint)
                for context in browser.contexts:
                    for page in context.pages:
                        if not dispose and not session.active:
                            break
                        try:
                            await page.evaluate(client_js)
                        except Exception:
                            pass
                await browser.close()
            finally:
                await pw.stop()

        def _runner() -> None:
            try:
                asyncio.run(_install())
            except Exception as exc:  # pragma: no cover - defensive
                logger.warning("synchronizer: gesture capture unavailable (%s)", exc)

        thread = threading.Thread(target=_runner, daemon=True, name="NazakSyncInstall")
        session.sync_install_thread = thread
        thread.start()

    def get_status(self) -> dict[str, Any]:
        if not self.current_session or not self.current_session.active:
            return {"active": False, "session": None}
        return {"active": True, "session": self.current_session.to_dict()}

    async def mirror_navigation(self, url: str) -> dict[str, bool]:
        """Navigate every worker to the URL (audit fix C2: it used to only probe).

        All CDP sessions are opened on the pump thread (Playwright binds every
        object to the thread that created it), so the command is executed
        there and the outcomes are awaited here.
        """
        session = self.current_session
        if not session or not session.active:
            return {}
        workers = list(session.worker_profile_ids)
        if not workers:
            return {}
        # Audit R3-round2: a dead pump must not make the caller wait minutes for a reply.
        pump = self._pump_thread
        if pump is not None and not pump.is_alive():
            session.active = False
            session.last_error = session.last_error or "mirror pump is not running"
            logger.warning("mirror_navigation: pump thread is dead; session deactivated")
            return {w: False for w in workers}

        outcome_queue: queue.Queue[dict[str, bool]] = queue.Queue()
        try:
            # put_nowait, never a blocking put: with a stuck pump the queue
            # stays full and a blocking put parked the CALLER forever —
            # worse than the stale-command problem it tried to fix (X-11).
            session.commands.put_nowait({"command": "navigate", "url": url, "reply": outcome_queue})
        except queue.Full:
            # Hunt X-11: a stuck pump stopped draining; refusing the command
            # beats piling stale navigations that would execute much later.
            logger.warning("mirror_navigation: command queue is full (pump stuck?); command refused")
            return {w: False for w in workers}
        try:
            # Bounded queue.get: a dead pump must not leave a blocked executor
            # thread behind after wait_for cancels the await.
            outcomes = await asyncio.wait_for(
                asyncio.to_thread(outcome_queue.get, True, int(MAX_SYNC_NAVIGATE_WAIT_SEC)),
                timeout=MAX_SYNC_NAVIGATE_WAIT_SEC + 10,
            )
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("mirror_navigation failed: %s", exc)
            outcomes = {w: False for w in workers}
        session.total_replicated_events += 1
        return dict(outcomes)

    # --------------------------------------------------------------- mirror pump
    def _mirror_pump(self, session: SynchronizerSession) -> None:
        """Consume master gestures and mirror them onto worker pages (blocking pump)."""
        try:
            # Audit R3-round2: import inside try — a missing playwright must be
            # recorded as the session's last_error rather than as an unhandled
            # thread exception (pytest turns that into a test failure).
            # A-55: patched driver, default addBinding mode (no permanent
            # Runtime.enable on worker pages).
            from rebrowser_playwright.sync_api import sync_playwright

            with sync_playwright() as pw:
                while session.active:
                    command = self._pop_command(session)
                    if command is not None:
                        self._run_command(pw, session, command)
                    try:
                        item = session.events.get_nowait()
                    except queue.Empty:
                        item = None
                    if item is not None:
                        self._mirror_one(pw, session, item)
                    else:
                        time.sleep(0.05)
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("synchronizer mirror pump stopped: %s", exc)
            session.last_error = str(exc)
        finally:
            # Audit R3-round2: a dead pump must be visible to the client. Previously
            # session.active stayed True, get_status() reported "active", and
            # mirror_navigation waited up to 110 s for a reply.
            session.active = False
            # Hunt S-01: session-scoped cleanup — a stuck pump finishing LATE
            # (after stop_session gave up its 2 s join and a new session was
            # started) must only close ITS OWN pages, never the new session's.
            self._detach_workers(session)

    @staticmethod
    def _pop_command(session: SynchronizerSession) -> dict[str, Any] | None:
        try:
            command = session.commands.get_nowait()
        except queue.Empty:
            return None
        # Hunt X-11: a command parked while the pump was stuck is stale once
        # the session is being torn down — executing it would drive the
        # workers somewhere nobody asked for anymore.
        if not session.active:
            reply = command.get("reply")
            if reply is not None:
                try:
                    reply.put({})
                except Exception:
                    pass
            return None
        return command

    def _run_command(self, pw: Any, session: SynchronizerSession, command: dict[str, Any]) -> None:
        if command.get("command") != "navigate":
            return
        workers = list(session.worker_profile_ids)
        pages = self._ensure_worker_pages(session, workers, browser=pw)
        outcomes: dict[str, bool] = {}
        for worker_id in workers:
            outcomes[worker_id] = self._navigate_worker_sync(pages.get(worker_id), worker_id, session, command["url"])
        reply = command.get("reply")
        if reply is not None:
            try:
                reply.put(outcomes)
            except Exception:
                pass

    def _mirror_one(self, pw: Any, session: SynchronizerSession, item: dict[str, Any]) -> None:
        """Mirror one master gesture onto every worker page (runs on the pump thread)."""
        workers = list(session.worker_profile_ids)
        if not workers:
            return
        pages = self._ensure_worker_pages(session, workers, browser=pw)
        event = item.get("event", {})
        for worker_id in workers:
            info = pages.get(worker_id)
            if not info or not info.get("page"):
                continue
            try:
                # Audit R3-round2: sleep INSIDE try. It used to sit outside, and a
                # negative delay (unvalidated --min-delay/min_delay_ms)
                # raised ValueError past the handler -> the pump died.
                if session.humanize_jitter:
                    delay_ms = random.uniform(*_clamp_delay_range(session.delay_range_ms))
                    if delay_ms > 0:
                        time.sleep(delay_ms / 1000.0)
                ok = self._dispatch_event(info["page"], session, event)
                info["total"] = int(info.get("total", 0)) + int(bool(ok))
            except Exception as exc:
                logger.warning("sync mirror failed for %s: %s", worker_id, exc)
        session.total_replicated_events += 1

    # ------------------------------------------------------ worker attachments
    def _ensure_worker_pages(
        self, session: SynchronizerSession, worker_ids: list[str], browser: Any = None
    ) -> dict[str, dict[str, Any]]:
        """Attach one Playwright page per worker (cached, lazily reconnected).

        The cache lives ON THE SESSION (hunt S-01): a stuck old pump cleaning
        up late must never touch the new session's pages.
        """
        worker_pages = session.worker_pages
        # Audit R3-round2: the cache is checked first — if every page is alive,
        # playwright is not needed at all (the import used to run every time and fail
        # where the dependency is not installed, even though no work was required).
        need_attach = [
            worker_id
            for worker_id in worker_ids
            if not (worker_pages.get(worker_id) and self._page_alive(worker_pages[worker_id]))
        ]
        if not need_attach:
            return {wid: worker_pages[wid] for wid in worker_ids if wid in worker_pages}

        # A-55: patched driver, default addBinding mode.
        from rebrowser_playwright.sync_api import sync_playwright

        if browser is None:
            # Lazily start a private Playwright driver only when some worker
            # actually needs attaching (keeps unit tests and read-only paths free).
            browser = sync_playwright().start()
            session.worker_pw_driver = browser
        for worker_id in worker_ids:
            info = worker_pages.get(worker_id)
            if info and self._page_alive(info):
                continue
            try:
                cdp_info = self.browser_launcher.get_cdp_info(worker_id)
                endpoint = cdp_info.get("http_endpoint") if isinstance(cdp_info, dict) else None
                if not endpoint or browser is None:
                    continue
                browser_obj = browser.chromium.connect_over_cdp(endpoint)
                contexts = browser_obj.contexts
                context = contexts[0] if contexts else browser_obj.new_context()
                page = context.pages[0] if context.pages else context.new_page()
                worker_pages[worker_id] = {
                    "browser": browser_obj,
                    "context": context,
                    "page": page,
                    "total": 0,
                }
            except Exception as exc:
                logger.warning("synchronizer: worker %s attach failed: %s", worker_id, exc)
                continue
        return dict(worker_pages)

    @staticmethod
    def _page_alive(info: dict[str, Any]) -> bool:
        try:
            page = info.get("page")
            if page is None:
                return False
            return not getattr(page, "is_closed", lambda: True)()
        except Exception:
            return False

    def _detach_workers(self, session: SynchronizerSession | None) -> None:
        """Close this session's worker pages and Playwright driver (S-01).

        Session-scoped: the late finally-block of a stuck old pump can only
        clean up its own session and never the pages of a new one.
        """
        if session is None:
            return
        for info in list(session.worker_pages.values()):
            for closer in (info.get("browser"),):
                if closer is not None:
                    try:
                        closer.close()
                    except Exception:
                        pass
        session.worker_pages = {}
        if session.worker_pw_driver is not None:
            try:
                session.worker_pw_driver.stop()
            except Exception:
                pass
            session.worker_pw_driver = None

    def _navigate_worker_sync(
        self, info: dict[str, Any] | None, worker_id: str, session: SynchronizerSession, url: str
    ) -> bool:
        """Navigate one worker page (blocking call, runs in a worker thread)."""
        if not info or not info.get("page"):
            return False
        try:
            # Audit R3-round2: the URL comes from the API/CLI. It used to go into
            # page.goto() as-is, i.e. file://, data: and javascript: were opened
            # in the worker browsers (the same check already existed in warmup/launch).
            from .browser_launcher import sanitize_launch_url

            target_url = sanitize_launch_url(url)
        except ValueError as exc:
            logger.warning("synchronizer navigate refused for %s: %s", worker_id, exc)
            return False
        try:
            if session.humanize_jitter:
                delay_ms = random.uniform(*_clamp_delay_range(session.delay_range_ms))
                if delay_ms > 0:
                    time.sleep(delay_ms / 1000.0)
            info["page"].goto(target_url, wait_until="domcontentloaded", timeout=45000)
            return True
        except Exception as exc:
            logger.warning("synchronizer navigate failed for %s: %s", worker_id, exc)
            return False

    # ------------------------------------------------------------ event dispatch
    def _dispatch_event(self, page: Any, session: SynchronizerSession, event: dict[str, Any]) -> bool:
        """Mirror one master gesture onto a worker page (sync Playwright)."""
        etype = str(event.get("type", ""))
        jitter = session.coordinate_jitter_px if session.humanize_jitter else 0
        # A-60: never send trusted input into a hidden document. A page
        # object that cannot answer the visibility probe at all (fakes in
        # unit tests) is allowed through — real Playwright pages always can.
        # The gate failures are counted on the session for observability.
        # A-65: the A-60 gate covers ALL replicated types — 'input' used to
        # bypass it and mutate the DOM value directly in a hidden document.
        if hasattr(page, "evaluate") and etype in ("click", "keydown", "scroll", "input"):
            try:
                if not _page_visible_and_focused(page):
                    session.dropped_events += 1
                    logger.debug("sync dispatch skipped (%s): worker document not visible/focused (A-60)", etype)
                    return False
            except Exception:
                pass
        try:
            if etype == "click":
                x, y = _jittered_point(float(event.get("x", 0)), float(event.get("y", 0)), jitter)
                button = str(event.get("button", "left"))
                # Anti-detect (audit F-13 / A-59): a click without a prior
                # mouse move is a "teleport click". The old walk was five
                # fixed linear steps from (0,0) every time; now the path
                # starts from this worker's LAST cursor position, curves
                # (quadratic Bezier), eases in-out and lands exactly.
                try:
                    start = session.cursor_positions.get(id(page), (0.0, 0.0))
                    path = _bezier_path(start, (float(x), float(y)), humanize=session.humanize_jitter)
                    for px, py in path:
                        page.mouse.move(px, py)
                        if session.humanize_jitter:
                            time.sleep(random.uniform(0.004, 0.016))
                    session.cursor_positions[id(page)] = (float(x), float(y))
                except Exception:
                    pass
                page.mouse.click(int(x), int(y), button=button if button in ("left", "right", "middle") else "left")
                return True
            if etype == "scroll":
                wx, wy = _jittered_point(float(event.get("x", 0)), float(event.get("y", 0)), jitter)
                before = page.evaluate("() => ({x: window.scrollX, y: window.scrollY})")
                page.evaluate(f"window.scrollTo({int(wx)}, {int(wy)})")
                after = page.evaluate("() => ({x: window.scrollX, y: window.scrollY})")
                return after != before
            if etype == "keydown":
                key = str(event.get("key", ""))
                if len(key) > 1 and key not in _KEY_PRESS_FALLBACK:
                    return False
                page.keyboard.press(key)
                return True
            if etype == "input":
                value = str(event.get("value", ""))
                # A-65: trusted keyboard input instead of a direct DOM
                # assignment (the old path produced no InputEvent and
                # isTrusted=false mutations a detector reads instantly).
                # The master already sends only the typed suffix.
                suffix = value[-8:] if len(value) > 8 else value
                if suffix:
                    page.keyboard.type(suffix, delay=random.randint(30, 90) if session.humanize_jitter else 0)
                return True
        except Exception as exc:
            logger.warning("sync dispatch %s failed: %s", etype, exc)
            return False
        return False

    def tile_active_windows(self, cols: int | None = None) -> bool:
        pids = []
        if self.current_session and self.current_session.active:
            target_ids = [self.current_session.master_profile_id, *self.current_session.worker_profile_ids]
            for pid_str in target_ids:
                pid = self.browser_launcher.profile_pids.get(pid_str)
                if pid:
                    pids.append(pid)
        else:
            pids = list(self.browser_launcher.profile_pids.values())
        return tile_windows_win32(pids, cols=cols)
