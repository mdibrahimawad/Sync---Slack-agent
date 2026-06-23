from __future__ import annotations

import re
from typing import Any


REDACTION = "[redacted]"

_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
    re.DOTALL,
)
_TOKEN_PATTERNS = [
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bghp_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bBearer\s+eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b"),
    re.compile(r"\b[A-Za-z0-9/+=]{40}\b"),
]
_ASSIGNMENT_RE = re.compile(
    r"(?i)\b(password|passwd|secret|api[_-]?key|token)\s*[:=]\s*([^\s,;]+)"
)
_CARD_CANDIDATE_RE = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}\d?(?!\d)")


def redact_text(value: str | None) -> str:
    if value is None:
        return ""
    text = str(value)
    text = _PRIVATE_KEY_RE.sub(REDACTION, text)
    for pattern in _TOKEN_PATTERNS:
        text = pattern.sub(REDACTION, text)
    text = _ASSIGNMENT_RE.sub(lambda match: f"{match.group(1)}={REDACTION}", text)
    return _CARD_CANDIDATE_RE.sub(_redact_luhn_match, text)


def redact_obj(value: Any) -> Any:
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, list):
        return [redact_obj(entry) for entry in value]
    if isinstance(value, tuple):
        return tuple(redact_obj(entry) for entry in value)
    if isinstance(value, dict):
        return {key: redact_obj(entry) for key, entry in value.items()}
    return value


def _redact_luhn_match(match: re.Match[str]) -> str:
    value = match.group(0)
    digits = re.sub(r"\D", "", value)
    if 13 <= len(digits) <= 16 and _passes_luhn(digits):
        return REDACTION
    return value


def _passes_luhn(digits: str) -> bool:
    total = 0
    reverse_digits = digits[::-1]
    for index, char in enumerate(reverse_digits):
        digit = int(char)
        if index % 2 == 1:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0
