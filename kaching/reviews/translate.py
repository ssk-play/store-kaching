"""Korean translation of a review, from Google Translate's keyless web endpoint
(the one translate.google.com's widgets use; free, unofficial, no quota
published). A translation that fails is left out: the review goes out in the
original only, and after MAX_FAILURES failures in a run the rest of that run
doesn't try, so a translator that is down costs seconds, not the run.
"""
import json
import re
import sys
import urllib.parse

from ..http import HttpError, NetworkError, call

URL = "https://translate.googleapis.com/translate_a/single"
TIMEOUT = 5          # seconds per request; one try
MAX_FAILURES = 2     # per run
HANGUL = re.compile(r"[가-힣ㄱ-ㆎ]")
LETTER = re.compile(r"[^\W\d_]")


def is_korean(text: str) -> bool:
    """Most of the letters are Hangul."""
    letters = LETTER.findall(text)
    return bool(letters) and sum(1 for c in letters if HANGUL.match(c)) * 2 > len(letters)


def parse(data) -> tuple[str, str]:
    """(translation, detected source language) of a translate_a/single reply."""
    text = "".join(seg[0] for seg in data[0] if seg and isinstance(seg[0], str))
    return text, data[2] if len(data) > 2 and isinstance(data[2], str) else ""


class Translator:
    def __init__(self):
        self.failures = 0

    def korean(self, text: str) -> str | None:
        """`text` in Korean, or None when it already is Korean, there is
        nothing to translate, or the translator failed."""
        text = text.strip()
        if not LETTER.search(text) or is_korean(text) or self.failures >= MAX_FAILURES:
            return None
        query = urllib.parse.urlencode({"client": "gtx", "sl": "auto", "tl": "ko", "dt": "t"})
        try:
            # POST: a long review would not fit in a URL.
            data = json.loads(call(f"{URL}?{query}", data=urllib.parse.urlencode({"q": text}).encode(),
                                   headers={"Content-Type": "application/x-www-form-urlencoded;charset=utf-8"},
                                   timeout=TIMEOUT, tries=1))
            out, source = parse(data)
        except Exception as e:   # never hold a review back over its translation
            self.failures += 1
            why = str(e) if isinstance(e, (HttpError, NetworkError)) else type(e).__name__
            print(f"번역 실패: {why}", file=sys.stderr)
            return None
        out = out.strip()
        if source == "ko" or not out or out == text:
            return None
        return out
