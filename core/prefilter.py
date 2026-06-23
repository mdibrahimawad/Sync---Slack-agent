from __future__ import annotations

import re


_CUE_PATTERNS = [
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\b(?:will|i'll|we'll|ill|well)\b",
        r"\bby\s+(?:eod|today|tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday|\d{1,2}(?::\d{2})?\s*(?:am|pm)?|\d{1,2}(?:st|nd|rd|th)?)\b",
        r"\bneed\b.+\bbefore\b",
        r"\bdepends?\s+on\b",
        r"\bblocked\b",
        r"\b(?:done|merged|approved|fixed|shipped)\b",
        r"\bwe\s+decided\b",
        r"\b(?:launch|ship|fix|support)\b",
        r"\bfollow\s*up\b",
        r"\b(?:deadline|eta|handoff|owner|commit|committed|promise)\b",
    )
]

_BORDERLINE_PATTERNS = [
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\b(?:before|after|next week|end of month|q[1-4])\b",
        r"\b(?:waiting on|ask|confirm|deliver|delivery|timeline|date)\b",
    )
]


def looks_relevant(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return False

    return any(pattern.search(stripped) for pattern in _CUE_PATTERNS) or any(
        pattern.search(stripped) for pattern in _BORDERLINE_PATTERNS
    )

