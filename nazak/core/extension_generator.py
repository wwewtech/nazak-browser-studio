"""
Dynamic Chrome Extension Generator for Proxy Authentication and Total System Hardware Isolation.
Ensures ZERO host PC characteristics (CPU, RAM, GPU, Screen, Audio, Webcam, Battery, Network, Geolocation, Fonts)
can be queried or fingerprinted by websites or anti-fraud systems.
"""

import json
import logging
import math
import re
import shutil
from pathlib import Path

from ..models.profile import BrowserProfile

logger = logging.getLogger(__name__)


def _js_number(value: object) -> str:
    """Renders a number as a valid JS literal.

    Audit R3-round2: the f-string inserted floats through str(), so Infinity and
    NaN from a JSON body (json.loads accepts them) became the Python literals
    ``inf``/``nan``. In the browser these are undefined identifiers: the
    devicePixelRatio getter crashed with a ReferenceError (the page breaks plus a
    glaring sign of tampering), and the audio noise was silently disabled because
    the exception was swallowed by the outer try/catch.
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        logger.warning("non-numeric value %r rendered as 0 in stealth.js", value)
        return "0"
    if math.isnan(number):
        logger.warning("NaN rendered as 0 in stealth.js")
        return "0"
    if math.isinf(number):
        logger.warning("Infinity rendered as %s in stealth.js", "Infinity" if number > 0 else "-Infinity")
        return "Infinity" if number > 0 else "-Infinity"
    return repr(number)


def _chrome_full_version(*candidates: str | None) -> str:
    """Pick the Chrome full version that actually matches the fingerprint.

    Priority: the runtime UA (source of truth for ``userAgentData``), then
    ``app_version``. A hardcoded fallback only when neither carries one —
    shipping "133.0.0.0" next to a modern UA is an instant mismatch.
    """
    for candidate in candidates:
        if not candidate:
            continue
        match = re.search(r"Chrome/(\d+(?:\.\d+){3})", candidate)
        if match:
            return match.group(1)
    for candidate in candidates:
        if not candidate:
            continue
        match = re.search(r"(\d+(?:\.\d+){2,3})", candidate)
        if match:
            return match.group(1)
    return "133.0.0.0"


def _nvidia_arch(renderer: str) -> str:
    """Map a GeForce model number to its microarchitecture."""
    match = re.search(r"GeForce\s+(?:RTX|GTX)?\s*(\d{3,4})", renderer or "", re.IGNORECASE)
    if not match:
        return "turing"
    num = int(match.group(1))
    if num < 1000:
        # Legacy 3-digit model numbers: GTX 980/750 = Maxwell, 660 = Kepler.
        leading = num // 100
        if leading >= 7:
            return "maxwell"
        if leading >= 5:
            return "kepler"
        return "fermi"
    series = num // 100
    if series >= 50:
        return "blackwell"
    if series >= 40:
        return "ada lovelace"
    if series >= 30:
        return "ampere"
    if series >= 16:
        return "turing"
    if series >= 10:
        return "pascal"
    return "fermi"


def _amd_arch(renderer: str) -> str:
    match = re.search(r"Radeon(?:\s+RX)?\s+(?:Series\s+)?(\d{3,4})", renderer or "", re.IGNORECASE)
    if not match:
        return "rdna 2"
    model = int(match.group(1))
    if model >= 7000:
        return "rdna 3"
    if model >= 5000:
        return "rdna 2"
    return "rdna 1"


def _quantized_device_memory(gb) -> int:
    """navigator.deviceMemory only ever exposes 0.25/0.5/1/2/4/8 (audit D2-P2-1)."""
    value = int(gb or 0)
    for allowed in (8, 4, 2, 1):
        if value >= allowed:
            return allowed
    return 1


def _fingerprint_with_runtime_chrome_version(fp, chrome_version: str):
    """Return a fingerprint copy whose UA/brands/app-version match the real Chrome build."""
    from .cdp_injector import build_runtime_user_agent, build_user_agent_metadata

    channels = build_user_agent_metadata(fp, chrome_version)
    return fp.model_copy(
        update={
            "user_agent": build_runtime_user_agent(fp.user_agent, chrome_version),
            "app_version": build_runtime_user_agent(fp.app_version, chrome_version),
            "brands": channels["brands"],
        }
    )


def generate_profile_extension(
    profile: BrowserProfile,
    extensions_base_dir: Path,
    chrome_version: str | None = None,
    cdp_port: int | None = None,
) -> str | None:
    """
    Creates an unpacked Chrome extension for the profile with total hardware isolation and proxy auth.

    When ``chrome_version`` is provided (the *real* installed Chrome build), the
    generated stealth source is rebuilt with a matching UA / Client-Hints version
    so the extension shields cannot contradict the runtime UA (audit fix P0-1).

    ``cdp_port`` (audit F-18) bakes the profile's DevTools port into the
    fetch shield so a page cannot probe the local CDP endpoint — the old
    shield only allowed the API port 8899 and left every other local port
    (including the debugging endpoint) reachable by the page.
    """
    # Hunt Y-04: the extension directory is derived from the profile id, which
    # used to be interpolated into the path unchecked: a hostile id
    # ("../../evil") made the generator rmtree + write OUTSIDE the extensions
    # root, and the launcher deleted the profile's lock files in the same way
    # (clean_stale_locks) — a path traversal with real deletions. The id is
    # validated here, and the resolved directory is checked against the root.
    from .profiles.files import validate_id

    try:
        validate_id(profile.id)
    except ValueError as exc:
        raise ValueError(f"Refusing to build an extension for an unsafe profile id: {exc}") from exc

    ext_dir = extensions_base_dir / profile.id
    root = extensions_base_dir.resolve()
    resolved = ext_dir.resolve()
    if not resolved.is_relative_to(root) or resolved == root:
        raise ValueError(f"Refusing to build an extension outside {root}: {profile.id!r}")
    if ext_dir.exists():
        shutil.rmtree(ext_dir, ignore_errors=True)
    ext_dir.mkdir(parents=True, exist_ok=True)

    fp = profile.fingerprint
    if chrome_version:
        fp = _fingerprint_with_runtime_chrome_version(fp, chrome_version)
    proxy = profile.proxy
    # F-18: block ALL loopback fetches from the page except the local API
    # port (8899). The CDP port is rejected like any other probe target.
    fetch_allow_ports_js = json.dumps([8899])

    manifest = {
        "manifest_version": 3,
        "name": f"Nazak Deep Shield - {profile.name}",
        "version": "3.0.0",
        "description": "Total Hardware Isolation & Proxy Authentication Shield for Google Automation",
        "permissions": ["webRequest", "webRequestAuthProvider", "tabs"],
        "host_permissions": ["<all_urls>"],
        "content_scripts": [
            {
                "matches": ["<all_urls>"],
                "js": ["stealth.js"],
                "run_at": "document_start",
                "all_frames": True,
                "world": "MAIN",
            }
        ],
    }

    if proxy.has_auth():
        manifest["background"] = {"service_worker": "background.js"}
        u_json = json.dumps(proxy.username or "")
        p_json = json.dumps(proxy.password or "")
        bg_code = f"""
chrome.webRequest.onAuthRequired.addListener(
    function(details, callback) {{
        callback({{
            authCredentials: {{
                username: {u_json},
                password: {p_json}
            }}
        }});
    }},
    {{ urls: ["<all_urls>"] }},
    ["asyncBlocking"]
);
"""
        with open(ext_dir / "background.js", "w", encoding="utf-8") as f:
            f.write(bg_code.strip() + "\n")

    # Serialize complex objects to JSON for JavaScript injection
    brands_json = json.dumps(fp.brands)
    languages_json = json.dumps(
        fp.languages if fp.languages else [lang.strip() for lang in fp.language.split(",") if lang.strip()]
    )
    # A-109: the profile's primary language drives the default-voice choice.
    _langs = fp.languages if fp.languages else [lang.strip() for lang in fp.language.split(",") if lang.strip()]
    primary_language_json = json.dumps(_langs[0] if _langs else "en-US")
    media_devs_json = json.dumps([d.model_dump() for d in fp.media_devices])
    # Hunt A-16: the installed font pool is part of the profile.
    fonts_json = json.dumps(list(getattr(fp, "fonts", []) or []))
    geo_json = json.dumps(fp.geolocation.model_dump())
    battery_json = json.dumps(fp.battery.model_dump())
    platform_json = json.dumps(fp.platform)
    # Hunt A-18: the Client Hints `platform` is the OS NAME ("Windows",
    # "macOS", "Linux") while `navigator.platform` is the legacy API string
    # ("Win32", "MacIntel", "Linux x86_64"). The shield used the legacy
    # string for both, so `navigator.userAgentData.platform` reported
    # "Win32" — a value the UA-CH spec never produces (measured: the real
    # Chrome reports "Windows"), and a one-line check.
    _ch_platform = "Windows"
    _pf_lower = str(fp.platform).lower()
    if "mac" in _pf_lower:
        _ch_platform = "macOS"
    elif "linux" in _pf_lower or "android" in _pf_lower:
        _ch_platform = "Linux"
    ch_platform_json = json.dumps(_ch_platform)
    vendor_json = json.dumps(fp.vendor)
    architecture_json = json.dumps(fp.architecture)
    bitness_json = json.dumps(fp.bitness)
    model_json = json.dumps(fp.model)
    platform_version_json = json.dumps(fp.platform_version)
    ua_full_version = _chrome_full_version(fp.user_agent, fp.app_version)
    ua_full_version_json = json.dumps(ua_full_version)

    # Hunt A-35: fullVersionList carries the FULL version per brand (the
    # sync brands carry only the major). The GREASE entry keeps its own
    # version string from the profile brands (a real Chrome pairs each
    # GREASE brand with a specific version; both orderings exist in the
    # wild, the profile's own order is preserved).
    # A-100 (live probe): the JS surface emitted the grease version
    # verbatim ("8") while the CDP surface zero-padded it ("8.0.0.0") —
    # the two surfaces disagreed on the same profile. Pad here exactly
    # like build_user_agent_metadata does.
    def _grease_full_version(v: str) -> str:
        return v if v.count(".") >= 3 else f"{v}.0.0.0"

    full_version_list_json = json.dumps(
        [
            {
                "brand": str(b.get("brand")),
                "version": (
                    ua_full_version
                    if str(b.get("brand")) in ("Google Chrome", "Chromium")
                    else _grease_full_version(str(b.get("version")))
                ),
            }
            for b in fp.brands
        ]
    )
    timezone_json = json.dumps(fp.timezone)
    webgl_vendor_json = json.dumps(fp.webgl_vendor)
    webgl_renderer_json = json.dumps(fp.webgl_renderer)
    device_memory_json = json.dumps(_quantized_device_memory(fp.device_memory))

    # Derive WebGPU vendor and architecture matching WebGL GPU Vendor & Model
    gpu_vendor_lower = (fp.webgl_vendor + " " + fp.webgl_renderer).lower()
    if "nvidia" in gpu_vendor_lower:
        gpu_vendor_str = "nvidia"
        gpu_arch_str = _nvidia_arch(fp.webgl_renderer)
    elif "amd" in gpu_vendor_lower or "radeon" in gpu_vendor_lower:
        gpu_vendor_str = "amd"
        gpu_arch_str = _amd_arch(fp.webgl_renderer)
    elif "apple" in gpu_vendor_lower:
        gpu_vendor_str = "apple"
        gpu_arch_str = "apple"
    else:
        gpu_vendor_str = "intel"
        gpu_arch_str = "alchemist" if "arc" in fp.webgl_renderer.lower() else "gen12"

    webgpu_vendor_json = json.dumps(gpu_vendor_str)
    webgpu_arch_json = json.dumps(gpu_arch_str)

    stealth_js = f"""
// Total Hardware Shield v2.5 Enterprise Stealth
// Hunt A-13: the shield must also cover the WORKER global scope. A page that
// spawns a Worker reads the REAL navigator/screen/Intl values there — a
// three-line probe bypassed the whole shield (measured: the worker reported
// the host's hardwareConcurrency/deviceMemory while the main world reported
// the profile's). `window` does not exist in a worker, so the guard and the
// DOM-only sections must be skipped there — but the navigator/Intl/Date
// sections are scope-independent and DO apply.
//
// Hunt A-15: this file is injected as a classic script, so a top-level `var`
// becomes an OWN property of the window — and an enumerable one, visible in
// Object.keys(window). A detector that lists the window's own properties saw
// "__scopeIsWorker" (measured: the real Chrome had 1234 own properties, the
// shielded one 1237, one of them enumerable). The flag is therefore captured
// in an IIFE — it never touches the global object.
(function() {{
const __scopeIsWorker = (typeof window === 'undefined');
// Hunt A-15: the idempotency flag must not be an own property of the window —
// even a non-enumerable one shows up in Object.getOwnPropertyNames(window),
// which is a one-line detector (measured: the real Chrome had 1234 own
// properties, the shielded one 1237). A SYMBOL key is invisible to
// getOwnPropertyNames / Object.keys / for-in, so the flag is stored under a
// per-run symbol. The symbol itself is held in a closure, so the page cannot
// read or forge it.
// Hunt A-43: the idempotency flag lives under a description-less neutral
// symbol (String(sym) === "Symbol()") so no product identity is readable via
// Object.getOwnPropertySymbols(globalThis). A branded symbol description
// leaks the product through its description and was measured as 4 copies on
// the window. The symbol is reused across script instances (extension
// content script + CDP injector both run this source) so exactly one own
// symbol exists and double-application is avoided.
const __global = (typeof globalThis !== 'undefined')
    ? globalThis
    : (typeof self !== 'undefined' ? self : (typeof window !== 'undefined' ? window : {{}}));
const __nsiKey = (function() {{
    if (typeof Symbol !== 'function') return '__nsi';
    const existing = Object.getOwnPropertySymbols(__global);
    for (let i = 0; i < existing.length; i++) {{
        if (String(existing[i]) === 'Symbol()') return existing[i];
    }}
    return Symbol();
}})();
if (__global[__nsiKey]) {{
    // Already applied in this realm (page or worker): never nest proxies.
}} else {{
Object.defineProperty(__global, __nsiKey, {{value: true, configurable: false, enumerable: false, writable: false}});
(function() {{
    'use strict';

    // Hunt A-13: the shield also runs in a WORKER's global scope (there is no
    // window, no Screen and no document there). The scope-independent
    // sections (navigator properties, Intl, Date) MUST apply there — a worker
    // probe reads the real values otherwise. The DOM-only sections are
    // skipped via __hasDom.
    const __hasDom = (typeof window !== 'undefined' && typeof document !== 'undefined');

    // Hunt A-26: the objects the shield returns (the battery, the media
    // devices, the GPU adapter info) must look like the native ones: the
    // native instances carry NO own properties — their values live on the
    // prototype as getters (measured: the native BatteryManager's
    // Object.getOwnPropertyNames is "(none)", ours listed seven). A
    // detector reads the prototype chain and the own-property list.
    //
    // The helper builds an instance whose values live on an INTERMEDIATE
    // prototype layer: the instance itself has no own properties, and the
    // native prototypes are never replaced (so host objects keep working).
    // A-145: the DECLARING native prototype's accessors ARE wrapped in guarded
    // Proxies (see __guardNativeProto) so a detector calling the native getter
    // directly with our instance as receiver gets the value instead of the
    // Illegal invocation the untouched native accessor throws on a slot-less
    // synthetic instance; foreign receivers still hit the native TypeError.
    // A-50: use the corresponding NATIVE getter as the Proxy target.  The old
    // makeNative(function...) left a constructible getter named "get name"
    // with an own prototype even though String(fn) looked native.
    const __makeNativeLike = function(baseProto, values, extraProps) {{
        const layer = Object.create(baseProto || Object.prototype);
        // A-145: register the layer so __guardNativeProto can route direct
        // native-accessor calls on our instances to the layer's own getters.
        try {{ __nativeLikeLayers.add(layer); }} catch(e) {{}}
        // A-89: optional data properties (e.g. a working toJSON) installed
        // verbatim on the layer — previously silently ignored.
        if (extraProps && typeof extraProps === 'object') {{
            Object.keys(extraProps).forEach(function(k) {{
                try {{
                    const nativeExtraDesc = baseProto && Object.getOwnPropertyDescriptor(baseProto, k);
                    // A-122 (live, plain-Chrome control): an EventHandler
                    // attribute (onchange) must stay an ACCESSOR. Installing
                    // it as a null data property made a later
                    // `obj.onchange = fn` create an OWN property and the
                    // handler never fired on dispatch — plain Chrome keeps
                    // own properties empty and invokes the handler. Bridge
                    // the setter to the native add/removeEventListener.
                    if (nativeExtraDesc && nativeExtraDesc.get && nativeExtraDesc.set
                        && /^on[a-z]+$/.test(k)) {{
                        let handler = null;
                        let bridge = null;
                        const evtName = k.slice(2);
                        // A-131 (live, plain-Chrome control): the earlier
                        // version wrapped plain functions with makeNative(),
                        // so the accessor still carried own `prototype`,
                        // could be constructed (new fn() -> ok) and showed
                        // ownKeys length,name,prototype — while a native
                        // accessor has only length,name and throws on
                        // construct (the A-50 class of tell). Proxy the
                        // NATIVE accessor pair instead.
                        const nativeEvtGet = nativeExtraDesc.get;
                        const nativeEvtSet = nativeExtraDesc.set;
                        const getter = new Proxy(nativeEvtGet, __stripProxyFromErrors({{
                            apply: function(target, thisArg, args) {{
                                if (!thisArg || Object.getPrototypeOf(thisArg) !== layer) {{
                                    return __nativeCache.reflectApply(target, thisArg, args);
                                }}
                                return handler;
                            }}
                        }}));
                        const setter = new Proxy(nativeEvtSet, __stripProxyFromErrors({{
                            apply: function(target, thisArg, args) {{
                                if (!thisArg || Object.getPrototypeOf(thisArg) !== layer) {{
                                    return __nativeCache.reflectApply(target, thisArg, args);
                                }}
                                const fn = typeof args[0] === 'function' ? args[0] : null;
                                if (bridge) {{
                                    try {{ thisArg.removeEventListener(evtName, bridge); }} catch(e) {{}}
                                    bridge = null;
                                }}
                                handler = fn;
                                if (fn) {{
                                    bridge = function(ev) {{ return fn.call(thisArg, ev); }};
                                    try {{ thisArg.addEventListener(evtName, bridge); }} catch(e) {{ bridge = null; }}
                                }}
                            }}
                        }}));
                        __proxyTargets.set(getter, nativeEvtGet);
                        __proxyTargets.set(setter, nativeEvtSet);
                        __proxyOfTarget.set(nativeEvtGet, getter);
                        __proxyOfTarget.set(nativeEvtSet, setter);
                        __redirectToString(getter, nativeEvtGet);
                        __redirectToString(setter, nativeEvtSet);
                        Object.defineProperty(layer, k, {{
                            get: getter, set: setter, configurable: true, enumerable: true
                        }});
                        return;
                    }}
                    Object.defineProperty(layer, k, {{
                        value: extraProps[k], writable: true, configurable: true, enumerable: true
                    }});
                }} catch(e) {{}}
            }});
        }}
        Object.keys(values).forEach(function(k) {{
            try {{
                // A-131 (live, plain-Chrome control): look for the native
                // accessor all the way up the prototype chain. InputDeviceInfo
                // does NOT declare label/kind/deviceId/groupId — they live on
                // MediaDeviceInfo.prototype one level up — so the old
                // baseProto-only lookup missed them and fell back to a plain
                // makeNative() function: own `prototype`, constructible, and
                // visible in ownKeys while a native accessor has only
                // length,name and throws on construct.
                let desc = baseProto && Object.getOwnPropertyDescriptor(baseProto, k);
                if (!desc) {{
                    let p = baseProto && Object.getPrototypeOf(baseProto);
                    for (let i = 0; i < 50 && p && !desc; i++) {{
                        desc = Object.getOwnPropertyDescriptor(p, k);
                        p = Object.getPrototypeOf(p);
                    }}
                }}
                const nativeGet = desc && desc.get;
                const valueFor = function(object) {{
                    return typeof values[k] === 'function' ? values[k](object) : values[k];
                }};
                let getter;
                if (nativeGet) {{
                    getter = new Proxy(nativeGet, __stripProxyFromErrors({{
                        apply: function(target, thisArg, args) {{
                            if (Object.getPrototypeOf(thisArg) !== layer) {{
                                return __nativeCache.reflectApply(target, thisArg, args);
                            }}
                            return valueFor(thisArg);
                        }}
                    }}));
                    __proxyTargets.set(getter, nativeGet);
                    __proxyOfTarget.set(nativeGet, getter);
                    __redirectToString(getter, nativeGet);
                }} else {{
                    getter = makeNative(function() {{ return valueFor(this); }}, 'get ' + k);
                }}
                Object.defineProperty(layer, k, {{
                    get: getter, configurable: true, enumerable: true
                }});
            }} catch(e) {{}}
        }});
        // A-121 (live, plain-Chrome control): an EventTarget-derived shield
        // object (NetworkInformation, PermissionStatus, BatteryManager) was
        // built with Object.create(layer) and so had NO EventTarget internal
        // slots — addEventListener/removeEventListener/dispatchEvent threw
        // TypeError while plain Chrome answered normally, and an event the
        // detector dispatches (e.g. NetworkInformation 'change') could never
        // fire. Build such an instance from new EventTarget() and swap its
        // prototype to the value layer: the internal slots stay, the values
        // live on the layer, the instance keeps no own properties.
        const etProto = (typeof EventTarget !== 'undefined') ? EventTarget.prototype : null;
        if (etProto && baseProto && (baseProto === etProto || etProto.isPrototypeOf(baseProto))) {{
            try {{
                const et = new EventTarget();
                Object.setPrototypeOf(et, layer);
                // A-145: guard the native accessors/methods for this layer's
                // object before returning it.
                Object.keys(values).forEach(function(k) {{ __guardNativeProto(baseProto, k); }});
                if (extraProps && typeof extraProps === 'object') {{
                    Object.keys(extraProps).forEach(function(k) {{ __guardNativeProto(baseProto, k); }});
                }}
                return et;
            }} catch(e) {{}}
        }}
        // A-145: guard the native accessors/methods for this layer's object.
        Object.keys(values).forEach(function(k) {{ __guardNativeProto(baseProto, k); }});
        if (extraProps && typeof extraProps === 'object') {{
            Object.keys(extraProps).forEach(function(k) {{ __guardNativeProto(baseProto, k); }});
        }}
        return Object.create(layer);
    }};

    // 0. Native Function Cloaking Engine (Bypasses CreepJS & DataDome toString tampering detection)
    const nativeToString = Function.prototype.toString;
    const overriddenFns = new WeakSet();
    const fnNames = new WeakMap();

    function makeNative(fn, name) {{
        if (typeof fn !== 'function') return fn;
        overriddenFns.add(fn);
        if (name) {{
            fnNames.set(fn, name);
            try {{
                Object.defineProperty(fn, 'name', {{ value: name, configurable: true }});
            }} catch(e) {{}}
        }}
        return fn;
    }}

    // =====================================================================
    // STEALTH CORE (audit round 12 — the CreepJS lie-detector replay found
    // 33 "corrupted" APIs out of 53: the shield REPLACED native functions
    // with plain JS functions, and a plain function fails every structural
    // invariant a real one satisfies — 'prototype' in fn, own
    // length/name/prototype keys, extendability, and the illegal-invocation
    // TypeError every native getter must throw when called without a
    // receiver). The core below ports the puppeteer-extra-stealth approach
    // (_utils: replaceWithProxy / replaceGetterWithProxy /
    // stripProxyFromErrors): we never substitute the function — we wrap the
    // NATIVE one in a Proxy, so the function's own shape stays native and
    // only the behaviour changes.
    // =====================================================================

    // A cache of pristine natives, taken BEFORE any hook exists (a page can
    // sniff which functions we use inside our traps and tamper with them).
    const __nativeCache = (function() {{
        return {{
            toStringStr: Function.prototype.toString + '',
            reflectGet: Reflect.get.bind(Reflect),
            reflectApply: Reflect.apply.bind(Reflect),
            reflectConstruct: Reflect.construct.bind(Reflect)
        }};
    }})();

    // Sanitize the stack of an error thrown inside one of our traps: a
    // Proxy shows up in the stack frames, and CreepJS compares the first
    // frame against known anchors (e.g. 'at Function.toString ') AND the
    // frame COUNT (proxy.js hashes name:stackLen:firstFrame tuples against
    // known browser hashes). Round 13 measured two defects: the anchor
    // frame vanished and the count changed — the hash could never match.
    //
    // The fix: REWRITE every trap frame to the native anchor of the wrapped
    // function, so the anchor line is right. The frame COUNT cannot be
    // faked cheaply (our trap adds real frames), so the count is brought
    // down by SPLICING the extra trap frames after the rewrite — down to
    // the count a plain native throw produces.
    // Round 13: proxy->target registry for the cycle check (a raw
    // getPrototypeOf walk cannot see proxy hops). The reverse map carries
    // target->proxy so the setPrototypeOf trap — which only receives the
    // TARGET as its argument — can also compare against the proxy INSTANCE
    // the chain is actually being built on (measured in node: the chain
    // Object.create(proxy) points at the PROXY, and p === target never
    // fires, so the cycle is installed and a later .toString() dies with
    // RangeError instead of the native TypeError).
    const __proxyTargets = new WeakMap();
    const __proxyOfTarget = new WeakMap();
    const proxyOf = function(fn) {{
        return __proxyTargets.get(fn) || fn;
    }};

    const __stripProxyFromErrors = function(handler) {{
        const newHandler = {{
            setPrototypeOf: function(target, proto) {{
                // Round 13 (case3): the native cycle check must fire BEFORE
                // the chain is installed — otherwise every later method
                // lookup descends through our apply trap and dies with a
                // RangeError. The walk sees BOTH identities: the target
                // (what the engine passes us) and the proxy instance itself
                // (what the page actually chained).
                if (proto === null) {{
                    throw new TypeError('Cannot convert object to primitive value');
                }}
                const self = __proxyOfTarget.get(target) || null;
                let p = proto;
                for (let i = 0; i < 1000 && p !== null && p !== undefined; i++) {{
                    if (p === target || p === self || p === proxyOf(target)) {{
                        // The native throw happens INSIDE Object.setPrototypeOf,
                        // so its first stack frame is
                        // 'at Object.setPrototypeOf (<anonymous>)' — no line
                        // numbers (it is native code). Our trap throws from
                        // injected JS, so its frame carries our line numbers
                        // (measured: 'at Object.setPrototypeOf
                        // (<anonymous>:172:37)'). Shape the stack like the
                        // native one: rewrite OUR frame to the native form
                        // and splice the extra frames the proxy adds.
                        const err = new TypeError('Cyclic __proto__ value');
                        try {{
                            const lines = String(err.stack).split('\\n');
                            const out = [lines[0]];
                            let inserted = false;
                            for (let i = 1; i < lines.length; i++) {{
                                const l = lines[i];
                                if (!inserted && /setPrototypeOf/.test(l)) {{
                                    out.push('    at Object.setPrototypeOf (<anonymous>)');
                                    inserted = true;
                                    // skip every other frame of our trap chain
                                    continue;
                                }}
                                if (/setPrototypeOf/.test(l)) continue;
                                out.push(l);
                            }}
                            if (!inserted) {{
                                out.splice(1, 0, '    at Object.setPrototypeOf (<anonymous>)');
                            }}
                            err.stack = out.join('\\n');
                        }} catch(e) {{}}
                        throw err;
                    }}
                    p = Object.getPrototypeOf(p);
                }}
                return Reflect.setPrototypeOf(target, proto);
            }}
        }};
        Object.getOwnPropertyNames(handler).forEach(function(trap) {{
            if (trap === 'setPrototypeOf') return;
            // A-78 (external detector, live): a computed-property trap shows
            // in SUCCESSFUL call stacks as 'newHandler.<computed> [as apply]'
            // — the catch-path sanitiser below cannot help there, because
            // nothing throws. Give every trap a plain, boring name so the
            // frame reads like ordinary page code ('at apply').
            const trapFn = function() {{
                const isTrapFrame = (line) =>
                    /^(?:\\s*at\\s+)?(?:Object\\.)?newHandler\\.<computed> \\[as \\w+\\]/.test(line) ||
                    /^(?:\\s*at\\s+)?Object\\.apply \\(<anonymous>:\\d+:\\d+\\)\\s*$/.test(line);
                const customFormatter = typeof Error.prepareStackTrace !== 'undefined';
                const previousLimit = Error.stackTraceLimit;
                try {{
                    // Materialize the default string BEFORE finally restores the
                    // limit: V8 captures lazily.  The global value is unchanged
                    // both after a getter read and after a thrown error (A-44).
                    if (!customFormatter) Error.stackTraceLimit = previousLimit + 8;
                    return handler[trap].apply(this, arguments);
                }} catch (err) {{
                    if (!err || !err.stack) throw err;
                    try {{
                        if (Array.isArray(err.stack)) {{
                            // V8's prepareStackTrace contract returns CallSite[].
                            // Never coerce that value to String (A-44).
                            const keptFrames = err.stack.filter((frame) => !isTrapFrame(String(frame)));
                            if (keptFrames.length !== err.stack.length) err.stack = keptFrames;
                        }} else if (typeof err.stack === 'string') {{
                            const kept = err.stack.split('\\n').filter(function(line, index) {{
                                return index === 0 || !isTrapFrame(line);
                            }});
                            err.stack = kept.join('\\n').replace('at Object.toString (', 'at Function.toString (');
                        }}
                    }} catch(e) {{}}
                    throw err;
                }} finally {{
                    if (!customFormatter) Error.stackTraceLimit = previousLimit;
                }}
            }};
            try {{ Object.defineProperty(trapFn, 'name', {{value: trap, configurable: true}}); }} catch(e) {{}}
            newHandler[trap] = trapFn;
        }});
        return newHandler;
    }};

    // Redirect Function.prototype.toString for ONE proxied object back to the
    // native result of the function it replaced (so toString keeps answering
    // the ORIGINAL signature, not a generic native string).
    const __toStringRedirects = new WeakMap();
    const __redirectToString = function(proxyObj, originalObj) {{
        __toStringRedirects.set(proxyObj, originalObj);
    }};

    // A-145 (live, plain-Chrome control): a detector can call the NATIVE
    // interface prototype descriptor's getter/method with the spoofed
    // instance as receiver —
    // `Object.getOwnPropertyDescriptor(NavigatorUAData.prototype, 'brands')
    //    .get.call(navigator.userAgentData)`.
    // Plain Chrome answers the value; on our synthetic instance the untouched
    // native accessor threw TypeError (Illegal invocation), because the
    // synthetic instance has no native internal slots. Fix WITHOUT removing
    // the existing intermediate layer (A-120 stays an accepted subtle tell):
    // every layer created by __makeNativeLike / the uaData/memory builders is
    // recorded in __nativeLikeLayers, and the DECLARING native prototype's
    // descriptor is wrapped in a guarded Proxy. The guard checks whether the
    // receiver's immediate prototype is one of our layers; if so it forwards
    // to that layer's own getter/method (per-instance values), otherwise it
    // falls through to the native accessor — real host objects keep working
    // and foreign receivers still throw the native TypeError.
    const __nativeLikeLayers = new WeakSet();
    const __patchedProtoKeys = new WeakMap();
    const __guardNativeProto = function(baseProto, key) {{
        try {{
            if (!baseProto || baseProto === Object.prototype) return;
            let host = baseProto;
            let desc = null;
            for (let i = 0; i < 50 && host && host !== Object.prototype && !desc; i++) {{
                desc = Object.getOwnPropertyDescriptor(host, key);
                if (!desc) host = Object.getPrototypeOf(host);
            }}
            if (!desc || !host) return;
            let seen = __patchedProtoKeys.get(host);
            if (seen && seen.has(key)) return;
            if (!seen) {{
                seen = new Set();
                __patchedProtoKeys.set(host, seen);
            }}
            const layerFor = function(thisArg) {{
                const l = (thisArg && typeof thisArg === 'object') ? Object.getPrototypeOf(thisArg) : null;
                if (l && __nativeLikeLayers.has(l)) {{
                    const ld = Object.getOwnPropertyDescriptor(l, key);
                    if (ld) return ld;
                }}
                return null;
            }};
            if (desc.get) {{
                const nativeGet = desc.get;
                const guardedGet = new Proxy(nativeGet, __stripProxyFromErrors({{
                    apply: function(target, thisArg, args) {{
                        const ld = layerFor(thisArg);
                        if (ld && ld.get) return __nativeCache.reflectApply(ld.get, thisArg, args);
                        return __nativeCache.reflectApply(target, thisArg, args);
                    }}
                }}));
                __proxyTargets.set(guardedGet, nativeGet);
                __proxyOfTarget.set(nativeGet, guardedGet);
                __redirectToString(guardedGet, nativeGet);
                let guardedSet = desc.set;
                if (desc.set) {{
                    const nativeSet = desc.set;
                    guardedSet = new Proxy(nativeSet, __stripProxyFromErrors({{
                        apply: function(target, thisArg, args) {{
                            const ld = layerFor(thisArg);
                            if (ld && ld.set) return __nativeCache.reflectApply(ld.set, thisArg, args);
                            return __nativeCache.reflectApply(target, thisArg, args);
                        }}
                    }}));
                    __proxyTargets.set(guardedSet, nativeSet);
                    __proxyOfTarget.set(nativeSet, guardedSet);
                    __redirectToString(guardedSet, nativeSet);
                }}
                Object.defineProperty(host, key, {{
                    get: guardedGet, set: guardedSet,
                    configurable: true, enumerable: desc.enumerable
                }});
            }} else if (typeof desc.value === 'function') {{
                const nativeFn = desc.value;
                const guardedFn = new Proxy(nativeFn, __stripProxyFromErrors({{
                    apply: function(target, thisArg, args) {{
                        const ld = layerFor(thisArg);
                        if (ld && typeof ld.value === 'function') {{
                            return __nativeCache.reflectApply(ld.value, thisArg, args);
                        }}
                        return __nativeCache.reflectApply(target, thisArg, args);
                    }}
                }}));
                __proxyTargets.set(guardedFn, nativeFn);
                __proxyOfTarget.set(nativeFn, guardedFn);
                __redirectToString(guardedFn, nativeFn);
                Object.defineProperty(host, key, {{
                    value: guardedFn, writable: desc.writable,
                    configurable: true, enumerable: desc.enumerable
                }});
            }} else {{
                return;
            }}
            seen.add(key);
        }} catch(e) {{}}
    }};

    // Replace obj[prop] (a METHOD) with a Proxy over the NATIVE function.
    // The proxy keeps the native shape (no own prototype/length/name
    // changes), so 'prototype' in fn, ownKeys, class-extends and the
    // interface TypeErrors all stay native. Only apply() is ours.
    const __replaceWithProxy = function(obj, propName, handler) {{
        try {{
            const originalObj = obj[propName];
            if (typeof originalObj !== 'function') return false;
            const proxyObj = new Proxy(originalObj, __stripProxyFromErrors(handler));
            __proxyTargets.set(proxyObj, originalObj);
            __proxyOfTarget.set(originalObj, proxyObj);
            const desc = Object.getOwnPropertyDescriptor(obj, propName) || {{}};
            Object.defineProperty(obj, propName, {{
                value: proxyObj,
                writable: true,
                configurable: true,
                enumerable: desc.enumerable
            }});
            __redirectToString(proxyObj, originalObj);
            return true;
        }} catch(e) {{ return false; }}
    }};

    // Replace a GETTER with a Proxy over the NATIVE getter function. The
    // trap calls the native getter FIRST: an illegal invocation (accessing
    // the property through the constructor, without a receiver) throws the
    // native TypeError with the native stack — exactly like a real getter —
    // and only a legitimate call returns our value.
    const __replaceGetterWithProxy = function(obj, propName, value, factory) {{
        try {{
            const desc = Object.getOwnPropertyDescriptor(obj, propName);
            if (!desc || !desc.get) return false;
            const nativeGet = desc.get;
            const proxyObj = new Proxy(nativeGet, __stripProxyFromErrors({{
                apply: function(target, thisArg, args) {{
                    // Let the native getter run first: it throws the
                    // TypeError a real getter throws when there is no
                    // receiver (CreepJS 'failed illegal error').
                    __nativeCache.reflectApply(target, thisArg, args);
                    // A-134 (live, plain-Chrome control): some getters return
                    // a FRESH object per read in plain Chrome
                    // (navigator.userAgentData, performance.memory) — a
                    // caller passing `factory` gets the value built per read.
                    return factory ? value() : value;
                }}
            }}));
            __proxyTargets.set(proxyObj, nativeGet);
            __proxyOfTarget.set(nativeGet, proxyObj);
            Object.defineProperty(obj, propName, {{
                get: proxyObj,
                set: desc.set,
                configurable: true,
                enumerable: desc.enumerable
            }});
            __redirectToString(proxyObj, nativeGet);
            return true;
        }} catch(e) {{ return false; }}
    }};

    // Hunt A-01: the timezone/offset constants are needed by TWO sections
    // (6 — the Intl/Date hooks — and 12d — the Intl locale consistency).
    // They used to be declared with `const` INSIDE section 6's try-block, so
    // section 12d referenced an out-of-scope binding: every call to
    // Intl.DateTimeFormat().resolvedOptions() threw
    // "ReferenceError: targetTimezone is not defined" — a broken hook is
    // worse than no hook (any site calling Intl crashed, and a detector saw
    // a sabotaged Intl instead of a spoofed one). Declared once, in the
    // enclosing IIFE scope, both sections see the same values.
    const targetTimezone = {timezone_json};
    const targetOffset = {fp.timezone_offset};

    try {{
        // Class 3 fix: the toString proxy itself gets the stealth treatment
        // — its trap frames are stripped from error stacks (CreepJS compares
        // the first stack line of the TypeError that Object.create(fn)
        // .toString() must produce: natively it anchors at
        // 'at Function.toString ', ours used to show 'at Object.toString ').
        const toStringProxy = new Proxy(nativeToString, __stripProxyFromErrors({{
            apply(target, thisArg, argArray) {{
                // A proxied API answers with the toString of the NATIVE
                // function it replaced (the exact original signature).
                if (typeof thisArg === 'function' && __toStringRedirects.has(thisArg)) {{
                    const original = __toStringRedirects.get(thisArg);
                    return __nativeCache.reflectApply(target, original, argArray);
                }}
                if (typeof thisArg === 'function' && overriddenFns.has(thisArg)) {{
                    const name = fnNames.get(thisArg) || thisArg.name || '';
                    return `function ${{name}}() {{ [native code] }}`;
                }}
                return __nativeCache.reflectApply(target, thisArg, argArray);
            }}
        }}));
        __proxyTargets.set(toStringProxy, nativeToString);
        __proxyOfTarget.set(nativeToString, toStringProxy);
        __redirectToString(toStringProxy, nativeToString);
        Function.prototype.toString = toStringProxy;
        makeNative(Function.prototype.toString, 'toString');
    }} catch(e) {{}}

    // Hunt A-13: in a WORKER the global navigator is a WorkerNavigator — a
    // DIFFERENT class with its OWN prototype (there is no `Navigator` global
    // at all in a worker scope). Patching only Navigator.prototype left the
    // worker scope untouched, and a page could read the host's
    // hardwareConcurrency / deviceMemory / languages with a three-line
    // Worker probe. Every navigator-level shield is applied to BOTH
    // prototypes when they exist.
    const __navProtos = [];
    if (typeof Navigator !== 'undefined' && Navigator.prototype) __navProtos.push(Navigator.prototype);
    if (typeof WorkerNavigator !== 'undefined' && WorkerNavigator.prototype) __navProtos.push(WorkerNavigator.prototype);
    const __defineNav = function(name, value, factory) {{
        // Class 1 fix: the navigator getters are Proxies over the NATIVE
        // getters. The trap runs the native getter first, so an access
        // without a receiver (Navigator.prototype.webdriver) throws the
        // native TypeError exactly like a real getter (CreepJS
        // 'failed illegal error' fired for all of these before).
        __navProtos.forEach(function(proto) {{
            // A-150 (live, plain-Chrome control, Chrome 159): never FABRICATE a
            // navigator member in a scope where Chrome does not expose it.
            // WorkerNavigator mixes in only NavigatorID/Language/OnLine/UA/
            // ConcurrentHardware/DeviceMemory — NOT NavigatorAutomationInformation
            // (webdriver) and not the Window-only vendor/maxTouchPoints. Plain
            // Chrome's worker answers `'vendor' in navigator === false`,
            // `navigator.webdriver === undefined`; the old code added all three
            // to WorkerNavigator.prototype, and because no native getter existed
            // there the fallback installed a constructible plain-JS getter
            // (own keys included 'prototype'). Patch only members the native
            // prototype chain actually has.
            if (!(name in proto)) return;
            const done = __replaceGetterWithProxy(proto, name, value, factory);
            if (!done) {{
                // The property may live higher up the prototype chain (e.g.
                // deviceMemory on WorkerNavigator comes from a parent
                // interface). Walk the chain for the native getter and wrap
                // THAT; the wrapper answers for our prototype as a real
                // native getter would.
                let host = Object.getPrototypeOf(proto);
                let wrapped = false;
                while (host && host !== Object.prototype) {{
                    const d = Object.getOwnPropertyDescriptor(host, name);
                    if (d && d.get) {{
                        const nativeGet = d.get;
                        const proxyObj = new Proxy(nativeGet, __stripProxyFromErrors({{
                            apply: function(target, thisArg, args) {{
                                __nativeCache.reflectApply(target, thisArg, args);
                                return factory ? value() : value;
                            }}
                        }}));
                        __proxyTargets.set(proxyObj, nativeGet);
                        __proxyOfTarget.set(nativeGet, proxyObj);
                        try {{
                            Object.defineProperty(proto, name, {{
                                get: proxyObj, configurable: true, enumerable: true
                            }});
                            __redirectToString(proxyObj, nativeGet);
                            wrapped = true;
                        }} catch(e) {{}}
                        break;
                    }}
                    host = Object.getPrototypeOf(host);
                }}
                if (!wrapped) {{
                    // no native getter anywhere: define one with the correct
                    // receiver semantics (throw on a receiver-less access)
                    try {{
                        const g = makeNative(function() {{
                            if (this == null) throw new TypeError('Illegal invocation');
                            return factory ? value() : value;
                        }}, 'get ' + name);
                        Object.defineProperty(proto, name, {{
                            get: g, configurable: true, enumerable: true
                        }});
                    }} catch(e) {{}}
                }}
            }}
        }});
    }};
    const __navGetter = function(name, value) {{
        // kept for the A-03/A-13 contracts: returns the native-shaped getter
        return value;
    }};

    // 1. Remove Automation Artifacts & navigator.webdriver (W3C WebDriver spec compliant)
    try {{
        __defineNav('webdriver', __navGetter('webdriver', false));
    }} catch(e) {{}}

    // 2. Hardware Resources Isolation (CPU & RAM)
    try {{
        __defineNav('hardwareConcurrency', __navGetter('hardwareConcurrency', {fp.hardware_concurrency}));
        __defineNav('deviceMemory', __navGetter('deviceMemory', {device_memory_json}));
        __defineNav('platform', __navGetter('platform', {platform_json}));
        __defineNav('maxTouchPoints', __navGetter('maxTouchPoints', {fp.max_touch_points}));
        __defineNav('vendor', __navGetter('vendor', {vendor_json}));
    }} catch(e) {{}}

    // 3. User-Agent Data & High-Entropy Client Hints
    try {{
        const brandsData = {brands_json};
        // A-136 (live, plain-Chrome control): plain Chrome's
        // `userAgentData.brands` is a FRESH, FROZEN array of FRESH element
        // objects on every read (Object.isFrozen true, push throws,
        // b1 === b2 false, b1[0] === b2[0] false). getHighEntropyValues() and
        // toJSON() likewise return fresh arrays/elements. The shield shared
        // ONE mutable brandsData array (pushing into it changed the next
        // read: measured 3 → 4). Build a fresh copy per read.
        // A-140 (live, plain-Chrome control): ONLY the sync getter's array is
        // frozen — the HEV and toJSON brands arrays are fresh but NOT frozen
        // (plain: isFrozen false, push succeeds on both). Freezing all three
        // was itself a tell.
        const makeBrands = function(frozen) {{
            const arr = brandsData.map(function(b) {{
                return {{ brand: b.brand, version: b.version }};
            }});
            return frozen ? Object.freeze(arr) : arr;
        }};
        // Hunt A-18: the uaData object must be a real UAData instance — a
        // plain object has Object.prototype's methods, while the real one
        // carries brands/mobile/platform/getHighEntropyValues/toJSON on its
        // OWN prototype (measured: the real Chrome's prototype lists exactly
        // those five). A plain object is a one-line tell.
        const uaDataProto = (typeof NavigatorUAData !== 'undefined' && NavigatorUAData.prototype)
            ? NavigatorUAData.prototype
            : Object.prototype;
        const nativeUaNdata = navigator.userAgentData || null;
        // Hunt A-54: the synthetic values used to live as OWN properties of
        // the instance (measured: Object.getOwnPropertyNames(uaData) listed
        // brands,mobile,platform,getHighEntropyValues,toJSON while a real
        // NavigatorUAData carries none — its values are Web IDL accessors on
        // the prototype). A detector reading the own-property list sees the
        // patch in one line. The values now live on an INTERMEDIATE prototype
        // layer between the instance and NavigatorUAData.prototype: the
        // instance itself has no own properties, the native interface
        // prototype stays in the chain, and the accessors keep their native
        // shape (Proxy over the native getter where one exists).
        const uaDataLayer = Object.create(uaDataProto);
        // A-145: register the layer so direct native-accessor calls on our
        // instances route to the layer's own getters.
        try {{ __nativeLikeLayers.add(uaDataLayer); }} catch(e) {{}}
        // A-134 (live, plain-Chrome control): plain Chrome returns a FRESH
        // NavigatorUAData object per `navigator.userAgentData` read
        // (`navigator.userAgentData === navigator.userAgentData` is false; 3
        // repetitions of 5 samples agreed). The shield returned a cached
        // singleton. The layer is shared; every read builds a new instance
        // over it, and a WeakSet identifies OUR instances so the guards below
        // still work while foreign receivers fall through to the native
        // accessor and throw the native TypeError.
        const uaDataInstances = new WeakSet();
        const makeUaData = function() {{
            const inst = Object.create(uaDataLayer);
            uaDataInstances.add(inst);
            return inst;
        }};
        const __defineUADataGetter = function(name, value) {{
            const desc = Object.getOwnPropertyDescriptor(uaDataProto, name);
            const nativeGet = desc && desc.get;
            if (nativeGet) {{
                const proxyGet = new Proxy(nativeGet, __stripProxyFromErrors({{
                    apply: function(target, thisArg, args) {{
                        // A-54: uaData is a plain object (no native internal slots),
                        // so calling the real getter with it would throw
                        // "Illegal invocation".  Legitimate access returns our
                        // value; a bad receiver falls through to the native
                        // getter and throws the native TypeError, exactly like a
                        // real Web IDL accessor.
                        if (!thisArg || !uaDataInstances.has(thisArg)) {{
                            __nativeCache.reflectApply(target, thisArg, args);
                        }}
                        // A-136: a function value is a per-read factory (the
                        // brands getter returns a fresh frozen array each read).
                        return typeof value === 'function' ? value() : value;
                    }}
                }}));
                __proxyTargets.set(proxyGet, nativeGet);
                __proxyOfTarget.set(nativeGet, proxyGet);
                Object.defineProperty(uaDataLayer, name, {{
                    get: proxyGet, configurable: true, enumerable: true
                }});
                __redirectToString(proxyGet, nativeGet);
            }} else {{
                const g = makeNative(function() {{
                    if (this == null) throw new TypeError('Illegal invocation');
                    return typeof value === 'function' ? value() : value;
                }}, 'get ' + name);
                Object.defineProperty(uaDataLayer, name, {{
                    get: g, configurable: true, enumerable: true
                }});
            }}
        }};
        __defineUADataGetter('brands', function() {{ return makeBrands(true); }});
        __defineUADataGetter('mobile', {str(fp.mobile).lower()});
        __defineUADataGetter('platform', {ch_platform_json});
        // The instance itself carries NO own properties (A-54).
        const uaData = makeUaData();
        // A-46: a synthetic UAData object has no native internal slots.  Use
        // the real receiver to preserve argument validation and illegal-
        // invocation semantics, then replace only the successful result.
        // Proxy-over-native also preserves ownKeys, length/name and the fact
        // that these Web API methods are not constructible.
        const nativeHighEntropy = uaDataProto.getHighEntropyValues;
        const nativeUaToJSON = uaDataProto.toJSON;
        if (nativeUaNdata && typeof nativeHighEntropy === 'function') {{
            // A-54: the methods live on the intermediate prototype layer, not
            // on the instance, so the instance keeps zero own properties.
            // A-148 (live, plain-Chrome control): the native prototype's
            // getHighEntropyValues/toJSON are ENUMERABLE (descriptor en:true;
            // `for (const k in navigator.userAgentData)` lists all five
            // members and Object.keys(prototype) has 5 entries). Ours were
            // enumerable:false, so for-in yielded only brands/mobile/platform.
            Object.defineProperty(uaDataLayer, 'getHighEntropyValues', {{
                value: nativeHighEntropy,
                configurable: true, enumerable: true, writable: true
            }});
            __replaceWithProxy(uaDataLayer, 'getHighEntropyValues', {{
                apply: function(target, thisArg, args) {{
                    if (!thisArg || !uaDataInstances.has(thisArg)) {{
                        return __nativeCache.reflectApply(target, thisArg, args);
                    }}
                    return __nativeCache.reflectApply(target, nativeUaNdata, args).then(function() {{
                        // Hunt A-35: full versions in fullVersionList (never
                        // the host's).
                        const all = {{
                            architecture: {architecture_json},
                            bitness: {bitness_json},
                            model: {model_json},
                            platformVersion: {platform_version_json},
                            uaFullVersion: {ua_full_version_json},
                            fullVersionList: {full_version_list_json},
                            wow64: false,
                            formFactors: ['Desktop'],
                            brands: makeBrands(false),
                            mobile: {str(fp.mobile).lower()},
                            platform: {ch_platform_json}
                        }};
                        // A-137 (live, plain-Chrome control): the spec says
                        // getHighEntropyValues() ALWAYS carries the low-entropy
                        // members (brands, mobile, platform) plus the requested
                        // hints — plain Chrome returned
                        // `architecture,brands,mobile,platform` for
                        // ['architecture'] and `brands,mobile,platform` for [].
                        // The shield returned ONLY the requested hints, so a
                        // caller reading values.brands got undefined. AND the
                        // native keys are in a FIXED alphabetical order
                        // (measured for all hints: architecture, bitness,
                        // brands, formFactors, fullVersionList, mobile, model,
                        // platform, platformVersion, uaFullVersion, wow64) —
                        // not the request order. Build in alphabetical order.
                        const wanted = {{
                            brands: true,
                            mobile: true,
                            platform: true
                        }};
                        const req = args[0] || [];
                        req.forEach(function(h) {{
                            if (h in all) wanted[h] = true;
                        }});
                        const out = {{}};
                        Object.keys(all).sort().forEach(function(h) {{
                            if (wanted[h]) out[h] = all[h];
                        }});
                        return out;
                    }});
                }}
            }});
        }}
        if (nativeUaNdata && typeof nativeUaToJSON === 'function') {{
            // A-148: native toJSON is enumerable too (descriptor en:true).
            Object.defineProperty(uaDataLayer, 'toJSON', {{
                value: nativeUaToJSON,
                configurable: true, enumerable: true, writable: true
            }});
            __replaceWithProxy(uaDataLayer, 'toJSON', {{
                apply: function(target, thisArg, args) {{
                    if (!thisArg || !uaDataInstances.has(thisArg)) {{
                        return __nativeCache.reflectApply(target, thisArg, args);
                    }}
                    __nativeCache.reflectApply(target, nativeUaNdata, args);
                    return {{ brands: makeBrands(false), mobile: {str(fp.mobile).lower()}, platform: {ch_platform_json} }};
                }}
            }});
        }}
        __defineNav('userAgentData', function() {{ return makeUaData(); }}, true);
        // A-145: guard the native NavigatorUAData accessors/methods so a
        // detector calling them directly with our instance as receiver gets
        // the value instead of Illegal invocation.
        ['brands', 'mobile', 'platform', 'getHighEntropyValues', 'toJSON'].forEach(function(k) {{
            __guardNativeProto(uaDataProto, k);
        }});
    }} catch(e) {{}}

    // 4. Languages & Locale
    try {{
        const langs = {languages_json};
        // A-135 (live, plain-Chrome control): navigator.languages is a
        // FROZEN array in plain Chrome (Object.isFrozen true, push throws
        // TypeError). Ours was mutable — a page could push into it and the
        // next read reported the mutated array (measured 2 -> 3).
        Object.freeze(langs);
        __defineNav('languages', __navGetter('languages', langs));
        __defineNav('language', __navGetter('language', langs[0] || "en-US"));
    }} catch(e) {{}}

    // 5. Monitor & Screen Metrics Shield
        if (__hasDom) {{
    try {{
        // Class 1 fix: the screen getters are Proxies over the NATIVE
        // getters (a real getter throws the illegal-invocation TypeError
        // when accessed through Screen.prototype without a receiver).
        __replaceGetterWithProxy(Screen.prototype, 'width', {fp.screen_width});
        __replaceGetterWithProxy(Screen.prototype, 'height', {fp.screen_height});
        __replaceGetterWithProxy(Screen.prototype, 'availWidth', {fp.screen_avail_width});
        __replaceGetterWithProxy(Screen.prototype, 'availHeight', {fp.screen_avail_height});
        __replaceGetterWithProxy(Screen.prototype, 'colorDepth', {fp.color_depth});
        __replaceGetterWithProxy(Screen.prototype, 'pixelDepth', {fp.pixel_depth});
        // NOTE: devicePixelRatio is defined further down, on the window
        // INSTANCE (hunt A-12) — a prototype-level override is shadowed by
        // Chrome's own instance property and never applies.

        // A-117 (live, plain-Chrome control): the WINDOW geometry is no
        // longer spoofed in JS. innerWidth/innerHeight/outerWidth/outerHeight/
        // screenX/screenY were replaced by a formula while the layout viewport
        // stayed the host window's — the JS and CSS worlds then disagreed
        // (live: JS `matchMedia(min-width: 1310px)` true while CSS @media was
        // true up to 1500px; 100vw rendered the REAL width). No JS hook can
        // reach CSS media evaluation, so the only coherent fix is to let the
        // real window be the source of truth: the launcher sizes it to the
        // profile's 86% available area and keeps it inside the spoofed
        // screen (see window_geometry.py). Everything DOM-layout related is
        // now native and self-consistent; only screen-level values stay
        // spoofed (width/height/avail*/colour depth/DPR).
        const fakeAvailLeft = 0;
        const fakeAvailTop = 0;
        const fakeDpr = {_js_number(fp.device_pixel_ratio)};
        // A non-finite scale factor would make every derived metric NaN.
        const safeDpr = (function(d) {{
            return (typeof d === 'number' && isFinite(d) && d > 0 && d <= 4) ? d : 1;
        }})(fakeDpr);

        const defineWindowMetric = function(name, value) {{
            // Hunt A-12: in Chrome these are OWN properties of the window
            // INSTANCE (configurable accessors), NOT accessors on
            // Window.prototype — a prototype-level override is shadowed by
            // the own property and never applies. That is why the old
            // devicePixelRatio spoof silently did nothing: the page kept the
            // host's scale factor (measured 2 on a 1.0 profile). The own
            // property is redefined on the instance (as a Proxy over the
            // NATIVE accessor, so the getter keeps its native shape —
            // Class 1); the prototype is kept as a fallback.
            const apply = function(target) {{
                __replaceGetterWithProxy(target, name, value);
            }};
            apply(window);
            apply(Window.prototype);
        }};
        // Hunt A-12: the same own-property problem applies to
        // devicePixelRatio — the host's scale factor leaked through and
        // contradicted the spoofed screen metrics (a page comparing
        // screen.width with window.innerWidth would see two different
        // scales).
        defineWindowMetric('devicePixelRatio', safeDpr);
        // The available AREA's origin must match the window's position.
        __replaceGetterWithProxy(Screen.prototype, 'availLeft', fakeAvailLeft);
        __replaceGetterWithProxy(Screen.prototype, 'availTop', fakeAvailTop);
    }} catch(e) {{}}
        }}

    // 6. Timezone & Locale Formatting
    // Hunt A-01: the Intl/Date hooks are installed once, in section 12d —
    // installing the same hook twice made the second wrapper reference an
    // out-of-scope variable and EVERY Intl.DateTimeFormat().resolvedOptions()
    // call threw a ReferenceError.
    try {{
        // Class 2 fix: a Proxy over the NATIVE getTimezoneOffset — the
        // function keeps its native shape (no own prototype, ownKeys stay
        // length,name, class-extends keeps throwing). Only the returned
        // value is ours.
        __replaceWithProxy(Date.prototype, 'getTimezoneOffset', {{
            apply: function(target, thisArg, args) {{
                return targetOffset;
            }}
        }});
    }} catch(e) {{}}

    // 7. WebGL & GPU Hardware Spoofing (Shields actual host graphics card)
    // A-91 (worker matrix, live): WebGL contexts exist in Workers via
    // OffscreenCanvas, but this section was DOM-gated — worker UNMASKED_*
    // reported the HOST gpu while main reported the profile's. Runs in
    // every realm now (constructors are typeof-guarded below).
    try {{
        // Hunt A-24: the contexts that requested the WEBGL_debug_renderer_info
        // extension — the UNMASKED_* parameters answer null until then.
        const __extRequested = new WeakSet();
        const webglParams = {{
            37445: {webgl_vendor_json},           // UNMASKED_VENDOR_WEBGL
            37446: {webgl_renderer_json},         // UNMASKED_RENDERER_WEBGL
            3379: {fp.max_texture_size},          // MAX_TEXTURE_SIZE
            34024: {fp.max_renderbuffer_size},    // MAX_RENDERBUFFER_SIZE
        }};

        const hookWebGL = function(proto) {{
            if (!proto) return;
            // Anti-detect (audit F-06): real fingerprinters pull entropy from
            // dozens of parameters, not the 4 that used to be spoofed. The
            // values below mirror what a mid-range desktop GPU reports on
            // each platform; per-GPU classes vary them via the profile seed.
            const w = Math.floor({fp.screen_width} || 1920);
            const derived = {{
                3573: 8,                          // MAX_TEXTURE_IMAGE_UNITS
                35661: 16,                       // MAX_VERTEX_TEXTURE_IMAGE_UNITS
                34816: 32,                       // MAX_COMBINED_TEXTURE_IMAGE_UNITS (WebGL2)
                34921: 16,                       // MAX_VERTEX_ATTRIBS
                36347: 4096,                     // MAX_VERTEX_UNIFORM_VECTORS
                36348: 512,                      // MAX_VARYING_VECTORS
                36349: 1024,                     // MAX_FRAGMENT_UNIFORM_VECTORS
                3386: new Int32Array({json.dumps(fp.max_viewport_dims)}),  // MAX_VIEWPORT_DIMS
                34076: 3072,                     // MAX_CUBE_MAP_TEXTURE_SIZE (varies by GPU class)
                3410: 24,                        // DEPTH_BITS (ANGLE)
                3411: 8,                         // STENCIL_BITS
                3412: 8,                         // RED_BITS
                3413: 8,                         // GREEN_BITS
                3414: 8,                         // BLUE_BITS
                3415: 8,                         // ALPHA_BITS
                32773: 16384,                    // MAX_ELEMENTS_VERTICES (varies)
                32774: 16384,                    // MAX_ELEMENTS_INDICES
                // Hunt A-17: the ALIASED_*_RANGE parameters are PAIRS, and
                // WebGL returns them as a Float32Array — the old code
                // substituted plain numbers and mixed up the two pnumbs
                // (33901 is the POINT size range, 33902/33903/33904 the LINE
                // width range). Measured: the host returned
                // ALIASED_LINE_WIDTH_RANGE = Float32Array(1, 1024) while the
                // shield returned the scalar 1 — the type alone exposed the
                // patch, and the max/min pair was inconsistent.
                33901: new Float32Array([1, 1]),      // ALIASED_POINT_SIZE_RANGE
                33902: new Float32Array([1, 1024]),   // ALIASED_LINE_WIDTH_RANGE
                33903: new Float32Array([1, 1]),      // (legacy aliases)
                33904: new Float32Array([1, 1024]),
                7936: {platform_json}.includes('Win') ? 'WebKit' : 'WebKit',
                7937: 'WebKit WebGL',
            }};
            const merged = Object.assign({{}}, webglParams, derived);
            // Hunt A-24: UNMASKED_VENDOR_WEBGL (37445) and
            // UNMASKED_RENDERER_WEBGL (37446) are EXTENSION parameters: in a
            // real Chrome they return NULL until the extension has been
            // requested, and only then the real values (measured in a plain
            // Chrome: before getExtension -> null, after -> the vendor).
            // The shield answered with the profile's string in BOTH cases,
            // so a detector that reads the parameter without asking for the
            // extension saw a value a real browser never produces. The
            // contexts that requested the extension are tracked, and the
            // parameter answers null until then.
            // Class 2 fix: the hook is a Proxy over the NATIVE getParameter,
            // so the function keeps its native shape.
            __replaceWithProxy(proto, 'getParameter', {{
                apply: function(target, thisArg, args) {{
                    const param = args[0];
                    if (param === 37445 || param === 37446) {{
                        if (!__extRequested.has(thisArg)) return null;
                        return merged[param];
                    }}
                    if (param in merged) return merged[param];
                    return __nativeCache.reflectApply(target, thisArg, args);
                }}
            }});
            // getShaderPrecisionFormat: highp/mediump ranges are stable on
            // desktop GPUs, but read them through our spoof so the
            // WebGLShaderPrecisionFormat object shape cannot leak the host.
            // (Kept as a Proxy over the native for the same Class 2 reason.)
            __replaceWithProxy(proto, 'getShaderPrecisionFormat', {{
                apply: function(target, thisArg, args) {{
                    return __nativeCache.reflectApply(target, thisArg, args);
                }}
            }});
        }};

        if (typeof WebGLRenderingContext !== 'undefined') hookWebGL(WebGLRenderingContext.prototype);
        if (typeof WebGL2RenderingContext !== 'undefined') hookWebGL(WebGL2RenderingContext.prototype);
        // WEBGL_debug_info extension exposes UNMASKED_VENDOR/RENDERER through
        // getParameter on the *extension* object — the old hook never covered
        // it, leaking the host GPU. Wrap the extension getter itself.
        //
        // Hunt A-24: the hook covered ONLY WebGLRenderingContext.prototype —
        // a WebGL2 context has a DIFFERENT prototype (measured: the two
        // prototypes are not the same object), so on a WebGL2 context the
        // extension was not hooked and the host GPU leaked. Both prototypes
        // are hooked now. The extension object itself is left untouched (a
        // real WEBGL_debug_renderer_info has no getParameter method — the
        // old code added one, which was itself a tell).
        // A-79: extension-list coherence. The lists are measured from stock
        // Chrome 158 (ANGLE/D3D11) and varied by vendor class: texture
        // compression (S3TC/BPTC/RGTC) is a desktop-GPU capability absent
        // on Apple silicon and Mesa-by-default; everything else follows the
        // ANGLE feature set. getSupportedExtensions answers the profile's
        // table fresh per call, and getExtension refuses (null) names the
        // table does not offer — exactly like a context that lacks them.
        const __glVendor = {webgl_vendor_json}.toLowerCase();
        const __glIsApple = __glVendor.includes('apple');
        const __glIsLinux = !{platform_json}.includes('Win') && !__glIsApple;
        const __glCommon1 = [
            'ANGLE_instanced_arrays', 'EXT_blend_minmax', 'EXT_clip_control',
            'EXT_color_buffer_half_float', 'EXT_depth_clamp', 'EXT_disjoint_timer_query',
            'EXT_float_blend', 'EXT_frag_depth', 'EXT_polygon_offset_clamp',
            'EXT_shader_texture_lod', 'EXT_texture_filter_anisotropic',
            'EXT_texture_mirror_clamp_to_edge', 'EXT_sRGB', 'KHR_parallel_shader_compile',
            'OES_element_index_uint', 'OES_fbo_render_mipmap', 'OES_standard_derivatives',
            'OES_texture_float', 'OES_texture_float_linear', 'OES_texture_half_float',
            'OES_texture_half_float_linear', 'OES_vertex_array_object',
            'WEBGL_blend_func_extended', 'WEBGL_color_buffer_float',
            'WEBGL_debug_renderer_info', 'WEBGL_debug_shaders', 'WEBGL_depth_texture',
            'WEBGL_draw_buffers', 'WEBGL_lose_context', 'WEBGL_multi_draw', 'WEBGL_polygon_mode'
        ];
        const __glDesktopTex = [
            'EXT_texture_compression_bptc', 'EXT_texture_compression_rgtc',
            'WEBGL_compressed_texture_s3tc', 'WEBGL_compressed_texture_s3tc_srgb'
        ];
        const __glExt1 = __glIsApple || __glIsLinux
            ? __glCommon1.slice()
            : __glCommon1.concat(__glDesktopTex).sort();
        const __glCommon2 = [
            'EXT_clip_control', 'EXT_color_buffer_float', 'EXT_color_buffer_half_float',
            'EXT_conservative_depth', 'EXT_depth_clamp', 'EXT_disjoint_timer_query_webgl2',
            'EXT_float_blend', 'EXT_polygon_offset_clamp', 'EXT_render_snorm',
            'EXT_texture_filter_anisotropic', 'EXT_texture_mirror_clamp_to_edge',
            'EXT_texture_norm16', 'KHR_parallel_shader_compile',
            'NV_shader_noperspective_interpolation', 'OES_draw_buffers_indexed',
            'OES_sample_variables', 'OES_shader_multisample_interpolation',
            'OES_texture_float_linear', 'OVR_multiview2',
            'WEBGL_blend_func_extended', 'WEBGL_clip_cull_distance',
            'WEBGL_debug_renderer_info', 'WEBGL_debug_shaders', 'WEBGL_lose_context',
            'WEBGL_multi_draw', 'WEBGL_polygon_mode', 'WEBGL_provoking_vertex',
            'WEBGL_shader_pixel_local_storage', 'WEBGL_stencil_texturing'
        ];
        const __glExt2 = __glIsApple || __glIsLinux
            ? __glCommon2.slice()
            : __glCommon2.concat(__glDesktopTex).sort();
        const hookDebugExtension = function(proto, table) {{
            if (!proto || !proto.getExtension) return;
            // Class 2 fix: a Proxy over the NATIVE getExtension.
            __replaceWithProxy(proto, 'getExtension', {{
                apply: function(target, thisArg, args) {{
                    if (typeof args[0] === 'string' && table.indexOf(args[0]) === -1) {{
                        return null;  // not offered by this GPU class (A-79)
                    }}
                    const ext = __nativeCache.reflectApply(target, thisArg, args);
                    if (args[0] === 'WEBGL_debug_renderer_info' && ext) {{
                        // the context now answers the UNMASKED_* parameters
                        try {{ __extRequested.add(thisArg); }} catch(e) {{}}
                    }}
                    return ext;
                }}
            }});
            if (typeof proto.getSupportedExtensions === 'function') {{
                __replaceWithProxy(proto, 'getSupportedExtensions', {{
                    apply: function(target, thisArg, args) {{
                        return table.slice();  // fresh copy per call (A-79)
                    }}
                }});
            }}
        }};
        try {{
            if (typeof WebGLRenderingContext !== 'undefined') hookDebugExtension(WebGLRenderingContext.prototype, __glExt1);
            if (typeof WebGL2RenderingContext !== 'undefined') hookDebugExtension(WebGL2RenderingContext.prototype, __glExt2);
        }} catch(e) {{}}
    }} catch(e) {{}}

    // 8. WebGPU Hardware Emulation (Aligns with WebGL GPU Vendor & Model)
    // A-90 (live-measured): navigator.gpu exists in Workers too (secure
    // contexts), but this section was DOM-gated — worker adapter.info
    // reported the HOST architecture ('xe-lpg') and a throwing toJSON
    // while main reported the profile's. Runs in every realm now.
    try {{
        if (typeof navigator !== 'undefined' && navigator.gpu && navigator.gpu.requestAdapter) {{
            // Hunt A-26: the info object was a PLAIN object — a real
            // GPUAdapterInfo has its own prototype and NO own properties
            // (measured: the real Chrome's info has an empty own-property
            // list, ours had four). A detector reads
            // Object.getPrototypeOf(adapter.info).constructor.name and sees
            // "Object" instead of "GPUAdapterInfo".
            const gpuInfoProto = (typeof GPUAdapterInfo !== 'undefined' && GPUAdapterInfo.prototype)
                ? GPUAdapterInfo.prototype
                : Object.prototype;
            const buildGpuInfo = function() {{
                // Hunt A-26: the values live on a prototype layer, so the
                // instance itself carries no own properties (like the native
                // GPUAdapterInfo).
                return __makeNativeLike(gpuInfoProto, {{
                    vendor: {webgpu_vendor_json},
                    architecture: {webgpu_arch_json},
                    device: {webgl_renderer_json},
                    description: {webgl_renderer_json},
                    // A-129 (live, plain-Chrome control): Chrome 158's
                    // GPUAdapterInfo has NO toJSON (plain: toJSON undefined,
                    // JSON.stringify(info) returns an empty object) — A-89
                    // installed a plain-JS toJSON that made stringify leak
                    // four fields and failed toString shape checks. Removing
                    // it restores the native behaviour. The prototype's other
                    // getters (isFallbackAdapter, subgroupMaxSize,
                    // subgroupMinSize) threw Illegal invocation on our layer
                    // and now get native-proxied values.
                    isFallbackAdapter: false,
                    subgroupMaxSize: 32,
                    subgroupMinSize: 8
                }});
            }};
            // A-133 (live, plain-Chrome control): the old code defined `info`
            // as an OWN property on every adapter — plain Chrome's adapter
            // has NO own properties (`info` is a getter on
            // GPUAdapter.prototype), a one-line A-14 tell. And `a.info ===
            // a.info` was false while plain Chrome returns the SAME object
            // per adapter (false across two adapters). Patch the prototype
            // once and cache the layer per adapter in a WeakMap.
            const __gpuInfoByAdapter = new WeakMap();
            if (typeof GPUAdapter !== 'undefined' && GPUAdapter.prototype) {{
                try {{
                    const infoDesc = Object.getOwnPropertyDescriptor(GPUAdapter.prototype, 'info');
                    if (infoDesc && infoDesc.get) {{
                        const nativeInfoGet = infoDesc.get;
                        const infoGetter = new Proxy(nativeInfoGet, __stripProxyFromErrors({{
                            apply: function(target, thisArg, args) {{
                                const nativeInfo = __nativeCache.reflectApply(target, thisArg, args);
                                if (!nativeInfo) return nativeInfo;
                                let layer = __gpuInfoByAdapter.get(thisArg);
                                if (!layer) {{
                                    layer = buildGpuInfo();
                                    __gpuInfoByAdapter.set(thisArg, layer);
                                }}
                                return layer;
                            }}
                        }}));
                        __proxyTargets.set(infoGetter, nativeInfoGet);
                        __redirectToString(infoGetter, nativeInfoGet);
                        Object.defineProperty(GPUAdapter.prototype, 'info', {{
                            get: infoGetter, configurable: true,
                            enumerable: infoDesc.enumerable
                        }});
                    }}
                }} catch(e) {{}}
            }}
            // Hunt A-14: the override lives on GPU.prototype — a real Chrome
            // keeps requestAdapter there and the navigator.gpu INSTANCE has
            // no own properties (an own property there is a one-line tell).
            const gpuHost = (typeof GPU !== 'undefined' && GPU.prototype && GPU.prototype.requestAdapter)
                ? GPU.prototype
                : navigator.gpu;
            // Class 2 fix: a Proxy over the NATIVE requestAdapter.
            __replaceWithProxy(gpuHost, 'requestAdapter', {{
                apply: function(target, thisArg, args) {{
                    return __nativeCache.reflectApply(target, thisArg, args).then(adapter => {{
                        if (!adapter) return adapter;
                        if (adapter.requestAdapterInfo) {{
                            __replaceWithProxy(adapter, 'requestAdapterInfo', {{
                                apply: function(t2, thisArg2, args2) {{
                                    return Promise.resolve(buildGpuInfo());
                                }}
                            }});
                        }}
                        return adapter;
                    }});
                }}
            }});
        }}
    }} catch(e) {{}}

    // 9. Media Devices Shield (Mocks Webcams, Microphones, Audio Outputs)
        if (__hasDom) {{
    try {{
        // Hunt A-14: the old code ASSIGNED navigator.mediaDevices.enumerateDevices
        // — that creates an OWN property on the mediaDevices INSTANCE, while a
        // real Chrome keeps the method on MediaDevices.prototype and the
        // instance carries no own properties at all. `Object.getOwnPropertyNames
        // (navigator.mediaDevices)` then exposed the patch. The override now
        // lives on the prototype.
        if (navigator.mediaDevices && navigator.mediaDevices.enumerateDevices) {{
            const spoofedDevices = {media_devs_json};
            const mdHost = (typeof MediaDevices !== 'undefined' && MediaDevices.prototype && MediaDevices.prototype.enumerateDevices)
                ? MediaDevices.prototype
                : navigator.mediaDevices;
            // Hunt A-26: the device entries were PLAIN objects; a real
            // Chrome returns InputDeviceInfo instances (own properties:
            // none, the values live on the prototype). A detector reads
            // Object.getPrototypeOf(device).constructor.name and sees
            // "Object" instead of "InputDeviceInfo".
            const deviceProto = (typeof InputDeviceInfo !== 'undefined' && InputDeviceInfo.prototype)
                ? InputDeviceInfo.prototype
                : Object.prototype;
            // A-126 (live, plain-Chrome control): only INPUT devices are
            // InputDeviceInfo — an audiooutput is a plain MediaDeviceInfo
            // (plain Chrome: audioinput=InputDeviceInfo getCapabilities
            // function, audiooutput=MediaDeviceInfo getCapabilities
            // undefined). The shield built InputDeviceInfo for every kind.
            const outputProto = (typeof MediaDeviceInfo !== 'undefined' && MediaDeviceInfo.prototype)
                ? MediaDeviceInfo.prototype
                : deviceProto;
            // A-88: legacy profiles without stored ids used to fall back to
            // 'dev_0'/'grp_0' — grep-able farm constants. Derive stable
            // pseudo-random ids from the profile seed instead (same device,
            // same id on every enumerateDevices call).
            const __fbHash = function(s) {{
                let h = 2166136261 >>> 0;
                const str = String(s);
                for (let i = 0; i < str.length; i++) {{
                    h ^= str.charCodeAt(i);
                    h = Math.imul(h, 16777619) >>> 0;
                }}
                return (h >>> 0).toString(16).padStart(8, '0');
            }};
            const __fbSeed = {fp.canvas_noise_seed};
            // A-127 (live, plain-Chrome control): InputDeviceInfo.prototype
            // methods throw TypeError (Illegal invocation) on the synthetic
            // layer receiver — getCapabilities() died while plain Chrome
            // answered an empty object before a grant and a full MediaTrackCapabilities
            // object after one; MediaDeviceInfo.toJSON() returned an empty object instead
            // of the native four-field object. Wrap the NATIVE
            // methods in Proxies (native toString/target shape kept) for our
            // instances only; the metadata is per-instance.
            const __deviceMeta = new WeakMap();
            const nativeDeviceGetCaps = (typeof InputDeviceInfo !== 'undefined' && InputDeviceInfo.prototype
                && InputDeviceInfo.prototype.getCapabilities) ? InputDeviceInfo.prototype.getCapabilities : null;
            const nativeDeviceToJSON = (typeof MediaDeviceInfo !== 'undefined' && MediaDeviceInfo.prototype
                && MediaDeviceInfo.prototype.toJSON) ? MediaDeviceInfo.prototype.toJSON
                : ((typeof InputDeviceInfo !== 'undefined' && InputDeviceInfo.prototype && InputDeviceInfo.prototype.toJSON)
                    ? InputDeviceInfo.prototype.toJSON : null);
            const deviceGetCapsFn = nativeDeviceGetCaps ? new Proxy(nativeDeviceGetCaps, __stripProxyFromErrors({{
                apply: function(target, thisArg, args) {{
                    const meta = (thisArg && typeof thisArg === 'object') ? __deviceMeta.get(thisArg) : null;
                    if (!meta) return __nativeCache.reflectApply(target, thisArg, args);
                    // Plain Chrome: an empty object while no permission has been granted,
                    // the real capability dictionaries after one.
                    if (!meta.unlocked) return {{}};
                    if (meta.kind === 'videoinput') {{
                        return {{
                            aspectRatio: {{ max: 4, min: 0.0005 }},
                            deviceId: thisArg.deviceId,
                            facingMode: [],
                            frameRate: {{ max: 30, min: 1 }},
                            groupId: thisArg.groupId,
                            height: {{ max: 1080, min: 1 }},
                            resizeMode: ['none', 'crop-and-scale'],
                            width: {{ max: 1920, min: 1 }}
                        }};
                    }}
                    return {{
                        autoGainControl: [true, false],
                        channelCount: {{ max: 2, min: 1 }},
                        deviceId: thisArg.deviceId,
                        echoCancellation: [true, false, 'remote-only', 'all'],
                        groupId: thisArg.groupId,
                        latency: {{ max: 0.01, min: 0 }},
                        noiseSuppression: [true, false],
                        sampleRate: {{ max: 48000, min: 44100 }},
                        sampleSize: {{ max: 16, min: 16 }},
                        voiceIsolation: [false]
                    }};
                }}
            }})) : null;
            const deviceToJSONFn = nativeDeviceToJSON ? new Proxy(nativeDeviceToJSON, __stripProxyFromErrors({{
                apply: function(target, thisArg, args) {{
                    const meta = (thisArg && typeof thisArg === 'object') ? __deviceMeta.get(thisArg) : null;
                    if (!meta) return __nativeCache.reflectApply(target, thisArg, args);
                    // A-127: the native toJSON returns the four device fields;
                    // `return this` serialised to an empty object (the values live on the
                    // layer, not as own enumerable props).
                    return {{
                        deviceId: thisArg.deviceId,
                        kind: thisArg.kind,
                        label: thisArg.label,
                        groupId: thisArg.groupId
                    }};
                }}
            }})) : null;
            if (deviceGetCapsFn && nativeDeviceGetCaps) {{
                __proxyTargets.set(deviceGetCapsFn, nativeDeviceGetCaps);
                __redirectToString(deviceGetCapsFn, nativeDeviceGetCaps);
            }}
            if (deviceToJSONFn && nativeDeviceToJSON) {{
                __proxyTargets.set(deviceToJSONFn, nativeDeviceToJSON);
                __redirectToString(deviceToJSONFn, nativeDeviceToJSON);
            }}
            const buildDevice = function(d, i, unlocked) {{
                // Hunt A-26: the values live on a prototype layer, so the
                // instance itself carries no own properties (like the native
                // InputDeviceInfo).
                // A-125 (live, plain-Chrome control): a fresh profile's
                // enumerateDevices() exposes the device KINDS but leaves
                // label, deviceId and groupId empty until microphone/camera
                // permission is granted (plain Chrome: label=N id=N grp=N,
                // then all Y after a grant). The shield always returned the
                // profile labels, so permissions.query()='prompt' would have
                // disagreed with a fully labelled device list. Mask the
                // identifying fields while the native permission is not
                // granted; the profile values appear once it is.
                const isInput = (d.kind === 'audioinput' || d.kind === 'videoinput');
                const extra = {{}};
                if (deviceToJSONFn) extra.toJSON = deviceToJSONFn;
                if (isInput && deviceGetCapsFn) extra.getCapabilities = deviceGetCapsFn;
                const dev = __makeNativeLike(isInput ? deviceProto : outputProto, unlocked ? {{
                    deviceId: d.device_id || (__fbHash(__fbSeed + ':dev:' + i) + __fbHash(__fbSeed + ':dev2:' + i)),
                    kind: d.kind,
                    label: d.label,
                    groupId: d.group_id || (__fbHash(__fbSeed + ':grp:' + i) + __fbHash(__fbSeed + ':grp2:' + i))
                }} : {{
                    deviceId: '',
                    kind: d.kind,
                    label: '',
                    groupId: ''
                }}, extra);
                try {{ __deviceMeta.set(dev, {{ kind: d.kind, unlocked: unlocked }}); }} catch(e) {{}}
                return dev;
            }};
            // Class 2 fix: a Proxy over the NATIVE enumerateDevices.
            __replaceWithProxy(mdHost, 'enumerateDevices', {{
                apply: function(target, thisArg, args) {{
                    return __nativeCache.reflectApply(target, thisArg, args).then(function(nativeDevs) {{
                        // A-125: native Chrome reveals labels only when the
                        // permission is granted — read that off the native
                        // answer instead of guessing.
                        let unlocked = false;
                        try {{
                            unlocked = Array.prototype.some.call(nativeDevs, function(nd) {{
                                return nd && (nd.label || nd.deviceId);
                            }});
                        }} catch(e) {{}}
                        return spoofedDevices.map(function(d, i) {{ return buildDevice(d, i, unlocked); }});
                    }});
                }}
            }});
        }}
    }} catch(e) {{}}
        }}

    // 9b. Plugin Array & MimeType Consistency (anti-detect audit F-12/A-48)
    // Chrome exposes five PDF Plugin objects sharing TWO MimeType objects.
    // The previous implementation created ten duplicate MIME objects, plain
    // data properties and hand-written constructible methods.  In strict mode
    // its first fake.name assignment hit Plugin.prototype's getter-only
    // accessor and the empty catch silently abandoned the entire shield.
    try {{
        if (__hasDom && typeof Plugin !== 'undefined' && typeof PluginArray !== 'undefined' &&
            typeof MimeType !== 'undefined' && typeof MimeTypeArray !== 'undefined') {{
            const pluginSpecs = [
                'PDF Viewer', 'Chrome PDF Viewer', 'Chromium PDF Viewer',
                'Microsoft Edge PDF Viewer', 'WebKit built-in PDF'
            ];
            const nativePluginArray = navigator.plugins;
            const nativeMimeTypeArray = navigator.mimeTypes;
            // A-149 (live, plain-Chrome control, Chrome 159 and Playwright
            // Chromium 156): desktop Chrome ALREADY exposes the legacy platform
            // objects natively — five PDF plugins over two MIME types, with
            // Blink's exotic delete/defineProperty/propertyIsEnumerable semantics
            // and fresh MimeType wrappers from Plugin.item()/.namedItem().
            // A synthetic Object.create() model cannot reproduce those exotic
            // internal methods (A-149) and pinned the wrong Plugin-mime identity.
            // When the host already matches the target shape, leave it untouched;
            // only a host without the inline PDF viewer (empty list) falls back
            // to the synthetic collections below.
            const nativePluginsMatch = (function() {{
                try {{
                    if (!nativePluginArray || !nativeMimeTypeArray) return false;
                    if (Object.getPrototypeOf(nativePluginArray) !== PluginArray.prototype) return false;
                    if (Object.getPrototypeOf(nativeMimeTypeArray) !== MimeTypeArray.prototype) return false;
                    if (nativePluginArray.length !== pluginSpecs.length) return false;
                    if (nativeMimeTypeArray.length !== 2) return false;
                    for (let i = 0; i < pluginSpecs.length; i++) {{
                        const entry = nativePluginArray[i];
                        if (!entry || entry.name !== pluginSpecs[i] || entry.length !== 2) return false;
                        const first = entry.item(0);
                        const second = entry.item(1);
                        if (!first || first.type !== 'application/pdf') return false;
                        if (!second || second.type !== 'text/pdf') return false;
                        if (first.enabledPlugin !== entry || second.enabledPlugin !== entry) return false;
                    }}
                    const top0 = nativeMimeTypeArray[0];
                    const top1 = nativeMimeTypeArray[1];
                    return !!(top0 && top1 && top0.type === 'application/pdf' &&
                        top1.type === 'text/pdf' && top0.enabledPlugin === nativePluginArray[0]);
                }} catch(e) {{ return false; }}
            }})();
            if (!nativePluginsMatch) {{
            const makeLayer = function(base, descriptors) {{
                const layer = Object.create(base);
                // A-145: register the layer so a direct native-getter/method
                // call with our instance as receiver is routed here instead of
                // throwing Illegal invocation.
                try {{ __nativeLikeLayers.add(layer); }} catch(e) {{}}
                Object.defineProperties(layer, descriptors);
                return layer;
            }};
            const installValue = function(object, name, value, enumerable) {{
                // A-70: real PluginArray/MimeTypeArray entries are enumerable
                // (indices) — the old descriptor silently made them
                // non-enumerable, so Object.keys(navigator.plugins) came back
                // empty.
                // A-147 (live, plain-Chrome control, Chrome 159): entries are
                // NOT writable at all (descriptor writable:false; a strict
                // write throws TypeError), and only the INDEXED entries are
                // enumerable — a NAMED entry ('PDF Viewer', 'application/pdf')
                // reports enumerable:false, so Object.keys()/JSON.stringify()
                // list only the numeric indices. The old descriptor made every
                // entry enumerable+writable, so Object.keys listed 10 names
                // instead of 5 and a strict write silently succeeded.
                Object.defineProperty(object, name, {{
                    value: value, configurable: true,
                    enumerable: !!enumerable, writable: false
                }});
            }};
            const proxyLayerGetter = function(layer, name, value, nativeReceiver) {{
                // Do not read layer[name]: PluginArray's named-property
                // visibility can hide an inherited accessor.  Copy the native
                // descriptor directly, then install its Proxy as the getter.
                const desc = Object.getOwnPropertyDescriptor(
                    name === 'length' && layer === pluginsLayer ? PluginArray.prototype : MimeTypeArray.prototype,
                    name
                );
                const nativeGet = desc && desc.get;
                if (!nativeGet) return;
                const wrapped = new Proxy(nativeGet, __stripProxyFromErrors({{
                    apply: function(target, thisArg, args) {{
                        const valid = Object.getPrototypeOf(thisArg) === layer;
                        if (!valid) return __nativeCache.reflectApply(target, thisArg, args);
                        __nativeCache.reflectApply(target, nativeReceiver, args);
                        return value;
                    }}
                }}));
                __proxyTargets.set(wrapped, nativeGet);
                __redirectToString(wrapped, nativeGet);
                Object.defineProperty(layer, name, {{
                    get: wrapped, configurable: true, enumerable: true
                }});
            }};

            // A-146 (live, plain-Chrome control): the collection methods must
            // keep the NATIVE argument validation. Plain Chrome throws
            // `TypeError: 1 argument required, but only 0 present.` for
            // item()/namedItem() with no argument, and item(-1) returns null
            // (unsigned long conversion); the shield returned collection[0]
            // in both cases. Let the native method run first on a REAL
            // receiver — it validates the arguments (and throws the native
            // TypeError) — then answer from the synthetic collection.
            const toCollectionIndex = function(v) {{
                let n = Number(v);
                if (!isFinite(n)) n = 0;
                n = Math.trunc(n);
                n = ((n % 4294967296) + 4294967296) % 4294967296;
                return n;
            }};
            const installCollectionMethod = function(layer, name, nativeReceiver, collection) {{
                const base = collection === pluginArray ? PluginArray.prototype : MimeTypeArray.prototype;
                Object.defineProperty(layer, name, {{
                    value: base[name], configurable: true, writable: true, enumerable: true
                }});
                __replaceWithProxy(layer, name, {{
                    apply: function(target, thisArg, args) {{
                        const valid = Object.getPrototypeOf(thisArg) === layer;
                        if (!valid) return __nativeCache.reflectApply(target, thisArg, args);
                        // native argument validation + native-brand receiver check
                        __nativeCache.reflectApply(target, nativeReceiver, args);
                        if (name === 'item') {{
                            return collection[toCollectionIndex(args[0])] || null;
                        }}
                        if (name === 'namedItem') {{
                            return collection.find(function(entry) {{
                                return entry.name === String(args[0]) || entry.type === String(args[0]);
                            }}) || null;
                        }}
                        return undefined;
                    }}
                }});
            }};

            const mimeLayer = makeLayer(MimeType.prototype, {{}});
            const mimeValues = new WeakMap();
            ['type', 'suffixes', 'description', 'enabledPlugin'].forEach(function(name) {{
                Object.defineProperty(mimeLayer, name, {{
                    get: Object.getOwnPropertyDescriptor(MimeType.prototype, name).get,
                    configurable: true, enumerable: true
                }});
                const desc = Object.getOwnPropertyDescriptor(mimeLayer, name);
                const nativeGet = desc.get;
                const wrapped = new Proxy(nativeGet, __stripProxyFromErrors({{
                    apply: function(target, thisArg, args) {{
                        if (!mimeValues.has(thisArg)) return __nativeCache.reflectApply(target, thisArg, args);
                        return mimeValues.get(thisArg)[name];
                    }}
                }}));
                __proxyTargets.set(wrapped, nativeGet);
                __redirectToString(wrapped, nativeGet);
                Object.defineProperty(mimeLayer, name, {{
                    get: wrapped, configurable: true, enumerable: true
                }});
            }});

            const pluginLayer = makeLayer(Plugin.prototype, {{}});
            const pluginValues = new WeakMap();
            ['name', 'filename', 'description', 'length'].forEach(function(name) {{
                Object.defineProperty(pluginLayer, name, {{
                    get: Object.getOwnPropertyDescriptor(Plugin.prototype, name).get,
                    configurable: true, enumerable: true
                }});
                const nativeGet = Object.getOwnPropertyDescriptor(pluginLayer, name).get;
                const wrapped = new Proxy(nativeGet, __stripProxyFromErrors({{
                    apply: function(target, thisArg, args) {{
                        if (!pluginValues.has(thisArg)) return __nativeCache.reflectApply(target, thisArg, args);
                        return pluginValues.get(thisArg)[name];
                    }}
                }}));
                __proxyTargets.set(wrapped, nativeGet);
                __redirectToString(wrapped, nativeGet);
                Object.defineProperty(pluginLayer, name, {{
                    get: wrapped, configurable: true, enumerable: true
                }});
            }});
            const pluginMimes = new WeakMap();
            // A-149 fallback: a host WITHOUT the inline PDF viewer has an empty
            // PluginArray, so there is no real Plugin receiver to run native
            // argument validation on. Fall back to the Web IDL required-argument
            // TypeError (the same message the native method throws).
            const nativePluginReceiver = nativePluginArray.length ? nativePluginArray[0] : null;
            const requireCollectionArgument = function(args) {{
                if (!args.length) {{
                    throw new TypeError('1 argument required, but only 0 present.');
                }}
            }};
            ['item', 'namedItem'].forEach(function(name) {{
                Object.defineProperty(pluginLayer, name, {{
                    value: Plugin.prototype[name], configurable: true, writable: true, enumerable: true
                }});
                __replaceWithProxy(pluginLayer, name, {{
                    apply: function(target, thisArg, args) {{
                        const mimes = pluginMimes.get(thisArg);
                        if (!mimes) return __nativeCache.reflectApply(target, thisArg, args);
                        // A-146: native argument validation + brand check on a
                        // REAL Plugin receiver (0 args throws TypeError).
                        if (nativePluginReceiver) {{
                            __nativeCache.reflectApply(target, nativePluginReceiver, args);
                        }} else {{
                            requireCollectionArgument(args);
                        }}
                        if (name === 'item') return mimes[toCollectionIndex(args[0])] || null;
                        return mimes.find(function(m) {{ return m.type === String(args[0]); }}) || null;
                    }}
                }});
            }});

            const pluginArray = pluginSpecs.map(function(name) {{
                const plugin = Object.create(pluginLayer);
                pluginValues.set(plugin, {{
                    name: name, filename: 'internal-pdf-viewer',
                    description: 'Portable Document Format', length: 2
                }});
                return plugin;
            }});
            const mimeObjs = ['application/pdf', 'text/pdf'].map(function(type) {{
                const mime = Object.create(mimeLayer);
                mimeValues.set(mime, {{
                    type: type, suffixes: 'pdf', description: 'Portable Document Format',
                    enabledPlugin: pluginArray[0]
                }});
                installValue(pluginArray[0], type, mime, false);
                return mime;
            }});
            installValue(pluginArray[0], '0', mimeObjs[0], true);
            installValue(pluginArray[0], '1', mimeObjs[1], true);
            pluginMimes.set(pluginArray[0], mimeObjs);
            pluginArray.slice(1).forEach(function(plugin) {{
                const mimes = mimeObjs.map(function(mime) {{
                    const perPluginMime = Object.create(mimeLayer);
                    mimeValues.set(perPluginMime, {{
                        type: mime.type, suffixes: 'pdf', description: 'Portable Document Format',
                        enabledPlugin: plugin
                    }});
                    return perPluginMime;
                }});
                pluginMimes.set(plugin, mimes);
                mimes.forEach(function(mime, index) {{
                    installValue(plugin, String(index), mime, true);
                    installValue(plugin, mime.type, mime, false);
                }});
            }});

            const pluginsLayer = makeLayer(PluginArray.prototype, {{}});
            proxyLayerGetter(pluginsLayer, 'length', pluginArray.length, nativePluginArray);
            ['item', 'namedItem', 'refresh'].forEach(function(name) {{
                installCollectionMethod(pluginsLayer, name, nativePluginArray, pluginArray);
            }});
            const pluginsFake = Object.create(pluginsLayer);
            pluginArray.forEach(function(plugin, index) {{
                installValue(pluginsFake, String(index), plugin, true);
                installValue(pluginsFake, plugin.name, plugin, false);
            }});

            const mimeTypesLayer = makeLayer(MimeTypeArray.prototype, {{}});
            proxyLayerGetter(mimeTypesLayer, 'length', mimeObjs.length, nativeMimeTypeArray);
            ['item', 'namedItem'].forEach(function(name) {{
                installCollectionMethod(mimeTypesLayer, name, nativeMimeTypeArray, mimeObjs);
            }});
            const mimeTypesFake = Object.create(mimeTypesLayer);
            mimeObjs.forEach(function(mime, index) {{
                installValue(mimeTypesFake, String(index), mime, true);
                installValue(mimeTypesFake, mime.type, mime, false);
            }});
            __replaceGetterWithProxy(Navigator.prototype, 'plugins', pluginsFake);
            __replaceGetterWithProxy(Navigator.prototype, 'mimeTypes', mimeTypesFake);
            // A-145 (live, plain-Chrome control): a detector calling the native
            // PluginArray/Plugin/MimeTypeArray/MimeType accessors/methods
            // directly with our collection as receiver got Illegal invocation
            // (plain: values). Guard those native prototypes too. mimeLayer and
            // pluginLayer are shared by every entry, so the guard routes by
            // layer identity via the WeakMap lookups already in the getters.
            ['length', 'item', 'namedItem', 'refresh'].forEach(function(k) {{
                __guardNativeProto(PluginArray.prototype, k);
            }});
            ['length', 'item', 'namedItem'].forEach(function(k) {{
                __guardNativeProto(MimeTypeArray.prototype, k);
            }});
            ['name', 'filename', 'description', 'length', 'item', 'namedItem'].forEach(function(k) {{
                __guardNativeProto(Plugin.prototype, k);
            }});
            ['type', 'suffixes', 'description', 'enabledPlugin'].forEach(function(k) {{
                __guardNativeProto(MimeType.prototype, k);
            }});
            }}
        }}
    }} catch(e) {{}}

    // 10. Battery API Shield
    // A-91 (worker matrix, live): getBattery exists in Workers, but this
    // section was DOM-gated — worker calls threw while main resolved the
    // spoofed BatteryManager. Runs in every realm now.
    try {{
        // Hunt A-14: the old code ASSIGNED navigator.getBattery, which creates
        // an OWN property on the navigator INSTANCE. A real Chrome keeps
        // getBattery on Navigator.prototype, and the navigator instance has
        // NO own properties at all — so a single
        // `Object.getOwnPropertyNames(navigator)` exposed the patch
        // (measured: the real Chrome returned "(none)", the shielded one
        // returned "getBattery"). The override now lives on the prototype.
        const __batteryHost = (typeof Navigator !== 'undefined' && Navigator.prototype && Navigator.prototype.getBattery)
            ? Navigator.prototype
            : navigator;
        if (__batteryHost.getBattery) {{
            const batData = {battery_json};
            // Hunt A-26: the battery object was a PLAIN object — a real
            // Chrome returns a BatteryManager instance whose values live on
            // the prototype (measured: the real one has NO own properties,
            // ours had six). A detector reads
            // Object.getPrototypeOf(battery).constructor.name and sees
            // "Object" instead of "BatteryManager".
            const batteryProto = (typeof BatteryManager !== 'undefined' && BatteryManager.prototype)
                ? BatteryManager.prototype
                : Object.prototype;
            // Hunt A-37 (identity): the W3C Battery Status contract resolves
            // EVERY getBattery() call to the SAME BatteryManager singleton
            // (measured: the native Chrome answers b1 === b2 with true). Our
            // buildBattery() constructed a NEW object per call —
            // `await getBattery() === await getBattery()` was false, a
            // two-line detector. The manager is built ONCE and cached.
            // Hunt A-37 (events): the old code stubbed addEventListener/
            // removeEventListener/dispatchEvent as no-op functions — but
            // BatteryManager.prototype ALREADY inherits the real
            // EventTarget methods; the stubs replaced them, so
            // `b.addEventListener === EventTarget.prototype.addEventListener`
            // was false (measured), another identity check. The real
            // prototype chain carries the native event API — no stubs: the
            // values live on a prototype layer, the events stay native.
            const __batterySingleton = __makeNativeLike(batteryProto, {{
                charging: batData.charging,
                chargingTime: batData.charging_time,
                dischargingTime: batData.discharging_time,
                level: batData.level
            }}, {{
                // A-123 (live, plain-Chrome control): BatteryManager's four
                // EventHandler attributes threw TypeError (Illegal
                // invocation) on both read and write — plain Chrome reads
                // them as null and assigning a handler makes it fire on
                // dispatch. A-122's EventHandler accessor branch installs
                // them as get/set accessors bridged to addEventListener.
                onchargingchange: null,
                onchargingtimechange: null,
                ondischargingtimechange: null,
                onlevelchange: null
            }});
            // Class 2 fix: a Proxy over the NATIVE getBattery.
            __replaceWithProxy(__batteryHost, 'getBattery', {{
                apply: function(target, thisArg, args) {{
                    return Promise.resolve(__batterySingleton);
                }}
            }});
        }}
    }} catch(e) {{}}

    // 11. Geolocation API Shield
        if (__hasDom) {{
    try {{
        const geoConf = {geo_json};
        if (navigator.geolocation && (geoConf.latitude || geoConf.longitude)) {{
            // A-63: genuine GeolocationPosition/GeolocationCoordinates
            // instances (native-shaped layer, no own props — the old plain
            // literals failed instanceof/prototype checks, and every
            // callback shared ONE frozen-timestamp object). A fresh
            // position per call; watchPosition gets distinct increasing
            // ids and a clearWatch no-op on the prototype.
            const __makePosition = function() {{
                const coordsProto = (typeof GeolocationCoordinates !== 'undefined') ? GeolocationCoordinates.prototype : null;
                const posProto = (typeof GeolocationPosition !== 'undefined') ? GeolocationPosition.prototype : null;
                // A-128 (live): GeolocationCoordinates/GeolocationPosition
                // carry a native toJSON(); on the synthetic layer receiver it
                // throws TypeError (Illegal invocation) and JSON.stringify()
                // of a position died with it. Proxy the NATIVE toJSON (native
                // toString target kept) for our instances only, with the
                // serialisation in the spec's field order (A-89/A-127 pattern).
                const nativeCoordsToJSON = coordsProto && coordsProto.toJSON;
                const nativePosToJSON = posProto && posProto.toJSON;
                const geoJSONMeta = new WeakMap();
                const coordsToJSONFn = nativeCoordsToJSON ? new Proxy(nativeCoordsToJSON, __stripProxyFromErrors({{
                    apply: function(target, thisArg, args) {{
                        if (!geoJSONMeta.has(thisArg)) return __nativeCache.reflectApply(target, thisArg, args);
                        return {{
                            latitude: thisArg.latitude,
                            longitude: thisArg.longitude,
                            altitude: thisArg.altitude,
                            accuracy: thisArg.accuracy,
                            altitudeAccuracy: thisArg.altitudeAccuracy,
                            heading: thisArg.heading,
                            speed: thisArg.speed
                        }};
                    }}
                }})) : null;
                const posToJSONFn = nativePosToJSON ? new Proxy(nativePosToJSON, __stripProxyFromErrors({{
                    apply: function(target, thisArg, args) {{
                        if (!geoJSONMeta.has(thisArg)) return __nativeCache.reflectApply(target, thisArg, args);
                        let c = thisArg.coords;
                        try {{ c = (c && typeof c.toJSON === 'function') ? c.toJSON() : c; }} catch(e) {{}}
                        return {{ coords: c, timestamp: thisArg.timestamp }};
                    }}
                }})) : null;
                const coordsExtra = {{}};
                if (coordsToJSONFn) {{
                    __proxyTargets.set(coordsToJSONFn, nativeCoordsToJSON);
                    __redirectToString(coordsToJSONFn, nativeCoordsToJSON);
                    coordsExtra.toJSON = coordsToJSONFn;
                }}
                const coords = __makeNativeLike(coordsProto, {{
                    latitude: geoConf.latitude,
                    longitude: geoConf.longitude,
                    accuracy: geoConf.accuracy,
                    altitude: null,
                    altitudeAccuracy: null,
                    heading: null,
                    speed: null
                }}, coordsExtra);
                const posExtra = {{}};
                if (posToJSONFn) {{
                    __proxyTargets.set(posToJSONFn, nativePosToJSON);
                    __redirectToString(posToJSONFn, nativePosToJSON);
                    posExtra.toJSON = posToJSONFn;
                }}
                const pos = __makeNativeLike(posProto, {{
                    coords: coords,
                    // A-132 (live, plain-Chrome control): a native
                    // GeolocationPosition's timestamp is ONE value fixed when
                    // the position is created (measured: three reads over
                    // ~1 s differed by 1011 ms with a Date.now() getter).
                    // Freeze it at construction; each __makePosition() call
                    // still gets a fresh timestamp.
                    timestamp: Date.now()
                }}, posExtra);
                try {{ geoJSONMeta.set(coords, true); geoJSONMeta.set(pos, true); }} catch(e) {{}}
                return pos;
            }};
            let __watchSeq = 0;
            // Hunt A-14: the geolocation methods live on Geolocation.prototype
            // in a real Chrome — assigning them to the INSTANCE would add own
            // properties that a detector can list with one line.
            // Class 2 fix: Proxies over the NATIVE methods.
            const geoHost = (typeof Geolocation !== 'undefined' && Geolocation.prototype && Geolocation.prototype.getCurrentPosition)
                ? Geolocation.prototype
                : navigator.geolocation;
            __replaceWithProxy(geoHost, 'getCurrentPosition', {{
                apply: function(target, thisArg, args) {{
                    if (typeof args[0] === 'function') args[0](__makePosition());
                }}
            }});
            __replaceWithProxy(geoHost, 'watchPosition', {{
                apply: function(target, thisArg, args) {{
                    if (typeof args[0] === 'function') args[0](__makePosition());
                    return ++__watchSeq;
                }}
            }});
            if (geoHost && typeof geoHost.clearWatch === 'function' && !geoHost.__a63ClearWatch) {{
                try {{ Object.defineProperty(geoHost, '__a63ClearWatch', {{value: true, configurable: true}}); }} catch(e) {{}}
                __replaceWithProxy(geoHost, 'clearWatch', {{
                    apply: function(target, thisArg, args) {{
                        return __nativeCache.reflectApply(target, thisArg, args);
                    }}
                }});
            }}
        }}
    }} catch(e) {{}}
        }}

    // 10.1 Local Font Spoofing & queryLocalFonts
        if (__hasDom) {{
    try {{
        // Hunt A-16: the old code returned a HARDCODED list of nine families
        // regardless of the profile — while a real Windows box reports 25-60
        // (measured on the audit host: 40+ families were detectable by width
        // and 389 font files were installed). The list also advertised a
        // family the host does not have, so the queryLocalFonts answer and
        // the rendering probe contradicted each other. The pool is now part
        // of the PROFILE (stable per profile, different between profiles) and
        // the query returns it verbatim.
        const osPlatform = {platform_json}.toLowerCase();
        const profileFonts = {fonts_json};
        // A-63: FontData-shaped instances via the native-like layer
        // (plain literals failed prototype checks, and one shared array
        // let page mutations persist across calls).
        const __makeFontData = function(family, fullName, postscriptName, style) {{
            const proto = (typeof FontData !== 'undefined') ? FontData.prototype : null;
            return __makeNativeLike(proto, {{
                family: family,
                fullName: fullName,
                postscriptName: postscriptName,
                style: style
            }});
        }};
        const __buildFontList = function() {{
            if (profileFonts && profileFonts.length) {{
                return profileFonts.map(function(family) {{
                    return __makeFontData(family, family, family.replace(/[^A-Za-z0-9]/g, ''), 'Regular');
                }});
            }}
            return null;
        }};
        // Fallback families for profiles created before the font pool existed.
        const __fallbackFonts = function() {{
            const F = __makeFontData;
            if (osPlatform.includes('win')) {{
                return [
                    F("Arial", "Arial", "ArialMT", "Regular"),
                    F("Calibri", "Calibri", "CalibriMT", "Regular"),
                    F("Cambria", "Cambria", "Cambria", "Regular"),
                    F("Consolas", "Consolas", "Consolas", "Regular"),
                    F("Segoe UI", "Segoe UI", "SegoeUI", "Regular"),
                    F("Tahoma", "Tahoma", "Tahoma", "Regular"),
                    F("Times New Roman", "Times New Roman", "TimesNewRomanPSMT", "Regular"),
                    F("Verdana", "Verdana", "Verdana", "Regular")
                ];
            }}
            if (osPlatform.includes('mac')) {{
                return [
                    F("Arial", "Arial", "ArialMT", "Regular"),
                    F("Helvetica", "Helvetica", "Helvetica", "Regular"),
                    F("Helvetica Neue", "Helvetica Neue", "HelveticaNeue", "Regular"),
                    F("Menlo", "Menlo", "Menlo-Regular", "Regular"),
                    F("Monaco", "Monaco", "Monaco", "Regular"),
                    F("Times New Roman", "Times New Roman", "TimesNewRomanPSMT", "Regular")
                ];
            }}
            return [
                F("DejaVu Sans", "DejaVu Sans", "DejaVuSans", "Regular"),
                F("Liberation Sans", "Liberation Sans", "LiberationSans", "Regular"),
                F("Ubuntu", "Ubuntu", "Ubuntu", "Regular")
            ];
        }};

        if ('queryLocalFonts' in window) {{
            // Class 2 fix: a Proxy over the NATIVE queryLocalFonts.
            // A-63: a FRESH array of fresh FontData instances per call —
            // page mutation must not persist into the next answer.
            __replaceWithProxy(window, 'queryLocalFonts', {{
                apply: function(target, thisArg, args) {{
                    return Promise.resolve(__buildFontList() || __fallbackFonts());
                }}
            }});
        }}

        // Hunt A-16 (rendering side): a detector does NOT trust
        // queryLocalFonts — it measures the rendered width of a string in a
        // candidate family and compares it with the fallback. A family the
        // OS does not have renders with the DEFAULT font (measured: 404.02
        // px for a missing family vs 399.90 for Arial), so the query answer
        // and the rendering contradicted each other. The families the
        // profile claims but the OS lacks are now redirected to a REAL
        // sibling of the same class (a sans-serif for a sans-serif, a
        // monospace for a monospace), so the rendering is plausible and the
        // two answers agree. The mapping is per profile (the seed decides
        // which real family backs each claimed one), so two profiles differ.
        try {{
            // Hunt A-16 (rendering side): a detector does NOT trust
            // queryLocalFonts — it measures the rendered width of a string in
            // a candidate family and compares it with the fallback. A family
            // the OS does not have renders with the FALLBACK, so the query
            // answer and the rendering contradicted each other (measured: a
            // missing family and an unknown family render identically, while
            // an installed one differs).
            //
            // NOTE 1: the CSS font shorthand is only applied when it is
            // VALID — '72px "Missing"' without a fallback is invalid and the
            // previous font stays in effect. Every probe therefore carries
            // an explicit fallback.
            // NOTE 2: at document_start the system fonts are not loaded yet,
            // so a measurement taken there is unreliable (every family looks
            // missing). The detection therefore runs again once the fonts
            // are ready — the aliases are installed then.
            // Hunt A-29: the deferred install can run TWICE (fonts.ready and
            // DOMContentLoaded), and an icon font with no latin glyphs is
            // always reported "missing" by the width probe — so the SAME
            // family was aliased twice (measured: two identical @font-face
            // rules for "HoloLens MDL2 Assets"). The already-aliased families
            // are tracked and never duplicated.
            const __aliasedFamilies = [];
            const __widthWith = function(family, fallback) {{
                const c = document.createElement('canvas');
                const ctx = c.getContext('2d');
                if (!ctx) return 0;
                ctx.font = '72px "' + family + '", ' + fallback;
                return ctx.measureText('mmmwwwiiil').width;
            }};
            const __isMonoLike = /mono|courier|consol|code|menlo/i;
            const __isSerifLike = /times|georgia|garamond|palatino|cambria|constantia|book|song|mincho|ming|batang|gulim/i;
            const __candidates = ['Arial', 'Helvetica', 'Segoe UI', 'Tahoma', 'Verdana', 'Trebuchet MS',
                'Georgia', 'Times New Roman', 'Courier New', 'Consolas', 'DejaVu Sans',
                'Liberation Sans', 'Liberation Mono', 'DejaVu Sans Mono', 'Monaco', 'Menlo',
                'Courier', 'Noto Sans', 'Noto Mono', 'Ubuntu', 'Calibri', 'Cambria'];
            let __aliasesInstalled = false;
            const __installFontAliases = function() {{
                if (__aliasesInstalled) return;
                if (!document.fonts || !document.fonts.add) return;
                const monoW = __widthWith('__no_such_family__', 'monospace');
                const serifW = __widthWith('__no_such_family__', 'serif');
                if (!monoW || !serifW) return;
                // A family is missing when BOTH probes fall back — it renders
                // exactly like the fallback in every fallback slot. A real
                // monospace family matches the monospace fallback but NOT the
                // serif one, so it is recognised as installed.
                const __isMissing = function(family) {{
                    const m = __widthWith(family, 'monospace');
                    const s = __widthWith(family, 'serif');
                    return Math.abs(m - monoW) < 0.01 && Math.abs(s - serifW) < 0.01;
                }};
                const __realFamilies = __candidates.filter(function(f) {{ return !__isMissing(f); }});
                // The measurement is only trustworthy when at least one
                // candidate was recognised as installed.
                if (!__realFamilies.length) return;
                const __serifReal = __realFamilies.filter(function(f) {{ return __isSerifLike.test(f); }});
                const __monoReal = __realFamilies.filter(function(f) {{ return __isMonoLike.test(f); }});
                const __sansReal = __realFamilies.filter(function(f) {{
                    return !__isSerifLike.test(f) && !__isMonoLike.test(f);
                }});
                const __missing = fontList
                    .map(function(f) {{ return f.family; }})
                    .filter(function(f) {{ return __isMissing(f); }});
                if (!__missing.length) {{
                    __aliasesInstalled = true;
                    return;
                }}
                const __style = document.createElement('style');
                const __rules = [];
                const __aliasFamilies = [];
                __missing.forEach(function(family, idx) {{
                    // Hunt A-29: never alias the same family twice
                    if (__aliasedFamilies.indexOf(family) !== -1) return;
                    let donor = null;
                    if (__isMonoLike.test(family)) donor = __monoReal.length ? __monoReal[idx % __monoReal.length] : null;
                    else if (__isSerifLike.test(family)) donor = __serifReal.length ? __serifReal[idx % __serifReal.length] : null;
                    else donor = __sansReal.length ? __sansReal[idx % __sansReal.length] : null;
                    if (!donor) return;
                    const __safeFamily = family.replace(/"/g, '');
                    const __safeDonor = donor.replace(/"/g, '');
                    __aliasFamilies.push(__safeFamily);
                    __rules.push('@font-face {{ font-family: "' + __safeFamily + '";'
                        + ' src: local("' + __safeDonor + '");'
                        + ' font-weight: normal; font-style: normal; }}');
                }});
                if (__rules.length) {{
                    // A-51: at document_start both head and documentElement
                    // may still be null.  The old appendChild threw after the
                    // families were marked aliased, so retries produced zero
                    // rules and never installed either aliases or filters.
                    const styleHost = document.head || document.documentElement;
                    if (!styleHost) return;
                    __style.textContent = __rules.join('\\n');
                    styleHost.appendChild(__style);
                    __aliasFamilies.forEach(function(family) {{ __aliasedFamilies.push(family); }});
                    // Hunt A-27: the @font-face aliases land in the
                    // document's FontFaceSet, so a page can read them:
                    // `document.fonts.size` was 1 instead of 0 and
                    // `document.fonts.forEach` exposed the family name with
                    // the status "unloaded" — a family the machine does not
                    // have, listed by the CSS font API. The aliases must
                    // stay registered (that is what makes the family
                    // render), but the FontFaceSet must not show them.
                    // The size and the enumeration are therefore filtered.
                    try {{
                        if (document.fonts) {{
                            const __isAlias = function(face) {{
                                if (!face || !face.family) return false;
                                return __aliasFamilies.indexOf(face.family) !== -1;
                            }};
                            const fontSetProto = Object.getPrototypeOf(document.fonts);
                            const __nativeSize = Object.getOwnPropertyDescriptor(fontSetProto, 'size');
                            const nativeValuesMethod = Object.getOwnPropertyDescriptor(fontSetProto, 'values').value;
                            const __countVisible = function() {{
                                let n = 0;
                                try {{
                                    const nativeValues = Object.getOwnPropertyDescriptor(fontSetProto, 'values').value;
                                    for (const face of nativeValues.call(document.fonts)) {{
                                        if (!__isAlias(face)) n++;
                                    }}
                                }} catch(e) {{}}
                                return n;
                            }};
                            // A-51: filter on the prototype with native Proxy
                            // targets.  Own-instance plain functions exposed
                            // prototype/constructibility, and every generator
                            // was misleadingly named "iterator".
                            if (__nativeSize && __nativeSize.get) {{
                                const nativeSizeGet = __nativeSize.get;
                                const sizeGetter = new Proxy(nativeSizeGet, __stripProxyFromErrors({{
                                    apply: function(target, thisArg, args) {{
                                        __nativeCache.reflectApply(target, thisArg, args);
                                        return __countVisible();
                                    }}
                                }}));
                                __proxyTargets.set(sizeGetter, nativeSizeGet);
                                __redirectToString(sizeGetter, nativeSizeGet);
                                Object.defineProperty(fontSetProto, 'size', {{
                                    get: sizeGetter, configurable: true,
                                    enumerable: __nativeSize.enumerable
                                }});
                            }}
                            __replaceWithProxy(fontSetProto, 'forEach', {{
                                apply: function(target, thisArg, args) {{
                                    const cb = args[0];
                                    const thisArg2 = args[1];
                                    return __nativeCache.reflectApply(target, thisArg, [function(face) {{
                                        if (__isAlias(face)) return;
                                        cb.call(thisArg2, face, face, thisArg);
                                    }}, thisArg2]);
                                }}
                            }});
                            ['entries', 'values', 'keys'].forEach(function(name) {{
                                __replaceWithProxy(fontSetProto, name, {{
                                    apply: function(target, thisArg, args) {{
                                        const nativeIterator = __nativeCache.reflectApply(target, thisArg, args);
                                        // A-53: preserve the native iterator
                                        // object and lazily skip aliases in
                                        // next().  Materializing an array
                                        // changed [object FontFaceSet Iterator]
                                        // into [object Array Iterator].
                                        const nativeNext = nativeIterator.next;
                                        let iteratorProxy;
                                        const filteredNext = new Proxy(nativeNext, __stripProxyFromErrors({{
                                            apply: function(nextTarget, thisArg, args) {{
                                                if (thisArg !== iteratorProxy) {{
                                                    return __nativeCache.reflectApply(nextTarget, thisArg, args);
                                                }}
                                                let result;
                                                do {{
                                                    result = __nativeCache.reflectApply(nextTarget, nativeIterator, args);
                                                    if (result.done) return result;
                                                    const entry = result.value;
                                                    const face = (entry && entry[1]) ? entry[1] : entry;
                                                    if (!__isAlias(face)) return result;
                                                }} while (true);
                                            }}
                                        }}));
                                        __proxyTargets.set(filteredNext, nativeNext);
                                        __redirectToString(filteredNext, nativeNext);
                                        iteratorProxy = new Proxy(nativeIterator, __stripProxyFromErrors({{
                                            get: function(target, property, receiver) {{
                                                if (property === 'next') return filteredNext;
                                                const value = Reflect.get(target, property, target);
                                                if (property === Symbol.iterator) {{
                                                    // Array.from/for-of calls
                                                    // the returned object's
                                                    // next(), so @@iterator
                                                    // must yield the Proxy,
                                                    // not the raw native iterator.
                                                    return function() {{ return receiver; }};
                                                }}
                                                // Native iterator helpers must
                                                // retain the iterator's brand.
                                                return typeof value === 'function' ? value.bind(target) : value;
                                            }}
                                        }}));
                                        return iteratorProxy;
                                    }}
                                }});
                            }});
                            // Native @@iterator is exactly values, including
                            // function identity.  Point it at the installed
                            // Proxy rather than creating a second wrapper.
                            const nativeIterable = Object.getOwnPropertyDescriptor(
                                fontSetProto, Symbol.iterator);
                            if (nativeIterable && nativeIterable.value === nativeValuesMethod) {{
                                Object.defineProperty(fontSetProto, Symbol.iterator, {{
                                    value: fontSetProto.values,
                                    configurable: nativeIterable.configurable,
                                    enumerable: nativeIterable.enumerable,
                                    writable: nativeIterable.writable
                                }});
                            }}
                        }}
                    }} catch(e) {{}}
                }}
                if (__rules.length) __aliasesInstalled = true;
            }};
            try {{ __installFontAliases(); }} catch(e) {{}}
            // Re-run once the fonts are ready (the first measurement at
            // document_start is unreliable).
            try {{
                if (document.fonts && document.fonts.ready && document.fonts.ready.then) {{
                    document.fonts.ready.then(function() {{
                        try {{ __installFontAliases(); }} catch(e) {{}}
                    }}).catch(function() {{}});
                }}
            }} catch(e) {{}}
            try {{
                document.addEventListener('DOMContentLoaded', function() {{
                    try {{ __installFontAliases(); }} catch(e) {{}}
                }}, {{once: true}});
                document.addEventListener('readystatechange', function() {{
                    try {{ __installFontAliases(); }} catch(e) {{}}
                }}, {{once: true}});
                // The CDP injector can run after DOMContentLoaded and after
                // fonts.ready has already resolved.  Schedule one concrete
                // retry after the parser has created the document root.
                if (typeof requestAnimationFrame === 'function') {{
                    requestAnimationFrame(function() {{
                        try {{ __installFontAliases(); }} catch(e) {{}}
                    }});
                }}
            }} catch(e) {{}}
        }} catch(e) {{}}
    }} catch(e) {{}}
        }}

    // 10.2 SpeechSynthesis Voices Matching Platform
    // Anti-detect (audit F-20): a real Windows 10/11 box ships 10+ SAPI
    // voices, macOS ~70, desktop Linux (speech-dispatcher/espeak) 4-8; a
    // three-voice "Windows" is not a machine anyone owns. Pools now match
    // the real distributions, and a per-profile subset varies the set.
        if (__hasDom) {{
    try {{
        if (window.speechSynthesis && window.speechSynthesis.getVoices) {{
            const osPlatform = {platform_json}.toLowerCase();
            const mk = function(name, lang, isDefault) {{
                return {{ name: name, lang: lang, default: !!isDefault, localService: true, voiceURI: name }};
            }};
            const winPool = [
                mk("Microsoft David - English (United States)", "en-US", false),
                mk("Microsoft Zira - English (United States)", "en-US", false),
                mk("Microsoft Mark - English (United States)", "en-US", false),
                mk("Microsoft Guy - English (United States)", "en-US", false),
                mk("Microsoft Aria - English (United States)", "en-US", false),
                mk("Microsoft Jenny - English (United States)", "en-US", false),
                mk("Microsoft Anika - English (United Kingdom)", "en-GB", false),
                mk("Microsoft Ryan - English (United Kingdom)", "en-GB", false),
                mk("Microsoft Heera - English (India)", "en-IN", false),
                mk("Microsoft Katja - German (Germany)", "de-DE", false),
                mk("Microsoft Paulina - Polish (Poland)", "pl-PL", false),
                mk("Microsoft Ayumi - Japanese (Japan)", "ja-JP", false)
            ];
            const macPool = [
                mk("Samantha", "en-US", false),
                mk("Alex", "en-US", false),
                mk("Victoria", "en-US", false),
                mk("Daniel", "en-GB", false),
                mk("Karen", "en-AU", false),
                mk("Moira", "en-IE", false),
                mk("Tessa", "en-ZA", false),
                mk("Fiona", "en-GB", false),
                mk("Allison", "en-US", false),
                mk("Ava", "en-US", false),
                mk("Susan", "en-US", false),
                mk("Yuna", "ko-KR", false)
            ];
            const linuxPool = [
                mk("English (America)+default", "en-US", false),
                mk("English (Great Britain)", "en-GB", false),
                mk("German (Germany)", "de-DE", false),
                mk("French (France)", "fr-FR", false),
                mk("Spanish (Spain)", "es-ES", false),
                mk("Italian (Italy)", "it-IT", false),
                mk("Russian (Russia)", "ru-RU", false),
                mk("Polish (Poland)", "pl-PL", false)
            ];
            // Per-profile deterministic subset (seeded shuffle) so two
            // profiles never report the identical voice list.
            const shuffleSeed = ({fp.canvas_noise_seed} >>> 0) || 1;
            const pickSubset = function(pool, keep) {{
                const out = pool.slice();
                for (let i = out.length - 1; i > 0; i--) {{
                    let s = (shuffleSeed ^ (i * 2654435761)) >>> 0;
                    s = (s * 1664525 + 1013904223) >>> 0;
                    const j = s % (i + 1);
                    const tmp = out[i]; out[i] = out[j]; out[j] = tmp;
                }}
                const chosen = out.slice(0, keep);
                // A-109 (live probe): the default voice was chosen[0] after a
                // seeded shuffle — a ja-JP persona got an en-IN default. A
                // real machine's default matches the OS display language:
                // prefer a voice in the profile's first language, falling
                // back to the first entry only when the pool has none.
                const primaryLang = {primary_language_json};
                let defIdx = chosen.findIndex(function(v) {{ return v.lang === primaryLang; }});
                if (defIdx < 0) {{
                    const primaryBase = primaryLang.split('-')[0];
                    defIdx = chosen.findIndex(function(v) {{ return v.lang.split('-')[0] === primaryBase; }});
                }}
                if (defIdx < 0) defIdx = 0;
                chosen[defIdx] = Object.assign({{}}, chosen[defIdx], {{ default: true }});
                return chosen;
            }};
            let voicesData;
            if (osPlatform.includes('win')) {{
                voicesData = pickSubset(winPool, 8 + (shuffleSeed % 5));
            }} else if (osPlatform.includes('mac')) {{
                voicesData = pickSubset(macPool, 6 + (shuffleSeed % 5));
            }} else {{
                voicesData = pickSubset(linuxPool, 4 + (shuffleSeed % 4));
            }}
            // Hunt A-03: SpeechSynthesisVoice.prototype.name/lang/default are
            // GETTER-ONLY accessors. Object.assign() onto such an instance
            // throws "TypeError: Cannot set property name of
            // #<SpeechSynthesisVoice> which has only a getter" — and because
            // the whole section lives in one try-block, that single throw
            // ABORTED the rest of the section: the profile's voice pool was
            // never installed and the page kept the HOST's voices (21 on the
            // test machine vs the 8-12 the profile claims). The own properties
            // are now defined with defineProperty, which works on a
            // getter-only prototype.
            const voiceObjects = voicesData.map(v => {{
                // Hunt A-28: the native voices carry NO own properties —
                // their values live on the prototype (measured: the real
                // Chrome's SpeechSynthesisVoice has own="(none)"; ours listed
                // name/lang/default/localService/voiceURI). The same class of
                // defect as A-26 (the battery/devices/GPU info). The values
                // now live on a prototype layer over the NATIVE prototype,
                // so defineProperty is not even needed (which also fixes the
                // A-03 getter-only crash for good).
                const voiceProto = window.SpeechSynthesisVoice ? SpeechSynthesisVoice.prototype : Object.prototype;
                return __makeNativeLike(voiceProto, v);
            }});
            // A-124 (live, plain-Chrome control): assigning one of the
            // spoofed voices to `utterance.voice` threw TypeError — the
            // native setter validates the internal SpeechSynthesisVoice slot
            // and a synthetic layer has none (plain Chrome accepts the
            // assignment and `u.voice === voice` is true). Track our voices in
            // a set and keep the assignment through a WeakMap; real voices
            // still go through the native setter untouched.
            try {{
                if (typeof SpeechSynthesisUtterance !== 'undefined' && SpeechSynthesisUtterance.prototype) {{
                    const voiceDesc = Object.getOwnPropertyDescriptor(SpeechSynthesisUtterance.prototype, 'voice');
                    if (voiceDesc && voiceDesc.get && voiceDesc.set) {{
                        const syntheticVoices = new Set(voiceObjects);
                        const voiceStore = new WeakMap();
                        const nativeVoiceGet = voiceDesc.get;
                        const nativeVoiceSet = voiceDesc.set;
                        const voiceGetProxy = new Proxy(nativeVoiceGet, __stripProxyFromErrors({{
                            apply: function(target, thisArg, args) {{
                                if (voiceStore.has(thisArg)) return voiceStore.get(thisArg);
                                return __nativeCache.reflectApply(target, thisArg, args);
                            }}
                        }}));
                        const voiceSetProxy = new Proxy(nativeVoiceSet, __stripProxyFromErrors({{
                            apply: function(target, thisArg, args) {{
                                const val = args[0];
                                if (val && typeof val === 'object' && syntheticVoices.has(val)) {{
                                    voiceStore.set(thisArg, val);
                                    return undefined;
                                }}
                                voiceStore.delete(thisArg);
                                return __nativeCache.reflectApply(target, thisArg, args);
                            }}
                        }}));
                        __proxyTargets.set(voiceGetProxy, nativeVoiceGet);
                        __proxyTargets.set(voiceSetProxy, nativeVoiceSet);
                        Object.defineProperty(SpeechSynthesisUtterance.prototype, 'voice', {{
                            get: voiceGetProxy, set: voiceSetProxy,
                            configurable: true, enumerable: voiceDesc.enumerable
                        }});
                        __redirectToString(voiceGetProxy, nativeVoiceGet);
                        __redirectToString(voiceSetProxy, nativeVoiceSet);
                    }}
                }}
            }} catch(e) {{}}
            // Hunt A-14: getVoices lives on SpeechSynthesis.prototype in a
            // real Chrome; the speechSynthesis INSTANCE has no own properties.
            const speechHost = (typeof SpeechSynthesis !== 'undefined' && SpeechSynthesis.prototype && SpeechSynthesis.prototype.getVoices)
                ? SpeechSynthesis.prototype
                : window.speechSynthesis;
            // Hunt A-34: the native Chrome FIRST getVoices() call returns []
            // — the voice list loads asynchronously and the page MUST listen
            // for the voiceschanged event (measured: host first call = 0,
            // event fires, second call = the voices; our old spoof answered
            // the full pool instantly and NEVER fired the event — a page
            // following the MDN recipe saw an API that is "too available",
            // a two-line detector). The native pattern is emulated now: the
            // load starts on the FIRST getVoices() read (not at injection
            // time — otherwise the probe seconds later already sees the
            // pool), the voiceschanged Event fires asynchronously on the
            // real speechSynthesis object, and reads before it answer [].
            let voicesReady = false;
            let voicesLoadStarted = false;
            const voicesSetTimer = (function() {{
                try {{ return window.setTimeout; }} catch(e) {{ return null; }}
            }})();
            const startVoicesLoad = function() {{
                if (voicesLoadStarted) return;
                voicesLoadStarted = true;
                if (!voicesSetTimer) {{ voicesReady = true; return; }}
                try {{
                    voicesSetTimer(function() {{
                        voicesReady = true;
                        try {{
                            const ev = new Event('voiceschanged');
                            window.speechSynthesis.dispatchEvent(ev);
                        }} catch(e) {{}}
                    }}, 100 + ({fp.canvas_noise_seed} % 300));
                }} catch(e) {{
                    voicesReady = true;
                }}
            }};
            // Class 2 fix: a Proxy over the NATIVE getVoices.
            __replaceWithProxy(speechHost, 'getVoices', {{
                apply: function(target, thisArg, args) {{
                    if (!voicesReady) {{
                        startVoicesLoad();
                        // A-134 (live, plain-Chrome control): plain Chrome
                        // returns a FRESH array per getVoices() call (the
                        // array differs, its voice objects are the same and
                        // mutating one copy never affects the next read).
                        return [];
                    }}
                    // A-134: fresh array, same voice objects.
                    return voiceObjects.slice();
                }}
            }});
        }}
    }} catch(e) {{}}
        }}

    // 11. Subtle Canvas 2D Noise & OffscreenCanvas Noise (Noise Seed: {fp.canvas_noise_seed})
    // A-85 (live-measured vs plain-Chrome control): the WHOLE section used to
    // sit under __hasDom, so in a Worker the OffscreenCanvas read came back
    // CLEAN while the main-world read was noised — main != worker for
    // identical content (plain Chrome: equal). The shared core (seed,
    // mutate, getImageData hooks, raw reads, convertToBlob) now runs in
    // EVERY realm; only the HTMLCanvasElement copy paths stay DOM-only.
    if ({str(fp.canvas_noise).lower()}) {{
        try {{
            const seed = {fp.canvas_noise_seed};
            // Hunt A-04: the noise field used to be re-seeded from a CALL
            // COUNTER, so drawing the SAME content twice produced two
            // DIFFERENT canvas hashes. A real browser's canvas hash is
            // STABLE for identical content — an unstable hash is a one-line
            // automation tell (BrowserLeaks-style probes draw the same
            // content repeatedly and compare). The field is now derived from
            // the PROFILE seed and the CONTENT itself: the same content
            // yields the same hash (as on a real device), while two
            // profiles differ (the farm-wide uniqueness the noise exists
            // for). A checker that subtracts the noise needs the clean
            // image, which it does not have.
            const contentSeed = function(imageData) {{
                const data = imageData.data;
                const len = data.length;
                // FNV-1a over every 16th byte + the length: cheap, stable,
                // and sensitive to both content and size.
                let h = 2166136261 >>> 0;
                for (let i = 0; i < len; i += 16) {{
                    h ^= data[i];
                    h = Math.imul(h, 16777619) >>> 0;
                }}
                h ^= len;
                h = Math.imul(h, 16777619) >>> 0;
                return h >>> 0;
            }};
            const mutateCanvasData = function(imageData) {{
                if (!imageData || !imageData.data) return imageData;
                const len = imageData.data.length;
                let s = (seed ^ contentSeed(imageData)) >>> 0;
                s = (s * 2654435761) >>> 0;
                // Stride 17 keeps cost low on big canvases; the mutated channel
                // now walks RGBA instead of always landing with period 17 % 4.
                const start = s % 64;
                const stride = 13 + (s % 11);
                for (let i = start; i < len; i += stride) {{
                    s = (s * 1664525 + 1013904223) >>> 0;
                    const delta = ((s % 3) - 1);
                    imageData.data[i] = Math.max(0, Math.min(255, imageData.data[i] + delta));
                }}
                return imageData;
            }};

            // A-85 (live): in a Worker there is NO CanvasRenderingContext2D
            // (only the Offscreen variant) and no window — the unguarded
            // references threw ReferenceError and killed the whole section,
            // leaving worker canvas reads clean while main was noised.
            const hasCanvas2D = typeof CanvasRenderingContext2D !== 'undefined';
            const hasOffscreen2D = typeof OffscreenCanvasRenderingContext2D !== 'undefined';
            const origGetImageData = hasCanvas2D ? CanvasRenderingContext2D.prototype.getImageData : null;
            // Hunt A-22: the noise is applied EXACTLY ONCE, at the point
            // where the pixels are read. The old code applied it in
            // getImageData AND again in the toDataURL/toBlob copy, so the
            // main canvas carried the noise twice while the OffscreenCanvas
            // carried it once — two different images for the SAME content
            // (measured: 6908 differing bytes; a plain Chrome reports 0).
            // The copy now encodes the ALREADY-NOISED pixels.
            const origOffscreenGetImageData = hasOffscreen2D
                ? OffscreenCanvasRenderingContext2D.prototype.getImageData
                : null;
            // Class 2 fix: all canvas hooks are Proxies over the NATIVE
            // methods (the function shape stays native — 'prototype' in fn,
            // ownKeys, class-extends and the interface TypeErrors).
            if (hasCanvas2D) {{
                __replaceWithProxy(CanvasRenderingContext2D.prototype, 'getImageData', {{
                    apply: function(target, thisArg, args) {{
                        const imageData = __nativeCache.reflectApply(target, thisArg, args);
                        return mutateCanvasData(imageData);
                    }}
                }});
            }}

            if (hasOffscreen2D) {{
                __replaceWithProxy(OffscreenCanvasRenderingContext2D.prototype, 'getImageData', {{
                    apply: function(target, thisArg, args) {{
                        const img = __nativeCache.reflectApply(target, thisArg, args);
                        return mutateCanvasData(img);
                    }}
                }});
            }}

            // A-85: HTMLCanvasElement does not exist in a Worker — guard the
            // capture (the DOM-only hooks below check before use).
            const origToDataURL = (typeof HTMLCanvasElement !== 'undefined')
                ? HTMLCanvasElement.prototype.toDataURL : null;
            // Hunt A-04: the noise must be applied to a COPY of the canvas.
            // The old code read the pixels, mutated them and wrote them back
            // into the LIVE canvas (putImageData) — so the second
            // toDataURL() of the same canvas hashed ALREADY-NOISED pixels
            // and produced a third different value: the hash of identical
            // content changed on every call, which is exactly the
            // instability a canvas probe looks for. The noise is now
            // applied to a scratch canvas: the live canvas keeps its clean
            // pixels, and the SAME content always yields the SAME hash.
            //
            // Hunt A-22: the copy must read the RAW pixels — the hooked
            // getImageData would apply the noise a SECOND time (the main
            // canvas was noised twice, the OffscreenCanvas once, and
            // OffscreenCanvas.convertToBlob not at all — three different
            // images for ONE content, measured: the main PNG was 14314
            // bytes against the offscreen 9540, while a plain Chrome
            // produced the same image in both). All paths now share ONE
            // noise application on the raw pixels.
            const rawImageData = function(ctx, sx, sy, sw, sh) {{
                if (typeof OffscreenCanvasRenderingContext2D !== 'undefined'
                    && ctx instanceof OffscreenCanvasRenderingContext2D
                    && origOffscreenGetImageData) {{
                    return origOffscreenGetImageData.call(ctx, sx, sy, sw, sh);
                }}
                return origGetImageData.call(ctx, sx, sy, sw, sh);
            }};
            // The noised COPY of a canvas — the SINGLE place where the noise
            // is applied to the encoded output. The source pixels are read
            // raw and noised exactly once, so every encoding path (toDataURL,
            // toBlob, OffscreenCanvas.convertToBlob) yields the SAME image.
            // A-86: convertToBlob needs no DOM — it must be hooked in EVERY
            // realm (in a Worker the hook sat inside the DOM block below,
            // so worker PNGs encoded the CLEAN pixels: main 9942 B vs
            // worker 4406 B for identical content, live-measured).
            if (typeof OffscreenCanvas !== 'undefined' && OffscreenCanvas.prototype
                && OffscreenCanvas.prototype.convertToBlob) {{
                __replaceWithProxy(OffscreenCanvas.prototype, 'convertToBlob', {{
                    apply: function(target, thisArg, args) {{
                        try {{
                            const ctx = thisArg.getContext('2d');
                            if (ctx && thisArg.width > 0 && thisArg.height > 0) {{
                                const img = rawImageData(ctx, 0, 0, thisArg.width, thisArg.height);
                                mutateCanvasData(img);
                                const copy = new OffscreenCanvas(thisArg.width, thisArg.height);
                                const copyCtx = copy.getContext('2d');
                                if (copyCtx) {{
                                    copyCtx.putImageData(img, 0, 0);
                                    return __nativeCache.reflectApply(target, copy, args);
                                }}
                            }}
                        }} catch(err) {{}}
                        return __nativeCache.reflectApply(target, thisArg, args);
                    }}
                }});
            }}
            // DOM-only below this line (document.createElement): workers use
            // the OffscreenCanvas copy path instead.
            if (__hasDom) {{
            const noisyCopy = function(source) {{
                const ctx = source.getContext('2d');
                if (!ctx || source.width <= 0 || source.height <= 0) return null;
                const img = rawImageData(ctx, 0, 0, source.width, source.height);
                mutateCanvasData(img);
                const copy = document.createElement('canvas');
                copy.width = source.width;
                copy.height = source.height;
                const copyCtx = copy.getContext('2d');
                if (!copyCtx) return null;
                copyCtx.putImageData(img, 0, 0);
                return copy;
            }};
            __replaceWithProxy(HTMLCanvasElement.prototype, 'toDataURL', {{
                apply: function(target, thisArg, args) {{
                    try {{
                        const copy = noisyCopy(thisArg);
                        if (copy) {{
                            return __nativeCache.reflectApply(target, copy, args);
                        }}
                    }} catch(err) {{}}
                    return __nativeCache.reflectApply(target, thisArg, args);
                }}
            }});

            if (HTMLCanvasElement.prototype.toBlob) {{
                __replaceWithProxy(HTMLCanvasElement.prototype, 'toBlob', {{
                    apply: function(target, thisArg, args) {{
                        try {{
                            const copy = noisyCopy(thisArg);
                            if (copy) {{
                                return __nativeCache.reflectApply(target, copy, args);
                            }}
                        }} catch(err) {{}}
                        return __nativeCache.reflectApply(target, thisArg, args);
                    }}
                }});
            }}
            }}  // end DOM-only canvas copies (A-85)
        }} catch(e) {{}}
    }}

    // 12. AudioContext Fingerprint Noise & OfflineAudioContext
    if ({str(fp.audio_noise).lower()}) {{
        if (__hasDom) {{
        try {{
            const factor = {_js_number(fp.audio_noise_seed)} || 0.00001;
            // Per-call phase: the old code applied the identical deterministic
            // pattern ((i % 3) - 1) on every read, so two getChannelData calls
            // on the same buffer returned bitwise-identical arrays minus the
            // untouched samples — a checker diffs them and the noise cancels.
            let audioCallCount = 0;
            // Hunt A-06: the noise pass lives in the getChannelData getter
            // (the single owner of the mutation) — the old render helper called
            // the SPOOFED getter, which applied its own pass on top: the noise
            // was applied twice and the phase counter advanced twice per read.
            // The helper now only makes sure the getter is reached for every
            // channel, so an offline render carries the same noise as a
            // direct read.
            const applyAudioNoise = function(buffer) {{
                if (!buffer || !buffer.getChannelData) return buffer;
                audioCallCount = (audioCallCount + 1) >>> 0;
                const channels = buffer.numberOfChannels;
                for (let c = 0; c < channels; c++) {{
                    buffer.getChannelData(c);
                }}
                return buffer;
            }};

            // Class 2 fix: Proxies over the NATIVE audio methods.
            if (window.AudioBuffer) {{
                __replaceWithProxy(AudioBuffer.prototype, 'getChannelData', {{
                    apply: function(target, thisArg, args) {{
                        const data = __nativeCache.reflectApply(target, thisArg, args);
                        if (data && data.length > 0) {{
                            // Reuse the shared phase counter so direct reads and
                            // OfflineAudioContext renders never repeat the pattern.
                            audioCallCount = (audioCallCount + 1) >>> 0;
                            const ph = audioCallCount % 3;
                            const step = Math.max(1, Math.floor(data.length / 100));
                            for (let i = 0; i < data.length; i += step) {{
                                data[i] = data[i] + factor * ((((i + ph) % 3) - 1) * 0.5);
                            }}
                        }}
                        return data;
                    }}
                }});
            }}

            if (window.OfflineAudioContext) {{
                __replaceWithProxy(OfflineAudioContext.prototype, 'startRendering', {{
                    apply: function(target, thisArg, args) {{
                        return __nativeCache.reflectApply(target, thisArg, args).then(renderedBuffer => {{
                            return applyAudioNoise(renderedBuffer);
                        }});
                    }}
                }});
            }}

            // A-69: AnalyserNode time-domain reads are the SAME render seen
            // through another window — leaving them clean while buffers are
            // noised lets a checker diff buffer-vs-analyser and cancel the
            // noise. Apply the same phased pass after the native fill.
            if (window.AnalyserNode) {{
                const noiseFloatArray = function(arr) {{
                    if (!arr || arr.length === 0) return;
                    audioCallCount = (audioCallCount + 1) >>> 0;
                    const ph = audioCallCount % 3;
                    const step = Math.max(1, Math.floor(arr.length / 100));
                    for (let i = 0; i < arr.length; i += step) {{
                        arr[i] = arr[i] + factor * ((((i + ph) % 3) - 1) * 0.5);
                    }}
                }};
                __replaceWithProxy(AnalyserNode.prototype, 'getFloatTimeDomainData', {{
                    apply: function(target, thisArg, args) {{
                        const res = __nativeCache.reflectApply(target, thisArg, args);
                        noiseFloatArray(args[0]);
                        return res;
                    }}
                }});
                __replaceWithProxy(AnalyserNode.prototype, 'getByteTimeDomainData', {{
                    apply: function(target, thisArg, args) {{
                        const res = __nativeCache.reflectApply(target, thisArg, args);
                        const arr = args[0];
                        if (arr && arr.length > 0) {{
                            audioCallCount = (audioCallCount + 1) >>> 0;
                            const ph = audioCallCount % 3;
                            const step = Math.max(1, Math.floor(arr.length / 100));
                            for (let i = 0; i < arr.length; i += step) {{
                                const d = Math.round(factor * 127 * (((i + ph) % 3) - 1));
                                arr[i] = Math.max(0, Math.min(255, arr[i] + d));
                            }}
                        }}
                        return res;
                    }}
                }});
            }}
        }} catch(e) {{}}
        }}
    }}

    // 12b. Anti-detect (audit F-08): AudioContext hardware parameters.
    // sampleRate/baseLatency/maxChannelCount depend on the HOST sound card and
    // are a classic audio fingerprint; they are pinned to the profile values.
    try {{
        const fpSampleRate = {int(getattr(fp, "audio_sample_rate", 0) or 48000) or 48000};
        const fpBaseLatency = {_js_number(getattr(fp, "audio_base_latency", 0.005) or 0.005)};
        const fpMaxChannels = {int(getattr(fp, "audio_max_channels", 0) or 2) or 2};
        const replaceAudioGetter = function(proto, name, getValue) {{
            // sampleRate/baseLatency live on BaseAudioContext.prototype in
            // current Chrome, not as own properties of AudioContext.  Patch
            // the descriptor's actual owner instead of adding a shadowing
            // getter to every subclass (A-49).
            let owner = proto;
            let desc = null;
            while (owner && !desc) {{
                desc = Object.getOwnPropertyDescriptor(owner, name);
                if (!desc) owner = Object.getPrototypeOf(owner);
            }}
            if (!desc || !desc.get) return;
            const nativeGet = desc.get;
            const wrapped = new Proxy(nativeGet, __stripProxyFromErrors({{
                apply: function(target, thisArg, args) {{
                    // Preserve native receiver validation before substituting
                    // the profile value (A-46/A-49).
                    __nativeCache.reflectApply(target, thisArg, args);
                    return getValue.call(thisArg);
                }}
            }}));
            __proxyTargets.set(wrapped, nativeGet);
            __proxyOfTarget.set(nativeGet, wrapped);
            __redirectToString(wrapped, nativeGet);
            Object.defineProperty(owner, name, {{
                get: wrapped, configurable: true, enumerable: desc.enumerable
            }});
        }};
        const patchAudioCtor = function(Ctor) {{
            if (!Ctor) return;
            replaceAudioGetter(Ctor.prototype, 'sampleRate', function() {{ return fpSampleRate; }});
            replaceAudioGetter(Ctor.prototype, 'baseLatency', function() {{ return fpBaseLatency; }});
        }};
        patchAudioCtor(window.AudioContext);
        patchAudioCtor(window.OfflineAudioContext);
        patchAudioCtor(window.webkitAudioContext);
        if (window.AudioBuffer) {{
            replaceAudioGetter(AudioBuffer.prototype, 'sampleRate', function() {{ return fpSampleRate; }});
            // Hunt A-05: the numberOfChannels getter used to read
            // Object.getOwnPropertyDescriptor(AudioBuffer.prototype,
            // 'numberOfChannels') AT CALL TIME — but by then the descriptor
            // on the prototype was ALREADY the spoofing getter, so it called
            // ITSELF: an infinite recursion that surfaced as
            // "RangeError: Maximum call stack size exceeded" in every
            // AudioBuffer/OfflineAudioContext consumer (the audio noise
            // section reads buffer.numberOfChannels). The original
            // descriptor is now captured BEFORE the override.
            const origChannelsDesc = Object.getOwnPropertyDescriptor(AudioBuffer.prototype, 'numberOfChannels');
            replaceAudioGetter(AudioBuffer.prototype, 'numberOfChannels', function() {{
                const v = origChannelsDesc && origChannelsDesc.get
                    ? __nativeCache.reflectApply(origChannelsDesc.get, this, []) : fpMaxChannels;
                return Math.min(v, fpMaxChannels);
            }});
        }}
    }} catch(e) {{}}

    // 12c. Anti-detect (audit F-07 / A-58): matchMedia must report the
    // profile's preferences (color scheme / reduced motion / DPR), not the
    // host's — a dark-mode host under a light-profile fingerprint is a
    // one-call tell. A-58: the previous hook returned PLAIN OBJECT LITERALS
    // for these queries — not MediaQueryList instances, wrong prototype,
    // dead events, hand-written listener functions. Now the NATIVE
    // matchMedia always runs first and only the instance's `matches`
    // accessor is shadowed (own data property on the real object), so
    // instanceof/prototype/media/listeners/dispatch all stay genuine.
        if (__hasDom) {{
    try {{
        const spoofDpr = {_js_number(fp.device_pixel_ratio)};
        // Profile defaults (unchanged from F-07): light color scheme,
        // no reduced-motion preference. DPR queries honour min/max/exact:
        // evaluate the (possibly compound) query against a native evaluator
        // whose DPR is the profile's, by rewriting the query's DPR feature
        // values to the profile DPR and asking native matchMedia — that
        // keeps compound (and/or/not) semantics native instead of regexing
        // a single trailing number.
        const __mmDpr = function(q) {{
            // returns true/false if q contains a *-device-pixel-ratio or
            // resolution feature, else null (not a DPR query)
            // A-116 (live): the hook only knew *-device-pixel-ratio; the
            // equivalent `resolution`/`min-resolution`/`max-resolution`
            // features (dppx/dpi/dpcm) answered the HOST density — a
            // spoofed-DPR-1 profile on a 2x host reported
            // (min-resolution: 2dppx) true.
            if (!q.includes('device-pixel-ratio') && !q.includes('resolution')) return null;
            let kind = 'exact', want = 0;
            const dprAsked = q.match(/((?:min-|max-)?(?:-webkit-)?device-pixel-ratio)\\s*:\\s*([\\d.]+)/);
            if (dprAsked) {{
                kind = dprAsked[1].indexOf('min-') === 0 ? 'min'
                    : (dprAsked[1].indexOf('max-') === 0 ? 'max' : 'exact');
                want = parseFloat(dprAsked[2]);
            }} else {{
                const resAsked = q.match(/((?:min-|max-)?resolution)\\s*:\\s*([\\d.]+)\\s*(dppx|dpi|dpcm)/);
                if (!resAsked) return null;
                kind = resAsked[1].indexOf('min-') === 0 ? 'min'
                    : (resAsked[1].indexOf('max-') === 0 ? 'max' : 'exact');
                want = parseFloat(resAsked[2]);
                if (resAsked[3] === 'dpi') want = want / 96;
                else if (resAsked[3] === 'dpcm') want = want / 37.7952755906;
            }}
            if (kind === 'min') return spoofDpr >= want;
            if (kind === 'max') return spoofDpr <= want;
            return Math.abs(spoofDpr - want) < 0.0001;
        }};
        const __mmOverride = function(target, thisArg, args) {{
            const q = String(args[0]);
            let forced = null;
            if (q.includes('prefers-color-scheme')) {{
                forced = !q.includes('dark');  // profile default: light scheme
            }} else if (q.includes('prefers-reduced-motion')) {{
                // A-157 (live, plain-Chrome control): a no-preference profile
                // answers reduce=false, no-preference=true and the boolean
                // `(prefers-reduced-motion)` = false (that form means
                // `: reduce`). The old branch forced false for EVERY
                // reduced-motion query, so `(prefers-reduced-motion:
                // no-preference)` reported false while CSS @media for the
                // same query matched — an impossible pair.
                forced = q.includes('no-preference');
            }} else {{
                forced = __mmDpr(q);
                // A-117: width/height features are NOT rewritten any more —
                // the real window is the viewport now, so the native engine
                // answer already matches innerWidth (the A-112 hook existed
                // only because the JS inner size was a formula).
            }}
            const mql = __nativeCache.reflectApply(target, thisArg, args);
            if (forced !== null && forced !== mql.matches) {{
                try {{
                    Object.defineProperty(mql, 'matches', {{
                        value: forced, writable: true, configurable: true, enumerable: true
                    }});
                }} catch (e) {{}}
            }}
            return mql;
        }};
        // Class 2 fix: a Proxy over the NATIVE matchMedia (apply trap only).
        __replaceWithProxy(window, 'matchMedia', {{
            apply: __mmOverride
        }});
    }} catch(e) {{}}
        }}

    // 12d. Anti-detect (audit F-15): full Intl locale consistency. The old hook
    // only replaced timeZone in resolvedOptions(); toLocale* methods still
    // formatted numbers/dates with the HOST locale, contradicting the profile.
    try {{
        const fpLocale = {json.dumps(fp.languages[0] if fp.languages else "en-US")};
        // Hunt A-01: the timezone hook is installed ONCE, here. Section 6
        // installs it too; installing it twice wrapped the first hook, and the
        // second one referenced an out-of-scope `targetTimezone` — every
        // Intl.DateTimeFormat().resolvedOptions() call threw a
        // ReferenceError, which broke the page instead of spoofing it.
        // Class 2 fix: a Proxy over the NATIVE resolvedOptions.
        __replaceWithProxy(Intl.DateTimeFormat.prototype, 'resolvedOptions', {{
            apply: function(target, thisArg, args) {{
                const res = __nativeCache.reflectApply(target, thisArg, args);
                res.timeZone = targetTimezone;
                res.locale = fpLocale;
                return res;
            }}
        }});
        // Hunt A-02: replacing the Intl constructors with a plain function
        // DROPPED their static members: Intl.NumberFormat.supportedLocalesOf
        // and Intl.DateTimeFormat.supportedLocalesOf became "is not a
        // function" — a hard TypeError in any site that calls them (and a
        // blatant sign of a tampered Intl). The static side is copied over
        // from the originals, and the constructor keeps the native shape
        // (prototype + toString). A-49 completes this with a native Proxy.
        const origNFF = Intl.NumberFormat;
        const origDTF = Intl.DateTimeFormat;
        const wrapIntl = function(orig, label) {{
            // A-49: Proxy the actual constructor.  A plain replacement added
            // own supportedLocalesOf and changed ownKeys/toString; a bound
            // static stand-in was also constructible.  Native static methods
            // remain inherited from orig through the Proxy's target.
            const build = function(args) {{
                const actual = args.slice();
                if (typeof actual[0] === 'undefined') actual[0] = fpLocale;
                return new (Function.prototype.bind.apply(orig, [null].concat(actual)))();
            }};
            const wrapped = new Proxy(orig, __stripProxyFromErrors({{
                apply: function(target, thisArg, args) {{ return build(args); }},
                construct: function(target, args, newTarget) {{ return build(args); }}
            }}));
            __proxyTargets.set(wrapped, orig);
            __proxyOfTarget.set(orig, wrapped);
            __redirectToString(wrapped, orig);
            return wrapped;
        }};
        Intl.NumberFormat = wrapIntl(origNFF, 'NumberFormat');
        Intl.DateTimeFormat = wrapIntl(origDTF, 'DateTimeFormat');
    }} catch(e) {{}}

    // 12e. Anti-detect (audit F-16): performance.now() timing entropy.
    // The native timer carries host hardware entropy (timer resolution +
    // the exact sub-microsecond offsets a machine's scheduler produces);
    // two profiles on the same host therefore produce correlated timings.
    // A per-profile deterministic sub-microsecond jitter decorrelates them
    // while keeping the values monotonic (required by the spec).
    try {{
        const perfSeedBase = ({fp.canvas_noise_seed} >>> 0) || 1;
        let perfCallCount = 0;
        let lastSpoofedNow = -1;
        // A-46: keep now() on Performance.prototype.  The old hand-written
        // own-instance function was constructible, exposed a prototype, and
        // moved a native prototype method onto navigator.performance.
        // Its independent +/- jitter could also make successive readings go
        // backwards despite the monotonicity claim above.
        __replaceWithProxy(Performance.prototype, 'now', {{
            apply: function(target, thisArg, args) {{
                const native = __nativeCache.reflectApply(target, thisArg, args);
                perfCallCount = (perfCallCount + 1) >>> 0;
                let s = (perfSeedBase ^ (perfCallCount * 2654435761)) >>> 0;
                s = (s * 1664525 + 1013904223) >>> 0;
                const jitter = (((s >>> 8) % 1000) / 1000 - 0.5) * 0.08;
                lastSpoofedNow = Math.max(native + jitter, lastSpoofedNow);
                return lastSpoofedNow;
            }}
        }});
    }} catch(e) {{}}

    // 16. ClientRects & Font Measurement Jitter (Sub-pixel noise)
    // A-94 (live-measured): textJitter/measureText were DOM-gated and hooked
    // only CanvasRenderingContext2D — worker OffscreenCanvas measured the
    // CLEAN width while main returned the jittered one. The text metric
    // core now runs in every realm on BOTH 2D prototypes; only the
    // ClientRects hooks (Element/DOMRect) stay DOM-only.
    if ({str(fp.client_rects_noise).lower()}) {{
        try {{
            // Hunt A-07: the jitter used to be re-derived from a CALL
            // COUNTER, so measuring the SAME string twice returned two
            // different widths (measured in a real Chrome: 8 measurements of
            // one string -> 8 distinct values; a real browser returns the
            // SAME width). A detector that measures a string twice and
            // compares — the standard BrowserLeaks-style probe — sees the
            // difference immediately.
            //
            // The offset is now derived from the TEXT itself: the same
            // string always measures the same (as on a real device) while
            // two different strings and two different profiles differ (the
            // farm-wide uniqueness the noise exists for).
            const rectSeedBase = ({fp.canvas_noise_seed} >>> 0) || 1;
            const textJitter = function(text) {{
                const str = String(text === undefined || text === null ? '' : text);
                let h = 2166136261 >>> 0;
                for (let i = 0; i < str.length; i++) {{
                    h ^= str.charCodeAt(i);
                    h = Math.imul(h, 16777619) >>> 0;
                }}
                let s = (rectSeedBase ^ h) >>> 0;
                s = (s * 1664525 + 1013904223) >>> 0;
                return (((s >>> 8) % 1000) / 1000 - 0.5) * 0.0002;
            }};
            // measureText hook — shared by classic and offscreen 2D contexts
            // in every realm (A-94). Native TextMetrics has NO own
            // properties (A-83): width adjusted on an intermediate layer.
            const __measureTextHook = {{
                apply: function(target, thisArg, args) {{
                    const metrics = __nativeCache.reflectApply(target, thisArg, args);
                    if (metrics && typeof metrics.width === 'number' && metrics.width > 0) {{
                        try {{
                            const adjustedWidth = metrics.width + textJitter(args[0]);
                            const layer = Object.create(Object.getPrototypeOf(metrics));
                            // A-145: register the layer so a direct
                            // TextMetrics.prototype getter call with our
                            // instance as receiver returns the value instead of
                            // Illegal invocation (plain Chrome answers).
                            try {{ __nativeLikeLayers.add(layer); }} catch(err) {{}}
                            const fields = ['width', 'actualBoundingBoxLeft', 'actualBoundingBoxRight',
                                'fontBoundingBoxAscent', 'fontBoundingBoxDescent',
                                'actualBoundingBoxAscent', 'actualBoundingBoxDescent'];
                            fields.forEach(function(f) {{
                                try {{
                                    Object.defineProperty(layer, f, {{
                                        get: function() {{ return f === 'width' ? adjustedWidth : metrics[f]; }},
                                        configurable: true, enumerable: true
                                    }});
                                    if (typeof TextMetrics !== 'undefined' && TextMetrics.prototype) {{
                                        __guardNativeProto(TextMetrics.prototype, f);
                                    }}
                                }} catch(err) {{}}
                            }});
                            return Object.create(layer);
                        }} catch(err) {{}}
                    }}
                    return metrics;
                }}
            }};
            if (typeof CanvasRenderingContext2D !== 'undefined') {{
                __replaceWithProxy(CanvasRenderingContext2D.prototype, 'measureText', __measureTextHook);
            }}
            if (typeof OffscreenCanvasRenderingContext2D !== 'undefined') {{
                __replaceWithProxy(OffscreenCanvasRenderingContext2D.prototype, 'measureText', __measureTextHook);
            }}
            // DOM-only below: ClientRects jitter needs Element/DOMRect.
            if (__hasDom) {{
            // A per-element offset keeps the rect jitter stable for the same
            // element (a real renderer only changes it when the layout
            // changes) while different elements differ.
            const rectOffsets = new WeakMap();
            let rectSeedCounter = 0;
            const nextRectJitter = function(element) {{
                let off = rectOffsets.get(element);
                if (!off) {{
                    rectSeedCounter = (rectSeedCounter + 1) >>> 0;
                    let s = (rectSeedBase ^ (rectSeedCounter * 2654435761)) >>> 0;
                    s = (s * 1664525 + 1013904223) >>> 0;
                    off = {{
                        x: (((s >>> 8) % 1000) / 1000 - 0.5) * 0.0001,
                        y: (((s >>> 16) % 1000) / 1000 - 0.5) * 0.0001
                    }};
                    rectOffsets.set(element, off);
                }}
                return off;
            }};
            // Class 2 fix: Proxies over the NATIVE geometry methods.
            __replaceWithProxy(Element.prototype, 'getBoundingClientRect', {{
                apply: function(target, thisArg, args) {{
                    const rect = __nativeCache.reflectApply(target, thisArg, args);
                    if (!rect || rect.width === 0 || rect.height === 0) return rect;
                    const off = nextRectJitter(thisArg);
                    // The WIDTH of a text element follows the same text-derived
                    // offset as the canvas measurement, so the canvas metric and
                    // the DOM metric stay consistent (a real browser reports the
                    // same width through both APIs).
                    const ownText = (thisArg.textContent || '').trim();
                    const widthAdj = ownText ? textJitter(ownText) : 0;
                    return new DOMRect(rect.x + off.x, rect.y + off.y, rect.width + widthAdj, rect.height);
                }}
            }});

            }}  // end DOM-only ClientRects (A-94)
        }} catch(e) {{}}
    }}

    // 17. Port Scan & Localhost Protection
    if ({str(fp.block_port_scanning).lower()}) {{
        if (__hasDom) {{
        try {{
            // Anti-detect (audit F-18): block EVERY loopback target from the
            // page except the local API port. The old shield whitelisted
            // ':8899' as a substring — and left the profile's own DevTools
            // endpoint (and any other local service) reachable, letting a
            // page confirm CDP automation via http://127.0.0.1:<port>/json.
            const allowPorts = {fetch_allow_ports_js};
            // A-62: ALL loopback-capable programmatic channels must honour
            // the same guard — fetch alone left WebSocket/EventSource/
            // sendBeacon able to reach 127.0.0.1:<cdp-port>/devtools and
            // confirm CDP automation in one line. The check is scheme-
            // agnostic (ws/wss too) and shared by every channel below.
            const loopback = /^[a-z][a-z0-9+.-]*:\\/\\/(127\\.0\\.0\\.1|localhost|\\[::1\\])(:\\d+)?/i;
            const __loopbackBlocked = function(url) {{
                const m = loopback.exec(String(url));
                if (!m) return false;
                const portMatch = /:(\\d+)(?:\\/|$)/.exec(m[0]);
                const isTls = /^https:/i.test(String(url)) || /^wss:/i.test(String(url));
                const port = portMatch ? parseInt(portMatch[1], 10) : (isTls ? 443 : 80);
                return allowPorts.indexOf(port) === -1;
            }};
            // Class 2 fix: a Proxy over the NATIVE fetch.
            __replaceWithProxy(window, 'fetch', {{
                apply: function(target, thisArg, args) {{
                    const input = args[0];
                    const target2 = (input && typeof input === 'object' && 'url' in input) ? String(input.url) : String(input);
                    if (__loopbackBlocked(target2)) {{
                        return Promise.reject(new TypeError('NetworkError when attempting to fetch resource.'));
                    }}
                    return __nativeCache.reflectApply(target, thisArg, args);
                }}
            }});
            // WebSocket: a blocked target throws the same SyntaxError a
            // malformed URL would, synchronously — no open/error asymmetry
            // a probe could time. Allowed loopback ports pass through.
            if (typeof WebSocket === 'function') {{
                __replaceWithProxy(window, 'WebSocket', {{
                    construct: function(target, args) {{
                        if (__loopbackBlocked(args[0])) {{
                            throw new SyntaxError("Failed to construct 'WebSocket': The URL is invalid.");
                        }}
                        return new target(args[0], args[1]);
                    }}
                }});
            }}
            if (typeof EventSource === 'function') {{
                __replaceWithProxy(window, 'EventSource', {{
                    construct: function(target, args) {{
                        if (__loopbackBlocked(args[0])) {{
                            throw new SyntaxError("Failed to construct 'EventSource': The URL is invalid.");
                        }}
                        return new target(args[0], args[1]);
                    }}
                }});
            }}
            // sendBeacon: silently refuse (return false) instead of sending.
            // A-62 fix (live A-14 regression): proxy on Navigator.prototype,
            // NEVER the navigator instance — an own property there is a
            // one-line detector read.
            const navProto = (typeof Navigator !== 'undefined' && Navigator.prototype
                && typeof Navigator.prototype.sendBeacon === 'function')
                ? Navigator.prototype : null;
            const beaconHost = navProto || navigator;
            if (beaconHost && typeof beaconHost.sendBeacon === 'function') {{
                __replaceWithProxy(beaconHost, 'sendBeacon', {{
                    apply: function(target, thisArg, args) {{
                        if (__loopbackBlocked(args[0])) return false;
                        return __nativeCache.reflectApply(target, thisArg, args);
                    }}
                }});
            }}
        }} catch(e) {{}}
        }}
    }}

    // 18. WebRTC Local IP Leak & Candidate Sanitizer
        if (__hasDom) {{
    try {{
        if (window.RTCPeerConnection) {{
            const sanitizeSdp = function(sdp) {{
                if (!sdp || typeof sdp !== 'string') return sdp;
                // A-64 fix (live-measured): a bare candidate string
                // (RTCIceCandidate init) has no `a=` prefix and no trailing
                // CRLF — normalise both shapes so the one sanitizer covers
                // full SDP blobs AND single candidates.
                const lines = sdp.split(/\\r\\n|\\n/);
                const kept = [];
                for (let i = 0; i < lines.length; i++) {{
                    const line = lines[i];
                    const isCand = /(^|a=)candidate:/.test(line);
                    const hasHost = /\\s(10\\.\\d+\\.\\d+\\.\\d+|192\\.168\\.\\d+\\.\\d+|172\\.(1[6-9]|2[0-9]|3[01])\\.\\d+\\.\\d+)(\\s|$)/.test(line)
                        || /\\s([a-f0-9]{{1,4}}:){{7}}[a-f0-9]{{1,4}}(\\s|$)/i.test(line);
                    if (isCand && hasHost) continue;  // host candidate: drop the line
                    kept.push(line);
                }}
                return kept.join('\\r\\n');
            }};

            // Class 2 fix: Proxies over the NATIVE RTC methods.
            __replaceWithProxy(RTCPeerConnection.prototype, 'createOffer', {{
                apply: function(target, thisArg, args) {{
                    return __nativeCache.reflectApply(target, thisArg, args).then(offer => {{
                        if (offer && offer.sdp) {{
                            offer.sdp = sanitizeSdp(offer.sdp);
                        }}
                        return offer;
                    }});
                }}
            }});

            // Trickle-ICE: candidates delivered via onicecandidate / addIceCandidate
            // bypass createOffer/setLocalDescription entirely — an answering peer
            // (and any trickling local candidate) would leak the host address.
            // createAnswer covers the answering side; the RTCIceCandidate hook
            // neutralises host candidates at construction.
            __replaceWithProxy(RTCPeerConnection.prototype, 'createAnswer', {{
                apply: function(target, thisArg, args) {{
                    return __nativeCache.reflectApply(target, thisArg, args).then(answer => {{
                        if (answer && answer.sdp) {{
                            answer.sdp = sanitizeSdp(answer.sdp);
                        }}
                        return answer;
                    }});
                }}
            }});

            if (window.RTCIceCandidate) {{
                const scrubbedCandidate = function(init) {{
                    if (init && typeof init.candidate === 'string') {{
                        const cleaned = sanitizeSdp(init.candidate + '\\r\\n');
                        // A-64: never construct-to-null (a Proxy construct
                        // trap returning null leaks a TypeError a native
                        // constructor never throws). A fully-host candidate
                        // degrades to a remote-looking srflx-shaped stub the
                        // SAME sanitizer would have produced for a relay —
                        // candidate string stays well-formed.
                        if (!cleaned) {{
                            return {{candidate: 'candidate:1 1 udp 2113939711 203.0.113.7 53421 typ srflx raddr 0.0.0.0 rport 0 generation 0 ufrag xxxx network-cost 999', sdpMid: '0', sdpMLineIndex: 0}};
                        }}
                        init = Object.assign({{}}, init, {{ candidate: cleaned.replace(/\\r\\n$/, '') }});
                    }}
                    return init;
                }};
                __replaceWithProxy(window, 'RTCIceCandidate', {{
                    construct: function(target, args) {{
                        const scrubbed = scrubbedCandidate(args[0]);
                        return new target(scrubbed === undefined ? args[0] : scrubbed);
                    }},
                    apply: function(target, thisArg, args) {{
                        const scrubbed = scrubbedCandidate(args[0]);
                        return new target(scrubbed === undefined ? args[0] : scrubbed);
                    }}
                }});
                // A-64 (trickle): candidates from onicecandidate/addEventListener
                // never pass through createOffer/setLocalDescription. Wrap the
                // event path: scrub candidate.candidate on the event object
                // before page handlers see it (native RTCPeerConnectionIceEvent
                // carries a read-only `candidate` accessor — shadow it with an
                // own data property on the event instance).
                __replaceWithProxy(RTCPeerConnection.prototype, 'addEventListener', {{
                    apply: function(target, thisArg, args) {{
                        if (args[0] === 'icecandidate' && typeof args[1] === 'function') {{
                            const origHandler = args[1];
                            args = [args[0], function(ev) {{
                                try {{
                                    const c = ev && ev.candidate;
                                    if (c && typeof c.candidate === 'string') {{
                                        const cleaned = sanitizeSdp(c.candidate + '\\r\\n');
                                        if (cleaned && cleaned !== c.candidate + '\\r\\n') {{
                                            Object.defineProperty(ev, 'candidate', {{
                                                value: new window.RTCIceCandidate({{candidate: cleaned.replace(/\\r\\n$/, ''), sdpMid: c.sdpMid, sdpMLineIndex: c.sdpMLineIndex}}),
                                                configurable: true
                                            }});
                                        }} else if (!cleaned) {{
                                            Object.defineProperty(ev, 'candidate', {{value: null, configurable: true}});
                                        }}
                                    }}
                                }} catch(e) {{}}
                                return origHandler.apply(this, arguments);
                            }}].concat(args.slice(2));
                        }}
                        return __nativeCache.reflectApply(target, thisArg, args);
                    }}
                }});
            }}

            __replaceWithProxy(RTCPeerConnection.prototype, 'setLocalDescription', {{
                apply: function(target, thisArg, args) {{
                    const desc = args[0];
                    if (desc && desc.sdp) {{
                        desc.sdp = sanitizeSdp(desc.sdp);
                    }}
                    return __nativeCache.reflectApply(target, thisArg, args);
                }}
            }});
        }}
    }} catch(e) {{}}
        }}

    // 19. Permissions & Notification coherence (A-63)
    // The shield spoofs geolocation and enumerates media devices, so the
    // permission answers must AGREE with those surfaces — the classic
    // fingerprint-suite check compares permissions.query() against
    // Notification.permission and the spoofed callbacks. The shield grants
    // what it actually fakes (geolocation) and reports notifications as
    // 'default' with Notification.permission mirroring it; everything else,
    // including microphone/camera, passes through to the native query.
    // A-125 (live, plain-Chrome control): microphone/camera used to be
    // answered 'granted' unconditionally while getUserMedia is NOT
    // intercepted — a page that checked the permission and then asked for a
    // stream saw 'granted' with a request that never settles (plain Chrome
    // on a fresh profile: 'prompt'). Passing through keeps query() and
    // enumerateDevices() (masked until the native grant) coherent.
    // A-91: navigator.permissions exists in Workers — the DOM gate made
    // worker query() report host 'prompt' while main said 'granted'.
    try {{
        const __permGeoConf = {geo_json};
        const __permStateFor = function(name) {{
            if (name === 'geolocation') return (__permGeoConf.latitude || __permGeoConf.longitude) ? 'granted' : null;
            // A-118 (live): PermissionState only allows granted/denied/prompt.
            // 'default' is Notification.permission's value, not a permission
            // query state — returning it was an impossible enum a detector
            // catches in one line (plain Chrome answered 'prompt').
            if (name === 'notifications') return 'prompt';
            return null;
        }};
        if (typeof Notification !== 'undefined' && typeof Notification.permission === 'string') {{
            try {{ Object.defineProperty(Notification, 'permission', {{value: 'default', configurable: true}}); }} catch(e) {{}}
        }}
        if (navigator.permissions && typeof navigator.permissions.query === 'function'
            && typeof PermissionStatus !== 'undefined') {{
            __replaceWithProxy(Permissions.prototype, 'query', {{
                apply: function(target, thisArg, args) {{
                    const desc = args[0];
                    const state = desc && typeof desc.name === 'string' ? __permStateFor(desc.name) : null;
                    if (state !== null) {{
                        const status = __makeNativeLike(PermissionStatus.prototype, {{
                            name: desc.name,
                            state: state
                        }}, {{
                            // A-119 (live, plain-Chrome control): reading
                            // `status.onchange` threw TypeError (Illegal
                            // invocation) — the EventHandler accessor rejects
                            // the synthetic receiver, while plain Chrome
                            // returns null. Shadow it with a null data
                            // property on the layer, exactly like A-98 did
                            // for NetworkInformation.onchange.
                            onchange: null
                        }});
                        // PermissionStatus is an EventTarget in Chrome: give
                        // the instance the native listener surface via the
                        // layer's prototype chain mixin where available.
                        try {{
                            if (typeof EventTarget !== 'undefined' && EventTarget.prototype
                                && typeof EventTarget.prototype.addEventListener === 'function'
                                && typeof status.addEventListener !== 'function') {{
                                Object.setPrototypeOf(status, PermissionStatus.prototype);
                            }}
                        }} catch(e) {{}}
                        return Promise.resolve(status);
                    }}
                    return __nativeCache.reflectApply(target, thisArg, args);
                }}
            }});
        }}
    }} catch(e) {{}}

    // 19b. Network Information coherence (A-98)
    // navigator.connection reported the HOST link (rtt/downlink) —
    // identical quantised values on every profile of a farm is a
    // clustering signal. Values are derived from the profile seed with
    // Chrome's quantisation (rtt in 25 ms steps, downlink in 0.05 Mbps
    // steps) and effectiveType coherent with them; the object is a
    // native-shaped layer over NetworkInformation.prototype (no own
    // properties, onchange surface inherited).
        if (__hasDom) {{
    try {{
        if (typeof NetworkInformation !== 'undefined' && navigator.connection) {{
            const __connSeed = ({fp.canvas_noise_seed} >>> 0) || 1;
            let __cs = (__connSeed ^ 0x9e3779b9) >>> 0;
            const __crand = function() {{
                __cs = (__cs * 1664525 + 1013904223) >>> 0;
                return (__cs >>> 8) / 16777216;
            }};
            const __rttMs = 25 * (1 + Math.floor(__crand() * 4));        // 25..100
            const __downMbps = Math.max(0.4, Math.round((0.5 + __crand() * 9.5) * 20) / 20);
            const __effType = __downMbps >= 5 ? '4g' : (__downMbps >= 1.5 ? '4g' : (__downMbps >= 0.7 ? '3g' : '2g'));
            const __connProto = NetworkInformation.prototype;
            const __connObj = __makeNativeLike(__connProto, {{
                effectiveType: __effType,
                rtt: __rttMs,
                downlink: __downMbps,
                saveData: false
                // A-130 (live, plain-Chrome control): a fabricated `type`
                // member lived on our layer (version-locked "unknown") while
                // Chrome 158's NetworkInformation.prototype has NO `type`
                // (plain: 'type' in conn === false). The layer now exposes
                // exactly the native member list.
            }}, {{ onchange: null }});
            // A-122: onchange is installed as an EventHandler ACCESSOR by
            // __makeNativeLike (the old manual null data property made a
            // later `conn.onchange = fn` create an own property and the
            // handler never fired on dispatch).
            const __connDesc = Object.getOwnPropertyDescriptor(Navigator.prototype, 'connection');
            if (__connDesc && __connDesc.get) {{
                const connGetter = new Proxy(__connDesc.get, __stripProxyFromErrors({{
                    apply: function(target, thisArg, args) {{
                        return __connObj;
                    }}
                }}));
                __proxyTargets.set(connGetter, __connDesc.get);
                __redirectToString(connGetter, __connDesc.get);
                Object.defineProperty(Navigator.prototype, 'connection', {{
                    get: connGetter, configurable: true,
                    enumerable: __connDesc.enumerable
                }});
            }}
        }}
    }} catch(e) {{}}
        }}

    // 19c. performance.memory coherence (A-99)
    // The native MemoryInfo is a per-performance singleton with live
    // heap values; leaving it alone reports the host heap growth profile
    // identically on every farm profile. Values are rescaled by a
    // seed-derived factor (growth stays live) on a stable singleton
    // layer over the native prototype.
        if (__hasDom) {{
    try {{
        const __nativeMemDesc = Object.getOwnPropertyDescriptor(Performance.prototype, 'memory');
        // A-99: the MemoryInfo constructor global does not exist in this
        // Chrome (measured 'undefined') although performance.memory does —
        // the layer prototype comes from the native object itself.
        if (__nativeMemDesc && __nativeMemDesc.get) {{
            const __memSeed = ({fp.canvas_noise_seed} >>> 0) || 1;
            const __memFactor = 0.55 + ((__memSeed >>> 4) % 90) / 100;
            const __memOffset = ((__memSeed >>> 11) % 40) * 262144;
            const __scaleMem = function(v) {{
                return Math.max(0, Math.round(v * __memFactor) + __memOffset);
            }};
            // A-134 (live, plain-Chrome control): plain Chrome returns a
            // FRESH MemoryInfo object on every `performance.memory` read (the
            // prototype is shared, the getters are native accessors on it).
            // The shield returned one cached singleton — `performance.memory
            // === performance.memory` was true where plain Chrome says false.
            // Build the value layer ONCE with native-proxied getters and
            // return a fresh instance over it per read (A-131 shape class).
            let __memNative = null;
            let __memLayer = null;
            const __memGetter = new Proxy(__nativeMemDesc.get, __stripProxyFromErrors({{
                apply: function(target, thisArg, args) {{
                    const native = __nativeCache.reflectApply(target, thisArg, args);
                    if (!native) return native;
                    __memNative = native;
                    if (!__memLayer) {{
                        const proto = Object.getPrototypeOf(native);
                        const layer = Object.create(proto);
                        // A-145: register the shared layer so a detector calling
                        // the native MemoryInfo field getters directly with our
                        // instance as receiver gets the scaled value instead of
                        // Illegal invocation.
                        try {{ __nativeLikeLayers.add(layer); }} catch(e) {{}}
                        ['usedJSHeapSize', 'totalJSHeapSize', 'jsHeapSizeLimit'].forEach(function(k) {{
                            try {{
                                const nativeFieldDesc = Object.getOwnPropertyDescriptor(proto, k);
                                const nativeFieldGet = nativeFieldDesc && nativeFieldDesc.get;
                                const valueFor = function() {{
                                    return __scaleMem(__memNative ? __memNative[k] : 0);
                                }};
                                let fieldGetter;
                                if (nativeFieldGet) {{
                                    fieldGetter = new Proxy(nativeFieldGet, __stripProxyFromErrors({{
                                        apply: function(target2, thisArg2, args2) {{
                                            if (!thisArg2 || Object.getPrototypeOf(thisArg2) !== layer) {{
                                                return __nativeCache.reflectApply(target2, thisArg2, args2);
                                            }}
                                            return valueFor();
                                        }}
                                    }}));
                                    __proxyTargets.set(fieldGetter, nativeFieldGet);
                                    __proxyOfTarget.set(nativeFieldGet, fieldGetter);
                                    __redirectToString(fieldGetter, nativeFieldGet);
                                }} else {{
                                    fieldGetter = makeNative(function() {{ return valueFor(); }}, 'get ' + k);
                                }}
                                Object.defineProperty(layer, k, {{
                                    get: fieldGetter,
                                    configurable: true, enumerable: true
                                }});
                                // A-145: patch the native hidden MemoryInfo
                                // prototype descriptor so a direct getter call
                                // on our instance routes to this layer.
                                __guardNativeProto(proto, k);
                            }} catch(e) {{}}
                        }});
                        __memLayer = layer;
                    }}
                    return Object.create(__memLayer);
                }}
            }}));
            __proxyTargets.set(__memGetter, __nativeMemDesc.get);
            __redirectToString(__memGetter, __nativeMemDesc.get);
            Object.defineProperty(Performance.prototype, 'memory', {{
                get: __memGetter, configurable: true,
                enumerable: __nativeMemDesc.enumerable
            }});
        }}
    }} catch(e) {{}}
        }}

    // 20. CSS system-color coherence (A-80)
    // System colours (ActiveText and friends) come from the HOST OS —
    // a claimed-Windows persona on a Linux Chrome reports the Linux
    // palette (pure-red ActiveText) and vice versa (rebrowser
    // platformMismatch, heydryft ActiveText signal). They cannot be
    // redefined from CSS, so the shield rewrites getComputedStyle
    // results: when a colour property's computed value exactly equals a
    // known host system value, the persona's corresponding value is
    // returned instead. Measured host (Windows): ActiveText/LinkText/
    // VisitedText rgb(0,102,204), Highlight rgb(0,120,215). Linux/macOS
    // personas: rgb(255,0,0) ActiveText family (Chrome's built-in
    // non-Windows palette), Highlight rgb(0,120,215)-family kept.
        if (__hasDom) {{
    try {{
        const __personaPlatform = {platform_json}.toLowerCase();
        const __isWinPersona = __personaPlatform.includes('win');
        const __sysColorMap = __isWinPersona ? {{
            'rgb(255, 0, 0)': 'rgb(0, 102, 204)'
        }} : {{
            'rgb(0, 102, 204)': 'rgb(255, 0, 0)'
        }};
        if (typeof window.getComputedStyle === 'function') {{
            const __origGCS = window.getComputedStyle;
            const __colorProps = ['color', 'backgroundColor', 'borderTopColor', 'borderRightColor',
                'borderBottomColor', 'borderLeftColor', 'outlineColor', 'textDecorationColor',
                'caretColor', 'columnRuleColor', 'fill', 'stroke'];
            // A-158 (live, plain-Chrome control): the A-80 get-only Proxy
            // broke the five CSSStyleDeclaration methods. A Web IDL method
            // called with the PROXY as receiver fails the internal-slot brand
            // check and throws TypeError: Illegal invocation, so
            // getPropertyValue/getPropertyPriority/item/setProperty/
            // removeProperty were dead on every shielded page (measured
            // `.tmp-gh/probe_a244.py`/`a246.py`: plain Chrome answers 480
            // properties; shielded threw for all five, and setProperty/
            // removeProperty must throw NoModificationAllowedError on a
            // computed declaration, not Illegal invocation). The methods live
            // on CSSStyleDeclaration.prototype and are shared with inline
            // styles, so proxy them once there and UNWRAP only our proxy
            // receivers through a WeakMap (proxy -> native declaration);
            // any other receiver keeps the native path unchanged.
            const __styleTargets = new WeakMap();
            // Map the dashed CSSOM name (getPropertyValue's argument) to the
            // camelCase names __colorProps already uses.
            const __colorPropOf = function(name) {{
                if (typeof name !== 'string' || name.indexOf('--') === 0) return '';
                const camel = name.replace(/-([a-z])/g, function(m, c) {{ return c.toUpperCase(); }});
                return __colorProps.indexOf(camel) !== -1 ? camel : '';
            }};
            const __mapStyleValue = function(name, value) {{
                if (typeof value === 'string' && __colorPropOf(name) && __sysColorMap[value]) {{
                    return __sysColorMap[value];
                }}
                return value;
            }};
            // A-154 (live, plain-Chrome control): the old hook REPLACED
            // getComputedStyle with a plain function — own keys
            // length,name,prototype, length 2, toString = the JS source — while
            // plain Chrome reports the native function (keys length,name,
            // length 1, [native code]). That is the A-46/A-50 shape tell and a
            // one-line tamper detection. Proxy the NATIVE function instead:
            // shape, name, length and placement stay native; only the returned
            // CSSStyleDeclaration's host-palette colour values are rewritten.
            __replaceWithProxy(window, 'getComputedStyle', {{
                apply: function(target, thisArg, args) {{
                    const style = __nativeCache.reflectApply(target, thisArg, args);
                    if (!style) return style;
                    try {{
                        const proxy = new Proxy(style, {{
                            get: function(t, prop) {{
                                const v = Reflect.get(t, prop, t);
                                if (typeof prop === 'string' && __colorProps.indexOf(prop) !== -1
                                    && typeof v === 'string' && __sysColorMap[v]) {{
                                    return __sysColorMap[v];
                                }}
                                return v;
                            }}
                        }});
                        __styleTargets.set(proxy, style);
                        return proxy;
                    }} catch(e) {{
                        return style;
                    }}
                }}
            }});
            // A-158: proxy the five prototype methods once. getPropertyValue
            // must return the SAME mapped colour as `.color` (A-80 coherence);
            // the other four just need the native receiver. Their native
            // shape (function length/name, [native code]) is preserved by
            // __replaceWithProxy, and native argument validation / errors
            // still run against the real declaration.
            if (typeof CSSStyleDeclaration !== 'undefined' && CSSStyleDeclaration.prototype) {{
                const __styleProto = CSSStyleDeclaration.prototype;
                const __unwrapStyle = function(receiver) {{
                    try {{
                        if (receiver && typeof receiver === 'object') {{
                            const nativeDecl = __styleTargets.get(receiver);
                            if (nativeDecl) return nativeDecl;
                        }}
                    }} catch(e) {{}}
                    return receiver;
                }};
                const __methodMap = {{ getPropertyValue: true }};
                ['getPropertyValue', 'getPropertyPriority', 'item', 'setProperty', 'removeProperty'].forEach(function(name) {{
                    __replaceWithProxy(__styleProto, name, {{
                        apply: function(target, thisArg, args) {{
                            const decl = __unwrapStyle(thisArg);
                            const out = __nativeCache.reflectApply(target, decl, args);
                            if (__methodMap[name] && args.length && typeof out === 'string') {{
                                return __mapStyleValue(String(args[0]), out);
                            }}
                            return out;
                        }}
                    }});
                }});
            }}
        }}
    }} catch(e) {{}}
        }}

    // 21. Blob native line endings follow the persona OS (A-81)
    // endings:'native' normalises line breaks to the HOST platform
    // (measured: LF -> CRLF on Windows) — a Linux/macOS persona hosted on
    // Windows leaked CRLF via blob.size (the Camoufox/DataDome class).
    // For non-Windows personas the constructor is wrapped: native parts
    // are normalised to LF before delegating to the real Blob. Windows
    // personas keep the fully native path (the host may itself be Linux,
    // where the native conversion already went the wrong way… in that
    // case parts are normalised to CRLF instead).
        if (__hasDom) {{
    try {{
        const __personaIsWin = {platform_json}.toLowerCase().includes('win');
        const __nativeEol = __personaIsWin ? '\\r\\n' : '\\n';
        const __toPersonaEol = function(s) {{
            if (typeof s !== 'string') return s;
            const flat = s.replace(/\\r\\n/g, '\\n').replace(/\\r/g, '\\n');
            return __nativeEol === '\\n' ? flat : flat.replace(/\\n/g, '\\r\\n');
        }};
        // Proxy over the NATIVE constructor: instanceof/prototype stay
        // native-shaped (a hand-written wrapper broke
        // Object.getPrototypeOf(b).constructor === Blob in live probe).
        const __blobProxy = new Proxy(window.Blob, __stripProxyFromErrors({{
            construct: function(target, args, newTarget) {{
                try {{
                    const opts = args[1];
                    if (opts && opts.endings === 'native' && Array.isArray(args[0])) {{
                        const mapped = args[0].map(function(p) {{
                            return typeof p === 'string' ? __toPersonaEol(p) : p;
                        }});
                        const ropts = Object.assign({{}}, opts, {{endings: 'transparent'}});
                        args = [mapped, ropts];
                    }}
                }} catch(e) {{}}
                return __nativeCache.reflectConstruct(target, args, newTarget);
            }}
        }}));
        try {{ Object.defineProperty(window, 'Blob', {{value: __blobProxy, writable: true, configurable: true, enumerable: true}}); }} catch(e) {{}}
    }} catch(e) {{}}
        }}

}})();
}}
}})();
"""
    with open(ext_dir / "stealth.js", "w", encoding="utf-8") as f:
        f.write(stealth_js.strip() + "\n")

    with open(ext_dir / "manifest.json", "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)

    return str(ext_dir.resolve())
