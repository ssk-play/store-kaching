import datetime as dt
from dataclasses import dataclass
from typing import Callable, Mapping


@dataclass(frozen=True)
class Sale:
    """One line of a store's daily report, summed however the store splits it.

    `amount` is what the developer keeps: after tax and the store's fee."""
    date: dt.date
    app: str
    product: str
    qty: int          # negative for refunds
    amount: float     # in `currency`; negative for refunds
    currency: str


@dataclass(frozen=True)
class Fetched:
    sales: list[Sale]
    # Latest date the store's data covers. A date up to here with no sales had
    # none; later dates may still change. None if the store had no data at all.
    through: dt.date | None
    # Earliest date the data covers in full, so a day from here to `through`
    # with no sales really had none. Days before it (or all days, if None) are
    # never compared with what was sent: their sales are unknown, not zero.
    since: dt.date | None = None


class StoreError(Exception):
    """A store could not be read. The message is a short reason that goes into
    the Telegram message and the (public) Actions log, so it must never carry a
    secret, a token, or a URL with an account identifier in it."""


@dataclass(frozen=True)
class Store:
    key: str                      # state key; never change once deployed
    title: str                    # shown in the message
    env: tuple[str, ...]          # required environment variables
    fetch: Callable[[Mapping[str, str], dt.date], Fetched]
