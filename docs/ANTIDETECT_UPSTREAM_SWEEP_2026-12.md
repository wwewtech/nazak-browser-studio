# Upstream sweep — 2026-12-11

Fresh GitHub antidetect landscape checked against the Nazak implementation.

## New/updated projects reviewed

| Project | What it is | New JS-level technique relevant to Nazak? |
|---|---|---|
| furyteamtop/fury-antidetect-browser | Chromium 158 fork, C++ spoofing, 48 patches | No new JS-level surface. Notable: voices called out as a leak class (we cover it, A-97), canvas tampering detection via BrowserScan (our canvas is noised, not byte-identical to host) |
| antibrow/antibrow | Kernel-level spoofing, Playwright API | Protocol layer (TLS/JA3/HTTP2) — owned by Chrome itself in our branded-Chrome launches; no JS action |
| aliasmode/aliasmode | Multi-engine manager (own Chromium/Firefox forks, CloakBrowser) | Engine forks — same fork-only class as Camoufox fixes |
| polyackiy/camoufox-profile-manager | Long-lived Camoufox profiles, 312 real-device presets | Preset realism (real sampled fingerprints) — data project, tracked as backlog |
| rebrowser-patches / bot-detector | Last releases Nov 2026 | No new detector checks since the Oct wave (all covered: runtimeEnableLeak, documentInterception, ipcFlooding, popupBlocking, cdpBindingGlobals, headless, platformMismatch, workerConsistency, nativeTampering, mobileEmulation, sourceUrlLeak) |
| tartini-ai/agent-traffic-analytics 0.6.5 | Behavioural bot scoring | Rules already implemented (zero-pressure via rebrowser force 0.5, whole-pixel→fractional A-67, teleport→Bezier A-59, visibility gate A-60) |

## Conclusion

No new detector class or JS-level patch technique appeared in the December
window. The remaining known deltas are engine-level (C++ spoofing in forks)
or data-level (real-device preset corpora), both documented as backlog in
`docs/ANTIDETECT_AUDIT_R4.md`. Nazak's JS/CDP-level coverage is current.
