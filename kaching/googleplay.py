"""Google Play estimated sales, from the monthly report in the developer
account's Cloud Storage bucket (gs://<bucket>/sales/salesreport_YYYYMM.zip).

Amounts are net: what buyers were charged ("Charged Amount") less the tax
in it ("Taxes Collected") and Google's fee (fee_rate), in the buyer's
currency, so one day mixes many currencies.
Google rewrites the month's file about once a day, adding orders charged or
refunded recently; an order can take a couple of days to show up. So a day
counts only once a file written SETTLE_DAYS after it exists. The previous
month's file is read too: its last days land after the month has turned, and
it keeps being rewritten for the first days of the new month.

Refund rows repeat the original order with its original charge date and a
negative amount, so a refund lands on the day of the purchase.
"""
import base64
import csv
import datetime as dt
import io
import json
import time
import urllib.parse
import zipfile
from collections.abc import Mapping

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from .appstore import short_app_name
from .http import HttpError, NetworkError, call
from .model import Fetched, Sale, Store, StoreError

TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/devstorage.read_only"
STORAGE = "https://storage.googleapis.com/storage/v1/b"
WINDOW_DAYS = 14   # days back that count; well under state.KEEP_DAYS
SETTLE_DAYS = 2
COLUMNS = ("Order Charged Date", "Financial Status", "Product Title", "Package ID", "Product Type",
           "Currency of Sale", "Taxes Collected", "Charged Amount", "Base Plan or Purchase Option ID",
           "First USD 1M Eligible")

# Google's fee, as the account's earnings reports (earnings/*.zip) charge it.
# Checked against the 2026-08..10 reports: the 'Google fee' row is 15.0% of
# the 'Charge' row (= this report's Item Price, i.e. charged less tax) for
# subscriptions ("SUBSCRIPTIONS", 15) and for one-time products on the
# first-USD-1M tier ("First USD 1M Eligible" = Yes, 15). One-time products
# off that tier paid 30% (early 2026-08, before enrollment); a few of those
# were 25% ("NEW_INSTALL"), which this report can't tell apart. No
# APPS_GAMES_PROGRAM fee rows had shown up yet as of the 2026-10 report.
FEE = 0.15
FEE_OFF_TIER = 0.30


def fee_rate(product_type: str, first_1m_eligible: str) -> float:
    if "subscription" in product_type.lower() or first_1m_eligible.lower() == "yes":
        return FEE
    return FEE_OFF_TIER


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def read_key(raw: str) -> tuple[str, rsa.RSAPrivateKey]:
    """(client_email, private key) from the service account's JSON key."""
    try:
        info = json.loads(raw)
        email, pem = info["client_email"], info["private_key"]
    except (ValueError, KeyError, TypeError):
        raise StoreError("서비스 계정 키를 읽지 못함, GOOGLE_PLAY_SA_KEY에 JSON 전체 필요") from None
    try:
        key = serialization.load_pem_private_key(pem.encode(), password=None)
    except (ValueError, TypeError):
        raise StoreError("서비스 계정 개인 키를 읽지 못함, GOOGLE_PLAY_SA_KEY 확인") from None
    if not isinstance(key, rsa.RSAPrivateKey):
        raise StoreError("서비스 계정 개인 키가 RSA 키가 아님, GOOGLE_PLAY_SA_KEY 확인")
    return email, key


def make_assertion(email: str, key: rsa.RSAPrivateKey, now: float | None = None, scope: str = SCOPE) -> str:
    """RS256 JWT exchanged for an OAuth access token for `scope` (valid 10 minutes)."""
    now = int(time.time() if now is None else now)
    header = {"alg": "RS256", "typ": "JWT"}
    claims = {"iss": email, "scope": scope, "aud": TOKEN_URL, "iat": now, "exp": now + 600}
    signing_input = (_b64(json.dumps(header, separators=(",", ":")).encode()) + "." +
                     _b64(json.dumps(claims, separators=(",", ":")).encode()))
    sig = key.sign(signing_input.encode(), padding.PKCS1v15(), hashes.SHA256())
    return signing_input + "." + _b64(sig)


def _token(raw_key: str, scope: str = SCOPE) -> str:
    """An access token for the service account; also used by the review translator."""
    email, key = read_key(raw_key)
    body = urllib.parse.urlencode({
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
        "assertion": make_assertion(email, key, scope=scope),
    }).encode()
    try:
        resp = json.loads(call(TOKEN_URL, data=body, timeout=30))
    except HttpError as e:
        try:
            kind = json.loads(e.text()).get("error", "")
        except ValueError:
            kind = ""
        hint = ": 키 폐기·삭제됐는지 확인" if kind == "invalid_grant" else ""
        raise StoreError(f"인증 {e.code} {kind}".strip() + hint) from None
    except NetworkError as e:
        raise StoreError(str(e)) from None
    token = resp.get("access_token")
    if not token:
        raise StoreError("토큰 응답에 access_token 없음")
    return token


def _get(token: str, bucket: str, name: str, media: bool) -> bytes | None:
    """The object's metadata (JSON) or content, or None if there is no such object (yet)."""
    url = (f"{STORAGE}/{urllib.parse.quote(bucket, safe='')}/o/"
           f"{urllib.parse.quote(name, safe='')}" + ("?alt=media" if media else ""))
    try:
        return call(url, headers={"Authorization": f"Bearer {token}"})
    except HttpError as e:
        if e.code == 404:
            return None
        if e.code == 401:
            raise StoreError("인증 401") from None
        if e.code == 403:
            raise StoreError("권한 403: Play Console에서 서비스 계정에 재무 데이터 보기 권한, "
                             "PLAY_REPORTS_BUCKET 확인") from None
        raise StoreError(f"HTTP {e.code}") from None
    except NetworkError as e:
        raise StoreError(str(e)) from None


def month_names(today: dt.date) -> list[str]:
    """This month's report and the previous one's, oldest first."""
    first = today.replace(day=1)
    prev = first - dt.timedelta(days=1)
    return [f"sales/salesreport_{d:%Y%m}.zip" for d in (prev, first)]


def unzip_csv(data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = [n for n in z.namelist() if n.lower().endswith(".csv")]
            if not names:
                raise StoreError("월별 zip 안에 CSV 없음")
            raw = z.read(names[0])
    except zipfile.BadZipFile:
        raise StoreError("월별 리포트가 zip이 아님") from None
    # Google's other Play reports are UTF-16; this one is UTF-8 today.
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    return raw.decode("utf-8-sig")


def split_title(title: str, package: str) -> tuple[str, str]:
    """(app, product) from "Product (App name)".

    "Pro (Lifetime) (Oh My Printer: Virtual Printer)" → ("Oh My Printer", "Pro (Lifetime)")
    "AudioCast Premium (AudioCast: Wireless PC Audio)" → ("AudioCast", "Premium")"""
    title = title.strip()
    if title.endswith(")"):
        depth = 0
        for i in range(len(title) - 1, -1, -1):
            depth += {")": 1, "(": -1}.get(title[i], 0)
            if depth == 0:
                product, app = title[:i].strip(), short_app_name(title[i + 1:-1])
                if product.lower().startswith(app.lower() + " "):
                    product = product[len(app):].strip()
                if product and app:
                    return app, product
                break
    return package or "?", title or "?"


def _number(text: str) -> float:
    return float(text.replace(",", ""))   # "26,000.00"


def parse(text: str, since: dt.date) -> list[Sale]:
    """One Sale per order row charged on or after `since`.

    A charge counts +1, a refund -1 with its (negative) amount; a partial
    refund only takes off its amount."""
    reader = csv.DictReader(io.StringIO(text))
    missing = [c for c in COLUMNS if c not in (reader.fieldnames or [])]
    if missing:
        # Fail loudly: silently reading nothing would look like "no sales".
        raise StoreError("리포트 컬럼 바뀜, 없음: " + ", ".join(missing))
    sales = []
    for r in reader:
        r = {k: (v or "").strip() for k, v in r.items() if k}
        try:
            date = dt.date.fromisoformat(r["Order Charged Date"])
            charged = _number(r["Charged Amount"])
            tax = _number(r["Taxes Collected"] or "0")
        except ValueError:
            continue
        currency = r["Currency of Sale"]
        if date < since or charged == 0 or not currency:
            continue
        qty = 0 if "partial" in r["Financial Status"].lower() else (1 if charged > 0 else -1)
        # Refund rows carry negative Charged Amount and Taxes Collected (Item
        # Price stays positive), so this is signed either way.
        amount = (charged - tax) * (1 - fee_rate(r["Product Type"], r["First USD 1M Eligible"]))
        app, product = split_title(r["Product Title"], r["Package ID"])
        # Monthly and yearly plans of one subscription share a title.
        plan = r["Base Plan or Purchase Option ID"]
        if plan and "subscription" in r["Product Type"].lower() and plan.lower() not in product.lower():
            product = f"{product} · {plan}"
        sales.append(Sale(date, app, product, qty, amount, currency))
    return sales


def fetch(env: Mapping[str, str], today: dt.date) -> Fetched:
    token = _token(env["GOOGLE_PLAY_SA_KEY"])
    bucket = env["PLAY_REPORTS_BUCKET"].strip().removeprefix("gs://").strip("/")
    since = today - dt.timedelta(days=WINDOW_DAYS)
    sales, written = [], []
    for name in month_names(today):
        meta = _get(token, bucket, name, media=False)
        if meta is None:
            if name == month_names(today)[0]:
                # No previous month's file: only this month's days are known.
                since = max(since, today.replace(day=1))
            continue   # this month's file before its first day is in
        try:
            written.append(dt.datetime.fromisoformat(json.loads(meta)["updated"]).date())
        except (ValueError, KeyError, TypeError):
            raise StoreError("리포트 메타데이터에 updated 없음") from None
        data = _get(token, bucket, name, media=True)
        if data is not None:
            sales += parse(unzip_csv(data), since)
    if not written:
        raise StoreError("이번 달·전월 리포트가 하나도 없음, PLAY_REPORTS_BUCKET 확인")
    return Fetched(sales, max(written) - dt.timedelta(days=SETTLE_DAYS), since)


STORE = Store(
    key="googleplay",
    title="Google Play",
    env=("GOOGLE_PLAY_SA_KEY", "PLAY_REPORTS_BUCKET"),
    fetch=fetch,
)
