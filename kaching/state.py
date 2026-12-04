"""What has been reported already, carried between runs in the Actions cache.

Holds only dates and failure counters, never sales figures: the cache of a
public repository can be read by workflows other than this one.

    {"stores": {"appstore": {"sent": ["2026-11-29", ...],
                             "failures": 0, "failing_since": null}},
     "last_sent": "2026-12-01"}

`last_sent` is the last UTC day a message went out, so the "nothing new" line
goes out at most once a day and not at all on a day that already had news.
"""
import datetime as dt
import json
from pathlib import Path

KEEP_DAYS = 45   # longer than any store's lookback window


def load(path: Path | None) -> dict | None:
    """None when there is no state yet (first run, or the cache expired)."""
    if path is None or not path.exists():
        return None
    data = json.loads(path.read_text())
    return data if isinstance(data.get("stores"), dict) else None


def store_entry(state: dict | None, key: str) -> dict | None:
    if state is None:
        return None
    return state["stores"].get(key)


def sent_dates(entry: dict | None) -> set[dt.date]:
    return {dt.date.fromisoformat(d) for d in (entry or {}).get("sent", [])}


def last_sent(state: dict | None) -> dt.date | None:
    day = (state or {}).get("last_sent")
    return dt.date.fromisoformat(day) if day else None


def save(path: Path, state: dict, today: dt.date) -> None:
    cutoff = today - dt.timedelta(days=KEEP_DAYS)
    for entry in state["stores"].values():
        entry["sent"] = sorted(d for d in set(entry.get("sent", []))
                               if dt.date.fromisoformat(d) >= cutoff)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n")
