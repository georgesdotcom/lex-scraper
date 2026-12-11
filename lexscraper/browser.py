import logging
import time
from dataclasses import dataclass
from pathlib import Path
from urllib import robotparser
from urllib.parse import urlparse

from .fetch import RETRY_STATUS, ChallengeError, FetchError, RobotsBlocked

log = logging.getLogger("lexscraper")

CHALLENGE_MARKERS = ("gokuprops", "challenge.js")


@dataclass
class PageResponse:
    """What the rest of the program needs from an answer."""
    text: str
    content: bytes = b""
    status_code: int = 200


class _Transient(Exception):
    """A failure that is worth another try."""


def looks_like_challenge(html: str, small_ok: bool = False) -> bool:
    """The bot check is a small page whose script solves a puzzle and then
    reloads the real page. A big page is always the real one."""
    stripped = html.strip()
    if len(stripped) >= 3000:
        return False
    lower = stripped.lower()
    if any(marker in lower for marker in CHALLENGE_MARKERS):
        return True
    return (not small_ok) and len(stripped) < 500


class BrowserFetcher:
    """Same job as PoliteFetcher (get, get_pdf, close) but it uses a real
    browser, so the site's bot check can run its script and let us in."""

    def __init__(self, config, sleep=time.sleep, clock=time.monotonic,
                 headless=True, challenge_wait=20.0):
        self.config = config
        self._sleep = sleep
        self._clock = clock
        self._headless = headless
        self._challenge_wait = challenge_wait
        self._last_request = None
        self._robots = {}
        self._pw = None
        self._browser = None
        self._context = None
        self._page = None
        self._error = Exception

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self) -> None:
        for thing in (self._context, self._browser):
            try:
                if thing is not None:
                    thing.close()
            except Exception:
                pass
        if self._pw is not None:
            try:
                self._pw.stop()
            except Exception:
                pass
        self._pw = self._browser = self._context = self._page = None

    def _start(self) -> None:
        if self._page is not None:
            return
        try:
            from playwright.sync_api import Error as PlaywrightError
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise FetchError("Playwright is not installed. Run: pip install playwright")
        self._error = PlaywrightError
        self._pw = sync_playwright().start()

        problems = []
        for options in ({"channel": "msedge"}, {"channel": "chrome"}, {}):
            try:
                self._browser = self._pw.chromium.launch(headless=self._headless, **options)
                break
            except Exception as error:
                name = options.get("channel", "bundled chromium")
                problems.append(f"{name}: {str(error).splitlines()[0]}")
        if self._browser is None:
            self.close()
            raise FetchError(
                "No browser could be started (" + "; ".join(problems) + "). "
                "Install Microsoft Edge or Chrome, or run: python -m playwright install chromium"
            )
        self._context = self._browser.new_context(user_agent=self.config.user_agent)
        self._page = self._context.new_page()

    def _throttle(self) -> None:
        if self._last_request is not None:
            wait = self.config.delay_seconds - (self._clock() - self._last_request)
            if wait > 0:
                self._sleep(wait)
        self._last_request = self._clock()

    def _navigate(self, url: str, small_ok: bool = False) -> str:
        """Open a page in the browser and return its HTML once the bot check
        (if any) has let us through."""
        self._start()
        self._throttle()
        try:
            response = self._page.goto(url, wait_until="domcontentloaded", timeout=60000)
        except self._error as error:
            raise _Transient(str(error).splitlines()[0])
        status = response.status if response else 200
        if status in RETRY_STATUS:
            raise _Transient(f"HTTP {status}")

        waited = 0.0
        html = ""
        while True:
            try:
                html = self._page.content()
            except self._error:
                html = ""          # the page is reloading right now
            if html and not looks_like_challenge(html, small_ok):
                break
            if waited >= self._challenge_wait:
                raise ChallengeError(
                    f"{url} stayed on the bot check for {self._challenge_wait:.0f} seconds."
                )
            self._page.wait_for_timeout(1000)
            waited += 1.0

        if 400 <= status < 600:
            raise FetchError(f"HTTP {status} for {url}")
        return html

    def _allowed(self, url: str) -> bool:
        parts = urlparse(url)
        base = f"{parts.scheme}://{parts.netloc}"
        if base not in self._robots:
            parser = robotparser.RobotFileParser()
            try:
                self._navigate(base + "/robots.txt", small_ok=True)
                text = self._page.inner_text("body")
                if text.strip():
                    parser.parse(text.splitlines())
                else:
                    parser.allow_all = True
                    log.warning("robots.txt was empty, treating the site as allowed")
            except (_Transient, FetchError) as error:
                parser.allow_all = True
                log.warning("robots.txt could not be read (%s), treating the site as allowed", error)
            self._robots[base] = parser
        return self._robots[base].can_fetch(self.config.user_agent, url)

    def get(self, url: str) -> PageResponse:
        if not self._allowed(url):
            raise RobotsBlocked(f"robots.txt does not allow {url}")

        tries = self.config.max_retries + 1
        last_error = "no attempt made"
        for attempt in range(tries):
            try:
                html = self._navigate(url)
                return PageResponse(text=html, content=html.encode("utf-8"))
            except _Transient as error:
                last_error = str(error)
            if attempt < tries - 1:
                wait = self.config.delay_seconds * 2 ** (attempt + 1)
                log.warning("%s for %s, retry %s of %s in %.1fs", last_error, url, attempt + 1, tries - 1, wait)
                self._sleep(wait)
        raise FetchError(f"Giving up on {url} after {tries} tries: {last_error}")

    def get_pdf(self, url: str) -> bytes:
        if not self._allowed(url):
            raise RobotsBlocked(f"robots.txt does not allow {url}")
        self._start()

        # First way: ask with the browser's cookies (they carry the bot-check pass).
        content = b""
        self._throttle()
        try:
            answer = self._context.request.get(url, timeout=60000)
            if answer.status == 200:
                content = answer.body()
        except self._error:
            pass

        # Second way: let the page itself open the link and save the download.
        if not content.startswith(b"%PDF"):
            content = self._download_with_page(url)

        if not content.startswith(b"%PDF"):
            raise FetchError(f"{url} did not return a PDF file")
        return content

    def _download_with_page(self, url: str) -> bytes:
        self._throttle()
        try:
            with self._page.expect_download(timeout=30000) as info:
                try:
                    self._page.goto(url, wait_until="commit", timeout=60000)
                except self._error:
                    pass           # "Download is starting" is reported as an error
            return Path(info.value.path()).read_bytes()
        except Exception:
            return b""