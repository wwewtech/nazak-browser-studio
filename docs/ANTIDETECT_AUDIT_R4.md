# Anti-Detect Audit — Round 4 (2026-12-11)

Scope: fresh GitHub research (rebrowser detector wave Oct 2026, agent-traffic-analytics 0.6.5, Patchright, Camoufox, crawlforge) cross-checked against the live Nazak code, plus a codebase audit of remaining surfaces. Items below are only what was CONFIRMED in code or measured live.

## Checked clean (do not re-open without a new measurement)

| Surface | Result |
|---|---|
| `--disable-popup-blocking` / `--disable-ipc-flooding-protection` / `ThirdPartyStoragePartitioning` / `MediaRouter` / `--enable-automation` / `--headless` | Absent from the launcher argument list (pinned by `test_a73_launch_switches_carry_no_automation_tells`) |
| `documentInterception` (Fetch-fulfilled main documents) | Injector never fulfils documents; shield goes through `addScriptToEvaluateOnNewDocument` + evaluate |
| `sourceURL` stamping | No `sourceURL` emitted by the raw injector or shield; error stacks from trap paths contain no trap frames (live probe: Illegal-invocation stacks are clean, `prepareStackTrace` returns native `CallSite[]`) |
| `permissions.query` receiver behaviour | Probe false alarm: promisified WebIDL method — a bad receiver yields a rejected promise, exactly like stock Chrome |
| Battery identity/events | Singleton BatteryManager on a native-like layer; native EventTarget surface inherited (A-37) |
| Pointer `pressure` (zero-pressure-press rule) | rebrowser_playwright sends `force: 0.5` on pressed buttons — Playwright-class, not caught by the rule |
| Referrer honesty | No CDP `Page.navigate` with a fabricated referer anywhere in production paths |

## Measured this round

- Stack hygiene probe (shielded page): `navigator.userAgent`, `Screen.width`, `Intl…resolvedOptions`, `navigator.plugins.item` illegal-invocation stacks contain no injected-source frames; custom `prepareStackTrace` keeps the native CallSite[] type.
- Stock Chrome 158 brands shape (feeds A-71): `Chromium 158 → Not.A/Brand "24" → Google Chrome`, grease full version `24.0.0.0`.

## Backlog (known, deliberately not changed this round)

1. **WebGL extension-list coherence.** `getSupportedExtensions()`/`getContextAttributes` pass host values through while renderer identity is spoofed. A detector combining extension list + parameter table + renderer string can see an impossible GPU. Proper fix needs per-GPU-class extension tables — a data project, not a patch.
2. **Host-OS leaks beyond UA/platform** (CSS system colours such as `ActiveText`, native line endings in Blob/Selection). No JS-level fix exists; a Windows persona on a non-Windows host leaks the host OS here. Camoufox fixed the line-ending half in its engine (merged 2026-11-25) — we cannot without a fork.
3. **Attach latency under load.** A-72 parallelised the independent registrations; the remaining serial path (Page.enable → burst → binding → evaluate → release) is still ~5 round-trips. Acceptable today; revisit if timing probes tighten.
4. **Live detector run.** No run against the public rebrowser bot-detector page was performed in this cycle; claims rest on raw-CDP probes + contract tests. A periodic external run remains the strongest gate we do not yet have wired.
5. **A-120 (measured 2026-12-24, open).** Every object built by `__makeNativeLike` (NetworkInformation, PermissionStatus, BatteryManager, InputDeviceInfo, NavigatorUAData) sits on an INTERMEDIATE prototype layer, so `Object.getPrototypeOf(obj) === NativeInterface.prototype` is **false** while plain Chrome answers **true** (the chain shows the interface name twice: `["PermissionStatus","PermissionStatus","EventTarget","Object"]`). `obj instanceof NativeInterface` still holds, and `toString()`/getters are native-shaped, so this is a subtler tell than A-26 — but a detector that compares the immediate prototype identity (or walks the chain and expects one occurrence) can see it. The layer is what keeps the native prototypes untouched (A-26/A-50 design); removing it needs per-interface proxy objects (e.g. `Object.create(Native.prototype)` plus an accessor override on the already-faked instance, or a Proxy over a real native instance where one is constructible). Left open deliberately: the same-layer shape is pinned by A-26/A-28/A-63/A-98/A-109 contract tests and changing it is an architecture round, not a patch. The A-130 differential (immediate layer own-property list vs native prototype) confirms the same consequence: an `audioinput`'s `deviceId/groupId/kind/label/toJSON` appear on the layer while native `InputDeviceInfo.prototype` only lists `constructor,getCapabilities` — those members are genuinely native on `MediaDeviceInfo.prototype`, so this is the layer-depth artefact, not invented members (contrast A-129/A-130 where the member was fabricated). Re-run `.tmp-gh/probe_a130.py` (shielded and `PLAIN=1`) for the full table.
6. **A-134 (FIXED 2026-12-25, A-134/A-135/A-136/A-137) — identity semantics of repeated reads.** Plain Chrome 158 returns a FRESH object on each read of `navigator.userAgentData` and `performance.memory`, and a FRESH array from `speechSynthesis.getVoices()` (the array differs, the voice objects are the same). The shield returned cached singletons; the getter helper now accepts a per-read factory, uaData/memory instances are built fresh over a shared layer per read, `getVoices()` returns `voiceObjects.slice()`, `navigator.languages` is frozen (A-135), and `userAgentData.brands` is a fresh frozen array per read (A-136). `getHighEntropyValues()` now always includes the low-entropy members and returns keys in the native alphabetical order (A-137). The original measurement scripts remain in `.tmp-gh/` (`probe_a133.py`, `probe_a133b.py`, `probe_a133c.py`); the full identity table is `probe_a134_shield.py` (`PLAIN=1` for the control).
