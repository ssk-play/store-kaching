"""Small urllib wrapper: retries on rate limits and transient errors."""
import sys
import time
import urllib.error
import urllib.parse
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
            why = f"HTTP {e.code}"
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            reason = getattr(e, "reason", e)
            if attempt == tries:
                raise NetworkError(f"네트워크 오류: {type(reason).__name__}") from None
            delay = wait * attempt
            why = type(reason).__name__
        delay = min(delay, 60)
        _log_retry(url, attempt + 1, tries, why, delay)
        time.sleep(delay)
    raise AssertionError("unreachable")


def _log_retry(url: str, attempt: int, tries: int, why: str, delay: float) -> None:
    # Public Actions log: the host only. The path or query may hold a token
    # (Telegram) or an account identifier; headers and the body are left out.
    host = urllib.parse.urlsplit(url).hostname or "?"
    print(f"재시도 {attempt}/{tries}: {host} {why}, {delay:g}초 대기", file=sys.stderr, flush=True)


def _retry_after(value: str | None) -> float | None:
    try:
        return float(value) if value else None
    except ValueError:
        return None
