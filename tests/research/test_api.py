import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver

from app.agents.research import events
from app.agents.research.export import validate_report_json
from app.agents.research.runner import ResearchRunner
from app.api.main import app
from app.api.research import get_runner
from tests.research.world import World

TOPIC = "Electric scooters in Testland"


@pytest.fixture
def setup(config):
    previous = events.get_sink()
    cfg = config.with_overrides(verify_enabled=False)
    world = World()
    runner = ResearchRunner(cfg, graph=world.graph(cfg, MemorySaver()), db_path=cfg.runs_db)
    app.dependency_overrides[get_runner] = lambda: runner
    yield TestClient(app, raise_server_exceptions=False), runner, world
    app.dependency_overrides.clear()
    events.set_sink(previous)


def started(client, runner) -> str:
    response = client.post("/api/research", json={"topic": TOPIC})
    assert response.status_code == 202
    run_id = response.json()["run_id"]
    runner.wait(run_id)
    return run_id


def completed(client, runner) -> str:
    run_id = started(client, runner)
    assert client.post(f"/api/research/{run_id}/outline", json={"action": "approve"}).status_code == 202
    runner.wait(run_id)
    return run_id


def assert_friendly(response, status: int, code: str):
    assert response.status_code == status, response.text
    detail = response.json()["detail"]
    assert detail["code"] == code and detail["message"]
    for leak in ("Traceback", "Error:", "Exception", "ValidationError", "KeyError"):
        assert leak not in response.text


def test_the_happy_path_from_topic_to_report(setup):
    client, runner, _ = setup

    run_id = started(client, runner)
    status = client.get(f"/api/research/{run_id}").json()
    assert status["status"] == "awaiting_outline" and status["pending"]["type"] == "outline_review"
    assert client.post(f"/api/research/{run_id}/outline", json={"action": "approve", "x": 1}).status_code == 202
    runner.wait(run_id)

    report = client.get(f"/api/research/{run_id}/report")
    assert report.status_code == 200 and validate_report_json(report.json()) == []
    assert client.get(f"/api/research/{run_id}").json()["report_version"] == 1
    assert client.get(f"/api/research/{run_id}/report/versions").json() == []
    assert [r["run_id"] for r in client.get("/api/research").json()] == [run_id]


def test_change_requests_and_confirmation(setup):
    client, runner, world = setup
    run_id = completed(client, runner)
    world.change_actions = [{"type": "shorten_section", "section_id": "s1", "title": "", "instructions": "",
                             "position": None, "message": ""}]  # fmt: skip

    assert client.post(f"/api/research/{run_id}/changes", json={"text": "Shorten section 1"}).status_code == 202
    runner.wait(run_id)
    pending = client.get(f"/api/research/{run_id}").json()
    assert pending["status"] == "awaiting_change_confirmation" and pending["pending"]["type"] == "change_plan"
    assert client.post(f"/api/research/{run_id}/changes/confirm", json={"confirm": True}).status_code == 202
    runner.wait(run_id)

    versions = client.get(f"/api/research/{run_id}/report/versions").json()
    assert versions[0]["affected_section_ids"] == ["s1"] and versions[0]["version"] == 2


def test_sse_replays_stored_events_and_closes_after_done(setup):
    client, runner, _ = setup
    run_id = completed(client, runner)

    with client.stream("GET", f"/api/research/{run_id}/events") as response:
        body = "".join(response.iter_text())

    assert response.headers["content-type"].startswith("text/event-stream")
    assert body.startswith("id: 1\nevent: run_started\ndata: ")
    assert body.rstrip().split("\n")[-2] == "event: done"


def test_last_event_id_replays_only_newer_events(setup):
    client, runner, _ = setup
    run_id = completed(client, runner)

    with client.stream("GET", f"/api/research/{run_id}/events", headers={"Last-Event-ID": "4"}) as response:
        body = "".join(response.iter_text())

    ids = [int(line[4:]) for line in body.splitlines() if line.startswith("id: ")]
    assert ids and ids[0] == 5 and ids == sorted(ids)


def test_a_double_post_with_one_idempotency_key_makes_one_run(setup):
    client, runner, _ = setup
    headers = {"Idempotency-Key": "double-click-7"}

    first = client.post("/api/research", json={"topic": TOPIC}, headers=headers).json()
    second = client.post("/api/research", json={"topic": TOPIC}, headers=headers).json()

    assert first["run_id"] == second["run_id"] and len(client.get("/api/research").json()) == 1
    runner.wait(first["run_id"])


@pytest.mark.parametrize("body", [{"topic": "ab"}, {"topic": "x" * 301}, {"topic": "   "}, {}, {"topic": 5}])
def test_an_invalid_topic_is_a_friendly_422(setup, body):
    client, _, _ = setup

    assert_friendly(client.post("/api/research", json=body), 422, "E_TOPIC_INVALID")


def test_error_codes(setup):
    client, runner, _ = setup
    assert_friendly(client.get("/api/research/nope"), 404, "E_RUN_NOT_FOUND")
    run_id = started(client, runner)

    assert_friendly(client.get(f"/api/research/{run_id}/report"), 409, "E_RUN_NOT_AWAITING")
    assert_friendly(client.post(f"/api/research/{run_id}/changes", json={"text": "x"}), 409, "E_RUN_NOT_AWAITING")
    assert_friendly(client.post(f"/api/research/{run_id}/outline", json={"action": "publish"}), 422,
                    "E_OUTLINE_INVALID")  # fmt: skip
    assert_friendly(client.post(f"/api/research/{run_id}/changes", json={"text": "y" * 1001}), 422,
                    "E_CHANGE_UNCLEAR")  # fmt: skip
    assert_friendly(client.post(f"/api/research/{run_id}/resume"), 409, "E_RUN_NOT_AWAITING")
    assert client.post(f"/api/research/{run_id}/cancel").json()["status"] == "cancelled"
    assert_friendly(client.post(f"/api/research/{run_id}/cancel"), 409, "E_RUN_NOT_AWAITING")


def test_an_unexpected_error_is_a_friendly_500_with_a_ref(setup):
    client, runner, _ = setup

    def boom(run_id):
        raise RuntimeError("Traceback: internal secret")

    runner.status = boom
    response = client.get("/api/research/anything")

    assert_friendly(response, 500, "E_INTERNAL")
    assert response.json()["detail"]["ref"] and "secret" not in response.text


def test_the_api_key_is_enforced_when_set(setup, monkeypatch):
    client, _, _ = setup
    monkeypatch.setenv("API_KEY", "k-123")

    assert_friendly(client.get("/api/research"), 401, "E_UNAUTHORIZED")
    assert_friendly(client.get("/api/research", headers={"X-API-Key": "wrong"}), 401, "E_UNAUTHORIZED")
    assert client.get("/api/research", headers={"X-API-Key": "k-123"}).status_code == 200


def test_the_routes_are_listed_in_the_docs(setup):
    client, _, _ = setup

    paths = client.get("/openapi.json").json()["paths"]

    for path in ("/api/research", "/api/research/{run_id}", "/api/research/{run_id}/events",
                 "/api/research/{run_id}/outline", "/api/research/{run_id}/changes",
                 "/api/research/{run_id}/changes/confirm", "/api/research/{run_id}/clarify",
                 "/api/research/{run_id}/cancel", "/api/research/{run_id}/resume", "/api/research/{run_id}/report",
                 "/api/research/{run_id}/report/versions", "/api/research/{run_id}/kb"):  # fmt: skip
        assert path in paths
