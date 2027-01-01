# Changelog

All notable changes to Nazak Browser Studio are documented here. For the full feature set see [README.md](README.md), the [REST API reference](docs/API_REFERENCE.md) and the [CLI reference](docs/CLI_REFERENCE.md).

## Unreleased — A-112…A-158

Suite: **1211 passed, 6 deselected** (1217 collected).

- **A-158 (P1) — the A-80 CSS style Proxy broke every CSSStyleDeclaration method.** The get-only Proxy returned by `getComputedStyle` failed the Web IDL internal-slot brand check, so `getPropertyValue`, `getPropertyPriority`, `item`, `setProperty` and `removeProperty` all threw `TypeError: Illegal invocation` on every shielded page (plain Chrome: 480 properties readable; computed `setProperty`/`removeProperty` throw `NoModificationAllowedError`, not `Illegal invocation`). Measured on Chrome 159 (`.tmp-gh/probe_a244.py` plain, `a246.py` shielded, `a249.py` Windows+Linux personas). The five `CSSStyleDeclaration.prototype` methods are now proxied with `__replaceWithProxy`; a WeakMap (`__styleTargets`) maps the returned Proxy to the native declaration and the `apply` trap unwraps only our receivers (any other receiver keeps the native path and its native TypeError). `getPropertyValue` returns the same mapped colour as the named property (`__mapStyleValue`); `setProperty`/`removeProperty` keep `NoModificationAllowedError` on computed styles, `item()`/iteration work, and inline styles stay mutable through the same prototype methods. Shape stays native (keys `length,name`, native lengths 1/1/1/2/1, `[native code]`, non-constructible). Live suite pins all five methods, inline mutation and the method shapes.
- **A-157 (P2) — `matchMedia('(prefers-reduced-motion: no-preference)')` was forced false.** The A-58 hook answered the profile's no-preference default with a blanket `forced = false` for EVERY `prefers-reduced-motion` query. Plain Chrome 159 reports `reduce` false, `no-preference` **true** and the bare boolean `(prefers-reduced-motion)` false (it means `: reduce`). The old branch made the `no-preference` query report false while CSS `@media (prefers-reduced-motion: no-preference)` matched — an impossible JS/CSS pair on every page that asks. The branch now derives the answer (`q.includes('no-preference')`); the live suite pins all five JS answers and the matching CSS queries. (Found while measuring A-156.)
- **A-156 (P2) — CSS media queries followed the HOST theme while JS `matchMedia` reported the profile default.** The attack surface: CSS `@media (prefers-color-scheme: dark)` and `@media (prefers-reduced-motion: reduce)` are evaluated by the ENGINE from the host OS and cannot be hooked from JS, while the A-58 hook forces light / no-preference for the profile. On a dark or motion-reduced host (this audit machine is dark) a shielded page saw CSS dark + JS light at once — an impossible pair a one-line coherence probe reads (and a detector-side scheme check). `_apply_session` now sends `Emulation.setEmulatedMedia` with `prefers-color-scheme: light` and `prefers-reduced-motion: no-preference` alongside the other emulation overrides, so the engine itself answers the profile defaults and both worlds agree. Verified raw-CDP (no Playwright at all): before — CSS dark=true/JS dark=false; after — CSS dark=false/JS dark=false and CSS light=true/JS light=true. Live suite pins both the JS answers and the CSS `@media` matches. This also makes the scheme deterministic for the A-155 palette rewrite.
- **A-154 (P2) — `window.getComputedStyle` was a plain replacement, not native-shaped.** The A-80 CSS system-colour hook replaced `getComputedStyle` with a hand-written JS function: own keys `length,name,prototype`, `length` 2 (`(el, pseudo)`), `toString()` returning the JS source, constructible. Plain Chrome 159 reports the native function (`length,name`, `length` 1, `[native code]`, non-constructible) — the same A-46/A-50 shape class already fixed for other APIs, and a one-line tamper check (`.tmp-gh/probe_a217.py`). The hook now Proxies the NATIVE function via `__replaceWithProxy` (`apply` trap only), so shape, name, length and placement stay native; the returned `CSSStyleDeclaration` is still wrapped to rewrite host system colours.
- **A-153 (P2) — the per-launch window position could land in the taskbar.** `_random_window_position` bounded the X/Y position by the FULL screen height/width instead of the profile's AVAILABLE work area, so on every screen preset a launched window could extend into the taskbar strip: `screenY + outerHeight > screen.availHeight` with 40 px of slack (1920x1080, 1366x768, 1440x900, …), about 30% of launches — the live geometry probe intermittently reported `off-bottom`. The bound now uses the same `avail_w`/`avail_h` values the shield reports for `screen.availWidth`/`availHeight`, so the real window stays inside the available work area as a normal Chrome window does. Verified 0/4000 simulated launches overflow and 8 consecutive live-suite runs green.
- **A-152 (verified clean, live) — cross-origin iframe (OOPIF) coverage.** The guide claimed OOPIF coverage but no test pinned it (the same gap A-151 found for SharedWorker). Probe `.tmp-gh/probe_a211.py`/`a212.py`: a cross-origin iframe (second loopback port, so Chrome gives it its own OOPIF target) reports the profile's `hardwareConcurrency`, `deviceMemory`, `language`, timezone, full `userAgent`, `userAgentData.platform` and Window-only members — both at PARSE time (inline head script captures `navigator.*` before any read) and live, identical to the main frame. The live suite now dynamically inserts a cross-origin iframe and pins both captured and live values; no shield change was needed. (`navigator.userAgent` in OOPIFs comes from the launch `--user-agent` flag, like shared/service workers.)
- **A-151 (P1) — SharedWorker / ServiceWorker scopes could run BEFORE the shield landed.** The docs claimed Worker/ServiceWorker coverage, but only a dedicated Worker was pinned. Adding SharedWorker and ServiceWorker probes to the live suite exposed a real release race: with Playwright connected over CDP (the synchronizer/uploader path), a SharedWorker's top-level script captured the HOST `hardwareConcurrency`/`deviceMemory`/`language` (measured 4/4 with the old code, 0/4 after the fix). Root cause: the injector's worker path ran the A-55 Runtime context burst (`Runtime.enable` + `Runtime.disable`) before its `Runtime.evaluate`, while Playwright's own `Target.setAutoAttach(waitForDebuggerOnStart:true)` handling keeps only `type === "worker"` — for `shared_worker` it calls `session.detach()`, which sends `Runtime.runIfWaitingForDebugger` and releases the paused worker immediately. The burst lost the race; a worker session never carries a binding (its context IDs are never consulted), so the burst was pure overhead there. `_apply_worker_session` now sends `Runtime.evaluate` as the FIRST command (no `Runtime.enable`/`disable` on worker sessions at all — stricter for A-39/A-55 too), then releases the paused worker. Live pins cover SharedWorker and ServiceWorker profiles values, UA, and the A-150 Window-only member absence; A-93's zero-settle contract now pins the burst-free worker path.
- **A-150 (P2) — the shield fabricated Window-only navigator members in Workers.** Plain Chrome 159's `WorkerNavigator` mixes in only `NavigatorID`/`NavigatorLanguage`/`NavigatorOnLine`/`NavigatorUA`/`NavigatorConcurrentHardware`/`NavigatorDeviceMemory` — not `NavigatorAutomationInformation` (`webdriver`) and not the Window-only `vendor`/`maxTouchPoints` (both declared `[Exposed=Window]` in Blink's `navigator_id.idl`). A worker answers `'vendor' in navigator === false`, `navigator.webdriver === undefined`, `navigator.maxTouchPoints === undefined`, and `WorkerNavigator.prototype` owns none of them. Our `__defineNav` patched BOTH navigator prototypes unconditionally, so the worker realm gained all three; because no native getter existed there, the `makeNative` fallback installed a CONSTRUCTIBLE plain-JS getter with its own `prototype` — the A-46/A-50 shape class plus an impossible member list (a one-line `Object.getOwnPropertyNames(WorkerNavigator.prototype)` tell). `__defineNav` now skips any member absent from the native prototype chain (`if (!(name in proto)) return;`), so the worker keeps only what Chrome really exposes and every patched getter still Proxies a real native accessor. Live worker probe pins the presence map and getter shapes; the main realm (`webdriver`/`vendor`/`maxTouchPoints` present, native-shaped) is unchanged.
- **A-149 (P2) — legacy plugin/mime platform objects: pass native collections through.** Plain Chrome 159 and Playwright Chromium 156 ALREADY expose the exact 5-plugin / 2-mime legacy platform objects under the product launch flags (headed and headless): the hardcoded PDF list with `PluginArray`/`Plugin`/`MimeTypeArray`/`MimeType` prototypes. Our synthetic `Object.create(layer)` model could not reproduce Blink's exotic internal methods: `delete` of a supported index/name returned `true` and removed it (plain: `false`, stays; strict throws `Failed to delete an indexed property …`); `Object.defineProperty` on a supported key silently succeeded (plain throws `Failed to set an indexed/named property …`); `Reflect.deleteProperty` returned `true` (plain `false`); `propertyIsEnumerable('0')` returned `true` (plain `false` while still enumerable); and `Plugin.item()/namedItem()` returned the same MimeType object (plain constructs a FRESH wrapper per access). The shield now verifies the host's native collections (counts, names, mime types, `enabledPlugin` links) and, when they match, leaves them untouched; a host without the inline PDF viewer keeps the synthetic fallback (now also guarded for an empty native receiver). Measured matrices match plain Chrome case-for-case: `.tmp-gh/a149c_{plain,shield}.json` (23/23), `a151` (25/25), `a152` (21/21); the live suite pins the exotic delete/defineProperty/propertyIsEnumerable results and fresh-MimeType identity.
- **A-148 (P2) — `userAgentData`'s methods are enumerable.** Plain Chrome's `NavigatorUAData.prototype` descriptors for `getHighEntropyValues`/`toJSON` are `enumerable: true`, so `for (const k in navigator.userAgentData)` lists all five members. Our layer installed them `enumerable: false`, so for-in yielded only `brands`/`mobile`/`platform`. Fixed.
- **A-147 (P2) — plugin/mime entry descriptors: non-writable, named entries hidden.** Plain Chrome (live, Chrome 159): `PluginArray`/`Plugin`/`MimeTypeArray` entries are `writable: false` (a strict write throws `TypeError`), and only INDEXED entries are enumerable — named entries (`PDF Viewer`, `application/pdf`) report `enumerable: false`, so `Object.keys()` and `JSON.stringify()` list only numeric indices. The shield made every entry enumerable+writable (10 keys instead of 5; strict writes succeeded). `installValue` now takes the enumerability flag and always installs `writable: false`.
- **A-146 (P2) — plugin collection methods keep native argument validation.** `PluginArray`/`Plugin`/`MimeTypeArray` `item()`/`namedItem()` are Web IDL methods with a required argument: plain Chrome throws `TypeError: 1 argument required, but only 0 present.` for a no-arg call and `item(-1)` returns `null` (unsigned long conversion). The shield returned `collection[0]` for a no-arg call and clamped `-1` to `0`. The traps now run the native method on a REAL receiver first (native validation) and then answer from the synthetic collection with a proper unsigned index.
- **A-145 (P2) — direct native-prototype accessor calls answer our instances.** A detector can call the native interface prototype accessor/method with the spoofed instance as receiver (`Object.getOwnPropertyDescriptor(NavigatorUAData.prototype, 'brands').get.call(navigator.userAgentData)`). Plain Chrome answers the value; our slot-less synthetic instance made the untouched native accessor throw `Illegal invocation`. The shield now registers every native-like layer and wraps the DECLARING native prototype's accessors/methods in guarded Proxies: our layer receivers route to the layer's own getters, foreign receivers keep the native path (still throwing the native TypeError — real host objects unaffected). Covers `NavigatorUAData`, `NetworkInformation`, `BatteryManager`, `MediaDeviceInfo`/`InputDeviceInfo`, `SpeechSynthesisVoice`, `GeolocationCoordinates`/`GeolocationPosition`, `GPUAdapterInfo`, `PermissionStatus`, the plugin/mime collections, `TextMetrics`, and `performance.memory`'s `MemoryInfo` prototype.

- **A-140 (P2) — only the sync `userAgentData.brands` array is frozen.** Live probe on plain Chrome 159: the sync getter's `brands` is frozen (`push` throws), but the `brands` arrays returned by `getHighEntropyValues()` and `toJSON()` are fresh yet NOT frozen (`push` succeeds on both). Our A-136 fix froze all three, which was itself a tell. Now only the sync getter's array is frozen.
- **A-139 (P2) — fabricated `fullVersion` hint in `getHighEntropyValues()`.** `fullVersion` is not a UA-CH hint: plain Chrome ignores `getHighEntropyValues(['fullVersion'])` and returns only the low-entropy members, and the all-hints list has no `fullVersion` key. The shield's hint table carried a fabricated `fullVersion` (and returned it for that request). Removed — the table now matches the real hint set: architecture, bitness, model, platformVersion, uaFullVersion, fullVersionList, wow64, formFactors.

- **A-138 (P1) — GREASE brand list is derived from the major version, not random.** Chromium derives the GREASE brand name, its version AND the brand order deterministically from the major (`GetGreasedUserAgentBrandVersion` / `ShuffleBrandList` in `components/embedder_support/user_agent_utils.cc`). Live-measured: Chrome 158 reports `Chromium/158, Not.A/Brand/24, Google Chrome/158`; Chrome 159 reports `Google Chrome/159, Not/A)Brand/8, Chromium/159`. The generator picked the grease brand and version at random, and the CDP builder hardcoded the 158 shape — so on the real Chrome 159 binary the shield emitted a brand list and order no Chrome produces, and a profile's stale grease entry could be spliced into a different major's order. Now both the profile generator and the CDP/JS surfaces use the major-derived stock list; a known runtime major is authoritative, and the profile's brands are used only when no version could be read.

- **A-137 (P1) — `getHighEntropyValues()` includes the low-entropy members in native key order.** Plain Chrome 158 always returns `brands`/`mobile`/`platform` plus the requested hints, with keys in a fixed alphabetical order (`architecture,bitness,brands,formFactors,fullVersionList,mobile,model,platform,platformVersion,uaFullVersion,wow64`) — not the request order. The shield returned ONLY the requested hints: a caller reading `values.brands` after `getHighEntropyValues(['architecture'])` got `undefined` (and `[]` returned `{}`). Now the low-entropy set is always present and the keys are alphabetical.
- **A-136 (P2) — `userAgentData.brands` is a fresh frozen array per read.** Plain Chrome returns a fresh, frozen `brands` array of fresh element objects on every read (`isFrozen` true, `push` throws, `b1 === b2` false, `b1[0] === b2[0]` false); `getHighEntropyValues().brands` and `toJSON().brands` are fresh too. The shield shared one mutable array (pushing into it changed the next read). Now built per read and frozen.

- **A-134 (P2) — identity semantics of repeated reads.** Plain Chrome 158 returns a FRESH object per read for `navigator.userAgentData` and `performance.memory`, and a FRESH array from `speechSynthesis.getVoices()` (same voice objects; mutating one copy never affects the next read). The shield returned cached singletons for all three. The getter helper now accepts a per-read factory; `userAgentData` builds a new instance over a shared layer per read (instances tracked in a WeakSet so the native-proxy guard still throws for foreign receivers), `performance.memory` returns a fresh instance over a shared layer whose field getters now PROXY the native accessors (the old plain-JS getters were the A-131 shape class), and `getVoices()` returns `voiceObjects.slice()`.
- **A-135 (P2) — `navigator.languages` is a frozen array.** Plain Chrome freezes it (`Object.isFrozen` true, `push` throws TypeError); the shield's was mutable and a page could push into it, changing the next read (measured 2 → 3). Now frozen.

- **A-133 (P2) — `adapter.info` is a prototype getter and is stable per adapter.** Plain Chrome's `GPUAdapter` has no own properties (`info` is a getter on `GPUAdapter.prototype`) and `a.info === a.info` is true, false across two adapters. The shield defined `info` as an OWN property on every adapter (the A-14 tell) and built a fresh info object on every read. The hook now lives on `GPUAdapter.prototype` and caches the layer per adapter in a WeakMap (`a.info === a.info` true, `a.info === b.info` false). Measured remaining identity differences (registered for follow-up): `navigator.userAgentData` and `performance.memory` are fresh objects per read in plain Chrome and `getVoices()` returns a fresh array (same voice objects); the shield returns cached singletons.

- **A-132 (P2) — geolocation timestamp is frozen per position.** A native `GeolocationPosition`'s `timestamp` is ONE value fixed when the position is created; the shield's `timestamp: function() { return Date.now(); }` returned a new value on every read (measured: three reads over ~1 s differed by 1011 ms — a page that compares `p.timestamp` before/after sees a position that mutates). Frozen at construction; a fresh timestamp per position is preserved (A-63).

- **A-131 (P2) — native accessor targets and prototype-chain lookup.** The EventHandler accessors added by A-122/A-123 were plain `makeNative()` functions: they still carried own `prototype`, were constructible and showed ownKeys `length,name,prototype`, while a native accessor has only `length,name` and throws on construct (the A-50 class of tell). They now Proxy the native accessor pair. The values lookup in `__makeNativeLike` also missed native accessors declared one prototype level up — `InputDeviceInfo`'s `label`/`kind`/`deviceId`/`groupId` live on `MediaDeviceInfo.prototype` — so they fell through to the same plain fallback; the lookup now walks the prototype chain. A full scan of every shield object for non-native accessor/method shapes now returns 0 (plain Chrome baseline 0).

- **A-130 (P2) — no fabricated `NetworkInformation.type`.** A prototype-layer differential against native `NetworkInformation.prototype` showed the shield's `navigator.connection` carried a `type: 'unknown'` member that Chrome 158 does not have (`'type' in conn` is false in plain Chrome; measured). Every other spoofed interface matched the native member list exactly. `type` is removed; `effectiveType`/`rtt`/`downlink`/`saveData` unchanged.

- **A-129 (P2) — GPUAdapterInfo has no `toJSON`, pulls its missing native getters.** Plain Chrome 158's `GPUAdapterInfo` has NO `toJSON` (`toJSON` undefined, `JSON.stringify(info)` is `{}`). A-89 had added a plain-JS `toJSON` — stringify then leaked four fields and the function's non-native `toString` was a giveaway (measured PLAINJS vs native). It is removed. Its other prototype getters (`isFallbackAdapter`, `subgroupMaxSize`, `subgroupMinSize`) threw TypeError (Illegal invocation) on our layer while plain Chrome returns `false` / `32` / `8`; the layer now carries those values. Supersedes A-89's toJSON half.

- **A-128 (P2) — geolocation `toJSON` matches native.** `GeolocationPosition`/`GeolocationCoordinates` carry a native `toJSON()`; on the shield's synthetic layer receiver it threw TypeError (Illegal invocation) and `JSON.stringify(position)` died with it. The native methods are now proxied for our instances (WeakMap metadata), serialising in IDL field order: `latitude, longitude, altitude, accuracy, altitudeAccuracy, heading, speed` and `{coords, timestamp}`.

- **A-127 (P2) — device capabilities and `toJSON` match native.** `InputDeviceInfo.getCapabilities()` threw TypeError (Illegal invocation) on the shield's synthetic receiver (plain Chrome returns `{}` before a grant and a full capability dictionary after one), and `MediaDeviceInfo.toJSON()` serialised to an empty object instead of the four native fields. Both native methods are now proxied for our instances (per-instance metadata in a WeakMap), with capabilities returned in the plain-Chrome shape before/after the native grant.

- **A-125 (P1) — media permissions and device labels are coherent.** `permissions.query()` answered microphone/camera `granted` while `getUserMedia` is not intercepted, and `enumerateDevices()` exposed the profile labels — a fresh plain Chrome answers `prompt` and masks label/deviceId/groupId until the permission is granted (measured before/after a CDP grant). Mic/camera now pass through to the native query, and device fields are masked until the native `enumerateDevices()` shows a label/deviceId, then the profile values appear.
- **A-126 (P2) — audiooutput is a MediaDeviceInfo.** Only input devices are `InputDeviceInfo` (`getCapabilities`); plain Chrome returns a plain `MediaDeviceInfo` for audiooutput. The shield built `InputDeviceInfo` for every kind.

- **A-124 (P2) — `utterance.voice` accepts the profile's voices.** Assigning a spoofed `SpeechSynthesisVoice` to `utterance.voice` threw TypeError — the native setter validates the internal voice slot and a synthetic layer has none (plain Chrome accepts it, `u.voice === voice` true). Our voices are now tracked in a set and the assignment is kept in a WeakMap while real voices (if any) still go through the native setter.

- **A-123 (P2) — BatteryManager EventHandler attributes.** Its four EventHandler attributes (`onchargingchange`, `onchargingtimechange`, `ondischargingtimechange`, `onlevelchange`) threw TypeError on both read and write while plain Chrome reads null and fires an assigned handler on dispatch; they now use A-122's EventHandler accessor branch.

- **A-122 (P2) — EventHandler attributes stay accessors.** After A-121, assigning `conn.onchange = fn` created an OWN property on the layer instead of using an EventHandler accessor, and the handler never fired on `dispatchEvent` (plain Chrome: no own props, handler invoked). `__makeNativeLike` now turns an EventHandler attribute passed as null into a get/set accessor that bridges to `addEventListener`/`removeEventListener`.

- **A-121 (P1) — EventTarget methods work on shield objects.** The objects built by `__makeNativeLike` that are EventTargets in Chrome (NetworkInformation, PermissionStatus, BatteryManager) had no EventTarget internal slots — `addEventListener` / `removeEventListener` / `dispatchEvent` threw TypeError while plain Chrome answered normally, and a `change` event a detector dispatches could never fire. `__makeNativeLike` now constructs such an instance from a real `EventTarget` and swaps its prototype to the value layer (internal slots kept, values on the layer, zero own properties, `instanceof`/`toString` correct).

- **A-119 (P2) — `PermissionStatus.onchange` no longer throws.** Reading `onchange` on the shield-made PermissionStatus threw TypeError (Illegal invocation) — the EventHandler accessor rejects the synthetic receiver — while plain Chrome returns null. Shadowed with a null data property on the layer (same class of fix as A-98 for `NetworkInformation.onchange`).

- **A-118 (P2) — notification permission state is a valid enum.** `permissions.query({name: 'notifications'}).state` returned `'default'` — not a valid PermissionState (only `granted`/`denied`/`prompt`; `'default'` is `Notification.permission`'s value). Live plain-Chrome control answered `'prompt'`; the shield now does too, while `Notification.permission` keeps the legally-correct `'default'`.

- **A-117 (P1, root fix) — the real window is the viewport.** A-112…A-115 had been papering over one root split: JS inner/outer/screenX were spoofed by a formula while the layout viewport stayed the host window's, so the CSS world (media queries, `100vw`, `clientWidth`, hit-testing) never saw the JS numbers. Live probe: JS `matchMedia(min-width)` true up to 1300 while CSS `@media` was true up to 1500. No JS hook can reach CSS media evaluation, so the per-surface hooks are removed and the launcher now sizes the **real** window to 86% of the profile's available area (`window_geometry.py`, shared Python formula), keeping it inside the spoofed screen. Live verification after the fix: `cssJsGaps: []`, `innerWidth == documentElement.clientWidth == 100vw == visualViewport` = 1308, `matchMedia(min-width: N)` true / `N+1` false, hit-test outside the viewport → null. `navigator.userAgent`-level surfaces unchanged; screen size/avail/colour depth/DPR stay spoofed.
- **A-112…A-115 (superseded by A-117).** The JS hooks for width/height media queries, `Element.clientWidth/Height`, hit-testing and document geometry were removed; their contract tests now pin the new native invariant.
- **A-116 (P2) — `resolution` media features follow the spoofed DPR.** The matchMedia hook only knew `*device-pixel-ratio`; the equivalent `resolution`/`min-resolution`/`max-resolution` features (dppx/dpi/dpcm) answered the HOST density (live: spoofed-DPR-1 profile on a 2x host reported `(min-resolution: 2dppx)` true). All three units are now evaluated against the profile DPR.

## v1.15.7 — Post-Release Audit Rounds A-94…A-111 (2026-12-23)

Suite: **1172 passed, 6 deselected** (1178 collected). A-94…A-111 collect the post-v1.15.6 work: five live defects fixed (A-94 measureText jitter on both 2D prototypes in every realm, A-98 Connection values seed-derived, A-99 performance.memory scaled stable singleton, A-100 Client-Hints grease fullVersion unified across surfaces, A-109 default voice matching the persona language) plus verified-clean probes across the worker-realm parity matrix, the external-detector persona matrix and a December upstream sweep (no new detector classes found). A-95…A-97 and A-101…A-108, A-110, A-111 are pinned verifications.

- **A-111 (verified clean) — `document.fonts` native.** Live matrix + plain control identical: status `loaded`, size 0, `check()` true even for a bogus family (stock spec behaviour). The shield's `queryLocalFonts` hook does not disturb FontFaceSet; pinned.

- **A-110 (verified clean) — macOS/Linux client hints coherent.** Live probes on both personas: platform/platformVersion/architecture match the persona OS (macOS `15.0.0`, Linux kernel `6.8.0`), brands agree between JS and CDP surfaces. Pinned.

- **A-109 (P2) — default voice matches the persona language.** The default was `chosen[0]` after a seeded shuffle (live probe: a ja-JP persona got an en-IN default). The default is now a voice in the profile's primary language, with base-language then first-entry fallbacks — as on a real machine whose OS language matches its default voice.

- **A-108 (verified clean) — Intl formats coherent across realms.** Live matrix probe: default-locale currency/date/number formats and resolved timeZone are byte-identical between main and Worker (CDP locale/timezone overrides plus the shield's unspecified-locale hooks). Pinned.

- **A-107 (verified clean) — matchMedia/keyboard coherent.** Live matrix probe: scheme/motion/pointer/hover answers match the persona, `navigator.keyboard` native in main and absent in workers as on stock Chrome. Pinned.

- **A-106 (verified clean) — mediaCapabilities/devicePosture/orientation native.** Live matrix probe: decodingInfo present, posture `continuous`, orientation `landscape-primary` on desktop, screen without own properties. None are hooked; pinned.

- **A-105 (verified clean) — Gamepad surface native.** Main returns the stock 8-slot array (all null without hardware); `getGamepads` is absent in Worker realms in both plain and shielded Chrome. The shield never hooks Gamepad; pinned.

- **A-104 (verified clean) — visibility/locks/credentials native.** Live matrix probe: `visibilityState`/`hasFocus` report real document state, `navigator.locks` matches main/worker, credentials/ink/pdfViewerEnabled are main-realm native. None are hooked; pinned.

- **A-103 (verified clean) — `window.chrome` surface is stock.** Live matrix probe: keys are exactly `loadTimes`/`csi`/`app`, `chrome.runtime` absent as in stock Chrome, `navigator.vendor` coherent main/worker. The shield never touches `window.chrome`; pinned.

- **A-102 (verified, intentionally native) — storage estimate.** Live probe: quota is Chrome's stock 10 GiB fresh-profile default with usage tracking the real origin storage, identical in main and Worker. A fabricated quota would diverge from observable storage behaviour, so the native surface is kept and pinned.

- **A-101 (verified clean) — clipboard surface is native in both realms.** Worker-parity matrix + plain control: `navigator.clipboard` is absent in Worker realms on stock Chrome (`none` in both plain and shielded) and fully native (`Clipboard` prototype, no own props) in main. The shield rightly never touches it; pinned by contract.

- **A-100 (P1) — grease fullVersion padded identically on both surfaces.** Live probe: the JS surface emitted the grease full version verbatim (`"8"`) while the CDP surface zero-padded (`"8.0.0.0"`) — the two Client-Hints surfaces disagreed on the same profile. The shield generator now pads with the same rule as the CDP builder.

- **A-99 (P2) — `performance.memory` is a scaled stable singleton.** Heap values reported the raw host profile through a fresh object per read. They are now rescaled by a seed-derived factor on one stable native-shaped layer (growth stays live; the `MemoryInfo` constructor global is absent in this Chrome, so the prototype comes from the native object — live-diagnosed).

- **A-98 (P2) — `navigator.connection` values are seed-derived.** The object reported the host link (identical quantised rtt/downlink on every farm profile). Values now derive from the profile seed with Chrome's quantisation and a coherent `effectiveType`; the native-shaped layer shadows the prototype `onchange` accessor whose getter threw Illegal invocation on a synthetic receiver (live-diagnosed during development).

- **A-97 (verified clean) — voices load asynchronously like native.** Live probe: first `getVoices()` answers `[]`, `voiceschanged` fires asynchronously on the real `speechSynthesis`, later reads return the same profile-pool objects (zero own props, `SpeechSynthesisVoice` in chain). The A-34 emulation is correct; pinned by contract.

- **A-96 (verified clean) — WebRTC stats carry no local addresses.** Live probe: local candidates arrive mDNS-masked (`.local`) and `getStats()` local-candidate `address` fields are empty under the profile's forced `--force-webrtc-ip-handling-policy`, so no host IP leaves through stats either. The policy flag is pinned by contract.

- **A-95 (verified) — audio section correctly DOM-gated.** Live globals probe: `AudioContext`/`OfflineAudioContext`/`AudioBuffer`/`AnalyserNode` are absent in Worker realms on stock Chrome, so section 12 rightly stays DOM-gated. This closes the systematic worker-parity audit (A-85…A-95): every section is now either realm-correct by construction or correctly gated, with the boundary pinned by contract tests in both directions.

- **A-94 (P1) — `measureText` jitter applies on OffscreenCanvas too.** The hook lived only on `CanvasRenderingContext2D` behind the DOM gate, so a Worker's OffscreenCanvas returned the clean native width while main returned the jittered one (live-parity matrix: 76.484375 vs 76.4843686). One shared hook now covers both 2D prototypes in every realm; ClientRects stays DOM-only.

## v1.15.6 — Anti-Detect Hardening Implementation A-55…A-93 (2026-12-11)

Suite: **1154 passed, 6 deselected** (1160 collected). This release lands the fixes the v1.15.5 audit scoped, plus the findings from three further live audit rounds (external-detector runs on three personas, a worker-realm parity matrix, and a fresh GitHub sweep). Each item below is implemented with regression tests and, where a browser surface is involved, a real-Chrome raw-CDP probe (no Playwright in the measuring harness). The public rebrowser bot-detector runs fully green (no red/yellow findings) on Windows, macOS and Linux personas.

- **A-55 (P0) — Runtime exposure closed across the whole transport.** The raw injector no longer leaves `Runtime` enabled: `Runtime.addBinding` is installed after a bounded enable→disable context burst and the domain stays OFF for every session (live-measured on Chrome 158: `bindingCalled` is delivered with Runtime disabled, and re-`addBinding` after navigation — without enable — restores delivery). Post-navigation re-injection refreshes the context map, so gestures are not rejected as `unknown-context`. Production Playwright imports (synchronizer, warmup, provisioner, uploaders, CLI) moved to the patched `rebrowser_playwright==1.64.102` in its default `addBinding` mode; `pyproject.toml`, `requirements.txt` and `NazakBrowserStudio.spec` collect the patched driver so the packaged exe cannot silently ship the stock one.
- **A-58 (P1) — `matchMedia` returns genuine `MediaQueryList` objects.** The native function always runs first; only the instance's `matches` is shadowed when the profile must answer differently (light scheme, no reduced-motion, profile DPR with min/max/exact semantics). Prototype, `media`, listeners and dispatch stay native; compound queries keep native semantics.
- **A-56 (P1) — physical screen/DPR owned by Chrome.** `Emulation.setDeviceMetricsOverride` with `width=0, height=0` sets only `screenWidth/screenHeight` + `deviceScaleFactor` (live-verified: viewport untouched). The shield keeps `avail*`, colour depth and the derived window geometry CDP does not cover.
- **A-57 (P1) — browser-level locale.** `Emulation.setLocaleOverride` with the profile's primary language; Intl's default locale becomes Chrome-owned (live-verified), while the shield's explicit-locale hooks remain for unspecified-locale calls.
- **A-59 (P2) — synchronizer cursor paths.** Replicated clicks now start from the worker's last cursor position, follow a quadratic-Bezier path with distance-derived steps and ease-in-out timing, and land exactly on target (replacing five fixed linear steps from `(0,0)`).
- **A-60 (P1) — no trusted input into hidden documents.** Before dispatch the worker page must report `visibilityState === 'visible'` and `document.hasFocus()`; skips are counted on the session. Focus emulation is deliberately not used.
- **A-61 (P2) — guard state leaves the global Symbol registry.** The synchronizer client uses an ordinary `Symbol` plus an own-symbol scan for prior state; `Symbol.keyFor` can no longer recover the token.
- **A-62 (P1) — loopback guard covers every programmatic channel.** The F-18 port-scan shield used to hook only `fetch`; `WebSocket`, `EventSource` and `navigator.sendBeacon` could still reach `127.0.0.1:<cdp-port>/devtools` and confirm CDP automation. All four channels now share one scheme-agnostic guard.
- **A-63 (P1) — native-shaped geolocation/fonts + permission coherence.** `getCurrentPosition`/`watchPosition` return fresh `GeolocationPosition` instances (native-shaped layer, per-call timestamps, increasing watch ids) instead of one shared plain-object literal; `queryLocalFonts` rebuilds fresh `FontData` instances per call. `permissions.query()` and `Notification.permission` now agree with the spoofed geolocation/media surfaces instead of reporting host state.
- **A-64 (P1) — WebRTC trickle candidates scrubbed.** Candidates arriving via `icecandidate` listeners (which bypass createOffer/setLocalDescription) are sanitized before page handlers see them; a fully-host candidate degrades to a documentation-range relay-shaped stub instead of a construct-to-null TypeError.
- **A-65 (P1) — synchronizer input + warmup consent are trusted.** The `input` replication branch now goes through the A-60 visibility gate and `page.keyboard.type` (real InputEvents) instead of a direct DOM value assignment; warmup's cookie-consent click uses a curved mouse move + trusted click on the located centre instead of `el.click()`, and inter-step pauses are jittered.
- **A-67 (P2) — fractional pointer coordinates.** Synchronizer Bezier intermediate points stay fractional (AgentCake whole-pixel rule at DPR≥2); only the landing point is exact.
- **A-68 (P1) — uploader clicks travel.** YouTube and Instagram uploaders route locator clicks through a curved cursor move + trusted mouse click (`human_click_locator`, bounding-box centre, per-page cursor continuity) instead of teleporting `locator.click()`; inter-step pauses are jittered.
- **A-69 (P1) — AnalyserNode carries the audio noise.** `getFloatTimeDomainData`/`getByteTimeDomainData` receive the same phased noise pass as `getChannelData`, so analyser-vs-buffer diffs cannot cancel it.
- **A-70 (P1) — plugin enumeration + visualViewport coherence.** Plugin/MimeType entries are enumerable+writable like the native collections (Object.keys no longer empty); `visualViewport` is a native-shaped layer following the spoofed inner size with a rescaled `scale` instead of leaking the real viewport.
- **A-71 (P1) — Client Hints grease matches stock Chrome.** Live-measured: Chrome 158 reports brands ordered Chromium → `Not.A/Brand` "24" → Google Chrome (grease full version "24.0.0.0"), not the old hardcoded `Not(A:Brand` "99" pinned last on every profile. The CDP metadata builder now synthesises that stock shape and honours a profile-authored grease entry verbatim, so the CDP and JS surfaces agree by construction.
- **A-93 (verified clean) — no Runtime serialisation leak in Workers.** Fresh December issues (CamouBrowser/camouwolf#58, hermes-agent#164923) confirm `Runtime.enable` visibility via `Error.prepareStackTrace` on page *and* workers remains the top public signal. Measured live in a Worker: prepareStackTrace invocations 0 across repeated rounds, `name` getter read exactly once (stock signature). (A-151 later removed the worker burst entirely: the worker path now sends its shield evaluate first with no Runtime domain at all.)
- **A-92 (verified) — DOM-only sections correctly stay gated.** Expanded worker-parity matrix (fonts/voices added): `queryLocalFonts` and `speechSynthesis` do not exist in Worker realms on stock Chrome either (plain-Chrome control: `no-api` in both realms), so their sections rightly remain DOM-gated. The guard boundary is now pinned by contract in both directions (A-91/A-92).
- **A-91 (P1) — Battery/WebGL/Permissions spoofing applies in Workers.** A worker-parity matrix probe (14 surfaces read in main and in a Worker) found three more DOM-gated sections leaking host values in the worker realm: `permissions.query` reported host `prompt` (main: granted), WebGL UNMASKED reported the host GPU, and `getBattery` was unreachable. All three sections now run in every realm; the matrix is clean except the battery row, which a plain-Chrome control showed is platform behaviour on this host (native `getBattery` throws in main too), not a shield defect.
- **A-90 (P1) — WebGPU spoofing applies in Workers.** The WebGPU section was DOM-gated, so a Worker's `adapter.info` reported the host architecture with a throwing `toJSON()` while main reported the profile's. The section now runs in every realm (`navigator.gpu` exists in worker secure contexts); live-verified identical vendor/architecture main vs worker.
- **A-89 (P2) — WebGPU adapter info serialises like native.** `GPUAdapterInfo.toJSON()` threw on our synthetic layer (the `__makeNativeLike` helper silently ignored its third argument). The helper now installs extra properties verbatim; vendor/architecture/device/description derive from the profile GPU preset (live-verified for NVIDIA and Intel presets).
- **A-88 (P2) — media-device fallback ids are not farm constants.** Legacy profiles without stored device ids fell back to literal `dev_0`/`grp_0`; fallbacks are now seed-derived hashes, stable per profile.
- **A-87 (verified clean) — bitmap/dataURL paths consistent.** Measured live: `transferToImageBitmap` in a Worker yields exactly the main-realm pixel sum, and repeated `toDataURL()` on one canvas is byte-stable. Pinned by contract so the single-application design (A-04/A-22) cannot regress silently.
- **A-86 (P1) — `convertToBlob` hooked in every realm.** The OffscreenCanvas encoding hook sat inside the DOM-only block, so worker PNGs encoded the clean pixels while main-world PNGs were noised (live: 9942 B vs 4406 B for identical content). The hook now lives in the shared core; main and worker PNG bytes are byte-identical.
- **A-85 (P1) — canvas noise applies in Workers too.** The whole canvas section was DOM-gated, and unguarded `CanvasRenderingContext2D`/`HTMLCanvasElement` references threw in a Worker realm — so worker OffscreenCanvas reads came back clean while main-world reads were noised (live-measured against a plain-Chrome control: identical content hashed differently main vs worker). The shared noise core now runs in every realm behind typeof guards; only the HTMLCanvasElement copy paths stay DOM-only. Live-verified: main and worker sums now match exactly.
- **A-83 (P2) — `measureText` returns a native-shaped TextMetrics.** The jitter hook used to bolt an own `width` data property onto the instance; native TextMetrics carry no own properties. The adjusted width now lives on an intermediate prototype layer (live-verified: zero own props, `TextMetrics` constructor in chain, stable across reads).
- **A-81 (P1) — Blob native line endings follow the persona OS.** `new Blob(parts, {endings:'native'})` normalises to the HOST platform (measured: LF→CRLF on Windows), leaking the host through blob bytes for non-Windows personas. The shield wraps the Blob constructor (native Proxy + `Reflect.construct` with the trap newTarget), normalising native parts to the persona EOL and delegating as transparent. Live-verified per persona (Linux/macOS → LF-only bytes, Windows → CRLF).
- **A-80 (P1) — CSS system colours follow the persona OS.** A detector-matrix run (Windows/macOS/Linux personas against the public rebrowser detector) showed every persona reporting the host's system palette (Windows hotlight `ActiveText`). `getComputedStyle` results are now rewritten to the persona palette when they exactly match a known host system value (Linux/macOS personas report the non-Windows palette). The full persona matrix is green with no red/yellow findings.
- **A-79 (P1) — WebGL extension lists follow the profile's GPU class.** `getSupportedExtensions()` used to pass host values through while the renderer identity was spoofed — claiming e.g. an RTX-class GPU on an integrated-class extension list. The lists are measured from stock Chrome 158 and varied by class (desktop texture compression S3TC/BPTC/RGTC only where desktop GPUs have it; Apple/Linux tables without it); `getExtension` refuses unoffered names with null, and each call returns a fresh array.
- **A-78 (P1) — proxy traps carry plain names (external detector).** A live run of the public rebrowser bot-detector (shielded profile vs plain Chrome) flagged `nativeTampering` on `Permissions.query`: ordinary computed-property traps appear in successful call stacks as `newHandler.<computed> [as apply]`, where the catch-path sanitiser cannot help. Every trap now receives a plain function name via `defineProperty`, after which the detector reports no tampering and no automation frames. The same external run is now reproducible locally (`.tmp-gh/live_detector_run.py` harness pattern).
- **A-75 (P2) — proxy-auth handling never blocks the injector pump.** `Fetch.authRequired` now runs as a tracked task (like `bindingCalled`) instead of an inline await in the CDP read loop, so a slow auth round-trip cannot stall binding/attach event processing.
- **A-76 (P2) — dead `--time-zone-for-testing` flag removed.** Proven inert on branded Chrome (the real spoof is `Emulation.setTimezoneOverride`); a testing-flag in argv was pure risk.
- **A-77 (P1) — Windows `platformVersion` matches stock Chrome.** Live-measured: stock Chrome reports `"19.0.0"` on Windows; generator/model/CDP-builder defaults now emit that instead of the never-emitted `"10.0.0"`.
- **A-72 (P2) — attach is no longer a frozen-page timing signal.** With `waitForDebuggerOnStart` the target waits paused for the injector; the independent emulation overrides and document-script registration are now fired concurrently (gather), leaving only Page.enable and the Runtime burst ordered — less frozen time for a timing probe to measure.

## v1.15.5 — External Anti-Detect Research & Hardening Roadmap (2026-11-24)

**Documentation/release-engineering release. No production anti-detect implementation is changed in this version.** A-55…A-61 below are confirmed source-level findings or measured external techniques selected for implementation — not completed fixes. Their acceptance criteria and implementation boundaries are recorded in the new [external audit report](docs/ANTIDETECT_AUDIT_A55_A61.md); each subsequent fix must land separately with regression tests and a real-Chrome control.

Release gate: **1121 passed, 6 deselected** (1127 collected); Ruff lint/format clean on 185 source/test files; MyPy clean on 81 package files; targeted synchronizer/API tests **31 passed**.

- **A-55 (P0) — Runtime exposure crosses the entire automation transport.** The raw injector leaves Runtime enabled for synchronizer-bound pages, while synchronizer, warmup, provisioning and uploaders attach through stock Playwright, whose driver enables Runtime independently. The planned fix covers the patched Python driver, dependency manifests, PyInstaller collection, raw-binding lifetime, navigation context restoration and a raw-WebSocket detector gate. A test that attaches stock Playwright to the measured page is explicitly rejected as self-contaminating.
- **A-56/A-57 (P1) — prefer browser-owned fingerprint state over JavaScript hooks.** Screen dimensions and DPR can use `Emulation.setDeviceMetricsOverride` with zero layout viewport dimensions; locale can use `Emulation.setLocaleOverride`. Geometry, workers and Intl behaviour must be measured before removing the corresponding shield hooks.
- **A-58 (P1) — `matchMedia` currently returns plain object literals.** Those objects are not real `MediaQueryList` instances, have incorrect event/prototype semantics and mishandle min/max or compound DPR queries. The planned hook starts with the native object and changes only the profile-dependent result.
- **A-59/A-60 (P2/P1) — synchronizer behaviour needs cursor continuity and real visibility.** Replicated clicks currently take five fixed linear steps from `(0,0)`; this is distinct from the uploader's actual cubic-Bezier implementation. Trusted input must also not be dispatched into hidden documents, and focus emulation is not an acceptable workaround.
- **A-61 (P2) — synchronizer guard tokens must leave the global Symbol registry.** `Symbol.for(randomToken)` is recoverable through `Symbol.keyFor`; an ordinary Symbol plus state migration preserves the A-45 lifecycle without that registry entry.

The audit also closed several tempting non-findings: the popup/history/storage launch-switch detectors are unreachable with our arguments; CSP bypass and main-document fulfilment are absent; native-tampering, platform, worker and headed-browser invariants agree by source inspection. Lower-quality “stealth” bundles that replace `Math.random`, install arrow getters or disable WebRTC were rejected as additional detection surfaces.

Documentation corrections: the anti-detect guide now covers A-01…A-54 plus the open A-55…A-61 roadmap, no longer attributes the uploader's Bezier motorics to the synchronizer, and links the API description to the actual implementation boundary. The stale A-01…A-43 footer is gone.

## v1.15.4 — Anti-Detect Shield Audit (A-44…A-54, Empirical) (2026-11-21)

Suite: **1121 passed, 6 deselected** (1127 collected; 0 `xfail`). Real-Chrome probes now cover error-stack state, synchronizer listener disposal/restoration and session-colliding context IDs, native function shapes, secure-origin Client Hints, Plugin/MimeType installation, Intl/audio accessors, transactional FontFaceSet filtering and monotonic timing, and `NavigatorUAData` own-property fidelity.

- **A-54 — `navigator.userAgentData` leaked its synthetic values as OWN properties.** A real `NavigatorUAData` instance carries no own properties at all — `brands`, `mobile`, `platform`, `getHighEntropyValues` and `toJSON` are Web IDL accessors/functions on the prototype. A detector reading `Object.getOwnPropertyNames(navigator.userAgentData)` saw the patch in one line. The values now live on an intermediate prototype layer (`uaDataLayer = Object.create(NavigatorUAData.prototype)`) between the instance and the native interface prototype: the instance itself has zero own properties, the native prototype stays in the chain, and the accessors keep their native shape (Proxy over the native getter where one exists). The `platform`/`brands`/`mobile` apply traps no longer invoke the native getter with the synthetic receiver (that threw "Illegal invocation"); a legitimate call returns the profile value and a bad receiver falls through to the native getter and throws the native TypeError, exactly like a real Web IDL accessor. `getHighEntropyValues`/`toJSON` are installed on the layer too, so the hint filter runs and the instance keeps zero own properties. The empty-hint call returns `{}` (the native contract) instead of the host's low-entropy set.

- **A-44 — traps mutated the page's global error state.** Every successful Proxy trap raised `Error.stackTraceLimit` by eight and never restored it; a real-Chrome run started at 906 instead of 10 and each getter added eight more. The deeper capture is now scoped with `try/finally`, including the throwing path. Custom `Error.prepareStackTrace` keeps its native `CallSite[]` result (trap frames are filtered) instead of being coerced to a string. The native and shielded probes now agree byte-for-byte on the ordinary error stack, both return a four-frame CallSite array without trap frames, and the limit remains 10 throughout.
- **A-44 — worker injection nested `Function.prototype.toString` proxies.** The worker exemption skipped the idempotency guard, so a second source evaluation added another `Object.apply` frame. Every realm now participates in the guard, and the toString proxy redirects its own stringification to the pristine native; repeated worker application no longer nests proxies.
- **A-45 — the synchronizer's fixed `window.__nse_c` guard was enumerable by reflection.** It is gone. Idempotency state lives under a per-session Symbol on the already-installed binding; it adds no new window global, supports listener disposal/reinstall, and survives the binding-hiding wrapper because its state is transferred to the replacement function.
- **A-47 — the real synchronizer transport was broken in three independent ways.** `set_event_sink()` only affected future launches, so enabling sync after launch installed no binding. Random binding names could begin with a digit and then fail as `window.<name>` JavaScript identifiers; they are now accessed with a JSON-quoted property key. Finally, auto-attach plus explicit attach exposed the same page on two CDP sessions and delivered one gesture twice; one session per target now owns the binding. The injector keeps the active client source and restores it after navigation. The live test now proves one delivery per real DOM click, no delivery after dispose, one after reinstall, and one in the newly navigated document.

- **A-46 — native-looking Client Hints and timer functions were constructible.** Real Chrome measured `getHighEntropyValues`/`toJSON`/`performance.now` with own keys `length,name` and `new fn()` throwing, while the hand-built versions exposed `prototype` and constructed successfully. They are now Proxies over the native functions. Client Hints uses the real UAData receiver for native argument/receiver validation, and an empty hint list returns `{}` instead of every field. `performance.now` remains on `Performance.prototype`, no longer leaks the accidental `PerformancePrototype` global, and clamps jitter to keep 1000 measured successive readings monotonic.
- **A-48 — the entire Plugin/MimeType shield silently failed.** In strict mode `fake.name = …` hit `Plugin.prototype`'s getter-only accessor and threw; the empty catch left the host objects in place. The old live assertion accepted that fallback because it only checked the host's native counts. The replacement installs native-backed intermediate layers, native-method/getter Proxies, five Plugin entries and two unique top-level MIME objects. Live identity assertions now prove the intermediate layer is installed and indexed/named lookups agree.
- **A-49 — Intl and audio reflection did not match the native constructors/accessors.** `Intl.NumberFormat` and `Intl.DateTimeFormat` now use native constructor Proxies with separate call/construct traps; static `supportedLocalesOf` remains the native method rather than a constructible bound stand-in. Audio getters use their native accessor targets and patch the descriptor's real owner (`BaseAudioContext.prototype` for `sampleRate`/`baseLatency` in current Chrome), not a shadowing own property on every subclass.
- **A-50 — native-like objects still had plain-JS getters.** Battery, speech voices and GPU info had no own value properties, but their prototype getters were constructible and exposed `prototype`. The shared native-like builder and GPU `adapter.info` now wrap the corresponding native getters. Live checks cover the getter functions themselves, not merely `String(fn)` and the containing object's prototype.

- **A-51 — font aliases and FontFaceSet filtering could both be absent despite a successful-looking probe.** At `document_start`, `document.head` and `document.documentElement` could both be null. `appendChild` threw after families were marked aliased, so retries produced no rules and set the installed flag without installing anything. Insertion now waits for a real style host, marks families only after a successful append, and schedules a retry for late CDP injection after `DOMContentLoaded`/`fonts.ready`. Filtering moved to native Proxy targets on `FontFaceSet.prototype`: `forEach`, `entries`, `values`, `keys` and `size` keep their native names/shape and `document.fonts` has no own replacement methods. A guaranteed missing test font now forces the live path, proving zero visible aliases and agreement across size/callbacks/all three iterators. The branded `[NAZAK-DBG]` console marker was removed.

- **A-52 — CDP execution context IDs were incorrectly treated as globally unique.** Real Chrome used `executionContextId=1` simultaneously for extension service workers (no `auxData`, non-default) and the page main world (`isDefault=true`). A global `dict[int, …]` let a worker overwrite the page context, so real synchronizer clicks were rejected as `isolated-world` (`accepted=0`, `rejected=1`). Context storage and clearing are now scoped by `(sessionId, executionContextId)`. The unit regression reproduces colliding worker/page IDs; the real-Chrome synchronizer lifecycle passes again.

- **A-53 — filtered FontFaceSet methods returned Array iterators and leaked aliases through iteration.** `entries()/values()/keys()` eagerly materialized an Array, changing the native `[object FontFaceSet Iterator]` into `[object Array Iterator]`. Filtering now wraps the real iterator and skips aliases lazily in a stable Proxy `next()`. `@@iterator` returns the filtered Proxy (otherwise `Array.from` used the raw iterator), and `FontFaceSet.prototype[Symbol.iterator]` preserves the native identity invariant `Symbol.iterator === values` by pointing to the same filtered Proxy. Live checks cover native tag/prototype/next shape, wrong-receiver TypeError, stable identity, `Array.from`, direct `for…of document.fonts`, and zero aliases on every path.

Remaining measured work: only fallback `makeNative()` branches without a corresponding native function remain in the generated helper; the active navigator fallback did not execute in the current Chrome audit. V8 also names a Proxy-created eval frame `Proxy.eval` instead of `toString.eval`; this known limitation is not hidden with a misleading string replacement.

## v1.15.3 — Anti-Detect Shield Audit (Empirical, Real Chrome) (2026-10-21)

The first audit of the anti-detect layer that was measured instead of read: the
generated shield was injected into a REAL Chrome through the product's own
launch path (CDP injector), and every API the shield touches was read back.
Three sections were installed but **broken at runtime** — a broken hook is
worse than no hook: the site sees a sabotaged API and a detector sees the same.

Suite: **1109 passed, 6 deselected** (1115 collected; 0 `xfail`). `ruff check`, `ruff format
--check` and `mypy nazak` clean; the generated stealth.js passes `node --check` for
windows/mac/linux profiles (now a test contract); CI green on all 12 jobs.

### Shield sections that threw at runtime

- **Every `Intl.DateTimeFormat().resolvedOptions()` call crashed (A-01).** The timezone
  constant was declared with `const` inside section 6's `try`-block and used by the
  Intl hook in section 12d — an out-of-scope reference, so the installed hook threw
  `ReferenceError: targetTimezone is not defined` on every call. Measured: 4 of 33 probed
  APIs threw. The constants now live in the shared IIFE scope, and the hook is installed
  exactly once.
- **`Intl.NumberFormat.supportedLocalesOf` was "not a function" (A-02).** Replacing the
  Intl constructors with a plain function dropped their static side, so any site calling
  `supportedLocalesOf` (a common i18n feature probe) got a hard `TypeError` — and the
  missing static method is a blatant "tampered Intl" signal. The wrapper now re-attaches
  the static side; the later A-49 fix replaces the hand-built constructor with a Proxy over the native constructor so reflection stays native.
- **The profile's voice pool was never installed (A-03).** `SpeechSynthesisVoice.prototype.name`
  is a getter-only accessor, so the `Object.assign` that built the voice objects threw and
  aborted the whole section: the page kept the HOST's voices (21 on the audit machine vs
  the 8–12 the profile claims) — a farm-wide tell, since every profile on a host would
  share the host's voice list. The own properties are now defined with `defineProperty`.
- **Every audio consumer died with "Maximum call stack size exceeded" (A-05).** The
  `numberOfChannels` getter looked its own descriptor up on the prototype AT CALL TIME —
  by then the descriptor WAS the spoofing getter, so it called itself. The original
  descriptor is now captured before the override.
- **The canvas hash changed on every read (A-04).** The noise field was re-seeded from a
  call counter, and `toDataURL` wrote the noise back into the LIVE canvas — so drawing
  the same content twice produced two different hashes. A real browser's canvas hash is
  STABLE for identical content; an unstable hash is a one-line automation tell (the
  classic BrowserLeaks-style probe draws the same content repeatedly and compares). The
  noise is now a deterministic function of (profile seed, content) and is applied to a
  COPY, leaving the live canvas clean. The old test asserted the opposite premise
  ("repeated reads must not return identical noise") — that premise WAS the tell; it is
  rewritten to the real-browser contract.
- **The audio noise was applied twice per read (A-06).** The offline-render helper called
  the SPOOFED `getChannelData`, which applied its own noise pass on top, and advanced the
  phase counter twice per read. The getter is now the single owner of the mutation.
- **The font metric changed on every read (A-07).** The `measureText` jitter was
  re-derived from a call counter: eight measurements of ONE string returned eight
  different widths (measured in a real Chrome — a real browser returns the same width
  every time). A detector that measures a string twice and compares — the standard
  BrowserLeaks-style probe — saw the difference immediately. The offset is now derived
  from the TEXT (stable per string, different between profiles), and the DOM rect width
  follows the SAME offset, so the canvas metric and the DOM metric agree exactly as they
  do in a real browser (measured delta 0.000000). The rect jitter is likewise stable per
  element instead of per call.
- **The window was bigger than its own screen (A-11).** The screen metrics were spoofed
  but the WINDOW geometry was left at the host's real values, and the two disagreed:
  measured on a 1920×1080 host with a 1920×1080 profile, the page saw `outerHeight`
  1055 > `screen.availHeight` 1040 and a window hanging off the bottom edge of its own
  screen — a machine that does not exist. The window is now derived from the spoofed
  screen: it always fits inside the available area, its position is inside it, and the
  chrome insets follow the profile's avail delta.
- **The device pixel ratio was never spoofed at all (A-12).** `window.devicePixelRatio`
  (like `outerWidth` and friends) is an OWN property of the window INSTANCE in Chrome, so
  the shield's `Window.prototype` override was shadowed and never applied: the page kept
  the host's scale factor (measured 2 on a 1.0 profile) — a one-line contradiction
  against the spoofed screen metrics. The window metrics are now redefined on the
  instance (and on the prototype as a fallback), and a non-finite scale factor falls
  back to 1 instead of poisoning every derived metric with NaN.
- **The whole shield was bypassable from a Worker (A-13 — the biggest hole found).**
  A page can spawn a Worker and read the REAL values there. Measured: the worker
  reported the host's `hardwareConcurrency` (14) and `deviceMemory` (32) while the main
  world reported the profile's — a three-line probe defeated the entire spoofing. Two
  causes: the shield was injected only into page targets, and it patched only
  `Navigator.prototype` while a worker's navigator is a **different class**
  (`WorkerNavigator`, and there is no `Navigator` global in a worker at all). The
  injector now attaches to worker targets and evaluates the shield in their scope (the
  worker is paused at start and released afterwards), the shield patches BOTH navigator
  prototypes, and the DOM-only sections are skipped where there is no DOM. After the fix
  the worker reports the profile's values (cores, memory, timezone, languages).
- **The shield left its own properties on the globals (A-14).** The overrides were
  ASSIGNED (`navigator.getBattery = ...`, `navigator.mediaDevices.enumerateDevices = ...`,
  `navigator.geolocation.getCurrentPosition = ...`, `window.speechSynthesis.getVoices = ...`,
  `navigator.gpu.requestAdapter = ...`). An assignment creates an OWN property on the
  instance, while a real Chrome keeps all of them on the prototype — the navigator
  instance carries no own properties at all. Measured: `Object.getOwnPropertyNames
  (navigator)` returned "getBattery" for the shielded browser and "(none)" for the real
  one — a one-line detector. All five overrides now live on their prototypes.
- **The shield polluted the window with three of its own properties (A-15).** A top-level
  `var` in an injected script becomes an enumerable own property of the window, and even
  a non-enumerable one shows up in `Object.getOwnPropertyNames(window)`. Measured: the
  real Chrome had **1234** own window properties, the shielded one **1237**
  (`__scopeIsWorker` — enumerable, visible in `Object.keys(window)`; `__nsi` — the
  idempotency flag; `__nse_ev_…` — the CDP binding, installed enumerable by
  `Runtime.addBinding`). The scope flag moved into an IIFE, the idempotency flag is
  stored under a per-run **Symbol** (invisible to `getOwnPropertyNames`, `Object.keys`
  and `for-in`), the CDP binding is redefined as non-enumerable right after the install
  and is not installed at all when no synchronizer sink exists (without one it could
  never be accepted anyway). After the fix the shielded browser has exactly the same
  1234 own window properties and no `__` key of its own.
- **The font list was a lie — and contradicted the rendering (A-16).** The shield
  returned a HARDCODED list of nine families regardless of the profile, while a real
  Windows box reports 25-60 (measured on the audit host: 122 families installed, 40+
  detectable by width). Worse, the list advertised a family the OS does not have, and a
  detector does not trust `queryLocalFonts` at all: it MEASURES the rendered width of a
  string in a candidate family and compares it with the fallback — a missing family
  renders with the fallback, so the query answer and the rendering contradicted each
  other. The font pool is now part of the profile (a realistic per-OS core plus a
  random tail: 24-42 families, stable per profile, different between profiles), and the
  families the host lacks are aliased to a real sibling of the same class through
  `@font-face { src: local(...) }` — so the rendering matches the claim. Measured after
  the fix: a Windows profile renders 38/38 of its claimed families, a macOS profile on
  a Windows host went from 8/28 to 35/39.
- **The WebGL aliased ranges had the wrong type and the wrong pnums (A-17).**
  `ALIASED_POINT_SIZE_RANGE` and `ALIASED_LINE_WIDTH_RANGE` are PAIRS that WebGL
  returns as a `Float32Array`; the shield substituted plain numbers and mixed up the
  pnumbs (33901 is the POINT size range, 33902 the LINE width range). Measured: the host
  returned `Float32Array(1, 1024)` where the shield returned the scalar `1` — the type
  alone exposed the patch, and the min/max pair contradicted itself. Both are now
  Float32Array pairs with the real GPU values.
- **The Client Hints platform reported the legacy API string (A-18).**
  `navigator.userAgentData.platform` is the OS NAME ("Windows", "macOS", "Linux") while
  `navigator.platform` is the legacy string ("Win32"); the shield used the legacy string
  for both, so the page saw `platform: "Win32"` — a value the UA-CH spec never produces
  (measured: the real Chrome reports "Windows"). The two are now separate, and the
  `userAgentData` object is built on the real `NavigatorUAData.prototype` instead of a
  plain object (a plain object carries Object.prototype's methods — measured: the real
  Chrome's prototype lists exactly brands/mobile/platform/getHighEntropyValues/toJSON).
- **The main canvas and the OffscreenCanvas rendered different images (A-22).** The
  noise was applied in `getImageData` AND again in the `toDataURL`/`toBlob` copy, so the
  main canvas carried it twice while the OffscreenCanvas carried it once — and
  `OffscreenCanvas.convertToBlob` was not covered at all. Since the noise is derived
  from the CONTENT (A-04), a second application produced a *different* image: measured
  6908 differing bytes between the two canvases for the same content, while a plain
  Chrome reports 0. The noise is now applied exactly once, on the raw pixels (the copy
  reads the ORIGINAL `getImageData` of the context's own class — an OffscreenCanvas
  context is a different class), and every encoding path (toDataURL, toBlob,
  OffscreenCanvas.convertToBlob) encodes the same noised image. Measured after the fix:
  0 differing bytes, and both canvases are stable across repeated reads.
- **The WebGL UNMASKED_* parameters ignored the extension semantics (A-24).**
  `UNMASKED_VENDOR_WEBGL` (37445) and `UNMASKED_RENDERER_WEBGL` (37446) are EXTENSION
  parameters: a real Chrome returns **null** until the extension has been requested
  (measured in a plain Chrome: before `getExtension` -> null, after -> the vendor). The
  shield always answered with the profile's string, so a detector that reads the
  parameter without asking for the extension saw a value a real browser never produces.
  Two further defects: the `getExtension` hook covered only
  `WebGLRenderingContext.prototype` while a **WebGL2 context has a different
  prototype** (measured: the two prototypes are not the same object), so the host GPU
  leaked there; and the shield ADDED a `getParameter` method to the extension object,
  which a real `WEBGL_debug_renderer_info` does not have. The parameters now follow the
  native semantics (null before the extension, the profile's vendor after), both
  prototypes are hooked, and the extension object keeps its native shape.
- **The spoofed objects were plain objects with own properties (A-26).** The battery,
  the media devices and the GPU adapter info were returned as plain `{...}` objects:
  `Object.getPrototypeOf(battery).constructor.name` answered **"Object"** instead of
  **"BatteryManager"** (and "Object" instead of "InputDeviceInfo"/"GPUAdapterInfo"), and
  the instances carried own data properties while the native ones have **none at all** —
  their values live on the prototype as getters (measured: the native BatteryManager's
  own-property list is "(none)", ours listed seven). Every spoofed object is now built on
  an intermediate prototype layer over the NATIVE prototype: the right constructor name,
  prototype getters, and an instance with no own properties — while the native prototypes
  themselves are never touched.
- **The @font-face aliases were visible in the CSS FontFaceSet (A-27).** The aliases that
  make the profile's missing font families render (A-16) land in `document.fonts`: the
  size was 1 instead of 0 and `document.fonts.forEach` exposed the alias family with the
  status "unloaded" — a family the machine does not have, listed by the CSS font API.
  The aliases stay registered (that is what makes the family render) but the FontFaceSet's
  `size`, `forEach` and iterators now skip them.

### The shield was detectable by its own function shapes (round 12 — the CreepJS replay)

A faithful port of the **CreepJS lie detector** (all ~20 checks of `queryLies` from
`creepjs/src/lies/index.ts`, driven over the same API targets) was replayed against the
product's real launch path, with a plain Chrome as the control. The control reported
**0 corrupted APIs**; the shield reported **33 of 53**. The spoofed VALUES were correct —
the *fact of spoofing* was visible from the function shapes alone:

- **16 getters answered without a receiver.** A native getter throws the
  illegal-invocation `TypeError` when accessed through `Navigator.prototype` without an
  instance; our arrow-function getters silently returned the value. Every `Navigator.*`
  and `Screen.*` getter was flagged with "failed illegal error".
- **13 method hooks lost the native function shape.** A plain JS function has an own
  `prototype`, extra own keys, is extendable (`class X extends fn {}` stops throwing)
  and survives `new fn()` — none of which is true for a native method. Seven CreepJS
  checks fired on every canvas/audio/WebGL/Element/Date/Intl hook at once.
- **The `Function.prototype.toString` Proxy leaked in error stacks.** The TypeError that
  `Object.create(fn).toString()` must produce anchored at `at Function.toString (`
  natively; ours showed `at Object.toString (` — and the recursion check produced a
  `RangeError` instead of a `TypeError`.

The fix ports the **puppeteer-extra-stealth** core (`_utils/index.js`): the shield no
longer *replaces* functions — every hook is now a **Proxy over the NATIVE function**
(`__replaceWithProxy` / `__replaceGetterWithProxy`), with the natives cached before any
hook exists, the trap frames stripped from error stacks (`__stripProxyFromErrors`) and
`toString` redirected to the replaced native's exact signature. The getter traps run the
native getter first, so the illegal-invocation TypeError still fires with its native
stack; the worker-scope getters whose property lives higher up the prototype chain walk
it for the native getter. After the migration the same replay reports **0 corrupted APIs
of 36 scanned**, and every spoofed value (cores, memory, screen, timezone, WebGL vendor)
stays intact — verified in the same run.

### The error-stack shapes still differed from the host (round 13 — the proxy.js replay)

CreepJS's `docs/tests/proxy.js` goes further than `lies/index.ts`: it captures ~20 error
traces around `Function.prototype.toString` and HASHES the `(name, stack length, first
frame)` tuples against known-good browser hashes — any mismatch is a bold-fail on its
page. A side-by-side measurement (every trace captured in a sandboxed iframe, with a
plain Chrome in the same run) found the round-12 sanitization was **cutting too much**:
the native anchor frame `at Function.toString (<anonymous>)` vanished, the frame count
shrank (7 -> 6, 8 -> 7), and the `setPrototypeOf` recursion check produced a
`RangeError: Maximum call stack size exceeded` where the host throws
`TypeError: Cyclic __proto__ value` — a wrong error TYPE, louder than the leak itself.
The un-hooked `Function.prototype.valueOf` was infected too (its trace passes through
our toString proxy).

Three fixes, each measured before/after:

- **The trap-frame splices are exact.** The sanitizer now matches the two measured trap
  shapes (`at newHandler.<computed> [as …]` and the numbered `at Object.apply
  (<anonymous>:N:N)` of the inner dispatch) and nothing else — built-in frames like
  `at Error (<anonymous>)` are never touched (the first attempt ate a native frame and
  shrank case1 from 8 to 7).
- **`Error.stackTraceLimit` is raised inside every trap** (+8 for the call's duration):
  our extra frames otherwise push the stack past Chrome's default limit of 10 and evict
  the LAST native frames (measured: `at UtilityScript.<anonymous>` disappeared). After
  the raise-and-splice the count matches the host exactly.
- **The cyclic-proto check sees the proxy instance.** The `setPrototypeOf` trap receives
  only the TARGET as its argument, but the page chains the PROXY
  (`Object.create(toStringProxy)`), so `p === target` can never fire (proven in node with
  an exact replica of the proxy structure). A target->proxy registry lets the trap
  compare against the instance; the walk now throws the native
  `TypeError: Cyclic __proto__ value` BEFORE the chain is installed, with the stack
  shaped like the native one (`at Object.setPrototypeOf (<anonymous>)` first, our frames
  spliced out) — instead of letting every later method lookup descend through the apply
  trap and die with a `RangeError`.

After the fixes, **6 of the 7 adversarial traces match the host exactly** (type, frame
count, every frame): `Object.create(fn).toString(-1)`, `throw Error(Object.create(fn))`
for both the hooked `toString` and the un-hooked `valueOf`,
`Object.setPrototypeOf(fn, Object.create(fn))`, `Object.defineProperty(Object.create(fn),
'', …).toString()` and the getter illegal-invocation. The CreepJS lie replay stays at
**0 of 36**. The one remainder is fundamental, not fixable on this layer: `new Proxy(fn,
…)` names its eval frame after the object type (`at Proxy.eval` for our proxy,
`at toString.eval` for the native) — V8 picks that name, the same limitation
puppeteer-extra-stealth has.

### The injector left a server-visible timing signature on every navigation (round 15)

Sourced from the 96-comment puppeteer-extra issue #817 (Cloudflare detection, still
active in 2026), where the field-proven tells are CDP-session timing and injected-code
visibility. Measured against our launch path, that surfaced two findings:

- **Every network request was paused for a Python round-trip (A-32).** The injector's
  `Fetch.enable` call passed `patterns: [{"urlPattern": "*"}]`, which makes Chrome hold
  EVERY request until the injector's Python loop answers `Fetch.continueRequest`. On a
  localhost page: `responseStart` 58 ms where a plain Chrome does 3 ms, and
  `domInteractive` 189 ms vs 13 ms — a Navigation-Timing signature a server can read on
  every navigation. `handleAuthRequests` alone (no patterns) still emits
  `Fetch.authRequired` for proxy challenges — the patterns list only controls which
  requests get paused — so the proxy-credential answering keeps working. After the
  fix the gap is back in the noise band (measured 6–7 ms, stable across runs, within
  the range a plain Chrome itself shows on a cold start).
- **Error stacks and performance entries are clean** (measured in the same run): the
  `Object.create(fn).toString()` anchor is byte-identical to the host (`at
  Function.toString (<anonymous>)`), no `pptr:`/`sourceURL=` traces from the CDP
  injection, and no CDP scripts appear in the resource-timing entries.
- The remaining exposure from #817 is documented, not fixable in JS: an **actively
  attached CDP session during page load** is itself a signal (the community workaround
  disconnects the automation client right after `goto`). That is inherent to the
  launch-with-CDP model — the Anti-Detect Guide spells it out.

### Hardware-capability lists verified as engine-driven (round 16)

The capability surfaces a detector can compare against the CLAIMED GPU were measured
side by side — and the analysis overturned the initial suspicion:

- **The WebGL extension lists are ANGLE-build-driven, NOT GPU-driven** (measured: the
  Intel host exposes `NV_shader_noperspective_interpolation` — an NVIDIA-prefixed
  extension — and the lists are byte-identical between the Intel host and the
  NVIDIA-claiming profile). Every desktop GPU in the same Chrome build shows the same
  list, so leaving `getSupportedExtensions()` native is CORRECT: a real RTX 3070
  running this Chrome would show exactly these entries. Spoofing them would CREATE a
  mismatch no real machine produces. The same holds for the WebGPU adapter limits
  (`maxBufferSize` and friends are D3D12/Vulkan-level caps, effectively uniform on
  desktop) and for `AudioContext.destination` (a system-mixer property, not a profile
  value). All of these stay native by design; the finding is pinned here so a future
  audit does not "fix" a correct surface.
- The API-presence shapes (`navigator.hid/usb/serial/bluetooth/scheduling/ink/…`),
  `connection.type` and the storage quota are byte-identical to a plain Chrome.

### The voices answered before they could possibly load (A-34)

The round-16 sweep of the residual surfaces measured everything a page can still compare
— console residue, performance marks, injected `<script>` elements, `featurePolicy`,
`Intl.supportedValuesOf`, `RTCRtpSender.getCapabilities` (the real media-stack codec
lists), `getSupportedConstraints`, `CSS.registerProperty` shapes — and all of them are
byte-identical to a plain Chrome. The voices were the exception, and the defect is a
**timing tell**, not a value one: the native Chrome FIRST `getVoices()` call returns
`[]` — the voice list loads asynchronously and a page MUST listen for the
`voiceschanged` event (that is the documented Web Speech recipe). Measured: the host's
first call returns 0, the event fires, the second call returns the voices; our spoof
answered the full profile pool **instantly** and **never** fired the event — an API that
is "too available", detectable in two lines by any page following the MDN pattern.

The native pattern is now emulated: the load starts on the FIRST `getVoices()` read
(not at injection time — otherwise a probe seconds later already sees the pool), the
`voiceschanged` Event (a real `Event` via `dispatchEvent` on the real
`speechSynthesis` object) fires asynchronously after a profile-seeded 100–400 ms delay,
reads before it answer `[]`, and every later read returns the pool. The live test now
asserts the whole pattern: first read 0, event fired, pool 8–12, native voice shape.

### The async Client Hints answered a fixed shape (A-35)

`navigator.userAgentData.getHighEntropyValues()` — the ASYNC Client Hints surface most
stealth layers never touch — was measured against the host and answered with a
**fixed set of fields regardless of the request** (measured: the host's answer to
`['architecture','bitness','model',…]` contains exactly the requested keys; our hook
returned a canned object). Two detector-grade consequences: **`fullVersionList` came
back `undefined`** for any page that requested it (the host answers the full
per-brand version list) — a one-line check — and the extra unrequested fields leaked
a non-native response shape.

The hook now keeps a native-shaped pool (`architecture`, `bitness`, `model`,
`platformVersion`, `uaFullVersion`, `fullVersionList`, `fullVersion`, `wow64`,
`formFactors`, plus the low-entropy `brands/mobile/platform`) and answers **exactly
the requested hints**, like the real API. `fullVersionList` is derived from the
profile's own brands with FULL versions (the GREASE entry keeps its profile version —
a real Chrome pairs each GREASE brand with its own string; both orderings exist in
the wild). Measured after the fix: the response carries
`fullVersionList: [Google Chrome=156.0.8078.47, Chromium=156.0.8078.47, Not(A:Brand=99]`,
`wow64: false`, `formFactors: ["Desktop"]` — the host's exact shape.

The same run verified the neighbouring surfaces stay native: `getLayoutMap` (the
host's physical keyboard layout — a desktop machine legitimately reports it),
`screen.orientation`, `canPlayType`/codec support, `window.chrome` shape
(`app/csi/loadTimes`, no `runtime`), and the sync `userAgentData` brands keep the
profile's GREASE variant (`Not(A:Brand=99` — one of the valid Chromium GREASE pool
strings). The remaining deltas are the spoof itself working: `platformVersion`
reports the profile's declared Windows build (Win10 profiles say `10.0.0`; the audit
host runs Win11/`19.0.0`), the screen metrics are the profile's, and
`performance.timeOrigin` is the document's own start — all three DIFFs are the
profile, not a leak.

### The whole farm spoke en-US (A-36 — the cluster-distribution tell)

The soak test of the generator (200 synthetic profiles, no browser needed — a
detector reads the DISTRIBUTION, not the hooks) measured the collision structure of
the profile pool. Full-fingerprint collisions: **0 of 200**; the canvas noise seeds,
font subsets and voice subsets (delivered through the per-profile seeded shuffle)
are all unique; the pairwise shared-component curve peaks at 4-of-11 with a smooth
decay. But one component was a **farm-wide constant**: every profile in every
timezone said `languages = ["en-US", "en"]` (1 distinct value across 200 profiles
spread over 9 zones — every `Asia/Tokyo` machine, every `Europe/Paris` machine).
That is a cluster-distribution anomaly no real population produces: the browser
locale correlates with geography, and a fleet of "different machines" that all speak
US English while living in Tokyo is a one-query SQL GROUP BY away.

The fix makes the locale FOLLOW the timezone (coherence, not random noise): each
zone carries a weighted locale pool the way a real machine population in that zone
reports (the local locale wins most of the time, `en-US` remains a realistic
minority everywhere — Windows boxes worldwide commonly carry it as a secondary):
`Asia/Tokyo → ja-JP,ja,en (75%) / en-US,en (25%)`, `Europe/Paris → fr-FR,fr,en (70%) /
en-US,en (30%)`, `Europe/Berlin → de-DE,de,en`, `Europe/London → en-GB,en`, plus
`es-US` in the US zones and `zh-CN` in Los Angeles. Measured after the fix: **8
distinct locale values across 120 profiles**, every zone's local locale present,
and an explicitly passed `language=` argument (a non-default one) still wins for
callers who want to pin it. The generated `Accept-Language` keeps its valid
`<locale>;q=0.9` form.

Two soak-test findings were measured and disproved along the way (and are recorded
so nobody re-chases them): the voice subsets ARE unique per profile (the earlier
"1 distinct" reading came from probing a non-existent `FingerprintConfig.voices`
field — the shuffle runs inside the shield from the profile seed); and the
pairwise component overlap follows the expected birthday-curve for pools of this
size — 7.5% of pairs share ≥7 of 11 components, which is what 9 GPUs × 8 screens ×
7 cores really produce, not a defect. Growing the pools would flatten the curve
cosmetically but adds no new defect coverage.

### The battery broke the W3C singleton contract (A-37 — the temporal/identity class)

The stateful-spoof sweep measured the APIs whose semantics are temporal or
identity-based (a detector re-reads them instead of reading them once). Two tells
in one API, both fixed the same way:

- **Every `getBattery()` call resolved to a DIFFERENT object.** The W3C Battery
  Status contract resolves every call to the SAME `BatteryManager` singleton —
  measured: the native Chrome answers `(await getBattery()) === (await getBattery())`
  with `true`, ours with `false`. A two-line detector. The manager is now built
  ONCE and cached (`__batterySingleton`); repeated calls resolve to the identical
  object with stable values.
- **The event API was a no-op stub.** The old code stubbed
  `addEventListener/removeEventListener/dispatchEvent` as plain functions — but
  `BatteryManager.prototype` already inherits the REAL `EventTarget` methods, so
  `b.addEventListener === EventTarget.prototype.addEventListener` was `false`
  (measured; the native Chrome says `true`) and the object could never actually
  receive a `levelchange` event. The stubs are gone: the prototype layer keeps the
  native event chain, and the values live on it like before (A-26's shape fix is
  untouched — the singleton carries no own properties either).

The same sweep verified the neighbouring temporal surfaces stay native:
`speak()` with a claimed voice behaves identically on both sides, the sensor
constructors and `deviceorientation` firing match the host, and
`connection.rtt` is not pinned at all — it reports the host's live network estimate
(a real machine must; the value moved 100→750 ms between runs exactly as the
host's own estimate did).

### The Accept-Language header broke coherence with navigator.languages (A-38)

Sourced from the [apify/fingerprint-suite](https://github.com/apify/fingerprint-suite)
community: [PR #542](https://github.com/apify/fingerprint-suite/pull/542) pins the
injected `accept-language` header as a **headless signal** (their issue #178 —
`areyouheadless` detects the injection; the fix stops overriding the header and
aligns it with the generated locale). Our version of the same defect was a
**coherence break**: the injector fed only the FIRST locale
(`Emulation.setUserAgentOverride.acceptLanguage = "fr-FR"`) while the shield's JS
hook reported `navigator.languages = ["fr-FR", "fr", "en"]` — measured on the wire:
the HTTP header said `fr-FR` (a form a real Chrome never produces) against the
three-tag JS list.

The fix feeds the FULL profile locale list through a dedicated
`build_accept_language_header()` — with **clean** tags: Chrome adds the q-weights
itself, and a pre-weighted tag gets a doubled `;q=0.9;q=0.9` suffix (measured on
the wire, the intermediate state of this very fix). After the fix the wire header
is byte-identical to the native form: `fr-FR,fr;q=0.9,en;q=0.8` — the exact
string a real French-locale Chrome sends. The `--lang` launch flag and the JS
hooks were already coherent; the header was the only diverging channel of the
four (header, `navigator.language`, `navigator.languages`, `--lang`).

A methodological note recorded for future audits: the first probe of this defect
read `None` where the header was actually present (a Python `str(None)` HTML
substitution bug in the probe itself) — the server-side capture of the main
document request is the reliable way to measure request headers (the page's own
`fetch()` to a local echo is blocked by the shield's loopback guard, correctly).

### The Runtime domain stayed live for the whole session (A-39 — the #1 rebrowser finding)

Sourced from [rebrowser/rebrowser-patches](https://github.com/rebrowser/rebrowser-patches)
(their headline patch, 1.4k stars): a **live `Runtime.enable`** is the CDP signal
"used by all major anti-bot software" — Cloudflare, DataDome — because a page can
observe the Runtime domain's presence through the console-API and
stack-sampling channels (their investigation blog; DataDome's own "How New
Headless Chrome & the CDP Signal Are Impacting Bot Detection" describes the
detection side). Our injector called `Runtime.enable` on every page and worker
session and **kept the domain on for the whole session**.

The fix follows their mode 3 (enable→immediate-disable), adapted to what our
injector actually needs the domain for:

- the one-shot `executionContextCreated` burst (the context map the binding
  validation uses) is collected inside an **enable→immediate-disable window** —
  validated live: the context map fills (`contexts_collected: 2`), the shield
  keeps working, the console stays clean;
- a **synchronizer event_sink** genuinely needs the domain to stay on
  (`Runtime.bindingCalled` delivery is gated on `Runtime.enable`), so the domain
  remains live only for sessions that carry a binding — the window opens when
  the user starts synchronization, which is the exact trade-off rebrowser
  describes ("enable only while a feature needs it");
- worker sessions never carry a binding (the synchronizer binds top-level
  pages only), so their domain is always one-shot.

Their other patches were audited against our stack in the same pass: the
`--disable-popup-blocking` and `--disable-ipc-flooding-protection` switches (a
page can observe both) are **not** in our launch arguments (grep-verified); the
`UtilityScript`/`pptr:` stack traces (measured clean in the round-15 run); the
utility-world name and the `navigator.webdriver` infobar (both long handled —
the `AutomationControlled` blink feature is disabled, `webdriver` reads
`false`). Their warning about JS-level tampering being detectable in principle
is the known trade-off the Anti-Detect Guide documents: our answer is the
Proxy-over-native architecture that survives the public lie detectors (round 12).

### The rebrowser-bot-detector replay (round 25) — a clean bill with one residual fixed

The full [rebrowser-bot-detector](https://github.com/rebrowser/rebrowser-bot-detector)
(the canonical community test their 1.4k-star patches validate against) was
replayed against the product's launch path — detector served verbatim, one run
for the shielded profile, one control run for a plain Chrome driven by the same
Playwright harness (the control discriminates the test client's own noise):

- **16 of 18 checks green on the profile** — including the hard ones:
  `nativeTampering` (their `inspectNativeFunction` cyclic-`__proto__` probe
  passes because the round-13 setPrototypeOf trap throws the native TypeError),
  `workerConsistency`, `headless`, `platformMismatch`, `documentInterception`,
  `useragent` (the high-entropy version list is coherent).
- **The profile is CLEANER than the control**: plain-Chrome-through-Playwright
  is RED on `navigatorWebdriver`, YELLOW on the 1280×720 viewport, YELLOW on
  popups and RED on IPC flooding (the library's default switches); our profile
  is green on all four — we never ship those switches.
- The two REDs on the profile are **test-harness artifacts, measured as
  such**: `runtimeEnableLeak` fires identically on the control (the Playwright
  client itself attaches with a live Runtime domain; our A-39 injector does
  not), and `bypassCsp` fires because the localhost test page ships no CSP
  header at all (nothing is bypassed; the injector never calls
  `Page.setBypassCSP` — grep-verified).
- **The binding names carried a farm-wide brand prefix (A-40).** With a live
  synchronizer session the detector's `cdpBindingGlobals` probe found our
  binding on `window` — inevitably (that is what `Runtime.addBinding` creates)
  — but the name `__nse_ev_<rand>` made it trivially attributable: one
  `startsWith('__nse')` matches every profile in the farm, the exact
  "tool signature in a fingerprint dictionary" the A-15 round was fighting.
  The names are now **pure unstructured random** (16 alphanumeric chars, no
  prefix, no brand marker, still unique per profile); the synchronizer's
  no-injector fallback got the same treatment. Measured after the fix: the
  prefix scan comes back empty and the binding is indistinguishable from
  Chromium's own runtime-generated bindings by name. The unnamed-native-
  function hint itself is inherent to `Runtime.addBinding` (their docs rate
  it 0.5, "page scripts can create them too") — the synchronizer already
  installs the binding only while a session is live.

### The launch arguments still carried a headless tell (A-41)

The launch arguments were audited against rebrowser's patches (which strip
`--disable-ipc-flooding-protection` and `--disable-popup-blocking`, remove
`ThirdPartyStoragePartitioning` from user `--disable-features=`, and push
`--disable-blink-features=AutomationControlled`). Our launch path never ships
those switches — `grep`-verified — and `--disable-component-update` is kept
deliberately: disabling it reintroduces a regression risk the audit measured,
because `--disable-component-update` suppresses ALL component registration.
The only risky switch remaining is `--user-agent=` (line 323 of
`browser_launcher.py`), which was retained as a controlled, coherent override
(the UA, the Client-Hints brands, the `Sec-CH-UA-*` headers and the injected
`fullVersionList` all agree on the same version — measured end to end).

Two of our own switches were tool tells and are now **removed**:
`--metrics-recording-only` (Chromium documents it as a test-only reporting
suppression) and `--disable-default-apps` (Puppeteer Extra flags it explicitly
as adversarial). Neither guards a Nazak feature — both only mark the argv as
tooling — and their removal is pinned by the two flipped assertions in
`tests/test_hardware_isolation.py`.

### The CDP binding global itself matched a detector predicate (A-42)

The rebrowser-patches `cdpBindingGlobals` detector
(reb_bot_detector_index.js:2110-2210, rating 0.5) walks
`Object.getOwnPropertyNames(window)` and flags every own property whose
descriptor `value` is a function with `fn.name === ''` AND a `[native code]`
toString — exactly what `Runtime.addBinding` creates: an unnamed native-looking
data property on `window`/`globalThis`/`self`. Measured live in Chrome 156:
`{writable:true, enumerable:true, configurable:true}`, `fnName:""`,
`isNative:true`. `enumerable: false` alone does NOT help — the predicate never
reads enumerability (the A-15 non-enumerable rewrite was therefore invisible to
this detector). An accessor rewrite does not work either — the CDP runtime
invokes the binding through the function object, and a getter returns a fresh
function on every read, measured non-callable / handshake-broken.

The fix replaces the native function with an anonymous forwarding closure,
written through the comma operator so V8's NamedEvaluation does NOT infer a
name for it (`{ value: function(){}` measures as `fn.name === 'value'`; a
parenthesised function measures the same — only `(0, function(){})` keeps
`''`):

    Object.defineProperty(window, name, {
        value: (0, function () { return orig.apply(this, arguments); }),
        writable: true, configurable: true, enumerable: false,
    })

Measured end-to-end in Chrome 156: `scan_before: ["__nzakD"]` →
`scan_after: []`, `fnName:""`, `isNative:false`, `enumerable:false`, the
wrapper still answers (`call_delta: 1`, `Runtime.bindingCalled` delivered to
the main world), and re-wrapping is idempotent — a second application finds a
non-native closure and is a no-op. The hide runs right after every
`Runtime.addBinding` install and is re-applied after each navigation
(`_reinject_into`), because Chrome re-installs the binding global in the new
document.

### The page could read the idempotency flag's branded symbol description (A-43)

The shield stored its idempotency flag under `Symbol('nazakShieldIdempotent')` on `globalThis` — a branded description any page can read via `Object.getOwnPropertySymbols(window)`. Measured live in Chrome 156: four copies of `Symbol(nazakShieldIdempotent)` appeared on the window (extension MAIN-world script + CDP injector, repeated per document). The flag now lives under a description-less neutral symbol (`String(sym) === "Symbol()"`, so no product identity leaks), discovered on first run and reused across script instances so exactly one own symbol exists. No branded description remains anywhere in the injected source.

### CI type-check died on PyQt6 6.12's broken stubs (not our code)

The `type-check` job failed with `Found 16 errors in 1 file (errors prevented further checking)` — all 16 inside `PyQt6/QtGui.pyi`, e.g. `def drawConvexPolygon(self, point, *args: QPointF, /)`: the positional-only marker sits **after** `*args`, which is invalid Python and a syntax error for every mypy version, so the run aborted before checking `nazak` at all. The registers were never resolved locally because the dev box has PyQt6 6.11 (no `.pyi` files ship in that wheel) while CI resolves from the unpinned `PyQt6>=6.7.0` in `requirements.txt` and pulled 6.12.0. `PyQt6` is now bounded `>=6.7.0,<6.12.0` in both `pyproject.toml` and `requirements.txt` (the drift test that compares the two lists still passes, and the bound is a comment-only rationale with no quotes so the test's parser ignores it). Local verification: `mypy nazak` clean, `ruff check` / `ruff format --check` clean, `pytest` 1109 passed. Upstream stub fix is tracked to remove the bound.

- **The voice objects carried own properties (A-28).** The profile's voices were built
  with `Object.create` + `defineProperty` per key (the A-03 fix) — but a native
  `SpeechSynthesisVoice` has **no own properties at all**: its values live on the
  prototype (measured: the real Chrome's voice has `own="(none)"`, ours listed
  name/lang/default/localService/voiceURI). The same class of defect as A-26. The voices
  are now built with the same prototype-layer helper — which also makes the A-03
  getter-only crash structurally impossible.
- **The font aliases were installed twice (A-29).** The deferred install runs on BOTH
  `document.fonts.ready` and `DOMContentLoaded`, and an icon font without latin glyphs is
  always reported "missing" by the width probe — so the SAME family was aliased twice
  (measured: two identical `@font-face` rules for "HoloLens MDL2 Assets"). The
  already-aliased families are now tracked; three consecutive install passes produce
  exactly one rule (verified). Along the way the audit also established that
  `document.fonts.check()` answers **true for any family name** in Chrome (even a
  nonexistent one) — it cannot serve as a detector, and the shield does not need to
  defend against it.

After the fixes the same real-Chrome probe reports **0 throwing APIs**, a stable canvas
hash, a working audio path, and every probed value matching the PROFILE (timezone,
offset, screen, cores, languages, GPU vendor and renderer, plugins, mimeTypes, voice
count, UA/Client-Hints version coherence).

### Verified as working (no change needed)

The same real-Chrome probe confirmed the remaining shield surfaces behave like a real
device and like the profile: the media-device list (labels from the profile, stable
across reads), the battery state (the profile's charging flag/level/times), the WebGPU
adapter info (vendor/architecture/device from the profile), the `getBoundingClientRect`
geometry, `matchMedia` (light scheme, no reduced motion, the profile's DPR),
`performance.now()` (monotonic), the WebRTC candidate scrubber and the port-scan shield
(the profile's own CDP port is unreachable from the page). The harvested ICE candidates
carry only an mDNS `.local` name — no private IPv4 — so there is no local-IP leak (the
same shape the host Chrome offers). The **ServiceWorker scope** and the **cross-origin
iframe (OOPIF)** are covered as well: both report the profile's values (cores, memory,
timezone, languages, screen) — the worker-scope fix of A-13 reaches them too.
`navigator.connection` is left to Chrome on purpose: it randomises per profile
(each profile has its own user-data-dir), the value is stable within a profile
(5 reads identical) and differs between profiles — Chrome's own behaviour, already
correct. The **timezone** is coherent end to end: the offset, the `Intl` zone and the
`Date.prototype.toString` string all agree, and a raw CDP read in an ISOLATED world
(where the shield does not run) returns exactly the same values — so the timezone comes
from the browser's own `Emulation.setTimezoneOverride`, not from a partial page-level
patch. The **Client Hints** are coherent too: the UA string, the brands, the
high-entropy hints and the `Sec-CH-UA` HTTP headers all carry the same version, and the
JS-side `userAgentData` agrees with the header side. The **error stack** shape, the
computed style, the storage quota, the touch coherence, the `Intl` number/date formats
and the WebGL extension list are identical to a plain Chrome. The **WebGL2** context,
the **WebGL pixel output**, the **shader precision formats**, the **CSS engine's**
feature detection (@supports: grid/subgrid/lab()/oklch()/container queries/:has()/
view-transition — all identical), the **AudioContext** state and sample rate, the
**requestAnimationFrame** cadence (16.66 ms — the display rate), the **clock skew**
between `performance.now()` and `Date.now()`, and the **Client Hints** on the HTTP side
(the `Sec-CH-UA-*` headers agree with the JS-side values, including the high-entropy
hints when the server asks for them with `Accept-CH`).

Five suspected findings were **disproved** by the same comparison and are therefore NOT
defects: a blocked external `fetch` and a blocked API-port `fetch` happen identically in
a plain Chrome (CORS), `navigator.webdriver === true` in the Playwright-driven
comparison comes from Playwright itself (read through a raw CDP connection the page
reports `false`), the `Date`/`Intl` discrepancy is the profile's own timezone (the
isolated world agrees), the Client Hints version mismatch was the deliberate
runtime-version override (UA, brands and headers agree with each other), and the
`platformVersion` difference between the shield and a plain Chrome is the profile's own
Windows build (the headers and the JS agree with each other).

### Coverage added

- `tests/test_antidetect_shield_contract.py` — six source-level contracts in the repo's
  established style; each one was mutation-checked (re-introducing the original defect
  makes the corresponding contract fail).
- `tests/live/test_antidetect_shield_live.py` — the behavioural proof: launches a real
  profile through the product's own launcher, reads every shielded API back and asserts
  the profile's values and the absence of runtime exceptions (`pytest -m live`).

## v1.15.2 — Global Code Re-Audit (2026-10-21)

A full re-audit of the code base after v1.15.1, covering the surfaces the
earlier rounds had not reached: the account provisioner, the auto-login
publisher, the profile-edit dialog, the extension/launch path and the CLI
import flow. Five defects found — two of them data-destroying, one a path
traversal with real deletions — each reproduced before the fix and pinned by
a regression test after it.

Suite: **1064 passed, 5 deselected** (1069 collected; 0 `xfail`). `ruff check`, `ruff format
--check` and `mypy nazak` clean; the generated stealth.js passes `node --check` for
windows/mac/linux profiles (now a test contract); CI green on all 12 jobs.

### Account import: the proxy was never applied (X-23/X-24)

- **The proxies assigned at account import were silently dropped (X-23).** The import
  built `ProxyConfig(type=HTTP, raw=<line>)` instead of parsing the line, so `host`/`port`
  stayed empty: `is_direct()` was True, `to_chrome_proxy_arg()` returned None (no
  `--proxy-server` in the Chrome argv), `to_httpx_url()` returned None (the OAuth token
  exchange went out directly) and the auth forwarder was never started — the browser
  exited from the operator's REAL IP with the proxy credentials dropped, and a
  `socks5://` line was mislabelled as HTTP. The lines are parsed now
  (`ProxyConfig.parse`), a broken line (e.g. an out-of-range port) is recorded in
  `last_import_skipped` and the batch continues, and the skipped entries are reported
  by the CLI (`--json` → `skipped`) and the GUI (InfoBar).
- **The proxy lines were unreachable from the UI (X-23).** `proxy_list` was a ghost
  parameter: neither the GUI nor the CLI could pass it, so every imported account ran
  without a proxy. The GUI has a proxy field now, and `account import` has a `--proxy`
  flag (a line, a CSV or `@file`).
- **Two imports in the same second collided on the profile id (X-24).** The id was
  `prof_acc_{unix_seconds}_{line_index}` — the second import in the same second
  produced the SAME id and `create_profile` raised an unhandled `ValueError` ("Profile
  with id ... already exists") in the GUI, in `account import` and in the auto-login
  flow. The id now carries a random suffix.

### Global code re-audit (round 9)

- **Two account imports in the same second collided (Y-01).** The imported profile id was
  `prof_acc_{unix_seconds}_{line_index}` — a second import in the same second produced the
  SAME id and `create_profile` raised an unhandled `ValueError` ("Profile with id ... already
  exists") in the GUI, in `account import` and in the auto-login flow. The id now carries a
  random suffix: unique per line, per second and per process.
- **The auto-login flow published under an arbitrary account (Y-02).** Without
  `GOOGLE_EMAIL` the script took the FIRST profile it found — often a demo preset without
  any account — then signed in and published a Shorts under that identity; with several
  imported accounts it silently took the last one. The account must now be named
  explicitly, otherwise the flow stops before publishing.
- **A hostile profile id escaped the extensions and profiles roots (Y-04).** The
  extension directory and the user-data dir are derived from the profile id, which was
  interpolated into the path unchecked: `id="../../evil"` made the generator `rmtree` + write
  outside `extensions_dir`, and `build_chrome_args` deleted the target's lock files
  (`clean_stale_locks`) outside `profiles_dir` — a path traversal with real deletions.
  Both paths now validate the id and check the resolved directory against its root.
- **Editing a profile silently dropped its proxy (Y-06).** A proxy created through the API
  carries structured fields and no `raw` string; the edit dialog showed the literal
  "direct" for it, and saving the dialog REPLACED the whole proxy with DIRECT — the profile
  stopped using its proxy and began exiting from the real IP (reproduced through the real
  API: `host/port/password` all lost). The stored proxy is now rendered into the field
  (with the real credentials, not the `***` display mask) and survives a save.
- **The delete-tombstone file was not git-ignored (Y-03).** The JSON backend's
  `profiles.json.tombstones` is runtime state next to `profiles.json` and was picked up as
  an untracked file; it is now ignored.

## v1.15.1 — Store Integrity & Fingerprint Protection (2026-10-19)

Three hardening rounds (6–8) after v1.15.0: the GUI batch/worker cancel paths, five
store/launcher/synchronizer integrity defects, and two API write-path defects. Every
finding was reproduced with a deterministic repro before the fix and pinned by a
regression test after it.

Suite: **1047 passed, 5 deselected** (1052 collected; 0 `xfail`). `ruff check`, `ruff format
--check` and `mypy nazak` clean; the generated stealth.js passes `node --check` for
windows/mac/linux profiles (now a test contract); CI green on all 12 jobs.

### GUI cancel-path UX (round 6)

- **A cancelled autopost batch left the Start buttons stuck on "Running..." (G-02).**
  The TaskBridge emits only `cancelled` when the progress callback raises `TaskCanceled`;
  `AutopostBatchWorker` never translated that into `batch_finished_signal`, so the view's
  completion handler never ran and the buttons stayed disabled until an app restart. The
  cancel path now emits the normal completion signal with per-profile `canceled`
  verdicts, and the view reports "Queue canceled" instead of a fake success. Companion:
  the view now has an actual **Cancel Batch** button (`worker.cancel()` always existed —
  the UI never exposed it).
- **A cancelled proxy-check sweep was completely silent (G-03).** `CheckAllProxiesWorker`
  delivered neither `finished_signal` nor any notice on a user cancel — both views
  (`ProfilesView`, `ProxiesView`) waited forever for a completion that never came. The
  cancel path now emits `finished_signal` so the views' completion contract holds.
- **ProfilesView "Check All" had no re-click guard (G-04).** `ProxiesView.on_check_all`
  got its `isRunning()` guard in audit R3; the twin in `ProfilesView.on_check_all_proxies`
  was missed — a repeated click dropped the last reference to the running QThread, and
  for Qt that is a process abort. The guard is in place now, with a visible refusal.
- **A cancelled/failed GUI batch orphaned the just-launched Chrome (G-01).** A cancel
  landing between `launch()` and the happy-path `stop()` in `gui.tasks.run_autopost_batch`
  unwound the whole coroutine — no `stop()`, the profile stuck RUNNING while its browser
  lived (a store error or a missing-Playwright `RuntimeError` escaped the same way). The
  GUI batch path now mirrors the upload queue's per-job finally-sweep: the browser the
  loop launched is always taken down, the profile reset, and the original exception still
  propagates to the bridge.

### Store integrity & cross-instance races (round 7)

- **Deleting every profile resurrected the demo fleet on restart (F-04).** `load()`
  treated "store file exists but holds zero profiles" exactly like "no file at all" and
  seeded the ten demo presets again — every app restart after a delete-all brought
  prof_01..prof_10 back (verified on both backends; the sqlite twin also re-imported
  them from a stale profiles.json through the catch-up). A store that was ever
  populated now remembers that (`mark_seen_empty_store`), so only a genuine first run
  seeds the presets.
- **A stale in-memory snapshot resurrected a deleted profile (X-02).** Window B loaded
  the profile before window A deleted it; B's next `update()` upserted the row back
  through `save_one` — the C-05 tombstones only guarded `save_all`/`delete_one`, not
  the single-row upsert. Tombstones are now persisted (`profiles.json.tombstones`,
  shared `meta` rows on sqlite) and `update()` refuses ids with a live tombstone.
- **Stale navigate commands executed long after the caller gave up (X-11).** The
  synchronizer's command queue was unbounded: with the pump stuck in a blocking
  Playwright call, every `mirror_navigation` parked up to 45 s while the queue piled
  up; the pump then drove the workers to all those stale URLs. The queue is bounded
  (`MAX_PENDING_COMMANDS`), a full queue refuses immediately with `put_nowait`, and
  commands dequeued after the session went inactive answer their waiter with empty
  outcomes instead of executing.
- **A GET leaked the transient RUNNING overlay into the store (X-13).** The list and
  get endpoints set `p.status/p.pid` on the SHARED stored object; a concurrent save of
  any other profile then serialized the polluted object — the store recorded
  `status: running` with a dead pid. The overlay now lives on a deep copy.
- **A rebooted pid killed an innocent process (X-14).** The launcher registry stores a
  bare pid; after an app restart or reboot that number can belong to an unrelated
  process. `is_profile_running()` reported "running" (every launch refused with
  "Profile is already running") and `stop()` sent `terminate()`/`taskkill /F /T` to
  that process — verified killing a sacrificial `ping` process. The pid is now
  re-validated against the process image name (Chrome/Chromium/Edge/...) before the
  code trusts it, on both the status and the kill path.

### API write paths & fingerprint integrity (round 8)

- **Unlocked dict writes crashed concurrent saves (X-22).** `batch_launch`,
  `batch_stop` and `check_all_profiles` wrote `profile_manager.profiles[pid] = p`
  directly — outside the service lock — while `save_all()` iterated the same dict on
  another thread. Reproduced through the real facade with a 3000-profile store:
  `RuntimeError: dictionary changed size during iteration`. All write paths now go
  through the service (`update()` persists, `register_runtime_update()` is the locked
  in-memory-only variant).
- **One health check silently rewrote the spoofed fingerprint (X-21).**
  `POST /api/profiles/{id}/check` (and the GUI twin in ProfilesView) copied the proxy
  exit's geo lookup into `fingerprint.timezone`/`geolocation` — a Berlin-configured
  profile became a Tokyo profile after one check, fabricating exactly the
  timezone-vs-exit contradiction the anti-detect layer (audit F-11) treats as a tell.
  Reproduced: `America/New_York` → `Asia/Tokyo`. The check result is now recorded
  (`last_health_check`, including its `timezone_mismatch` report) and the operator
  decides about the fingerprint.

## v1.15.0 — Concurrency Hunt: Synchronizer, Realtime & GUI Batch (2026-10-17)

Six hunting rounds against the concurrency surfaces the earlier audits had not
reached: the synchronizer pump and its injector handshake, the WebSocket
realtime hub, and the GUI autopost batch. Four race/teardown defects and one
sequential-freeze defect found, reproduced with deterministic no-thread repros
and closed; the store and parser fixes from rounds 1–4 are part of this
release too (they landed after v1.14.0 was tagged).

Suite: **1047 passed, 5 deselected** (1052 collected; 0 `xfail`). `ruff check`, `ruff format
--check` and `mypy nazak` clean; the generated stealth.js passes `node --check` for
windows/mac/linux profiles (now a test contract); CI green on all 12 jobs.

### Synchronizer hunt (round 5)

- **Stuck-pump cleanup killed the new session (S-01).** `stop_session()` joins the mirror
  pump for only 2 s; a pump stuck in a blocking Playwright call survives the join and its
  `finally`-block runs LATER. The worker-page cache and the Playwright driver lived on the
  manager, so the late cleanup closed the pages of whatever NEW session the user had
  started in the meantime and stopped its driver. Both are session-scoped now: a dying
  session can only clean up itself.
- **Deaf sync client when the injector is still starting (S-02).** The per-profile sync
  binding name was drawn inside the injector daemon thread — after the CDP endpoint
  resolved (up to 6 s). `_install_sync_client` read `handle.injector` in that window,
  fell back to the STATIC `__nse_ev`, and rendered a client for a binding that never
  exists; because the install guard `window.__nse_c` is non-configurable, a retry with
  the correct name could not repair the page and the sync session stayed deaf forever.
  The name is now drawn eagerly on the injector handle at launch time and the
  synchronizer reads it from the handle.

### Realtime hub (round 5)

- **Wedged WS client froze every broadcast (S-03).** `ConnectionManager.broadcast` awaited
  each client's `send_text` with no ceiling; a client whose TCP buffer is full (dead peer,
  half-open connection) parked the loop forever, every later broadcast coroutine queued
  behind it, and synchronous awaiters (upload-queue job steps, API routers) froze with it.
  Reproduced deterministically: the old code was still blocked 3 s into a broadcast to a
  wedged + a live client. Each send is now raced against a 5 s ceiling (`asyncio.wait_for`);
  a timed-out client is evicted and clients after it still receive the payload.

### Proxy parser correctness (found by the second hunting round, landed post-v1.14.0)

- **Colon-form password with `@` (P-02).** `host:port:user:p@ss` was captured by the
  `'@'`-branch first: rsplit made `host='ss'` and `password='8080:user:p'` — a "working"
  ProxyConfig pointing at a garbage host. A colon form whose first two segments are
  `host:digits` now wins over the `'@'` heuristic.
- **Silent port substitution (P-03).** An explicitly out-of-range port (`99999`, `0`) was
  silently replaced with the default — the operator inserted a typo and got a "working"
  proxy on the wrong port. Out-of-range digits now raise `ValueError`; bulk import and
  mass-generate skip the broken line with a report instead of killing the batch, and the
  PUT merge path keeps the stored proxy (merge, never destroy).
- **`#rotation=` separator (P-04).** Only a literal `#http` was recognised, so the common
  `host:port#rotation=http://…` spelling fell through and the rotation tail was mis-parsed
  as credentials — destroying host, port and rotation at once. `#rotation=`/`#rotate=`/`#url=`
  are recognised, and the port now survives the split (it used to degrade to 8080).
- **Trailing separator (P-05).** `host:1080|` left the pipe in the port segment ("1080|"),
  silently degrading the port to the default; trailing `|`/`#` are now stripped.

### Race conditions (hunt round 4, landed post-v1.14.0)

- **Process-monitor status race (R-01).** The monitor's check-then-act (`get` a RUNNING
  profile, then `update` the whole object) had a window: a relaunch landing between the
  check and the write was clobbered — the profile said STOPPED while its fresh browser was
  alive, and the GUI could double-launch the same user-data-dir (Chrome profile-lock
  errors). Status transitions now go through `transition_status_if`, an atomic
  compare-and-set pinned to the pid the monitor OBSERVED as dead: a relaunch with a new pid
  can never be marked stopped by a stale death observation.
- **Upload-cancel race (R-02).** `cancel_all()` marks every in-flight job 'canceled' from
  another thread while the batch loop is parked on an await; the loop's next unconditional
  `job.status = ...` overwrote the cancel verdict and kept going — the GUI flipped from
  'canceled' back to 'launching', and a browser could launch AFTER the cancel sweep had
  already passed. Every non-terminal job transition now goes through a cancel guard
  (`_set_job_status`): a canceled job stays canceled, and the pre-launch guard skips the
  browser launch entirely.

### Concurrency & storage (hunt round 3, landed post-v1.14.0)

- **Cross-process lost update (C-01).** Two ProfileManager instances over one
  `profiles.json` (GUI open + CLI `profile create`, two windows, a script) silently erased
  each other's work: instance A saved last and clobbered every profile instance B had
  written since A's read. The JSON backend now remembers the store state (mtime+size) it
  last saw; when a save detects a foreign rewrite it reloads the on-disk state and merges
  unknown ids before writing — with a delete-tombstone set so a merge never resurrects a
  profile this instance deliberately deleted (an explicit re-create clears the tombstone).
  Thread-level concurrency was verified loss-free under a 4×20 hammer.
- **The SQLite twin of the same bug (C-05).** `save_all` used to `DELETE FROM profiles` and
  re-insert the caller's snapshot — a second connection (another window/process) lost
  everything it had committed since our load. `save_all` now upserts only the snapshot's
  rows and deletes just the ids this instance previously loaded; rows that appeared after
  our load are foreign work and survive. Ids tombstoned in the shared `meta` table are
  skipped (a delete by another process wins over our stale snapshot), and an explicit
  re-create clears the tombstone (`forget_deleted`, mirroring the JSON backend contract).

### Bundle & cookie round-trip (same hunting round, landed post-v1.14.0)

- **Hostile bundle entries (H-12).** `data/CON.txt` / `data/NUL.bin` (Windows device
  names) were silently swallowed during extraction while the bundle reported success —
  data lost with an "imported" checkmark; a trailing dot/space entry (`trailing. `)
  produced an on-disk file whose name no longer matched its archive entry. Every `data/`
  entry name is now validated up front (reserved device stems, trailing `.`/` `,
  control characters) and the bundle is rejected with a precise message before anything
  is written; a rejection leaves no partial directory.
- **`cookies.json` shape (H-12b).** A bundle whose `cookies.json` was a JSON *object*
  (not an array) was imported happily: the file was written through as-is, the profile
  then silently lost its cookies on load (the reader expects a list). Non-list
  `cookies.json` now rejects the bundle.
- **Netscape tabs (H-10).** A tab inside a cookie name/value is unrepresentable in the
  tab-separated Netscape format — the export used to emit a row the parser reads back
  mangled. Such cookies are now skipped with an explicit `# SKIPPED` marker line instead
  of being silently corrupted.

### Cluster signatures (the farm tells — fixed first)

- **Window position (F-01).** Every profile opened at the pixel-identical `40,40`;
  real users drag windows differently. Now randomized per launch inside the spoofed screen.
- **History seeding (F-02).** The pool held 25 hard-coded URLs and every seeded profile
  carried (nearly) the same host-set — a one-line cluster signature in Chromium history
  forensics. The pool is now 110 URLs with a popular core (sites every real machine has)
  and a long tail that makes each profile's host-set unique.
- **Media devices (F-04).** All profiles reported the same `Microphone (High Definition
  Audio Device)` + `HD WebCam Pro` labels — `enumerateDevices()` exposes kind+label even
  without permission. Devices now come from realistic pools (8 mics, 6 speakers, 8
  cameras; ~8% of profiles have no webcam at all, like real desktops).
- **Battery (F-19).** A farm of 100 permanently-charging, always-full laptops is a
  statistical outlier. States now vary: plugged-in (mostly full), draining on battery,
  and charging from low — with realistic times.

### Fingerprint surface

- **Canvas noise (F-03).** `toDataURL`/`toBlob` mutated only a 16×16 corner — 99% of the
  canvas hash stayed native. The full surface is perturbed now.
- **WebGL (F-06).** `getParameter` spoofed ~5 constants of the ~50 that fingerprinters
  pull; `WEBGL_debug_info` (the extension object) leaked the host GPU entirely. ~25
  constants now match a coherent desktop-GPU profile and the extension getter is wrapped.
- **matchMedia (F-07).** `prefers-color-scheme` / `reduced-motion` / DPR reported the
  host; a dark-mode host under a light profile was a one-call tell. All pinned to the profile.
- **AudioContext (F-08).** `sampleRate` / `baseLatency` / `numberOfChannels` depend on the
  host sound card and are classic audio-fingerprint inputs — now pinned per profile.
- **Intl (F-15).** Only `timeZone` in `resolvedOptions()` was spoofed; `NumberFormat` /
  `DateTimeFormat` still formatted with the host locale. Full locale consistency now.
- **plugins/mimeTypes (F-12).** Not spoofed at all — an empty or short array is a
  headless/automation tell. The exact desktop-Chrome shape (5 PDF entries, 2 mimes each,
  proper array prototypes) is emulated.
- **performance.now() (F-16).** The native timer carries host-scheduler entropy and
  correlates every profile on the same machine; a per-profile sub-100us jitter decorrelates.
- **Speech voices (F-20).** Three voices on "Windows" is not a machine anyone owns. Pools
  now match real distributions (Win 12, macOS 12, Linux 8) with a seeded per-profile subset.

### Automation tells

- **CDP binding (F-05).** A static `window.__nse_ev` was a dictionary-lookup tell shared
  by every profile of the product. The binding name is now randomized per profile and the
  sync client is rendered as a template with that name.
- **Puppeteer flag (F-17).** `--disable-blink-features=AutomationControlled` never
  affected regular Chrome and only marked the argv as automation tooling — removed;
  `navigator.webdriver` is spoofed in the stealth layer instead.
- **DevTools port probe (F-18).** The page-side fetch shield whitelisted `:8899` as a
  substring and left the profile's own DevTools endpoint reachable (`/json/version`
  answers). Every loopback port except the API is now blocked; the CDP port is baked
  into the generated stealth source.

### Network & freshness

- **GREASE brands (F-09).** `Not(A:Brand;v=99` was hard-coded regardless of the browser
  version; real Chrome keys the GREASE version to the major. Now versioned + brand varies.
- **UA pool (F-10).** The pool shipped Chrome 130–133 — a version share that no longer
  exists in the wild is suspicious by itself. The pool spans the current stable channel
  (136–142); the runtime re-pin to the installed build still applies.
- **TZ/IP cross-check (F-11).** A Tokyo profile exiting from a German IP is a one-request
  tell; the proxy check now records `timezone_mismatch` on the health result.
- **Teleport clicks (F-13).** Synchronizer-mirrored clicks landed without a prior mouse
  move — a behavioural-ML signature. A 5-step interpolation trajectory precedes every click.
- **HTTP geo lookup (F-14).** The geo check ran over plain HTTP through the proxy, so the
  intermediary could rewrite the answer feeding the profile. Moved to HTTPS (`ipwho.is`),
  same hostile-payload sanitising contract.

## v1.13.0 — Reliability & Anti-Detect Cleanup (2026-10-14)

Suite: **985 passed, 5 deselected** (990 collected; 0 `xfail`). `ruff check`,
`ruff format --check` and `mypy nazak` clean. The opt-in **live Chromium smoke
job ran for the first time and is green** (real-browser stealth + XSS probes).

- **Thread-safe browser registry (F1).** All six launcher state dicts
  (processes, pids, CDP ports/WS, injectors, forwarders) are mutated by the GUI
  thread, TaskBridge workers, the API pool and the process monitor at once, and
  `is_profile_running()` does multi-step read-then-pop sequences that could
  silently drop a pid and leak a Chrome process. One `RLock` now guards every
  access; `tests/test_launcher_registry_concurrency.py` hammers stop/is_running
  from four threads and pins the invariants.
- **DevTools polling instead of `sleep(4)` (F2).** New async
  `BrowserLauncher.wait_for_cdp()` returns as soon as `DevToolsActivePort`
  appears (or the assigned port answers `/json/version`): the fixed 4 s pause
  after launch wasted time when CDP was up in 0.5 s and raced a slow disk. The
  upload queue and the GUI autopost task use it; a CDP timeout now fails the
  job loudly AND sweeps the launched browser instead of leaking it.
- **Swallowed failures now leave a trace (F3).** Audited every bare
  `except Exception: pass` (41 suspicious of 121). Business-level swallows now
  log: a corrupt profile record skipped from `profiles.json` (with the dropped
  id), an unreadable cookie payload, a failed SQLite commit-on-close, the
  "why no URL" case after a published upload. Best-effort cleanup keeps its
  silent pass on purpose.
- **Frozen-build contract tests (F4).** Every `nazak/*.py` module must be
  reachable from `nazak/main.py` through static imports — a dynamically
  imported module would be silently missing from the frozen exe. The walk
  found one real orphan: `gui/views/secrets_mode_card.py`, a leftover
  superseded by the inline SettingsView card, imported nowhere — removed.
- **Timezone fallback sanity (F5).** Without tzdata, `calculate_tz_offset`
  fell back to a static table that could return a winter offset in summer —
  now logged as a warning, and an unknown zone falls back to UTC (0) instead
  of an arbitrary America/New_York (+300).
- **One shared secret masker (F6).** `mask_proxy_dict` (CLI) and
  `_mask_proxy_for_api` (API) implemented the same masking twice, and each
  had a gap the other had closed. Both now delegate to
  `nazak.core.secret_masking` (positional password masking for URL and colon
  forms); `tests/test_secret_masking.py` pins the contract and asserts the
  surfaces cannot drift apart.
- **Auto-login viewport from the fingerprint (F7).** The standalone
  auto-login flow hardcoded 1280×800 while the stealth layer spoofed the
  profile's screen metrics — window size contradicted `screen.width`, a
  one-line consistency tell. The viewport now comes from the fingerprint.
- **Synchronizer stop contract pinned (F8).** `stop_session()` already joined
  the pump thread (Playwright objects are thread-affine); two contract tests
  now guard the join and the restart path so it cannot regress.
- **Live Chromium smoke ran (F9).** The opt-in `live-browser-smoke` CI job
  executed for the first time and passed: real Chromium launches with the
  stealth layer applied, synchronizer replication and dashboard XSS probes.

## v1.12.3 — All 18 Documented Bugs Fixed, Zero xfail (2026-10-13)

Suite: **969 passed, 5 deselected** (974 collected; **0 `xfail`** — every previously documented
open bug is now fixed). `ruff check`, `ruff format --check` and `mypy nazak` clean.

The 18 bugs were found by the coverage-driven hunt (v1.12.0) and kept as `xfail` tests with
exact repros; this pass closed every one of them:

**Anti-detect critical:**
- `POST /api/profiles/test-proxy` silently downgraded malformed proxy strings to a DIRECT
  connection and reported a healthy local link while the operator believed traffic was proxied
  (real-IP exposure). Malformed input now answers 400; `direct` stays an explicit choice.
- `check_proxy_health` crashed with `ValueError` on SOCKS4 (a supported ProxyType) instead of
  returning a result; it now reports a clear "socks4 transport unsupported by httpx" status.
- Store switching lost profiles: created in `json` mode after a one-shot SQLite migration, a
  profile vanished when switching back to `sqlite`. The backend now runs an incremental JSON
  catch-up guarded by **deletion tombstones**, so nothing is lost on switch AND deletions made
  in sqlite mode are never resurrected from the stale JSON copy.

**Feature-breaking:**
- `build_oauth_auth_url` did not percent-encode the CSRF `state`, so any state containing
  `+`/`&` failed the callback comparison (and `&` injected extra query parameters).
- `parse_netscape_cookies` truncated values on runs of 2+ spaces, stripped trailing spaces and
  silently dropped empty-value cookies; `cookies_to_netscape` also stripped value whitespace.
  The round-trip is now byte-faithful.
- `generate_warmup_urls` (and the `google_search` step) interpolated raw query text into the
  Google URL — `&` split the query. Now `quote_plus`-encoded.
- `POST /api/cookies/bulk-export` accepted `format="netscape"` but silently returned JSON.
- `POST /api/synchronizer/start` answered `200 active` for an empty worker list and for
  non-existent master/worker ids (the CLI refuses both). Now 400.
- Batch cancel mid-flight: `cancel_all()` marked a job `canceled`, then the failure branch
  overwrote it with `failed` — the same user action produced different states depending on
  timing. A cancel now stays `canceled` with no error set.

**CLI agent contract (exit codes / honesty):**
- `profile batch-stop` reported "stopped: 1" for non-existent ids (exit 0); single `stop`
  correctly said "not found". Now only real profiles are counted; missing ones are reported.
- `--profiles all` (documented in help) was a no-op; now expands like `--all`.
- `profile clear-cache <bad-id>` leaked a `ValueError` as exit 4 instead of a usage error (2).
- `profile launch --url file://...` answered exit 4 (conflict) instead of usage (2); the URL
  is now validated before the launcher is reached.
- `scenario run --scenario-file <missing/garbage>` leaked `OSError`/`JSONDecodeError` as
  exit 4; now a clean usage error (2).
- `sync navigate file:///... javascript:...` navigated worker browsers to disallowed schemes
  and still reported success; the URL is now validated with the same allow-list as launch.

**Found by CI while fixing the above:**
- `upload_queue` froze the uploader classes with a from-import, making every
  `patch("nazak.core.youtube_uploader.YouTubeUploader")` a **silent no-op** — tests ran the
  real uploader. Classes are now resolved late-bound with a snapshot of the originals, so a
  patch on either module wins.

## v1.12.2 — Anti-Detect Hardening (Behaviour, Consistency, Network) (2026-10-13)

Suite: **951 passed, 5 deselected** (974 collected at release time; the 18 `xfail`-marked
open bugs listed here were fixed in the next pass — see the v1.12.3/v1.13.0 entries above).
`ruff check`, `ruff format --check` and `mypy nazak` clean; CI green on all 12 jobs
(Windows + Ubuntu × Python 3.10–3.13, each with a SQLite-backend leg).

Four real anti-detect gaps, each fixed with regression tests:

- **Behaviour — human cursor.** `HumanCursor.move_to` always converged monotonically on a
  symmetric cosine ease — a bot signature. Aimed moves (≥60 px) now overshoot the target and
  settle back with 1–2 micro-corrections (~65% of moves, magnitude proportional to distance),
  and the speed profile is asymmetric (`1 − (1−t)^2.2`: fast attack peaking at t ~ 0.3, long
  tail). New suite `tests/test_human_cursor.py` pins the overshoot rate, the peak position and
  the absence of teleport jumps.
- **Consistency — DST-honest timezone offsets.** The random fingerprint path copied the static
  table offset, so half the year a profile carried e.g. `Europe/Berlin` with −60 while the real
  current offset (and the injected `getTimezoneOffset`) is −120. Generation now always resolves
  the current offset through zoneinfo, and `tzdata` is declared explicitly: zoneinfo has no IANA
  database on Windows, so without the wheel the DST resolution silently fell back to the static
  table (caught by CI, not locally — Linux carries system tzdata).
- **Network — trickle-ICE leak.** The SDP sanitizer covered `createOffer`/`setLocalDescription`
  only, so candidates delivered via trickle-ICE (`onicecandidate`/`addIceCandidate`) and the
  answering side (`createAnswer`) leaked host addresses. Both are now scrubbed with the same
  `sanitizeSdp`, and the `RTCIceCandidate` constructor neutralises host candidates at
  construction.
- **Noise freshness.** Canvas, audio and rect jitter restarted their deterministic pattern on
  every read, so two reads of the same surface returned identical noise minus a constant — a
  checker diffs them and the noise cancels. All three now re-derive per-call state (LCG
  re-seeded from the profile seed plus a call counter), staying deterministic for the profile
  but varying per read. New suite `tests/test_noise_freshness.py`.

Also fixed along the way (found by CI, not locally):

- **`mass_generate` was O(n²) on writes.** Each of the up to 200 generated profiles went
  through `create()`, which rewrites the whole `profiles.json`; on a slow CI disk the batch hit
  the 30 s test timeout. The batch now registers profiles in memory and persists the store
  **once** (measured: 200 profiles in 0.05 s instead of 30+ s).

## v1.12.1 — Security Fix Release (2026-10-12)

Patch release over v1.12.0. **The v1.12.0 tag does not contain the security fixes below** —
they landed on `main` after the tag — so everyone running v1.12.0 binaries should upgrade.

Fixed (found by the coverage-driven bug hunt, each with a regression test):

- **Proxy password leaked through the API.** `_mask_proxy_for_api` replaced the first substring
  equal to the password, so `password="pw"` inside username `pworker` produced
  `http://***orker:pw@host` in `GET /api/profiles` and `/v1.0/browser_profiles`. Masking is now
  positional (the userinfo segment), not a substring search. The CLI had the mirror-image gap:
  only `user:pass@host` was masked, so the documented `host:port:user:pass` form printed the
  password in `raw`.
- **Stored secrets destroyed on update.** `PUT /api/profiles/{id}` with a notes payload that
  merely omitted `account_password`/`totp_secret` deleted them; echoing the API's own `"***"`
  mask overwrote any stored secret longer than 8 characters. Both paths now preserve stored
  secrets unless a genuinely new value is supplied.
- **SQLite migration resurrected deleted profiles.** The JSON→SQLite import re-ran whenever the
  table was empty, so deleting every profile brought the fleet back from the retained
  `profiles.json`. The migration is one-shot, tracked by a `json_migration` marker written in
  the same transaction as the rows.
- **HTTP 500 from a non-ASCII API key.** `hmac.compare_digest` raises `TypeError` on non-ASCII
  `str`, turning a clean 401 into an unhandled 500 — the token comparison now runs on UTF-8
  bytes.
- **SSRF filter bypass via IPv4-embedded IPv6.** NAT64 (`64:ff9b::a9fe:a9fe` = 169.254.169.254)
  and IPv4-compatible (`::7f00:1`) spellings passed `is_global`; the rotation gate now also
  rejects `is_reserved` and the `::/96`, `::ffff:0:0/96`, `64:ff9b::/96`, `64:ff9b:1::/48`,
  `2002::/16`, `2001::/32` ranges.
- **`/static` bypassed the whole local-only guard.** Static assets still skip the API token
  check (the dashboard fetches them keyless), but the local-host and cross-site checks apply.
- **Windows reserved device names as profile ids.** `NUL`, `CON`, `COM1`, `NUL.mp4` mapped to
  devices instead of directories, silently discarding writes — now rejected with 400.
- **UNC/device paths promoted to https URLs** by `sanitize_launch_url` instead of refused.
- **`find_ffmpeg` could execute a CWD binary** (relative WinGet shim when `LOCALAPPDATA` unset);
  **`find_chrome_executable` picked the oldest cached Chromium** (lexicographic revision sort).
- **TaskBridge double-execution** on `TypeError` bodies and swallowed async exceptions.
- **Unbounded `POST /api/profiles/bulk-import`** (1 MB body ≈ 100k profiles) now capped at 500
  lines; **`clear-cache` 404s** for unknown profiles; **bundle import accepts explicit directory
  entries**; **blank cookie-import key** no longer targets an arbitrary profile; **`@file`
  input strips the UTF-8 BOM**.
- **CI fix:** the security-fuzz suite subclassed `ssl.SSLContext` for its fake TLS context so
  the gate is green on Python 3.10/3.11 as well as 3.12/3.13.

Suite: **941 passed, 5 deselected** (964 collected; 18 `xfail`-marked open bugs, listed in the
v1.12.0 entry below); `ruff check`, `ruff format --check`, `mypy nazak` clean; CI green on all
12 jobs.

## v1.12.0 — Structural Refactor (P0) & Platform Hardening (P1) (2026-10-12)

No behaviour change on default settings. `profiles.json` on-disk format is unchanged; all
`nazak.api.server.*` imports and `patch()` targets keep working; GUI signals keep their names.

### P0 — decompose the monoliths

- **API monolith split.** `nazak/api/server.py` (1792 lines) is now a thin composition root
  (singletons, guard, `app`, router mounting, WebSocket). Endpoints moved verbatim into
  `nazak/api/routers/` (`system`, `profiles`, `automation`, `proxies`, `cookies`, `warmup`,
  `synchronizer`, `autopost`); request bodies into `nazak/api/schemas.py`; Host/Origin/token/CSP/
  masking/SSRF-pinning perimeter into `nazak/api/security.py`; WS hub into `nazak/api/realtime.py`;
  lazy singleton accessors into `nazak/api/deps.py`. See
  [API reference § Code Map](docs/API_REFERENCE.md#-code-map--where-each-api-area-lives-p0-layout).
- **ProfileManager split + SQLite opt-in.** `nazak/core/profile_manager.py` (1195 lines) is now a
  facade over `nazak/core/profiles/` (`store_json`, `store_sqlite`, `service`, `bundles`, `files`,
  `merge`, `constants`, `presets`). JSON backend keeps atomic tmp+rename writes, corrupt `.bak`
  recovery and rotating `.bak.N` backups. New `SqliteProfileBackend` (`profiles.db`, WAL,
  single-row `save_one`/`delete_one` upserts, `VACUUM`, one-shot JSON→SQLite migration with
  `profiles.pre-sqlite.<ts>.bak` kept, never deleted). Selected by `NAZAK_PROFILE_STORE=json`
  (default) / `sqlite` (opt-in). Details and rollback:
  [API reference § Storage Backends](docs/API_REFERENCE.md#-profile-storage-backends--json-default--sqlite-opt-in)
  and [CLI reference § 5b](docs/CLI_REFERENCE.md#5b-profile-storage--json-default-and-sqlite-opt-in).
- **TaskBridge.** `nazak/gui/task_bridge.py` owns one `QThread` per bridge (busy → `RuntimeError`,
  cooperative `cancel()`, Qt signals, headless inline fallback); Qt-free business logic lives in
  `nazak/gui/tasks.py`; `nazak/gui/workers.py` keeps the same worker/signal names as adapters.
- **Fix along the way.** Rotation-URL pinned opener now disables env/system proxies
  (`ProxyHandler({})`): previously a system proxy (e.g. `127.0.0.1:10809`) silently routed the
  SSRF-pinned fetch through a middlebox, defeating the pinning.

### P1 — platform hardening

- **No import-time filesystem side effects.** `nazak/config.py` no longer creates the data tree on
  import; the new idempotent `ensure_data_dirs()` is called by real entry points (`nazak/main.py`,
  the API composition root, the CLI helpers and the GUI launcher). A test spawns a fresh
  interpreter with a redirected `NAZAK_DATA_DIR` and proves `import nazak.config` touches nothing.
- **Bounded logs.** The windowed (no-console) build replaces `sys.stdout`/`sys.stderr` with a
  size-rotated stream (5 MiB × 3 backups) instead of appending to the log file on every write.
- **Dependency drift is impossible.** `tests/test_p1_platform_hardening.py` parses
  `pyproject.toml` and `requirements.txt` and fails when a package exists in only one of them
  (`pyproject` is canonical; `requirements.txt` is what the image installs).
- **Container hardening.** The image is multi-stage (`builder` → `runtime` with a prepared
  virtualenv and Chromium), runs as unprivileged `nazak` (uid/gid 10001), declares a
  `HEALTHCHECK` probing `/api/system/info`, and forwards `NAZAK_PROFILE_STORE` through
  `docker-compose.yml`. Release packaging (`build_exe.py`, `installer.iss`) now also strips
  SQLite artefacts (`profiles.db*`, `profiles.pre-sqlite.*`).
- **CI gates.** New `security-audit` job: advisory `pip-audit` over the requirement set plus a
  blocking `bandit -ll` SAST pass with an explicit, documented skip list (`[tool.bandit]` in
  `pyproject.toml`). The test matrix enforces a coverage floor of **65 %** (measured baseline
  69 %) and then re-runs the backend-agnostic API/store suites with `NAZAK_PROFILE_STORE=sqlite`,
  so the whole request path is exercised against `profiles.db` as well (the backend is not a
  job-wide dimension: the suites that assert JSON-file internals stay on the default leg).
  A new opt-in `live-browser-smoke` job caches the Playwright browsers for `pytest -m live`.

### Tests & docs

- New suites: `tests/test_p0_api_split.py` (routes/exports/handler identity),
  `tests/test_p0_sqlite_store.py` (roundtrip, migration, upsert, corrupt-JSON survival,
  bare-list format), `tests/test_p0_task_bridge.py` (inline sync/async, busy-guard, cancel,
  error, progress), `tests/test_p1_platform_hardening.py` (import purity, log rotation,
  dependency drift, container and CI contracts).
- Suite: **941 passed, 5 deselected** (964 collected; 18 of the selected tests are
  `xfail`-marked, documenting the open bugs listed below); `ruff check`, `ruff format --check`
  and `mypy nazak` clean. CI: all 12 jobs green (lint, mypy, security audit, and the 8
  OS/Python matrix legs, each with a SQLite-backend leg).
- Documentation translated to English throughout (`docs/*.md`, `CHANGELOG.md`), plus new
  [API reference § Operations & Hardening](docs/API_REFERENCE.md#-operations--hardening-p1) and
  a rewritten `docs/CLI_REFERENCE.md` § 5b/5c. User-facing CLI help text stays Russian by
  design (English flags/JSON keys), as documented in the CLI reference.

### Bug hunt: 150 new tests, 33 real defects found, 17 fixed here

A coverage-driven deep pass (~150 new tests across six suites:
`test_storage_backends_deep`, `test_api_routers_deep`, `test_security_perimeter_deep`,
`test_services_and_parsers_deep`, `test_runtime_and_cli_deep`, `test_cli_deep`, plus
`test_cli_system_deep` and `test_bugfix_regressions`) found 33 reproducible defects. Fixed in
this release:

- **Proxy secrets leaked in API and CLI output.** `_mask_proxy_for_api` replaced the first
  occurrence of the password string, so `password="pw"` inside username `pworker` produced
  `http://***orker:pw@host` — the real password stayed readable in `GET /api/profiles`. The CLI
  masker had the mirror-image gap: only `user:pass@host` was masked, so the documented
  `host:port:user:pass` form printed the password in `raw`.
- **Stored secrets destroyed on partial updates.** `PUT /api/profiles/{id}` with a notes payload
  that merely omitted `account_password`/`totp_secret` deleted them; a client echoing the API's
  own `"***"` mask overwrote a stored secret longer than 8 characters.
- **JSON→SQLite migration resurrected deleted profiles.** The migration re-ran whenever the table
  was empty, so deleting every profile brought the whole fleet back from the retained
  `profiles.json`. It is now one-shot, tracked by a `json_migration` marker written in the same
  transaction as the imported rows.
- **HTTP 500 from a non-ASCII API key.** `hmac.compare_digest` raises on non-ASCII `str`, so a
  hostile `X-API-Key` header (or a non-ASCII operator token) turned a 401 into an unhandled 500;
  the comparison now runs on UTF-8 bytes.
- **SSRF filter bypass via IPv4-embedded IPv6.** NAT64 (`64:ff9b::a9fe:a9fe` = 169.254.169.254)
  and IPv4-compatible (`::7f00:1`) spellings passed `is_global`; `_rotation_target` now also
  rejects `is_reserved`, `::/96`, `::ffff:0:0/96`, `64:ff9b::/96`, `64:ff9b:1::/48`, `2002::/16`
  and `2001::/32`.
- **`/static` bypassed the whole local-only guard** (Host, Origin, Sec-Fetch-Site and token).
  Static assets still skip the token check (the dashboard fetches them without a key), but the
  local-host and cross-site checks now apply.
- **Windows reserved device names accepted as profile ids** (`NUL`, `CON`, `COM1`, `NUL.mp4`):
  such an id maps to a device, not a directory, so writes were silently discarded.
- **UNC/device paths were "promoted" to https URLs** by `sanitize_launch_url` instead of being
  refused, breaking its documented allow-list.
- **`find_ffmpeg` could execute a binary from the current directory**: with `LOCALAPPDATA` unset
  the WinGet shim path became relative and resolved against the CWD.
- **`find_chrome_executable` picked the oldest cached Chromium** (lexicographic sort put
  `chromium-907` above `chromium-1200`); it now compares revision numbers.
- **TaskBridge ran a task twice** when its body raised `TypeError` (duplicate uploads) and
  swallowed exceptions from async tasks started inside a running loop.
- **Unbounded `POST /api/profiles/bulk-import`** created one profile per line with no cap
  (1 MB of proxy lines ≈ 100k profiles); the endpoint now enforces 500 lines, matching
  `MAX_PROFILE_IDS`.
- **`clear-cache` reported success for unknown profiles** (200/exit 0 instead of 404/1).
- **Bundle import rejected archives with explicit directory entries** (what `zip`,
  `shutil.make_archive` and `ZipFile.mkdir` produce) because the directory entry was extracted as
  a file.
- **A blank cookie-import key silently targeted an arbitrary profile** (the empty string matched
  every profile through the substring fallback).
- **UTF-8 BOM in `@file` input** corrupted the first record (Notepad's default encoding); input
  files are now read as `utf-8-sig`.

These were kept open and documented as `xfail(strict=False)` with exact repros (18 tests)
for one release — `build_oauth_auth_url` state encoding; `parse_netscape_cookies` whitespace
fidelity; `check_proxy_health` on SOCKS4; `generate_warmup_urls` query encoding; mid-flight
batch cancel; `bulk-export` netscape; `synchronizer/start` validation; `test-proxy` DIRECT
degradation; and the CLI exit-code classes. **All 18 were fixed in the following pass** —
see the v1.13.0 entry at the top of this changelog.



### SQLite default-switch decision (recorded, not yet executed)

`json` stays the default in this release. Switching the default to `sqlite` is deferred until
all gates pass: (1) one release soak of opt-in `sqlite` with no migration/data-loss reports;
(2) CI green on both backends across the full matrix; (3) a measured mass-generate/import
comparison on 200 profiles; (4) documented rollback drill (unset → JSON resumes, `.bak` kept).
Then: flip `backend_for()` default to `sqlite`, keep `json` as opt-out for one more release,
and announce in this changelog. Until then, `sqlite` is supported but opt-in.

## v1.11.0 — Round-3 & Round-3b Audit Remediation (2026-10-06)

Two audit passes over the whole product: the first covered the CLI/agent surface, publication
honesty, the local API perimeter, warmup and Docker; the second deliberately went into the code
the first one had not read — the dashboard HTML and its font dependencies, the whole stealth-JS
generator, the CDP injector loop, the synchronizer, `cli_cmds/automation.py`, the GUI dialogs,
`nazak/tools/*`, the release build, bundle import and every API request model. 13 commits. Every
confirmed finding was fixed; the audit reports themselves were later removed from the repo
once all their items landed here.

Test suite: **725 collected** (3 `live` tests deselected by default), `ruff check`,
`ruff format --check` and `mypy` (with **no** suppressed error codes) clean. 56 new regression
tests. Verified on a real Docker engine, in a real Chromium (dashboard XSS with a
differential control) and on the published release artifact (ZIP hash matches
`SHA256SUMS.txt`, no runtime `data/` inside).

### Security — strict CSP for the dashboard (round-3c)

The CSP shipped in v1.11.0 had to keep `script-src 'unsafe-inline'` because the dashboard was
built from 58 inline `on*` attributes, and a real-browser check proved that such a policy does
**not** stop the dashboard XSS. That refactor is now done:

- **All 58 inline handlers replaced by `data-action` + one delegated listener**
  (`DELEGATED_ACTIONS` in `nazak/web/app.js`, 42 distinct actions). `click`, `change` and `input`
  bubble to a single document-level dispatcher; parameters travel in `data-*` attributes and are
  read only from there; unknown actions are reported, not executed. `index.html` no longer contains
  a single `on*=` attribute, and `node --check` validates the bundle.
- **`script-src` is now strictly `'self'`** — no `'unsafe-inline'`, no `'unsafe-eval'`. The policy
  keeps `object-src 'none'`, `base-uri 'none'`, `form-action 'self'` and `frame-ancestors 'none'`.
  `style-src` still allows inline styles (≈62 inline `style=` attributes remain; CSS injection is
  not script execution) — that remainder is documented in `server.py` and in the API reference.
- **Verified in real Chromium** (`tests/live/test_dashboard_ui_smoke_live.py`): a full click-through
  of the dashboard produces zero page and console errors, and a differential control proves the
  refactor — an inline handler injected straight into the DOM executes on a plain page but
  **not** on the dashboard.

### Fixed — dashboard WebSocket / Origin on custom ports (round-3c)

The new browser test also caught a real perimeter bug: the Origin check compared the request
against a fixed port list `{8899, 3000}` that was only populated by `configure_local_access()`
from `main.py`. Serving the app any other way (`uvicorn nazak.api.server:app`, gunicorn,
embedding, tests) left the port unregistered, and since a **WebSocket handshake always sends
`Origin`**, the dashboard's live updates were rejected with 403 — as were all its `Origin`-bearing
POSTs. Unit tests on `TestClient` never saw it because `TestClient` sends no `Origin`.

`_origin_matches_request()` now accepts a loopback Origin that is either in the CORS whitelist
(the deliberate dev-server case) **or** matches the request's own `Host` (same-origin on any port).
Foreign origins, `null`, suffix-spoofed hosts (`127.0.0.1.evil.com`) and a local page on an
unlisted, non-matching port are still refused. Covered by `tests/test_api_origin_and_ws.py`
(19 tests, including a real WebSocket handshake on a random port).

### Security — second audit pass (round-3b)

Second pass covered the areas the first one had not read: the dashboard HTML/fonts, the whole
stealth-JS generator, the CDP injector loop, the synchronizer, `cli_cmds/automation.py`,
the GUI dialogs, `nazak/tools/*`, the release build (`build_exe.py`/`installer.iss`), bundle
import and every API request model. Findings, evidence and verification: §11 of the audit report.

- **Page→browser action injection closed (`Runtime.addBinding`).** The binding was installed for
  every attached session and the handler checked only the binding name, so any script in the
  master page — including a third-party ad iframe — could feed gestures that the synchronizer
  replayed as clicks/keys/typing in **other profiles'** logged-in browsers. Events are now accepted
  only from the main-world context of the top frame of a top-level page, capped at 4 KiB, rate
  limited (60/s, burst 120) and parsed off the CDP read loop.
- **Non-finite numbers cannot reach the stealth layer.** `json.loads` accepts `Infinity`/`NaN` and
  pydantic accepted them by default, so `device_pixel_ratio: Infinity` was stored and rendered as
  the Python literal `() => inf` (ReferenceError on every `window.devicePixelRatio` read, and a
  loud tamper signal), while `audio_noise_seed: NaN` silently disabled the audio-noise shield.
  Models now use `allow_inf_nan=False`, the generator formats floats through `_js_number()`, a
  hostile geo response is sanitized (`_finite_or_none`/`_safe_text`/`_safe_timezone`), and a
  non-finite body returns a serializable 422 instead of a 500.
- **Bounds on every request model** (`Field(ge/le/max_length/pattern)`) plus matching service-level
  clamps: `mass-generate count 1..200` (measured: unbounded `count` is O(n²) in `profiles.json`
  rewrites), `autopost delay_seconds 0..3600` (unbounded value held `is_running` for years),
  synchronizer delays/jitter, `cols 1..8`, `cdp_port`, `max_concurrency`, profile-id lists and
  text fields. Lower bounds that previously produced the endpoints' 400 contract were left intact.
- **Archive limits.** `.nazak` bundle import and cookie-ZIP parsing had no caps (measured: a 100 KiB
  archive wrote 100 MiB to disk). Entry-count, per-entry and total limits are now enforced, and a
  refused bundle leaves no half-extracted directory behind.
- **Release artifacts no longer carry runtime `data/`.** The build smoke-tests the freshly built
  exe, and the frozen app keeps its data next to the executable, so `data/profiles.json`,
  `data/profiles/`, `data/logs/`, `data/extensions/` ended up inside both the release ZIP and the
  installer — the very directory that holds plaintext passwords and 2FA seeds in `plain` mode.
  `sanitize_app_data()` strips them before packaging (`data/assets` is restored for the icon) and
  the installer excludes them as a second layer.
- **Security headers + partial CSP.** `/` was served with no headers at all. Responses now carry
  `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `X-Frame-Options: DENY`,
  COOP/CORP, `Permissions-Policy` and a CSP with `object-src 'none'`, `base-uri 'none'`,
  `form-action 'self'`, `frame-ancestors 'none'`; API responses are `Cache-Control: no-store`
  (cookie exports must not land in the disk cache). `script-src` still needs `'unsafe-inline'`
  because the UI has 58 inline handlers — verified in a real browser that this CSP alone does
  **not** stop the XSS; escaping remains the load-bearing defence. A strict CSP needs the
  `addEventListener` refactor.
- **GUI honesty.** Cache cleanup asks for confirmation and both `clear_profile_cache` and
  `save_profile_cookies` results are honoured (error instead of a false success); the batch cookie
  import shows the `failed` counter.
- **Predictable CDP ports removed** in the GUI autopost worker (`9350 + idx` → `get_free_port()`),
  which matters because CDP has no authentication.
- **No page-visible brand markers.** `window.__nazakShieldApplied`, `window.__nazakSyncInstalled`
  and the `__nazak_sync_event` binding told any anti-fraud script exactly which product was in use.
  They are renamed to neutral, non-enumerable properties/binding (`__nsi`, `__nse_c`, `__nse_ev`),
  and the injector applies the script once per `(session, loaderId)` document.

### Fixed — CLI / synchronizer

- **`scenario run` without `--wait` no longer lies.** It started a daemon thread and printed
  success, but `main.py` exits with `SystemExit`, so the thread died before doing anything
  (reproduced: exit 0, marker file never created). Background mode now spawns a detached process
  (survives the CLI exit) that logs to `data/logs/scenario_<timestamp>.log` and returns its pid;
  if the spawn fails the command reports an error and points at `--wait`.
- **The synchronizer tells the truth about a dead pump.** `time.sleep()` sat outside the per-event
  `try`, so a negative `--min-delay`/`min_delay_ms` raised `ValueError` (verified) and killed the
  pump thread while `session.active` stayed `True` — `get_status()` kept reporting an active
  session and `mirror_navigation` blocked ~110 s. Delays are clamped, the sleep is inside the
  `try`, the pump's `finally` deactivates the session and records `last_error`, navigation checks
  the pump thread first, and the event queue is bounded with a `dropped_events` counter.
- **`sync navigate` refuses non-http(s) URLs.** The URL went straight into `page.goto()`, so
  `file://`, `data:` and `javascript:` opened in the worker browsers (verified by execution);
  the API now rejects them with 422 and the service layer refuses them too.
- **`_ensure_worker_pages` checks the page cache before importing Playwright** — a pure
  optimisation that also turned the pre-existing env failure of
  `test_mirror_one_replicates_event_to_all_workers` into a pass.

### Fixed — web dashboard

- `e.message` in the diagnostics error path is escaped; the video link carries
  `rel="noopener noreferrer"`.
- The dashboard no longer loads Google-hosted webfonts: it works offline and does not phone a
  third party on every load. `styles.css` uses explicit system stacks
  (`Segoe UI Variable Text`, `Cascadia Mono`).

### Fixed — tools

- `nazak/tools/generate_brand_assets.py` wrote to the author's hard-coded `D:/nazak/data/assets`
  (outside the repo, or crashed) and stamped a stale `V1.3.0` into the banner; both now derive
  from the repository and the package version. The mass-generate dialog docstring matches its
  actual 1..100 slider range.


### Security — CLI / agent surface

- **`profile get` masks secrets by default.** The proxy password, `account_password` and `totp_secret` in `google.notes` no longer reach the agent's stdout/logs: output is masked (`***`, `ab...yz`), plaintext only with an explicit `--reveal` (or `NAZAK_REVEAL=1`). Previously `model_dump()` printed everything verbatim and the `mask_proxy_dict` helper was dead code.
- **`account totp` no longer lies.** The command called `decrypt_notes(reveal=False)` (the mask) and returned `{"success": true, "totp_code": "000000"}` with exit 0. The secret is now revealed through `reveal_notes()`, and `generate_totp_rfc6238()` raises `ValueError` instead of fabricating a code (its test was updated too).
- **`@file` and `--out` are no longer arbitrary filesystem access.** A misspelled `@path` is an input error (`exit 2`) rather than a silent substitution of the literal `"@path"` string into the parser; reads are capped at 16 MB and directories are rejected. `--out` does not overwrite an existing file without `--force`/`--yes`.
- **`account login --profile <id>` does not log into someone else's account.** Previously the match was a substring search over name/email, and on a miss the first Google profile was silently taken and a video was published. Now only an exact id/email matches; otherwise it stops without publishing.
- **The live TOTP code is no longer printed.** The `print(... {code} ...)` calls in `cli_auto_login_and_upload.py` and the code substitution into the `account_provisioner.automate_google_login` progress output were removed (in `--json` mode that stdout went to stderr — that is, into the agent/CI logs).
- **The legacy login flow no longer writes a fake MP4.** Instead of `b"DEMO_MP4_HEADER" + b"0"*1024`, the clip is generated through `core.video_uniquifier.generate_demo_clip()` (the same honest generator as in the API), and "PUBLISHED SUCCESSFULLY" is printed only when the video link is actually found.
- **Account passwords are revealed for login through `reveal_notes()`** (the dpapi/passphrase modes work), and notes are written back from the original (encrypted) JSON so that decrypted text never reaches disk.

### Fixed — status honesty

- **The Instagram uploader returns an error when a publication is unconfirmed.** The steps used to sit under `if is_visible()`, and on failure it returned `True` with a fabricated `https://www.instagram.com/`. Now confirmation is required (a post link or a success toast); otherwise `publish-uncertain`.
- **A retry after clicking "Publish"/"Share" is forbidden** (`core/publish_status.py`): a second run means a duplicate publication. `403` was also removed from the list of retryable errors (it is a block/refusal, not a network failure).
- **The queue no longer leaves "stuck" jobs and browsers behind.** An unexpected exception in a batch no longer leaves `status="uploading"` and a `RUNNING` profile: the job is marked failed and the browsers the queue started are closed. `cancel_all` does not kill sessions the queue did not open.
- **`normalize_upload_platform` is case-insensitive** (`"Instagram_Reels"` no longer ends up on YouTube).
- **Warmup:** an unknown action returns `False` (not "success"), `dwell`/`human_scroll`/`watch_youtube` are clamped in time, and navigation validates the URL scheme (`sanitize_launch_url`) and refuses `file://`.

### Security — API / deployment

- **The server refuses to start on a non-loopback host without `NAZAK_API_TOKEN`** (`enforce_exposure_policy`, called from `main.py` for the GUI and web modes). The local solo scenario (`127.0.0.1`) is unchanged: no token needed. Docker/compose now pass `NAZAK_API_TOKEN` and document that the published port is visible on every interface.
- **`/docs`, `/redoc`, `/openapi.json` no longer bypass the Host check** (only `/static` is excluded).
- **A CSRF guard on `Sec-Fetch-Site: cross-site`** for HTTP and WebSocket: the state-changing `GET` endpoints of the Dolphin parity can no longer be triggered by a subresource load from a foreign site without `Origin`.
- **`Host: testserver` is accepted only in tests** (`NAZAK_ALLOW_TEST_HOST`, set by `tests/conftest.py`), not in production.
- **`X-API-Key` comparison uses `hmac.compare_digest`** instead of `==`.
- **`POST /api/autopost/uniquify` and `POST /api/autopost/launch`** accept only an existing regular file with a media extension (`resolve_media_source`) — an arbitrary path to a system file no longer goes to ffmpeg.
- **`rotate-proxy` pins the connection to the verified IP** (`_PinnedHTTP(S)Connection` + `_rotation_target`): the "public address first, then private" DNS race (TOCTOU) is eliminated, while the public-address filter and the ban on redirects are kept.

### Fixed — web / GUI

- **The diagnostics DOM-XSS is closed.** `health.ip/country/city` (values arriving from the geo API over plain HTTP through the user's proxy) are escaped through `escapeHtml`; `p.id` in inline handlers is escaped too; the video link is rendered only for the `http(s)` scheme. The live test `tests/live/test_dashboard_xss_live.py` drives a real Chromium against a live Web Studio with a malicious payload and fails if the injected script executes (and fails on the pre-fix code — differential control).
- **GUI:** an `isRunning()` guard for `ProxyCheckWorker`/`CheckAllProxiesWorker` (a second click lost the reference to the live `QThread`), IP rotation moved into `ProxyRotateWorker` (the Qt main thread no longer blocks for 8 s), and the passphrase field is cleared after it is applied.

### Fixed — dependencies, quality, honest error handling

- **`requirements.txt` synchronized with `pyproject.toml`:** `psutil` and `cryptography` were added (the code imports them), plus `pytest-timeout` — without it the documented command `python -m pytest tests -q` failed with `unrecognized arguments: --timeout=30`.
- **`mypy`: all previously suppressed error codes are enabled** (`disable_error_code = []` instead of 12 disabled categories, including `arg-type`, `call-arg`, `attr-defined`, `assignment`, `index`) — the 16 errors found were fixed and the configuration is green again.
- **The unused `_HAS_CRYPTOGRAPHY` flag now works:** `passphrase` mode without the `cryptography` package produces a clear `SecretsError` instead of a `NameError` deep inside the KDF.
- **The fail-open of secret encryption is logged as `ERROR`** (the value still does not block the write, but it is no longer "silent").
- **The account parser no longer mangles passwords:** email is validated more strictly (a separator inside an email no longer glues fields together), and a password containing the separator (`p@ss:w0rd`) is recovered when the line contains a base32 2FA seed.
- **`process_monitor`** no longer swallows exceptions silently (a debug log instead of `pass`).
- **`format_video_metadata`** is annotated `dict[str, Any]` — the previous `dict[str, str]` contradicted the actual return value with `tags: list[str]`.

### Added

- `nazak/core/publish_status.py` — a shared "publication unconfirmed" contract for the uploaders and the queue.
- `core.video_uniquifier.generate_demo_clip()` — a single honest demo-clip generator for the API and the CLI.
- A global `--reveal` flag + the `NAZAK_REVEAL` env var; `--force` for `cookie export`, `cookie bulk-export`, `profile bundle-export`.
- `enforce_exposure_policy(host)` in `nazak/api/server.py`.
- Tests: `tests/test_round3_api_fixes.py`, `tests/test_round3_cli_fixes.py` and
  `tests/test_round3_publish_fixes.py` (29 together; the single `test_round3_fixes.py` was split
  into these three later) and `tests/test_web_ui_injection_guards.py` (5).

### Fixed — Docker plumbing (verified on real Docker 29.8.2)

- **The `Dockerfile` would not build: the base image moved to trixie.** The apt list still held bookworm names (`libgl1-mesa-glx`, `libglib2.0-0`, `libcups2`, `libasound2`) that do not exist in trixie. The base is pinned as `python:3.11-slim-trixie`, the names were replaced with `libgl1` and the `…t64` variants, and the unused `curl` was dropped. `docker build` and `hadolint` pass.
- **`.dockerignore` added.** Without it `COPY . .` put the local `data/profiles.json` (account passwords and 2FA seeds in `plain` mode), the profiles' cookie/session files and `.git` into the image layers. Runtime data arrives through the bind mount `./data:/app/data`.
- **`docker-compose.yml` no longer exposes the API to the network.** Loopback only, `NAZAK_API_TOKEN` is mandatory (compose fails with a clear message without it), the outdated `version: '3.8'` was removed, and `.env.example` was added.
- **A new `docker.yml` CI job** (on Docker file changes and via `workflow_dispatch`): `docker compose config -q`, a real `docker build`, a check that startup without a token is refused, then the HTTP contract (`401` without a key, `200` with a key, `403` for a foreign `Host`/`Origin`/`Sec-Fetch-Site: cross-site`).
- **Verified end-to-end on real Docker:** image build, startup refusal without a token, the full HTTP contract inside and through the published port, `docker compose up/down` leaving nothing behind.

## v1.10.0 — CLI Parity with GUI + AI-Agent Contract (2026-10-03)

The terminal CLI now covers **everything the GUI can do**: 11 groups, 61 commands (`profile`, `cookie`, `proxy`, `warmup`, `scenario`, `sync`, `autopost`, `account`, `cdp`, `secrets`, `system`) with 1:1 parity to the Fluent views and the REST API. 631 tests pass (612 before, plus 19 new CLI tests); `ruff` and `ruff format` are clean.

### Added

- **Modular CLI (`nazak/cli_cmds/`).** Direct-core by default (no server needed); `--server http://127.0.0.1:8899` replays the same commands through the running GUI/web API with `X-API-Key` support. Old root commands (`list`, `launch`, `stop`, `check`, `check-all`, `info`) keep working.
- **Profiles:** CRUD, `clone`, `batch-launch`/`batch-stop`, `bulk-import`, `mass-generate` (1–200, `--os-mix`), `fingerprint`, `clear-cache`, `seed-history`, `.nazak` `bundle-export`/`bundle-import`, idempotent `ensure --name` for agent retries.
- **Cookies / proxies:** single + bulk import/export (`json`/`netscape`/`zip`, `--file`/`@file`/stdin), `proxy check`/`check-all`/`test`/`rotate`.
- **Automation:** `warmup plan`/`launch`, `scenario list`/`run` (built-ins + aliases, `--concurrency`, `--wait`), `sync start`/`stop`/`status`/`tile`/`navigate`.
- **Autopost / accounts:** `autopost status`/`preview`/`uniquify`/`launch`/`cancel`, `account import`/`list`/`totp`/`login` (the former standalone `cli_auto_login_and_upload.py` flow, now parameterised).
- **CDP / system:** `cdp start`/`stop`/`active`/`info` (Dolphin `/v1.0` parity, `wsEndpoint` for `connect_over_cdp`), `system info`/`doctor`/`schema`/`version`, `secrets get`/`set`.
- **AI-agent contract:** `--json` accepted anywhere (stdout is a single JSON document, chatty progress goes to stderr), stable exit codes `0/1/2/4` (API 404→1, 400/409/422→2), every error carries a `hint` with the exact next command, destructive commands fail fast with `--yes` hint instead of hanging on `input()`, env duplicates (`NAZAK_JSON`, `NAZAK_YES`, `NAZAK_SERVER`, `NAZAK_API_TOKEN`, `NAZAK_PASSPHRASE`), machine-readable `system schema` (schema_version 1) for function-calling.

### Docs

- New [CLI reference](docs/CLI_REFERENCE.md) with the agent recipe (`doctor` → `schema` → `ensure` → `check` → `cdp start`); README Quick Start and test-coverage sections updated; REST API reference links to the CLI.

## v1.9.1 — Round-2 Audit Remediation (2026-09-30)

Second-pass audit of the v1.9.0 claims against the code. Every confirmed finding is fixed; the claims that did not reproduce were dropped instead of being "fixed". 612 tests pass (596 before, plus 9 new regression tests and 7 updated ones); `ruff`, `ruff format`, and `mypy` are clean.

### Fixed — Critical (P0)

- **Masked notes can no longer destroy stored secrets (D2-P0-2).** `PUT /api/profiles/{id}` (and the GUI write paths) now sanitise notes: helper keys (`_totp_raw`) are dropped, masks/placeholders never overwrite an envelope, and a genuinely new plaintext value is encrypted in the active mode before it reaches disk.
- **`_totp_raw` is no longer returned by listings (D2-P0-1).** `decrypt_notes(reveal=False)` (API/GUI listing) never injects the live 2FA seed; only `reveal_notes()` used by the automated login flow does.
- **Proxy credentials are protected everywhere (D2-P0-3).** API responses mask `password`, `raw` (the `user:pass@` part) and `rotation_url`; `save_profiles()` encrypts those three fields at rest in every mode except `plain`, and `load_profiles()` / bundle import decrypt them back. The write path treats an echoed mask as "keep the stored value".

### Fixed — Important (P1)

- **Local-only request guard (D2-P1-1).** CORS now reflects exactly the configured local ports (8899/3000 plus `--port`) instead of any port with credentials; a new middleware rejects non-local `Host` and non-local/cross-port `Origin` with `403` (including the WebSocket `/ws/events`), and an optional `NAZAK_API_TOKEN` env var can additionally require `X-API-Key` on `/api` and `/v1.0`.
- **Rotation URL SSRF/local-read is closed (D2-P1-2).** `POST /api/profiles/{id}/rotate-proxy` accepts only `http(s)` targets whose resolved addresses are public, refuses redirects, and answers with a generic `400`/`502` instead of echoing resolution errors.
- **Chrome flag / file-URL injection is refused (D2-P1-3).** `custom_url` values starting with `-` or using `file:`/`data:`/`javascript:`/`blob:`/`vbscript:` are rejected with `400`, and `build_chrome_args()` applies the same validation for GUI/CLI callers.
- **`PUT` merges instead of replacing (D2-P1-4).** `proxy`, `fingerprint` and `google` are merged field-by-field against the stored profile: partial bodies keep proxy credentials, timezone, GPU strings, seeds and notes instead of resetting them to model defaults.
- **Bulk cookie export requires an explicit scope (D2-P1-5).** `POST /api/cookies/bulk-export` with a missing/empty `profile_ids` returns `400`; profile bundles are built in a temp file and deleted right after the response instead of accumulating credential copies in `data/profiles/`.
- **The web modal no longer stamps one GPU on every profile (D2-P2-1).** It sends the stored WebGL strings when editing and omits them when creating; the API fills an omitted `fingerprint.webgl_*` with a freshly generated GPU.

### Fixed — Fingerprint coherence & honesty (D2-P2)

- **`navigator.deviceMemory` is quantized** to the Device Memory spec set `{1,2,4,8}` (the stored value stays in GB for the UI).
- **`audio_noise_seed` is random again** instead of a constant `0.000001` for every hand-built profile.
- **WebGPU architecture is derived from the GPU model number** (RTX 40xx/30xx/20xx, GTX legacy, RDNA generations) instead of a `"40" in renderer` substring.
- **`ua_full_version` comes from the profile's user agent / app version**, so `userAgentData.fullVersions` cannot disagree with `getHighEntropyValues()`; the `133.0.0.0` fallback is only used when no version is present.
- **`clone_profile()` generates a new device identity** (UA, platform-consistent GPU, screen, cores, RAM, media ids, noise seeds) while keeping timezone, language and shield toggles.
- **`passphrase` mode without a passphrase is rejected** (`SecretsError` in `set_current_mode()`/`encrypt_secret()`); the notes/proxy write path still succeeds but logs the degraded state instead of silently pretending the mode is active.

### Changed

- `FastAPI(version=...)` now reports `nazak.__version__` (the OpenAPI `/docs` page advertised 1.8.0).
- `requirements.txt` and `pyproject.toml` agree on `pytest>=7.4.0` (matching `minversion` and the installed tree).
- API reference documents the local-only access policy, the merge/launch semantics, the export scope rule and the rotation URL policy.

### Not reproducible (no code changed)

- The claimed pytest collection failure (`AttributeError: __spec__`) and the "596 failing tests" report: the suite runs clean (`596 passed` before this round, `612 passed` after). The local `pytest-of-pasha` temp ACL problem is environmental; tests use `--basetemp`.
- XSS in `app.js` (values go through `esc()`), path traversal in `_validate_id`/`validate_pid`, and DPAPI envelope integrity before write-back.

## v1.9.0 — Audit Remediation & Honesty Release (2026-09-25)

Deep mechanical audit of the v1.8.0 feature claims against the actual code, followed by a full remediation of every confirmed defect. 596 tests pass; `ruff`, `ruff format`, and `mypy` are clean.

### Fixed — Critical (P0)

- **Stealth now actually loads on modern Chrome.** Branded Chrome 137+ silently ignores `--load-extension`, which meant the entire stealth extension (18 shield sections) and its proxy-auth worker never executed. Stealth is now applied through the Chrome DevTools Protocol by a new persistent injector (`nazak/core/cdp_injector.py`): `Page.addScriptToEvaluateOnNewDocument` (stealth.js), `Emulation.setTimezoneOverride`, `Emulation.setUserAgentOverride` with Client-Hints rebuilt from the *real* running Chrome version, `Runtime.addBinding` for synchronizer gestures. The extension remains a fallback for Chromium builds.
- **Authenticated proxies work again.** `Fetch.enable` was issued without `handleAuthRequests`, so 407 challenges never reached the credential handler (previously masked by the broken extension path). Verified live against a 407-challenging proxy: challenge answered, page loads.
- **Action Synchronizer replicates for real.** The `mirror_navigation` "replication" was a `GET /json` tab probe; gesture mirroring was non-existent (a lost `_mirror_one` method crashed the mirror pump with `NameError`). Navigation now executes `page.goto` on workers through a single-threaded command pump (Playwright thread affinity respected), gestures are mirrored with coordinate jitter (`coordinate_jitter_px`) and micro-delays, and `stop_session` no longer tears down CDP sessions from a foreign thread. Live-verified: worker navigates and applies a mirrored scroll.
- **Warmup executes real actions.** Scenario steps previously degenerated into `asyncio.sleep` (and no-oped entirely when the browser was already running). Steps now navigate, scroll, and wait via CDP on the running profile; GUI launches the executor in a worker thread with honest progress instead of fake completion chips.
- **Autoposter reports the truth.**
  - Video uniqueizer no longer returns `success=True` with a plain byte copy when FFmpeg is missing or an encode fails (partial outputs are deleted); `batch_uniquify` docstring matches its real sequential behavior.
  - YouTube upload no longer fabricates `https://youtube.com/shorts` — it polls up to ~20 s for the real published URL and honestly returns `None` with a "check YouTube Studio" notice when it cannot capture it.
  - `"not logged in"` moved from retryable to manual-action errors (no more pointless triple retries).
  - `POST /api/autopost/launch` no longer writes a garbage `DEMO_MP4_HEADER` blob: a real source path is required (400 otherwise) or `"demo": true` generates a genuine playable ffmpeg test clip.
- **Proxy passwords are masked in API responses.** `GET /v1.0/browser_profiles` and mass-generate responses now return `"password": "***"` instead of plaintext credentials (API_REFERENCE example updated).

### Fixed — Important (P1)

- **Linux fingerprints no longer leak Windows GPU strings** — Linux profiles previously received `ANGLE (... Direct3D11 ...)` presets; new Mesa/OpenGL presets (NVIDIA, AMD radeonsi, Intel) and a Linux kernel `platformVersion` are used instead.
- **History seeder realism**: repeated visits to the same URL no longer share an identical timestamp (visits spread 2 h–3 d apart), transitions use real Chromium `PageTransition` constants (`LINK=0`, `TYPED=1`, `RELOAD=8`, chain flags), and `from_visit` chains multi-visit sequences instead of hardcoded `0`.
- **Test isolation**: test runs redirect all data into a temp dir via `NAZAK_DATA_DIR` (`tests/conftest.py`) — the production `data/` folder is never mutated by tests.

### Added

- `tests/live/` opt-in live suite (`pytest -m live`) covering real Chromium stealth application and synchronizer replication; deselected by default.
- Regression tests for the `handleAuthRequests` fix, proxy-password masking, demo-flag launch semantics, Linux GPU purity, seeder timestamp/transition quality, and the honest uniqueizer contract.

### Changed

- Version metadata unified at 1.9.0 (`pyproject.toml`, `nazak/__init__.py`, `version_info.txt`, `installer.iss`, `build_exe.py`).
- `README.md` / `docs/API_REFERENCE.md` synchronized with actual behavior (CDP timezone/UA overrides, WS event catalog, Dolphin masking, autopost `demo` flag, 596-test count).

## v1.8.0 — Enterprise Anti-Detect & Organic Profile Seeder (2026-09-22)

Native function cloaking, WebGPU/font/speech shields, canvas & audio noise, organic profile history seeder, FFmpeg video uniqueizer, dynamic version synchronization across build artifacts.

## v1.7.0 (2026-09-21)

Manifest V3 extension architecture, asyncBlocking proxy authentication, DevToolsActivePort handshake hardening, secrets storage modes (plain/DPAPI/passphrase).

## Earlier releases

See the [GitHub Releases page](https://github.com/wwewtech/nazak-browser-studio/releases) for v1.6.0 and older (v1.5.0 Dolphin parity, v1.4.1 modern installer, v1.3.0+).
