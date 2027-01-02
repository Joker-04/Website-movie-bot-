"""Configurable Telegram caption cleaner for MovieEra."""
import re
import unicodedata

from app.config import settings

URL_RE = re.compile(r"(?i)\b(?:https?://|www\.)\S+")
USERNAME_RE = re.compile(r"(?<![\w])@[A-Za-z0-9_]{4,}")
PROMO_LINE_RE = re.compile(
    r"(?i)^\s*(?:"
    r"powered\s+by\b|"
    r"join\s+(?:our|us|the)\b|"
    r"subscribe\s+(?:to|our)\b|"
    r"follow\s+(?:us|our)\b|"
    r"for\s+more\s+updates\b|"
    r"request\s+(?:movies|content)\b"
    r").*$"
)
EMOJI_RANGES = (
    (0x1F000, 0x1FAFF),
    (0x2600, 0x27BF),
    (0x2300, 0x23FF),
)


def _remove_emoji(text):
    kept = []
    for char in text:
        code = ord(char)
        if any(start <= code <= end for start, end in EMOJI_RANGES):
            continue
        if code in (0xFE0E, 0xFE0F, 0x200D, 0x20E3):
            continue
        kept.append(char)
    return "".join(kept)


def clean_caption(text):
    """Clean promotional noise without changing the media filename or metadata."""
    if not text or not settings.text_clean_enabled:
        return text or ""

    value = str(text).replace("\r\n", "\n").replace("\r", "\n")

    # Drop obvious standalone promotional footer lines, not movie information.
    lines = []
    for line in value.split("\n"):
        if PROMO_LINE_RE.match(line):
            continue
        lines.append(line)
    value = "\n".join(lines)

    if settings.text_remove_urls:
        value = URL_RE.sub("", value)
    if settings.text_remove_usernames:
        value = USERNAME_RE.sub("", value)
    if settings.text_remove_emojis:
        value = _remove_emoji(value)

    # Custom replacement rules use: old=new;another= replacement.
    for rule in settings.text_replace_rules:
        old, new = rule.split("=", 1)
        old = old.strip()
        if old:
            value = re.sub(re.escape(old), new.strip(), value, flags=re.I)

    # Remove configured words as whole words, case-insensitively.
    for word in settings.text_remove_words:
        value = re.sub(rf"(?<!\w){re.escape(word)}(?!\w)", "", value, flags=re.I)

    value = re.sub(r"[ \t]{2,}", " ", value)
    value = re.sub(r" *\n *", "\n", value)
    value = re.sub(r"\n{3,}", "\n\n", value)
    return value.strip()
