import html
import json
import urllib.parse

from .http import HttpError, call

LIMIT = 4096


def send(bot_token: str, chat_id: str, text: str, pre: bool = True) -> None:
    """Send `text` as a fixed-width block, so its columns line up, or as
    plain text (no markup parsed) when `pre` is False."""
    if len(text) > LIMIT - 20:   # the limit counts text after entity parsing
        text = text[:LIMIT - 22] + "\n…"
    fields = {"chat_id": chat_id, "text": text, "disable_web_page_preview": "true"}
    if pre:
        fields.update(text=f"<pre>{html.escape(text, quote=False)}</pre>", parse_mode="HTML")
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
