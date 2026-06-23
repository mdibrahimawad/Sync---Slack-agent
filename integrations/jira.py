from __future__ import annotations

from typing import Any

import httpx


def _issue_result(payload: dict[str, Any], base_url: str) -> dict[str, Any]:
    key = payload.get("key") or ""
    fields = payload.get("fields") or {}
    status = fields.get("status") or {}
    status_name = status.get("name") if isinstance(status, dict) else ""
    summary = fields.get("summary") or ""
    return {
        "found": True,
        "ref": f"{base_url.rstrip('/')}/browse/{key}",
        "snippet": f"{key}: {summary} — {status_name}",
        "source_type": "jira",
        "status": status_name,
    }


def lookup_jira(
    key_or_keywords: str,
    *,
    project_key: str | None = None,
    base_url: str | None = None,
    email: str | None = None,
    api_token: str | None = None,
) -> dict[str, Any]:
    if not base_url or not email or not api_token:
        return {"found": False}

    clean_base = base_url.rstrip("/")
    auth = (email, api_token)
    with httpx.Client(timeout=10.0, auth=auth) as client:
        key = key_or_keywords.strip().upper()
        if project_key and key.startswith(f"{project_key.upper()}-"):
            response = client.get(f"{clean_base}/rest/api/3/issue/{key}")
            if response.status_code == 200:
                return _issue_result(response.json(), clean_base)
            return {"found": False}

        query = key_or_keywords.strip()
        if not query or not project_key:
            return {"found": False}
        response = client.get(
            f"{clean_base}/rest/api/3/search",
            params={"jql": f'project = "{project_key}" AND text ~ "{query}"'},
        )
        if response.status_code != 200:
            return {"found": False}
        issues = response.json().get("issues", [])
        if not issues:
            return {"found": False}
        return _issue_result(issues[0], clean_base)
