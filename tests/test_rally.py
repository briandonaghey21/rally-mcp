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


def test_http_errors_raise():
    with pytest.raises(httpx.HTTPStatusError):
        make_client(lambda r: httpx.Response(401)).get_story("US1")
