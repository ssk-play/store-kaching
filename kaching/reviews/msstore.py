"""Microsoft Store reviews of every app in the Partner Center account, from
the Store analytics API.

A star rating without text is a review here too. Reviews show up one to
three days late, so each run looks WINDOW_DAYS back.
"""
import datetime as dt
import urllib.parse
from collections.abc import Mapping

from ..msstore import API, _pages, _token, apps
from .model import Review, ReviewStore

WINDOW_DAYS = 60


def parse_date(text: str) -> dt.date:
    """"2026-11-30T04:51:07" (documented) or "11/30/2026 4:51:07 AM" (seen)."""
    try:
        return dt.date.fromisoformat(text[:10])
    except ValueError:
        return dt.datetime.strptime(text.split()[0], "%m/%d/%Y").date()


def short_version(version: str) -> str:
    """"1.7.4.0" → "1.7.4": Store package versions always end in .0."""
    parts = version.split(".")
    return ".".join(parts[:3]) if len(parts) == 4 and parts[3] == "0" else version


def parse(rows, app: str) -> list[Review]:
    reviews = []
    for r in rows:
        try:
            date = parse_date(r["date"])
            rating = int(r["rating"])
        except (KeyError, TypeError, ValueError):
            continue
        reviews.append(Review(r["id"], app, rating, (r.get("reviewTitle") or "").strip(),
                              (r.get("reviewText") or "").strip(), r.get("market") or "",
                              short_version(r.get("packageVersion") or ""), date))
    return reviews


def fetch(env: Mapping[str, str], today: dt.date) -> list[Review]:
    token = _token(env)
    reviews = []
    for app_id, name in apps(token).items():
        query = urllib.parse.urlencode({
            "applicationId": app_id,
            "startDate": (today - dt.timedelta(days=WINDOW_DAYS)).isoformat(),
            "endDate": today.isoformat(),
            "orderby": "date desc",
            "top": 1000,
        })
        reviews += parse(_pages(token, f"{API}/analytics/reviews?{query}"), name)
    return reviews


STORE = ReviewStore(
    key="msstore",
    title="MS Store",
    env=("MS_TENANT_ID", "MS_CLIENT_ID", "MS_CLIENT_SECRET"),
    fetch=fetch,
)
