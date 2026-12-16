"""Send each store's newly counted sales days to Telegram as one message.

    python -m kaching --dry-run [--state FILE]
        query the stores and print the message; no Telegram, no state written
    python -m kaching --state FILE
        send to Telegram (TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID), then update FILE
    python -m kaching --state FILE --resend
        also send each store's latest day with sales again, even if sent already
    python -m kaching --state FILE --backup
        the backup schedule's run: send only if no message went out today (UTC)

Store credentials come from environment variables (see README). A store that
fails is reported in the message and makes the run exit 1 after the message
went out, so a failure shows up both in Telegram and as a failed run.

A day already sent whose sales have changed since (stores keep correcting
their last few days) gets one "수정" line saying what changed, once per change.

With no new day, revision or failure, one "nothing new" line goes out instead,
at most once per UTC day and not on a day that already had a message.

The backup schedule can fire many hours late. With --backup a run on a day
that already had a message stops before querying the stores and leaves the
state as it is, so whatever came in since is news for the next day's run.
"""
import argparse
import copy
import datetime as dt
import os
import sys
import time
import traceback
from pathlib import Path

from . import appstore, fx, googleplay, msstore, state as statefile, telegram
from .model import StoreError
from .report import Outcome, message, new_dates, nothing_new, recheck, sale_dates

# Message order. Adding a store = a module with a STORE, listed here.
STORES = [appstore.STORE, msstore.STORE, googleplay.STORE]


def collect(env, state, today, resend=False, key=None, log=None):
    """Query each store in turn; `log` gets each one's log_line as soon as it
    is done, so a slow store shows up in the log while the run is going."""
    outcomes = []
    for store in STORES:
        started = time.monotonic()
        entry = statefile.store_entry(state, store.key)
        o = Outcome(store)
        try:
            missing = [k for k in store.env if not env.get(k, "").strip()]
            if missing:
                raise StoreError("설정 없음: " + ", ".join(missing))
            o.fetched = store.fetch(env, today)
            sent = None if entry is None or resend else statefile.sent_dates(entry)
            o.new_dates = new_dates(o.fetched, sent)
            before = statefile.unseal(key, store.key, entry)
            o.sums, o.revisions = recheck(o.fetched, statefile.sent_dates(entry), o.new_dates, before)
            if o.sums == before:
                o.sums = None   # unchanged: keep the stored copy as it is
        except StoreError as e:
            o.error = str(e)
        except Exception as e:
            traceback.print_exc()
            o.error = f"예상 못 한 오류 {type(e).__name__}"
        if o.error:
            since = (entry or {}).get("failing_since")
            o.failing_since = dt.date.fromisoformat(since) if since else today
        o.seconds = time.monotonic() - started
        outcomes.append(o)
        if log:
            log(log_line(o))
    return outcomes


def next_state(state, outcomes, today, sent=False, key=None, backup=False):
    new = copy.deepcopy(state) if state else {"stores": {}}
    if sent:
        new["last_sent"] = today.isoformat()
    for o in outcomes:
        entry = new["stores"].setdefault(o.store.key, {"sent": [], "failures": 0, "failing_since": None})
        if o.error:
            entry["failures"] = entry.get("failures", 0) + 1
            entry["failing_since"] = o.failing_since.isoformat()
            if sent and backup:
                entry["backup_told"] = today.isoformat()
        else:
            # Every covered day with sales is now known: the new ones were just
            # sent, and on a first run the older ones are deliberately skipped.
            entry["sent"] = sorted(set(entry.get("sent", [])) |
                                   {d.isoformat() for d in sale_dates(o.fetched)})
            entry["failures"] = 0
            entry["failing_since"] = None
            # The days revised now are stored as they are now, so a change is
            # reported once.
            if key is not None and o.sums is not None:
                entry["sums"] = statefile.seal(key, o.store.key, o.sums)
    return new


def log_line(o: Outcome) -> str:
    # Goes to the public Actions log: dates and reasons only, never amounts.
    if o.error:
        line = f"{o.store.title}: 조회 실패({o.error})"
    else:
        days = ", ".join(d.isoformat() for d in o.new_dates) or "없음"
        line = f"{o.store.title}: 새 날짜 {days} (반영 {o.fetched.through})"
        if o.revisions:
            line += ", " + ", ".join(d.isoformat() for d, _, _ in o.revisions) + " 수정 있음"
    if o.seconds is not None:
        line += f" · {seconds(o.seconds)}"
    return line


def seconds(s: float) -> str:
    return f"{s:.1f}초"


def log(line: str) -> None:
    # Flushed at once: the Actions log shows each line as the run goes.
    print(line, flush=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m kaching", description=__doc__.split("\n\n")[0])
    ap.add_argument("--dry-run", action="store_true",
                    help="print the message; don't send it or write state")
    ap.add_argument("--state", type=Path, help="JSON file of days already reported")
    ap.add_argument("--resend", action="store_true",
                    help="send each store's latest day with sales even if it went out already")
    ap.add_argument("--backup", action="store_true",
                    help="do nothing if a message already went out today (UTC)")
    ap.add_argument("--today", type=dt.date.fromisoformat, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if not args.dry_run and not args.state:
        ap.error("--state is required unless --dry-run")

    today = args.today or dt.datetime.now(dt.timezone.utc).date()
    state = statefile.load(args.state)
    if args.backup and statefile.last_sent(state) == today:
        log(f"예비 실행 건너뜀 — 오늘({today} UTC) 리포트가 이미 나감, 새 집계는 다음 리포트에")
        return 0
    key = statefile.sums_key(os.environ.get("TELEGRAM_BOT_TOKEN", ""))
    outcomes = collect(os.environ, state, today, args.resend, key, log=log)

    needs_rates = any(s.currency != "USD" for o in outcomes if o.fetched for s in o.fetched.sales)
    rates = None
    if needs_rates:
        started = time.monotonic()
        rates = fx.usd_rates()
        log(f"환율 조회 · {seconds(time.monotonic() - started)}")
    failed = any(o.error for o in outcomes)
    # A failure the backup run already reported today is no news to the run
    # that comes after it (unless that one was asked to resend).
    told = {o.store.key for o in outcomes if not args.resend
            and statefile.backup_told(statefile.store_entry(state, o.store.key)) == today}
    news = any(o.new_dates or o.revisions or (o.error and o.store.key not in told) for o in outcomes)
    text = message(outcomes, rates, today) if news or failed else nothing_new(outcomes)
    # A second run on the same day (external cron plus the backup schedule)
    # stays silent unless it has news of its own.
    worth_sending = news or statefile.last_sent(state) != today

    if args.dry_run:
        print(telegram.visible(text))
        print("\n(dry-run: 텔레그램 " + ("보낼 내용" if worth_sending else "보낼 것 없음 — 새 날짜·수정·실패 없고 오늘 이미 보냄") + ")")
        return 1 if failed else 0

    if worth_sending:
        bot, chat = os.environ.get("TELEGRAM_BOT_TOKEN", ""), os.environ.get("TELEGRAM_CHAT_ID", "")
        if not bot or not chat:
            print("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be set", file=sys.stderr)
            return 2
        started = time.monotonic()
        try:
            telegram.send(bot, chat, text, markup=True)
        except Exception as e:
            # State is not written, so the same days go out on the next run.
            print(f"보내기 실패: {e} · {seconds(time.monotonic() - started)}", file=sys.stderr, flush=True)
            return 2
        took = seconds(time.monotonic() - started)
        log(f"텔레그램 발송 완료 · {took}" if news else f"새 날짜·수정·실패 없음 — '새 집계 없음' 발송 완료 · {took}")
    elif failed:
        log("새 날짜·수정 없음, 실패는 오늘 예비 실행이 이미 알림 — 텔레그램 보내지 않음")
    else:
        log("새 날짜·수정·실패 없음 — 오늘 이미 보냄, 텔레그램 보내지 않음")

    statefile.save(args.state, next_state(state, outcomes, today, sent=worth_sending, key=key,
                                           backup=args.backup), today)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
