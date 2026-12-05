"""App Store Connect daily sales summary (Sales and Trends, SALES/SUMMARY 1_1).

Amounts are developer proceeds (after Apple's commission) in the currency
Apple pays out for the storefront, so one day mixes many currencies.
Reports for a day appear about a day later; a day not out yet is a 404.
"""
import base64
import csv
import datetime as dt
import gzip
import io
import json
import time
import urllib.parse
from collections.abc import Mapping

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils

from .http import HttpError, NetworkError, call
from .model import Fetched, Sale, Store, StoreError

API = "https://api.appstoreconnect.apple.com/v1/salesReports"
WINDOW_DAYS = 10   # how many past days each run asks for


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def make_token(key_id: str, issuer: str, pem: str, now: float | None = None) -> str:
    """ES256 JWT for the App Store Connect API (valid 10 minutes)."""
    now = int(time.time() if now is None else now)
    header = {"alg": "ES256", "kid": key_id, "typ": "JWT"}
    claims = {"iss": issuer, "iat": now, "exp": now + 600, "aud": "appstoreconnect-v1"}
    signing_input = (_b64(json.dumps(header, separators=(",", ":")).encode()) + "." +
                     _b64(json.dumps(claims, separators=(",", ":")).encode()))
    try:
        key = serialization.load_pem_private_key(pem.strip().encode() + b"\n", password=None)
    except ValueError:
        raise StoreError("개인 키를 읽지 못함, ASC_PRIVATE_KEY 형식 확인") from None
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        raise StoreError("개인 키가 EC 키가 아님, ASC_PRIVATE_KEY 확인")
    r, s = utils.decode_dss_signature(key.sign(signing_input.encode(), ec.ECDSA(hashes.SHA256())))
    return signing_input + "." + _b64(r.to_bytes(32, "big") + s.to_bytes(32, "big"))


def _reason(e: HttpError, need: str = "Sales") -> str:
    try:
        err = json.loads(e.text())["errors"][0]
        code = err.get("code", "")
    except (ValueError, KeyError, IndexError, TypeError):
        code = ""
    tag = f"{e.code} {code}".strip()
    if e.code == 401:
        return f"인증 {tag}: 키 폐기·만료 또는 ASC_KEY_ID·ASC_ISSUER_ID 확인"
    if e.code == 403:
        return f"권한 {tag}: 키 역할에 {need} 권한 필요"
    return f"HTTP {tag}"


def _report(token: str, vendor: str, date: dt.date) -> str | None:
    """The day's TSV, or None if Apple has no report for it (yet)."""
    query = urllib.parse.urlencode({
        "filter[frequency]": "DAILY",
        "filter[reportType]": "SALES",
        "filter[reportSubType]": "SUMMARY",
        "filter[version]": "1_1",
        "filter[vendorNumber]": vendor,
        "filter[reportDate]": date.isoformat(),
    })
    try:
        body = call(f"{API}?{query}", headers={
            "Authorization": f"Bearer {token}", "Accept": "application/a-gzip"})
    except HttpError as e:
        if e.code == 404:
            return None
        raise StoreError(_reason(e)) from None
    except NetworkError as e:
        raise StoreError(str(e)) from None
    return gzip.decompress(body).decode("utf-8")


def short_app_name(title: str) -> str:
    # "AudioCast: Wireless PC Audio" → "AudioCast"
    return title.split(":")[0].split(" - ")[0].strip() or title


def parse(reports: Mapping[dt.date, str]) -> list[Sale]:
    """Paid rows (proceeds ≠ 0) of each day's report as Sales.

    In-app purchases name their app by the app's SKU in "Parent Identifier";
    the app's own rows (downloads, updates) give its title."""
    days = {date: list(csv.DictReader(io.StringIO(text), delimiter="\t"))
            for date, text in reports.items()}
    titles = {}
    for rows in days.values():
        for r in rows:
            if not (r.get("Parent Identifier") or "").strip():
                titles[r["SKU"].strip()] = r["Title"].strip()

    sales = []
    for date, rows in days.items():
        for r in rows:
            try:
                units = int(float(r["Units"]))
                proceeds = float(r["Developer Proceeds"])
            except (KeyError, ValueError):
                continue
            if units == 0 or proceeds == 0:
                continue   # free downloads, updates, re-downloads
            parent = (r.get("Parent Identifier") or "").strip()
            title = r["Title"].strip()
            if parent:
                app = short_app_name(titles.get(parent, parent))
                product = title
                if product.lower().startswith(app.lower() + " "):
                    product = product[len(app):].strip()   # "AudioCast Pro Monthly" → "Pro Monthly"
            else:
                app, product = short_app_name(title), "앱 구매"
            sales.append(Sale(date, app, product, units, units * proceeds,
                              r["Currency of Proceeds"].strip()))
    return sales


def fetch(env: Mapping[str, str], today: dt.date) -> Fetched:
    token = make_token(env["ASC_KEY_ID"].strip(), env["ASC_ISSUER_ID"].strip(), env["ASC_PRIVATE_KEY"])
    vendor = env["ASC_VENDOR_NUMBER"].strip()
    reports = {}
    for back in range(1, WINDOW_DAYS + 1):
        date = today - dt.timedelta(days=back)
        text = _report(token, vendor, date)
        if text is not None:
            reports[date] = text
    if not reports:
        raise StoreError(f"최근 {WINDOW_DAYS}일 리포트가 하나도 없음")
    # Days without a report (not out yet, or a gap) are unknown, so coverage
    # is the unbroken run of reports up to the latest one.
    since = max(reports)
    while since - dt.timedelta(days=1) in reports:
        since -= dt.timedelta(days=1)
    return Fetched(parse(reports), max(reports), since)


STORE = Store(
    key="appstore",
    title="App Store",
    env=("ASC_KEY_ID", "ASC_ISSUER_ID", "ASC_VENDOR_NUMBER", "ASC_PRIVATE_KEY"),
    fetch=fetch,
)
