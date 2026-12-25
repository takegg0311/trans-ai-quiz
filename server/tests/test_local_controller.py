"""ローカル版の司会者のスマホ操作のテスト（ペアリング・Cookie・WebSocket・phase の制限）。"""

from __future__ import annotations

import json
from contextlib import contextmanager
from collections.abc import Iterator

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.local_controller import LocalController, router as controller_router
from app.room import Room
from app.ws import ConnectionManager, router as ws_router
from tests.test_ws import HOST_TOKEN, make_question, receive_until

BASE = "http://192.0.2.1:8000"


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


def build_app(clock: Clock, quiz_error: str | None = None) -> FastAPI:
    app = FastAPI()
    app.state.questions = [make_question(0), make_question(1), make_question(2)]
    app.state.quiz_error = quiz_error
    app.state.host_token = HOST_TOKEN
    app.state.room = Room(questions=app.state.questions) if quiz_error is None else None
    app.state.controller = LocalController(clock)
    app.state.connections = ConnectionManager(app.state.controller)
    app.state.controller_base_url = lambda: BASE
    app.include_router(ws_router)
    app.include_router(controller_router)
    return app


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def client(clock: Clock) -> Iterator[TestClient]:
    with TestClient(build_app(clock)) as c:
        yield c


@contextmanager
def host_ws(client: TestClient):
    with client.websocket_connect("/ws") as sock:
        sock.send_json({"type": "host_hello", "host_token": HOST_TOKEN})
        receive_until(sock, "welcome")
        yield sock


def enable(sock) -> None:
    sock.send_json({"type": "controller_toggle", "enabled": True})
    receive_until(sock, "room_state", where=lambda m: m["controller_enabled"] is True)


def pair(client: TestClient) -> TestClient:
    """新しい端末（Cookie の入れ物）としてペアリングし、その client を返す。"""
    pairing = client.post("/api/controller/pairing", headers={"X-Host-Token": HOST_TOKEN})
    assert pairing.status_code == 200
    token = pairing.json()["url"].split("pair=")[1]
    phone = TestClient(client.app)
    response = phone.post("/api/controller/session", json={"token": token})
    assert response.status_code == 200
    return phone


@contextmanager
def phone_ws(phone: TestClient):
    with phone.websocket_connect("/ws?role=controller") as sock:
        receive_until(sock, "welcome")
        yield sock


def test_pairing_requires_host_token_and_enabled(client: TestClient) -> None:
    assert client.post("/api/controller/pairing").status_code == 403
    assert (
        client.post("/api/controller/pairing", headers={"X-Host-Token": "wrong"}).status_code
        == 403
    )
    # OFF の間は 409
    assert (
        client.post("/api/controller/pairing", headers={"X-Host-Token": HOST_TOKEN}).status_code
        == 409
    )
    with host_ws(client) as host:
        enable(host)
        body = client.post(
            "/api/controller/pairing", headers={"X-Host-Token": HOST_TOKEN}
        ).json()
        assert body["url"].startswith(f"{BASE}/controller?pair=")


@pytest.mark.parametrize("phase_setup,allowed", [("idle", True), ("reading", False)])
def test_toggle_on_only_in_resting_phases(client: TestClient, phase_setup: str, allowed: bool) -> None:
    with host_ws(client) as host:
        if phase_setup == "reading":
            host.send_json({"type": "start_question"})
            receive_until(host, "room_state", where=lambda m: m["phase"] == "reading")
        host.send_json({"type": "controller_toggle", "enabled": True})
        if allowed:
            receive_until(host, "room_state", where=lambda m: m["controller_enabled"])
        else:
            assert receive_until(host, "error")["code"] == "invalid_operation"
            assert client.app.state.controller.enabled is False
        # OFF はどの phase でも受け付ける
        host.send_json({"type": "controller_toggle", "enabled": False})
        receive_until(host, "room_state", where=lambda m: m["controller_enabled"] is False)


@pytest.mark.parametrize("phase", ["result", "timeUp"])
def test_toggle_on_allowed_in_result_and_timeup(client: TestClient, phase: str) -> None:
    client.app.state.room.phase = phase
    with host_ws(client) as host:
        enable(host)


def test_controller_ws_without_cookie_closed_4403(client: TestClient) -> None:
    with pytest.raises(WebSocketDisconnect) as info:
        with client.websocket_connect("/ws?role=controller") as sock:
            sock.receive_text()
    assert info.value.code == 4403


def test_pairing_token_single_use_expiry_and_no_secure(client: TestClient, clock: Clock) -> None:
    with host_ws(client) as host:
        enable(host)
        headers = {"X-Host-Token": HOST_TOKEN}
        token = client.post("/api/controller/pairing", headers=headers).json()["url"].split("pair=")[1]
        phone = TestClient(client.app)
        ok = phone.post("/api/controller/session", json={"token": token})
        assert ok.status_code == 200
        cookie = ok.headers["set-cookie"]
        assert "HttpOnly" in cookie and "SameSite=strict" in cookie
        assert "Secure" not in cookie
        # 使用後は拒否
        assert TestClient(client.app).post("/api/controller/session", json={"token": token}).status_code == 403
        # 失効後は拒否
        token2 = client.post("/api/controller/pairing", headers=headers).json()["url"].split("pair=")[1]
        clock.now += 301
        assert TestClient(client.app).post("/api/controller/session", json={"token": token2}).status_code == 403
        # OFF の間は拒否
        token3 = client.post("/api/controller/pairing", headers=headers).json()["url"].split("pair=")[1]
        host.send_json({"type": "controller_toggle", "enabled": False})
        receive_until(host, "room_state", where=lambda m: m["controller_enabled"] is False)
        assert TestClient(client.app).post("/api/controller/session", json={"token": token3}).status_code == 403


def test_second_phone_evicts_first(client: TestClient) -> None:
    with host_ws(client) as host:
        enable(host)
        first = pair(client)
        with phone_ws(first) as psock:
            assert first.get("/api/controller/session").status_code == 200
            second = pair(client)
            with pytest.raises(WebSocketDisconnect) as info:
                receive_until(psock, "never")
            assert info.value.code == 4403
        assert first.get("/api/controller/session").status_code == 403
        assert second.get("/api/controller/session").status_code == 200


def test_states_for_phone_and_host(client: TestClient) -> None:
    with host_ws(client) as host:
        enable(host)
        phone = pair(client)
        with phone_ws(phone) as psock:
            psock.send_json({"type": "start_question"})
            state = receive_until(psock, "room_state", where=lambda m: m["phase"] == "reading")
            assert state["question"]["answers"] == client.app.state.room.question.answers
            host_state = receive_until(host, "room_state", where=lambda m: m["phase"] == "reading")
            assert host_state["question"]["answers"] is None
            assert host_state["controller_enabled"] is True


def test_phase_limits_on_start_and_next(client: TestClient) -> None:
    with host_ws(client) as host:
        enable(host)
        phone = pair(client)
        with phone_ws(phone) as psock:
            for sock in (host, psock):
                room: Room = client.app.state.room
                room.phase = "idle"
                sock.send_json({"type": "start_question"})
                receive_until(sock, "room_state", where=lambda m: m["phase"] == "reading")
                before = (room.round_id, room.question)
                # reading 中の出題・次へは拒否され、状態が変わらない
                sock.send_json({"type": "start_question"})
                assert receive_until(sock, "error")["code"] == "invalid_operation"
                sock.send_json({"type": "next"})
                assert receive_until(sock, "error")["code"] == "invalid_operation"
                assert (room.round_id, room.question) == before
                assert room.phase == "reading"
            # result / timeUp では next が通る
            room.phase = "timeUp"
            psock.send_json({"type": "next"})
            receive_until(psock, "room_state", where=lambda m: m["phase"] == "idle")


def test_phone_judge_continue_and_forbidden(client: TestClient) -> None:
    with host_ws(client) as host:
        enable(host)
        phone = pair(client)
        with phone_ws(phone) as psock:
            host.send_json({"type": "ai_join", "name": "AI"})
            psock.send_json({"type": "start_question"})
            receive_until(psock, "room_state", where=lambda m: m["phase"] == "reading")
            room: Room = client.app.state.room
            round_id = room.round_id
            # ai_buzz / check は forbidden
            psock.send_json({"type": "ai_buzz", "round_id": round_id})
            assert receive_until(psock, "error")["code"] == "forbidden"
            psock.send_json({"type": "check", "round_id": round_id})
            assert receive_until(psock, "error")["code"] == "forbidden"
            # 出題者が AI を押させ、スマホが不正解にして再開する
            host.send_json({"type": "ai_buzz", "round_id": round_id})
            receive_until(psock, "room_state", where=lambda m: m["phase"] == "buzzed")
            psock.send_json({"type": "judge", "round_id": round_id, "correct": False})
            judged = receive_until(host, "judged")
            assert judged["correct"] is False
            receive_until(psock, "room_state", where=lambda m: m["awaiting_resume"])
            psock.send_json({"type": "continue_reading", "round_id": round_id})
            receive_until(psock, "room_state", where=lambda m: m["phase"] in ("reading", "readingEnded") and not m["awaiting_resume"])
            # スマホには judged が届かない（room_state 以外が来ていない）


def test_toggle_from_phone_forbidden(client: TestClient) -> None:
    with host_ws(client) as host:
        enable(host)
        with phone_ws(pair(client)) as psock:
            psock.send_json({"type": "controller_toggle", "enabled": False})
            assert receive_until(psock, "error")["code"] == "forbidden"
            assert client.app.state.controller.enabled is True


def test_off_closes_phone_and_rejects_session(client: TestClient) -> None:
    with host_ws(client) as host:
        enable(host)
        phone = pair(client)
        with phone_ws(phone) as psock:
            host.send_json({"type": "controller_toggle", "enabled": False})
            with pytest.raises(WebSocketDisconnect) as info:
                receive_until(psock, "never")
            assert info.value.code == 4403
        assert phone.get("/api/controller/session").status_code == 403


def test_rebuilt_state_invalidates_cookies(client: TestClient, clock: Clock) -> None:
    with host_ws(client) as host:
        enable(host)
        phone = pair(client)
    # 再起動に当たる: 状態を作り直す。署名鍵が変わり、OFF に戻る
    restarted = build_app(clock)
    with TestClient(restarted) as fresh:
        fresh.cookies.update(phone.cookies)
        assert fresh.get("/api/controller/session").status_code == 401
        assert restarted.state.controller.enabled is False
        with pytest.raises(WebSocketDisconnect) as info:
            with fresh.websocket_connect("/ws?role=controller") as sock:
                sock.receive_text()
        assert info.value.code == 4403


def test_503_without_quiz_data(clock: Clock) -> None:
    with TestClient(build_app(clock, quiz_error="壊れています")) as c:
        assert c.post("/api/controller/pairing", headers={"X-Host-Token": HOST_TOKEN}).status_code == 503
        assert c.post("/api/controller/session", json={"token": "x"}).status_code == 503
        assert c.get("/api/controller/session").status_code == 503


def test_phone_gets_full_ai_answer_while_reading_and_no_judged(client: TestClient) -> None:
    with host_ws(client) as host:
        enable(host)
        with phone_ws(pair(client)) as psock:
            host.send_json({"type": "ai_join", "name": "AI"})
            psock.send_json({"type": "start_question"})
            receive_until(psock, "room_state", where=lambda m: m["phase"] == "reading")
            room: Room = client.app.state.room
            host.send_json({"type": "ai_buzz", "round_id": room.round_id})
            receive_until(psock, "room_state", where=lambda m: m["phase"] == "buzzed")
            host.send_json({"type": "ai_answer", "round_id": room.round_id, "answer": "回答", "reason": "理由",
                            "models": [], "read_text": "問"})
            state = receive_until(psock, "room_state", where=lambda m: m["ai_answer"] is not None)
            assert state["phase"] == "buzzed"
            assert state["ai_answer"]["answer"] == "回答"
            host_state = receive_until(host, "room_state", where=lambda m: m["ai_answer"] is not None)
            assert host_state["ai_answer"].get("models") in (None, [])
            psock.send_json({"type": "judge", "round_id": room.round_id, "correct": True})
            receive_until(host, "judged")
            # スマホには judged を送らない
            seen = []
            psock.send_json({"type": "next"})
            for _ in range(10):
                message = json.loads(psock.receive_text())
                seen.append(message["type"])
                if message["type"] == "room_state" and message["phase"] == "idle":
                    break
            assert "judged" not in seen
