"""What has been reported already, carried between runs in the Actions cache.

Dates and failure counters are kept in the clear. The cache of a public
repository can be read by workflows other than this one (a fork's pull
request among them), so sales figures are never stored in the clear: each
store's per-day summaries of the last days sent (`sums`) are encrypted with
a key derived from TELEGRAM_BOT_TOKEN, a secret such workflows don't get.

    {"stores": {"appstore": {"sent": ["2026-11-29", ...],
                             "failures": 0, "failing_since": null,
                             "sums": "<base64 AES-GCM>"}},
     "last_sent": "2026-12-01"}

`sums` opens to {"2026-11-29": [[app, product, currency, qty, amount], ...]},
the amounts in the store's own currency. When it can't be opened (no token,
or the token was changed) it is as if there were none: the days' current
figures become the new baseline, silently.

`last_sent` is the last UTC day a message went out, so the "nothing new" line
goes out at most once a day and not at all on a day that already had news.
The backup run stops when it is today. A store whose failure the backup run
reported also has `backup_told`, that day, so the run after it doesn't report
the same failure again. Either may be missing.
"""
import base64
import datetime as dt
import json
import os
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

KEEP_DAYS = 45   # longer than any store's lookback window

# (app, product, currency) → (qty, amount rounded to cents)
Summary = dict[tuple[str, str, str], tuple[int, float]]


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


def backup_told(entry: dict | None) -> dt.date | None:
    day = (entry or {}).get("backup_told")
    return dt.date.fromisoformat(day) if day else None


def sums_key(secret: str) -> bytes | None:
    """The key for `sums`, or None without a secret to derive it from."""
    if not secret.strip():
        return None
    return HKDF(hashes.SHA256(), 32, salt=None, info=b"kaching state sums v1").derive(secret.strip().encode())


def seal(key: bytes, store: str, sums: dict[dt.date, Summary]) -> str:
    plain = {d.isoformat(): sorted([*k, *v] for k, v in s.items()) for d, s in sums.items()}
    nonce = os.urandom(12)
    data = AESGCM(key).encrypt(nonce, json.dumps(plain, sort_keys=True).encode(), store.encode())
    return base64.b64encode(nonce + data).decode()


def unseal(key: bytes | None, store: str, entry: dict | None) -> dict[dt.date, Summary] | None:
    """The store's stored summaries; None when there are none or they can't be read."""
    text = (entry or {}).get("sums")
    if key is None or not text:
        return None
    try:
        raw = base64.b64decode(text)
        plain = json.loads(AESGCM(key).decrypt(raw[:12], raw[12:], store.encode()))
        return {dt.date.fromisoformat(d): {(a, p, c): (int(q), float(m)) for a, p, c, q, m in rows}
                for d, rows in plain.items()}
    except (InvalidTag, ValueError, TypeError):
        return None


def save(path: Path, state: dict, today: dt.date) -> None:
    cutoff = today - dt.timedelta(days=KEEP_DAYS)
    for entry in state["stores"].values():
        entry["sent"] = sorted(d for d in set(entry.get("sent", []))
                               if dt.date.fromisoformat(d) >= cutoff)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n")
