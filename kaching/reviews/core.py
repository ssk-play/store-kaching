"""Which reviews are new or edited, the Telegram text, and the state between runs.

State (Actions cache, .state/reviews.json): per store, each review ID sent
with a fingerprint of its text and its date, plus the failure streak.

    {"stores": {"appstore": {"seen": {"<review id>": {"h": "<digest>", "d": "2026-11-14"}},
                             "failures": 0, "failing_since": null, "alerted": null}}}

Reviews are public, so the cache holding their IDs is no secret.
"""
import datetime as dt
import json
from dataclasses import dataclass, field
from pathlib import Path

from .model import Review, ReviewStore

RETAIN_DAYS = 400    # forget a review this old once the store stops returning it
ALERT_AFTER = 2      # consecutive failed runs before a failure is reported
BUDGET = 4000        # per message, in UTF-16 units; Telegram allows 4096


@dataclass
class Outcome:
    store: ReviewStore
    reviews: list[Review] | None = None          # None when the store failed
    error: str | None = None
    changed: list[tuple[Review, bool]] = field(default_factory=list)   # (review, edited)
    alert: bool = False


def load(path: Path | None) -> dict:
    if path is None or not path.exists():
        return {"stores": {}}
    data = json.loads(path.read_text())
    return data if isinstance(data.get("stores"), dict) else {"stores": {}}


def save(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=1, sort_keys=True, ensure_ascii=False) + "\n")


def entry(state: dict, key: str) -> dict:
    e = state["stores"].setdefault(key, {})
    e.setdefault("seen", {})
    e.setdefault("failures", 0)
    e.setdefault("failing_since", None)
    e.setdefault("alerted", None)
    return e


def changes(reviews: list[Review], seen: dict) -> list[tuple[Review, bool]]:
    """Reviews not sent yet, and sent ones whose text or rating changed since
    (edited = True), oldest first."""
    out, ids = [], set()
    for r in reviews:
        if r.id in ids:
            continue   # pages can overlap
        ids.add(r.id)
        known = seen.get(r.id)
        if known is None:
            out.append((r, False))
        elif known.get("h") != r.digest():
            out.append((r, True))
    return sorted(out, key=lambda c: (c[0].date, c[0].app, c[0].id))


def record_failure(e: dict, now: dt.datetime) -> bool:
    """Count one more failed run; True if it should be reported now: once the
    streak reaches ALERT_AFTER runs, then at most once a (UTC) day."""
    e["failures"] = min(e["failures"] + 1, ALERT_AFTER)   # capped: no state churn while down
    e["failing_since"] = e["failing_since"] or now.strftime("%Y-%m-%dT%H:%M")
    return e["failures"] >= ALERT_AFTER and e["alerted"] != now.date().isoformat()


def record_success(e: dict, reviews: list[Review], today: dt.date) -> None:
    """Clear the failure streak and forget old reviews the store no longer returns."""
    e["failures"], e["failing_since"] = 0, None
    current = {r.id for r in reviews}
    cutoff = (today - dt.timedelta(days=RETAIN_DAYS)).isoformat()
    e["seen"] = {k: v for k, v in e["seen"].items() if k in current or v.get("d", "") >= cutoff}


def mark_sent(e: dict, review: Review) -> None:
    e["seen"][review.id] = {"h": review.digest(), "d": review.date.isoformat()}


def review_text(store: ReviewStore, r: Review, edited: bool, korean: str | None = None) -> str:
    """[App Store] AudioCast ★4 (USA) 1.7.5 (수정)
    Title
    Body
    —
    제목 번역
    본문 번역       (`korean`, when given)"""
    head = f"[{store.title}] {r.app} ★{r.rating}"
    if r.territory:
        head += f" ({r.territory})"
    if r.version:
        head += f" {r.version}"
    if edited:
        head += " (수정)"
    return "\n".join(x for x in (head, r.title, r.body, korean and "—\n" + korean) if x)


def failure_text(store: ReviewStore, reason: str, since: str) -> str:
    return f"[{store.title}] 리뷰 조회 실패: {reason} ({since.replace('T', ' ')} UTC부터)"


def utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def clip(text: str, budget: int = BUDGET) -> str:
    if utf16_len(text) <= budget:
        return text
    kept, used = [], 0
    for ch in text:
        used += 2 if ord(ch) > 0xFFFF else 1
        if used > budget - 1:   # room for the ellipsis
            break
        kept.append(ch)
    return "".join(kept) + "…"


def pack(blocks: list[str], budget: int = BUDGET) -> list[tuple[str, list[int]]]:
    """Blocks joined into as few messages as fit, each with the indexes of its
    blocks. A block too long on its own is cut short."""
    messages: list[tuple[str, list[int]]] = []
    for i, block in enumerate(blocks):
        block = clip(block, budget)
        if messages and utf16_len(messages[-1][0]) + 2 + utf16_len(block) <= budget:
            text, idx = messages[-1]
            messages[-1] = (text + "\n\n" + block, idx + [i])
        else:
            messages.append((block, [i]))
    return messages
