"""Send new (and edited) store reviews to Telegram.

    python -m kaching.reviews --dry-run [--state FILE]
        query the stores and print the messages; no Telegram, no state written
    python -m kaching.reviews --state FILE
        send to Telegram (TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID), then update FILE
    python -m kaching.reviews --state FILE --resend
        send every review the stores return now, sent before or not, and
        leave FILE as it is (failures aren't counted or reported either)

Every review the stores return that was not sent before goes out, including
on the first run. A review whose text or rating changed since it was sent goes
out again marked "(수정)". Each comes with a Korean translation of its title
and body (Google Cloud Translation, signed in with GOOGLE_PLAY_SA_KEY; at most
TRANSLATE_CHAR_LIMIT characters a run, default 20,000), unless it is in Korean
already or the translation is skipped or fails (then the original goes alone). A store that fails doesn't stop the others; it is
reported once it failed ALERT_AFTER runs in a row, then at most once a day.
The run exits 0 even then (it runs every 10 minutes, and a failed run would
mail the owner each time); it exits 2 only when Telegram can't be reached.
"""
import argparse
import datetime as dt
import os
import sys
import time
import traceback
from pathlib import Path

from .. import telegram
from ..model import StoreError
from . import appstore, core, msstore, translate

# Message order. Adding a store = a module with a STORE, listed here.
STORES = [appstore.STORE, msstore.STORE]


def collect(env, state, now: dt.datetime, resend: bool = False) -> list[core.Outcome]:
    outcomes = []
    for store in STORES:
        e = core.entry(state, store.key)
        o = core.Outcome(store)
        try:
            missing = [k for k in store.env if not env.get(k, "").strip()]
            if missing:
                raise StoreError("설정 없음: " + ", ".join(missing))
            o.reviews = store.fetch(env, now.date())
        except StoreError as ex:
            o.error = str(ex)
        except Exception as ex:
            traceback.print_exc()
            o.error = f"예상 못 한 오류 {type(ex).__name__}"
        if o.error:
            o.alert = core.record_failure(e, now) and not resend
        else:
            o.changed = core.changes(o.reviews, {} if resend else e["seen"])
            core.record_success(e, o.reviews, now.date())
        outcomes.append(o)
    return outcomes


def items(outcomes, state, today: dt.date, korean=lambda parts: None):
    """(text, on_sent) for each review and failure report, in message order.
    `korean` translates a review's [title, body] (None: no translation)."""
    out = []
    for o in outcomes:
        e = core.entry(state, o.store.key)
        for review, edited in o.changed:
            ko = korean([review.title, review.body])
            out.append((core.review_text(o.store, review, edited, ko),
                        lambda e=e, r=review: core.mark_sent(e, r)))
    for o in outcomes:
        if o.alert:
            e = core.entry(state, o.store.key)
            out.append((core.failure_text(o.store, o.error, e["failing_since"]),
                        lambda e=e: e.update(alerted=today.isoformat())))
    return out


def log_line(o: core.Outcome) -> str:
    if o.error:
        return f"{o.store.title}: 조회 실패({o.error})" + (" — 알림" if o.alert else "")
    edited = sum(1 for _, ed in o.changed if ed)
    return f"{o.store.title}: 리뷰 {len(o.reviews)}건 중 새 리뷰 {len(o.changed) - edited}, 수정 {edited}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m kaching.reviews", description=__doc__.split("\n\n")[0])
    ap.add_argument("--dry-run", action="store_true",
                    help="print the messages; don't send them or write state")
    ap.add_argument("--state", type=Path, help="JSON file of reviews already sent")
    ap.add_argument("--resend", action="store_true",
                    help="send every current review again; don't change the state")
    args = ap.parse_args(argv)
    if not args.dry_run and not args.state:
        ap.error("--state is required unless --dry-run")

    now = dt.datetime.now(dt.timezone.utc)
    state = core.load(args.state)
    outcomes = collect(os.environ, state, now, args.resend)
    for o in outcomes:
        print(log_line(o))
    translator = translate.Translator.from_env(os.environ)
    todo = items(outcomes, state, now.date(), translator.korean)
    print(translator.summary())
    messages = core.pack([text for text, _ in todo])

    if args.dry_run:
        for text, _ in messages:
            print("\n----- 메시지 -----\n" + text)
        print(f"\n(dry-run: 텔레그램 메시지 {len(messages)}개" + (")" if messages else " — 보낼 것 없음)"))
        return 0

    status = 0
    if messages:
        bot = os.environ.get("TELEGRAM_BOT_TOKEN", "")
        chat = os.environ.get("TELEGRAM_CHAT_ID", "")
        if not bot or not chat:
            print("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be set", file=sys.stderr)
            return 2
        sent = 0
        for text, idx in messages:
            if sent:
                time.sleep(1)   # stay well under Telegram's per-chat rate limit
            try:
                telegram.send(bot, chat, text, pre=False)
            except Exception as ex:
                # What went out is recorded below; the rest goes out next run.
                print(f"보내기 실패: {ex}", file=sys.stderr)
                status = 2
                break
            sent += 1
            for i in idx:
                todo[i][1]()
        print(f"텔레그램 메시지 {sent}/{len(messages)}개 보냄")
    if args.resend:
        print("resend: 상태는 그대로 둔다")
    else:
        core.save(args.state, state)
    return status


if __name__ == "__main__":
    sys.exit(main())
