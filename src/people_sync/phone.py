"""Compare stored phone values without treating a provider's canonical value as readback."""

import re
from collections import Counter

_EXTENSION = re.compile(r"\s*(?:;ext=|extension\s*|ext\.?\s*|[x#]\s*)([0-9]+)\s*$", re.I)
_SEPARATORS = re.compile(r"[\s().\-\u200e\u200f]")
_INTERNATIONAL = re.compile(r"\+[1-9][0-9]{1,14}")


def parts(value: str) -> tuple[str, str]:
    extension = _EXTENSION.search(value)
    base = value[: extension.start()] if extension else value
    return _SEPARATORS.sub("", base), extension[1] if extension else ""


def has_calling_code(value: str) -> bool:
    return _INTERNATIONAL.fullmatch(parts(value)[0]) is not None


def international(value: str, evidence: str) -> str:
    """Add an evidenced calling code, keeping the original extension."""
    base, extension = parts(value)
    candidate, candidate_extension = parts(evidence)
    if (
        not base.isascii()
        or not base.isdigit()
        or not _INTERNATIONAL.fullmatch(candidate)
        or (candidate_extension and extension != candidate_extension)
    ):
        return value
    if candidate[1:] != base and not (len(base) == 10 and candidate == "+1" + base):
        return value
    suffix = _EXTENSION.search(value)
    return candidate + (" " + suffix[0].strip() if suffix else "")


def values(numbers: list[dict]) -> Counter:
    return Counter(parts(row.get("value") or "") for row in numbers)


def typed_values(numbers: list[dict]) -> Counter:
    return Counter((parts(row.get("value") or ""), row.get("type") or "") for row in numbers)


def stored(person: dict) -> list[dict]:
    """Only phone values editable on the Google contact, excluding profile data."""
    return [
        row
        for row in person.get("phoneNumbers") or []
        if ((row.get("metadata") or {}).get("source") or {}).get("type") in (None, "CONTACT")
    ]
