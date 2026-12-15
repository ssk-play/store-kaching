import html
import json
import re
import urllib.parse

from .http import HttpError, call

LIMIT = 4096


def visible(markup: str) -> str:
    """What the reader sees of a text marked up with <b> and escapes."""
    return html.unescape(re.sub(r"</?b>", "", markup))


def clip_markup(markup: str, limit: int) -> str:
    """`markup` cut to at most `limit` visible characters. Every line carries
    its own complete markup, so whole lines are kept and no tag, escape or
    amount is cut in half; only a first line too long by itself is cut inside."""
    if len(visible(markup)) <= limit:
        return markup
    kept, room = [], limit - 2   # for the closing "\n…"
    for line in markup.split("\n"):
        size = len(visible(line)) + (1 if kept else 0)
        if size > room:
            if not kept:
                kept.append(html.escape(visible(line)[:room], quote=False))
            break
        kept.append(line)
        room -= size
    return "\n".join(kept).rstrip("\n") + "\n…"


def send(bot_token: str, chat_id: str, text: str, markup: bool = False) -> None:
    """Send `text` as an ordinary message: as it is, or, with `markup`, as
    HTML whose lines are escaped already and may have <b> in them."""
    limit = LIMIT - 20   # the limit counts text after entity parsing
    fields = {"chat_id": chat_id, "disable_web_page_preview": "true"}
    if markup:
        fields.update(text=clip_markup(text, limit), parse_mode="HTML")
    else:
        fields.update(text=text if len(text) <= limit else text[:limit - 2] + "\n…")
    body = urllib.parse.urlencode(fields).encode()
    try:
        resp = json.loads(call(f"https://api.telegram.org/bot{bot_token}/sendMessage",
                               data=body, timeout=30, tries=3))
    except HttpError as e:
        # Telegram's description never contains the token; the URL does, and
        # HttpError doesn't carry it.
        try:
            reason = json.loads(e.text()).get("description", "")
        except ValueError:
            reason = ""
        raise RuntimeError(f"Telegram sendMessage HTTP {e.code} {reason}".strip()) from None
    if not resp.get("ok"):
        raise RuntimeError("Telegram sendMessage returned ok=false")
