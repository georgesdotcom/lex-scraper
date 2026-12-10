import logging
import time
from urllib import robotparser
from urllib.parse import urlparse

import httpx

log = logging.getLogger("lexscraper")

RETRY_STATUS = {429, 500, 502, 503, 504}


class FetchError(Exception):
    """A request failed and will not be retried any more."""


class RobotsBlocked(FetchError):
    """robots.txt does not allow this address."""


class ChallengeError(FetchError):
    """The site answered with an empty 202 page (a bot check), not real content."""


class PoliteFetcher:
    def __init__(self, config, transport=None, sleep=time.sleep, clock=time.monotonic):
        self.config = config
        self._sleep = sleep
        self._clock = clock
        self._last_request = None
        self._robots = {}
        self._client = httpx.Client(
            headers={"User-Agent": config.user_agent},
            timeout=30.0,
            follow_redirects=True,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _throttle(self) -> None:
        """Wait so that two requests are at least delay_seconds apart."""
        if self._last_request is not None:
            wait = self.config.delay_seconds - (self._clock() - self._last_request)
            if wait > 0:
                self._sleep(wait)
        self._last_request = self._clock()

    def _raw_get(self, url: str) -> httpx.Response:
        self._throttle()
        return self._client.get(url)

    def _allowed(self, url: str) -> bool:
        parts = urlparse(url)
        base = f"{parts.scheme}://{parts.netloc}"
        if base not in self._robots:
            parser = robotparser.RobotFileParser()
            try:
                response = self._raw_get(base + "/robots.txt")
                if response.status_code == 200:
                    parser.parse(response.text.splitlines())
                elif response.status_code in (401, 403):
                    parser.disallow_all = True
                else:
                    parser.allow_all = True
                    log.warning("robots.txt answered HTTP %s, treating the site as allowed", response.status_code)
            except httpx.TransportError as error:
                parser.allow_all = True
                log.warning("robots.txt could not be read (%s), treating the site as allowed", error)
            self._robots[base] = parser
        return self._robots[base].can_fetch(self.config.user_agent, url)

    @staticmethod
    def _retry_after(response: httpx.Response):
        value = response.headers.get("Retry-After", "")
        return float(value) if value.isdigit() else None

    def get(self, url: str) -> httpx.Response:
        if not self._allowed(url):
            raise RobotsBlocked(f"robots.txt does not allow {url}")

        last_error = "no attempt made"
        tries = self.config.max_retries + 1
        for attempt in range(tries):
            wait_hint = None
            try:
                response = self._raw_get(url)
            except httpx.TransportError as error:
                last_error = f"{type(error).__name__}: {error}"
            else:
                code = response.status_code
                if code == 202 and not response.content:
                    raise ChallengeError(
                        f"{url} answered with an empty 202 page (bot check). "
                        "Set render_js: true in the config."
                    )
                if code in RETRY_STATUS:
                    last_error = f"HTTP {code}"
                    wait_hint = self._retry_after(response)
                elif code >= 400:
                    raise FetchError(f"HTTP {code} for {url}")
                else:
                    return response

            if attempt < tries - 1:
                backoff = self.config.delay_seconds * 2 ** (attempt + 1)
                wait = max(backoff, wait_hint or 0)
                log.warning("%s for %s, retry %s of %s in %.1fs", last_error, url, attempt + 1, tries - 1, wait)
                self._sleep(wait)

        raise FetchError(f"Giving up on {url} after {tries} tries: {last_error}")

    def get_pdf(self, url: str) -> bytes:
        content = self.get(url).content
        if not content.startswith(b"%PDF"):
            raise FetchError(f"{url} did not return a PDF file")
        return content