import base64
import csv
import datetime as dt
import io
import json
import tempfile
import unittest
import urllib.error
import urllib.parse
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa, utils

import kaching.__main__ as cli
from kaching import appstore, googleplay, http, msstore, state as statefile, telegram
from kaching.fx import Rates
from kaching.http import HttpError
from kaching.model import Fetched, Sale, Store, StoreError
from kaching.report import Outcome, message, money, new_dates, nothing_new, recheck, revision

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


class AppStoreFetchTest(unittest.TestCase):
    def test_coverage_is_the_unbroken_run_up_to_the_latest_report(self):
        out = {D(2026, 12, 4), D(2026, 12, 3), D(2026, 12, 1)}   # 12/2 missing
        env = {"ASC_KEY_ID": "k", "ASC_ISSUER_ID": "i", "ASC_VENDOR_NUMBER": "v", "ASC_PRIVATE_KEY": "p"}
        with mock.patch.object(appstore, "make_token", lambda *a: "tok"), \
                mock.patch.object(appstore, "_report", lambda tok, v, d: tsv() if d in out else None):
            f = appstore.fetch(env, D(2026, 12, 5))
        self.assertEqual((f.since, f.through), (D(2026, 12, 3), D(2026, 12, 4)))


class MsStoreParseTest(unittest.TestCase):
    def test_net_of_tax_and_fee_and_rows_after_through_dropped(self):
        rows = [
            {"date": "2026-11-29T00:00:00", "inAppProductName": "Pro", "acquisitionQuantity": 2,
             "purchasePriceUSDAmount": 5.5, "purchaseTaxUSDAmount": 0.5},
            {"date": "2026-11-28T00:00:00", "inAppProductName": "Pro", "acquisitionQuantity": 1,
             "purchasePriceUSDAmount": 2.0},
            {"date": "2026-11-30T00:00:00", "inAppProductName": "Pro", "acquisitionQuantity": 1,
             "purchasePriceUSDAmount": 2.75, "purchaseTaxUSDAmount": 0.25},
        ]
        sales = msstore.parse(rows, "AudioCast", D(2026, 11, 29))
        self.assertEqual([(s.date, s.qty) for s in sales], [(D(2026, 11, 29), 2), (D(2026, 11, 28), 1)])
        self.assertAlmostEqual(sales[0].amount, 5.0 * 0.85)
        self.assertAlmostEqual(sales[1].amount, 2.0 * 0.85)


PLAY_COLS = ["Order Number", "Order Charged Date", "Order Charged Timestamp", "Financial Status",
             "Product Title", "Package ID", "Product Type", "SKU ID", "Currency of Sale",
             "Item Price", "Taxes Collected", "Charged Amount", "Base Plan or Purchase Option ID",
             "First USD 1M Eligible"]


def play_csv(*rows):
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(PLAY_COLS)
    for r in rows:
        w.writerow(r + ["Yes"] * (len(PLAY_COLS) - len(r)))   # on the 15% tier unless given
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
        other = googleplay.make_assertion(email, key, now=1000, scope="https://x/scope")
        self.assertEqual(json.loads(b64d(other.split(".")[1]))["scope"], "https://x/scope")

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

    def test_fee_rate(self):
        self.assertEqual(googleplay.fee_rate("Subscription", ""), 0.15)
        self.assertEqual(googleplay.fee_rate("One-time product", "Yes"), 0.15)
        self.assertEqual(googleplay.fee_rate("One-time product", ""), 0.30)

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
            ["GPA.6", "2026-11-28", "6", "Charged", "Old tier (A)", "a", "One-time product", "o", "USD",
             "10.00", "0", "10.00", "", ""],
        )
        got = googleplay.parse(text, since=D(2026, 11, 17))
        want = [  # (charged - tax) less the fee; refunds carry negative tax
            Sale(D(2026, 11, 29), "AirPlay Touch", "Premium", 1, 26000.0 * 0.85, "COP"),
            Sale(D(2026, 11, 29), "AirPlay Touch", "Premium", -1, -26000.0 * 0.85, "COP"),
            Sale(D(2026, 11, 29), "AudioCast", "Premium · yearly", 1, 19.99 * 0.85, "USD"),
            Sale(D(2026, 11, 28), "Caster", "Pro · Monthly", 0, -0.4 * 0.85, "EUR"),
            Sale(D(2026, 11, 28), "A", "Old tier", 1, 10.0 * 0.70, "USD"),
        ]
        self.assertEqual([(s.date, s.app, s.product, s.qty, s.currency) for s in got],
                         [(s.date, s.app, s.product, s.qty, s.currency) for s in want])
        for g, w in zip(got, want):
            self.assertAlmostEqual(g.amount, w.amount, places=6)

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
        self.assertEqual(f.since, D(2026, 11, 17))     # WINDOW_DAYS back
        self.assertEqual([s.date for s in f.sales], [D(2026, 11, 29), D(2026, 11, 30)])
        self.assertTrue(all("/b/pubsite_prod_x/o/sales%2Fsalesreport_" in u for u in seen))
        self.assertEqual(new_dates(f, set()), (D(2026, 11, 29),))   # 11-30 waits

        objects["sales/salesreport_202612.zip"] = objects.pop("sales/salesreport_202611.zip")
        with mock.patch.object(googleplay, "call", fake_call):
            f = googleplay.fetch(env, D(2026, 12, 3))
        self.assertEqual(f.since, D(2026, 12, 1))      # no November file: November unknown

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
        self.assertEqual(new_dates(no_sales_latest, None), (D(2026, 11, 29),))   # latest day with sales
        self.assertEqual(new_dates(Fetched([], D(2026, 11, 30)), None), ())

    def test_money(self):
        rates = Rates({"EUR": 0.5, "KRW": 1000.0}, D(2026, 12, 1))
        s = lambda amount, cur: Sale(D(2026, 1, 1), "A", "P", 1, amount, cur)
        self.assertEqual(money([s(2.5, "USD")], rates), "$2.50")
        self.assertEqual(money([s(1, "USD"), s(1, "EUR"), s(2000, "KRW")], rates), "$5.00")
        self.assertEqual(money([s(1, "USD"), s(3, "VND")], rates), "$1.00 + VND 3.00")
        self.assertEqual(money([s(1, "EUR")], None), "EUR 1.00")

    def test_message(self):
        a = [Sale(D(2026, 11, 28), "App", "Pro", 2, 4.0, "USD"),
             Sale(D(2026, 11, 29), "App", "Pro", 2, 4.0, "USD"),
             Sale(D(2026, 11, 29), "App", "Life", 1, 9.0, "USD"),
             Sale(D(2026, 11, 20), "App", "Pro", 5, 10.0, "USD")]
        b = [Sale(D(2026, 11, 27), "One", "Pro", 1, 2.1, "USD"),
             Sale(D(2026, 11, 27), "Two", "기본", 1, 0.5, "USD")]
        outcomes = [
            Outcome(Store("a", "App Store", (), None), Fetched(a, D(2026, 11, 29)),
                    new_dates=(D(2026, 11, 28), D(2026, 11, 29))),
            Outcome(Store("b", "MS Store", (), None), Fetched(b, D(2026, 11, 27)), new_dates=(D(2026, 11, 27),)),
            Outcome(Store("c", "Google Play", (), None), error="인증 401", failing_since=D(2026, 11, 29)),
            Outcome(Store("d", "Quiet", (), None), Fetched([], D(2026, 11, 29))),
        ]
        self.assertEqual(message(outcomes, None, D(2026, 12, 1)), "\n".join([
            "합계 $19.60",
            "7일 $19.60",
            "",
            "Google Play 조회 실패 (3일째)",
            "",
            "<b>App Store</b>",
            "11/28 $4.00",
            "11/29 $13.00",
            "• Life 1건 $9.00",   # one app: product names only, biggest first
            "• Pro 4건 $8.00",
            "",
            "<b>MS Store</b>",
            "11/27 $2.60",
            "• One Pro 1건 $2.10",
            "• Two 기본 1건 $0.50",
        ]))

    def test_message_has_no_fixed_width_and_escapes_store_text(self):
        sales = [Sale(D(2026, 11, 29), "A&B", "Pro <1 mo>", 1, 3.0, "USD")]
        o = Outcome(Store("a", "App Store", (), None), Fetched(sales, D(2026, 11, 29)),
                    new_dates=(D(2026, 11, 29),),
                    revisions=((D(2026, 11, 28), {}, summary(("A&B", "Pro <1 mo>", "USD", 1, 3.0))),))
        text = message([o], None, D(2026, 12, 1))
        self.assertIn("\n• Pro &lt;1 mo&gt; 1건 $3.00", text)
        self.assertIn("수정: $0.00 → $3.00 (A&amp;B Pro &lt;1 mo&gt; +1)", text)
        self.assertNotRegex(text, r"<(?!/?b>)")   # no tag but <b>
        self.assertNotIn("  ", text)              # no padding

    def test_message_failure_only(self):
        bad = Outcome(Store("c", "Google Play", (), None), error="인증 401", failing_since=D(2026, 12, 1))
        self.assertEqual(message([bad], None, D(2026, 12, 1)), "Google Play 조회 실패")

    def test_nothing_new(self):
        outcomes = [
            Outcome(Store("a", "App Store", (), None), Fetched([], D(2026, 12, 2))),
            Outcome(Store("b", "MS Store", (), None), Fetched([], D(2026, 12, 2))),
            Outcome(Store("c", "Google Play", (), None), Fetched([], D(2026, 12, 1))),
        ]
        self.assertEqual(nothing_new(outcomes),
                         "새 집계 없음 (App Store 12/2 · MS Store 12/2 · Google Play 12/1까지 반영)")
        empty = Outcome(Store("d", "Quiet", (), None), Fetched([], None))
        self.assertEqual(nothing_new([outcomes[0], empty]), "새 집계 없음 (App Store 12/2 · Quiet -까지 반영)")

    def send(self, text):
        sent = {}

        def fake_call(url, data=None, **kw):
            sent.update(urllib.parse.parse_qsl(data.decode()))
            return b'{"ok": true}'
        with mock.patch.object(telegram, "call", fake_call):
            telegram.send("bot", "chat", text, markup=True)
        self.assertEqual(sent["parse_mode"], "HTML")
        return sent["text"]

    def test_telegram_sends_markup_as_an_ordinary_message(self):
        text = "<b>App Store</b>\nA&amp;B &lt;Pro&gt; 1건"
        self.assertEqual(self.send(text), text)

    def test_telegram_cuts_long_markup_between_lines(self):
        line = "• A&amp;B &lt;Pro&gt; 1건 $1.00"
        fits = "\n".join(["<b>App Store</b>"] + [line] * 180)
        self.assertGreater(len(fits), telegram.LIMIT)         # only with its markup
        self.assertEqual(self.send(fits), fits)

        cut = self.send("\n".join(["<b>App Store</b>"] + [line] * 400))
        self.assertLessEqual(len(telegram.visible(cut)), telegram.LIMIT)
        self.assertGreater(len(telegram.visible(cut)), telegram.LIMIT - 60)
        first, *rest, last = cut.split("\n")
        self.assertEqual((first, set(rest), last), ("<b>App Store</b>", {line}, "…"))

        one = self.send("<b>" + "&amp;" * 5000 + "</b>")      # a single line too long
        self.assertRegex(one, r"\A(&amp;)+\n…\Z")
        self.assertLessEqual(len(telegram.visible(one)), telegram.LIMIT)


def summary(*rows):
    return {(a, p, c): (q, m) for a, p, c, q, m in rows}


class StateSumsTest(unittest.TestCase):
    def test_sealed_round_trip_and_unreadable_without_the_key(self):
        key = statefile.sums_key("bot-token")
        sums = {D(2026, 12, 3): summary(("AirPair", "Lifetime", "USD", 2, 12.34))}
        entry = {"sums": statefile.seal(key, "msstore", sums)}
        self.assertNotIn("12.34", entry["sums"])
        self.assertNotIn("AirPair", entry["sums"])
        self.assertEqual(statefile.unseal(key, "msstore", entry), sums)
        self.assertIsNone(statefile.unseal(statefile.sums_key("other token"), "msstore", entry))
        self.assertIsNone(statefile.unseal(key, "appstore", entry))   # bound to its store
        self.assertIsNone(statefile.unseal(None, "msstore", entry))
        self.assertIsNone(statefile.unseal(key, "msstore", {"sums": "garbage"}))
        self.assertIsNone(statefile.unseal(key, "msstore", {}))
        self.assertIsNone(statefile.sums_key(""))


class RevisionTest(unittest.TestCase):
    def sale(self, d, qty, amount, product="Lifetime", cur="USD"):
        return Sale(D(2026, 12, d), "AirPair", product, qty, amount, cur)

    def test_recheck(self):
        f = Fetched([self.sale(1, 1, 5.0), self.sale(3, 2, 10.0), self.sale(4, 1, 5.0)],
                    D(2026, 12, 4), since=D(2026, 11, 20))
        before = {D(2026, 12, 1): summary(("AirPair", "Lifetime", "USD", 1, 5.0)),
                  D(2026, 12, 3): summary(("AirPair", "Lifetime", "USD", 1, 5.0))}
        sent = {D(2026, 11, 27), D(2026, 12, 1), D(2026, 12, 2), D(2026, 12, 3)}
        sums, revised = recheck(f, sent, (D(2026, 12, 4),), before)
        # 11/27 is out of the 7-day window; 12/2 was sent and now has nothing.
        self.assertEqual(sorted(sums), [D(2026, 11, 28) + dt.timedelta(days=i) for i in (3, 4, 5, 6)])
        self.assertEqual(sums[D(2026, 12, 2)], {})
        self.assertEqual(revised, ((D(2026, 12, 3), before[D(2026, 12, 3)],
                                    summary(("AirPair", "Lifetime", "USD", 2, 10.0))),))
        # 12/2 had no summary as sent: silently the baseline, not a revision.
        self.assertEqual(recheck(f, sent, (), None)[1], ())        # nothing stored yet
        self.assertEqual(recheck(f, set(), (), before)[1], ())     # nothing sent yet
        self.assertEqual(recheck(f, sent, (D(2026, 12, 3),), before)[1], ())   # resent whole

    def test_days_outside_coverage_are_left_alone(self):
        f = Fetched([self.sale(4, 1, 5.0)], D(2026, 12, 4), since=D(2026, 12, 4))
        before = {D(2026, 12, 3): summary(("AirPair", "Lifetime", "USD", 1, 5.0))}
        sums, revised = recheck(f, {D(2026, 12, 3), D(2026, 12, 4)}, (), before)
        self.assertEqual((list(sums), revised), ([D(2026, 12, 4)], ()))
        self.assertEqual(recheck(Fetched([], D(2026, 12, 4)), {D(2026, 12, 4)}, (), before), (None, ()))

    def test_only_cents_matter(self):
        f = Fetched([self.sale(3, 1, 0.1), self.sale(3, 1, 0.2)], D(2026, 12, 3), since=D(2026, 12, 1))
        before = {D(2026, 12, 3): summary(("AirPair", "Lifetime", "USD", 2, 0.3))}
        self.assertEqual(recheck(f, {D(2026, 12, 3)}, (), before)[1], ())

    def test_revision_line(self):
        old = summary(("AirPair", "Lifetime", "USD", 2, 20.0), ("AudioCast", "Pro", "EUR", 1, 5.0))
        new = summary(("AirPair", "Lifetime", "USD", 3, 30.0), ("AudioCast", "Pro", "EUR", 1, 4.5))
        rates = Rates({"EUR": 0.5}, D(2026, 12, 5))
        self.assertEqual(revision("MS Store", D(2026, 12, 3), old, new, rates),
                         "MS Store 12/3 수정: $30.00 → $39.00 (AirPair Lifetime +1, AudioCast Pro 금액 변동)")
        gone = summary(("AudioCast", "Lifetime", "EUR", 1, 8.0))
        self.assertEqual(revision("App Store", D(2026, 12, 3), gone, {}, rates),
                         "App Store 12/3 수정: $16.00 → $0.00 (AudioCast Lifetime -1)")

    def test_message_with_a_revision_only(self):
        o = Outcome(Store("b", "MS Store", (), None), Fetched([], D(2026, 12, 3)),
                    revisions=((D(2026, 12, 2), summary(("A", "P", "USD", 1, 1.0)), {}),))
        self.assertEqual(message([o], None, D(2026, 12, 5)), "MS Store 12/2 수정: $1.00 → $0.00 (A P -1)")
        self.assertEqual(cli.log_line(o), "MS Store: 새 날짜 없음 (반영 2026-12-03), 2026-12-02 수정 있음")


class HttpRetryLogTest(unittest.TestCase):
    URL = "https://api.telegram.org/botSECRET123/sendMessage?chat_id=4242"

    def run_call(self, failures, **kw):
        attempts = iter(failures)

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def urlopen(req, timeout):
            exc = next(attempts, None)
            if exc:
                raise exc
            return Resp(b"ok")
        err, sleeps = io.StringIO(), []
        with mock.patch.object(http.urllib.request, "urlopen", urlopen), \
                mock.patch.object(http.time, "sleep", sleeps.append), redirect_stderr(err):
            try:
                result = http.call(self.URL, headers={"Authorization": "Bearer HDRTOKEN"}, **kw)
            except (http.HttpError, http.NetworkError) as e:
                result = e
        return result, err.getvalue(), sleeps

    def http_error(self, code, retry_after=None):
        headers = {"Retry-After": retry_after} if retry_after else {}
        return urllib.error.HTTPError(self.URL, code, "x", headers, io.BytesIO(b"BODYSECRET"))

    def test_each_retry_is_one_line_with_host_and_reason_only(self):
        result, log, sleeps = self.run_call(
            [self.http_error(500), urllib.error.URLError(TimeoutError()), self.http_error(429, "90")])
        self.assertEqual(result, b"ok")
        self.assertEqual(log.splitlines(), [
            "재시도 2/5: api.telegram.org HTTP 500, 5초 대기",
            "재시도 3/5: api.telegram.org TimeoutError, 10초 대기",
            "재시도 4/5: api.telegram.org HTTP 429, 60초 대기",
        ])
        self.assertEqual(sleeps, [5, 10, 60])   # waits unchanged
        for secret in ("SECRET123", "4242", "HDRTOKEN", "BODYSECRET", "/bot", "?"):
            self.assertNotIn(secret, log)

    def test_no_line_without_a_retry(self):
        result, log, sleeps = self.run_call([self.http_error(400)])
        self.assertIsInstance(result, http.HttpError)
        self.assertEqual((log, sleeps), ("", []))
        result, log, sleeps = self.run_call([self.http_error(503)] * 3, tries=3, wait=2)
        self.assertIsInstance(result, http.HttpError)
        self.assertEqual(log.splitlines(), ["재시도 2/3: api.telegram.org HTTP 503, 2초 대기",
                                            "재시도 3/3: api.telegram.org HTTP 503, 4초 대기"])
        self.assertEqual(sleeps, [2, 4])


def fake_store(key, result):
    def fetch(env, today):
        if isinstance(result, Exception):
            raise result
        return result
    return Store(key, key.upper(), (), fetch)


class MainTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.state = self.dir / "state.json"
        self.sent = []
        patches = [
            mock.patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ID": "c"}),
            mock.patch.object(cli.telegram, "send", lambda bot, chat, text, markup: self.sent.append(text)),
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
        self.assertRegex(self.sent[0], r"(?m)^<b>A</b>\n11/29 ")
        self.assertNotIn("11/27", self.sent[0])   # first run: latest day only
        state = json.loads(self.state.read_text())
        self.assertEqual(state["stores"]["a"]["sent"], ["2026-11-27", "2026-11-29"])
        self.assertNotIn("1.0", self.state.read_text())   # no amounts in state

        self.run_cli([fake_store("a", Fetched([day(27), day(29)], D(2026, 11, 29)))], "2026-12-02")
        self.assertEqual(self.sent[1], "새 집계 없음 (A 11/29까지 반영)")   # nothing new: one line

        self.run_cli([fake_store("a", Fetched([day(27), day(29), day(30)], D(2026, 11, 30)))], "2026-12-02")
        self.assertEqual(len(self.sent), 3)
        self.assertRegex(self.sent[2], r"(?m)^<b>A</b>\n11/30 ")
        self.assertNotIn("11/29", self.sent[2])

    def test_nothing_new_goes_out_once_a_day(self):
        day = lambda d: Sale(D(2026, 11, d), "A", "P", 1, 1.0, "USD")
        quiet = fake_store("a", Fetched([day(29)], D(2026, 11, 30)))
        self.run_cli([quiet])                              # first run: 11/29 is news
        self.assertEqual(len(self.sent), 1)
        self.run_cli([quiet])                              # same day: already had news
        self.assertEqual(len(self.sent), 1)
        self.run_cli([quiet], "2026-12-02")
        self.assertEqual(self.sent[1], "새 집계 없음 (A 11/30까지 반영)")
        self.assertEqual(json.loads(self.state.read_text())["last_sent"], "2026-12-02")
        self.run_cli([quiet], "2026-12-02")                # second run that day: silent
        self.assertEqual(len(self.sent), 2)
        self.run_cli([fake_store("a", Fetched([day(29), day(30)], D(2026, 11, 30)))], "2026-12-02")
        self.assertRegex(self.sent[2], r"(?m)^<b>A</b>\n11/30 ")  # news still goes out
        self.run_cli([quiet], "2026-12-03")
        self.assertEqual(self.sent[3], "새 집계 없음 (A 11/30까지 반영)")

    def test_nothing_new_send_failure_keeps_state(self):
        store = fake_store("a", Fetched([Sale(D(2026, 11, 29), "A", "P", 1, 1.0, "USD")], D(2026, 11, 29)))
        self.run_cli([store])
        before = self.state.read_text()

        def boom(*a, **kw):
            raise RuntimeError("Telegram sendMessage HTTP 400")
        with mock.patch.object(cli.telegram, "send", boom):
            self.assertEqual(self.run_cli([store], "2026-12-02"), 2)
        self.assertEqual(self.state.read_text(), before)
        self.run_cli([store], "2026-12-02")                # retried on the next run
        self.assertEqual(self.sent[1], "새 집계 없음 (A 11/29까지 반영)")

    def test_resend_sends_latest_day_again_and_keeps_state(self):
        day = lambda d: Sale(D(2026, 11, d), "A", "P", 1, 1.0, "USD")
        store = fake_store("a", Fetched([day(27), day(29)], D(2026, 11, 30)))
        self.run_cli([store])
        before = self.state.read_text()
        self.run_cli([store], "2026-12-02")
        self.assertTrue(self.sent[1].startswith("새 집계 없음"))
        after_quiet = self.state.read_text()
        self.run_cli([store], "2026-12-02", "--resend")
        self.assertEqual(len(self.sent), 3)
        self.assertRegex(self.sent[2], r"(?m)^<b>A</b>\n11/29 ")
        self.assertNotIn("11/27", self.sent[2])
        self.assertEqual(self.state.read_text(), after_quiet)   # same days, still sent
        self.assertEqual(json.loads(before)["stores"], json.loads(after_quiet)["stores"])
        self.run_cli([store], "2026-12-03")
        self.assertTrue(self.sent[3].startswith("새 집계 없음"))
        self.assertNotIn("11/29 ", self.sent[3])

    def test_failure_is_reported_counted_and_fails_run(self):
        good = fake_store("a", Fetched([Sale(D(2026, 11, 29), "A", "P", 1, 1.0, "USD")], D(2026, 11, 29)))
        bad = fake_store("b", StoreError("인증 401"))
        self.assertEqual(self.run_cli([good, bad]), 1)
        self.assertIn("B 조회 실패", self.sent[0])
        self.assertRegex(self.sent[0], r"(?m)^<b>A</b>\n11/29 ")
        self.assertEqual(self.run_cli([good, bad], "2026-12-02"), 1)
        self.assertIn("B 조회 실패 (2일째)", self.sent[1])
        entry = json.loads(self.state.read_text())["stores"]["b"]
        self.assertEqual((entry["failures"], entry["failing_since"]), (2, "2026-12-01"))

    def test_unexpected_error_is_contained(self):
        self.assertEqual(self.run_cli([fake_store("a", KeyError("x"))]), 1)
        self.assertIn("A 조회 실패", self.sent[0])

    def test_send_failure_keeps_state(self):
        def boom(*a, **kw):
            raise RuntimeError("Telegram sendMessage HTTP 400")
        good = fake_store("a", Fetched([Sale(D(2026, 11, 29), "A", "P", 1, 1.0, "USD")], D(2026, 11, 29)))
        with mock.patch.object(cli.telegram, "send", boom):
            self.assertEqual(self.run_cli([good]), 2)
        self.assertFalse(self.state.exists())

    def test_each_store_is_logged_with_its_time_as_soon_as_it_is_done(self):
        lines = []
        sale = Sale(D(2026, 11, 29), "A", "P", 1, 1.0, "USD")

        def slow_fetch(env, today):
            self.assertEqual(len(lines), 1)   # the first store's line is out already
            return Fetched([sale], D(2026, 11, 29))
        stores = [fake_store("a", StoreError("인증 401")), Store("b", "B", (), slow_fetch)]
        clock = iter([100.0, 100.3, 200.0, 212.34])
        with mock.patch.object(cli, "STORES", stores), \
                mock.patch.object(cli.time, "monotonic", lambda: next(clock)):
            cli.collect({}, None, D(2026, 12, 1), log=lines.append)
        self.assertEqual(lines, ["A: 조회 실패(인증 401) · 0.3초",
                                 "B: 새 날짜 2026-11-29 (반영 2026-11-29) · 12.3초"])

    def test_run_log_has_store_and_telegram_times(self):
        good = fake_store("a", Fetched([Sale(D(2026, 11, 29), "A", "P", 1, 1.0, "USD")], D(2026, 11, 29)))
        out = io.StringIO()
        with mock.patch.object(cli, "STORES", [good]), redirect_stdout(out), redirect_stderr(io.StringIO()):
            cli.main(["--state", str(self.state), "--today", "2026-12-01"])
        self.assertRegex(out.getvalue(), r"\AA: 새 날짜 2026-11-29 \(반영 2026-11-29\) · \d+\.\d초\n"
                                         r"텔레그램 발송 완료 · \d+\.\d초\n\Z")

    def test_dry_run_writes_nothing(self):
        good = fake_store("a", Fetched([Sale(D(2026, 11, 29), "A", "P", 1, 1.0, "USD")], D(2026, 11, 29)))
        self.assertEqual(self.run_cli([good], "2026-12-01", "--dry-run"), 0)
        self.assertEqual(self.sent, [])
        self.assertFalse(self.state.exists())

    def test_failure_message_counts_as_todays_message(self):
        sale = Sale(D(2026, 11, 29), "A", "P", 1, 1.0, "USD")
        self.run_cli([fake_store("a", Fetched([sale], D(2026, 11, 29)))])
        self.assertEqual(self.run_cli([fake_store("a", StoreError("인증 401"))], "2026-12-02"), 1)
        self.assertIn("A 조회 실패", self.sent[1])
        self.assertEqual(json.loads(self.state.read_text())["last_sent"], "2026-12-02")
        self.run_cli([fake_store("a", Fetched([sale], D(2026, 11, 30)))], "2026-12-02")
        self.assertEqual(len(self.sent), 2)                # recovered, nothing new, already told today

    def test_changed_day_is_revised_once(self):
        def store(*sales, through=4):
            return fake_store("a", Fetched([Sale(D(2026, 12, d), "AirPair", p, q, m, "USD")
                                            for d, p, q, m in sales],
                                           D(2026, 12, through), since=D(2026, 11, 20)))
        self.run_cli([store((3, "Life", 1, 10.0), (4, "Life", 1, 10.0))], "2026-12-05")
        self.assertRegex(self.sent[0], r"(?m)^<b>A</b>\n12/04 ")
        self.assertNotIn("10.0", self.state.read_text())   # amounts only sealed

        changed = store((3, "Life", 2, 20.0), (4, "Life", 1, 10.0))
        self.assertEqual(self.run_cli([changed], "2026-12-06"), 0)
        self.assertEqual(self.sent[1], "A 12/3 수정: $10.00 → $20.00 (AirPair Life +1)")
        self.assertEqual(json.loads(self.state.read_text())["last_sent"], "2026-12-06")
        self.run_cli([changed], "2026-12-06")              # told already, today had news
        self.assertEqual(len(self.sent), 2)
        self.run_cli([changed], "2026-12-07")
        self.assertTrue(self.sent[2].startswith("새 집계 없음"))

        # A new day and a revision go out together.
        self.run_cli([store((3, "Life", 2, 20.0), (4, "Life", 0, 0.5), (5, "Life", 1, 10.0), through=5)],
                     "2026-12-08")
        self.assertRegex(self.sent[3], r"(?m)^<b>A</b>\n12/05 \$10\.00$")
        self.assertIn("A 12/4 수정: $10.00 → $0.50 (AirPair Life -1)", self.sent[3])

    def test_revision_send_failure_sends_it_again(self):
        day3 = lambda q: fake_store("a", Fetched([Sale(D(2026, 12, 3), "A", "P", q, q * 1.0, "USD")],
                                                 D(2026, 12, 3), since=D(2026, 11, 20)))
        self.run_cli([day3(1)], "2026-12-05")

        def boom(*a, **kw):
            raise RuntimeError("Telegram sendMessage HTTP 400")
        with mock.patch.object(cli.telegram, "send", boom):
            self.assertEqual(self.run_cli([day3(2)], "2026-12-06"), 2)
        self.run_cli([day3(2)], "2026-12-06")
        self.assertEqual(self.sent[1], "A 12/3 수정: $1.00 → $2.00 (A P +1)")

    def test_first_run_with_sums_is_quiet_baseline(self):
        # State from before this feature: dates sent, no summaries.
        self.state.write_text(json.dumps({"stores": {"a": {"sent": ["2026-12-03"], "failures": 0,
                                                           "failing_since": None}},
                                          "last_sent": "2026-12-05"}))
        store = lambda q: fake_store("a", Fetched([Sale(D(2026, 12, 3), "A", "P", q, q * 1.0, "USD")],
                                                  D(2026, 12, 3), since=D(2026, 11, 20)))
        self.run_cli([store(2)], "2026-12-06")
        self.assertEqual(self.sent, ["새 집계 없음 (A 12/3까지 반영)"])
        self.assertIn("sums", json.loads(self.state.read_text())["stores"]["a"])
        self.run_cli([store(3)], "2026-12-07")
        self.assertEqual(self.sent[1], "A 12/3 수정: $2.00 → $3.00 (A P +1)")

    def test_exchange_rate_alone_is_no_revision(self):
        store = fake_store("a", Fetched([Sale(D(2026, 12, 3), "A", "P", 1, 9.0, "EUR")],
                                        D(2026, 12, 3), since=D(2026, 11, 20)))
        with mock.patch.object(cli.fx, "usd_rates", lambda: Rates({"EUR": 0.9}, D(2026, 12, 5))):
            self.run_cli([store], "2026-12-05")
        with mock.patch.object(cli.fx, "usd_rates", lambda: Rates({"EUR": 0.8}, D(2026, 12, 6))):
            self.run_cli([store], "2026-12-06")
        self.assertTrue(self.sent[1].startswith("새 집계 없음"))

    def test_changed_bot_token_rebaselines_quietly(self):
        store = lambda q: fake_store("a", Fetched([Sale(D(2026, 12, 3), "A", "P", q, q * 1.0, "USD")],
                                                  D(2026, 12, 3), since=D(2026, 11, 20)))
        self.run_cli([store(1)], "2026-12-05")
        with mock.patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "new"}):
            self.run_cli([store(2)], "2026-12-06")
            self.assertTrue(self.sent[1].startswith("새 집계 없음"))
            self.run_cli([store(3)], "2026-12-07")
        self.assertEqual(self.sent[2], "A 12/3 수정: $2.00 → $3.00 (A P +1)")

    def test_failed_store_keeps_its_sums(self):
        good = fake_store("a", Fetched([Sale(D(2026, 12, 3), "A", "P", 1, 1.0, "USD")],
                                       D(2026, 12, 3), since=D(2026, 11, 20)))
        self.run_cli([good], "2026-12-05")
        sums = json.loads(self.state.read_text())["stores"]["a"]["sums"]
        self.run_cli([fake_store("a", StoreError("HTTP 500"))], "2026-12-06")
        self.assertEqual(json.loads(self.state.read_text())["stores"]["a"]["sums"], sums)
        self.run_cli([good], "2026-12-07")                 # unchanged: stored copy untouched
        self.assertEqual(json.loads(self.state.read_text())["stores"]["a"]["sums"], sums)

    def day_store(self, *days):
        return fake_store("a", Fetched([Sale(D(2026, 12, d), "A", "P", 1, 1.0, "USD") for d in days],
                                       D(2026, 12, max(days)), since=D(2026, 11, 20)))

    def test_late_backup_is_silent_and_leaves_new_days_for_the_next_report(self):
        self.run_cli([self.day_store(12, 13)], "2026-12-15")                  # 00:00 UTC
        before = self.state.read_text()

        def unused(env, today):
            self.fail("a skipped run must not query the stores")
        out = io.StringIO()
        with mock.patch.object(cli, "STORES", [Store("a", "A", (), unused)]), redirect_stdout(out):
            self.assertEqual(cli.main(["--state", str(self.state), "--today", "2026-12-15", "--backup"]), 0)
        self.assertEqual(out.getvalue(),
                         "예비 실행 건너뜀 — 오늘(2026-12-15 UTC) 리포트가 이미 나감, 새 집계는 다음 리포트에\n")
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.state.read_text(), before)

        self.run_cli([self.day_store(12, 13, 14)], "2026-12-16")              # next morning
        self.assertEqual(len(self.sent), 2)
        self.assertRegex(self.sent[1], r"(?m)^<b>A</b>\n12/14 ")

    def test_late_backup_is_silent_after_a_quiet_or_failure_message(self):
        self.run_cli([self.day_store(13)], "2026-12-15")
        self.run_cli([self.day_store(13)], "2026-12-16")                      # nothing new
        self.assertEqual(self.run_cli([self.day_store(13, 14)], "2026-12-16", "--backup"), 0)
        self.run_cli([fake_store("a", StoreError("HTTP 500"))], "2026-12-17")  # failure
        self.assertEqual(self.run_cli([self.day_store(13, 14)], "2026-12-17", "--backup"), 0)
        self.assertEqual(len(self.sent), 3)

    def test_backup_sends_when_the_days_report_did_not_go_out(self):
        self.run_cli([self.day_store(13)], "2026-12-14")
        self.run_cli([self.day_store(13, 14)], "2026-12-15", "--backup")      # no run that morning
        self.assertRegex(self.sent[1], r"(?m)^<b>A</b>\n12/14 ")

        def boom(*a, **kw):
            raise RuntimeError("Telegram sendMessage HTTP 502")
        with mock.patch.object(cli.telegram, "send", boom):                   # failed to send
            self.assertEqual(self.run_cli([self.day_store(13, 14, 15)], "2026-12-16"), 2)
        self.run_cli([self.day_store(13, 14, 15)], "2026-12-16", "--backup")
        self.assertRegex(self.sent[2], r"(?m)^<b>A</b>\n12/15 ")
        self.run_cli([self.day_store(13, 14, 15)], "2026-12-17", "--backup")
        self.assertEqual(self.sent[3], "새 집계 없음 (A 12/15까지 반영)")

    def test_backup_with_no_state_or_one_without_last_sent(self):
        self.run_cli([self.day_store(13)], "2026-12-15", "--backup")          # first run ever
        self.assertEqual(len(self.sent), 1)
        self.state.write_text(json.dumps({"stores": {"a": {"sent": ["2026-12-13"], "failures": 0,
                                                           "failing_since": None}}}))
        self.run_cli([self.day_store(13, 14)], "2026-12-15", "--backup")
        self.assertRegex(self.sent[1], r"(?m)^<b>A</b>\n12/14 ")
        self.assertEqual(json.loads(self.state.read_text())["last_sent"], "2026-12-15")

    def test_dispatch_after_an_on_time_backup_repeats_nothing(self):
        self.run_cli([self.day_store(13)], "2026-12-15", "--backup")
        self.run_cli([self.day_store(13)], "2026-12-15")
        self.assertEqual(len(self.sent), 1)                                   # same days
        self.run_cli([self.day_store(13)], "2026-12-16", "--backup")
        self.run_cli([self.day_store(13)], "2026-12-16")
        self.assertEqual(len(self.sent), 2)                                   # "nothing new" once

    def test_dispatch_does_not_repeat_a_failure_the_backup_reported(self):
        good, bad = self.day_store(13), fake_store("b", StoreError("HTTP 500"))
        self.assertEqual(self.run_cli([good, bad], "2026-12-15", "--backup"), 1)
        self.assertEqual(self.run_cli([good, bad], "2026-12-15"), 1)          # still a failed run
        self.assertEqual(len(self.sent), 1)
        self.run_cli([self.day_store(13, 14), bad], "2026-12-15")             # real news goes out
        self.assertIn("B 조회 실패", self.sent[1])
        self.assertRegex(self.sent[1], r"(?m)^<b>A</b>\n12/14 ")
        self.run_cli([fake_store("a", StoreError("HTTP 500")), bad], "2026-12-15")
        self.assertIn("A 조회 실패", self.sent[2])                             # so does another failure
        self.run_cli([good, bad], "2026-12-16")
        self.assertIn("B 조회 실패 (2일째)", self.sent[3])                      # and the next day's
        self.run_cli([good, bad], "2026-12-16")                               # two dispatches: as before
        self.assertEqual(len(self.sent), 5)


if __name__ == "__main__":
    unittest.main()
