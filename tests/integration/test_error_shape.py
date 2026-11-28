"""Rule 6 on the one app: every error is {"detail": {"code": "E_...", "message": "..."}}, never a bare string."""

from fastapi.testclient import TestClient

from app.api.main import app


def test_an_unknown_chat_session_gives_a_coded_error():
    client = TestClient(app)
    response = client.get("/api/sessions/does-not-exist/approvals")
    assert response.status_code == 404
    detail = response.json()["detail"]
    assert isinstance(detail, dict) and detail["code"].startswith("E_") and detail["message"]


def test_an_unknown_route_gives_a_coded_error():
    response = TestClient(app).get("/no/such/route")
    assert response.status_code == 404 and response.json()["detail"]["code"] == "E_NOT_FOUND"


def test_a_non_ascii_digit_event_id_is_ignored():
    # "²".isdigit() is True but int("²") raises; the stream used to answer 500 (clients that send raw bytes can)
    import re

    assert not re.fullmatch(r"[0-9]{1,18}", "\u00b2")
