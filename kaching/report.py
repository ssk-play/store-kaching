"""Which days are new, and the Telegram message text.

The message is a fixed-width table (sent as <pre>): first one line per store
and new day with its net amount, then each store's products. Amounts are net
of tax and store fees, in USD.

    App Store   11/29  $66.10
    MS Store    11/29   $2.10
    합계               $68.20
    7일               $412.04
    Google Play 조회 실패 (2일째)

    [App Store]
    Lifetime EarlyBird  10건  $58.30
    Pro Monthly          4건   $7.80
"""
import datetime as dt
import unicodedata
from collections import defaultdict
from dataclasses import dataclass

from .fx import Rates
from .model import Fetched, Sale, Store

WEEK_DAYS = 7


@dataclass
class Outcome:
    store: Store
    fetched: Fetched | None = None
    error: str | None = None
    new_dates: tuple[dt.date, ...] = ()
    failing_since: dt.date | None = None   # set when error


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
    """The one line sent when no store has a new day or a failure, so a quiet
    day still shows the run happened and how far each store's data reaches."""
    reach = [f"{o.store.title} {o.fetched.through.month}/{o.fetched.through.day}"
             if o.fetched.through else f"{o.store.title} -" for o in outcomes]
    return f"새 집계 없음 ({' · '.join(reach)}까지 반영)"


def message(outcomes: list[Outcome], rates: Rates | None, today: dt.date) -> str:
    blocks = ["\n".join(summary(outcomes, rates, today))]
    blocks += ["\n".join(products(o, rates)) for o in outcomes if not o.error and o.new_dates]
    return "\n\n".join(blocks)
