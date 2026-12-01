"""Korean translation of a review, from Google Cloud Translation (v2, Basic),
signed in as the Google Play service account (GOOGLE_PLAY_SA_KEY).

Google bills every character sent, so nothing is sent that needn't be: a
review mostly in Hangul, or with no letters, isn't sent at all; empty titles
or bodies are left out; a review's title and body go in one request; and a run
sends at most `limit` characters (TRANSLATE_CHAR_LIMIT, default 20,000), after
which the rest of the run goes out untranslated.

A translation that fails is left out: the review goes out in the original
only. Signing in failing, or a 401/403 (API not enabled, no billing, ...),
stops translating for the rest of the run; other failures do after
MAX_FAILURES. Only the reason is logged, never the key, token or review text.
"""
import json
import re
import sys
from collections.abc import Mapping

from ..googleplay import _token
from ..http import HttpError, NetworkError, call
from ..model import StoreError

URL = "https://translation.googleapis.com/language/translate/v2"
SCOPE = "https://www.googleapis.com/auth/cloud-translation"
KEY_ENV = "GOOGLE_PLAY_SA_KEY"
LIMIT_ENV = "TRANSLATE_CHAR_LIMIT"
DEFAULT_LIMIT = 20_000   # characters per run
TIMEOUT = 10             # seconds per request; one try
MAX_FAILURES = 2         # per run
HANGUL = re.compile(r"[가-힣ㄱ-ㆎ]")
LETTER = re.compile(r"[^\W\d_]")


def is_korean(text: str) -> bool:
    """Most of the letters are Hangul."""
    letters = LETTER.findall(text)
    return bool(letters) and sum(1 for c in letters if HANGUL.match(c)) * 2 > len(letters)


def parse(data, count: int) -> tuple[list[str], list[str]]:
    """(translations, detected source languages) of a v2 translate reply to
    `count` segments."""
    rows = data["data"]["translations"]
    if not isinstance(rows, list) or len(rows) != count:
        raise ValueError("translation count")
    out = [r["translatedText"] for r in rows]
    if not all(isinstance(t, str) for t in out):
        raise ValueError("translatedText")
    return out, [r.get("detectedSourceLanguage") or "" for r in rows]


def http_reason(e: HttpError) -> str:
    """"HTTP 403 SERVICE_DISABLED" — the status from Google's error body, not
    its message (which names the project)."""
    try:
        err = json.loads(e.text()).get("error", {})
        status = err.get("status") or ""
        reason = next((x.get("reason") for x in err.get("details", []) if x.get("reason")), "")
    except (ValueError, AttributeError, TypeError):
        status = reason = ""
    return " ".join(x for x in (f"HTTP {e.code}", status, reason) if x)


class Translator:
    def __init__(self, raw_key: str = "", limit: int = DEFAULT_LIMIT):
        self.raw_key = raw_key.strip()
        self.limit = limit
        self.token: str | None = None
        self.used = 0          # characters sent this run
        self.done = 0          # reviews translated
        self.failures = 0
        self.stopped: str | None = None   # why the rest of the run isn't translated

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "Translator":
        raw = env.get(LIMIT_ENV, "").strip()
        try:
            limit = int(raw) if raw else DEFAULT_LIMIT
            if limit < 0:
                raise ValueError
        except ValueError:
            print(f"{LIMIT_ENV}가 0 이상의 정수가 아님, 기본 {DEFAULT_LIMIT}자로", file=sys.stderr)
            limit = DEFAULT_LIMIT
        return cls(env.get(KEY_ENV, ""), limit)

    def stop(self, why: str) -> None:
        if self.stopped is None:
            self.stopped = why
            print(f"번역 중단(이번 실행의 남은 리뷰는 원문만): {why}", file=sys.stderr)

    def fail(self, why: str) -> None:
        self.failures += 1
        print(f"번역 실패: {why}", file=sys.stderr)
        if self.failures >= MAX_FAILURES:
            self.stop(f"{MAX_FAILURES}번 실패")

    def korean(self, parts: list[str]) -> str | None:
        """The non-empty `parts` (title, body) in Korean, one per line, or None
        when they already are Korean, there is nothing to translate, or the
        translation is skipped or failed."""
        parts = [p.strip() for p in parts if p and p.strip()]
        text = "\n".join(parts)
        if not LETTER.search(text) or is_korean(text) or self.stopped:
            return None
        if not self.raw_key:
            self.stop(f"{KEY_ENV} 없음")
            return None
        size = sum(len(p) for p in parts)   # Google counts code points, as len() does
        if self.used + size > self.limit:
            self.stop(f"실행당 상한 {self.limit}자 ({LIMIT_ENV})")
            return None
        try:
            if self.token is None:
                self.token = _token(self.raw_key, SCOPE)
            self.used += size
            body = json.dumps({"q": parts, "target": "ko", "format": "text"}).encode()
            out, sources = parse(json.loads(call(URL, data=body, timeout=TIMEOUT, tries=1, headers={
                "Authorization": f"Bearer {self.token}", "Content-Type": "application/json; charset=utf-8"})),
                len(parts))
        except StoreError as e:            # signing in
            self.stop(f"인증 실패: {e}")
            return None
        except HttpError as e:
            if e.code in (401, 403):
                self.stop(http_reason(e) + ": Cloud Translation API 사용 설정·결제 연결 확인")
            else:
                self.fail(http_reason(e))
            return None
        except NetworkError as e:
            self.fail(str(e))
            return None
        except Exception as e:             # never hold a review back over its translation
            self.fail(f"응답 형식 {type(e).__name__}")
            return None
        out = "\n".join(t.strip() for t in out if t.strip())
        if all(s == "ko" for s in sources) or not out or out == text:
            return None
        self.done += 1
        return out

    def summary(self) -> str:
        return f"번역 {self.done}건, {self.used}자 보냄 (상한 {self.limit}자)"
