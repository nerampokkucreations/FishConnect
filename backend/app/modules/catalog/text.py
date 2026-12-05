"""Bilingual text rules (SRS M05): NFC storage, script checks and search normalisation."""

from __future__ import annotations

import re
import unicodedata

ZWJ, ZWNJ = "‍", "‌"
VIRAMA = "്"

# Old-style chillu (consonant + virama + ZWJ) -> atomic chillu letter (Unicode 5.1), so
# "ന്‍" and "ൻ" are the same search term.
_CHILLU = {
    "ണ": "ൺ",  # ണ -> ൺ
    "ന": "ൻ",  # ന -> ൻ
    "ര": "ർ",  # ര -> ർ
    "ല": "ൽ",  # ല -> ൽ
    "ള": "ൾ",  # ള -> ൾ
    "ക": "ൿ",  # ക -> ൿ
}
_OLD_CHILLU = re.compile(f"([{''.join(_CHILLU)}]){VIRAMA}{ZWJ}")


def is_malayalam(ch: str) -> bool:
    return "ഀ" <= ch <= "ൿ"


def is_latin_letter(ch: str) -> bool:
    return ch.isalpha() and "LATIN" in unicodedata.name(ch, "")


def has_malayalam_letter(text: str) -> bool:
    return any(is_malayalam(ch) and ch.isalpha() for ch in text)


def has_latin_letter(text: str) -> bool:
    return any(is_latin_letter(ch) for ch in text)


def nfc(text: str) -> str:
    """Store text in NFC with the atomic chillu letters (BR-M05-5)."""
    text = unicodedata.normalize("NFC", text)
    return _OLD_CHILLU.sub(lambda m: _CHILLU[m.group(1)], text)


def _strip_latin_diacritics(text: str) -> str:
    out = []
    for ch in text:
        if is_latin_letter(ch):
            base = unicodedata.normalize("NFKD", ch)
            out.append("".join(c for c in base if not unicodedata.combining(c)))
        else:
            out.append(ch)
    return "".join(out)


def normalize_term(text: str) -> str:
    """Search key: NFC, case-folded, Latin diacritics removed (Malayalam vowel signs are
    kept: they change the word), joiners and punctuation removed, spaces collapsed."""
    text = _strip_latin_diacritics(nfc(text)).casefold()
    text = text.replace(ZWJ, "").replace(ZWNJ, "")
    kept = [
        ch if (ch.isalnum() or unicodedata.category(ch).startswith("M")) else " " for ch in text
    ]
    return " ".join("".join(kept).split())


def script_locale(text: str) -> str:
    """'ml' for Malayalam-script text, otherwise 'en'."""
    return "ml" if has_malayalam_letter(text) else "en"
