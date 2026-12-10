"""
Undetectable Stealth YouTube Shorts Uploader.
Connects via CDP to running anti-detect profiles with humanized Bezier mouse curves,
natural keystroke typing, and automatic YouTube Studio workflow execution.
"""

import asyncio
import logging
import math
import random
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .publish_status import publish_uncertain

logger = logging.getLogger(__name__)


def ensure_async_playwright():
    try:
        # A-55: patched driver, default addBinding mode (no permanent
        # Runtime.enable — see instagram_uploader.ensure_async_playwright).
        from rebrowser_playwright.async_api import async_playwright
    except ModuleNotFoundError as exc:  # pragma: no cover - exercised by dependency guard
        raise RuntimeError(
            "Playwright is not installed. Install the browser automation dependency before using YouTube uploads."
        ) from exc
    return async_playwright


async def notify_progress(progress_callback: Callable | None, message: str):
    if not progress_callback:
        return
    result = progress_callback(message)
    if asyncio.iscoroutine(result):
        await result


class HumanCursor:
    """
    Generates realistic cubic Bezier curve trajectories with natural tremor.
    """

    @staticmethod
    def bezier_point(p0: float, p1: float, p2: float, p3: float, t: float) -> float:
        return (1 - t) ** 3 * p0 + 3 * (1 - t) ** 2 * t * p1 + 3 * (1 - t) * t**2 * p2 + t**3 * p3

    @classmethod
    async def move_to(cls, page, target_x: float, target_y: float, current_x: float = 100, current_y: float = 100):
        """Moves mouse to target coords along a realistic human trajectory.

        Two properties separate humans from the previous implementation:
        - OVERSHOOT: ~60-70% of real aimed movements pass the target and come
          back with 1-2 small correction moves. A trajectory that always
          converges monotonically is a bot signature.
        - ASYMMETRIC speed: humans accelerate hard out of the start and then
          decelerate into a long tail. The old cosine ease is time-symmetric,
          so the velocity profile rises and falls identically — real profiles
          peak early (t ~ 0.3) and decay.
        """
        distance = math.hypot(target_x - current_x, target_y - current_y)
        steps = max(15, int(distance / 25))

        # Random control points for Bezier curve
        ctrl1_x = current_x + (target_x - current_x) * 0.25 + random.uniform(-40, 40)
        ctrl1_y = current_y + (target_y - current_y) * 0.25 + random.uniform(-40, 40)
        ctrl2_x = current_x + (target_x - current_x) * 0.75 + random.uniform(-30, 30)
        ctrl2_y = current_y + (target_y - current_y) * 0.75 + random.uniform(-30, 30)

        # Asymmetric ease: fast attack, long tail (peak velocity at t ~ 0.3).
        # ease_t(t) = 1 - (1 - t) ** 2.2 maps [0, 1] -> [0, 1] monotonically with
        # a steep start and a flat finish, unlike the old symmetric cosine.
        def _asymmetric_ease(t: float) -> float:
            return 1.0 - (1.0 - t) ** 2.2

        for i in range(1, steps + 1):
            t = i / steps
            ease_t = _asymmetric_ease(t)
            x = cls.bezier_point(current_x, ctrl1_x, ctrl2_x, target_x, ease_t) + random.uniform(-1.5, 1.5)
            y = cls.bezier_point(current_y, ctrl1_y, ctrl2_y, target_y, ease_t) + random.uniform(-1.5, 1.5)
            await page.mouse.move(x, y)
            await asyncio.sleep(random.uniform(0.008, 0.022))

        # Overshoot + correction: most human moves pass the target by a few
        # pixels proportional to the travel distance, then settle back.
        if distance >= 60 and random.random() < 0.65:
            over = random.uniform(0.02, 0.06) * distance
            angle = math.atan2(target_y - current_y, target_x - current_x) + random.uniform(-0.4, 0.4)
            ox = target_x + math.cos(angle) * over
            oy = target_y + math.sin(angle) * over
            mid_x = (target_x + ox) / 2 + random.uniform(-1.5, 1.5)
            mid_y = (target_y + oy) / 2 + random.uniform(-1.5, 1.5)
            await page.mouse.move(mid_x, mid_y)
            await asyncio.sleep(random.uniform(0.015, 0.04))
            if random.random() < 0.35:
                # Second micro-correction before settling.
                await page.mouse.move((ox + target_x) / 2, (oy + target_y) / 2)
                await asyncio.sleep(random.uniform(0.015, 0.035))
            await page.mouse.move(ox, oy)
            await asyncio.sleep(random.uniform(0.03, 0.07))

        # Final micro-adjustment
        await page.mouse.move(target_x, target_y)
        await asyncio.sleep(random.uniform(0.05, 0.12))


async def human_type(element, text: str):
    """
    Types text character-by-character with randomized human intervals.
    """
    for char in text:
        await element.type(char, delay=random.randint(40, 110))
        if random.random() < 0.06:
            # Natural thinking pause
            await asyncio.sleep(random.uniform(0.25, 0.55))


# A-68: cursor continuity across a whole upload flow… the old code started
# every HumanCursor.move_to from the fixed default (100, 100), so each
# trajectory teleported the pointer back to the same corner. Track the
# last position per page instead.
_cursor_pos: dict[int, tuple[float, float]] = {}


async def human_click_locator(page, locator, *, fallback_click: bool = True) -> bool:
    """Click a locator via a curved HumanCursor move + trusted mouse click.

    ``locator.click()`` teleports and scrolls instantly — the behavioural
    tell A-68 removes. Falls back to the locator's own click only when no
    bounding box is available (element not laid out yet).
    """
    try:
        box = await locator.bounding_box()
    except Exception:
        box = None
    if not box:
        if fallback_click:
            await locator.click()
            return True
        return False
    tx = float(box["x"]) + float(box["width"]) / 2.0
    ty = float(box["y"]) + float(box["height"]) / 2.0
    cx, cy = _cursor_pos.get(id(page), (100.0, 100.0))
    await HumanCursor.move_to(page, tx, ty, current_x=cx, current_y=cy)
    await page.mouse.click(tx, ty)
    _cursor_pos[id(page)] = (tx, ty)
    return True


class YouTubeUploader:
    """
    Automated uploader executing stealth Shorts uploads via CDP.
    """

    def __init__(self, cdp_url: str):
        self.cdp_url = cdp_url

    async def upload_shorts(
        self, video_path: Path, title: str, description: str, progress_callback: Any | None = None
    ) -> tuple[bool, str | None, str | None]:
        """
        Uploads a video to YouTube Studio.
        Returns: (success, published_video_url, error_message)
        """
        if not video_path.exists():
            return False, None, f"Video file not found: {video_path}"

        async_playwright = ensure_async_playwright()

        # Audit R3: after the "Publish" click a second run means a duplicate
        # publication, so such failures are marked publish-uncertain and not retried.
        publish_clicked = False

        async with async_playwright() as p:
            try:
                browser = await p.chromium.connect_over_cdp(self.cdp_url)
                context = browser.contexts[0] if browser.contexts else await browser.new_context()
                page = context.pages[0] if context.pages else await context.new_page()

                await notify_progress(progress_callback, "Navigating to YouTube Studio...")

                await page.goto("https://studio.youtube.com", wait_until="domcontentloaded", timeout=60000)
                await asyncio.sleep(3)

                # Check if account is logged in
                current_url = page.url
                if "accounts.google.com" in current_url or "ServiceLogin" in current_url:
                    await browser.close()
                    return (
                        False,
                        None,
                        "Account session expired or not logged in. Please log in first via '⚡ Google' menu.",
                    )

                # Dismiss 'Welcome to YouTube Studio' modal if present
                try:
                    continue_btn = page.locator("button:has-text('Continue'), #continue-button").first
                    if await continue_btn.is_visible(timeout=3000):
                        await human_click_locator(page, continue_btn)
                        await asyncio.sleep(random.uniform(1.2, 1.8))
                except Exception:
                    pass

                # Dismiss any tooltips
                try:
                    close_tip = page.locator("button:has-text('Close'), button:has-text('Dismiss')").first
                    if await close_tip.is_visible(timeout=2000):
                        await human_click_locator(page, close_tip)
                        await asyncio.sleep(random.uniform(0.8, 1.3))
                except Exception:
                    pass

                await notify_progress(progress_callback, "Locating upload controls...")

                # 1. Click upload button (center dashboard button or CREATE menu)
                center_upload = page.locator(
                    "button:has-text('Upload videos'), #upload-button, [aria-label*='Upload' i]"
                ).first
                if await center_upload.is_visible(timeout=3000):
                    await human_click_locator(page, center_upload)
                else:
                    create_btn = page.locator("#create-icon, [aria-label='Create'], button:has-text('CREATE')").first
                    await create_btn.wait_for(state="visible", timeout=20000)
                    await human_click_locator(page, create_btn)
                    await asyncio.sleep(random.uniform(1.2, 1.9))

                    upload_item = page.locator("#text-item-0, tp-yt-paper-item:has-text('Upload videos')").first
                    await human_click_locator(page, upload_item)

                await asyncio.sleep(2.5)

                await notify_progress(progress_callback, f"Selecting video file: {video_path.name}...")

                # 3. File Input
                file_input = page.locator("input[type='file']").first
                await file_input.wait_for(state="attached", timeout=20000)
                await file_input.set_input_files(str(video_path.resolve()))
                await asyncio.sleep(5)

                await notify_progress(progress_callback, "Filling metadata (Title & Description)...")

                # 4. Fill Title
                title_box = page.locator("#title-textarea #textbox, [aria-label*='title' i]").first
                await title_box.wait_for(state="visible", timeout=25000)
                await human_click_locator(page, title_box)
                await page.keyboard.press("Control+A")
                await page.keyboard.press("Backspace")
                await asyncio.sleep(0.5)
                await human_type(title_box, title)
                await asyncio.sleep(1.2)

                # 5. Fill Description
                desc_box = page.locator("#description-textarea #textbox, [aria-label*='description' i]").first
                if await desc_box.is_visible():
                    await human_click_locator(page, desc_box)
                    await human_type(desc_box, description)
                    await asyncio.sleep(random.uniform(0.8, 1.4))

                # 6. Select "Not Made for Kids"
                not_kids_radio = page.locator(
                    "tp-yt-paper-radio-button[name='VIDEO_MADE_FOR_KIDS_NOT_MFK'], [name='VIDEO_MADE_FOR_KIDS_NOT_MFK']"
                ).first
                if await not_kids_radio.is_visible():
                    await human_click_locator(page, not_kids_radio)
                    await asyncio.sleep(random.uniform(0.8, 1.4))

                await notify_progress(progress_callback, "Advancing visibility steps...")

                # 7. Advance through Next buttons (Elements, Checks, Visibility)
                for _step_idx in range(3):
                    next_btn = page.locator("#next-button").first
                    await human_click_locator(page, next_btn)
                    await asyncio.sleep(random.uniform(1.6, 2.4))

                # 8. Set to "Public"
                await notify_progress(progress_callback, "Setting public visibility...")

                public_radio = page.locator("tp-yt-paper-radio-button[name='PUBLIC'], [name='PUBLIC']").first
                await public_radio.wait_for(state="visible", timeout=15000)
                await human_click_locator(page, public_radio)
                await asyncio.sleep(random.uniform(1.2, 1.9))

                # 9. Click PUBLISH / DONE
                await notify_progress(progress_callback, "Publishing video...")

                done_btn = page.locator("#done-button").first
                await human_click_locator(page, done_btn)
                publish_clicked = True
                await asyncio.sleep(5)

                # 10. Extract the published URL: poll briefly — the info link
                # can appear with a delay after the publish dialog closes.
                video_url = None
                last_url_error: Exception | None = None
                for _ in range(10):  # up to ~20s
                    try:
                        url_elem = page.locator("a.ytcp-video-info, a.ytcp-video-metadata-info").first
                        if await url_elem.is_visible():
                            video_url = await url_elem.get_attribute("href")
                            if video_url:
                                break
                    except Exception as exc:
                        last_url_error = exc
                    await asyncio.sleep(2)

                await asyncio.sleep(1)
                await browser.close()

                # Audit fix P0-4: no fabricated "https://youtube.com/shorts"
                # fallback — the publish click succeeded, but reporting a made-up
                # URL as the result misled every consumer of this method.
                if video_url:
                    await notify_progress(progress_callback, f"Successfully published! URL: {video_url}")
                else:
                    # Leave a trace for the "why is there no URL" support case.
                    if last_url_error is not None:
                        logger.debug("published-video URL extraction failed: %s", last_url_error)
                    await notify_progress(progress_callback, "Published (URL not captured yet; check YouTube Studio)")
                return True, video_url, None

            except Exception as e:
                if publish_clicked:
                    # The publication may have happened: we do not retry and do not report success.
                    return False, None, publish_uncertain(f"YouTube: publish was clicked, result unverified ({e})")
                return False, None, f"YouTube upload error: {e!s}"
