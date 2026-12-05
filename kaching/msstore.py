"""Microsoft Store add-on (in-app) acquisitions, from the Store analytics API.

Covers every app in the Partner Center account. The API gives what customers
paid and the tax in it, in USD, but no net amount, so the Store fee is taken
off here (FEE). Data lags about two days, so only days at least SETTLE_DAYS
old count: a newer day may not be complete yet, and a day is reported only
once.
"""
import datetime as dt
import json
import re
import urllib.parse
from collections.abc import Mapping

from .http import HttpError, NetworkError, call
from .model import Fetched, Sale, Store, StoreError

API = "https://manage.devcenter.microsoft.com/v1.0/my"
RESOURCE = "https://manage.devcenter.microsoft.com"
WINDOW_DAYS = 14
SETTLE_DAYS = 2
# Microsoft Store App Developer Agreement: the Store fee on non-game apps and
# their add-ons sold through the Windows Store is 15% (games 12%, Xbox 30%).
# Every app in this account is a non-game Windows app.
FEE = 0.15


def _token(env: Mapping[str, str]) -> str:
    tenant = env["MS_TENANT_ID"].strip()
    body = urllib.parse.urlencode({
        "grant_type": "client_credentials",
        "client_id": env["MS_CLIENT_ID"].strip(),
        "client_secret": env["MS_CLIENT_SECRET"].strip(),
        "resource": RESOURCE,
    }).encode()
    try:
        resp = json.loads(call(f"https://login.microsoftonline.com/{urllib.parse.quote(tenant)}/oauth2/token",
                               data=body, timeout=30))
    except HttpError as e:
        raise StoreError(_token_reason(e)) from None
    except NetworkError as e:
        raise StoreError(str(e)) from None
    token = resp.get("access_token")
    if not token:
        raise StoreError("토큰 응답에 access_token 없음")
    return token


def _token_reason(e: HttpError) -> str:
    try:
        err = json.loads(e.text())
    except ValueError:
        err = {}
    kind = err.get("error", "")
    aadsts = re.search(r"AADSTS\d+", err.get("error_description", ""))
    code = aadsts.group(0) if aadsts else ""
    hint = {
        "AADSTS7000222": "클라이언트 시크릿 만료, 새 값을 MS_CLIENT_SECRET에",
        "AADSTS7000215": "클라이언트 시크릿 틀림, MS_CLIENT_SECRET 확인",
        "AADSTS700016": "앱 등록 없음, MS_CLIENT_ID 확인",
        "AADSTS90002": "테넌트 없음, MS_TENANT_ID 확인",
        "AADSTS900023": "테넌트 ID 형식 오류, MS_TENANT_ID 확인",
    }.get(code, "")
    tag = " ".join(x for x in (str(e.code), kind, code) if x)
    return f"인증 {tag}" + (f": {hint}" if hint else "")


def _get(token: str, url: str) -> dict:
    try:
        return json.loads(call(url, headers={"Authorization": f"Bearer {token}"}))
    except HttpError as e:
        if e.code == 401:
            raise StoreError("인증 401: 앱 등록이 Partner Center 계정에 연결됐는지 확인") from None
        if e.code == 403:
            raise StoreError("권한 403: Partner Center에서 앱 등록 역할 확인") from None
        raise StoreError(f"HTTP {e.code}") from None
    except NetworkError as e:
        raise StoreError(str(e)) from None


def _pages(token: str, url: str):
    while url:
        data = _get(token, url)
        yield from data.get("value") or data.get("Value") or []
        link = data.get("@nextLink")
        url = link if not link or link.startswith("http") else f"{API}/analytics/{link}"


def apps(token: str) -> dict[str, str]:
    """Store ID → app name, for every app in the account."""
    return {a["id"]: a.get("primaryName") or a["id"] for a in _pages(token, f"{API}/applications?top=100")}


def parse(rows, app_name: str, through: dt.date) -> list[Sale]:
    sales = []
    for r in rows:
        date = dt.date.fromisoformat(r["date"][:10])
        if date > through:
            continue
        qty = int(r.get("acquisitionQuantity") or 0)
        paid = float(r.get("purchasePriceUSDAmount") or 0)
        if qty == 0 and paid == 0:
            continue
        amount = (paid - float(r.get("purchaseTaxUSDAmount") or 0)) * (1 - FEE)
        product = r.get("inAppProductName") or r.get("addonProductId") or "?"
        sales.append(Sale(date, app_name, product, qty, amount, "USD"))
    return sales


def fetch(env: Mapping[str, str], today: dt.date) -> Fetched:
    token = _token(env)
    through = today - dt.timedelta(days=SETTLE_DAYS)
    start = today - dt.timedelta(days=WINDOW_DAYS)
    sales = []
    for app_id, name in apps(token).items():
        query = urllib.parse.urlencode({
            "applicationId": app_id,
            "startDate": start.isoformat(),
            "endDate": through.isoformat(),
            "aggregationLevel": "day",
            "top": 10000,
        })
        sales += parse(_pages(token, f"{API}/analytics/inappacquisitions?{query}"), name, through)
    return Fetched(sales, through, start)


STORE = Store(
    key="msstore",
    title="MS Store",
    env=("MS_TENANT_ID", "MS_CLIENT_ID", "MS_CLIENT_SECRET"),
    fetch=fetch,
)
