"""Small urllib wrapper: retries on rate limits and transient errors."""
import time
import urllib.error
import urllib.request

RETRY_CODES = {429, 500, 502, 503, 504}


class HttpError(Exception):
    def __init__(self, code: int, body: bytes):
        super().__init__(f"HTTP {code}")
        self.code = code
        self.body = body

    def text(self, limit: int = 2000) -> str:
        return self.body[:limit].decode("utf-8", errors="replace")


class NetworkError(Exception):
    pass


def call(url: str, *, data: bytes | None = None, headers: dict | None = None,
         timeout: float = 60, tries: int = 5, wait: float = 5) -> bytes:
    """GET (or POST when `data` is given) and return the body.

    Raises HttpError or NetworkError. Neither carries the URL, which may hold
    a token (Telegram) or an account identifier."""
    req = urllib.request.Request(url, data=data, headers=headers or {})
    for attempt in range(1, tries + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            body = e.read()
            if e.code not in RETRY_CODES or attempt == tries:
                raise HttpError(e.code, body) from None
            delay = _retry_after(e.headers.get("Retry-After")) or wait * attempt
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if attempt == tries:
                reason = getattr(e, "reason", e)
                raise NetworkError(f"네트워크 오류: {type(reason).__name__}") from None
            delay = wait * attempt
        time.sleep(min(delay, 60))
    raise AssertionError("unreachable")


def _retry_after(value: str | None) -> float | None:
    try:
        return float(value) if value else None
    except ValueError:
        return None
