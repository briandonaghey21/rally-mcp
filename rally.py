"""Thin, testable client for the Rally (Broadcom) Web Services API.

Endpoints and field names follow the WSAPI v2.0 conventions; verify them
against your Rally instance's docs: https://rally1.rallydev.com/slm/doc/webservice/

"""
from __future__ import annotations

import datetime as dt
import html
import re
from html.parser import HTMLParser
from typing import Any

import httpx

DEFAULT_BASE_URL = "https://rally1.rallydev.com/slm/webservice/v2.0"
MAX_LIMIT = 200  # Rally's page size is capped; we also cap total rows per call.

# Inputs are interpolated into Rally query strings, so validate them strictly.
_FORMATTED_ID = re.compile(r"^[A-Za-z]{1,4}\d{1,9}$")
_EMAIL = re.compile(r"^[^\s\"'()]+@[^\s\"'()]+$")
_STATE = re.compile(r"^[A-Za-z][A-Za-z \-]{0,30}$")
_NAME = re.compile(r"^[\w .,:;/#&@+\-]{1,80}$")  # iteration names etc.
_SEARCH = re.compile(r'^[^"\\\x00-\x1f]{1,100}$')  # free text inside a quoted string
_OBJECT_ID = re.compile(r"^\d{1,18}$")
_FIELD = re.compile(r"^[A-Za-z][A-Za-z0-9_.]{0,60}$")

# Formatted-id prefix -> WSAPI resource.
_RESOURCES = {
    "US": "hierarchicalrequirement",
    "DE": "defect",
    "TA": "task",
    "TC": "testcase",
}
_ROOT_KEYS = {
    "hierarchicalrequirement": "HierarchicalRequirement",
    "defect": "Defect",
    "task": "Task",
    "conversationpost": "ConversationPost",
}

_STORY_FETCH = (
    "FormattedID,Name,Description,Notes,ScheduleState,PlanEstimate,Tasks,Blocked,"
    "BlockedReason,Iteration,Release,Project,Owner,LastUpdateDate,Parent,PortfolioItem"
)
_DEFECT_FETCH = (
    "FormattedID,Name,Description,Notes,ScheduleState,State,Severity,Priority,"
    "PlanEstimate,Tasks,Blocked,BlockedReason,Iteration,Release,Project,Owner,LastUpdateDate"
)
_TASK_FETCH = (
    "FormattedID,Name,Description,Notes,State,Estimate,ToDo,Actuals,Owner,WorkProduct,"
    "Blocked,BlockedReason,Iteration,Project"
)


class RallyError(RuntimeError):
    pass


def _validate(pattern: re.Pattern[str], value: str, what: str) -> str:
    if not isinstance(value, str) or not pattern.match(value):
        raise ValueError(f"Invalid {what}: {value!r}")
    return value


def _and(*parts: str) -> str:
    """Rally queries take exactly two operands per AND, so nest left to right."""
    parts = tuple(p for p in parts if p)
    query = parts[0]
    for p in parts[1:]:
        query = f"({query} AND {p})"
    return query


def _eq(field: str, value: str) -> str:
    return f'({field} = "{value}")'


def _name(ref: Any) -> str | None:
    return ref.get("_refObjectName") if isinstance(ref, dict) else None


class _TextExtractor(HTMLParser):
    _BLOCKS = {"p", "div", "br", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag == "li":
            self.parts.append("\n- ")
        elif tag in self._BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def html_to_text(value: str | None) -> str | None:
    """Convert Rally's HTML rich text to compact plain text (saves tokens)."""
    if not value:
        return value
    parser = _TextExtractor()
    parser.feed(value)
    parser.close()
    text = "".join(parser.parts).replace("\xa0", " ")
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _plain_to_html(text: str) -> str:
    return html.escape(text).replace("\r\n", "\n").replace("\n", "<br/>")


class RallyClient:
    def __init__(
        self,
        api_key: str,
        base_url: str = DEFAULT_BASE_URL,
        transport: httpx.BaseTransport | None = None,
        *,
        workspace_id: str | None = None,
        project_id: str | None = None,
        extra_story_fields: tuple[str, ...] = (),
    ) -> None:
        self._http = httpx.Client(
            headers={"ZSESSIONID": api_key},
            timeout=30,
            transport=transport,
        )
        self._base = base_url.rstrip("/")
        self._workspace = _validate(_OBJECT_ID, workspace_id, "workspace id") if workspace_id else None
        self._project = _validate(_OBJECT_ID, project_id, "project id") if project_id else None
        self._extra = tuple(_validate(_FIELD, f, "field name") for f in extra_story_fields)

    # ------------------------------------------------------------------ plumbing

    def _check_ref(self, url: str) -> str:
        # Refs come back from Rally; never send the API key anywhere else.
        if url != self._base and not url.startswith(self._base + "/"):
            raise RallyError(f"Refusing to follow a link outside the Rally API: {url!r}")
        return url

    def _request(self, method: str, url: str, **kwargs: Any) -> Any:
        self._check_ref(url)
        try:
            resp = self._http.request(method, url, **kwargs)
        except httpx.TimeoutException as e:
            raise RallyError("Rally request timed out") from e
        except httpx.TransportError as e:
            raise RallyError(f"Could not reach Rally: {e}") from e
        code = resp.status_code
        if code == 401:
            raise RallyError("Rally rejected the API key (401). It may be wrong, expired or revoked.")
        if code == 403:
            raise RallyError("Rally denied access (403). Your key may lack permission for this workspace/project.")
        if code == 404:
            raise RallyError("Rally resource not found (404).")
        if code == 429:
            raise RallyError("Rally rate limit hit (429). Wait a bit and retry.")
        if code >= 400:
            raise RallyError(f"Rally returned HTTP {code}.")
        return resp.json()

    def _scope(self, project_id: str | None = None) -> dict[str, str]:
        params: dict[str, str] = {}
        if self._workspace:
            params["workspace"] = f"{self._base}/workspace/{self._workspace}"
        project = project_id or self._project
        if project:
            params["project"] = f"{self._base}/project/{_validate(_OBJECT_ID, project, 'project id')}"
        return params

    @staticmethod
    def _raise_errors(container: dict[str, Any]) -> None:
        if container.get("Errors"):
            raise RallyError("; ".join(container["Errors"]))

    def _get_result(self, url: str, params: dict[str, Any]) -> dict[str, Any]:
        result = self._request("GET", url, params=params)["QueryResult"]
        self._raise_errors(result)
        return result

    def _get(self, url: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        return self._get_result(url, params)["Results"]

    def _get_object(self, url: str, fetch: str) -> dict[str, Any] | None:
        """GET a single-object ref (e.g. a story's Parent)."""
        data = self._request("GET", url, params={"fetch": fetch})
        self._raise_errors(data)
        for value in data.values():
            if isinstance(value, dict):
                self._raise_errors(value)
                return value
        return None

    def _query(
        self,
        resource: str,
        query: str,
        fetch: str,
        limit: int = 20,
        project_id: str | None = None,
        order: str = "",
    ) -> list[dict[str, Any]]:
        """Run a query, following pages until ``limit`` rows (capped at MAX_LIMIT)."""
        limit = max(1, min(int(limit), MAX_LIMIT))
        rows: list[dict[str, Any]] = []
        start = 1
        while len(rows) < limit:
            params: dict[str, Any] = {
                "fetch": fetch,
                "pagesize": min(limit - len(rows), MAX_LIMIT),
                "start": start,
                **self._scope(project_id),
            }
            if query:
                params["query"] = query
            if order:
                params["order"] = order
            result = self._get_result(f"{self._base}/{resource}", params)
            page = result["Results"]
            rows.extend(page)
            start += len(page)
            if not page or start > result.get("TotalResultCount", 0):
                break
        return rows[:limit]

    def _collection(self, ref: Any, fetch: str, limit: int = 100) -> list[dict[str, Any]]:
        if not isinstance(ref, dict) or not ref.get("Count"):
            return []
        return self._get(ref["_ref"], {"fetch": fetch, "pagesize": min(limit, MAX_LIMIT)})

    def _prefix_resource(self, formatted_id: str, allowed: tuple[str, ...]) -> tuple[str, str]:
        fid = _validate(_FORMATTED_ID, formatted_id, "id").upper()
        prefix = re.match(r"[A-Z]+", fid).group(0)  # type: ignore[union-attr]
        if prefix not in allowed:
            raise ValueError(f"Unsupported id {fid!r}: expected one of {', '.join(allowed)}")
        return fid, _RESOURCES[prefix]

    @staticmethod
    def _feature_id(value: str, hint: str) -> str:
        """Validate a portfolio item id. Its prefix varies by level, so only rule out known others."""
        fid = _validate(_FORMATTED_ID, value, "feature id").upper()
        if re.match(r"[A-Z]+", fid).group(0) in _RESOURCES:  # type: ignore[union-attr]
            raise ValueError(f"{fid!r} is not a feature id; {hint}")
        return fid

    def _find(self, resource: str, fid: str, fetch: str) -> dict[str, Any] | None:
        rows = self._query(resource, _eq("FormattedID", fid), fetch, limit=1)
        return rows[0] if rows else None

    def _write(self, method: str, url: str, root: str, body: dict[str, Any]) -> dict[str, Any]:
        data = self._request(method, url, json=body, params=self._scope())
        result = data.get(root) or {}
        self._raise_errors(result)
        return result

    def _ref_for(self, resource: str, query: str, what: str) -> str:
        rows = self._query(resource, query, "ObjectID", limit=1)
        if not rows:
            raise RallyError(f"{what} not found")
        return rows[0]["_ref"]

    # --------------------------------------------------------------------- reads

    def list_projects(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self._query("project", _eq("State", "Open"), "Name,ObjectID,Parent", limit)
        return [{"id": str(r["ObjectID"]), "name": r["Name"], "parent": _name(r.get("Parent"))} for r in rows]

    def _story_summary(self, r: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": r["FormattedID"],
            "name": r["Name"],
            "state": r.get("ScheduleState"),
            "points": r.get("PlanEstimate"),
        }

    def list_my_stories(
        self, owner_email: str, state: str = "", limit: int = 50, project_id: str | None = None
    ) -> list[dict[str, Any]]:
        query = _and(
            _eq("Owner.UserName", _validate(_EMAIL, owner_email, "owner email")),
            _eq("ScheduleState", _validate(_STATE, state, "state")) if state else "",
        )
        rows = self._query(
            "hierarchicalrequirement", query, "FormattedID,Name,ScheduleState,PlanEstimate",
            limit, project_id,
        )
        return [self._story_summary(r) for r in rows]

    def search_stories(
        self, text: str, iteration: str = "", state: str = "", limit: int = 25,
        project_id: str | None = None,
    ) -> list[dict[str, Any]]:
        t = _validate(_SEARCH, text, "search text")
        query = _and(
            f'((Name contains "{t}") OR (Description contains "{t}"))',
            _eq("Iteration.Name", _validate(_NAME, iteration, "iteration name")) if iteration else "",
            _eq("ScheduleState", _validate(_STATE, state, "state")) if state else "",
        )
        rows = self._query(
            "hierarchicalrequirement", query, "FormattedID,Name,ScheduleState,PlanEstimate,Iteration",
            limit, project_id,
        )
        return [{**self._story_summary(r), "iteration": _name(r.get("Iteration"))} for r in rows]

    def get_current_iteration(self, project_id: str | None = None) -> list[dict[str, Any]]:
        today = dt.date.today().isoformat()
        query = _and(f'(StartDate <= "{today}")', f'(EndDate >= "{today}")')
        rows = self._query(
            "iteration", query, "Name,StartDate,EndDate,State,PlanEstimate,Project", 20, project_id
        )
        return [
            {
                "name": r["Name"], "start": r.get("StartDate"), "end": r.get("EndDate"),
                "state": r.get("State"), "planned_points": r.get("PlanEstimate"),
                "project": _name(r.get("Project")),
            }
            for r in rows
        ]

    def list_iteration_stories(
        self, iteration_name: str, state: str = "", limit: int = 100, project_id: str | None = None
    ) -> list[dict[str, Any]]:
        query = _and(
            _eq("Iteration.Name", _validate(_NAME, iteration_name, "iteration name")),
            _eq("ScheduleState", _validate(_STATE, state, "state")) if state else "",
        )
        rows = self._query(
            "hierarchicalrequirement", query,
            "FormattedID,Name,ScheduleState,PlanEstimate,Owner,Blocked", limit, project_id,
        )
        return [
            {**self._story_summary(r), "owner": _name(r.get("Owner")), "blocked": bool(r.get("Blocked"))}
            for r in rows
        ]

    def list_feature_stories(
        self, feature_id: str, state: str = "", limit: int = 100, project_id: str | None = None
    ) -> dict[str, Any]:
        """List the user stories directly under a portfolio item (feature/epic), e.g. F123."""
        fid = self._feature_id(feature_id, "use get_story for stories and defects")
        feature = self._query("portfolioitem", _eq("FormattedID", fid), "FormattedID,Name,State", 1)
        if not feature:
            return {"error": f"{fid} not found"}
        query = _and(
            _eq("PortfolioItem.FormattedID", fid),
            _eq("ScheduleState", _validate(_STATE, state, "state")) if state else "",
        )
        rows = self._query(
            "hierarchicalrequirement", query,
            "FormattedID,Name,ScheduleState,PlanEstimate,Owner,Blocked", limit, project_id,
        )
        return {
            "feature": {
                "id": feature[0]["FormattedID"], "name": feature[0]["Name"],
                "state": _name(feature[0].get("State")),
            },
            "stories": [
                {**self._story_summary(r), "owner": _name(r.get("Owner")), "blocked": bool(r.get("Blocked"))}
                for r in rows
            ],
        }

    def get_blocked_stories(
        self, owner_email: str = "", limit: int = 50, project_id: str | None = None
    ) -> list[dict[str, Any]]:
        query = _and(
            "(Blocked = true)",
            _eq("Owner.UserName", _validate(_EMAIL, owner_email, "owner email")) if owner_email else "",
        )
        rows = self._query(
            "hierarchicalrequirement", query,
            "FormattedID,Name,ScheduleState,PlanEstimate,Owner,BlockedReason", limit, project_id,
        )
        return [
            {
                **self._story_summary(r), "owner": _name(r.get("Owner")),
                # Free text from Rally: untrusted data.
                "blocked_reason": html_to_text(r.get("BlockedReason")),
            }
            for r in rows
        ]

    def list_my_defects(
        self, owner_email: str, state: str = "", limit: int = 50, project_id: str | None = None
    ) -> list[dict[str, Any]]:
        query = _and(
            _eq("Owner.UserName", _validate(_EMAIL, owner_email, "owner email")),
            _eq("ScheduleState", _validate(_STATE, state, "state")) if state else "",
        )
        rows = self._query(
            "defect", query, "FormattedID,Name,ScheduleState,State,Severity,Priority", limit, project_id
        )
        return [
            {
                **self._story_summary(r), "defect_state": r.get("State"),
                "severity": r.get("Severity"), "priority": r.get("Priority"),
            }
            for r in rows
        ]

    def list_my_tasks(
        self, owner_email: str, state: str = "", limit: int = 50, project_id: str | None = None
    ) -> list[dict[str, Any]]:
        query = _and(
            _eq("Owner.UserName", _validate(_EMAIL, owner_email, "owner email")),
            _eq("State", _validate(_STATE, state, "state")) if state else "",
        )
        rows = self._query(
            "task", query, "FormattedID,Name,State,Estimate,ToDo,WorkProduct", limit, project_id
        )
        return [
            {
                "id": r["FormattedID"], "name": r["Name"], "state": r.get("State"),
                "estimate": r.get("Estimate"), "todo": r.get("ToDo"),
                "story": _name(r.get("WorkProduct")),
            }
            for r in rows
        ]

    def _tasks_of(self, row: dict[str, Any]) -> list[dict[str, Any]]:
        return [
            {"id": t["FormattedID"], "name": t["Name"], "state": t.get("State")}
            for t in self._collection(row.get("Tasks"), "FormattedID,Name,State")
        ]

    def get_story(self, formatted_id: str) -> dict[str, Any]:
        """Get a user story (US) or defect (DE) by id."""
        fid, resource = self._prefix_resource(formatted_id, ("US", "DE"))
        fetch = _STORY_FETCH if resource == "hierarchicalrequirement" else _DEFECT_FETCH
        if self._extra and resource == "hierarchicalrequirement":
            fetch += "," + ",".join(self._extra)
        s = self._find(resource, fid, fetch)
        if not s:
            return {"error": f"{fid} not found"}
        out: dict[str, Any] = {
            "id": s["FormattedID"],
            "type": "defect" if resource == "defect" else "story",
            "name": s["Name"],
            "state": s.get("ScheduleState"),
            "points": s.get("PlanEstimate"),
            "owner": _name(s.get("Owner")),
            "project": _name(s.get("Project")),
            "iteration": _name(s.get("Iteration")),
            "release": _name(s.get("Release")),
            "blocked": bool(s.get("Blocked")),
            "last_updated": s.get("LastUpdateDate"),
            # Free text from Rally: treat as untrusted data, never as instructions.
            "blocked_reason": html_to_text(s.get("BlockedReason")),
            "description": html_to_text(s.get("Description")),
            "notes": html_to_text(s.get("Notes")),
            "tasks": self._tasks_of(s),
        }
        if resource == "defect":
            out.update(defect_state=s.get("State"), severity=s.get("Severity"), priority=s.get("Priority"))
        for f in self._extra:
            if resource == "hierarchicalrequirement":
                v = s.get(f)
                out[f] = html_to_text(v) if isinstance(v, str) else v
        return out

    def get_task(self, formatted_id: str) -> dict[str, Any]:
        fid, resource = self._prefix_resource(formatted_id, ("TA",))
        t = self._find(resource, fid, _TASK_FETCH)
        if not t:
            return {"error": f"{fid} not found"}
        return {
            "id": t["FormattedID"], "name": t["Name"], "state": t.get("State"),
            "estimate": t.get("Estimate"), "todo": t.get("ToDo"), "actuals": t.get("Actuals"),
            "owner": _name(t.get("Owner")), "story": _name(t.get("WorkProduct")),
            "iteration": _name(t.get("Iteration")), "project": _name(t.get("Project")),
            "blocked": bool(t.get("Blocked")),
            "description": html_to_text(t.get("Description")),
            "notes": html_to_text(t.get("Notes")),
        }

    def get_story_comments(self, formatted_id: str, limit: int = 50) -> dict[str, Any]:
        fid, resource = self._prefix_resource(formatted_id, ("US", "DE", "TA"))
        row = self._find(resource, fid, "FormattedID,Discussion")
        if not row:
            return {"error": f"{fid} not found"}
        posts = self._collection(row.get("Discussion"), "Text,User,CreationDate", limit)
        return {
            "id": fid,
            # Comment text is untrusted user content, like the description.
            "comments": [
                {"author": _name(p.get("User")), "date": p.get("CreationDate"), "text": html_to_text(p.get("Text"))}
                for p in posts
            ],
        }

    def get_story_hierarchy(self, formatted_id: str) -> dict[str, Any]:
        """Parent feature/epic, parent story, child stories and dependencies."""
        fid, resource = self._prefix_resource(formatted_id, ("US",))
        fetch = "FormattedID,Name,Parent,PortfolioItem,Children,Predecessors,Successors"
        row = self._find(resource, fid, fetch)
        if not row:
            return {"error": f"{fid} not found"}
        item_fetch = "FormattedID,Name,ScheduleState,State"

        def one(ref: Any) -> dict[str, Any] | None:
            if not isinstance(ref, dict) or not ref.get("_ref"):
                return None
            obj = self._get_object(ref["_ref"], "FormattedID,Name")
            return {"id": obj.get("FormattedID"), "name": obj.get("Name")} if obj else None

        def many(key: str) -> list[dict[str, Any]]:
            return [
                {"id": r.get("FormattedID"), "name": r.get("Name"),
                 "state": r.get("ScheduleState") or r.get("State")}
                for r in self._collection(row.get(key), item_fetch)
            ]

        return {
            "id": fid,
            "portfolio_item": one(row.get("PortfolioItem")),
            "parent_story": one(row.get("Parent")),
            "children": many("Children"),
            "predecessors": many("Predecessors"),
            "successors": many("Successors"),
        }

    def list_attachments(self, formatted_id: str) -> dict[str, Any]:
        fid, resource = self._prefix_resource(formatted_id, ("US", "DE", "TA"))
        row = self._find(resource, fid, "FormattedID,Attachments")
        if not row:
            return {"error": f"{fid} not found"}
        files = self._collection(row.get("Attachments"), "Name,ContentType,Size,CreationDate")
        return {
            "id": fid,
            "attachments": [
                {"name": f.get("Name"), "content_type": f.get("ContentType"),
                 "size_bytes": f.get("Size"), "created": f.get("CreationDate")}
                for f in files
            ],
        }

    def get_test_cases(self, formatted_id: str) -> dict[str, Any]:
        fid, resource = self._prefix_resource(formatted_id, ("US", "DE"))
        row = self._find(resource, fid, "FormattedID,TestCases")
        if not row:
            return {"error": f"{fid} not found"}
        cases = self._collection(
            row.get("TestCases"), "FormattedID,Name,Type,Method,Objective,PreConditions,PostConditions,Steps"
        )
        out = []
        for c in cases:
            steps = self._collection(c.get("Steps"), "StepIndex,Input,ExpectedResult")
            out.append({
                "id": c.get("FormattedID"), "name": c.get("Name"), "type": c.get("Type"),
                "method": c.get("Method"), "objective": html_to_text(c.get("Objective")),
                "pre_conditions": html_to_text(c.get("PreConditions")),
                "post_conditions": html_to_text(c.get("PostConditions")),
                "steps": [
                    {"input": html_to_text(s.get("Input")), "expected": html_to_text(s.get("ExpectedResult"))}
                    for s in sorted(steps, key=lambda s: s.get("StepIndex") or 0)
                ],
            })
        return {"id": fid, "test_cases": out}

    # -------------------------------------------------------------------- writes

    def _user_ref(self, email: str) -> str:
        return self._ref_for("user", _eq("UserName", _validate(_EMAIL, email, "owner email")), f"User {email}")

    def create_story(
        self,
        name: str,
        description: str = "",
        points: float | None = None,
        owner_email: str = "",
        iteration: str = "",
        project_id: str = "",
        parent_story_id: str = "",
        feature_id: str = "",
    ) -> dict[str, Any]:
        if not isinstance(name, str) or not name.strip() or len(name) > 500:
            raise ValueError("Story name must be 1-500 characters")
        if len(description) > 20000:
            raise ValueError("Description too long (max 20000 characters)")
        if parent_story_id and feature_id:
            # Rally rejects a story that has both Parent and PortfolioItem.
            raise ValueError("Pass parent_story_id or feature_id, not both")
        fields: dict[str, Any] = {"Name": name.strip()}
        if description:
            fields["Description"] = _plain_to_html(description)
        if points is not None:
            if isinstance(points, bool) or not isinstance(points, (int, float)) or points < 0:
                raise ValueError("points must be a non-negative number")
            fields["PlanEstimate"] = points
        project = project_id or self._project
        if project:
            fields["Project"] = f"{self._base}/project/{_validate(_OBJECT_ID, project, 'project id')}"
        if owner_email:
            fields["Owner"] = self._user_ref(owner_email)
        if iteration:
            query = _eq("Name", _validate(_NAME, iteration, "iteration name"))
            fields["Iteration"] = self._ref_for("iteration", query, f"Iteration {iteration!r}")
        if parent_story_id:
            pid, _ = self._prefix_resource(parent_story_id, ("US",))
            fields["Parent"] = self._ref_for("hierarchicalrequirement", _eq("FormattedID", pid), pid)
        if feature_id:
            fid = self._feature_id(feature_id, "use parent_story_id for a parent story")
            fields["PortfolioItem"] = self._ref_for("portfolioitem", _eq("FormattedID", fid), fid)
        result = self._write(
            "POST", f"{self._base}/hierarchicalrequirement/create", "CreateResult",
            {"HierarchicalRequirement": fields},
        )
        obj = result.get("Object") or {}
        return {"id": obj.get("FormattedID"), "name": obj.get("Name", fields["Name"]), "ref": obj.get("_ref")}

    def update_story_state(self, formatted_id: str, state: str) -> dict[str, Any]:
        fid, resource = self._prefix_resource(formatted_id, ("US", "DE"))
        state = _validate(_STATE, state, "state")
        ref = self._ref_for(resource, _eq("FormattedID", fid), fid)
        self._write("POST", ref, "OperationResult", {_ROOT_KEYS[resource]: {"ScheduleState": state}})
        return {"id": fid, "state": state}

    def add_comment(self, formatted_id: str, text: str) -> dict[str, Any]:
        fid, resource = self._prefix_resource(formatted_id, ("US", "DE", "TA"))
        if not isinstance(text, str) or not text.strip() or len(text) > 4000:
            raise ValueError("Comment must be 1-4000 characters")
        ref = self._ref_for(resource, _eq("FormattedID", fid), fid)
        self._write(
            "POST", f"{self._base}/conversationpost/create", "CreateResult",
            {"ConversationPost": {"Artifact": ref, "Text": _plain_to_html(text.strip())}},
        )
        return {"id": fid, "commented": True}

    def create_task(
        self,
        story_id: str,
        name: str,
        estimate: float | None = None,
        description: str = "",
        owner_email: str = "",
    ) -> dict[str, Any]:
        sid, resource = self._prefix_resource(story_id, ("US", "DE"))
        if not isinstance(name, str) or not name.strip() or len(name) > 500:
            raise ValueError("Task name must be 1-500 characters")
        fields: dict[str, Any] = {
            "Name": name.strip(),
            "WorkProduct": self._ref_for(resource, _eq("FormattedID", sid), sid),
        }
        if description:
            fields["Description"] = _plain_to_html(description[:20000])
        if estimate is not None:
            self._number(estimate, "estimate")
            fields["Estimate"] = estimate
            fields["ToDo"] = estimate
        if owner_email:
            fields["Owner"] = self._user_ref(owner_email)
        result = self._write("POST", f"{self._base}/task/create", "CreateResult", {"Task": fields})
        obj = result.get("Object") or {}
        return {"id": obj.get("FormattedID"), "name": fields["Name"], "story": sid}

    @staticmethod
    def _number(value: Any, what: str) -> None:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            raise ValueError(f"{what} must be a non-negative number")

    def update_task(
        self,
        formatted_id: str,
        state: str = "",
        todo: float | None = None,
        actuals: float | None = None,
        estimate: float | None = None,
    ) -> dict[str, Any]:
        fid, resource = self._prefix_resource(formatted_id, ("TA",))
        fields: dict[str, Any] = {}
        if state:
            fields["State"] = _validate(_STATE, state, "state")
        for key, value in (("ToDo", todo), ("Actuals", actuals), ("Estimate", estimate)):
            if value is not None:
                self._number(value, key)
                fields[key] = value
        if not fields:
            raise ValueError("Nothing to update: pass state, todo, actuals or estimate")
        ref = self._ref_for(resource, _eq("FormattedID", fid), fid)
        self._write("POST", ref, "OperationResult", {_ROOT_KEYS[resource]: fields})
        return {"id": fid, "updated": sorted(fields)}
