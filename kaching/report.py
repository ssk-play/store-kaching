"""Which days are new, and the Telegram message text.

The message is a fixed-width table (sent as <pre>): first one line per store
and new day with its net amount, then each store's products. Amounts are net
of tax and store fees, in USD.

    App Store   11/29  $66.10
    MS Store    11/29   $2.10
    합계               $68.20
    7일               $412.04
    MS Store 11/27 수정: $10.00 → $12.10 (AirPair 평생권 +1)
    Google Play 조회 실패 (2일째)

    [App Store]
    Lifetime EarlyBird  10건  $58.30
    Pro Monthly          4건   $7.80

A day already sent is compared again on later runs while it is among the
last REVISE_DAYS days a store's data covers; if its sales (count and amount
per app, product and currency) changed, a "수정" line says how. Amounts are
compared in the store's own currencies, so a new exchange rate alone is not
a change.
"""
import datetime as dt
import unicodedata
from collections import defaultdict
from dataclasses import dataclass

from .fx import Rates
from .model import Fetched, Sale, Store
from .state import Summary

WEEK_DAYS = 7
REVISE_DAYS = 7   # within every store's lookback window


@dataclass
class Outcome:
    store: Store
    fetched: Fetched | None = None
    error: str | None = None
    new_dates: tuple[dt.date, ...] = ()
    failing_since: dt.date | None = None   # set when error
    # Already-sent days whose sales changed: (date, as sent, as now).
    revisions: tuple[tuple[dt.date, Summary, Summary], ...] = ()
    # Summaries to store after this run; None leaves the stored ones as they are.
    sums: dict[dt.date, Summary] | None = None
    seconds: float | None = None   # how long the store took, for the log


def sale_dates(fetched: Fetched) -> set[dt.date]:
    if fetched.through is None:
        return set()
    return {s.date for s in fetched.sales if s.date <= fetched.through}


def new_dates(fetched: Fetched, sent: set[dt.date] | None) -> tuple[dt.date, ...]:
    """Days with sales not reported yet.

    `sent` is None when this store has no state yet (or on a resend): then
    only the latest day with sales counts, so a lost cache doesn't resend the
    whole window."""
    dates = sale_dates(fetched)
    if sent is None:
        return (max(dates),) if dates else ()
    return tuple(sorted(dates - sent))


def day_summary(sales: list[Sale], date: dt.date) -> Summary:
    totals: dict[tuple[str, str, str], list] = defaultdict(lambda: [0, 0.0])
    for s in sales:
        if s.date == date:
            totals[(s.app, s.product, s.currency)][0] += s.qty
            totals[(s.app, s.product, s.currency)][1] += s.amount
    return {k: (qty, round(amount, 2)) for k, (qty, amount) in totals.items()}


def recheck(fetched: Fetched, sent: set[dt.date], new: tuple[dt.date, ...],
            before: dict[dt.date, Summary] | None):
    """(summaries to store, revisions) over the last REVISE_DAYS days the data
    covers in full. A sent day is revised only if its summary as sent is known
    (`before`); otherwise its current one silently becomes the baseline, as on
    the first run with this feature or after the cache was lost."""
    if fetched.through is None or fetched.since is None:
        return None, ()
    start = max(fetched.since, fetched.through - dt.timedelta(days=REVISE_DAYS - 1))
    days = sorted(d for d in sent | sale_dates(fetched) if start <= d <= fetched.through)
    sums, revised = {}, []
    for d in days:
        sums[d] = now = day_summary(fetched.sales, d)
        old = (before or {}).get(d)
        if d in sent and d not in new and old is not None and old != now:
            revised.append((d, old, now))
    return sums, tuple(revised)


def money(sales: list[Sale], rates: Rates | None) -> str:
    """USD total; a currency without a rate is added on as its own amount."""
    by_cur: dict[str, float] = defaultdict(float)
    for s in sales:
        by_cur[s.currency] += s.amount
    usd = by_cur.pop("USD", 0.0)
    rest = {}
    for cur, amount in sorted(by_cur.items()):
        if rates and rates.per_usd.get(cur):
            usd += amount / rates.per_usd[cur]
        else:
            rest[cur] = amount
    parts = [f"${usd:,.2f}"] if usd or not rest else []
    parts += [f"{cur} {amount:,.2f}" for cur, amount in rest.items()]
    return " + ".join(parts)


def _width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def _table(rows: list[list[str]]) -> list[str]:
    """Columns padded to a common width: the first left-aligned, the rest right."""
    widths = [max(_width(r[i]) for r in rows if len(r) > i) for i in range(max(map(len, rows)))]
    lines = []
    for r in rows:
        cells = [r[0] + " " * (widths[0] - _width(r[0]))]
        cells += [" " * (widths[i] - _width(c)) + c for i, c in enumerate(r[1:], 1)]
        lines.append("  ".join(cells).rstrip())
    return lines


def _summary_sales(date: dt.date, summary: Summary) -> list[Sale]:
    return [Sale(date, app, product, qty, amount, cur) for (app, product, cur), (qty, amount) in summary.items()]


def revision(title: str, date: dt.date, old: Summary, now: Summary, rates: Rates | None) -> str:
    """"MS Store 12/3 수정: $10.00 → $12.10 (AirPair 평생권 +1)": the day's
    total as sent and now, both at today's rates, and what changed."""
    changes = []
    for app, product in sorted({k[:2] for k in old.keys() | now.keys()}):
        a = {k: v for k, v in old.items() if k[:2] == (app, product)}
        b = {k: v for k, v in now.items() if k[:2] == (app, product)}
        if a == b:
            continue
        qty = sum(q for q, _ in b.values()) - sum(q for q, _ in a.values())
        changes.append(f"{app} {product} " + (f"{qty:+d}" if qty else "금액 변동"))
    return (f"{title} {date.month}/{date.day} 수정: {money(_summary_sales(date, old), rates)} → "
            f"{money(_summary_sales(date, now), rates)} ({', '.join(changes)})")


def _failure(o: Outcome, today: dt.date) -> str:
    line = f"{o.store.title} 조회 실패"
    if o.failing_since and o.failing_since < today:
        line += f" ({(today - o.failing_since).days + 1}일째)"
    return line


def summary(outcomes: list[Outcome], rates: Rates | None, today: dt.date) -> list[str]:
    rows, new, week = [], [], []
    for o in outcomes:
        if o.error:
            continue
        for date in o.new_dates:
            day = [s for s in o.fetched.sales if s.date == date]
            rows.append([o.store.title, f"{date:%m/%d}", money(day, rates)])
            new += day
        if o.fetched.through:
            start = o.fetched.through - dt.timedelta(days=WEEK_DAYS - 1)
            week += [s for s in o.fetched.sales if start <= s.date <= o.fetched.through]
    if len(rows) > 1:
        rows.append(["합계", "", money(new, rates)])
    if rows:
        rows.append(["7일", "", money(week, rates)])
    lines = _table(rows) if rows else []
    lines += [revision(o.store.title, *r, rates) for o in outcomes if not o.error for r in o.revisions]
    return lines + [_failure(o, today) for o in outcomes if o.error]


def products(o: Outcome, rates: Rates | None) -> list[str]:
    """[Store] and its products' count and amount over the new days, biggest first."""
    groups: dict[tuple[str, str], list[Sale]] = defaultdict(list)
    for s in o.fetched.sales:
        if s.date in o.new_dates:
            groups[(s.app, s.product)].append(s)
    one_app = len({app for app, _ in groups}) == 1
    usd = lambda sales: sum(s.amount / (rates.per_usd.get(s.currency) or 1) if rates else s.amount
                            for s in sales)
    rows = [[product if one_app else f"{app} {product}", f"{sum(s.qty for s in sales)}건",
             money(sales, rates)]
            for (app, product), sales in sorted(groups.items(), key=lambda kv: -usd(kv[1]))]
    return [f"[{o.store.title}]"] + _table(rows)


def nothing_new(outcomes: list[Outcome]) -> str:
    """The one line sent when no store has a new day, a revision or a failure,
    so a quiet day still shows the run happened and how far each store's data
    reaches."""
    reach = [f"{o.store.title} {o.fetched.through.month}/{o.fetched.through.day}"
             if o.fetched.through else f"{o.store.title} -" for o in outcomes]
    return f"새 집계 없음 ({' · '.join(reach)}까지 반영)"


def message(outcomes: list[Outcome], rates: Rates | None, today: dt.date) -> str:
    blocks = ["\n".join(summary(outcomes, rates, today))]
    blocks += ["\n".join(products(o, rates)) for o in outcomes if not o.error and o.new_dates]
    return "\n\n".join(blocks)
