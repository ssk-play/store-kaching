"""USD exchange rates, to put the App Store's many payout currencies on one scale."""
import datetime as dt
import email.utils
import json
from dataclasses import dataclass

from .http import call

SOURCE = "open.er-api.com"
URL = "https://open.er-api.com/v6/latest/USD"   # free, no key; daily rates (ExchangeRate-API)


@dataclass(frozen=True)
class Rates:
    per_usd: dict[str, float]   # currency → units per 1 USD
    date: dt.date


def usd_rates() -> Rates | None:
    """Today's rates, or None if they can't be had (amounts then stay per currency)."""
    try:
        data = json.loads(call(URL, timeout=20, tries=3))
        if data.get("result") != "success":
            return None
        updated = email.utils.parsedate_to_datetime(data["time_last_update_utc"]).date()
        return Rates({k: float(v) for k, v in data["rates"].items() if v}, updated)
    except Exception:   # rates are a nicety; never fail the digest over them
        return None
