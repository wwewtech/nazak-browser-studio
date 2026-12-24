"""Single source of truth for the spoofed window geometry (A-117).

The shield (``stealth.js`` section 5) reported an innerWidth/innerHeight
derived from the profile's screen while the real layout viewport stayed the
host window's size. That split surfaced as a chain of coherence breaks
(A-112 CSS vs JS media queries, A-113 layout viewport, A-114 hit-testing,
A-115 document geometry). The root fix is to make Chrome's OWN viewport equal
the derived size via CDP ``Emulation.setDeviceMetricsOverride`` — which needs
the very same numbers on the Python side.

This module mirrors the JavaScript formula exactly (JS ``Math.round`` is
half-up; Python's ``round`` is banker's rounding, so use floor(x+0.5)).
Keep the two in lock-step: the JS template imports these literals.
"""

from __future__ import annotations

import math


def js_round(value: float) -> int:
    """JavaScript ``Math.round`` semantics (half-up, not banker's)."""
    return math.floor(float(value) + 0.5)


def window_geometry(screen_w: int, screen_h: int, avail_w: int, avail_h: int) -> dict[str, int]:
    """Derive the spoofed window geometry from the profile's screen.

    Mirrors section 5 of ``extension_generator``:

    - the browser window is 86% of the available area (chrome allowance),
    - it sits inside the available area, never off-screen,
    - inner = outer minus the title-bar/border insets (16 px / 120 px max).
    """
    sw = max(1, int(screen_w or 0))
    sh = max(1, int(screen_h or 0))
    aw = max(1, int(avail_w or 0)) if avail_w else sw
    ah = max(1, int(avail_h or 0)) if avail_h else sh

    chrome_w = max(0, aw - min(aw, js_round(aw * 0.86)))
    chrome_h = max(0, ah - min(ah, js_round(ah * 0.86)))
    outer_w = max(1, min(aw, aw - chrome_w))
    outer_h = max(1, min(ah, ah - chrome_h))
    screen_x = max(0, min(16, math.floor((aw - outer_w) / 2)))
    screen_y = max(0, min(16, math.floor((ah - outer_h) / 2)))
    inner_w = max(1, outer_w - max(0, min(16, chrome_w)))
    inner_h = max(1, outer_h - max(0, min(120, chrome_h)))
    return {
        "screen_w": sw,
        "screen_h": sh,
        "avail_w": aw,
        "avail_h": ah,
        "chrome_w": chrome_w,
        "chrome_h": chrome_h,
        "outer_w": outer_w,
        "outer_h": outer_h,
        "screen_x": screen_x,
        "screen_y": screen_y,
        "inner_w": inner_w,
        "inner_h": inner_h,
    }
