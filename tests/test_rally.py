import httpx
import pytest

from rally import RallyClient, RallyError


def make_client(handler):
    return RallyClient("test-key", "https://rally.test/v2.0", httpx.MockTransport(handler))


def result(rows, errors=None):
    return httpx.Response(200, json={"QueryResult": {"Results": rows, "Errors": errors or []}})


def test_list_my_stories_maps_fields_and_sends_key():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["key"] = req.headers["ZSESSIONID"]
        seen["query"] = req.url.params["query"]
        return result([{"FormattedID": "US1", "Name": "A", "ScheduleState": "Defined", "PlanEstimate": 3}])

    stories = make_client(handler).list_my_stories("me@co.com", "In-Progress")
    assert stories == [{"id": "US1", "name": "A", "state": "Defined", "points": 3}]
    assert seen["key"] == "test-key"
    assert 'Owner.UserName = "me@co.com"' in seen["query"]
    assert 'ScheduleState = "In-Progress"' in seen["query"]


@pytest.mark.parametrize("bad", ['x" OR (Name != "', "a b@c.com", "(x)@c.com"])
def test_rejects_unsafe_owner(bad):
    with pytest.raises(ValueError):
        make_client(lambda r: result([])).list_my_stories(bad)


@pytest.mark.parametrize("bad", ['US1" OR (x', "1234", "US12 34", ""])
def test_rejects_unsafe_story_id(bad):
    with pytest.raises(ValueError):
        make_client(lambda r: result([])).get_story(bad)


def test_get_story_fetches_tasks():
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/hierarchicalrequirement"):
            return result([{
                "FormattedID": "US1234", "Name": "Story", "Description": "<p>d</p>",
                "Notes": "n", "ScheduleState": "In-Progress", "PlanEstimate": 5,
                "Tasks": {"Count": 1, "_ref": "https://rally.test/v2.0/task/list"},
            }])
        return result([{"FormattedID": "TA1", "Name": "Do it", "State": "Defined"}])

    story = make_client(handler).get_story("US1234")
    assert story["id"] == "US1234"
    assert story["tasks"] == [{"id": "TA1", "name": "Do it", "state": "Defined"}]


def test_get_story_not_found():
    assert "not found" in make_client(lambda r: result([])).get_story("US9")["error"]


def test_rally_errors_raise():
    with pytest.raises(RallyError, match="bad query"):
        make_client(lambda r: result([], ["bad query"])).get_story("US1")


def test_http_errors_raise_friendly_messages():
    with pytest.raises(RallyError, match="API key"):
        make_client(lambda r: httpx.Response(401)).get_story("US1")
    with pytest.raises(RallyError, match="rate limit"):
        make_client(lambda r: httpx.Response(429)).get_story("US1")


# ---------------------------------------------------------------- new features

BASE = "https://rally.test/v2.0"


def make_writer(handler):
    return RallyClient("k", BASE, httpx.MockTransport(handler))


def test_pagination_follows_pages_and_respects_limit():
    starts = []

    def handler(req):
        start = int(req.url.params["start"])
        starts.append(start)
        rows = [{"FormattedID": f"US{i}", "Name": "n"} for i in range(start, start + int(req.url.params["pagesize"]))]
        return httpx.Response(200, json={"QueryResult": {"Results": rows, "Errors": [], "TotalResultCount": 500}})

    stories = make_client(handler).list_my_stories("a@b.com", limit=250)
    assert len(stories) == 200  # capped at MAX_LIMIT
    assert starts == [1]


def test_pagination_stops_at_total():
    calls = []

    def handler(req):
        calls.append(req.url.params["start"])
        start = int(req.url.params["start"])
        rows = [{"FormattedID": "US1", "Name": "a"}, {"FormattedID": "US2", "Name": "b"}][start - 1:]
        return httpx.Response(200, json={"QueryResult": {"Results": rows, "Errors": [], "TotalResultCount": 2}})

    assert len(make_client(handler).list_my_stories("a@b.com")) == 2
    assert calls == ["1"]


def test_get_story_supports_defects_and_strips_html():
    seen = {}

    def handler(req):
        seen["path"] = req.url.path
        return result([{
            "FormattedID": "DE5", "Name": "Crash", "Description": "<p>Hello&nbsp;<b>world</b></p><ul><li>a</li><li>b</li></ul>",
            "ScheduleState": "Defined", "State": "Open", "Severity": "Major", "Priority": "High",
            "Owner": {"_refObjectName": "Me"}, "Blocked": True, "BlockedReason": "<p>waiting</p>",
        }])

    d = make_client(handler).get_story("DE5")
    assert seen["path"].endswith("/defect")
    assert d["type"] == "defect" and d["severity"] == "Major" and d["owner"] == "Me"
    assert d["description"] == "Hello world\n\n- a\n- b"
    assert d["blocked"] is True and d["blocked_reason"] == "waiting"


def test_get_story_rejects_task_prefix():
    with pytest.raises(ValueError):
        make_client(lambda r: result([])).get_story("TA1")


def test_refuses_to_follow_foreign_refs():
    def handler(req):
        return result([{
            "FormattedID": "US1", "Name": "n",
            "Tasks": {"Count": 1, "_ref": "https://evil.example/tasks"},
        }])

    with pytest.raises(RallyError, match="outside"):
        make_client(handler).get_story("US1")


def test_search_builds_nested_query_and_rejects_quotes():
    seen = {}

    def handler(req):
        seen["q"] = req.url.params["query"]
        return result([])

    make_client(handler).search_stories("login", iteration="Sprint 5", state="Defined")
    assert seen["q"] == (
        '((((Name contains "login") OR (Description contains "login")) AND (Iteration.Name = "Sprint 5"))'
        ' AND (ScheduleState = "Defined"))'
    )
    for bad in ['a" OR (x', "a\\b", ""]:
        with pytest.raises(ValueError):
            make_client(handler).search_stories(bad)
    with pytest.raises(ValueError):
        make_client(handler).list_iteration_stories('S" OR (1')


def test_scope_params_sent():
    seen = {}

    def handler(req):
        seen.update(req.url.params)
        return result([])

    c = RallyClient("k", BASE, httpx.MockTransport(handler), workspace_id="11", project_id="22")
    c.list_my_stories("a@b.com")
    assert seen["workspace"] == f"{BASE}/workspace/11" and seen["project"] == f"{BASE}/project/22"
    c.list_my_stories("a@b.com", project_id="33")
    assert seen["project"] == f"{BASE}/project/33"
    with pytest.raises(ValueError):
        c.list_my_stories("a@b.com", project_id="1/../2")


def test_comments_hierarchy_attachments_testcases():
    def handler(req):
        path = req.url.path
        if path.endswith("/hierarchicalrequirement"):
            return result([{
                "FormattedID": "US1",
                "Discussion": {"Count": 1, "_ref": f"{BASE}/disc"},
                "Attachments": {"Count": 1, "_ref": f"{BASE}/att"},
                "TestCases": {"Count": 1, "_ref": f"{BASE}/tc"},
                "Parent": {"_ref": f"{BASE}/hierarchicalrequirement/9"},
                "PortfolioItem": None,
                "Children": {"Count": 1, "_ref": f"{BASE}/kids"},
                "Predecessors": {"Count": 0, "_ref": f"{BASE}/pred"},
            }])
        if path.endswith("/disc"):
            return result([{"Text": "<p>hi</p>", "User": {"_refObjectName": "Bo"}, "CreationDate": "d"}])
        if path.endswith("/att"):
            return result([{"Name": "a.png", "ContentType": "image/png", "Size": 5}])
        if path.endswith("/tc"):
            return result([{"FormattedID": "TC1", "Name": "t", "Objective": "<p>o</p>",
                            "Steps": {"Count": 1, "_ref": f"{BASE}/steps"}}])
        if path.endswith("/steps"):
            return result([{"StepIndex": 0, "Input": "click", "ExpectedResult": "works"}])
        if path.endswith("/kids"):
            return result([{"FormattedID": "US2", "Name": "kid", "ScheduleState": "Defined"}])
        if path.endswith("/hierarchicalrequirement/9"):
            return httpx.Response(200, json={"HierarchicalRequirement": {"FormattedID": "US9", "Name": "Par"}})
        raise AssertionError(path)

    c = make_client(handler)
    assert c.get_story_comments("US1")["comments"] == [{"author": "Bo", "date": "d", "text": "hi"}]
    assert c.list_attachments("US1")["attachments"][0]["name"] == "a.png"
    tc = c.get_test_cases("US1")["test_cases"][0]
    assert tc["objective"] == "o" and tc["steps"] == [{"input": "click", "expected": "works"}]
    h = c.get_story_hierarchy("US1")
    assert h["parent_story"] == {"id": "US9", "name": "Par"} and h["portfolio_item"] is None
    assert h["children"][0]["id"] == "US2" and h["predecessors"] == []


def test_current_iteration_and_blocked_and_tasks_and_defects():
    queries = []

    def handler(req):
        queries.append((req.url.path, req.url.params.get("query")))
        p = req.url.path
        if p.endswith("/iteration"):
            return result([{"Name": "S1", "StartDate": "a", "EndDate": "b", "Project": {"_refObjectName": "P"}}])
        if p.endswith("/task"):
            return result([{"FormattedID": "TA1", "Name": "t", "State": "Defined", "WorkProduct": {"_refObjectName": "S"}}])
        return result([{"FormattedID": "US1", "Name": "n", "BlockedReason": "<p>x</p>", "Owner": None}])

    c = make_client(handler)
    assert c.get_current_iteration()[0]["name"] == "S1"
    assert "StartDate <=" in queries[0][1] and "EndDate >=" in queries[0][1]
    assert c.get_blocked_stories()[0]["blocked_reason"] == "x"
    assert queries[1][1] == "(Blocked = true)"
    assert c.list_my_tasks("a@b.com")[0]["story"] == "S"
    assert c.list_my_defects("a@b.com")[0]["id"] == "US1"
    assert c.get_task("TA1")["id"] == "TA1"


def test_create_story_resolves_refs_and_posts():
    posted = {}

    def handler(req):
        p = req.url.path
        if req.method == "POST" and p.endswith("/hierarchicalrequirement/create"):
            posted.update(req.read() and __import__("json").loads(req.read()))
            return httpx.Response(200, json={"CreateResult": {"Errors": [], "Object": {
                "FormattedID": "US77", "Name": "New", "_ref": f"{BASE}/hierarchicalrequirement/77"}}})
        if p.endswith("/user"):
            return result([{"ObjectID": 1, "_ref": f"{BASE}/user/1"}])
        if p.endswith("/iteration"):
            return result([{"ObjectID": 2, "_ref": f"{BASE}/iteration/2"}])
        if p.endswith("/hierarchicalrequirement"):
            return result([{"ObjectID": 3, "_ref": f"{BASE}/hierarchicalrequirement/3"}])
        raise AssertionError(p)

    out = make_writer(handler).create_story(
        "New <thing>", "line1\nline2 & more", 3, "a@b.com", "Sprint 1", "55", "US100"
    )
    assert out["id"] == "US77"
    f = posted["HierarchicalRequirement"]
    assert f["Name"] == "New <thing>" and f["PlanEstimate"] == 3
    assert f["Description"] == "line1<br/>line2 &amp; more"
    assert f["Owner"].endswith("/user/1") and f["Iteration"].endswith("/iteration/2")
    assert f["Parent"].endswith("/hierarchicalrequirement/3") and f["Project"] == f"{BASE}/project/55"


def test_create_story_validation_and_rally_errors():
    c = make_writer(lambda r: httpx.Response(200, json={"CreateResult": {"Errors": ["Name required"]}}))
    with pytest.raises(ValueError):
        c.create_story("  ")
    with pytest.raises(ValueError):
        c.create_story("ok", points=-1)
    with pytest.raises(ValueError):
        c.create_story("ok", project_id="x")
    with pytest.raises(RallyError, match="Name required"):
        c.create_story("ok")


def test_create_story_under_feature():
    queries, posted = [], []

    def handler(req):
        if req.method == "POST":
            posted.append(__import__("json").loads(req.read())["HierarchicalRequirement"])
            return httpx.Response(200, json={"CreateResult": {"Errors": [], "Object": {"FormattedID": "US8"}}})
        queries.append((req.url.path, req.url.params["query"]))
        return result([{"ObjectID": 4, "_ref": f"{BASE}/portfolioitem/feature/4"}])

    assert make_writer(handler).create_story("New", feature_id="f123")["id"] == "US8"
    assert queries == [("/v2.0/portfolioitem", '(FormattedID = "F123")')]
    assert posted == [{"Name": "New", "PortfolioItem": f"{BASE}/portfolioitem/feature/4"}]


def test_create_story_rejects_bad_parents_without_posting():
    requests = []

    def handler(req):
        requests.append(req.method)
        return result([])

    c = make_writer(handler)
    with pytest.raises(ValueError, match="not both"):
        c.create_story("New", parent_story_id="US1", feature_id="F1")
    for bad in ("US1", "DE2", 'F1" OR (x', "123"):
        with pytest.raises(ValueError):
            c.create_story("New", feature_id=bad)
    assert requests == []
    with pytest.raises(RallyError, match="F9 not found"):
        c.create_story("New", feature_id="F9")
    assert requests == ["GET"]


def test_update_state_comment_link_and_tasks():
    calls = []

    def handler(req):
        p = req.url.path
        if req.method == "POST":
            calls.append((p, __import__("json").loads(req.read())))
            return httpx.Response(200, json={"OperationResult": {"Errors": []}, "CreateResult": {"Errors": [], "Object": {"FormattedID": "TA5"}}})
        return result([{"ObjectID": 1, "_ref": f"{BASE}/thing/1"}])

    c = make_writer(handler)
    assert c.update_story_state("DE1", "In-Progress") == {"id": "DE1", "state": "In-Progress"}
    assert calls[-1] == ("/v2.0/thing/1", {"Defect": {"ScheduleState": "In-Progress"}})
    c.add_comment("US1", "a <b>\nc")
    assert calls[-1][1]["ConversationPost"]["Text"] == "a &lt;b&gt;<br/>c"
    assert c.create_task("US1", "Do", 2)["id"] == "TA5"
    assert calls[-1][1]["Task"]["Estimate"] == 2 and calls[-1][1]["Task"]["ToDo"] == 2
    c.update_task("TA5", state="Completed", todo=0, actuals=3)
    assert calls[-1][1] == {"Task": {"State": "Completed", "ToDo": 0, "Actuals": 3}}
    for bad in (
        lambda: c.update_task("TA5"),
        lambda: c.update_task("US5", state="Defined"),
        lambda: c.update_story_state("US1", 'x" OR'),
        lambda: c.add_comment("US1", ""),
    ):
        with pytest.raises(ValueError):
            bad()


def test_html_to_text():
    from rally import html_to_text

    assert html_to_text(None) is None
    assert html_to_text("<div>a<br>b</div><div>c</div>") == "a\nb\n\nc"
    assert html_to_text("x &amp; y") == "x & y"


def test_list_feature_stories():
    queries = []

    def handler(req):
        queries.append((req.url.path, req.url.params["query"]))
        if req.url.path.endswith("/portfolioitem"):
            return result([{"FormattedID": "F9", "Name": "Big", "State": {"_refObjectName": "Building"}}])
        return result([{"FormattedID": "US1", "Name": "a", "ScheduleState": "Defined", "PlanEstimate": 2,
                        "Owner": {"_refObjectName": "Me"}, "Blocked": False}])

    out = make_client(handler).list_feature_stories("f9", state="Defined")
    assert out["feature"] == {"id": "F9", "name": "Big", "state": "Building"}
    assert out["stories"] == [{"id": "US1", "name": "a", "state": "Defined", "points": 2, "owner": "Me", "blocked": False}]
    assert queries[1][1] == '((PortfolioItem.FormattedID = "F9") AND (ScheduleState = "Defined"))'


def test_list_feature_stories_errors():
    c = make_client(lambda r: result([]))
    assert "not found" in c.list_feature_stories("F1")["error"]
    for bad in ("US1", "DE2", 'F1" OR (x', "123"):
        with pytest.raises(ValueError):
            c.list_feature_stories(bad)
