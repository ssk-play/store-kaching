import datetime as dt
import hashlib
import json
from dataclasses import dataclass
from typing import Callable, Mapping


@dataclass(frozen=True)
class Review:
    id: str              # the store's review ID; stays the same when the review is edited
    app: str
    rating: int
    title: str
    body: str
    territory: str       # as the store gives it: "BRA" (App Store), "KR" (MS Store)
    version: str         # app version the review was written on; "" if the store doesn't say
    date: dt.date

    def digest(self) -> str:
        """Fingerprint of what the reviewer wrote, to tell an edited review."""
        text = json.dumps([self.rating, self.title, self.body], ensure_ascii=False)
        return hashlib.sha256(text.encode()).hexdigest()[:12]


@dataclass(frozen=True)
class ReviewStore:
    key: str                      # state key; never change once deployed
    title: str                    # shown in the message
    env: tuple[str, ...]          # required environment variables
    fetch: Callable[[Mapping[str, str], dt.date], list[Review]]
