"""Text conversion for the dock.

The dock font only covers Windows-1252, so Cyrillic is transliterated
(Ukrainian national romanization, simplified) and other characters lose their accents
when they are not in Windows-1252.
"""
import unicodedata

MAX_FIELD_BYTES = 96

TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "h", "ґ": "g", "д": "d", "е": "e", "є": "ye", "ж": "zh",
    "з": "z", "и": "y", "і": "i", "ї": "yi", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n",
    "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "kh", "ц": "ts",
    "ч": "ch", "ш": "sh", "щ": "shch", "ь": "", "ю": "yu", "я": "ya", "ʼ": "", "’": "'",
    "ы": "y", "э": "e", "ё": "yo", "ъ": "",
}


def to_dock_bytes(text, limit=MAX_FIELD_BYTES):
    out = []
    for ch in text or "":
        low = ch.lower()
        if low in TRANSLIT:
            t = TRANSLIT[low]
            out.append(t.capitalize() if ch != low else t)
            continue
        try:
            ch.encode("cp1252")
            out.append(ch)
        except UnicodeEncodeError:
            base = unicodedata.normalize("NFKD", ch).encode("cp1252", "ignore").decode("cp1252")
            out.append(base or "?")
    return "".join(out).encode("cp1252", "replace")[:limit]
