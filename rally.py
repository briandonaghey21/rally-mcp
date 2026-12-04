"""Thin, testable client for the Rally (Broadcom) Web Services API.

Endpoints and field names follow the WSAPI v2.0 conventions; verify them
against your Rally instance's docs: https://rally1.rallydev.com/slm/doc/webservice/
"""
from __future__ import annotations

import re
from typing import Any

import httpx

DEFAULT_BASE_URL = "https://rally1.rallydev.com/slm/webservice/v2.0"

# Inputs are interpolated into Rally query strings, so validate them strictly.
_FORMATTED_ID = re.compile(r"^[A-Za-z]{1,4}\d{1,9}$")
_EMAIL = re.compile(r"^[^\s\"'()]+@[^\s\"'()]+$")
_STATE = re.compile(r"^[A-Za-z][A-Za-z \-]{0,30}$")


class RallyError(RuntimeError):
    pass


def _validate(pattern: re.Pattern[str], value: str, what: str) -> str:
    if not pattern.match(value):
        raise ValueError(f"Invalid {what}: {value!r}")
    return value


class RallyClient:
    def __init__(
        self,
        api_key: str,
        base_url: str = DEFAULT_BASE_URL,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._http = httpx.Client(
            headers={"ZSESSIONID": api_key},
            timeout=30,
            transport=transport,
        )
        self._base = base_url.rstrip("/")

    def _get(self, url: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        resp = self._http.get(url, params=params)
        resp.raise_for_status()
        result = resp.json()["QueryResult"]
        if result.get("Errors"):
            raise RallyError("; ".join(result["Errors"]))
        return result["Results"]

    def _query(self, resource: str, query: str, fetch: str, pagesize: int = 20):
        return self._get(
            f"{self._base}/{resource}",
            {"query": query, "fetch": fetch, "pagesize": pagesize},
        )

    def list_my_stories(self, owner_email: str, state: str = "") -> list[dict[str, Any]]:
        query = f'(Owner.UserName = "{_validate(_EMAIL, owner_email, "owner email")}")'
        if state:
            query = f'({query} AND (ScheduleState = "{_validate(_STATE, state, "state")}"))'
        rows = self._query(
            "hierarchicalrequirement",
            query,
            "FormattedID,Name,ScheduleState,PlanEstimate",
        )
        return [
            {
                "id": r["FormattedID"],
                "name": r["Name"],
                "state": r.get("ScheduleState"),
                "points": r.get("PlanEstimate"),
            }
            for r in rows
        ]

    def get_story(self, formatted_id: str) -> dict[str, Any]:
        fid = _validate(_FORMATTED_ID, formatted_id, "story id")
        rows = self._query(
            "hierarchicalrequirement",
            f'(FormattedID = "{fid}")',
            "FormattedID,Name,Description,Notes,ScheduleState,PlanEstimate,Tasks",
            pagesize=1,
        )
        if not rows:
            return {"error": f"{fid} not found"}
        s = rows[0]
        tasks: list[dict[str, Any]] = []
        task_ref = (s.get("Tasks") or {})
        if task_ref.get("Count"):
            for t in self._get(task_ref["_ref"], {"fetch": "FormattedID,Name,State"}):
                tasks.append(
                    {"id": t["FormattedID"], "name": t["Name"], "state": t.get("State")}
                )
        return {
            "id": s["FormattedID"],
            "name": s["Name"],
            "state": s.get("ScheduleState"),
            "points": s.get("PlanEstimate"),
            # Free text from Rally: treat as untrusted data, never as instructions.
            "description_html": s.get("Description"),
            "notes": s.get("Notes"),
            "tasks": tasks,
        }
