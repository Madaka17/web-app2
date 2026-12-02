"""Text normalisation shared by the plan generator, the OCR eval and plan_reader.

thai_loose() removes what OCR tends to drop from Thai text (combining vowels and
tone marks), so a name read as ทีจอดรถ still matches ที่จอดรถ.
"""
import difflib
import re

# Thai combining marks that OCR drops: U+0E31, U+0E34-U+0E3A, U+0E47-U+0E4E.
# U+0E33 (sara am) is deliberately kept, so ห้องน้ำ still differs from ห้องน้า.
_DROP = {0x0E31} | set(range(0x0E34, 0x0E3B)) | set(range(0x0E47, 0x0E4F))
_THAI_DIGITS = {0x0E50 + i: str(i) for i in range(10)}
SIMILARITY = 0.85


def _map_digits(s: str) -> str:
    """Map Thai digits to Arabic and remove all whitespace. Keeps every mark."""
    return "".join(_THAI_DIGITS.get(ord(ch), ch) for ch in s if not ch.isspace())


def thai_loose(s: str) -> str:
    """Strip whitespace and combining marks, and map Thai digits to Arabic."""
    out = []
    for ch in s:
        code = ord(ch)
        if ch.isspace() or code in _DROP:
            continue
        out.append(_THAI_DIGITS.get(code, ch))
    return "".join(out)


def loose_match(name: str, text: str) -> bool:
    """True if the loose form of name is inside text, or the text is similar enough.

    Similarity uses _map_digits forms, not thai_loose forms: dropping tone marks
    shrinks both strings, so ห้องน้ำ vs ห้องน้า would fall to 0.80 and miss the
    threshold. The similarity branch also requires the name's digits to appear in
    the text's digits, so ห้องนอน 1 does not match a line reading ห้องนอน 2.
    """
    if thai_loose(name) in thai_loose(text):
        return True
    name_digits = re.sub(r"\D", "", _map_digits(name))
    text_digits = re.sub(r"\D", "", _map_digits(text))
    if name_digits and name_digits not in text_digits:
        return False
    ratio = difflib.SequenceMatcher(None, _map_digits(name), _map_digits(text)).ratio()
    return ratio >= SIMILARITY
