"""Which days are new, and the Telegram message text."""
import datetime as dt
from collections import defaultdict
from dataclasses import dataclass

from .fx import SOURCE, Rates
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

    `sent` is None when this store has no state yet: then only the latest
    covered day counts, so a lost cache doesn't resend the whole window."""
    dates = sale_dates(fetched)
    if sent is None:
        return (fetched.through,) if fetched.through in dates else ()
    return tuple(sorted(dates - sent))


def _md(date: dt.date) -> str:
    return f"{date:%m-%d}"


def money(sales: list[Sale], rates: Rates | None) -> str:
    by_cur: dict[str, float] = defaultdict(float)
    for s in sales:
        by_cur[s.currency] += s.amount
    usd = by_cur.pop("USD", 0.0)
    converted = False
    rest = {}
    for cur, amount in sorted(by_cur.items()):
        if rates and rates.per_usd.get(cur):
            usd += amount / rates.per_usd[cur]
            converted = True
        else:
            rest[cur] = amount
    parts = [f"{'≈' if converted else ''}${usd:,.2f}"] if usd or not rest else []
    parts += [f"{cur} {amount:,.2f}" for cur, amount in rest.items()]
    return " + ".join(parts)


def count(sales: list[Sale]) -> str:
    net = sum(s.qty for s in sales)
    refunds = -sum(s.qty for s in sales if s.qty < 0)
    return f"{net}건" + (f"(환불 {refunds})" if refunds else "")


def store_section(o: Outcome, rates: Rates | None, today: dt.date) -> list[str]:
    head = f"[{o.store.title}]"
    if o.error:
        line = f"{head} 조회 실패({o.error})"
        if o.failing_since and o.failing_since < today:
            line += f" · {(today - o.failing_since).days + 1}일째"
        return [line]

    f = o.fetched
    lines = [f"{head} {o.store.basis}"]
    if not o.new_dates:
        lines.append("새 집계 없음" + (f"({_md(f.through)}까지 반영)" if f.through else ""))
    shown = []
    for date in o.new_dates:
        lines.append(_md(date))
        groups: dict[tuple[str, str], list[Sale]] = defaultdict(list)
        for s in f.sales:
            if s.date == date:
                groups[(s.app, s.product)].append(s)
        for (app, product), sales in sorted(groups.items()):
            lines.append(f"· {app} / {product} {count(sales)} {money(sales, rates)}")
            shown.append(sales)
    if len(shown) > 1:
        flat = [s for group in shown for s in group]
        lines.append(f"합계 {count(flat)} {money(flat, rates)}")

    if f.through:
        start = f.through - dt.timedelta(days=WEEK_DAYS - 1)
        week = [s for s in f.sales if start <= s.date <= f.through]
        lines.append(f"최근 7일({_md(start)}~{_md(f.through)}) {count(week)} {money(week, rates)}")
    return lines


def message(outcomes: list[Outcome], rates: Rates | None, today: dt.date) -> str:
    blocks = [f"💰 스토어 매출 ({today:%Y-%m-%d} UTC)"]
    for o in outcomes:
        blocks.append("\n".join(store_section(o, rates, today)))
    converted = rates and any(
        s.currency != "USD" and rates.per_usd.get(s.currency)
        for o in outcomes if o.fetched for s in o.fetched.sales)
    if converted:
        blocks.append(f"환율 {SOURCE} {rates.date:%m-%d} 기준")
    return "\n\n".join(blocks)
