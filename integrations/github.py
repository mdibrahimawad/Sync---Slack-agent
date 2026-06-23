from __future__ import annotations

from typing import Any

import httpx


GITHUB_API_BASE = "https://api.github.com"


def _headers(token: str | None) -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _issue_result(payload: dict[str, Any]) -> dict[str, Any]:
    number = payload.get("number")
    title = payload.get("title") or ""
    ref = payload.get("html_url") or ""
    state = payload.get("state") or ""
    merged = payload.get("merged")
    source_type = "github_pr" if "pull_request" in payload or merged is not None else "github_issue"
    return {
        "found": True,
        "ref": ref,
        "snippet": f"#{number}: {title} — {state}",
        "source_type": source_type,
        "status": state,
        "merged": merged,
    }


def _pull_result(payload: dict[str, Any]) -> dict[str, Any]:
    number = payload.get("number")
    title = payload.get("title") or ""
    ref = payload.get("html_url") or ""
    state = payload.get("state") or ""
    merged = bool(payload.get("merged_at"))
    return {
        "found": True,
        "ref": ref,
        "snippet": f"PR #{number}: {title} — merged={merged}",
        "source_type": "github",
        "status": state,
        "merged": merged,
    }


def lookup_github(
    key_or_keywords: str,
    *,
    repo: str | None = None,
    token: str | None = None,
    issue_number: int | None = None,
    pull_number: int | None = None,
) -> dict[str, Any]:
    if not repo or not token:
        return {"found": False}

    headers = _headers(token)
    with httpx.Client(timeout=10.0, headers=headers) as client:
        if pull_number is not None:
            response = client.get(f"{GITHUB_API_BASE}/repos/{repo}/pulls/{pull_number}")
            if response.status_code == 200:
                return _pull_result(response.json())
            return {"found": False}

        if issue_number is not None:
            response = client.get(f"{GITHUB_API_BASE}/repos/{repo}/issues/{issue_number}")
            if response.status_code == 200:
                return _issue_result(response.json())
            return {"found": False}

        query = key_or_keywords.strip()
        if not query:
            return {"found": False}
        response = client.get(
            f"{GITHUB_API_BASE}/search/issues",
            params={"q": f"repo:{repo} {query} in:title"},
        )
        if response.status_code != 200:
            return {"found": False}
        items = response.json().get("items", [])
        if not items:
            return {"found": False}
        return _issue_result(items[0])
