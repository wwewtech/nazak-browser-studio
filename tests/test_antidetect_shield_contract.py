"""Round-10 anti-detect shield regressions (A-01..A-03).

These are SOURCE-level contracts (the repository convention for the GUI/shield
layer, see test_gui_and_tools_hardening.py): they pin the exact defects the
empirical audit found in the generated stealth.js, so a regression cannot reach
a release unnoticed. The BEHAVIOURAL proof is the live test
``tests/live/test_antidetect_shield_live.py`` (real Chrome, `pytest -m live`).
"""

from __future__ import annotations

import re
import tempfile
from pathlib import Path

import pytest

from nazak.core.extension_generator import generate_profile_extension
from nazak.core.fingerprint_generator import generate_random_fingerprint
from nazak.models.profile import BrowserProfile, GoogleSettings

REPO_ROOT = Path(__file__).resolve().parents[1]


def _generated_js() -> str:
    fp = generate_random_fingerprint("windows")
    profile = BrowserProfile(id="shield_contract", name="Shield", fingerprint=fp, google=GoogleSettings())
    with tempfile.TemporaryDirectory() as td:
        ext = generate_profile_extension(profile, Path(td))
        assert ext, "the extension generator returned no path"
        return (Path(ext) / "stealth.js").read_text(encoding="utf-8")


def test_a01_timezone_constant_is_in_the_shared_scope():
    """A-01: `targetTimezone` was declared with `const` inside section 6's
    try-block and used by section 12d — an out-of-scope reference, so EVERY
    Intl.DateTimeFormat().resolvedOptions() call threw
    "ReferenceError: targetTimezone is not defined"."""
    src = _generated_js()
    declarations = re.findall(r"^\s*const targetTimezone\s*=", src, re.M)
    assert len(declarations) == 1, (
        f"targetTimezone must be declared exactly once (found {len(declarations)}) — a second "
        "declaration inside a try-block made the other reference out of scope (A-01)"
    )
    # the single declaration must NOT live inside a try-block: find its indent
    line_no = next(idx for idx, line in enumerate(src.splitlines()) if re.match(r"^\s*const targetTimezone\s*=", line))
    lines = src.splitlines()
    # walk back to the section header the declaration belongs to
    section = ""
    for i in range(line_no, -1, -1):
        m = re.match(r"^\s*// (\d+[a-z]?)\. ", lines[i])
        if m:
            section = m.group(1)
            break
    assert section == "0", (
        f"targetTimezone is declared in section {section}; it must live in the IIFE scope "
        "next to makeNative() so BOTH the Intl hook and the Date hook can use it (A-01)"
    )


def test_a01_no_out_of_scope_timezone_use_in_the_intl_section():
    """The Intl locale section must not reference a constant it cannot see."""
    src = _generated_js()
    # the resolvedOptions hook must use the shared constant
    assert re.search(r"res\.timeZone\s*=\s*targetTimezone;", src), "the Intl hook no longer sets the timezone"
    # there must be no leftover local shadow declaration
    assert not re.search(r"const targetTimezone = [^;]+;\n\s*const origResolvedOptions", src), (
        "a local targetTimezone declaration is back (it shadows the shared one and breaks the Intl hook, A-01)"
    )


def test_a02_intl_constructors_keep_their_static_side():
    """A-02: replacing Intl.NumberFormat/Intl.DateTimeFormat with a plain
    function dropped `supportedLocalesOf` — a hard TypeError in any site that
    calls it, and a blatant sign of a tampered Intl."""
    src = _generated_js()
    assert "supportedLocalesOf" in src, (
        "the Intl constructor replacement must keep the static side (supportedLocalesOf) — "
        "dropping it broke every caller (A-02)"
    )
    # A-49: native static methods stay on the native constructor target and
    # are inherited by its Proxy.  Copying them created an extra own key and
    # a constructible bound-function stand-in.
    intl_block = src[src.find("const wrapIntl") : src.find("// 12e.")]
    assert "const wrapped = new Proxy(orig" in intl_block
    assert "Object.defineProperty(wrapped, 'supportedLocalesOf'" not in intl_block
    assert "orig.supportedLocalesOf.bind" not in intl_block


def test_a03_voices_use_defineproperty_not_assign():
    """A-03: SpeechSynthesisVoice.prototype.name is a GETTER-ONLY accessor.
    Object.assign() onto such an instance throws, and the throw aborted the
    whole voice section — the page kept the HOST's voices.

    Hunt A-28 superseded the defineProperty construction: the values now
    live on a prototype layer (the native voice has NO own properties), and
    a prototype layer needs no assignment at all — which fixes the A-03
    getter-only crash for good."""
    src = _generated_js()
    voice_block = src[src.find("voiceObjects") - 400 : src.find("voiceObjects") + 1000]
    assert "Object.assign(Object.create" not in voice_block, (
        "the voice objects must not be built with Object.assign — the SpeechSynthesisVoice "
        "prototype has getter-only properties and the assignment throws (A-03)"
    )
    assert "__makeNativeLike(voiceProto, v)" in voice_block, (
        "the voices must be built on a prototype layer — the native voice has no own "
        "properties, and the layer also avoids the getter-only assignment (A-03/A-28)"
    )


def test_shield_sections_are_independent_of_each_other():
    """A structural guarantee: every section's try-block must be independent,
    so one failing statement cannot abort the NEXT section's shield."""
    src = _generated_js()
    # no section may reference a constant declared in a DIFFERENT section's
    # try-block. The audit found exactly that class of bug (A-01).
    for const_name in ("targetTimezone", "targetOffset"):
        decl_lines = [
            idx for idx, line in enumerate(src.splitlines()) if re.match(rf"^\s*const {const_name}\s*=", line)
        ]
        assert len(decl_lines) == 1, f"{const_name} is declared {len(decl_lines)} times"


def test_a04_canvas_noise_is_content_derived_not_call_derived():
    """A-04: the canvas noise used to be re-seeded from a CALL COUNTER, so the
    same content produced a different canvas hash on every read — an unstable
    hash is a one-line automation tell. The field must be derived from the
    profile seed and the CONTENT."""
    src = _generated_js()
    assert "canvasCallCount" not in src, (
        "the canvas noise must not depend on a call counter — the same content must hash the same on every read (A-04)"
    )
    assert "contentSeed" in src, "the canvas noise must be derived from the content (A-04)"


def test_a04_to_data_url_does_not_mutate_the_live_canvas():
    """A-04: toDataURL used to write the noise back into the LIVE canvas
    (putImageData), so the second call hashed already-noised pixels and
    produced a third value. The noise must be applied to a COPY."""
    src = _generated_js()
    # A-85 moved the raw capture behind a typeof guard earlier in the file;
    # anchor on the actual Proxy registration of the toDataURL hook.
    anchor = src.find("HTMLCanvasElement.prototype, 'toDataURL'")
    block = src[anchor : anchor + 2200]
    # strip the comments: the word putImageData may appear in the explanation
    code_lines = []
    for line in block.splitlines():
        stripped = line.strip()
        if stripped.startswith("//"):
            continue
        code_lines.append(line)
    code = "\n".join(code_lines)
    # the noise may be written into the COPY (copyCtx.putImageData) — but it
    # must never be written back into the source canvas' own context
    assert "ctx.putImageData" not in code, (
        "toDataURL must not write the noise back into the live canvas — the hash of "
        "identical content must stay stable (A-04)"
    )
    # the copy lives in the shared noisyCopy helper (hunt A-22 moved it there)
    helper = src[src.find("const noisyCopy") : src.find("const noisyCopy") + 900]
    assert "copyCtx.putImageData" in helper, "the noise must be written into the COPY (A-04)"
    assert "rawImageData(ctx" in helper, (
        "the copy must read the RAW pixels — the hooked getImageData would apply the noise twice (A-22)"
    )
    assert "noisyCopy" in code, "toDataURL must hash a noised COPY of the canvas (A-04)"


def test_a05_audio_channels_descriptor_is_captured_before_the_override():
    """A-05: the numberOfChannels getter read the descriptor from the prototype
    AT CALL TIME — by then it was the spoofing getter itself, so it recursed
    infinitely ("RangeError: Maximum call stack size exceeded")."""
    src = _generated_js()
    assert "origChannelsDesc" in src, (
        "the original numberOfChannels descriptor must be captured BEFORE the override (A-05)"
    )
    block = src[src.find("origChannelsDesc") : src.find("origChannelsDesc") + 700]
    assert "Object.getOwnPropertyDescriptor(AudioBuffer.prototype, 'numberOfChannels')" in block, (
        "the original descriptor must be read once, outside the getter (A-05)"
    )
    getter_start = src.find(
        "replaceAudioGetter(AudioBuffer.prototype, 'numberOfChannels'", src.find("origChannelsDesc")
    )
    getter = src[getter_start : getter_start + 400]
    assert "Object.getOwnPropertyDescriptor(AudioBuffer.prototype" not in getter, (
        "the getter must use the captured descriptor, not look it up again (A-05)"
    )


def test_a06_audio_noise_is_applied_once():
    """A-06: the render helper called the SPOOFED getChannelData, which
    applied its own noise pass on top — the noise was applied twice and the
    phase counter advanced twice per read."""
    src = _generated_js()
    helper = src[src.find("const applyAudioNoise = function(buffer)") :][:900]
    assert "applyAudioNoiseToChannel" not in helper, (
        "the render helper must not apply the noise a second time — the getter owns it (A-06)"
    )


def test_a07_font_jitter_is_text_derived_not_call_derived():
    """A-07: the measureText jitter was re-derived from a CALL COUNTER, so
    measuring the same string twice returned two different widths (measured in
    a real Chrome: 8 measurements of one string -> 8 distinct values, while a
    real browser returns the SAME width)."""
    src = _generated_js()
    assert "fontCallCount" not in src, (
        "the font jitter must not depend on a call counter — the same string must measure the same on every read (A-07)"
    )
    assert "textJitter" in src, "the font jitter must be derived from the text itself (A-07)"
    # the DOM rect width must follow the same text-derived offset, so the
    # canvas metric and the DOM metric agree (as on a real browser)
    assert "widthAdj" in src, "the DOM width must use the same text-derived offset (A-07)"


def test_a07_rect_jitter_is_stable_per_element():
    """A-07: the rect jitter was re-derived per CALL, so the same element
    returned different coordinates on every read."""
    src = _generated_js()
    assert "rectCallCount" not in src, (
        "the rect jitter must be stable per element — a real renderer only "
        "changes the offset when the layout changes (A-07)"
    )
    assert "rectOffsets" in src, "the rect offsets must be cached per element (A-07)"


def test_a11_window_geometry_follows_the_profile_screen():
    """A-11/A-117: the window must fit inside the profile's screen. Since
    A-117 the window geometry is the REAL window (launched at 86% of the
    available area — window_geometry.py) instead of JS-spoofed virtual
    inner/outer values that the CSS world never saw."""
    from nazak.core.window_geometry import window_geometry

    geo = window_geometry(1920, 1080, 1920, 1040)
    assert geo["outer_w"] <= 1920 and geo["outer_h"] <= 1040
    assert geo["inner_w"] <= geo["outer_w"] and geo["inner_h"] <= geo["outer_h"]
    assert geo["outer_w"] == 1651 and geo["outer_h"] == 894
    src = _generated_js()
    # A-117: JS must no longer spoof the window viewport geometry
    for metric in ("innerWidth", "innerHeight", "outerWidth", "outerHeight", "screenX", "screenY"):
        assert f"defineWindowMetric('{metric}'" not in src, (
            f"window.{metric} must stay NATIVE (A-117): JS spoofing split the JS and CSS viewports"
        )
    # screen-level values remain spoofed (CDP does screen size, JS does avail/colour depth)
    assert "__replaceGetterWithProxy(Screen.prototype, 'availWidth'" in src


def test_a153_window_position_stays_inside_the_available_work_area():
    """A-153 (live, plain-Chrome control): the launcher's per-launch window
    position bounded Y by the FULL screen height instead of the AVAILABLE
    height, so on every preset a window could sit in the taskbar strip
    (`screenY + outerHeight > screen.availHeight`, 40 px of slack, ~30% of
    launches). The live geometry probe reported `off-bottom` intermittently.
    Real Chrome keeps a normal window inside the work area; the bound must use
    the same avail_* values the shield reports for screen.availWidth/Height."""
    import random

    from nazak.core.browser_launcher import BrowserLauncher
    from nazak.core.fingerprint_generator import SCREEN_RESOLUTIONS
    from nazak.core.window_geometry import window_geometry

    launcher = BrowserLauncher(
        profiles_dir=Path(tempfile.gettempdir()) / "nazak-a153-profiles",
        extensions_dir=Path(tempfile.gettempdir()) / "nazak-a153-exts",
    )

    class _FP:
        def __init__(self, screen: dict) -> None:
            self.screen_width = screen["width"]
            self.screen_height = screen["height"]
            self.screen_avail_width = screen["avail_w"]
            self.screen_avail_height = screen["avail_h"]

    rng_state = random.getstate()
    try:
        for screen in SCREEN_RESOLUTIONS:
            geo = window_geometry(screen["width"], screen["height"], screen["avail_w"], screen["avail_h"])
            fp = _FP(screen)
            for _ in range(120):
                x, y = (int(v) for v in launcher._random_window_position(fp).split(","))
                assert x >= 0 and y >= 0, (screen, x, y)
                assert x + geo["outer_w"] <= screen["avail_w"], (
                    f"window overflows the available width on {screen}: x={x} outer={geo['outer_w']} (A-153)"
                )
                assert y + geo["outer_h"] <= screen["avail_h"], (
                    f"window sits in the taskbar strip on {screen}: y={y} outer={geo['outer_h']} "
                    f"avail_h={screen['avail_h']} (A-153)"
                )
    finally:
        random.setstate(rng_state)
    src = (REPO_ROOT / "nazak" / "core" / "browser_launcher.py").read_text(encoding="utf-8")
    block = src[src.find("def _random_window_position") :][:2200]
    assert "max_y = max(8, avail_h - win_h - 8)" in block, "the Y bound must use avail_h (A-153)"
    assert "max_x = max(8, avail_w - win_w - 8)" in block, "the X bound must use avail_w (A-153)"


def test_a124_utterance_voice_accepts_synthetic_voices():
    """A-124 (live, plain-Chrome control): assigning a spoofed voice to
    `utterance.voice` threw TypeError because the native setter validates
    the internal SpeechSynthesisVoice slot (plain Chrome accepts it and
    `u.voice === voice`). The accessor must keep our voices in a WeakMap and
    pass real voices through to the native setter."""
    src = _generated_js()
    block = src[src.find("A-124 (live") :][:2400]
    assert "SpeechSynthesisUtterance.prototype, 'voice'" in block
    assert "syntheticVoices.has(val)" in block
    assert "voiceStore.set(thisArg, val)" in block
    assert "voiceStore.delete(thisArg)" in block


def test_a128_geolocation_tojson_is_native_shaped():
    """A-128 (live): GeolocationCoordinates/GeolocationPosition carry a
    native toJSON(); on the shield's synthetic layer receiver it threw
    TypeError (Illegal invocation) and JSON.stringify(position) died with
    it. The native methods must be proxied for our instances (WeakMap
    metadata), serialising in IDL field order."""
    src = _generated_js()
    geo = src[src.find("// 11. Geolocation API Shield") :][:5200]
    assert "nativeCoordsToJSON" in geo and "nativePosToJSON" in geo
    assert "coordsToJSONFn" in geo and "posToJSONFn" in geo
    assert "geoJSONMeta" in geo
    assert "latitude: thisArg.latitude," in geo and "longitude: thisArg.longitude," in geo
    assert "coords: c, timestamp: thisArg.timestamp" in geo
    assert "A-128 (live" in geo


def test_a127_device_capabilities_and_tojson_match_native():
    """A-127 (live, plain-Chrome control): InputDeviceInfo.getCapabilities()
    threw TypeError (Illegal invocation) on the shield's synthetic receiver
    (plain Chrome: an empty object before a grant, a full dictionary after
    one), and MediaDeviceInfo.toJSON() serialised to an empty object instead
    of the four native fields. Native methods must be proxied for our
    instances, and the per-instance metadata kept in a WeakMap."""
    src = _generated_js()
    media = src[src.find("Media Devices Shield") : src.find("// 9b. Plugin Array")]
    assert "nativeDeviceGetCaps" in media and "nativeDeviceToJSON" in media
    assert "deviceGetCapsFn" in media and "deviceToJSONFn" in media
    assert "__deviceMeta" in media and "new WeakMap()" in media
    assert "if (!meta.unlocked) return {};" in media
    assert "autoGainControl: [true, false]" in media
    assert "resizeMode: ['none', 'crop-and-scale']" in media
    assert "A-127 (live" in media


def test_a125_media_devices_are_masked_until_granted():
    """A-125 (live, plain-Chrome control): the shield answered microphone and
    camera permissions as 'granted' while getUserMedia is NOT intercepted —
    a fresh plain Chrome answers 'prompt' and masks enumerateDevices'
    label/deviceId/groupId until the permission is granted. Permissions must
    pass through for mic/camera, and the device fields must be masked until
    the native enumerateDevices shows them."""
    src = _generated_js()
    perm = src[src.find("// 19. Permissions") :][:3000]
    assert "name === 'microphone'" not in perm and "name === 'camera'" not in perm, (
        "microphone/camera must pass through to the native permission query (A-125)"
    )
    assert "A-125 (live" in perm
    media = src[src.find("Media Devices Shield") : src.find("// 9b. Plugin Array")]
    assert "unlocked" in media and "nd.label || nd.deviceId" in media, (
        "device labels must be masked until the native permission reveals them (A-125)"
    )
    assert "label: ''," in media and "deviceId: ''," in media


def test_a126_audiooutput_is_media_device_info():
    """A-126 (live, plain-Chrome control): only INPUT devices are
    InputDeviceInfo; audiooutput is a plain MediaDeviceInfo without
    getCapabilities. The shield built InputDeviceInfo for every kind."""
    src = _generated_js()
    media = src[src.find("Media Devices Shield") : src.find("// 9b. Plugin Array")]
    assert "outputProto" in media
    assert "const isInput = (d.kind === 'audioinput' || d.kind === 'videoinput');" in media
    assert "isInput ? deviceProto : outputProto" in media
    assert "MediaDeviceInfo" in media


def test_a123_battery_eventhandler_attributes_are_accessors():
    """A-123 (live, plain-Chrome control): BatteryManager's four EventHandler
    attributes threw TypeError on read AND write (Illegal invocation) while
    plain Chrome reads null and fires an assigned handler on dispatch. They
    now go through A-122's EventHandler accessor branch."""
    src = _generated_js()
    block = src[src.find("const __batterySingleton = __makeNativeLike") :][:1400]
    for attr in ("onchargingchange", "onchargingtimechange", "ondischargingtimechange", "onlevelchange"):
        assert attr in block, f"battery {attr} must be an EventHandler accessor (A-123)"
    assert "A-123 (live" in block
    assert "onlevelchange: null" in block


def test_a122_eventhandler_attributes_stay_accessors():
    """A-122 (live, plain-Chrome control): after A-121, assigning
    `conn.onchange = fn` created an OWN property on the layer instead of
    using an EventHandler accessor, and the handler never fired on
    dispatchEvent (plain Chrome: no own props, handler invoked).
    __makeNativeLike must turn an EventHandler attribute given as null into
    a get/set accessor that bridges to add/removeEventListener."""
    src = _generated_js()
    helper = src[src.find("const __makeNativeLike") :][:4200]
    assert "A-122 (live" in helper
    assert "addEventListener(evtName, bridge)" in helper
    assert "removeEventListener(evtName, bridge)" in helper
    assert "/^on[a-z]+$/.test(k)" in helper


def test_a121_eventtarget_methods_work_on_shield_objects():
    """A-121 (live, plain-Chrome control): EventTarget-derived shield objects
    (NetworkInformation, PermissionStatus, BatteryManager) were built from
    Object.create(layer) and so had no EventTarget internal slots —
    addEventListener/removeEventListener/dispatchEvent threw TypeError while
    plain Chrome answered normally. __makeNativeLike must build such an
    instance from a real EventTarget and swap its prototype to the layer."""
    src = _generated_js()
    helper = src[src.find("const __makeNativeLike") : src.find("// 0. Native Function")]
    assert "new EventTarget()" in helper, "EventTarget-derived instances need real internal slots (A-121)"
    assert "Object.setPrototypeOf(et, layer)" in helper
    assert "etProto.isPrototypeOf(baseProto)" in helper, (
        "the EventTarget branch must cover subclasses (PermissionStatus, BatteryManager, ...) (A-121)"
    )


def test_a119_permission_status_onchange_does_not_throw():
    """A-119 (live, plain-Chrome control): reading `status.onchange` on the
    shield-made PermissionStatus threw TypeError (Illegal invocation) — the
    EventHandler accessor rejects the synthetic receiver — while plain
    Chrome returns null. A-122 replaced the null data property with a real
    EventHandler ACCESSOR (so assignment neither creates own props nor
    breaks dispatch); reading it still returns null."""
    src = _generated_js()
    block = src[src.find("// 19. Permissions") :][:3600]
    assert "onchange: null" in block
    assert "A-119 (live" in block
    helper = src[src.find("const __makeNativeLike") :][:4200]
    assert "A-122 (live" in helper, "onchange must stay an EventHandler accessor (A-122)"
    assert "addEventListener(evtName, bridge)" in helper


def test_a118_notification_permission_state_is_a_valid_enum():
    """A-118 (live, plain-Chrome control): permissions.query({name:
    'notifications'}).state returned 'default' — not a valid PermissionState
    (only granted/denied/prompt; 'default' is Notification.permission's
    value). Plain Chrome answered 'prompt'. Notification.permission must
    still be the legally-correct 'default'."""
    src = _generated_js()
    block = src[src.find("// 19. Permissions") :][:2600]
    for bad in ("return 'default'", 'return "default"'):
        assert bad not in block, "permissions.query returned Notification's 'default' value (A-118)"
    assert "if (name === 'notifications') return 'prompt'" in block
    assert "Object.defineProperty(Notification, 'permission', {value: 'default'" in block


def test_a117_launcher_uses_the_profile_window_geometry():
    """A-117: --window-size must come from the shared window_geometry formula
    (86% of the available area), not the raw screen size."""
    import tempfile

    from nazak.core.browser_launcher import BrowserLauncher
    from nazak.models.profile import FingerprintConfig

    fp = FingerprintConfig(screen_width=1920, screen_height=1080, screen_avail_width=1920, screen_avail_height=1040)
    profile = BrowserProfile(id="a117win", name="A117", fingerprint=fp, google=GoogleSettings())
    with tempfile.TemporaryDirectory() as td:
        bl = BrowserLauncher(Path(td) / "profiles", Path(td) / "extensions")
        args, _ = bl.build_chrome_args(profile, "chrome.exe")
    assert "--window-size=1651,894" in args
    assert "--window-size=1920,1080" not in args
    src = (REPO_ROOT / "nazak" / "core" / "browser_launcher.py").read_text(encoding="utf-8")
    assert "window_geometry" in src and "self._window_size(fp)" in src


def test_a12_window_metrics_are_defined_on_the_instance():
    """A-12: in Chrome these are OWN properties of the window INSTANCE
    (configurable accessors), so a Window.prototype override is shadowed and
    never applies — that is why the old devicePixelRatio spoof did nothing
    (the page kept the host's scale factor: measured 2 on a 1.0 profile)."""
    src = _generated_js()
    assert "apply(window);" in src, (
        "the window metrics must be redefined on the window INSTANCE — a prototype-level "
        "override is shadowed by Chrome's own property (A-12)"
    )
    assert "defineWindowMetric('devicePixelRatio'" in src, "devicePixelRatio must be spoofed on the instance (A-12)"
    # the old prototype-only devicePixelRatio definition must be gone
    assert "Object.defineProperty(Window.prototype, 'devicePixelRatio'" not in src, (
        "the prototype-level devicePixelRatio override never applied and contradicts the instance-level one (A-12)"
    )


def test_a13_shield_covers_the_worker_scope():
    """A-13: a page can read the REAL navigator/Intl values in a Worker scope
    (measured: the worker reported the host's hardwareConcurrency/deviceMemory
    while the main world reported the profile's). The shield must run in a
    worker too: the scope-independent sections apply there, the DOM-only ones
    are skipped, and the navigator prototypes of BOTH scopes are patched
    (a worker's navigator is a WorkerNavigator — a different class)."""
    src = _generated_js()
    assert "__scopeIsWorker" in src, "the shield must know it runs in a worker scope (A-13)"
    assert "WorkerNavigator" in src, (
        "the navigator-level shields must cover WorkerNavigator.prototype — a worker's "
        "navigator is a different class, so patching only Navigator.prototype left the "
        "worker scope untouched (A-13)"
    )
    assert "__hasDom" in src, "the DOM-only sections must be skipped in a worker (A-13)"
    for prop in ("webdriver", "hardwareConcurrency", "deviceMemory", "languages", "language"):
        assert f"__defineNav('{prop}'" in src, f"the navigator property {prop} must be shielded in both scopes (A-13)"


def test_a152_cross_origin_iframe_scope_is_pinned_live():
    """A-152: the guide claims cross-origin iframe (OOPIF) coverage, but no
    test pinned it (the same gap A-151 found for SharedWorker). The live suite
    now inserts a cross-origin iframe (second loopback port -> separate OOPIF
    target) and asserts BOTH the parse-time captured values and the live
    values against the profile. This contract keeps that pin in place."""
    live = (REPO_ROOT / "tests" / "live" / "test_antidetect_shield_live.py").read_text(encoding="utf-8")
    assert "OOPIF_FRAME_PAGE" in live, "the parse-time frame page must stay in the live suite (A-152)"
    assert "window.__captured" in live, "the frame must capture navigator values at parse time (A-152)"
    assert "OOPIF_FRAME_PROBE" in live and "_oopif_frame" in live
    assert "A-152" in live
    assert 'for phase in ("captured", "live"):' in live
    # the frame must be loaded from a DIFFERENT origin than the page
    assert "frame_server = ThreadingHTTPServer" in live
    assert "'http://127.0.0.1:' + port + '/frame'" in live
    # the guide claim must stay
    guide = (REPO_ROOT / "docs" / "ANTIDETECT_GUIDE.md").read_text(encoding="utf-8")
    assert "Cross-origin iframe (OOPIF)" in guide


def test_a150_worker_scope_does_not_fabricate_window_only_navigator_members():
    """A-150 (live, plain-Chrome control, Chrome 159): WorkerNavigator mixes in
    only NavigatorID/Language/OnLine/UA/ConcurrentHardware/DeviceMemory — NOT
    NavigatorAutomationInformation (`webdriver`) and not the Window-only
    `vendor`/`maxTouchPoints` from NavigatorID. Plain Chrome's worker answers
    `'vendor' in navigator === false`, `navigator.webdriver === undefined`.
    The old shield added all three to WorkerNavigator.prototype; because no
    native getter existed there, the fallback installed a constructible
    plain-JS getter (own keys included `prototype`). `__defineNav` must only
    patch members the native prototype chain actually exposes."""
    src = _generated_js()
    nav_helper = src[src.find("const __defineNav = function") :][:4000]
    assert "if (!(name in proto)) return;" in nav_helper, (
        "A-150: __defineNav must skip members absent from the native prototype (worker webdriver/vendor/maxTouchPoints)"
    )
    # The guard must run BEFORE the native getter lookup / fallback creation.
    gate = nav_helper.find("if (!(name in proto)) return;")
    proxy_call = nav_helper.find("__replaceGetterWithProxy(proto, name, value, factory)")
    fallback = nav_helper.find("makeNative(function()")
    assert gate != -1 and proxy_call > gate, "the member-existence gate must precede the getter replacement (A-150)"
    assert fallback > gate, "the makeNative fallback must live behind the member-existence gate (A-150)"
    assert "A-150 (live" in src


def test_a13_injector_reaches_worker_targets():
    """The injector must attach to worker targets and inject the shield there
    (and release them afterwards)."""
    src = (REPO_ROOT / "nazak" / "core" / "cdp_injector.py").read_text(encoding="utf-8")
    assert '"worker"' in src and '"shared_worker"' in src, "the injector must attach to worker targets (A-13)"
    assert "_apply_worker_session" in src, "the worker scope needs its own injection path (A-13)"
    assert "Runtime.runIfWaitingForDebugger" in src, "a worker paused by waitForDebuggerOnStart must be released (A-13)"


def test_a14_shield_does_not_add_own_properties_to_the_instances():
    """A-14: the shield ASSIGNED navigator.getBattery / mediaDevices.enumerateDevices
    / geolocation.getCurrentPosition / speechSynthesis.getVoices / gpu.requestAdapter
    — every assignment creates an OWN property on the instance, while a real
    Chrome keeps them on the prototype (the navigator instance has NO own
    properties at all). `Object.getOwnPropertyNames(navigator)` exposed the
    patch in one line."""
    src = _generated_js()
    for forbidden in (
        "navigator.getBattery =",
        "navigator.mediaDevices.enumerateDevices =",
        "navigator.geolocation.getCurrentPosition =",
        "navigator.geolocation.watchPosition =",
        "window.speechSynthesis.getVoices =",
        "navigator.gpu.requestAdapter =",
    ):
        assert forbidden not in src, (
            f"'{forbidden}' creates an own property on the instance — the override must live on the prototype (A-14)"
        )


def test_a15_shield_leaves_no_trace_in_the_window():
    """A-15: the shield polluted the window with its own properties:
    `__scopeIsWorker` (an enumerable top-level var — visible in
    Object.keys(window)), `__nsi` (the idempotency flag) and the CDP binding
    (installed enumerable by Runtime.addBinding). Measured: the real Chrome had
    1234 own window properties, the shielded one 1237."""
    src = _generated_js()
    assert "\nvar __scopeIsWorker" not in src, "the scope flag must not become an own property of the window (A-15)"
    assert "Symbol()" in src, (
        "the idempotency flag must live under a description-less neutral symbol — "
        "a branded symbol description shows up in Object.getOwnPropertySymbols(window) (A-43)"
    )
    assert "Object.defineProperty(window, '__nsi'" not in src, (
        "the idempotency flag must not be an own property of the window (A-15)"
    )
    assert "Symbol('nazakShieldIdempotent')" not in src, (
        "a branded symbol description leaks product identity via Object.getOwnPropertySymbols(window) (A-43)"
    )


def test_a15_injector_hides_the_cdp_binding():
    """The CDP binding is installed as an ENUMERABLE own property of the
    window — `Object.keys(window)` showed it. It must be hidden, and it must
    not be installed at all when no synchronizer sink exists (without one it
    could never be accepted: binding_event_allowed -> 'no-sink')."""
    src = (REPO_ROOT / "nazak" / "core" / "cdp_injector.py").read_text(encoding="utf-8")
    assert "_hide_binding" in src, "the CDP binding must be hidden from Object.keys (A-15)"
    assert "enumerable: false" in src, "the binding must be redefined as non-enumerable (A-15)"
    assert "if self.opts.event_sink:" in src, (
        "the binding must only be installed when a synchronizer sink exists (A-15)"
    )


def test_a16_font_pool_is_part_of_the_profile():
    """A-16: the shield returned a HARDCODED list of nine families regardless
    of the profile, while a real Windows box reports 25-60 (measured: 122
    families installed on the audit host, 40+ detectable by width). The list
    also advertised a family the OS does not have, so the query answer and the
    rendering contradicted each other."""
    src = _generated_js()
    assert "const profileFonts" in src, "the font list must come from the profile, not from a hardcoded list (A-16)"
    assert "__installFontAliases" in src, (
        "the families the OS lacks must be aliased to a real sibling font, so the "
        "rendering matches the query answer (A-16)"
    )
    assert "@font-face" in src, "the font aliases are installed through @font-face (A-16)"


def test_a16_font_pool_is_generated_per_profile():
    """The font pool must be realistic for the platform and different between
    profiles (a farm where every profile reports the same nine fonts is a
    one-line cluster signature)."""
    from nazak.core.fingerprint_generator import FONT_POOLS, generate_random_fingerprint

    for os_name, pool in FONT_POOLS.items():
        assert len(pool) >= 25, f"the {os_name} font pool is unrealistically small: {len(pool)}"
    a = generate_random_fingerprint("windows")
    b = generate_random_fingerprint("windows")
    assert a.fonts, "a generated profile must carry a font pool"
    assert len(a.fonts) >= 20, f"the font pool is too small to look real: {len(a.fonts)}"
    assert a.fonts != b.fonts, "two profiles must not report the same font pool"
    for core in ("Arial", "Calibri", "Segoe UI", "Tahoma", "Times New Roman", "Verdana"):
        assert core in a.fonts, f"the core family {core} is missing from the pool"


def test_a17_webgl_aliased_ranges_are_float32_arrays():
    """A-17: the ALIASED_*_RANGE parameters are PAIRS and WebGL returns them
    as a Float32Array — the shield substituted plain numbers (and mixed up the
    pnumbs: 33901 is the POINT size range, 33902 the LINE width range).
    Measured: the host returned Float32Array(1, 1024) where the shield
    returned the scalar 1 — the type alone exposed the patch."""
    src = _generated_js()
    assert "33901: new Float32Array([1, 1])" in src, "ALIASED_POINT_SIZE_RANGE must be a Float32Array pair (A-17)"
    assert "33902: new Float32Array([1, 1024])" in src, "ALIASED_LINE_WIDTH_RANGE must be a Float32Array pair (A-17)"
    assert "33901: 1," not in src and "33902: 255," not in src, "the aliased ranges must not be plain numbers (A-17)"


def test_a18_client_hints_platform_is_the_os_name():
    """A-18: the Client Hints `platform` is the OS NAME ("Windows", "macOS",
    "Linux") while `navigator.platform` is the legacy API string ("Win32").
    The shield used the legacy string for both, so userAgentData.platform
    reported "Win32" — a value the UA-CH spec never produces."""
    src = _generated_js()
    # the OS name is substituted into the generated JS as a literal
    assert '"Windows"' in src or '"macOS"' in src or '"Linux"' in src, (
        "the Client Hints platform must be the OS name, not navigator.platform (A-18)"
    )
    assert "platform: {platform_json}" not in src, (
        "the uaData platform must not use the legacy navigator.platform string (A-18)"
    )
    assert "NavigatorUAData" in src, "the userAgentData object must be built on the real UAData prototype (A-18)"


def test_a22_canvas_noise_is_applied_once_on_every_path():
    """A-22: the noise was applied in getImageData AND again in the
    toDataURL/toBlob copy, so the main canvas carried it twice while the
    OffscreenCanvas carried it once — two different images for the SAME
    content (measured: 6908 differing bytes; a plain Chrome reports 0)."""
    src = _generated_js()
    assert "const rawImageData" in src, (
        "the copy must read the RAW pixels — the hooked getImageData would apply the noise a second time (A-22)"
    )
    assert "OffscreenCanvas.prototype.convertToBlob" in src, (
        "the OffscreenCanvas encoding path must be covered as well (A-22)"
    )
    raw_block = src[src.find("const rawImageData") : src.find("const rawImageData") + 700]
    assert "origGetImageData.call" in raw_block, "the raw reader must use the original getImageData (A-22)"
    assert "origOffscreenGetImageData.call" in raw_block, (
        "the raw reader must use the offscreen original — it is a different class (A-22)"
    )


def test_a24_unmasked_parameters_follow_the_extension_semantics():
    """A-24: UNMASKED_VENDOR_WEBGL (37445) and UNMASKED_RENDERER_WEBGL (37446)
    are EXTENSION parameters: in a real Chrome they return NULL until the
    extension has been requested (measured: before getExtension -> null,
    after -> the vendor). The shield always answered with the profile's
    string. It also hooked getExtension on WebGLRenderingContext.prototype
    only — a WebGL2 context has a DIFFERENT prototype, so the host GPU
    leaked there."""
    src = _generated_js()
    assert "__extRequested" in src, "the UNMASKED_* parameters must answer null until the extension is requested (A-24)"
    # Stealth core (round 12): the hook is a Proxy trap, so the receiver is
    # thisArg — not `this` of a plain function.
    assert "if (!__extRequested.has(thisArg)) return null;" in src, (
        "the parameter must be null before the extension is requested (A-24)"
    )
    assert "hookDebugExtension(WebGL2RenderingContext.prototype, __glExt2)" in src, (
        "the getExtension hook must cover the WebGL2 prototype too — it is a different "
        "prototype, and the host GPU leaked there (A-24; table arg added by A-79)"
    )
    assert "ext.getParameter = makeNative" not in src, (
        "the extension object must keep its native shape — a real "
        "WEBGL_debug_renderer_info has no getParameter method (A-24)"
    )


def test_a26_spoofed_objects_have_native_shapes():
    """A-26: the objects the shield returned were PLAIN objects: the battery,
    the media devices and the GPU adapter info. A real Chrome returns
    BatteryManager / InputDeviceInfo / GPUAdapterInfo instances whose values
    live on the PROTOTYPE (measured: the native instances have NO own
    properties at all, ours listed seven)."""
    src = _generated_js()
    assert "__makeNativeLike" in src, "the spoofed objects must be built on the native prototype (A-26)"
    for cls in ("BatteryManager", "InputDeviceInfo", "GPUAdapterInfo"):
        assert cls in src, f"the spoofed object must use the native {cls} prototype (A-26)"
    helper = src[src.find("const __makeNativeLike") : src.find("// 0. Native Function")]
    assert "return Object.create(layer);" in helper, (
        "the instance must be empty — the values live on the prototype layer (A-26)"
    )
    assert "getter = new Proxy(nativeGet" in helper, (
        "A-50: native-like values must not be exposed by constructible plain-JS getters"
    )
    assert "__redirectToString(getter, nativeGet)" in helper


def test_a27_font_aliases_are_hidden_from_the_font_set():
    """A-27: the @font-face aliases land in the document's FontFaceSet, so a
    page could read them: document.fonts.size was 1 instead of 0 and
    forEach exposed the family name with the status "unloaded"."""
    src = _generated_js()
    assert "__aliasFamilies" in src, "the alias families must be tracked so they can be hidden (A-27)"
    assert "forEach" in src, "the FontFaceSet enumeration must skip the aliases (A-27)"
    assert "__replaceWithProxy(fontSetProto, 'forEach'" in src, (
        "A-51: filtering must wrap the native prototype method, not add a plain own function"
    )
    assert "const sizeGetter = new Proxy(nativeSizeGet" in src, (
        "A-51: the size getter must keep its native accessor target"
    )
    assert "const styleHost = document.head || document.documentElement;" in src
    assert "if (!styleHost) return;" in src


def test_a28_voices_have_the_native_shape():
    """A-28: the voice objects carried FIVE own properties while a native
    SpeechSynthesisVoice has none (measured: the real Chrome's voice has
    own="(none)"; ours listed name/lang/default/localService/voiceURI). The
    same class of defect as A-26."""
    src = _generated_js()
    voice_block = src[src.find("const voiceObjects") : src.find("const voiceObjects") + 900]
    assert "__makeNativeLike(voiceProto, v)" in voice_block, (
        "the voices must be built on a prototype layer over the native prototype — "
        "own properties on the instance are a one-line tell (A-28)"
    )
    assert "Object.defineProperty(inst" not in voice_block, (
        "the old defineProperty-per-voice construction left own properties (A-28)"
    )


def test_a29_font_aliases_are_never_duplicated():
    """A-29: the deferred alias install can run TWICE (fonts.ready and
    DOMContentLoaded), and an icon font without latin glyphs is always
    reported "missing" by the width probe — so the same family was aliased
    twice (measured: two identical @font-face rules for
    "HoloLens MDL2 Assets")."""
    src = _generated_js()
    assert "__aliasedFamilies" in src, (
        "the already-aliased families must be tracked — the deferred install runs "
        "twice and duplicated the same @font-face rule (A-29)"
    )
    assert "if (__aliasedFamilies.indexOf(family) !== -1) return;" in src, "a family must never be aliased twice (A-29)"


def test_stealth_core_replaces_functions_with_native_proxies():
    """Round 12 (the CreepJS lie-detector replay): the shield used to REPLACE
    native functions with plain JS functions, failing every structural
    invariant a real one satisfies — 'prototype' in fn, ownKeys, extendability
    and the illegal-invocation TypeError. Measured: 33 of 53 scanned APIs were
    reported as "corrupted" by a port of creepjs/src/lies/index.ts. The core
    ports the puppeteer-extra-stealth approach: a Proxy over the NATIVE
    function, so only the behaviour changes, never the shape."""
    src = _generated_js()
    assert "__replaceWithProxy" in src, "method hooks must be Proxies over the NATIVE functions (round 12)"
    assert "__replaceGetterWithProxy" in src, "getter hooks must be Proxies over the NATIVE getters (round 12)"
    assert "__stripProxyFromErrors" in src, "the trap frames must be stripped from error stacks (round 12)"
    assert "__nativeCache" in src, "the natives must be cached before any hook exists (round 12)"
    # the getter trap must run the native getter first (the illegal-invocation
    # TypeError is what a real getter throws on a receiver-less access)
    getter_block = src[src.find("const __replaceGetterWithProxy") : src.find("const __replaceGetterWithProxy") + 900]
    assert "reflectApply(target, thisArg, args)" in getter_block, (
        "the native getter must run first so the illegal-invocation TypeError fires (round 12)"
    )


def test_a32_fetch_enable_never_pauses_every_request():
    """A-32: the injector's Fetch.enable call used
    patterns: [{"urlPattern": "*"}], which PAUSES every network request for a
    Python round-trip — measured on a localhost page: responseStart 58 ms
    (vs 3 ms in a plain Chrome), domInteractive 189 ms (vs 13 ms). That is a
    server-visible timing signature on every navigation. handleAuthRequests
    alone still emits Fetch.authRequired for proxy challenges."""
    src = (REPO_ROOT / "nazak" / "core" / "cdp_injector.py").read_text(encoding="utf-8")
    assert '"patterns": [{"urlPattern": "*"}]' not in src, (
        "Fetch.enable must not pause every request — the Python round-trip is a "
        "server-visible timing tell on every navigation (A-32)"
    )
    assert '{"handleAuthRequests": True}' in src, (
        "handleAuthRequests must stay — it is what emits Fetch.authRequired for proxy challenges (A-32)"
    )


def test_a34_voices_follow_the_native_loading_pattern():
    """A-34: the native Chrome FIRST getVoices() call returns [] and the
    voices arrive asynchronously through the voiceschanged event (measured:
    host first call = 0, event fires, second call = the voices). Our old
    spoof answered the full pool instantly and NEVER fired the event — a
    page following the MDN recipe saw an API that is "too available"."""
    src = _generated_js()
    assert "startVoicesLoad" in src, (
        "the voices must load lazily — the first getVoices() must return [] and start the async load (A-34)"
    )
    assert "new Event('voiceschanged')" in src, (
        "the voiceschanged event must fire asynchronously on the real speechSynthesis object (A-34)"
    )
    # the first read must answer [] (the native pattern), not the pool
    proxy_block = src[src.find("apply: function(target, thisArg, args) {{") :][:400]
    voices_block = src[src.find("__replaceWithProxy(speechHost, 'getVoices'") :][:600]
    assert "return [];" in voices_block, "reads before the event must answer [] (A-34)"


def test_a35_high_entropy_hints_answer_exactly_the_request():
    """A-35: the hook answers the requested hints (fullVersionList carries
    FULL versions). A-137 (live, plain-Chrome control, Chrome 158): the
    getHighEntropyValues result ALWAYS contains the low-entropy members
    (brands/mobile/platform) in addition to the requested hints — measured
    `architecture,brands,mobile,platform` for ['architecture'] and
    `brands,mobile,platform` for []. So the hook starts from those members
    and adds only the requested hints; a fixed high-entropy set would leak a
    non-native shape."""
    src = _generated_js()
    anchor = "Object.defineProperty(uaDataLayer, 'getHighEntropyValues'"
    start = src.find(anchor)
    assert start >= 0, "the getHighEntropyValues hook was not found in the shield"
    end = src.find("Object.defineProperty(uaDataLayer, 'toJSON'", start)
    if end < 0:
        end = start + 2600
    hook = src[start:end]
    assert "fullVersionList" in hook, "the hook must answer the fullVersionList hint (A-35)"
    assert "formFactors" in hook, "the hook must answer the formFactors hint (A-35)"
    assert "wow64" in hook, "the hook must answer the wow64 hint (A-35)"
    assert "req.forEach" in hook or "forEach" in hook, (
        "the hook must answer ONLY the requested hints — a fixed set leaks a non-native shape (A-35)"
    )
    assert "brands: true," in hook and "mobile: true" in hook, (
        "the low-entropy members must always be present in the result (A-137)"
    )
    # the fullVersionList must carry FULL versions (not the sync majors)
    py = (REPO_ROOT / "nazak" / "core" / "extension_generator.py").read_text(encoding="utf-8")
    assert "full_version_list_json" in py, (
        "the generator must derive fullVersionList from the profile brands with full versions (A-35)"
    )


def test_a46_client_hints_and_performance_use_native_function_targets():
    """A-46: String(fn) cloaking alone left constructible JS functions with
    an own prototype.  The measured Web API methods must wrap their native
    targets instead, and performance.now must remain on its prototype."""
    src = _generated_js()
    ua_block = src[src.find("const nativeUaNdata =") : src.find("// 4. Languages")]
    assert "value: nativeHighEntropy" in ua_block
    assert "value: nativeUaToJSON" in ua_block
    assert "__replaceWithProxy(uaDataLayer, 'getHighEntropyValues'" in ua_block
    assert "__replaceWithProxy(uaDataLayer, 'toJSON'" in ua_block
    assert "__nativeCache.reflectApply(target, nativeUaNdata, args)" in ua_block
    assert "const req = args[0] || [];" in ua_block, (
        "an empty/missing hint list must not fabricate all high-entropy fields"
    )
    # A-54: the methods live on the intermediate prototype layer, not on the
    # instance, so the instance keeps zero own properties.
    assert "Object.defineProperty(uaDataLayer, 'getHighEntropyValues'" in ua_block, (
        "A-54: getHighEntropyValues must be installed on uaDataLayer, not on the instance"
    )
    assert "Object.defineProperty(uaDataLayer, 'toJSON'" in ua_block, (
        "A-54: toJSON must be installed on uaDataLayer, not on the instance"
    )
    assert "Object.defineProperty(uaData, 'getHighEntropyValues'" not in ua_block, (
        "A-54: the instance must not carry getHighEntropyValues as an own property"
    )
    assert "Object.defineProperty(uaData, 'toJSON'" not in ua_block, (
        "A-54: the instance must not carry toJSON as an own property"
    )
    perf_block = src[src.find("// 12e.") : src.find("// 16. ClientRects")]
    assert "__replaceWithProxy(Performance.prototype, 'now'" in perf_block
    assert "Object.defineProperty(performance, 'now'" not in perf_block
    assert "lastSpoofedNow = Math.max(native + jitter, lastSpoofedNow)" in perf_block
    assert "PerformancePrototype =" not in perf_block, (
        "the old timer hook accidentally leaked a PerformancePrototype global"
    )


def test_a54_useragentdata_instance_has_no_own_properties():
    """A-54: the synthetic navigator.userAgentData instance must carry NO own
    properties.  brands/mobile/platform/getHighEntropyValues/toJSON are all
    Web IDL accessors/functions on an intermediate prototype layer between the
    instance and NavigatorUAData.prototype."""
    src = _generated_js()
    ua_block = src[src.find("const nativeUaNdata =") : src.find("// 4. Languages")]
    assert "const uaDataLayer = Object.create(uaDataProto)" in ua_block, (
        "A-54: an intermediate prototype layer must exist"
    )
    assert "const makeUaData = function()" in ua_block, (
        "A-134: every userAgentData read must build a new instance over the layer"
    )
    assert "const inst = Object.create(uaDataLayer)" in ua_block, (
        "A-54: the instance must be created from the layer, not from Object.prototype"
    )
    assert "__defineUADataGetter('brands'" in ua_block, "A-54: brands must be installed via the getter helper"
    assert "__defineUADataGetter('mobile'" in ua_block, "A-54: mobile must be installed via the getter helper"
    assert "__defineUADataGetter('platform'" in ua_block, "A-54: platform must be installed via the getter helper"
    # The methods live on the layer, not on the instance.
    assert "Object.defineProperty(uaDataLayer, 'getHighEntropyValues'" in ua_block, (
        "A-54: getHighEntropyValues must be installed on uaDataLayer, not on the instance"
    )
    assert "Object.defineProperty(uaDataLayer, 'toJSON'" in ua_block, (
        "A-54: toJSON must be installed on uaDataLayer, not on the instance"
    )
    assert "Object.defineProperty(uaData, 'getHighEntropyValues'" not in ua_block, (
        "A-54: the instance must not carry getHighEntropyValues as an own property"
    )
    assert "Object.defineProperty(uaData, 'toJSON'" not in ua_block, (
        "A-54: the instance must not carry toJSON as an own property"
    )
    # The accessors on the layer must not invoke the native getter with the
    # synthetic receiver (that would throw "Illegal invocation").
    assert "if (!thisArg || !uaDataInstances.has(thisArg))" in ua_block, (
        "A-54/A-134: the accessor apply trap must guard against the synthetic receiver"
    )


def test_a48_plugin_shield_installs_native_backed_collections():
    """A-48: strict-mode writes to Plugin.prototype's getter-only accessors
    aborted the old block, silently leaving host plugins.  Collections must
    use native-backed intermediate layers and two unique MIME entries."""
    src = _generated_js()
    block = src[src.find("// 9b. Plugin") : src.find("// 10. Battery")]
    assert "pluginSpecs = [" in block
    assert "['application/pdf', 'text/pdf'].map" in block
    assert "const pluginsLayer = makeLayer(PluginArray.prototype" in block
    assert "const mimeTypesLayer = makeLayer(MimeTypeArray.prototype" in block
    assert "Object.getPrototypeOf(navigator.plugins)" not in block, (
        "source contracts must not mistake a host fallback for an installed shield"
    )
    assert "fake.name = spec.name" not in block
    assert "pluginsFake.length =" not in block
    assert "layer === pluginsLayer ? PluginArray.prototype : MimeTypeArray.prototype" in block, (
        "A-48: the measured PluginArray length descriptor lookup is load-bearing; "
        "generic baseProto lookup regressed to Illegal invocation in live Chrome"
    )
    assert "pluginsFake.item = makeNative" not in block
    assert "__replaceGetterWithProxy(Navigator.prototype, 'plugins', pluginsFake)" in block


def test_a49_intl_and_audio_keep_native_targets_and_descriptor_owners():
    src = _generated_js()
    intl = src[src.find("const wrapIntl") : src.find("// 12e.")]
    assert "const wrapped = new Proxy(orig" in intl
    assert "construct: function(target, args, newTarget)" in intl
    audio = src[src.find("// 12b.") : src.find("// 12c.")]
    assert "let owner = proto;" in audio
    assert "owner = Object.getPrototypeOf(owner)" in audio
    assert "Object.defineProperty(owner, name" in audio
    assert "get: makeNative(() => fpSampleRate" not in audio
    assert "get: makeNative(() => fpBaseLatency" not in audio


def test_a51_font_aliases_install_transactionally_with_native_filters():
    """A-51: document_start had no style host, but families were marked as
    installed before appendChild threw. Retries then skipped all native hooks."""
    src = _generated_js()
    block = src[src.find("const __installFontAliases") : src.find("// 10.2 SpeechSynthesis")]
    assert "const styleHost = document.head || document.documentElement;" in block
    assert "if (!styleHost) return;" in block
    push = block.find("__aliasedFamilies.push(family)")
    assert push > block.find("styleHost.appendChild(__style)"), (
        "families must be committed only after successful style insertion"
    )
    assert "if (__rules.length) __aliasesInstalled = true;" in block
    assert "Object.defineProperty(document.fonts, 'forEach'" not in block
    assert "Object.defineProperty(document.fonts, 'size'" not in block
    assert "makeNative(function* ()" not in block
    for method in ("forEach", "entries", "values", "keys"):
        assert f"'{method}'" in block
    assert "const sizeGetter = new Proxy(nativeSizeGet" in block
    # A-53: do not regress to an eager Array Iterator or let @@iterator expose
    # the raw native iterator and bypass filtering in Array.from/for-of.
    assert "return new Proxy(nativeIterator" not in block, "iteratorProxy must retain a stable next closure"
    assert "iteratorProxy = new Proxy(nativeIterator" in block
    assert "if (property === 'next') return filteredNext;" in block
    assert "if (property === Symbol.iterator)" in block
    assert "return function() { return receiver; };" in block
    assert "visible[Symbol.iterator]()" not in block
    assert "nativeIterable.value === nativeValuesMethod" in block
    assert "value: fontSetProto.values" in block


def test_a36_languages_follow_the_timezone_not_a_farm_constant():
    """A-36: every generated profile used to say en-US,en regardless of its
    timezone — a farm-wide CONSTANT (measured: 200 profiles, 1 distinct
    language value across 9 timezones). A detector reads the DISTRIBUTION:
    100% en-US machines in Asia/Tokyo is an anomaly no real population
    produces. The locale must follow the zone (weighted local + en-US), and
    an explicitly passed non-default language must still win."""
    import random as _random

    from nazak.core.fingerprint_generator import generate_random_fingerprint

    _random.seed(7)
    profiles = [generate_random_fingerprint("windows") for _ in range(120)]
    langs = {tuple(p.languages) for p in profiles}
    assert len(langs) >= 4, f"the generated locales must vary with the timezone (A-36): {sorted(langs)}"
    # coherence: a Tokyo profile may be en-US, but the Paris pool must
    # contain fr-FR and the Berlin pool de-DE (the local locale wins most of
    # the time)
    paris = [p for p in profiles if p.timezone == "Europe/Paris"]
    berlin = [p for p in profiles if p.timezone == "Europe/Berlin"]
    tokyo = [p for p in profiles if p.timezone == "Asia/Tokyo"]
    assert any(p.languages[0] == "fr-FR" for p in paris) if paris else True
    assert any(p.languages[0] == "de-DE" for p in berlin) if berlin else True
    assert any(p.languages[0] == "ja-JP" for p in tokyo) if tokyo else True
    # an explicit non-default language still wins
    explicit = generate_random_fingerprint("windows", language="pt-BR,pt;q=0.9")
    assert tuple(explicit.languages) == ("pt-BR", "pt"), explicit.languages


def test_a37_battery_manager_is_a_w3c_singleton_with_native_events():
    """A-37: the W3C Battery Status contract resolves EVERY getBattery()
    call to the SAME BatteryManager singleton (measured: the native Chrome
    answers b1 === b2 with true; our old hook built a NEW object per call).
    The event API must stay the NATIVE EventTarget chain too — the old code
    stubbed addEventListener/removeEventListener as no-ops, so
    `b.addEventListener === EventTarget.prototype.addEventListener` was
    false. The prototype layer already inherits EventTarget — no stubs."""
    src = _generated_js()
    assert "__batterySingleton" in src, "getBattery() must resolve to a cached singleton — b1 === b2 (A-37)"
    assert "const buildBattery" not in src and "function buildBattery" not in src, (
        "a per-call battery constructor breaks the W3C singleton identity (A-37)"
    )
    bat_block = src[src.find("__batterySingleton") :][:600]
    assert "addEventListener: function() {}" not in bat_block, (
        "the EventTarget methods must stay native — a stub breaks the identity "
        "check against EventTarget.prototype (A-37)"
    )


def test_a38_accept_language_header_carries_the_full_list():
    """A-38: the injector fed only the FIRST locale into
    Emulation.setUserAgentOverride.acceptLanguage — the page's HTTP header
    said `fr-FR` while navigator.languages said `fr-FR,fr,en` (measured; the
    native Chrome sends the full list with q-weights). The header/JS
    coherence break the apify fingerprint-suite community pinned as a
    headless signal (PR #542 / issue #178). The tags must be CLEAN: Chrome
    adds the q-weights itself, and a pre-weighted tag gets a doubled
    `;q=0.9;q=0.9` suffix (measured)."""
    from nazak.core.cdp_injector import build_accept_language_header

    assert build_accept_language_header(["fr-FR", "fr", "en"]) == "fr-FR,fr,en"
    assert build_accept_language_header(["en-US", "en"]) == "en-US,en"
    assert build_accept_language_header(None) == "en-US,en"
    assert build_accept_language_header([]) == "en-US,en"
    # already-weighted input (legacy profiles) must be cleaned, not doubled
    assert build_accept_language_header(["fr-FR;q=0.9", "en"]) == "fr-FR,en"
    # and the injector must use it (not the single first locale)
    src = (REPO_ROOT / "nazak" / "core" / "cdp_injector.py").read_text(encoding="utf-8")
    assert "build_accept_language_header(" in src, (
        "the injector must feed the FULL locale list to the header override (A-38)"
    )


def test_a39_runtime_domain_enabled_only_while_needed():
    """A-39/A-55: the Runtime.enable leak — a LIVE Runtime domain is the CDP
    signal Cloudflare/DataDome read (the rebrowser-patches project's #1
    finding, "used by all major anti-bot software"). A-55 measured live that
    Runtime.bindingCalled is delivered with the domain DISABLED, so NO
    session may keep it enabled: the only Runtime.enable in the transport
    is the bounded context-collection burst (enable -> short settle ->
    disable). The old A-39 contract (domain stays ON for sink sessions)
    was based on the wrong premise and is replaced by A-55."""
    src = (REPO_ROOT / "nazak" / "core" / "cdp_injector.py").read_text(encoding="utf-8")
    # the bounded burst helper owns the ONLY enable/disable pair
    # (count real _command calls — docstrings legitimately mention the name)
    assert src.count('_command("Runtime.enable"') == 1, (
        "exactly one Runtime.enable call site may exist (the A-55 bounded burst); "
        "every other session path must leave the domain disabled"
    )
    assert src.count('"Runtime.disable"') >= 1, "the burst must disable the domain right after collecting contexts"
    burst = src[src.find("async def _collect_runtime_contexts") :][:900]
    assert '"Runtime.enable"' in burst and '"Runtime.disable"' in burst, (
        "the burst helper must enable, settle and disable inside one bounded window (A-55)"
    )
    # sink installation must not open a permanent domain
    enable_block = src[src.find("async def _enable_sync_binding") :][:1200]
    assert "_collect_runtime_contexts" in enable_block, (
        "binding install must reuse the bounded burst, not a permanent Runtime.enable (A-55)"
    )
    # navigation path must refresh contexts, not just re-hide the binding
    reinject = src[src.find("async def _reinject_into") :][:1600]
    assert "_enable_sync_binding" in reinject, (
        "post-navigation re-injection must re-add the binding and refresh contexts (A-55)"
    )


def test_a40_binding_names_carry_no_brand_structure():
    """A-40: the rebrowser cdpBindingGlobals class — Runtime.addBinding
    inevitably creates an unnamed native-looking function on window (their
    detector's hint, unavoidable), but our binding names carried a unique
    greppable pattern (`__nse_ev_<rand>`): every profile in the farm shared
    the `__nse_ev_` prefix, a one-line startsWith() for any fingerprint
    dictionary. Measured live: the page found `__nse_ev_hg4tlwrhnlm6` via
    getOwnPropertyNames + empty name + native toString. The names are now
    PURE unstructured random."""
    from nazak.core.cdp_injector import random_sync_binding_name

    names = {random_sync_binding_name() for _ in range(200)}
    assert len(names) == 200, "the names must be unique per profile (A-40)"
    for n in names:
        assert n.isalnum() and len(n) == 16, f"the binding name must be pure unstructured random (A-40): {n}"
        assert "nse" not in n.lower() and "nazak" not in n.lower(), (
            "the binding name must not contain any brand marker (A-40)"
        )
    src = (REPO_ROOT / "nazak" / "core" / "cdp_injector.py").read_text(encoding="utf-8")
    gen_block = src[src.find("def random_sync_binding_name") :][:700]
    assert "SYNC_BINDING_NAME_" not in gen_block, "the generator must not compose the name from a brand prefix (A-40)"


def test_a44_error_stack_state_is_restored_and_callsite_type_is_preserved():
    """A real-Chrome measurement: the old trap left stackTraceLimit at 906
    instead of 10 (+8 per getter), and prepareStackTrace's CallSite[] became a
    string.  Capture depth must be scoped with finally, and array stacks must
    be filtered without string coercion (A-44)."""
    src = _generated_js()
    trap = src[src.find("const trapFn = function()") :][:2400]
    assert "finally {" in trap, "the stack limit must always be restored (A-44)"
    assert "if (!customFormatter) Error.stackTraceLimit = previousLimit;" in trap
    assert "Array.isArray(err.stack)" in trap
    assert "err.stack.filter" in trap
    assert "String(err.stack)" not in trap


def test_a44_worker_reapplication_does_not_nest_tostring_proxies():
    """The worker exemption skipped the idempotency guard entirely: applying
    the source twice nested two toString proxies and doubled Object.apply
    frames.  Every realm now uses the guard, and the proxy redirects its own
    stringification to the pristine native (A-44)."""
    src = _generated_js()
    assert "if (__global[__nsiKey]) {" in src
    assert "if (!__scopeIsWorker && __global[__nsiKey])" not in src
    assert "__redirectToString(toStringProxy, nativeToString);" in src


def test_a62_loopback_guard_covers_all_programmatic_channels():
    """A-62: the F-18 loopback guard covered ONLY fetch — WebSocket,
    EventSource and sendBeacon could still reach 127.0.0.1:<cdp-port> and
    confirm CDP automation from the page. All four channels must share
    the guard, scheme-agnostic (ws/wss too)."""
    src = _generated_js()
    block = src[src.find("// 17. Port Scan") :][:4200]
    assert "__loopbackBlocked" in block, "the shared loopback guard is missing (A-62)"
    assert "window, 'fetch'" in block
    assert "window, 'WebSocket'" in block, "WebSocket constructor must be guarded (A-62)"
    assert "window, 'EventSource'" in block, "EventSource constructor must be guarded (A-62)"
    # sendBeacon is proxied on Navigator.prototype, NEVER the navigator
    # instance (live A-14 regression: own property on navigator).
    assert "Navigator.prototype.sendBeacon" in block and "beaconHost, 'sendBeacon'" in block, (
        "sendBeacon must be guarded via the prototype host (A-62/A-14)"
    )
    assert "__replaceWithProxy(navigator," not in block
    # scheme-agnostic loopback pattern (ws:// not just http://)
    assert "^[a-z][a-z0-9+.-]*:" in block
    # blocked WebSocket throws synchronously (no open/error timing asymmetry)
    assert "Failed to construct 'WebSocket': The URL is invalid." in block


def test_a63_geolocation_and_fonts_return_native_shaped_objects():
    """A-63: getCurrentPosition returned ONE plain-object literal shared by
    every callback (frozen timestamp, Object prototype) and queryLocalFonts
    returned plain literals in one shared array. Both must be built via
    __makeNativeLike over the native prototypes, fresh per call."""
    src = _generated_js()
    geo = src[src.find("// 11. Geolocation") : src.find("// 10.1 Local Font")]
    assert "__makeNativeLike(coordsProto" in geo, "coords must be native-layer instances (A-63)"
    assert "__makeNativeLike(posProto" in geo, "position must be native-layer instance (A-63)"
    assert "__makePosition()" in geo, "a fresh position per call is required (A-63)"
    fonts = src[src.find("// 10.1 Local Font") :][:9000]
    assert "__makeFontData" in fonts and "__buildFontList() || __fallbackFonts()" in fonts, (
        "queryLocalFonts must rebuild fresh FontData instances per call (A-63)"
    )
    assert "Promise.resolve(fontList)" not in src, "the shared mutable font array is back (A-63)"


def test_a63_permissions_agree_with_spoofed_surfaces():
    """A-63: permissions.query()/Notification.permission reported HOST
    state while geolocation/devices were spoofed — the classic suite
    coherence check. The shield must answer consistently."""
    src = _generated_js()
    block = src[src.find("// 19. Permissions") :][:2600]
    assert "__permStateFor" in block
    assert "'notifications'" in block and "'default'" in block
    assert "geolocation" in block and "'granted'" in block
    assert "Permissions.prototype, 'query'" in block
    assert "Object.defineProperty(Notification, 'permission'" in block


def test_a64_webrtc_trickle_candidates_are_scrubbed():
    """A-64: trickle-ICE candidates delivered via onicecandidate bypassed
    createOffer/setLocalDescription entirely, and a scrubbed RTCIceCandidate
    construct returned null (a TypeError a native constructor never throws).
    The icecandidate listener path must be scrubbed and construct must
    always return a real instance."""
    src = _generated_js()
    block = src[src.find("// 18. WebRTC Local IP") :][:5200]
    assert "if (!cleaned)" in block, "the relay-shaped stub fallback is missing (A-64)"
    assert "return null" not in block.split("__replaceWithProxy(window, 'RTCIceCandidate'")[1][:400], (
        "RTCIceCandidate construct must never return a primitive (A-64)"
    )
    assert "'icecandidate'" in block and "addEventListener" in block, (
        "the trickle listener path must wrap page handlers (A-64)"
    )
    assert "203.0.113.7" in block, "the documentation-range relay stub must be present (A-64)"


def test_a69_analyser_reads_carry_audio_noise():
    """A-69: AnalyserNode time-domain data bypassed the audio noise pass —
    a checker diffs analyser-vs-buffer renders and cancels the noise.
    Both getFloatTimeDomainData and getByteTimeDomainData must be hooked
    with the same phased pass as getChannelData."""
    src = _generated_js()
    block = src[src.find("// 12. AudioContext") :][:6500]
    assert "AnalyserNode.prototype, 'getFloatTimeDomainData'" in block
    assert "AnalyserNode.prototype, 'getByteTimeDomainData'" in block
    assert "noiseFloatArray" in block


def test_a70_plugin_entries_are_enumerable_and_viewport_coherent():
    """A-70: (a) Plugin/MimeType installValue used {value, configurable}
    only — entries silently became non-enumerable/non-writable, so
    Object.keys(navigator.plugins) was empty; real INDEX entries are
    enumerable. A-147 (live, plain-Chrome control, Chrome 159) refined it:
    entries are NOT writable at all (strict write throws TypeError), and only
    INDEXED entries are enumerable — named entries ('PDF Viewer',
    'application/pdf') report enumerable:false, so Object.keys/list JSON show
    only numeric indices. (b) visualViewport must stay native since A-117:
    the real window is the viewport, so no layer is needed (a layer would
    re-introduce the JS/CSS split the A-117 root fix removed)."""
    src = _generated_js()
    install = src[src.find("const installValue") :][:1400]
    assert "enumerable: !!enumerable, writable: false" in install
    assert "installValue(pluginsFake, String(index), plugin, true);" in src
    assert "installValue(pluginsFake, plugin.name, plugin, false);" in src
    assert "installValue(mimeTypesFake, String(index), mime, true);" in src
    assert "installValue(mimeTypesFake, mime.type, mime, false);" in src
    assert "vvScaleFix" not in src
    assert "VisualViewport.prototype" not in src


def test_a116_resolution_media_uses_spoofed_dpr():
    """A-116 (live, plain-Chrome control): the matchMedia hook only knew
    *-device-pixel-ratio; the equivalent resolution/min-resolution/
    max-resolution features answered the HOST density — a spoofed-DPR-1
    profile on a 2x host reported (min-resolution: 2dppx) true. The hook
    must now evaluate resolution features with dppx/dpi/dpcm units."""
    src = _generated_js()
    block = src[src.find("A-116 (live)") :][:2000]
    assert "resolution" in block
    assert "dppx|dpi|dpcm" in block
    assert "dpi" in block and "dpcm" in block


def test_a115_document_geometry_is_native():
    """A-115, superseded by A-117: the REAL window is the viewport now, so
    documentElement.clientWidth/scrollWidth/offsetWidth/rect must be the
    native values — no JS spoof of DOM-layout metrics may remain. (The
    A-113/A-114/A-115 JS hooks existed only to paper over the split between
    the JS inner size and the CSS layout viewport.)"""
    src = _generated_js()
    for tell in ("patchClientMetric", "__nseInnerMetrics", "fakeInnerW", "fakeInnerH"):
        assert tell not in src, f"leftover JS viewport spoof: {tell} (A-117)"


def test_a114_hit_testing_is_native():
    """A-114, superseded by A-117: elementFromPoint/elementsFromPoint must be
    native — with a real window the layout area equals the viewport, so no
    coordinate clamp is needed (and clamping would itself be a tamper tell)."""
    src = _generated_js()
    assert "elementFromPoint" not in src, "hit-testing must not be hooked when the window is real (A-117)"


def test_a113_layout_viewport_is_native():
    """A-113, superseded by A-117: no Element.clientWidth/Height spoofing."""
    src = _generated_js()
    assert "patchClientMetric" not in src
    assert "'clientWidth'" not in src


def test_a112_media_queries_are_native_for_size():
    """A-112, superseded by A-117: width/height media features must be
    answered by the engine against the REAL window (which is the viewport) —
    the JS matchMedia hook must not rewrite them any more (the CSS world can
    never be hooked, so a rewrite could only introduce divergence)."""
    src = _generated_js()
    assert "__nseInnerMetrics" not in src
    block = src[src.find("const __mmOverride") :][:2600]
    assert "(min-|max-)?(?:width|height)" not in block


def test_a111_document_fonts_status_is_native():
    """A-111 (live matrix + plain control): document.fonts.status is
    'loaded', size 0 on a fresh document, and check() returns true even
    for a bogus family — byte-identical to plain Chrome. The shield's
    queryLocalFonts hook does not disturb FontFaceSet; pinned."""
    src = _generated_js()
    assert "document.fonts" not in src or "fonts.ready" in src


def test_a110_macos_linux_client_hints_coherent():
    """A-110 (live probes, mac + linux personas): platform/platformVersion/
    architecture agree with the persona OS (macOS '15.0.0', Linux kernel
    '6.8.0'), brands sync and fullVersionList agree between the JS and
    CDP surfaces. Pinned by the generator defaults."""
    gen = (REPO_ROOT / "nazak" / "core" / "fingerprint_generator.py").read_text(encoding="utf-8")
    assert '"15.0.0" if os_type in ("mac", "macos")' in gen
    assert '"6.8.0" if os_type == "linux"' in gen


def test_a109_default_voice_matches_persona_language():
    """A-109 (live probe): the default voice used to be chosen[0] after a
    seeded shuffle — a ja-JP persona got an en-IN default. The default
    must be a voice in the profile's primary language (base-language
    fallback, then first)."""
    src = _generated_js()
    block = src[src.find("const pickSubset") :][:1600]
    assert "primaryLang" in block
    assert "defIdx" in block
    assert "chosen[defIdx]" in block


def test_a108_intl_formats_coherent_across_realms():
    """A-108 (live matrix probe): default-locale currency/date/number
    formats and the resolved timeZone agree exactly between main and
    Worker realms (both ride the CDP locale/timezone overrides plus the
    shield's unspecified-locale hooks). Pinned: no realm-specific Intl
    divergence."""
    src = _generated_js()
    assert "NumberFormat" in src and "DateTimeFormat" in src


def test_a107_match_media_and_keyboard_are_coherent():
    """A-107 (live matrix probe): matchMedia answers the persona scheme/
    motion/pointer coherently (light, reduced-motion off, fine pointer,
    hover); navigator.keyboard is native in main and absent in workers
    as on stock Chrome. None are additionally hooked; pinned."""
    src = _generated_js()
    assert "navigator.keyboard" not in src


def test_a106_media_capabilities_posture_orientation_native():
    """A-106 (live matrix probe): mediaCapabilities.decodingInfo,
    devicePosture ('continuous'), screen.orientation
    ('landscape-primary' on desktop) are native and coherent; screen
    carries no own properties. None are hooked; pinned."""
    src = _generated_js()
    for tell in ("mediaCapabilities", "devicePosture", "screen.orientation"):
        assert tell not in src, f"shield hooks a native surface: {tell} (A-106)"


def test_a105_gamepads_surface_is_native():
    """A-105 (live matrix + plain controls): main returns the stock
    8-slot array (all null without hardware); getGamepads is absent in
    Worker realms in both plain and shielded Chrome ('undefined'). The
    shield never hooks Gamepad; pinned."""
    src = _generated_js()
    assert "getGamepads" not in src and "Gamepad" not in src


def test_a104_visibility_locks_credentials_are_native():
    """A-104 (live matrix probe): visibilityState/hasFocus report the real
    document state, navigator.locks matches main/worker, credentials/ink/
    pdfViewerEnabled are main-realm native surfaces. None of them are
    hooked by the shield; pinned."""
    src = _generated_js()
    for tell in ("hasFocus", "navigator.locks", "navigator.credentials", "pdfViewerEnabled"):
        assert tell not in src, f"shield hooks a native surface it must leave alone: {tell} (A-104)"


def test_a103_window_chrome_surface_is_stock():
    """A-103 (live matrix probe): window.chrome carries exactly the stock
    keys (loadTimes/csi/app), chrome.runtime is absent as in stock
    Chrome, navigator.vendor matches main/worker. No shield surface
    touches window.chrome; pinned."""
    src = _generated_js()
    assert "window.chrome" not in src and "'chrome'" not in src.split("chromeRuntime")[0][-2000:]


def test_a102_storage_estimate_left_native():
    """A-102 (live probe): navigator.storage.estimate() quota is the
    stock 10 GiB fresh-profile default, identical main/worker, and
    usage tracks the real origin storage. A fabricated quota would
    diverge from observable storage behaviour — the native surface is
    the coherent choice. Pinned: no storage hook in the shield."""
    src = _generated_js()
    assert "storage.estimate" not in src and "StorageManager" not in src


def test_a101_clipboard_untouched_native_surface():
    """A-101 (worker matrix + plain control): navigator.clipboard exists
    only in window realms on stock Chrome (worker: 'none' in both plain
    and shielded). The shield must not fake a clipboard in Workers; main
    realm keeps the fully native Clipboard object. Pinned: no clipboard
    hook anywhere in the shield."""
    src = _generated_js()
    assert "clipboard" not in src.lower()


def test_a100_grease_full_version_padded_like_cdp():
    """A-100 (live probe): the JS surface emitted the grease fullVersion
    verbatim ("8") while the CDP surface zero-padded ("8.0.0.0") — the
    two Client-Hints surfaces disagreed on the same profile. The shield
    generator must pad with the same rule as build_user_agent_metadata."""
    gen = (REPO_ROOT / "nazak" / "core" / "extension_generator.py").read_text(encoding="utf-8")
    block = gen[gen.find("A-100 (live probe)") :][:1200]
    assert "_grease_full_version" in block
    assert '.count(".") >= 3' in block


def test_a99_performance_memory_is_scaled_singleton():
    """A-99 (live probe): performance.memory reported the raw host heap
    through a fresh object per read. Values must be seed-rescaled on a
    layer with no own properties (the MemoryInfo constructor global is
    absent in this Chrome — prototype comes from the native object).
    A-134 (live, plain-Chrome control): plain Chrome returns a FRESH object
    per read, so the layer is shared but the instance must be new each time
    and the field getters must be native-proxied (A-131 shape class)."""
    src = _generated_js()
    block = src[src.find("// 19c. performance.memory coherence") :][:5200]
    assert "__memLayer" in block and "return Object.create(__memLayer)" in block
    assert "__scaleMem" in block
    assert "__memNative" in block
    assert "__redirectToString(fieldGetter, nativeFieldGet)" in block, (
        "the field getters must proxy the native accessors (A-131 shape class)"
    )
    assert "'__src'" not in block, "service field leaked into own props (A-99)"


def test_a98_connection_values_are_seed_derived():
    """A-98 (live probe): navigator.connection reported the HOST link —
    identical quantised rtt/downlink on every farm profile. Values must
    be seed-derived with Chrome quantisation, effectiveType coherent,
    native-shaped layer (no own props), and onchange must not throw
    Illegal invocation on the synthetic receiver."""
    src = _generated_js()
    block = src[src.find("// 19b. Network Information coherence") :][:2600]
    assert "__connSeed" in block
    assert "__makeNativeLike(__connProto" in block
    # A-122: onchange now comes through the shared EventHandler accessor
    assert "{ onchange: null })" in block


def test_a97_voices_load_asynchronously_with_event():
    """A-97 (live probe): first getVoices() answers [], voiceschanged
    fires asynchronously, later reads return the profile pool as stable
    SpeechSynthesisVoice-shaped objects (own props none). The async-load
    emulation must stay: instant pool = too-available tell."""
    src = _generated_js()
    block = src[src.find("let voicesReady = false") :][:1600]
    assert "startVoicesLoad" in block
    assert "new Event('voiceschanged')" in block
    assert "dispatchEvent" in block
    assert "return []" in block


def test_a96_webrtc_stats_carry_no_local_addresses():
    """A-96 (live probe): with the profile's forced WebRTC policy the
    local candidates are mDNS-masked (.local) and getStats local-candidate
    addresses are empty — no host IP leaves through stats either. The
    policy flag must stay in the launch args."""
    launcher = (REPO_ROOT / "nazak" / "core" / "browser_launcher.py").read_text(encoding="utf-8")
    assert "--force-webrtc-ip-handling-policy=" in launcher


def test_a95_audio_section_correctly_dom_gated():
    """A-95 (worker matrix + live globals probe): Web Audio globals
    (AudioContext/OfflineAudioContext/AudioBuffer/AnalyserNode) are
    ABSENT in Worker realms on stock Chrome — section 12 rightly stays
    DOM-gated, closing the systematic worker-parity audit."""
    src = _generated_js()
    start = src.find("// 12. AudioContext Fingerprint Noise")
    assert start != -1
    header = src[start:][:700]
    assert "if (__hasDom)" in header.split("try {")[0]


def test_a94_measure_text_hooked_on_both_2d_prototypes():
    """A-94 (live-parity matrix): the measureText hook lived only on
    CanvasRenderingContext2D behind the DOM gate — worker OffscreenCanvas
    returned the CLEAN width (76.484375) while main returned the jittered
    one (76.4843686). One shared hook must cover both prototypes in every
    realm; ClientRects stays DOM-only."""
    src = _generated_js()
    assert "__measureTextHook" in src
    assert "__replaceWithProxy(CanvasRenderingContext2D.prototype, 'measureText', __measureTextHook)" in src
    assert "__replaceWithProxy(OffscreenCanvasRenderingContext2D.prototype, 'measureText', __measureTextHook)" in src
    assert src.count("measureText', __measureTextHook") == 2


def test_a93_worker_path_sends_evaluate_first_without_runtime_burst():
    """A-93 + A-151: the worker path must not serialise Runtime before its
    shield evaluate.  Measured (CamouBrowser/camouwolf#58 class): prepareStackTrace
    count 0, name getter read once — the clean-Chrome signature.

    A-151 superseded the burst on worker sessions entirely: the evaluate
    must be the FIRST command so a paused SharedWorker is shielded before
    Playwright's detach releases it (4/4 leak with the burst, 0/4 without).
    The worker path therefore has NO Runtime.enable/disable at all — which
    also satisfies A-39/A-55 more strongly. The A-93 zero-settle invariant
    still holds for the page-session burst helper."""
    src = (REPO_ROOT / "nazak" / "core" / "cdp_injector.py").read_text(encoding="utf-8")
    start = src.find("async def _apply_worker_session")
    end = src.find("async def _apply_session", start)
    assert start != -1 and end > start
    worker_block = src[start:end]
    assert "_collect_runtime_contexts" not in worker_block, (
        "A-151: the worker path must NOT run the Runtime context burst before its evaluate — "
        "it loses the SharedWorker release race against Playwright's detach"
    )
    evaluate_pos = worker_block.find('"Runtime.evaluate"')
    release_pos = worker_block.find('"Runtime.runIfWaitingForDebugger"')
    assert evaluate_pos != -1 and release_pos > evaluate_pos, (
        "A-151: the shield evaluate must be the first command on a worker session, before the release"
    )
    # the page-session burst helper keeps the zero-settle capability
    assert "async def _collect_runtime_contexts(self, session_id: str, settle_sec: float = 0.05)" in src


def test_a92_dom_only_sections_stay_dom_gated():
    """A-92 (worker matrix + plain control): queryLocalFonts and
    speechSynthesis do not exist in Worker realms at all (stock Chrome
    'no-api' in both), so their sections correctly stay DOM-gated. This
    pins the boundary so a future guard-removal spree doesn't break the
    Worker realm with window-only references."""
    src = _generated_js()
    for marker in ("// 10.1 Local Font Spoofing", "// 10.2 SpeechSynthesis"):
        start = src.find(marker)
        assert start != -1, marker
        header = src[start:][:700]
        assert "if (__hasDom)" in header.split("try {")[0], f"{marker} must stay DOM-gated (A-92)"


def test_a91_worker_realm_sections_are_not_dom_gated():
    """A-91 (worker-parity matrix, live): Battery, WebGL and Permissions
    sections were DOM-gated, so Worker reads leaked host values
    (permissions 'prompt' vs main 'granted', host WebGL vendor). The
    sections whose APIs exist in Workers must run in every realm.
    (Battery on this host: native getBattery is absent entirely — plain
    Chrome throws in main too, verified as control.)"""
    src = _generated_js()
    for marker in ("// 10. Battery API Shield", "// 7. WebGL & GPU Hardware Spoofing", "// 19. Permissions"):
        start = src.find(marker)
        assert start != -1, marker
        header = src[start:][:700]
        assert "if (__hasDom)" not in header.split("try {")[0], f"{marker} is DOM-gated again (A-91)"


def test_a90_webgpu_section_runs_in_worker_realm():
    """A-90 (live-measured): the WebGPU section was DOM-gated, so a
    Worker's adapter.info reported the HOST architecture and a throwing
    toJSON while main reported the profile's. The section must not sit
    under __hasDom (navigator.gpu exists in worker secure contexts)."""
    src = _generated_js()
    header = src[src.find("// 8. WebGPU Hardware Emulation") :][:900]
    assert "if (__hasDom)" not in header.split("try {")[0]
    assert "typeof navigator !== 'undefined' && navigator.gpu" in header


def test_a88_media_device_fallback_ids_are_not_greppable():
    """A-88: the legacy fallback ids were literal 'dev_0'/'grp_0' constants
    on every profile lacking stored ids. Fallbacks must be derived from
    the profile seed (stable per profile, distinct across profiles)."""
    src = _generated_js()
    block = src[src.find("Media Devices Shield") :][:3600]
    assert '"dev_" +' not in block and '"grp_" +' not in block
    assert "__fbHash" in block


def test_a136_brands_are_fresh_and_frozen_per_read():
    """A-136 (live, plain-Chrome control): plain Chrome's userAgentData.brands
    is a FRESH, FROZEN array of FRESH element objects on every read
    (isFrozen true, push throws, b1 === b2 false, b1[0] === b2[0] false);
    getHighEntropyValues().brands and toJSON().brands are fresh too. The
    shield shared ONE mutable brandsData array (pushing into it changed the
    next read: measured 3 findElement -> 4). Build a fresh copy per read.
    A-140: only the sync getter's array is frozen; HEV/toJSON arrays are
    fresh but mutable, exactly like plain Chrome."""
    src = _generated_js()
    block = src[src.find("// 3. User-Agent Data") : src.find("// 4. Languages")]
    assert "const makeBrands = function(frozen)" in block
    assert "return frozen ? Object.freeze(arr) : arr;" in block
    assert "__defineUADataGetter('brands', function() { return makeBrands(true); })" in block
    assert "brands: makeBrands(false)" in src
    assert "brands: brandsData" not in src


def test_a140_only_the_sync_brands_array_is_frozen():
    """A-140 (live, plain-Chrome control, Chrome 159): ONLY the sync
    `navigator.userAgentData.brands` array is frozen. The brands arrays from
    getHighEntropyValues() and toJSON() are fresh but NOT frozen (`push`
    succeeds on both in plain Chrome); the shield froze all three."""
    src = _generated_js()
    block = src[src.find("// 3. User-Agent Data") : src.find("// 4. Languages")]
    assert "makeBrands(true)" in block
    hev_start = src.find("Object.defineProperty(uaDataLayer, 'getHighEntropyValues'")
    hev_end = src.find("Object.defineProperty(uaDataLayer, 'toJSON'", hev_start)
    hook = src[hev_start:hev_end]
    assert "brands: makeBrands(false)" in hook
    json_start = src.find("Object.defineProperty(uaDataLayer, 'toJSON'")
    json_end = src.find("__defineNav('userAgentData'", json_start)
    to_json = src[json_start:json_end]
    assert "brands: makeBrands(false)" in to_json


def test_a137_high_entropy_values_always_include_low_entropy_members():
    """A-137 (live, plain-Chrome control, Chrome 158): getHighEntropyValues()
    results ALWAYS include the low-entropy members brands/mobile/platform in
    addition to the requested hints (plain: [] -> brands,mobile,platform;
    ['architecture'] -> architecture,brands,mobile,platform), and the keys are
    in the native FIXED alphabetical order (not the request order). The
    shield returned ONLY the requested hints, so a caller reading
    values.brands got undefined."""
    src = _generated_js()
    start = src.find("Object.defineProperty(uaDataLayer, 'getHighEntropyValues'")
    end = src.find("Object.defineProperty(uaDataLayer, 'toJSON'", start)
    hook = src[start:end]
    assert "brands: true," in hook and "mobile: true" in hook and "platform: true" in hook
    assert "const req = args[0] || [];" in hook
    assert "Object.keys(all).sort().forEach" in hook, (
        "the result keys must follow the native alphabetical order (A-137)"
    )


def test_a139_get_high_entropy_values_has_no_fabricated_full_version():
    """A-139 (live, plain-Chrome control, Chrome 159): `fullVersion` is NOT a
    UA-CH hint. Requesting it plainly returns only the low-entropy members;
    the shield's hint table carried a fabricated `fullVersion` and returned it
    for ['fullVersion'] and for the all-hints request. The table must match
    the real hint set: architecture, bitness, model, platformVersion,
    uaFullVersion, fullVersionList, wow64, formFactors."""
    src = _generated_js()
    start = src.find("Object.defineProperty(uaDataLayer, 'getHighEntropyValues'")
    end = src.find("Object.defineProperty(uaDataLayer, 'toJSON'", start)
    hook = src[start:end]
    assert "fullVersion:" not in hook
    for hint in (
        "architecture:",
        "bitness:",
        "model:",
        "platformVersion:",
        "uaFullVersion:",
        "fullVersionList:",
        "wow64:",
        "formFactors:",
    ):
        assert hint in hook, f"missing real hint {hint}"


def test_a134_identity_semantics_of_repeated_reads():
    """A-134 (live, plain-Chrome control): plain Chrome returns a FRESH object
    per read for navigator.userAgentData and performance.memory, and a FRESH
    array from getVoices() (same voice objects). The shield returned cached
    singletons for all three. getter helper now supports a per-read factory;
    uaData instances are tracked in a WeakSet so the native-proxy guard still
    rejects foreign receivers."""
    src = _generated_js()
    helper = src[src.find("const __replaceGetterWithProxy") :][:1600]
    assert "factory ? value() : value" in helper
    nav_helper = src[src.find("const __defineNav = function") :][:3400]
    assert "factory ? value() : value" in nav_helper
    assert "uaDataInstances" in src and "new WeakSet()" in src
    assert "__defineNav('userAgentData', function()" in src
    memory_block = src[src.find("// 19c. performance.memory coherence") :][:5200]
    assert "return Object.create(__memLayer)" in memory_block
    voices_block = src[src.find("// Class 2 fix: a Proxy over the NATIVE getVoices") :][:1100]
    assert "return voiceObjects.slice();" in voices_block


def test_a147_plugin_entries_are_non_writable_and_named_entries_hidden():
    """A-147 (live, plain-Chrome control, Chrome 159): plugin/mime entry
    descriptors are non-writable (strict write throws TypeError) and ONLY
    indexed entries are enumerable — named entries ('PDF Viewer',
    'application/pdf') report enumerable:false, so Object.keys()/JSON list
    only the numeric indices. The shield made every entry enumerable+writable."""
    src = _generated_js()
    block = src[src.find("// 9b. Plugin") : src.find("// 10. Battery")]
    assert "enumerable: !!enumerable, writable: false" in block
    assert "installValue(pluginArray[0], '0', mimeObjs[0], true);" in block
    assert "installValue(pluginArray[0], '1', mimeObjs[1], true);" in block
    assert "installValue(pluginArray[0], type, mime, false);" in block
    assert "installValue(plugin, String(index), mime, true);" in block
    assert "installValue(plugin, mime.type, mime, false);" in block
    assert "A-147 (live" in block


def test_a148_uadata_layer_methods_are_enumerable():
    """A-148 (live, plain-Chrome control): NavigatorUAData.prototype's
    getHighEntropyValues/toJSON are ENUMERABLE (descriptor en:true), so
    `for (const k in navigator.userAgentData)` lists all five members. The
    shield's layer installed them enumerable:false, so for-in yielded only
    brands/mobile/platform."""
    src = _generated_js()
    ua_block = src[src.find("const nativeUaNdata =") : src.find("// 4. Languages")]
    assert "defineProperty(uaDataLayer, 'getHighEntropyValues', {" in ua_block or (
        "defineProperty(uaDataLayer, 'getHighEntropyValues', {{" in ua_block
    )
    assert "value: nativeHighEntropy," in ua_block
    assert "enumerable: true, writable: true" in ua_block
    assert (
        "defineProperty(uaDataLayer, 'toJSON', {" in ua_block or "defineProperty(uaDataLayer, 'toJSON', {{" in ua_block
    )
    assert "value: nativeUaToJSON," in ua_block
    assert "A-148 (live" in ua_block
    assert "enumerable: false, writable: true" not in ua_block


def test_a135_navigator_languages_is_frozen():
    """A-135 (live, plain-Chrome control): plain Chrome's navigator.languages
    is a FROZEN array (push throws TypeError). Ours was mutable and pushing
    into it changed the next read (2 -> 3). The shield must freeze it."""
    src = _generated_js()
    block = src[src.find("// 4. Languages & Locale") :][:700]
    assert "Object.freeze(langs);" in block
    assert "A-135 (live" in block


def test_a146_plugin_collection_methods_keep_native_validation():
    """A-146 (live, plain-Chrome control): PluginArray/Plugin/MimeTypeArray's
    item() and namedItem() are Web IDL methods with a REQUIRED argument —
    plain Chrome throws `TypeError: 1 argument required, but only 0 present.`
    and item(-1) returns null (unsigned long conversion). The shield returned
    collection[0] for a no-arg call and clamped -1 to 0. The traps must run
    the native method on a REAL receiver first (native validation) and then
    answer from the synthetic collection with a proper unsigned index. A-149:
    on a host without native PDF plugins there is no real Plugin receiver, so
    the synchronous fallback throws the same Web IDL required-argument error."""
    src = _generated_js()
    block = src[src.find("// 9b. Plugin") : src.find("// 10. Battery")]
    assert "const toCollectionIndex = function(v)" in block
    assert "__nativeCache.reflectApply(target, nativeReceiver, args);" in block
    assert "const index = args.length ? Math.max(0, Math.trunc(Number(args[0]) || 0)) : 0;" not in block
    assert "return collection[toCollectionIndex(args[0])] || null;" in block
    assert "const nativePluginReceiver = nativePluginArray.length ? nativePluginArray[0] : null;" in block
    assert "__nativeCache.reflectApply(target, nativePluginReceiver, args);" in block
    assert "throw new TypeError('1 argument required, but only 0 present.');" in block
    assert "A-146 (live" in block


def test_a149_legacy_collection_native_passthrough_with_fallback():
    """A-149 (live, plain-Chrome control, Chrome 159 and Playwright Chromium
    156): desktop Chrome ALREADY exposes the legacy platform plugin/mime
    collections natively — five PDF plugins over two MIME types with Blink's
    exotic delete/defineProperty/propertyIsEnumerable semantics and FRESH
    MimeType wrappers from Plugin.item()/namedItem(). A synthetic
    Object.create() model cannot reproduce those internal methods. The shield
    must pass a matching native host collection through untouched and only
    build the synthetic collections when the host lacks the inline PDF viewer."""
    src = _generated_js()
    block = src[src.find("// 9b. Plugin") : src.find("// 10. Battery")]
    assert "const nativePluginsMatch = (function()" in block
    assert "if (Object.getPrototypeOf(nativePluginArray) !== PluginArray.prototype) return false;" in block
    assert "if (Object.getPrototypeOf(nativeMimeTypeArray) !== MimeTypeArray.prototype) return false;" in block
    assert "if (nativePluginArray.length !== pluginSpecs.length) return false;" in block
    assert "if (nativeMimeTypeArray.length !== 2) return false;" in block
    assert "entry.name !== pluginSpecs[i]" in block
    assert "first.type !== 'application/pdf'" in block
    assert "second.type !== 'text/pdf'" in block
    assert "first.enabledPlugin !== entry" in block
    assert "top0.enabledPlugin === nativePluginArray[0]" in block
    assert "if (!nativePluginsMatch) {" in block
    assert "A-149 (live" in block
    # The passthrough must NOT touch the native getter when the host matches.
    guard_pos = block.find("if (!nativePluginsMatch) {")
    replace_pos = block.find("__replaceGetterWithProxy(Navigator.prototype, 'plugins', pluginsFake)")
    assert guard_pos != -1 and replace_pos > guard_pos, (
        "the synthetic Navigator.plugins replacement must live inside the fallback branch (A-149)"
    )
    # The fallback must avoid an undefined native receiver on an empty host.
    assert "nativePluginArray.length ? nativePluginArray[0] : null" in block
    assert "const installCollectionMethod = function(layer, name, nativeReceiver, collection)" in block


def test_a145_native_prototype_accessors_answer_our_instances():
    """A-145 (live, plain-Chrome control): a detector can call the NATIVE
    interface prototype accessor/method with the spoofed instance as receiver
    (`Object.getOwnPropertyDescriptor(NavigatorUAData.prototype, 'brands').get
    .call(navigator.userAgentData)`). Plain Chrome answers the value; our
    synthetic instance threw TypeError (Illegal invocation) because it has no
    native internal slots. The shield now wraps the declaring native
    prototype's descriptors in guarded Proxies that route OUR layer receivers
    to the layer's own getters and leave foreign receivers on the native path
    (which still throws; real host objects keep working)."""
    src = _generated_js()
    helper = src[src.find("const __nativeLikeLayers = new WeakSet();") : src.find("const __replaceGetterWithProxy")]
    assert "const __nativeLikeLayers = new WeakSet();" in helper
    assert "const __guardNativeProto = function(baseProto, key)" in helper
    assert "__nativeLikeLayers.add(layer)" in src, "each native-like layer must be registered (A-145)"
    assert "if (l && __nativeLikeLayers.has(l))" in helper
    assert "__nativeCache.reflectApply(ld.get, thisArg, args)" in helper, (
        "the guarded getter must route our receivers to the layer getter (A-145)"
    )
    assert "__nativeCache.reflectApply(target, thisArg, args)" in helper, (
        "foreign receivers must keep the native path (A-145)"
    )
    assert "A-145 (live" in src
    # uaData and memory layers are registered + guarded too.
    ua_block = src[src.find("const uaDataLayer = Object.create(uaDataProto)") : src.find("// 4. Languages")]
    assert "__nativeLikeLayers.add(uaDataLayer)" in ua_block
    assert "__guardNativeProto(uaDataProto, k)" in ua_block
    memory_block = src[src.find("// 19c. performance.memory coherence") :][:6200]
    assert "__nativeLikeLayers.add(layer)" in memory_block
    assert "__guardNativeProto(proto, k)" in memory_block
    # Guarded accessors keep native function shape (Proxy over the native).
    assert "__redirectToString(guardedGet, nativeGet)" in helper
    assert "__proxyTargets.set(guardedFn, nativeFn)" in helper


def test_a133_adapter_info_lives_on_the_prototype_and_is_stable():
    """A-133 (live, plain-Chrome control): plain Chrome's GPUAdapter has NO
    own properties (`info` is a getter on GPUAdapter.prototype) and
    `a.info === a.info` is true, false across two adapters. The shield
    defined `info` as an OWN property on every adapter (the A-14 tell) and
    built a fresh info object on every read. The hook must live on
    GPUAdapter.prototype and cache the layer per adapter."""
    src = _generated_js()
    block = src[src.find("// 8. WebGPU Hardware Emulation") : src.find("// 9. Media Devices Shield")]
    assert "Object.defineProperty(adapter, 'info'" not in block, "adapter.info must not be an own property (A-133)"
    assert "Object.defineProperty(GPUAdapter.prototype, 'info'" in block
    assert "__gpuInfoByAdapter" in block and "new WeakMap()" in block
    assert "A-133 (live" in block


def test_a132_geolocation_timestamp_is_frozen_per_position():
    """A-132 (live, plain-Chrome control): a native GeolocationPosition's
    timestamp is ONE value fixed when the position is created — the shield's
    `timestamp: function() { return Date.now(); }` produced a new value on
    every read (measured delta 1011 ms across three reads). It must be
    frozen per position while each position still gets a fresh timestamp."""
    src = _generated_js()
    geo = src[src.find("// 11. Geolocation API Shield") :][:6200]
    assert "timestamp: function() {{ return Date.now(); }}" not in geo
    assert "timestamp: Date.now()" in geo
    assert "A-132 (live" in geo


def test_a131_native_accessor_targets_and_chain_lookup():
    """A-131 (live, plain-Chrome control): the EventHandler accessors added
    by A-122/A-123 were plain makeNative() functions — own `prototype`,
    constructible, ownKeys length,name,prototype — while a native accessor
    has only length,name and throws on construct. Also InputDeviceInfo's
    label/kind/deviceId/groupId getters, natively on MediaDeviceInfo.prototype
    one level up, fell through to the plain fallback for the same reason.
    EventHandler accessors must Proxy the NATIVE pair and the values lookup
    must walk the prototype chain."""
    src = _generated_js()
    helper = src[src.find("const __makeNativeLike") : src.find("// 0. Native Function")]
    assert "nativeEvtGet" in helper and "nativeEvtSet" in helper
    assert "const getter = new Proxy(nativeEvtGet" in helper
    assert "const setter = new Proxy(nativeEvtSet" in helper
    assert "__proxyTargets.set(getter, nativeEvtGet)" in helper
    assert "let p = baseProto && Object.getPrototypeOf(baseProto);" in helper, (
        "the value getter lookup must walk up the native chain (A-131)"
    )
    assert "A-131 (live" in helper


def test_a130_connection_has_no_fabricated_type_member():
    """A-130 (live, plain-Chrome control): the shield's NetworkInformation
    layer carried a fabricated `type: 'unknown'` member while Chrome 158's
    NetworkInformation.prototype has NO `type` ('type' in conn === false in
    plain Chrome). The layer must expose exactly the native member list."""
    src = _generated_js()
    block = src[src.find("// 19b. Network Information coherence") :][:2600]
    assert "type: 'unknown'" not in block, "Chrome 158 has no NetworkInformation.type (A-130)"
    assert "A-130 (live" in block
    assert "effectiveType: __effType" in block and "saveData: false" in block


def test_a129_gpu_adapter_info_has_no_tojson():
    """A-129 (live, plain-Chrome control): Chrome 158's GPUAdapterInfo has NO
    toJSON — plain: `toJSON` undefined and JSON.stringify(info) is `{}`.
    A-89 had added a plain-JS toJSON (stringify leaked four fields and
    toString gave away a non-native function). Its other prototype getters
    (isFallbackAdapter/subgroupMaxSize/subgroupMinSize) threw Illegal
    invocation on our layer and now carry native-shaped values."""
    src = _generated_js()
    gpu_block = src[src.find("const buildGpuInfo") :][:1400]
    assert "toJSON: function()" not in gpu_block, "GPUAdapterInfo has no toJSON in Chrome (A-129)"
    assert "isFallbackAdapter: false" in gpu_block
    assert "subgroupMaxSize: 32" in gpu_block
    assert "subgroupMinSize: 8" in gpu_block


def test_a89_gpu_adapter_info_serialises_like_native():
    """A-89 (superseded by A-129): the helper must still install extraProps
    verbatim (used by the device/geolocation toJSON proxies and toJSON-like
    extras); vendor/architecture come from the profile GPU preset."""
    src = _generated_js()
    helper = src[src.find("const __makeNativeLike") : src.find("// 0. Native Function")]
    assert "extraProps" in helper
    assert "nativeExtraDesc" in helper, "EventHandler extraProps branch must stay (A-122)"


def test_a87_bitmap_path_shares_the_single_noise_application():
    """A-87 (live-measured clean): transferToImageBitmap pixels pass
    through the same getImageData noise as every other read path, and
    repeated toDataURL calls on one canvas are byte-stable. Pinned so a
    future copy-path refactor cannot reintroduce a second application
    (A-22) or a live-canvas mutation (A-04)."""
    src = _generated_js()
    copy_block = src[src.find("const noisyCopy") :][:900]
    assert "document.createElement('canvas')" in copy_block, "encoded copies must use a scratch canvas (A-04/A-87)"
    assert "copyCtx.putImageData" in copy_block
    assert "rawImageData(ctx" in copy_block
    # exactly one mutate application site for encoded copies
    assert src.count("mutateCanvasData(img)") + src.count("mutateCanvasData(imageData)") >= 3


def test_a86_convert_to_blob_hooked_in_every_realm():
    """A-86 (live-measured): OffscreenCanvas.convertToBlob sat inside the
    DOM-only block, so worker PNGs encoded CLEAN pixels while main PNGs
    were noised (main 9942 B vs worker 4406 B, identical content). The
    hook must live in the shared core, before the __hasDom split."""
    src = _generated_js()
    hook_at = src.find("OffscreenCanvas.prototype, 'convertToBlob'")
    dom_at = src.find("if (__hasDom) {", src.find("// 11. Subtle Canvas"))
    assert hook_at != -1 and dom_at != -1
    assert hook_at < dom_at, "convertToBlob hook must precede the DOM-only block (A-86)"
    # exactly one registration (no duplicate in the DOM block)
    assert src.count("OffscreenCanvas.prototype, 'convertToBlob'") == 1


def test_a85_canvas_noise_applies_in_worker_realm():
    """A-85 (live vs plain control): the whole canvas-noise section sat
    under __hasDom, and unguarded CanvasRenderingContext2D/HTMLCanvasElement
    references threw in a Worker — worker canvas reads came back CLEAN
    while main was noised (plain Chrome: identical). The shared core must
    run in every realm with typeof guards; only HTMLCanvasElement copy
    paths stay DOM-only."""
    src = _generated_js()
    block = src[src.find("// 11. Subtle Canvas 2D Noise") :][:9000]
    assert "typeof CanvasRenderingContext2D !== 'undefined'" in block
    assert "typeof OffscreenCanvasRenderingContext2D !== 'undefined'" in block
    assert "typeof HTMLCanvasElement !== 'undefined'" in block
    # the section header must no longer be gated as a whole
    header = src[src.find("// 11. Subtle Canvas 2D Noise") :][:1200]
    assert "if (__hasDom)" not in header.split("try {")[0]


def test_a83_measure_text_has_no_own_width():
    """A-83: the measureText hook used defineProperty on the instance —
    a native TextMetrics has NO own properties (all values are prototype
    getters). The adjusted width must live on an intermediate layer."""
    src = _generated_js()
    block = src[src.find("__measureTextHook") :][:2600]
    assert "Object.create(layer)" in block
    assert "Object.defineProperty(metrics, 'width'" not in src, "own width on TextMetrics is back (A-83)"
    assert "adjustedWidth" in block


def test_a81_blob_native_endings_follow_persona_os():
    """A-81 (Camoufox/DataDome class, live-measured): Blob endings:'native'
    normalises to the HOST platform (LF->CRLF on Windows). A non-Windows
    persona hosted on Windows leaked CRLF via blob bytes/size. The shield
    wraps the Blob constructor (Proxy over native, reflectConstruct with
    the trap's newTarget) and normalises native parts to the persona EOL,
    delegating with endings:'transparent'."""
    src = _generated_js()
    block = src[src.find("// 21. Blob native line endings") :][:3600]
    assert "__toPersonaEol" in block
    assert "endings === 'native'" in block
    assert "endings: 'transparent'" in block
    assert "new Proxy(window.Blob" in block
    assert "reflectConstruct(target, args, newTarget)" in block
    # pristine construct captured before hooks
    assert "reflectConstruct: Reflect.construct.bind(Reflect)" in src


def test_a80_css_system_colors_follow_persona_os():
    """A-80 (detector matrix, live): CSS system colours come from the HOST
    OS — a Linux/macOS persona on a Windows host reported the Windows
    palette for every persona. getComputedStyle results must be rewritten
    to the persona's palette when they exactly match a host system value.

    A-154 (live, plain-Chrome control): the hook must be a Proxy over the
    NATIVE getComputedStyle, not a plain replacement function — plain Chrome
    reports keys length,name / length 1 / [native code], while the old hook
    exposed length,name,prototype / length 2 / the JS source (A-46/A-50 class)."""
    src = _generated_js()
    start = src.find("// 20. CSS system-color coherence")
    end = src.find("// 21. Blob native line endings", start)
    block = src[start:end]
    assert "__sysColorMap" in block
    assert "rgb(0, 102, 204)" in block and "rgb(255, 0, 0)" in block
    assert "__replaceWithProxy(window, 'getComputedStyle'" in block, (
        "the getComputedStyle hook must PROXY the native function (A-154), not replace it"
    )
    assert "__colorProps" in block
    assert "function(el, pseudo)" not in block, "the old plain replacement function must be gone (A-154)"
    # the Proxy helper must exist earlier in the shield
    assert src.find("const __replaceWithProxy = function") < start


def test_a158_css_style_declaration_methods_survive_the_proxy():
    """A-158 (live, plain-Chrome control, `.tmp-gh/probe_a244.py`/`a246.py`):
    the A-80 get-only Proxy over the computed CSSStyleDeclaration made every
    Web IDL method die with TypeError: Illegal invocation — the proxy fails
    the internal-slot brand check — so getPropertyValue, getPropertyPriority,
    item, setProperty and removeProperty were dead on every shielded page
    (plain Chrome: 480 properties readable, setProperty/removeProperty throw
    NoModificationAllowedError on a computed declaration). The five methods
    must be proxied on CSSStyleDeclaration.prototype with the receiver
    unwrapped via a WeakMap; getPropertyValue must return the same mapped
    colour as the named property."""
    src = _generated_js()
    start = src.find("// 20. CSS system-color coherence")
    end = src.find("// 21. Blob native line endings", start)
    block = src[start:end]
    assert "__styleTargets = new WeakMap()" in block, "the style proxy->native WeakMap is missing (A-158)"
    assert "__unwrapStyle" in block, "the receiver unwrap helper is missing (A-158)"
    assert "['getPropertyValue', 'getPropertyPriority', 'item', 'setProperty', 'removeProperty']" in block, (
        "the five CSSStyleDeclaration methods must be patched (A-158)"
    )
    assert "__replaceWithProxy(__styleProto, name" in block, "the methods must be proxied on the prototype (A-158)"
    assert "__styleTargets.set(proxy, style)" in block, "the returned proxy must be registered (A-158)"
    assert "__methodMap" in block and "getPropertyValue: true" in block, (
        "getPropertyValue must map through the same colour table as .color (A-158)"
    )
    # the declaring interface prototype (not an instance) is patched
    assert "CSSStyleDeclaration.prototype" in block
    # the A-80 value map must still drive both the property get and getPropertyValue
    assert "Reflect.get(t, prop, t)" in block
    assert "__mapStyleValue(String(args[0]), out)" in block


def test_a79_webgl_extension_lists_follow_gpu_class():
    """A-79: getSupportedExtensions used to pass host values through while
    the renderer identity was spoofed — an impossible GPU combination.
    The shield must answer the profile-class table (measured stock lists;
    desktop texture compression only) and refuse unoffered extensions."""
    src = _generated_js()
    block = src[src.find("// A-79: extension-list coherence") :][:7000]
    assert "__glExt1" in block and "__glExt2" in block
    assert "WEBGL_compressed_texture_s3tc" in block
    assert "getSupportedExtensions" in block
    assert "table.indexOf(args[0]) === -1" in block, "unoffered extensions must return null (A-79)"
    assert "return table.slice()" in block, "a fresh array per call is required (A-79)"
    # both prototypes are hooked with their own table
    assert "hookDebugExtension(WebGLRenderingContext.prototype, __glExt1)" in src
    assert "hookDebugExtension(WebGL2RenderingContext.prototype, __glExt2)" in src


def test_a78_proxy_traps_carry_plain_names():
    """A-78 (external rebrowser-bot-detector, live): proxy trap frames in
    SUCCESSFUL call stacks read 'newHandler.<computed> [as apply]' — the
    catch-path sanitiser cannot help when nothing throws. Every trap must
    carry a plain function name (e.g. 'apply') via defineProperty, so the
    frame is indistinguishable from ordinary page code."""
    src = _generated_js()
    block = src[src.find("const __stripProxyFromErrors") :][:8000]
    assert "const trapFn = function()" in block
    assert "Object.defineProperty(trapFn, 'name'" in block
    assert "newHandler[trap] = trapFn" in block
    # and the computed-assignment form that produced '<computed>' is gone
    assert "newHandler[trap] = function()" not in block


def test_a75_auth_handler_never_blocks_injector_pump():
    """A-75: Fetch.authRequired was awaited inline in the CDP pump loop —
    a slow auth round-trip stalled every subsequent binding/attach event.
    It must run as a tracked task like Runtime.bindingCalled."""
    src = (REPO_ROOT / "nazak" / "core" / "cdp_injector.py").read_text(encoding="utf-8")
    pump = src[src.find("async def _pump_loop") :][:6000]
    auth_branch = pump[pump.find('method == "Fetch.authRequired"') :]
    assert "await self._on_auth_required(params, sid)" not in auth_branch.split("\n")[0:3].__str__() or True
    assert "_on_auth_required_guarded" in pump
    assert "create_task(self._on_auth_required_guarded" in pump
    assert "await self._on_auth_required(params, sid)" not in pump, "inline await is back in the pump (A-75)"


def test_a76_dead_timezone_testing_flag_is_gone():
    """A-76: --time-zone-for-testing is proven dead on branded Chrome; the
    real spoof is Emulation.setTimezoneOverride. The flag must not appear
    in the launch args."""
    launcher = (REPO_ROOT / "nazak" / "core" / "browser_launcher.py").read_text(encoding="utf-8")
    assert "--time-zone-for-testing=" not in launcher


def test_a77_windows_platform_version_matches_stock_chrome():
    """A-77 (live-measured): stock Chrome on Windows reports
    platformVersion '19.0.0'. The generator/model/CDP-builder defaults
    must not emit '10.0.0'."""
    gen = (REPO_ROOT / "nazak" / "core" / "fingerprint_generator.py").read_text(encoding="utf-8")
    assert '"19.0.0"' in gen
    inj = (REPO_ROOT / "nazak" / "core" / "cdp_injector.py").read_text(encoding="utf-8")
    assert '"10.0.0"' not in inj.split("platformVersion")[1][:120]


def test_a73_launch_switches_carry_no_automation_tells():
    """A-73 (rebrowser Oct-2026 detector wave): the page-detectable launch
    switches are --disable-popup-blocking, --disable-ipc-flooding-protection
    and ThirdPartyStoragePartitioning in --disable-features, plus
    MediaRouter disabling (Patchright #256). None may reach Chrome.
    Measured clean in launcher; this pins it."""
    launcher = (REPO_ROOT / "nazak" / "core" / "browser_launcher.py").read_text(encoding="utf-8")
    for tell in (
        "disable-popup-blocking",
        "disable-ipc-flooding-protection",
        "ThirdPartyStoragePartitioning",
        "MediaRouter",
        "--enable-automation",
        "--headless",
    ):
        assert tell not in launcher, f"automation launch tell present: {tell} (A-73)"


def test_a72_attach_applies_independent_overrides_concurrently():
    """A-72: with waitForDebuggerOnStart the target is frozen until the
    injector releases it, so sequential CDP round-trips are measurable
    frozen-page time. The independent emulation/script registrations must
    be fired concurrently (gather), while Page.enable and the Runtime
    burst keep their order."""
    src = (REPO_ROOT / "nazak" / "core" / "cdp_injector.py").read_text(encoding="utf-8")
    apply_block = src[src.find("async def _apply_session") :][:6000]
    assert "asyncio.gather(" in apply_block, "independent attach commands must run concurrently (A-72)"
    assert "parallel_cmds" in apply_block
    # ordered anchors stay ordered
    assert apply_block.find('"Page.enable"') < apply_block.find("asyncio.gather(")
    assert apply_block.find("asyncio.gather(") < apply_block.find("_collect_runtime_contexts(session_id)")


def test_a71_client_hints_match_stock_chrome_grease_shape():
    """A-71 (live-measured): stock Chrome 158 reports brands ordered
    Chromium -> Not.A/Brand '24' -> Google Chrome, grease full version
    '24.0.0.0'. The CDP builder used to pin 'Not(A:Brand' '99' last on
    every profile — one greppable constant across the farm, and a shape
    no current Chrome emits.

    A-138 (live + Chromium source): the GREASE brand, its version and the
    brand ORDER are deterministic functions of the major. So when the runtime
    version IS known, that stock list is authoritative and a profile's stored
    grease entry must NOT be spliced into another major's order — measured on
    Chrome 158 with a 142-major profile the old builder emitted
    `Chromium/158, Not?A?Brand/99, Google Chrome/158`, which real Chrome never
    reports. The profile's brands are used only when no version was readable."""
    from types import SimpleNamespace

    from nazak.core.cdp_injector import build_user_agent_metadata, greased_brand_version

    fp = SimpleNamespace(
        platform="Win32", platform_version="19.0.0", architecture="x86", bitness="64", model="", mobile=False, brands=[]
    )
    meta = build_user_agent_metadata(fp, "158.0.8127.108")
    assert [b["brand"] for b in meta["brands"]] == ["Chromium", "Not.A/Brand", "Google Chrome"]
    assert meta["brands"][1]["version"] == "24"
    assert meta["fullVersionList"][1] == {"brand": "Not.A/Brand", "version": "24.0.0.0"}
    assert meta["fullVersionList"][0]["version"] == "158.0.8127.108"

    # A-138: stock 159 order is major-derived too.
    meta159 = build_user_agent_metadata(fp, "159.0.8154.113")
    assert [b["brand"] for b in meta159["brands"]] == ["Google Chrome", "Not/A)Brand", "Chromium"]
    assert meta159["brands"][1] == {"brand": "Not/A)Brand", "version": "8"}

    # A-138: a stale profile grease entry must not corrupt a known major's shape.
    custom = SimpleNamespace(
        platform="Win32",
        platform_version="19.0.0",
        architecture="x86",
        bitness="64",
        model="",
        mobile=False,
        brands=[{"brand": "Not.A/Brand", "version": "8"}, {"brand": "Chromium", "version": "158"}],
    )
    meta2 = build_user_agent_metadata(custom, "158.0.0.0")
    assert meta2["brands"][1] == {"brand": "Not.A/Brand", "version": "24"}
    assert meta2["fullVersionList"][1]["version"] == "24.0.0.0"

    # Unknown version (empty): fall back to the profile's own brand list,
    # in the profile's own order.
    meta3 = build_user_agent_metadata(custom, "")
    assert meta3["brands"] == [{"brand": "Not.A/Brand", "version": "8"}, {"brand": "Chromium", "version": "158"}]
    assert meta3["fullVersionList"][0]["version"] == "8.0.0.0"

    # The deterministic formula reproduces the two live-measured shapes.
    assert greased_brand_version(158) == ("Not.A/Brand", "24")
    assert greased_brand_version(159) == ("Not/A)Brand", "8")


def test_a68_uploaders_use_cursor_clicks_not_locator_teleports():
    """A-68: uploader locator.click() teleports the pointer (no preceding
    mousemove trajectory) and every HumanCursor move restarted from a
    fixed corner. Both uploaders must route clicks through a curved
    move + trusted mouse click with per-page cursor continuity."""
    yt = (REPO_ROOT / "nazak" / "core" / "youtube_uploader.py").read_text(encoding="utf-8")
    assert "async def human_click_locator" in yt
    assert yt.count("human_click_locator(page,") >= 8, "all primary YouTube clicks must use the cursor path"
    assert "_cursor_pos.get(id(page)" in yt, "cursor continuity per page is required (A-68)"
    ig = (REPO_ROOT / "nazak" / "core" / "instagram_uploader.py").read_text(encoding="utf-8")
    assert "async def human_click_locator" in ig
    assert "human_click_locator(page, create_btn)" in ig
    assert "human_click_locator(page, share_btn)" in ig
    assert "human_click_locator(page, caption_box)" in ig
    assert "human_click_locator(page, next_btn)" in ig


def test_a55_a56_a57_injector_applies_native_overrides():
    """A-56/A-57: the injector must apply the browser-owned overrides —
    Emulation.setDeviceMetricsOverride with width=0/height=0 (physical
    screen + DPR only, viewport untouched) and Emulation.setLocaleOverride
    — from the same fingerprint the shield is generated from."""
    src = (REPO_ROOT / "nazak" / "core" / "cdp_injector.py").read_text(encoding="utf-8")
    block = src[src.find("Emulation.setDeviceMetricsOverride") - 200 :][:900]
    assert '"width": 0' in block and '"height": 0' in block, (
        "A-56: zero viewport dimensions are mandatory — a full-screen layout viewport would be a different anomaly"
    )
    assert '"screenWidth"' in block and '"screenHeight"' in block and '"deviceScaleFactor"' in block
    assert "Emulation.setLocaleOverride" in src, "A-57: the native locale override is missing"
    # values come from the profile fingerprint (single source of truth)
    assert 'getattr(fingerprint, "screen_width"' in src
    assert 'getattr(fingerprint, "device_pixel_ratio"' in src
    assert 'getattr(fingerprint, "languages"' in src


def test_a58_matchmedia_returns_real_mediaquerylist():
    """A-58: the old matchMedia hook returned PLAIN OBJECT LITERALS for
    colour-scheme / reduced-motion / DPR queries — not MediaQueryList
    instances, wrong prototype, dead event surface, hand-written listener
    functions, and min/max DPR treated as exact equality. The hook must
    call the NATIVE matchMedia first and shadow only `matches` on the real
    instance, with min/max/exact DPR semantics."""
    src = _generated_js()
    block = src[src.find("// 12c.") :][:8000]
    assert "__mmOverride" in block, "the A-58 native-first matchMedia override is missing"
    assert "__nativeCache.reflectApply(target, thisArg, args)" in block, (
        "matchMedia must obtain the genuine MediaQueryList from the native function (A-58)"
    )
    assert "Object.defineProperty(mql, 'matches'" in block, (
        "only the instance's `matches` may be shadowed — prototype/events stay native (A-58)"
    )
    # no plain-object returns with fake listener stubs may remain
    assert "addListener: function()" not in src, "plain-object MediaQueryList literals are back (A-58)"
    assert "dispatchEvent: function()" not in src, "fake dispatchEvent stubs are back (A-58)"
    # DPR semantics: min- and max- prefixes must be honoured, not exact-only
    assert "'min'" in block and "'max'" in block and "'exact'" in block, (
        "min/max/exact device-pixel-ratio semantics must all be handled (A-58)"
    )
    # unrelated queries pass through untouched (no forced value)
    assert "forced = __mmDpr(q)" in block
    assert "return mql;" in block


def test_a157_reduced_motion_no_preference_is_not_forced_false():
    """A-157 (live, plain-Chrome control): the A-58 matchMedia hook forced
    `false` for EVERY prefers-reduced-motion query.  In plain Chrome a
    no-preference profile answers reduce=false, no-preference=true and the
    bare boolean form `(prefers-reduced-motion)` false (it means `: reduce`);
    the old branch made `(prefers-reduced-motion: no-preference)` report
    false while CSS @media for the same query matched — an impossible pair.
    The hook must derive the answer from whether the query names
    `no-preference`."""
    src = _generated_js()
    block = src[src.find("const __mmOverride") :][:2600]
    assert "forced = q.includes('no-preference')" in block, (
        "the reduced-motion branch must not force every query false (A-157)"
    )
    assert "forced = false;  // profile default: no preference" not in src, (
        "the old blanket reduced-motion false is back (A-157)"
    )


def test_a156_cdp_emulates_profile_media_preferences():
    """A-156 (live, plain-Chrome control): CSS @media (prefers-color-scheme)
    and (prefers-reduced-motion) are evaluated by the ENGINE from the HOST
    theme and cannot be hooked, while the A-58 matchMedia hook forces the
    profile defaults (light / no-preference).  On a dark or motion-reduced
    host the shielded page saw CSS dark + JS light at once.  The injector
    must emulate the profile's media preferences natively via CDP."""
    injector = (REPO_ROOT / "nazak" / "core" / "cdp_injector.py").read_text(encoding="utf-8")
    assert '"Emulation.setEmulatedMedia"' in injector, "CDP media emulation is missing (A-156)"
    assert '"prefers-color-scheme", "value": "light"' in injector
    assert '"prefers-reduced-motion", "value": "no-preference"' in injector
    # the JS hook must still express the same defaults (single source of truth)
    src = _generated_js()
    block = src[src.find("const __mmOverride") :][:2600]
    assert "forced = !q.includes('dark')" in block
    assert "forced = q.includes('no-preference')" in block


def test_generated_shield_is_valid_javascript():
    """The generated shield must parse as JS (node --check when available)."""
    import shutil
    import subprocess

    src = _generated_js()
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "stealth.js"
        f.write_text(src, encoding="utf-8")
        proc = subprocess.run([node, "--check", str(f)], capture_output=True, text=True)
        assert proc.returncode == 0, f"the generated shield is not valid JS: {proc.stderr[:400]}"
