import datetime as dt
import json
import tempfile
import unittest
import urllib.parse
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

import kaching.reviews.__main__ as cli
from kaching import telegram
from kaching.model import StoreError
from kaching.http import NetworkError
from kaching.reviews import appstore, core, msstore, translate
from kaching.reviews.model import Review, ReviewStore

D = dt.date


def review(id="r1", rating=5, title="Great", body="Works", date=D(2026, 11, 30), app="AudioCast",
           territory="USA", version=""):
    return Review(id, app, rating, title, body, territory, version, date)


class ParseTest(unittest.TestCase):
    def test_app_store(self):
        data = {"data": [
            {"id": "a1", "attributes": {"rating": 4, "title": " Nice ", "body": "Body\n",
                                        "createdDate": "2026-11-14T17:03:45-08:00", "territory": "USA"}},
            {"id": "a2", "attributes": {"rating": None, "createdDate": "2026-11-14T00:00:00Z"}},
        ]}
        self.assertEqual(appstore.parse(data, "AudioCast"),
                         [Review("a1", "AudioCast", 4, "Nice", "Body", "USA", "", D(2026, 11, 14))])

    def test_ms_store_rating_only_and_dates(self):
        rows = [
            {"id": "m1", "date": "11/30/2026 4:51:07 AM", "rating": 5, "reviewTitle": None,
             "reviewText": None, "market": "KR", "packageVersion": "1.7.4.0"},
            {"id": "m2", "date": "2026-11-29T03:08:47", "rating": 1, "reviewTitle": "Bad",
             "reviewText": "No", "market": "BR", "packageVersion": None},
        ]
        self.assertEqual(msstore.parse(rows, "AirPair"), [
            Review("m1", "AirPair", 5, "", "", "KR", "1.7.4", D(2026, 11, 30)),
            Review("m2", "AirPair", 1, "Bad", "No", "BR", "", D(2026, 11, 29)),
        ])

    def test_short_version(self):
        self.assertEqual(msstore.short_version("1.0.1.0"), "1.0.1")
        self.assertEqual(msstore.short_version("1.0.1.3"), "1.0.1.3")
        self.assertEqual(msstore.short_version("2.1"), "2.1")


class CoreTest(unittest.TestCase):
    STORE = ReviewStore("appstore", "App Store", (), None)

    def test_text(self):
        self.assertEqual(core.review_text(self.STORE, review(rating=4, version="1.7.5"), False),
                         "[App Store] AudioCast ★4 (USA) 1.7.5\nGreat\nWorks")
        self.assertEqual(core.review_text(self.STORE, review(title="", body="", territory=""), True),
                         "[App Store] AudioCast ★5 (수정)")
        self.assertEqual(core.review_text(self.STORE, review(title="Ótimo", body="Funciona"), False,
                                          "훌륭함\n작동함"),
                         "[App Store] AudioCast ★5 (USA)\nÓtimo\nFunciona\n—\n훌륭함\n작동함")

    def test_changes_new_and_edited_oldest_first(self):
        old, new = review("a", date=D(2026, 11, 1)), review("b", date=D(2026, 11, 2))
        seen = {"a": {"h": old.digest(), "d": "2026-11-01"}}
        self.assertEqual(core.changes([new, old], seen), [(new, False)])
        edited = review("a", body="Works now", date=D(2026, 11, 3))
        self.assertEqual(core.changes([new, edited], seen), [(new, False), (edited, True)])

    def test_failure_reported_on_second_run_then_daily(self):
        e = core.entry({"stores": {}}, "x")
        t = dt.datetime(2026, 12, 1, 9, 10, tzinfo=dt.timezone.utc)
        self.assertFalse(core.record_failure(e, t))            # one blip: quiet
        self.assertTrue(core.record_failure(e, t + dt.timedelta(minutes=10)))
        e["alerted"] = "2026-12-01"
        self.assertFalse(core.record_failure(e, t + dt.timedelta(hours=5)))
        self.assertTrue(core.record_failure(e, t + dt.timedelta(days=1)))
        self.assertEqual((e["failures"], e["failing_since"]), (2, "2026-12-01T09:10"))
        core.record_success(e, [], D(2026, 12, 2))
        self.assertEqual((e["failures"], e["failing_since"]), (0, None))

    def test_old_reviews_forgotten_only_when_gone(self):
        e = core.entry({"stores": {}}, "x")
        e["seen"] = {"old": {"h": "1", "d": "2025-01-01"}, "kept": {"h": "2", "d": "2025-01-01"},
                     "recent": {"h": "3", "d": "2026-11-01"}}
        core.record_success(e, [review("kept")], D(2026, 12, 1))
        self.assertEqual(sorted(e["seen"]), ["kept", "recent"])

    def test_pack_and_clip(self):
        msgs = core.pack(["a" * 10, "b" * 10, "c" * 30], budget=25)
        self.assertEqual(msgs, [("a" * 10 + "\n\n" + "b" * 10, [0, 1]), ("c" * 24 + "…", [2])])
        clipped = core.clip("🎧" * 20, budget=11)   # each counts 2 in UTF-16
        self.assertEqual(clipped, "🎧" * 5 + "…")

    def test_telegram_plain_text(self):
        sent = {}

        def fake_call(url, data=None, **kw):
            sent.update(urllib.parse.parse_qsl(data.decode()))
            return b'{"ok": true}'
        with mock.patch.object(telegram, "call", fake_call):
            telegram.send("bot", "chat", "A&B <Pro>", pre=False)
        self.assertNotIn("parse_mode", sent)
        self.assertEqual(sent["text"], "A&B <Pro>")


def fake_store(key, result):
    def fetch(env, today):
        if isinstance(result, Exception):
            raise result
        return result()
    return ReviewStore(key, key.upper(), (), fetch)


def google_reply(text, source):
    """A translate_a/single reply, as JSON bytes."""
    return json.dumps([[[text, "orig", None, None, 10]], None, source]).encode()


class TranslateTest(unittest.TestCase):
    def setUp(self):
        self.calls, self.reply = [], google_reply("좋은 앱\n잘 된다", "en")

        def call(url, data=None, **kw):
            self.calls.append((url, urllib.parse.parse_qs(data.decode())))
            if isinstance(self.reply, Exception):
                raise self.reply
            return self.reply
        p = mock.patch.object(translate, "call", call)
        p.start()
        self.addCleanup(p.stop)
        self.tr = translate.Translator()

    def test_translates_with_post_and_auto_detect(self):
        with redirect_stderr(StringIO()):
            self.assertEqual(self.tr.korean("Nice app\nWorks"), "좋은 앱\n잘 된다")
        url, form = self.calls[0]
        self.assertIn("sl=auto", url)
        self.assertIn("tl=ko", url)
        self.assertEqual(form, {"q": ["Nice app\nWorks"]})

    def test_korean_or_empty_is_not_sent(self):
        for text in ["좋아요 잘 써요", "맥미니에서 iPhone으로 잘 돼요!", "", "★★★ 100%"]:
            self.assertIsNone(self.tr.korean(text), text)
        self.assertEqual(self.calls, [])
        self.reply = google_reply("좋아요", "ko")
        self.assertIsNone(self.tr.korean("joayo"))

    def test_failures_leave_text_out_then_stop_trying(self):
        self.reply = NetworkError("네트워크 오류: TimeoutError")
        err = StringIO()
        with redirect_stderr(err):
            self.assertIsNone(self.tr.korean("one"))
            self.reply = b"<html>"
            self.assertIsNone(self.tr.korean("two"))
            self.assertIsNone(self.tr.korean("three"))
        self.assertEqual(len(self.calls), translate.MAX_FAILURES)
        self.assertEqual(err.getvalue(), "번역 실패: 네트워크 오류: TimeoutError\n번역 실패: JSONDecodeError\n")

    def test_parse_skips_non_text_segments(self):
        data = [[["안녕. ", "Hi. ", None], ["잘 가", "Bye", None], [None, None, "annyeong"]], None, "en"]
        self.assertEqual(translate.parse(data), ("안녕. 잘 가", "en"))


class MainTest(unittest.TestCase):
    def setUp(self):
        self.state = Path(tempfile.mkdtemp()) / "reviews.json"
        self.sent, self.fail_send = [], False

        def send(bot, chat, text, pre=True):
            if self.fail_send:
                raise RuntimeError("Telegram sendMessage HTTP 502")
            self.sent.append(text)
        self.translated = {}   # text → Korean; any other text fails to translate

        def call(url, data=None, **kw):
            text = urllib.parse.parse_qs(data.decode())["q"][0]
            if text not in self.translated:
                raise NetworkError("네트워크 오류: TimeoutError")
            return google_reply(self.translated[text], "en")
        for p in [mock.patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ID": "c"}),
                  mock.patch.object(translate, "call", call),
                  mock.patch.object(cli.telegram, "send", send),
                  mock.patch.object(cli.time, "sleep", lambda s: None)]:
            p.start()
            self.addCleanup(p.stop)
        self.a = [review("a1")]
        self.m = [review("m1", app="AirPair", territory="KR", title="", body="")]

    def run_main(self, stores, *flags):
        with mock.patch.object(cli, "STORES", stores), redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            return cli.main(["--state", str(self.state), *flags])

    def stores(self, a=None, m=None):
        return [fake_store("appstore", a or (lambda: self.a)), fake_store("msstore", m or (lambda: self.m))]

    def test_first_run_sends_all_then_nothing(self):
        self.assertEqual(self.run_main(self.stores()), 0)
        self.assertEqual(self.sent, ["[APPSTORE] AudioCast ★5 (USA)\nGreat\nWorks\n\n[MSSTORE] AirPair ★5 (KR)"])
        self.run_main(self.stores())
        self.assertEqual(len(self.sent), 1)

    def test_translation_follows_original_and_is_not_resent(self):
        self.translated = {"Great\nWorks": "훌륭함\n작동함"}
        self.run_main(self.stores())
        self.assertEqual(self.sent, ["[APPSTORE] AudioCast ★5 (USA)\nGreat\nWorks\n—\n훌륭함\n작동함"
                                     "\n\n[MSSTORE] AirPair ★5 (KR)"])
        self.run_main(self.stores())
        self.assertEqual(len(self.sent), 1)

    def test_reviews_sent_untranslated_are_not_resent_translated(self):
        self.run_main(self.stores())                       # translator down
        self.translated = {"Great\nWorks": "훌륭함\n작동함"}
        self.run_main(self.stores())
        self.assertEqual(self.sent, ["[APPSTORE] AudioCast ★5 (USA)\nGreat\nWorks\n\n[MSSTORE] AirPair ★5 (KR)"])

    def test_resend_sends_everything_with_translation_and_keeps_state(self):
        self.run_main(self.stores())
        before = self.state.read_text()
        self.translated = {"Great\nWorks": "훌륭함\n작동함"}
        self.a = [review("a1"), review("a2", date=D(2026, 11, 29))]   # a2 is new
        self.assertEqual(self.run_main(self.stores(), "--resend"), 0)
        self.assertEqual(self.sent[1], "[APPSTORE] AudioCast ★5 (USA)\nGreat\nWorks\n—\n훌륭함\n작동함\n\n"
                                       "[APPSTORE] AudioCast ★5 (USA)\nGreat\nWorks\n—\n훌륭함\n작동함\n\n"
                                       "[MSSTORE] AirPair ★5 (KR)")
        self.assertEqual(self.state.read_text(), before)
        self.run_main(self.stores())            # the next scheduled run sends only what is new
        self.assertEqual(len(self.sent), 3)
        self.assertIn("\n—\n", self.sent[2])
        self.assertEqual(self.sent[2].count("[APPSTORE]"), 1)

    def test_resend_neither_counts_nor_reports_failures(self):
        self.run_main(self.stores())
        before = self.state.read_text()
        down = StoreError("인증 401")
        for _ in range(3):
            self.run_main(self.stores(m=down), "--resend")
        self.assertEqual([t.count("[MSSTORE]") for t in self.sent[1:]], [0, 0, 0])
        self.assertEqual(self.state.read_text(), before)

    def test_edit_is_sent_again_once(self):
        self.run_main(self.stores())
        self.a = [review("a1", body="Works, edited")]
        self.run_main(self.stores())
        self.run_main(self.stores())
        self.assertEqual(self.sent[1:], ["[APPSTORE] AudioCast ★5 (USA) (수정)\nGreat\nWorks, edited"])

    def test_one_store_failing_doesnt_stop_the_other_and_alerts_once(self):
        down = StoreError("인증 401")
        for _ in range(3):
            self.assertEqual(self.run_main(self.stores(m=down)), 0)
        self.assertEqual(self.sent[0], "[APPSTORE] AudioCast ★5 (USA)\nGreat\nWorks")
        self.assertEqual(len(self.sent), 2)
        self.assertRegex(self.sent[1], r"^\[MSSTORE\] 리뷰 조회 실패: 인증 401 \(\d{4}-\d\d-\d\d \d\d:\d\d UTC부터\)$")
        state = json.loads(self.state.read_text())["stores"]
        self.assertEqual(state["msstore"]["seen"], {})
        self.assertEqual(state["appstore"]["failures"], 0)

    def test_send_failure_keeps_unsent_for_next_run(self):
        self.fail_send = True
        self.assertEqual(self.run_main(self.stores()), 2)
        self.fail_send = False
        self.run_main(self.stores())
        self.assertEqual(len(self.sent), 1)
        self.assertIn("AirPair", self.sent[0])


if __name__ == "__main__":
    unittest.main()
