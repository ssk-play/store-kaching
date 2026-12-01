import base64
import csv
import datetime as dt
import io
import json
import tempfile
import unittest
import urllib.parse
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa, utils

import kaching.__main__ as cli
from kaching import appstore, googleplay, msstore
from kaching.fx import Rates
from kaching.http import HttpError
from kaching.model import Fetched, Sale, Store, StoreError
from kaching.report import Outcome, message, money, new_dates

D = dt.date


def b64d(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class TokenTest(unittest.TestCase):
    def test_es256_token_verifies(self):
        key = ec.generate_private_key(ec.SECP256R1())
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()).decode()
        token = appstore.make_token("KEY123", "issuer-x", pem, now=1000)
        head, claims, sig = token.split(".")
        self.assertEqual(json.loads(b64d(head)), {"alg": "ES256", "kid": "KEY123", "typ": "JWT"})
        self.assertEqual(json.loads(b64d(claims)),
                         {"iss": "issuer-x", "iat": 1000, "exp": 1600, "aud": "appstoreconnect-v1"})
        raw = b64d(sig)
        der = utils.encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
        key.public_key().verify(der, f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))

    def test_bad_key_is_a_store_error(self):
        with self.assertRaises(StoreError):
            appstore.make_token("K", "I", "not a key")


COLS = ["Provider", "SKU", "Title", "Units", "Developer Proceeds", "Currency of Proceeds",
        "Parent Identifier", "Product Type Identifier"]


def tsv(*rows):
    return "\n".join(["\t".join(COLS)] + ["\t".join(r) for r in rows]) + "\n"


class AppStoreParseTest(unittest.TestCase):
    def test_paid_rows_only_named_by_parent_app(self):
        sales = appstore.parse({D(2026, 11, 29): tsv(
            ["APPLE", "app-sku", "AudioCast: Wireless PC Audio", "42", "0.00", "EUR", " ", "1F"],
            ["APPLE", "iap.life", "AudioCast Lifetime EarlyBird", "3", "6.79", "USD", "app-sku", "IA1"],
            ["APPLE", "iap.month", "AudioCast Pro Monthly", "-1", "2.54", "EUR", "app-sku", "IAY"],
            ["APPLE", "paid-sku", "Other App", "1", "0.70", "USD", " ", "1F"],
        )})
        self.assertEqual(sales, [
            Sale(D(2026, 11, 29), "AudioCast", "Lifetime EarlyBird", 3, 3 * 6.79, "USD"),
            Sale(D(2026, 11, 29), "AudioCast", "Pro Monthly", -1, -2.54, "EUR"),
            Sale(D(2026, 11, 29), "Other App", "앱 구매", 1, 0.70, "USD"),
        ])

    def test_parent_title_from_another_day(self):
        sales = appstore.parse({
            D(2026, 11, 28): tsv(["APPLE", "app-sku", "AudioCast: X", "1", "0", "USD", " ", "1F"]),
            D(2026, 11, 29): tsv(["APPLE", "iap", "Pro", "1", "2.00", "USD", "app-sku", "IAY"]),
        })
        self.assertEqual([(s.app, s.product) for s in sales], [("AudioCast", "Pro")])


class MsStoreParseTest(unittest.TestCase):
    def test_rows_after_through_are_dropped(self):
        rows = [
            {"date": "2026-11-29T00:00:00", "inAppProductName": "Pro", "acquisitionQuantity": 2,
             "purchasePriceUSDAmount": 5.5},
            {"date": "2026-11-30T00:00:00", "inAppProductName": "Pro", "acquisitionQuantity": 1,
             "purchasePriceUSDAmount": 2.75},
        ]
        self.assertEqual(msstore.parse(rows, "AudioCast", D(2026, 11, 29)),
                         [Sale(D(2026, 11, 29), "AudioCast", "Pro", 2, 5.5, "USD")])


PLAY_COLS = ["Order Number", "Order Charged Date", "Order Charged Timestamp", "Financial Status",
             "Product Title", "Package ID", "Product Type", "SKU ID", "Currency of Sale",
             "Item Price", "Taxes Collected", "Charged Amount", "Base Plan or Purchase Option ID"]


def play_csv(*rows):
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(PLAY_COLS)
    for r in rows:
        w.writerow(r)
    return out.getvalue()


def play_zip(text, encoding="utf-8"):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("salesreport_202611.csv", text.encode(encoding))
    return buf.getvalue()


RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
SA_KEY = json.dumps({"client_email": "sa@x.iam", "private_key": RSA_KEY.private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()})


class GooglePlayTest(unittest.TestCase):
    def test_rs256_assertion_verifies(self):
        email, key = googleplay.read_key(SA_KEY)
        token = googleplay.make_assertion(email, key, now=1000)
        head, claims, sig = token.split(".")
        self.assertEqual(json.loads(b64d(head)), {"alg": "RS256", "typ": "JWT"})
        self.assertEqual(json.loads(b64d(claims)), {
            "iss": "sa@x.iam", "scope": "https://www.googleapis.com/auth/devstorage.read_only",
            "aud": "https://oauth2.googleapis.com/token", "iat": 1000, "exp": 1600})
        RSA_KEY.public_key().verify(b64d(sig), f"{head}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256())

    def test_bad_key_is_a_store_error_without_the_key(self):
        for raw in ("not json", "{}", json.dumps({"client_email": "a", "private_key": "secret-ish"})):
            with self.assertRaises(StoreError) as cm:
                googleplay.read_key(raw)
            self.assertNotIn("secret-ish", str(cm.exception))

    def test_month_names_cover_previous_month(self):
        self.assertEqual(googleplay.month_names(D(2026, 1, 3)),
                         ["sales/salesreport_202512.zip", "sales/salesreport_202601.zip"])

    def test_split_title(self):
        cases = {
            "Premium (AirPlay Touch)": ("AirPlay Touch", "Premium"),
            "AudioCast Premium (AudioCast: Wireless PC Audio)": ("AudioCast", "Premium"),
            "Oh My Printer Pro (Lifetime, sale) (Oh My Printer: Virtual Printer)":
                ("Oh My Printer", "Pro (Lifetime, sale)"),
            "1,000 Credits (Game Creator - monogame.cc)": ("Game Creator", "1,000 Credits"),
            "No app part": ("pkg", "No app part"),
            "(Only App)": ("pkg", "(Only App)"),
        }
        for title, want in cases.items():
            self.assertEqual(googleplay.split_title(title, "pkg"), want, title)

    def test_parse_charges_refunds_and_window(self):
        text = play_csv(
            ["GPA.1", "2026-11-29", "1", "Charged", "Premium (AirPlay Touch)", "com.apt",
             "One-time product", "premium", "COP", "26,000.00", "0.00", "26,000.00", "premium"],
            ["GPA.1", "2026-11-29", "1", "Refund", "Premium (AirPlay Touch)", "com.apt",
             "One-time product", "premium", "COP", "26,000.00", "0.00", "-26,000.00", "premium"],
            ["GPA.2", "2026-11-29", "2", "Charged", "AudioCast Premium (AudioCast: X)", "audio.cast",
             "Subscription", "premium_yearly", "USD", "19.99", "1.60", "21.59", "yearly"],
            ["GPA.3", "2026-11-28", "3", "Partial refund", "Pro · Monthly (Caster)", "c",
             "Subscription", "pro_monthly", "EUR", "2.00", "-0.10", "-0.50", "monthly"],
            ["GPA.4", "2026-11-10", "4", "Charged", "Old (A)", "a", "One-time product", "old", "USD",
             "1.00", "0", "1.00", ""],
            ["GPA.5", "2026-11-28", "5", "Charged", "Free (A)", "a", "One-time product", "f", "USD",
             "0", "0", "0.00", ""],
        )
        self.assertEqual(googleplay.parse(text, since=D(2026, 11, 17)), [
            Sale(D(2026, 11, 29), "AirPlay Touch", "Premium", 1, 26000.0, "COP"),
            Sale(D(2026, 11, 29), "AirPlay Touch", "Premium", -1, -26000.0, "COP"),
            Sale(D(2026, 11, 29), "AudioCast", "Premium · yearly", 1, 21.59, "USD"),
            Sale(D(2026, 11, 28), "Caster", "Pro · Monthly", 0, -0.5, "EUR"),
        ])

    def test_changed_columns_fail_loudly(self):
        with self.assertRaises(StoreError) as cm:
            googleplay.parse("Order Number,Charged Date,Amount\nGPA.1,2026-11-29,1.00\n", D(2026, 11, 1))
        self.assertIn("Order Charged Date", str(cm.exception))

    def test_unzip_utf8_and_utf16(self):
        text = play_csv(["GPA.1", "2026-11-29", "1", "Charged", "P (A)", "a", "", "s", "KRW",
                         "1,000", "0", "1,000", ""])
        for enc in ("utf-8-sig", "utf-16"):
            self.assertEqual(googleplay.unzip_csv(play_zip(text, enc)), text, enc)
        with self.assertRaises(StoreError):
            googleplay.unzip_csv(b"not a zip")

    def test_fetch_reads_both_months_and_settles_from_write_time(self):
        nov = play_csv(
            ["GPA.1", "2026-11-29", "1", "Charged", "P (A)", "a", "", "s", "USD", "1", "0", "1.00", ""],
            ["GPA.2", "2026-11-30", "2", "Charged", "P (A)", "a", "", "s", "USD", "1", "0", "1.00", ""])
        objects = {"sales/salesreport_202611.zip": ({"updated": "2026-12-01T05:00:10.927Z"}, play_zip(nov))}
        seen = []

        def fake_call(url, data=None, headers=None, **kw):
            if url == googleplay.TOKEN_URL:
                return b'{"access_token": "tok"}'
            self.assertEqual(headers, {"Authorization": "Bearer tok"})
            seen.append(url)
            name = urllib.parse.unquote(url.split("/o/")[1].split("?")[0])
            if name not in objects:
                raise HttpError(404, b"")
            meta, body = objects[name]
            return body if url.endswith("?alt=media") else json.dumps(meta).encode()

        env = {"GOOGLE_PLAY_SA_KEY": SA_KEY,
               "PLAY_REPORTS_BUCKET": "gs://pubsite_prod_x/"}
        with mock.patch.object(googleplay, "call", fake_call):
            f = googleplay.fetch(env, D(2026, 12, 1))
        self.assertEqual(f.through, D(2026, 11, 29))   # written 12-01, settles 2 days
        self.assertEqual([s.date for s in f.sales], [D(2026, 11, 29), D(2026, 11, 30)])
        self.assertTrue(all("/b/pubsite_prod_x/o/sales%2Fsalesreport_" in u for u in seen))
        self.assertEqual(new_dates(f, set()), (D(2026, 11, 29),))   # 11-30 waits

        objects.clear()
        with mock.patch.object(googleplay, "call", fake_call), self.assertRaises(StoreError):
            googleplay.fetch(env, D(2026, 12, 1))

    def test_auth_failure_reason(self):
        def fake_call(url, **kw):
            raise HttpError(400, b'{"error": "invalid_grant", "error_description": "Invalid JWT"}')
        with mock.patch.object(googleplay, "call", fake_call), self.assertRaises(StoreError) as cm:
            googleplay._token(SA_KEY)
        self.assertEqual(str(cm.exception), "인증 400 invalid_grant: 키 폐기·삭제됐는지 확인")


class ReportTest(unittest.TestCase):
    def test_new_dates(self):
        f = Fetched([Sale(D(2026, 11, d), "A", "P", 1, 1.0, "USD") for d in (25, 27, 29)], D(2026, 11, 29))
        self.assertEqual(new_dates(f, None), (D(2026, 11, 29),))      # no state: latest day only
        self.assertEqual(new_dates(f, {D(2026, 11, 25)}), (D(2026, 11, 27), D(2026, 11, 29)))
        self.assertEqual(new_dates(f, {D(2026, 11, d) for d in (25, 27, 29)}), ())
        no_sales_latest = Fetched(f.sales, D(2026, 11, 30))
        self.assertEqual(new_dates(no_sales_latest, None), ())

    def test_money(self):
        rates = Rates({"EUR": 0.5, "KRW": 1000.0}, D(2026, 12, 1))
        s = lambda amount, cur: Sale(D(2026, 1, 1), "A", "P", 1, amount, cur)
        self.assertEqual(money([s(2.5, "USD")], rates), "$2.50")
        self.assertEqual(money([s(1, "USD"), s(1, "EUR"), s(2000, "KRW")], rates), "≈$5.00")
        self.assertEqual(money([s(1, "USD"), s(3, "VND")], rates), "$1.00 + VND 3.00")
        self.assertEqual(money([s(1, "EUR")], None), "EUR 1.00")

    def test_message(self):
        store = Store("x", "X Store", "결제액", (), None)
        sales = [Sale(D(2026, 11, 29), "App", "Pro", 2, 4.0, "USD"),
                 Sale(D(2026, 11, 29), "App", "Life", 1, 9.0, "USD"),
                 Sale(D(2026, 11, 20), "App", "Pro", 5, 10.0, "USD")]
        ok = Outcome(store, Fetched(sales, D(2026, 11, 29)), new_dates=(D(2026, 11, 29),))
        bad = Outcome(Store("y", "Y Store", "", (), None), error="인증 401", failing_since=D(2026, 11, 29))
        text = message([ok, bad], None, D(2026, 12, 1))
        self.assertIn("· App / Life 1건 $9.00", text)
        self.assertIn("합계 3건 $13.00", text)
        self.assertIn("최근 7일(11-23~11-29) 3건 $13.00", text)
        self.assertIn("[Y Store] 조회 실패(인증 401) · 3일째", text)


def fake_store(key, result):
    def fetch(env, today):
        if isinstance(result, Exception):
            raise result
        return result
    return Store(key, key.upper(), "basis", (), fetch)


class MainTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.state = self.dir / "state.json"
        self.sent = []
        patches = [
            mock.patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ID": "c"}),
            mock.patch.object(cli.telegram, "send", lambda bot, chat, text: self.sent.append(text)),
            mock.patch.object(cli.fx, "usd_rates", lambda: None),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def run_cli(self, stores, today="2026-12-01", *extra):
        with mock.patch.object(cli, "STORES", stores), redirect_stdout(io.StringIO()), \
                redirect_stderr(io.StringIO()):
            return cli.main(["--state", str(self.state), "--today", today, *extra])

    def test_sends_once_then_only_new_days(self):
        day = lambda d: Sale(D(2026, 11, d), "A", "P", 1, 1.0, "USD")
        self.assertEqual(self.run_cli([fake_store("a", Fetched([day(27), day(29)], D(2026, 11, 29)))]), 0)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("11-29", self.sent[0])
        self.assertNotIn("\n11-27\n", self.sent[0])   # first run: latest day only
        state = json.loads(self.state.read_text())
        self.assertEqual(state["stores"]["a"]["sent"], ["2026-11-27", "2026-11-29"])
        self.assertNotIn("1.0", self.state.read_text())   # no amounts in state

        self.run_cli([fake_store("a", Fetched([day(27), day(29)], D(2026, 11, 29)))], "2026-12-02")
        self.assertEqual(len(self.sent), 1)                # nothing new, nothing sent

        self.run_cli([fake_store("a", Fetched([day(27), day(29), day(30)], D(2026, 11, 30)))], "2026-12-02")
        self.assertEqual(len(self.sent), 2)
        self.assertIn("\n11-30\n", self.sent[1])
        self.assertNotIn("\n11-29\n", self.sent[1])

    def test_failure_is_reported_counted_and_fails_run(self):
        good = fake_store("a", Fetched([Sale(D(2026, 11, 29), "A", "P", 1, 1.0, "USD")], D(2026, 11, 29)))
        bad = fake_store("b", StoreError("인증 401"))
        self.assertEqual(self.run_cli([good, bad]), 1)
        self.assertIn("[B] 조회 실패(인증 401)", self.sent[0])
        self.assertIn("[A] basis", self.sent[0])
        self.assertEqual(self.run_cli([good, bad], "2026-12-02"), 1)
        self.assertIn("조회 실패(인증 401) · 2일째", self.sent[1])
        entry = json.loads(self.state.read_text())["stores"]["b"]
        self.assertEqual((entry["failures"], entry["failing_since"]), (2, "2026-12-01"))

    def test_unexpected_error_is_contained(self):
        self.assertEqual(self.run_cli([fake_store("a", KeyError("x"))]), 1)
        self.assertIn("예상 못 한 오류 KeyError", self.sent[0])

    def test_send_failure_keeps_state(self):
        def boom(*a):
            raise RuntimeError("Telegram sendMessage HTTP 400")
        good = fake_store("a", Fetched([Sale(D(2026, 11, 29), "A", "P", 1, 1.0, "USD")], D(2026, 11, 29)))
        with mock.patch.object(cli.telegram, "send", boom):
            self.assertEqual(self.run_cli([good]), 2)
        self.assertFalse(self.state.exists())

    def test_dry_run_writes_nothing(self):
        good = fake_store("a", Fetched([Sale(D(2026, 11, 29), "A", "P", 1, 1.0, "USD")], D(2026, 11, 29)))
        self.assertEqual(self.run_cli([good], "2026-12-01", "--dry-run"), 0)
        self.assertEqual(self.sent, [])
        self.assertFalse(self.state.exists())


if __name__ == "__main__":
    unittest.main()
