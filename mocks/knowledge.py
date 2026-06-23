from __future__ import annotations

import re
from typing import Any


ROADMAP = {
    "sso": {
        "status": "planned",
        "quarter": "Q4",
        "ref": "roadmap#sso",
        "snippet": "SSO — planned Q4 2026",
    }
}
JIRA = {
    "PAY-412": {
        "status": "In Progress",
        "summary": "Payments webhook",
        "ref": "https://jira.example/browse/PAY-412",
    }
}
GITHUB = {
    "export": {
        "pr": 87,
        "merged": False,
        "ref": "https://github.com/acme/backend/pull/87",
        "title": "Export feature",
    },
    "billing-closeout": {
        "pr": 88,
        "merged": True,
        "ref": "https://github.com/acme/backend/pull/88",
        "title": "Billing closeout",
    }
}


def _tokens(value: str) -> set[str]:
    return {
        token
        for token in re.split(r"[^a-z0-9]+", value.casefold().replace("feature:", ""))
        if token
    }


def _clean_subject(subject: str) -> str:
    value = subject.casefold().strip()
    if value.startswith("feature:"):
        value = value[len("feature:") :]
    return value


def lookup_roadmap(subject: str) -> dict[str, Any]:
    entry = ROADMAP.get(_clean_subject(subject))
    if entry is None:
        return {"found": False}
    return {
        "found": True,
        "ref": entry["ref"],
        "snippet": entry["snippet"],
        "source_type": "roadmap",
        "status": entry["status"],
        "quarter": entry["quarter"],
    }


def lookup_jira(
    key_or_keywords: str,
    *,
    project_key: str | None = None,
    base_url: str | None = None,
    email: str | None = None,
    api_token: str | None = None,
) -> dict[str, Any]:
    del project_key, base_url, email, api_token
    needle = key_or_keywords.strip().upper()
    if needle in JIRA:
        entry = JIRA[needle]
        return {
            "found": True,
            "ref": entry["ref"],
            "snippet": f"{needle}: {entry['summary']} — {entry['status']}",
            "source_type": "jira",
            "status": entry["status"],
        }

    query_tokens = _tokens(key_or_keywords)
    for key, entry in JIRA.items():
        if query_tokens & _tokens(f"{key} {entry['summary']}"):
            return {
                "found": True,
                "ref": entry["ref"],
                "snippet": f"{key}: {entry['summary']} — {entry['status']}",
                "source_type": "jira",
                "status": entry["status"],
            }
    return {"found": False}


def lookup_github(
    key_or_keywords: str,
    *,
    repo: str | None = None,
    token: str | None = None,
    issue_number: int | None = None,
    pull_number: int | None = None,
) -> dict[str, Any]:
    del repo, token
    if pull_number is not None or issue_number is not None:
        number = pull_number if pull_number is not None else issue_number
        for key, entry in GITHUB.items():
            if entry["pr"] == number:
                return {
                    "found": True,
                    "ref": entry["ref"],
                    "snippet": f"PR #{entry['pr']}: {entry['title']} — merged={entry['merged']}",
                    "source_type": "github",
                    "merged": entry["merged"],
                    "key": key,
                }
        return {"found": False}

    query_tokens = _tokens(key_or_keywords)
    for key, entry in GITHUB.items():
        if key in query_tokens or query_tokens & _tokens(entry["title"]):
            return {
                "found": True,
                "ref": entry["ref"],
                "snippet": f"PR #{entry['pr']}: {entry['title']} — merged={entry['merged']}",
                "source_type": "github",
                "merged": entry["merged"],
                "key": key,
            }
    return {"found": False}
