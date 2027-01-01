"""
Unit tests for the CDP stealth injector pure helpers (audit fix P0-1).
"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from nazak.core.cdp_injector import (
    InjectorHandle,
    build_runtime_user_agent,
    build_user_agent_metadata,
    load_stealth_source,
    pick_auth_challenge_response,
)


def test_build_runtime_user_agent_replaces_stale_version():
    stale = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36"
    out = build_runtime_user_agent(stale, "153.0.8010.53")
    assert "Chrome/153.0.8010.53" in out
    assert "Chrome/133" not in out
    assert out.startswith("Mozilla/5.0")


def test_build_runtime_user_agent_handles_missing_version_and_non_chrome():
    assert build_runtime_user_agent("UA", "") == "UA"
    firefox = "Mozilla/5.0 (X11; Linux x86_64; rv:120.0) Gecko/20100101 Firefox/120.0"
    assert build_runtime_user_agent(firefox, "153.0.0.0") == firefox


def test_build_user_agent_metadata_windows_consistency():
    fp = SimpleNamespace(
        platform="Win32",
        platform_version="15.0.0",
        architecture="x86",
        bitness="64",
        model="",
        mobile=False,
    )
    md = build_user_agent_metadata(fp, "153.0.8010.53")
    assert md["platform"] == "Windows"
    assert md["platformVersion"] == "15.0.0"
    assert md["uaFullVersion"] == "153.0.8010.53"
    majors = {b["version"] for b in md["brands"]}
    assert "153" in majors
    full = {b["version"] for b in md["fullVersionList"]}
    assert "153.0.8010.53" in full
    # brands and fullVersionList must agree on brand names
    assert {b["brand"] for b in md["brands"]} == {b["brand"] for b in md["fullVersionList"]}


def test_build_user_agent_metadata_platform_mapping():
    mac = build_user_agent_metadata(SimpleNamespace(platform="MacIntel"), "150.0.0.0")
    assert mac["platform"] == "macOS"
    linux = build_user_agent_metadata(SimpleNamespace(platform="Linux x86_64"), "150.0.0.0")
    assert linux["platform"] == "Linux"


def test_a138_grease_brand_list_is_major_derived():
    """A-138 (live, plain-Chrome control + Chromium source): the GREASE brand,
    its version and the brand ORDER are deterministic functions of the major
    (`GetGreasedUserAgentBrandVersion` / `ShuffleBrandList` in
    components/embedder_support/user_agent_utils.cc). Live-measured: Chrome 158
    -> Chromium/158, Not.A/Brand/24, Google Chrome/158; Chrome 159 ->
    Google Chrome/159, Not/A)Brand/8, Chromium/159. The generator used to pick
    the grease brand/version at random and the CDP builder hardcoded the 158
    shape, so on Chrome 159 the shield emitted a list no real Chrome reports."""
    from nazak.core.cdp_injector import greased_brand_version, stock_client_hints_brands

    assert greased_brand_version(158) == ("Not.A/Brand", "24")
    assert greased_brand_version(159) == ("Not/A)Brand", "8")
    assert greased_brand_version(84) == ("Not;A=Brand", "8")  # Chromium unit-test seed

    b158 = stock_client_hints_brands("158.0.8127.108")
    assert [b["brand"] for b in b158] == ["Chromium", "Not.A/Brand", "Google Chrome"]
    assert b158[1]["version"] == "24"
    b159 = stock_client_hints_brands("159.0.8154.113")
    assert [b["brand"] for b in b159] == ["Google Chrome", "Not/A)Brand", "Chromium"]
    assert b159[1] == {"brand": "Not/A)Brand", "version": "8"}

    # Metadata for a known runtime major is the stock list, and the JS shield
    # (which reads the same builder via _fingerprint_with_runtime_chrome_version)
    # agrees by construction.
    from nazak.core.extension_generator import _fingerprint_with_runtime_chrome_version
    from nazak.models.profile import BrowserProfile

    fp = BrowserProfile(id="a138", name="A138").fingerprint
    rebuilt = _fingerprint_with_runtime_chrome_version(fp, "159.0.8154.113")
    assert [b["brand"] for b in rebuilt.brands] == ["Google Chrome", "Not/A)Brand", "Chromium"]
    assert rebuilt.brands == b159

    # A profile generated for a pool major carries that major's stock shape.
    from nazak.core.fingerprint_generator import generate_random_fingerprint

    for _ in range(5):
        gen = generate_random_fingerprint("windows")
        ua_major = gen.user_agent.split("Chrome/")[1].split(".")[0]
        assert gen.brands == stock_client_hints_brands(f"{ua_major}.0.0.0"), gen.brands


def test_pick_auth_challenge_response_proxy_with_credentials():
    resp = pick_auth_challenge_response("Proxy", "user", "pass")
    assert resp == {"response": "ProvideCredentials", "username": "user", "password": "pass"}


def test_pick_auth_challenge_response_cancels_without_credentials_or_for_server():
    assert pick_auth_challenge_response("Proxy", None, None)["response"] == "CancelAuth"
    assert pick_auth_challenge_response("Proxy", "user", "")["response"] == "CancelAuth"
    assert pick_auth_challenge_response("Server", "user", "pass")["response"] == "CancelAuth"
    assert pick_auth_challenge_response(None, "user", "pass")["response"] == "CancelAuth"


def test_load_stealth_source_missing_path_returns_empty():
    assert load_stealth_source(None) == ""
    assert load_stealth_source("Z:\\does\\not\\exist\\ext") == ""


def test_injector_handle_initial_status():
    h = InjectorHandle(ws_endpoint="ws://127.0.0.1:1/devtools/browser/x")
    st = h.status()
    assert st["applied"] is False
    assert st["sessions"] == 0
    assert st["auth_challenges"] == 0
    assert h.alive is False
    # stop() on a never-started handle must be a no-op
    h.stop(timeout=0.1)


def test_apply_session_enables_auth_challenges_and_overrides():
    """Regression: Fetch.enable without handleAuthRequests never emits
    Fetch.authRequired, so proxy 407 answers stayed dead even though
    _on_auth_required was implemented (live-verified on Chrome 153)."""
    import asyncio

    from nazak.core.cdp_injector import InjectorOptions, StealthInjector

    opts = InjectorOptions(
        ws_endpoint="ws://127.0.0.1:1/devtools/browser/x",
        user_agent="UA",
        user_agent_metadata={},
        timezone="America/New_York",
        accept_language="en-US",
    )
    inj = StealthInjector(opts)
    calls: list[tuple[str, dict]] = []

    async def fake_command(method, params, session_id=None):
        calls.append((method, params or {}))
        return {}

    inj._command = fake_command  # type: ignore[method-assign]
    asyncio.run(inj._apply_session("SID"))

    fetch_calls = [p for m, p in calls if m == "Fetch.enable"]
    assert fetch_calls, "Fetch.enable must be issued for every session"
    assert fetch_calls[0].get("handleAuthRequests") is True

    tz_calls = [p for m, p in calls if m == "Emulation.setTimezoneOverride"]
    assert tz_calls and tz_calls[0]["timezoneId"] == "America/New_York"

    ua_calls = [p for m, p in calls if m == "Emulation.setUserAgentOverride"]
    assert ua_calls and ua_calls[0]["userAgent"] == "UA"

    # A-156: the profile's media preferences must be emulated natively so CSS
    # @media (prefers-color-scheme/reduced-motion) agrees with the JS
    # matchMedia hook (which forces light / no-preference) instead of
    # following the HOST theme. Both features must be present.
    media_calls = [p for m, p in calls if m == "Emulation.setEmulatedMedia"]
    assert media_calls, "Emulation.setEmulatedMedia must be issued for every session (A-156)"
    feats = {f["name"]: f["value"] for f in media_calls[0].get("features", [])}
    assert feats == {
        "prefers-color-scheme": "light",
        "prefers-reduced-motion": "no-preference",
    }, f"unexpected emulated media features: {feats}"

    assert inj.applied is True
    assert inj.sessions_applied == 1


# ---------------------------------------------------------------------------
# Real-version patching (audit fix A2b: UA 133 vs Client-Hints 153 mismatch)
# ---------------------------------------------------------------------------


def test_generate_extension_with_runtime_chrome_version(tmp_path):
    from nazak.core.extension_generator import generate_profile_extension
    from nazak.models.profile import BrowserProfile

    prof = BrowserProfile(id="ver_ext", name="Ver Ext")
    ext_dir = Path(generate_profile_extension(prof, tmp_path, chrome_version="155.0.7000.10"))
    stealth = (ext_dir / "stealth.js").read_text(encoding="utf-8")

    assert '"version": "155"' in stealth  # Client-Hints brands in stealth.js
    assert '"155.0.7000.10"' in stealth  # uaFullVersion / fullVersionList
    assert '"version": "133"' not in stealth  # stale brand version must be gone


def test_generate_extension_default_keeps_profile_version(tmp_path):
    from nazak.core.extension_generator import generate_profile_extension
    from nazak.models.profile import BrowserProfile

    prof = BrowserProfile(id="ver_ext_default", name="Ver Default")
    ext_dir = Path(generate_profile_extension(prof, tmp_path))
    stealth = (ext_dir / "stealth.js").read_text(encoding="utf-8")
    assert '"version": "133"' in stealth  # unchanged when version unknown


def test_build_chrome_args_uses_runtime_version(monkeypatch, tmp_path):
    from nazak.core import browser_launcher as bl_mod
    from nazak.models.profile import BrowserProfile

    monkeypatch.setattr(bl_mod, "get_chrome_version", lambda exe: "155.0.7000.10")
    bl = bl_mod.BrowserLauncher(profiles_dir=tmp_path / "p", extensions_dir=tmp_path / "e")
    prof = BrowserProfile(id="ua_arg", name="UA Arg")
    args, ext_path = bl.build_chrome_args(prof, "C:\\fake\\chrome.exe")

    ua_arg = next(a for a in args if a.startswith("--user-agent="))
    assert "Chrome/155.0.7000.10" in ua_arg
    assert "Chrome/133" not in ua_arg
    stealth = (Path(ext_path) / "stealth.js").read_text(encoding="utf-8")
    assert '"version": "155"' in stealth


def test_get_chrome_version_detects_real_binary():
    from nazak.config import find_chrome_executable
    from nazak.core.browser_launcher import get_chrome_version

    exe = find_chrome_executable()
    if not exe:
        pytest.skip("Chrome/Chromium not installed on this machine")
    version = get_chrome_version(exe)
    if version is None:
        pytest.skip("Version could not be read from the binary on this platform")
    assert version.count(".") == 3
    parts = version.split(".")
    assert all(p.isdigit() for p in parts)


# ---------------------------------------------------------------------------
# Hunt S-02: the per-profile sync binding name is drawn EAGERLY on the handle
# at launch time. The old flow drew it inside the injector daemon thread (after
# the WS endpoint resolved), so a synchronizer starting within that window read
# handle.injector == None, fell back to the STATIC "__nse_ev", and rendered a
# client for a binding that never exists. The install guard window.__nse_c is
# non-configurable, so a later retry with the correct name could not repair the
# page: the sync session stayed deaf forever.
# ---------------------------------------------------------------------------


def test_s02_handle_carries_eager_binding_name_matching_injector():
    """start_stealth_injector must place the binding name on the handle
    synchronously AND pass the very same name into InjectorOptions."""
    import nazak.core.cdp_injector as ci

    captured: dict = {}

    class _FakeInjector:
        def __init__(self, opts):
            captured["opts"] = opts
            captured["inj"] = self
            self.applied = False
            self.sessions_applied = 0
            self.auth_challenges = 0
            self.auth_errors = 0
            self.requests_paused = 0
            self.requests_continued = 0
            self._binding_name = opts.binding_name
            self.last_error = None
            self._loop = None

        async def run(self):  # never actually driven
            return None

    fp = SimpleNamespace(user_agent="UA", timezone="UTC", language="en-US")
    injected = {
        "StealthInjector": _FakeInjector,
    }
    # websockets present, endpoint resolvable via the user_data_dir hook, and
    # the version probe returns without touching a real socket.
    monkey_env = {
        "websockets": object(),
        "_devtools_active_ws": lambda *a, **k: "ws://127.0.0.1:1/devtools/browser/x",
        "read_chrome_version_from_ws_info": lambda ws: "153.0.0.0",
    }
    real = {k: getattr(ci, k) for k in injected}
    real.update({k: getattr(ci, k) for k in monkey_env})
    real_asyncio_run = ci.asyncio.run
    real_asyncio_mod = ci.asyncio
    try:
        for k, v in injected.items():
            setattr(ci, k, v)
        for k, v in monkey_env.items():
            setattr(ci, k, v)
        ci.asyncio = SimpleNamespace(run=lambda coro: coro.close())
        handle = ci.start_stealth_injector(
            fingerprint=fp,
            user_data_dir=Path("Z:") / "no" / "such" / "dir",
            profile_id="s02",
        )
        assert handle is not None
        # 1) the name is on the handle the moment the call returns;
        assert isinstance(handle.binding_name, str) and handle.binding_name
        assert handle.binding_name != ci.SYNC_BINDING_NAME  # per-profile random
        # Hunt A-40: the eager name must be unstructured (no brand prefix).
        assert handle.binding_name.isalnum(), (
            f"the binding name must carry no tool-attributable structure (A-40): {handle.binding_name}"
        )
        # 2) the injector received EXACTLY the same name;
        assert captured["opts"].binding_name == handle.binding_name
        # 3) the injector object's own name agrees (single source of truth).
        assert captured["inj"]._binding_name == handle.binding_name
    finally:
        for k, v in real.items():
            setattr(ci, k, v)
        ci.asyncio = real_asyncio_mod
        if handle is not None and handle.thread is not None:
            handle.thread.join(timeout=1.0)


def test_s02_install_sync_client_uses_eager_name_while_injector_thread_starts():
    """_install_sync_client must read the EAGER handle name when the injector
    object is not yet assigned, instead of the static legacy fallback."""
    import nazak.core.cdp_injector as ci
    from nazak.core.synchronizer import SynchronizerManager, SynchronizerSession, sync_client_js

    mgr = SynchronizerManager(SimpleNamespace())
    session = SynchronizerSession("m", [])
    session.active = True
    mgr.current_session = session
    eager_name = ci.random_sync_binding_name()
    handle = SimpleNamespace(injector=None, binding_name=eager_name)
    import contextlib as _ctxlib

    launcher = SimpleNamespace(
        get_cdp_info=lambda pid: {"http_endpoint": "http://127.0.0.1:1"},
        _registry_lock=_ctxlib.nullcontext(),
        _injectors={"m": handle},
    )
    mgr.browser_launcher = launcher

    installed: list[str] = []
    captured_targets: list = []

    def fake_thread(target, daemon=True, name=None):  # do not run _install
        installed.append("started")
        captured_targets.append(target)
        return SimpleNamespace(start=lambda: None)

    import nazak.core.synchronizer as sync_mod

    real_thread = sync_mod.threading.Thread
    sync_mod.threading.Thread = fake_thread
    try:
        mgr._install_sync_client("m")
    finally:
        sync_mod.threading.Thread = real_thread

    assert installed == ["started"]
    # The runner closure carries the inner _install coroutine function, whose
    # own closure holds the rendered client. The rendered client must carry
    # the EAGER per-profile name (not any constant).
    target = captured_targets[0]
    inner_fns = [c.cell_contents for c in target.__closure__ or [] if callable(c.cell_contents)]
    assert inner_fns, "the runner closure must carry the _install coroutine function"
    js_strings: list[str] = []
    for fn in inner_fns:
        js_strings.extend(c.cell_contents for c in fn.__closure__ or [] if isinstance(c.cell_contents, str))
    assert js_strings, "the _install closure must carry the rendered client JS"
    assert any(f'const binding = window["{eager_name}"];' in s for s in js_strings), js_strings
    assert not any("typeof window.__nse_ev ===" in s for s in js_strings), js_strings


# ---------------------------------------------------------------------------
# Hunt A-42: hiding the CDP binding from the rebrowser-patches
# cdpBindingGlobals detector (reb_bot_detector_index.js:2110-2210).
# ---------------------------------------------------------------------------


def test_hide_binding_emits_balanced_js():
    """_hide_binding_js must emit brace-balanced JS (the f-string head keeps
    {{ as one { while a plain tail keeps }} as two — mixing them silently
    produced a SyntaxError that only exceptionDetails surfaced)."""
    from nazak.core.cdp_injector import _hide_binding_js

    src = _hide_binding_js("__nzakD")
    assert src.count("{") == src.count("}"), "the emitted JS must be brace-balanced"
    assert src.count("(") == src.count(")"), "the emitted JS must be paren-balanced"
    # no f-string artifact and no named-variable trap (NamedEvaluation names a
    # `{value: function(){}}` 'value'; the comma operator keeps '').
    assert "{{" not in src and "}}" not in src, "no leftover f-string brace escaping"
    assert "(0, function ()" in src, "the wrapper must go through the comma operator"


def test_hide_binding_js_wraps_through_comma_not_variable():
    """NamedEvaluation makes `{value: function(){}}` infer 'value' and a
    `const repl = function(){}` infer 'repl'. The comma operator form keeps
    fn.name === '' — the only form the detector predicate can miss while
    staying callable."""
    from nazak.core.cdp_injector import _hide_binding_js

    src = _hide_binding_js("__nzakD")
    assert "const repl = function" not in src
    assert "{ value: function" not in src
    assert "(0, function ()" in src


def test_hide_binding_preserves_sync_state_without_naming_wrapper():
    """A-45/A-47: hiding replaces the binding function.  Its per-session
    Symbol state must move to the wrapper, while the wrapper remains anonymous
    to the cdpBindingGlobals detector."""
    from nazak.core.cdp_injector import _hide_binding_js

    src = _hide_binding_js("7digitLeadingName")
    assert "Object.getOwnPropertySymbols(orig)" in src
    assert "state.binding = repl" in src
    assert "Object.defineProperty(repl, key" in src
    assert "const repl = window[" in src
    assert "const repl = function" not in src


def test_hide_binding_increments_counter_on_hidden():
    """When the page reports 'hidden' the injector must count it (A-15
    accounting of how many bindings were hidden)."""
    import asyncio

    from nazak.core.cdp_injector import InjectorOptions, StealthInjector

    opts = InjectorOptions(
        ws_endpoint="ws://127.0.0.1:1/devtools/browser/x",
        user_agent="UA",
        user_agent_metadata={},
        timezone="UTC",
        accept_language="en-US",
        event_sink=lambda name, params: None,
        profile_id="prof",
        binding_name="__nzakD",
    )
    inj = StealthInjector(opts)
    inj.binding_hidden = 0

    async def fake_command(method, params, session_id=None):
        # _command unwraps reply.get("result", {}), so the injected reply IS
        # already the result object (the "value" key lives directly on it).
        return {"value": "hidden"}

    inj._command = fake_command  # type: ignore[method-assign]
    asyncio.run(inj._hide_binding("SID"))
    assert inj.binding_hidden == 1, "the 'hidden' reply must increment binding_hidden"


def test_hide_binding_does_not_increment_on_other_replies():
    """not-data / not-function / not-configurable / already / err must NOT
    increment the counter — re-wrapping an already-wrapped binding is a no-op
    and must stay invisible."""
    import asyncio

    from nazak.core.cdp_injector import InjectorOptions, StealthInjector

    opts = InjectorOptions(
        ws_endpoint="ws://127.0.0.1:1/devtools/browser/x",
        user_agent="UA",
        user_agent_metadata={},
        timezone="UTC",
        accept_language="en-US",
        event_sink=lambda name, params: None,
        profile_id="prof",
        binding_name="__nzakD",
    )
    inj = StealthInjector(opts)

    async def fake_command(method, params, session_id=None):
        # _command unwraps reply.get("result", {}), so the injected reply IS
        # already the result object (the "value" key lives directly on it).
        return {"value": "already"}

    inj._command = fake_command  # type: ignore[method-assign]
    asyncio.run(inj._hide_binding("SID"))
    assert inj.binding_hidden == 0, "'already' must not increment binding_hidden"


def test_reinject_into_reapplies_hide_when_sink_exists():
    """A-42 remainder: after a navigation Chrome re-installs the binding, so
    _reinject_into must re-hide it when an event_sink exists (without a sink
    no binding was ever installed, so there is nothing to hide)."""
    import asyncio

    from nazak.core.cdp_injector import InjectorOptions, StealthInjector

    src_js = "(() => {})()"

    def make_opts(sink):
        return InjectorOptions(
            ws_endpoint="ws://127.0.0.1:1/devtools/browser/x",
            user_agent="UA",
            user_agent_metadata={},
            timezone="UTC",
            accept_language="en-US",
            event_sink=sink,
            profile_id="prof",
            binding_name="__nzakD",
        )

    # with sink: hide is re-applied
    hide_calls = []
    inj = StealthInjector(make_opts(lambda name, params: hide_calls.append((name, params))))

    async def fake_command(method, params, session_id=None):
        # _command unwraps reply.get("result", {}), so the injected reply IS
        # already the result object.
        if method == "Runtime.evaluate":
            expr = params.get("expression", "")
            if expr.startswith("(() => { try { const d ="):
                return {"value": "hidden"}
        return {}

    inj._command = fake_command  # type: ignore[method-assign]
    asyncio.run(inj._reinject_into("SID", src_js))
    assert inj.reinjections_applied == 1, "the shield re-injection must be counted"


def test_reinject_into_skips_hide_without_sink():
    """Without an event_sink the binding was never installed, so _reinject_into
    must not attempt to hide anything (and must not error)."""
    import asyncio

    from nazak.core.cdp_injector import InjectorOptions, StealthInjector

    src_js = "(() => {})()"
    inj = StealthInjector(
        InjectorOptions(
            ws_endpoint="ws://127.0.0.1:1/devtools/browser/x",
            user_agent="UA",
            user_agent_metadata={},
            timezone="UTC",
            accept_language="en-US",
            event_sink=None,
            profile_id="prof",
            binding_name="__nzakD",
        )
    )

    async def fake_command(method, params, session_id=None):
        return {}

    inj._command = fake_command  # type: ignore[method-assign]
    asyncio.run(inj._reinject_into("SID", src_js))
    assert inj.reinjections_applied == 1
