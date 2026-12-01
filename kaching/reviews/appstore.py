"""App Store customer reviews of every app in the App Store Connect account.

Only reviews with text show up (a star rating alone is not a customer review
here). Each app's newest PAGE reviews are read; the API doesn't say which app
version a review was written on.
"""
import datetime as dt
import json
import urllib.parse
from collections.abc import Mapping

from ..appstore import _reason, make_token, short_app_name
from ..http import HttpError, NetworkError, call
from ..model import StoreError
from .model import Review, ReviewStore

API = "https://api.appstoreconnect.apple.com/v1"
PAGE = 200   # the API's maximum page size
NEED = "Customer Support(또는 App Manager·Admin)"


def _get(token: str, url: str) -> dict:
    try:
        return json.loads(call(url, headers={"Authorization": f"Bearer {token}"}))
    except HttpError as e:
        raise StoreError(_reason(e, NEED)) from None
    except NetworkError as e:
        raise StoreError(str(e)) from None


def apps(token: str) -> dict[str, str]:
    """App ID → short app name, for every app in the account."""
    found = {}
    url = f"{API}/apps?" + urllib.parse.urlencode({"fields[apps]": "name", "limit": 200})
    while url:
        data = _get(token, url)
        for a in data.get("data", []):
            found[a["id"]] = short_app_name(a["attributes"].get("name") or a["id"])
        url = data.get("links", {}).get("next")
    return found


def parse(data: dict, app: str) -> list[Review]:
    reviews = []
    for r in data.get("data", []):
        a = r.get("attributes") or {}
        try:
            date = dt.datetime.fromisoformat(a["createdDate"]).date()
            rating = int(a["rating"])
        except (KeyError, TypeError, ValueError):
            continue
        reviews.append(Review(r["id"], app, rating, (a.get("title") or "").strip(),
                              (a.get("body") or "").strip(), a.get("territory") or "", "", date))
    return reviews


def fetch(env: Mapping[str, str], today: dt.date) -> list[Review]:
    token = make_token(env["ASC_KEY_ID"].strip(), env["ASC_ISSUER_ID"].strip(), env["ASC_PRIVATE_KEY"])
    query = urllib.parse.urlencode({
        "sort": "-createdDate", "limit": PAGE,
        "fields[customerReviews]": "rating,title,body,createdDate,territory",
    })
    reviews = []
    for app_id, name in apps(token).items():
        reviews += parse(_get(token, f"{API}/apps/{app_id}/customerReviews?{query}"), name)
    return reviews


STORE = ReviewStore(
    key="appstore",
    title="App Store",
    env=("ASC_KEY_ID", "ASC_ISSUER_ID", "ASC_PRIVATE_KEY"),
    fetch=fetch,
)
