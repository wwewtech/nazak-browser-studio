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
