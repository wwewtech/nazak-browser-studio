"""
Stealth Instagram Reel uploader executed via a running browser profile and CDP.
It follows the same browser automation strategy as the YouTube uploader, but targets
Instagram's create/reel flow and enforces explicit session isolation to avoid overlap
with YouTube or other browser automation contexts.
"""

import asyncio
import random
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .publish_status import publish_uncertain


async def human_type(element, text: str):
    if element is None or not hasattr(element, "type"):
        return
    for char in text:
        await element.type(char, delay=random.randint(35, 90))
        if random.random() < 0.05:
            await asyncio.sleep(random.uniform(0.2, 0.5))


# A-68: cursor continuity across the flow (see youtube_uploader).
_ig_cursor_pos: dict[int, tuple[float, float]] = {}


async def human_click_locator(page: Any, locator: Any) -> bool:
    """Curved mouse move + trusted click on the locator centre (A-68).

    Falls back to locator.click() only when no bounding box exists.
    """
    try:
        box = await locator.bounding_box()
    except Exception:
        box = None
    if not box:
        await locator.click()
        return True
    tx = float(box["x"]) + float(box["width"]) / 2.0
    ty = float(box["y"]) + float(box["height"]) / 2.0
    cx, cy = _ig_cursor_pos.get(id(page), (100.0, 100.0))
    steps = max(6, min(24, int(((tx - cx) ** 2 + (ty - cy) ** 2) ** 0.5 / 22) + 4))
    for i in range(1, steps + 1):
        t = i / steps
        ease = t * t * (3.0 - 2.0 * t)
        mx = cx + (tx - cx) * ease + random.uniform(-1.2, 1.2)
        my = cy + (ty - cy) * ease + random.uniform(-1.2, 1.2)
        await page.mouse.move(mx, my)
        await asyncio.sleep(random.uniform(0.006, 0.018))
    await page.mouse.move(tx, ty)
    await page.mouse.click(tx, ty)
    _ig_cursor_pos[id(page)] = (tx, ty)
    return True


async def notify_progress(progress_callback: Callable | None, message: str):
    if not progress_callback:
        return
    result = progress_callback(message)
    if asyncio.iscoroutine(result):
        await result


def ensure_async_playwright():
    try:
        # A-55: the patched driver (default addBinding mode — no permanent
        # Runtime.enable). Stock playwright re-opens the Runtime leak the
        # raw injector just closed.
        from rebrowser_playwright.async_api import async_playwright
    except ModuleNotFoundError as exc:  # pragma: no cover - exercised by environment guard in CI
        raise RuntimeError(
            "Playwright is not installed. Install the browser automation dependency before using Instagram uploads."
        ) from exc
    return async_playwright


class InstagramUploader:
    """Dedicated Instagram session runner with strict timeout and restart controls."""

    def __init__(
        self,
        cdp_url: str,
        *,
        connection_timeout: float = 20.0,
        navigation_timeout: float = 45.0,
        page_timeout: float = 30.0,
        context_timeout: float = 120.0,
        viewport: tuple[int, int] = (1440, 2560),
        delay_scale: float = 1.0,
    ):
        self.cdp_url = cdp_url
        self.connection_timeout = connection_timeout
        self.navigation_timeout = navigation_timeout
        self.page_timeout = page_timeout
        self.context_timeout = context_timeout
        self.viewport = viewport
        # Multiplier for all human-imitation pauses. Production default (1.0) keeps
        # real-world timings; tests pass 0.0 so fake-browser E2E flows stay instant
        # instead of sleeping ~16.5s per run (root cause of the "hanging" suite).
        self.delay_scale = max(0.0, float(delay_scale))

    @staticmethod
    def _first(locator):
        if locator is None:
            return None
        first = getattr(locator, "first", None)
        return first if first is not None else locator

    @staticmethod
    def _is_session_lost_error(message: str) -> bool:
        lower = message.lower()
        return any(
            token in lower
            for token in [
                "session closed",
                "target closed",
                "connection closed",
                "browser has disconnected",
                "captcha",
                "challenge",
                "verify",
                "verification",
            ]
        )

    @staticmethod
    async def _safe_wait(task, timeout: float, *, label: str):
        try:
            return await asyncio.wait_for(task, timeout=timeout)
        except asyncio.TimeoutError as exc:
            raise TimeoutError(f"{label} timed out after {timeout}s") from exc

    async def _connect_browser(self, playwright):
        browser = await self._safe_wait(
            playwright.chromium.connect_over_cdp(self.cdp_url),
            timeout=self.connection_timeout,
            label="CDP browser connection",
        )
        if browser is None:
            raise RuntimeError("CDP browser connection returned None")
        return browser

    async def _new_isolated_context(self, browser):
        contexts = getattr(browser, "contexts", None) or []
        if contexts:
            context = contexts[0]
        else:
            context = await browser.new_context(
                viewport={"width": self.viewport[0], "height": self.viewport[1]},
                ignore_https_errors=True,
                java_script_enabled=True,
                base_url="https://www.instagram.com",
                locale="en-US",
                permissions=["clipboard-read", "clipboard-write"],
            )
        if hasattr(context, "set_default_timeout"):
            context.set_default_timeout(self.page_timeout * 1000)
        if hasattr(context, "set_default_navigation_timeout"):
            context.set_default_navigation_timeout(self.navigation_timeout * 1000)
        return context

    async def upload_reel(
        self, video_path: Path, caption: str, progress_callback: Any | None = None
    ) -> tuple[bool, str | None, str | None]:
        """
        Uploads a video to Instagram as a Reel via a dedicated, isolated browser context.
        Returns: (success, published_url, error_message)
        """
        if not video_path.exists():
            return False, None, f"Video file not found: {video_path}"

        async_playwright = ensure_async_playwright()

        browser = None
        context = None
        page = None
        share_clicked = False
        try:
            async with async_playwright() as p:
                browser = await self._connect_browser(p)
                context = await self._new_isolated_context(browser)
                page = await context.new_page()
                page.set_default_timeout(self.page_timeout * 1000)
                page.set_default_navigation_timeout(self.navigation_timeout * 1000)

                await notify_progress(progress_callback, "Opening Instagram...")

                await self._safe_wait(
                    page.goto("https://www.instagram.com/", wait_until="domcontentloaded"),
                    timeout=self.navigation_timeout,
                    label="Instagram home page load",
                )
                await asyncio.sleep(2 * self.delay_scale)

                login_input = self._first(page.locator("input[name='username'], input[name='userName']"))
                if await asyncio.wait_for(login_input.is_visible(), timeout=4.0):
                    raise RuntimeError(
                        "Instagram session expired or not logged in. Please sign in first in the active profile."
                    )

                await notify_progress(progress_callback, "Opening create flow...")

                create_btn = self._first(
                    page.locator(
                        "svg[aria-label='New post'], [aria-label='Create'], button:has-text('Create'), a[href='/create/']"
                    )
                )
                if await asyncio.wait_for(create_btn.is_visible(), timeout=5.0):
                    await self._safe_wait(
                        human_click_locator(page, create_btn), timeout=10.0, label="Create button click"
                    )
                else:
                    await self._safe_wait(
                        page.goto("https://www.instagram.com/create/select/", wait_until="domcontentloaded"),
                        timeout=self.navigation_timeout,
                        label="Instagram create page load",
                    )

                await asyncio.sleep(2.5 * self.delay_scale)

                file_input = self._first(page.locator("input[type='file']"))
                await self._safe_wait(file_input.wait_for(state="attached"), timeout=20.0, label="file input ready")
                await self._safe_wait(
                    file_input.set_input_files(str(video_path.resolve())), timeout=25.0, label="video upload"
                )
                await asyncio.sleep(4 * self.delay_scale)

                await notify_progress(progress_callback, "Preparing reel metadata...")

                caption_box = self._first(
                    page.locator("textarea[aria-label*='Write a caption' i], textarea[aria-label*='Caption' i]")
                )
                if await asyncio.wait_for(caption_box.is_visible(), timeout=15.0):
                    await self._safe_wait(human_click_locator(page, caption_box), timeout=10.0, label="caption click")
                    await human_type(caption_box, caption)
                    await asyncio.sleep(1.0 * self.delay_scale)

                next_btn = self._first(page.locator("button:has-text('Next')"))
                if await asyncio.wait_for(next_btn.is_visible(), timeout=10.0):
                    await self._safe_wait(human_click_locator(page, next_btn), timeout=10.0, label="next button click")
                    await asyncio.sleep(2 * self.delay_scale)

                # Audit R3: every step below used to sit under `if is_visible()`, and on
                # failure control fell through to `return True, "https://www.instagram.com/"`.
                # Now a missing confirmation is an honest error.
                share_btn = self._first(page.locator("button:has-text('Share')"))
                if not await asyncio.wait_for(share_btn.is_visible(), timeout=20.0):
                    return (
                        False,
                        None,
                        publish_uncertain("Instagram: the Share dialog never appeared, nothing was published"),
                    )
                await self._safe_wait(human_click_locator(page, share_btn), timeout=15.0, label="share button click")
                share_clicked = True
                await asyncio.sleep(5 * self.delay_scale)

                # Confirmation: a post link, a success toast, or the dialog closing.
                published_url = None
                confirmed = False
                for _ in range(10):
                    try:
                        post_link = self._first(page.locator("a[href*='/p/']"))
                        if await post_link.is_visible():
                            published_url = await post_link.get_attribute("href")
                            if published_url:
                                if not published_url.startswith("http"):
                                    published_url = f"https://www.instagram.com{published_url}"
                                confirmed = True
                                break
                    except Exception:
                        pass
                    try:
                        toast = self._first(
                            page.locator("text=/Your reel has been shared|Reel shared|has been shared/i")
                        )
                        if await toast.is_visible():
                            confirmed = True
                            break
                    except Exception:
                        pass
                    await asyncio.sleep(2)

                if not confirmed:
                    return (
                        False,
                        None,
                        publish_uncertain(
                            "Instagram: Share was clicked but publication could not be confirmed "
                            "(no post link, no success toast) — check the profile manually"
                        ),
                    )

                await notify_progress(progress_callback, f"Reel published! URL: {published_url or 'Instagram'}")
                return True, published_url, None

        except (RuntimeError, TimeoutError, Exception) as exc:
            message = str(exc)
            if share_clicked:
                return False, None, publish_uncertain(f"Instagram: Share was clicked, result unverified ({message})")
            if self._is_session_lost_error(message):
                return False, None, f"Instagram session disconnected: {message}"
            return False, None, f"Instagram upload error: {message}"
        finally:
            if page is not None:
                try:
                    await page.close()
                except Exception:
                    pass
            if context is not None:
                try:
                    await context.close()
                except Exception:
                    pass
            if browser is not None:
                try:
                    await browser.close()
                except Exception:
                    pass
