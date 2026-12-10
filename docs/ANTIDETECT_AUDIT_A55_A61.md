# Anti-Detect External Audit — A-55…A-61

**Status:** research completed; **A-55…A-61 implemented** (see the implementation notes at the end of each section and the Unreleased CHANGELOG entry). This document was written at audit time (2026-11-24) as the scope record; the per-section notes below record what actually landed.

**Audit date:** 2026-11-24.

**Scope:** public detector and stealth-engine sources fetched with GitHub CLI, then compared with the actual Nazak source tree. No production files were changed by the audit.

This document deliberately separates **confirmed source-level findings** from **live-browser measurements**. A candidate becomes a completed fix only after its implementation, regression tests and a real-Chrome run land in a later release.

## Sources reviewed

- [rebrowser/rebrowser-patches](https://github.com/rebrowser/rebrowser-patches) — current Puppeteer/Playwright patches, launch-switch regressions, binding/context implementation and Python wheel tests.
- [rebrowser/rebrowser-bot-detector](https://github.com/rebrowser/rebrowser-bot-detector) — complete detector source, including Runtime, native-tampering, worker, Client Hints, CSP and navigation-interception checks.
- [tartini-ai/agent-traffic-analytics](https://github.com/tartini-ai/agent-traffic-analytics) — fresh-iframe Runtime probe and trusted-input/environment rules.
- [acunningham-ship-it/veilbrowser](https://github.com/acunningham-ship-it/veilbrowser) — native CDP screen/locale overrides and curved input model.
- [mysleekdesigns/crawlforge-mcp](https://github.com/mysleekdesigns/crawlforge-mcp) — independently measured worker, interception, WebRTC and detector regressions.

Lower-quality repositories were rejected rather than copied. In particular, a proposed “17-patch” stealth bundle used arrow getters, replaced `Math.random`, disabled WebRTC and forced contradictory Notification state. Those are additional tells, not improvements.

## Closed clean — do not re-open without a new measurement

| Surface | Audit result |
|---|---|
| `--disable-popup-blocking`, `--disable-ipc-flooding-protection`, `ThirdPartyStoragePartitioning` | Not present in the Nazak launch arguments; the associated detector branches are structurally unreachable |
| `Page.setBypassCSP` / `bypassCSP` | Never called |
| Main-document `Fetch.fulfillRequest` | Not used; documents are not served from automation |
| `pptr:` / explicit injected `sourceURL=` | Not emitted by the raw CDP injector |
| `testNativeTampering` targets | Active overrides use native-function Proxies, preserve original `toString` output and cover the cyclic-prototype probe |
| `navigator.webdriver` | Prototype-level, not an own navigator property |
| `testPlatformMismatch` and `testWorkerConsistency` | Current platform/UA/brands and worker injection paths agree by source inspection |
| `testHeadless` | Headed launch keeps native `window.chrome`; the shield does not create Notification/permission, pointer-only or 800×600 contradictions |
| `testUseragent` | Runtime UA and metadata use the installed Chrome version and retain the `Google Chrome` brand |

These are static source conclusions, not a claim that every public detector is green in every product mode. In particular, stock Playwright can alter Runtime state after the raw injector has finished.

---

## A-55 — Runtime exposure is a transport-wide problem

**Priority:** P0. **Evidence:** confirmed in production source; end-to-end Runtime measurement still required.

`_enable_sync_binding()` enables Runtime and leaves it enabled for the lifetime of a page carrying a synchronizer sink. Navigation repeats that path. A permanent Runtime domain is continuously observable through the `runtimeEnableLeak` family of probes.

The boundary is larger than the raw injector: synchronizer, warmup, account provisioning and uploaders attach through stock `playwright`. The installed Playwright 1.64.0 driver contains its own unconditional `Runtime.enable` calls. Fixing only `_enable_sync_binding()` therefore does not close the product-level exposure.

### Implementation plan

1. Move production Playwright imports to the patched `rebrowser_playwright` package, using its default `addBinding` mode. Pin the tested package version instead of accepting an arbitrary future driver.
2. Update dependency manifests and PyInstaller collection together. Collecting only `playwright` in the executable would silently ship the unpatched driver.
3. In the raw injector, stop treating Runtime as permanently required for `Runtime.bindingCalled`. Keep context collection bounded, install/hide the binding, and disable Runtime again.
4. Preserve main-world context knowledge after navigation. Otherwise `binding_event_allowed()` rejects real events as `unknown-context` even if Chrome delivers them.
5. Retain post-navigation `addBinding + hide`; Chrome drops bindings when Runtime is not kept enabled.
6. Run a raw-WebSocket live test without attaching Playwright to the measured page. A stock-Playwright detector harness would contaminate its own measurement.

### Acceptance criteria

- Runtime probe remains clean during synchronizer activity, warmup and uploader activity, including fresh same-origin iframes.
- Real click events arrive exactly once before and after navigation and are not rejected for an unknown or isolated context.
- Binding remains non-enumerable and does not regain a native unnamed-function signature after navigation.
- Packaged executable contains the patched driver, not merely the development environment.
- Existing synchronizer lifecycle and uploader/warmup tests pass.

Rebrowser documents `enableDisable` as a fallback, not the preferred Playwright mode. Its default `addBinding` mode avoids the permanent Runtime domain while retaining main-world access.

## A-56 — Move physical screen and DPR overrides to native CDP state

**Priority:** P1. **Evidence:** confirmed opportunity in source; geometry requires live comparison.

The shield currently proxies `Screen.width/height` and `window.devicePixelRatio`. Chrome can set those values itself through `Emulation.setDeviceMetricsOverride`, eliminating several JavaScript override surfaces.

Use the screen-only form:

```text
width=0, height=0,
screenWidth=<profile width>, screenHeight=<profile height>,
deviceScaleFactor=<profile DPR>, mobile=<profile mobile>
```

Zero viewport dimensions are intentional: setting the full monitor size as the layout viewport would create a different anomaly. Keep native window geometry and derive no fake viewport from this command.

`availWidth/availHeight`, colour depth and other values not covered by CDP remain in the shield until separately proven replaceable.

### Acceptance criteria

Compare plain and shielded Chrome for `screen.*`, `innerWidth/Height`, `outerWidth/Height`, DPR, media queries, screenshots and window resizing. Profile values must agree without turning the page into a mobile or fullscreen emulation surface.

## A-57 — Apply locale at the browser level

**Priority:** P1. **Evidence:** confirmed opportunity; worker/Intl coverage requires measurement.

Add the profile's primary locale to injector options and apply `Emulation.setLocaleOverride`. Browser-level locale avoids JavaScript getter replacement for values Chrome can own itself.

Do not delete Intl hooks in the same blind step. First measure `navigator.language`, `Intl.DateTimeFormat`, `Intl.NumberFormat`, `toLocaleString`, Accept-Language and worker scopes. Remove only hooks made redundant by that measurement, keeping explicit-locale constructor arguments intact.

## A-58 — Return genuine `MediaQueryList` objects

**Priority:** P1, low implementation risk. **Evidence:** confirmed defect in generated JavaScript.

The current `matchMedia` hook returns plain object literals for colour-scheme, reduced-motion and DPR queries. Such an object is not a `MediaQueryList`, has the wrong prototype and event semantics, and exposes hand-written listener methods. The DPR handling also treats min/max queries as exact equality and can mishandle compound queries.

### Implementation plan

Always call the native `matchMedia` first. Override only the instance's `matches` result when the profile must answer differently, preserving the native object, prototype, `media`, listeners and dispatch behaviour. Parse min/max DPR semantics rather than comparing every query for equality.

### Acceptance criteria

- `mql instanceof MediaQueryList` and its prototype/native method shapes remain genuine.
- Native and profile-driven change events still work.
- Exact, min/max and compound queries have correct results.
- `(any-pointer: …)` and all unrelated queries pass through untouched.

## A-59 — Synchronizer cursor paths need state and curvature

**Priority:** P2. **Evidence:** confirmed defect in synchronizer only.

The synchronizer currently walks five linearly interpolated points from `(0,0)` for every replicated click, with a fixed 4 ms delay. That is not the Bezier motorics implemented by the separate YouTube uploader and must not be described as such.

Track the last pointer position per worker, use a curved path with distance-derived point count and eased timing, add small non-periodic jitter and land exactly on the target. Reuse the uploader's tested trajectory approach where practical instead of maintaining two unrelated motorics implementations.

The upload pipeline's existing Bezier implementation is outside this finding.

## A-60 — Gate replicated input on real target visibility

**Priority:** P1 for synchronizer users. **Evidence:** applicable external detector rule; product path requires live verification.

Agent traffic rules treat trusted pointer/key/wheel input in a hidden document as a strong automation signal. Input while hidden **and** focused additionally identifies focus emulation.

Before replicated input, activate the actual target window/page and verify `document.visibilityState` and `document.hasFocus()`. Do not “fix” this with `Emulation.setFocusEmulationEnabled`: that creates the exact hidden-plus-focused contradiction the detector scores.

Define behaviour for minimized/occluded worker windows explicitly: activate, queue briefly, or skip and report — never blindly dispatch trusted input into a hidden page.

## A-61 — Keep synchronizer guard keys out of the global Symbol registry

**Priority:** P2. **Evidence:** confirmed reflection surface; no public detector match claimed.

`Symbol.for(randomToken)` stores the token in the process-wide Symbol registry. Page code holding the binding can enumerate its symbol properties and recover the token with `Symbol.keyFor`.

Use an ordinary `Symbol()` and transfer guard state when the binding wrapper is replaced, following the existing A-45 migration pattern. Preserve disposal/reinstall idempotency and avoid adding any string-named window global.

---

## Recommended implementation order

1. **A-55** as an isolated transport/dependency/packaging change with a raw-CDP detector gate.
2. **A-58** as a contained generated-shield fix.
3. **A-56 and A-57** with plain-Chrome geometry/locale controls.
4. **A-60 and A-59** together in the synchronizer behavioural layer.
5. **A-61** as a bounded reflection cleanup.

Every item needs its own `fix(antidetect): A-NN …` commit and full gates. This audit document is not a substitute for those fixes.

## Implementation notes (landed)

- **A-55:** injector keeps Runtime disabled (bounded `_collect_runtime_contexts` burst; live-verified `bindingCalled` delivery with the domain off and after navigation via re-`addBinding`); context map refreshed on re-injection. Production imports moved to `rebrowser_playwright==1.64.102` (default addBinding mode); `pyproject.toml`, `requirements.txt`, `NazakBrowserStudio.spec` updated together.
- **A-56:** `Emulation.setDeviceMetricsOverride` with `width=0, height=0` (live-verified: screen/DPR native, viewport untouched); shield keeps avail*/depth/geometry.
- **A-57:** `Emulation.setLocaleOverride` from the profile's primary language (live-verified Intl default locale); explicit-locale Intl hooks retained.
- **A-58:** native `matchMedia` first, only `matches` shadowed; min/max/exact DPR; genuine `MediaQueryList`.
- **A-59:** per-worker cursor state, quadratic-Bezier eased paths, exact landing.
- **A-60:** visibility/focus gate before trusted input; drops counted; no focus emulation.
- **A-61:** ordinary `Symbol` guard state found by own-symbol scan; no registry token.
