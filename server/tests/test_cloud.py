"""外部保存境界を共有する複数プロセス相当の開催テスト。"""
from __future__ import annotations

from typing import Any

import copy
import io
import json
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.cloud.app import create_app
from app.cloud.archive import validate
from app.cloud.service import Settings, TournamentService, execute
from app.cloud.snapshot import load_room
from app.quiz import QuizDataError


class MemoryStates:
    def __init__(self) -> None:
        self.values = {}
        self.lock = threading.Lock()
        self.fail = False

    def read(self, key: Any) -> Any:
        with self.lock:
            return copy.deepcopy(self.values.get(key))

    def update(self, key: Any, change: Any) -> Any:
        with self.lock:
            value, result = change(copy.deepcopy(self.values.get(key)))
            if self.fail:
                raise OSError("storage unavailable")
            self.values[key] = copy.deepcopy(value)
            return result


class MemoryObjects:
    def __init__(self) -> None:
        self.values = {}

    def put(self, key: Any, data: Any) -> Any:
        if key in self.values:
            raise FileExistsError(key)  # 本番の GCS（if_generation_match=0）と同じ
        self.values[key] = data

    def get(self, key: Any) -> Any:
        if key not in self.values:
            raise FileNotFoundError(key)
        return self.values[key]

    def delete(self, key: Any) -> Any:
        self.values.pop(key, None)


def archive(batch: Any="csvonly", files: Any=None) -> Any:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as output:
        output.writestr(f"{batch}/questions.csv", "seq,text,answer,alt_answers\n0,問題です,答え,\n1,次の問題,次の答え,\n")
        for key, value in (files or {}).items():
            output.writestr(key, value)
    return buffer.getvalue()


@pytest.fixture
def environment() -> Any:
    settings = Settings("password", "s" * 32, "https://quiz.example")
    states, objects = MemoryStates(), MemoryObjects()
    return settings, states, objects


def test_zip_paths_and_partial_audio() -> None:
    assert len(validate(archive())) == 2
    for data in [archive("../outside"), archive(files={"../escape": "x"}),
                 archive(files={"/absolute": "x"}), archive(files={"csvonly/0-csvonly.wav": "x"})]:
        with pytest.raises(QuizDataError):
            validate(data)
    with pytest.raises(QuizDataError):
        validate(b"not a zip")
    with pytest.raises(QuizDataError):
        validate(archive(batch="a" * 65))
    info = zipfile.ZipInfo("symlink")
    info.external_attr = 0o120777 << 16
    with pytest.raises(QuizDataError):
        validate(archive(files={info: "questions.csv"}))


def folder_zip(files: Any) -> Any:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as output:
        for key, value in files.items():
            output.writestr(key, value)
    return buffer.getvalue()


ONE_ROW = "seq,text,answer,alt_answers\n0,問題,答え,\n"


def test_zip_複数のバッチフォルダが検証を通る() -> None:
    questions = validate(folder_zip({"a/questions.csv": ONE_ROW, "b/questions.csv": ONE_ROW}))
    assert sorted(q.id for q in questions) == ["a/0", "b/0"]


def test_zip_ルートの_questions_csv_はエラー() -> None:
    with pytest.raises(QuizDataError, match="ルートに questions.csv は置けません"):
        validate(folder_zip({"questions.csv": ONE_ROW, "a/questions.csv": ONE_ROW}))


def test_zip_複数フォルダの合計が_2000_問を超えるとエラー() -> None:
    rows = "".join(f"{i},問題{i},答え,\n" for i in range(1001))
    body = "seq,text,answer,alt_answers\n" + rows
    with pytest.raises(QuizDataError, match="2000問以下"):
        validate(folder_zip({"a/questions.csv": body, "b/questions.csv": body}))


@pytest.mark.parametrize("name", ["日本語", "a b", "a" * 65, "a.b"])
def test_zip_バッチフォルダ名の文字制限(name: str) -> None:
    with pytest.raises(QuizDataError, match="batch フォルダ名"):
        validate(folder_zip({f"{name}/questions.csv": ONE_ROW}))


def test_zip_ドット始まりのフォルダは文字制限の対象外で無視される() -> None:
    questions = validate(folder_zip({".hidden/questions.csv": ONE_ROW, "a/questions.csv": ONE_ROW}))
    assert [q.id for q in questions] == ["a/0"]


def test_zip_2階層目だけに_csv_があれば案内が出る() -> None:
    with pytest.raises(QuizDataError, match="バッチフォルダを直接置いて") as error:
        validate(folder_zip({"quiz_data/a/questions.csv": ONE_ROW}))
    # 主催者画面へ返る文言に、サーバの一時展開先のパスが入らない
    assert "/tmp" not in str(error.value) and "quiz-validate" not in str(error.value)


def test_zip_バッチフォルダが無い_zip_のエラーにパスが入らない() -> None:
    with pytest.raises(QuizDataError, match="バッチフォルダがありません") as error:
        validate(folder_zip({"readme.txt": "x"}))
    assert "/tmp" not in str(error.value) and "quiz-validate" not in str(error.value)


def test_zip_batch_列が残っていればエラー() -> None:
    with pytest.raises(QuizDataError, match="batch 列"):
        validate(folder_zip({"a/questions.csv": "batch,seq,text,answer,alt_answers\na,0,問題,答え,\n"}))


def test_atomic_start_restore_and_failed_save(environment: Any) -> None:
    settings, states, objects = environment
    now = [1000.0]
    first = TournamentService(settings, states, objects, lambda: now[0])
    second = TournamentService(settings, states, objects, lambda: now[0])
    event = first.start(archive(), 24)
    with pytest.raises(HTTPException) as error:
        second.start(archive(), 24)
    assert error.value.status_code == 409
    assert len(objects.values) == 1
    def prepare(room: Any, value: Any) -> Any:
        room.join("one", None)
        room.join("two", None)
        room.join_ai("AI")
        room.start_question()
        room.buzz("p_1", room.round_id)
        return None
    first.change(event["id"], prepare)
    before = first.read()
    # 生きている実行主体がある間は別プロセスが接続しても停止しない。
    assert second.heartbeat()["paused"] is False
    now[0] += 16
    restored = second.heartbeat()
    assert restored["paused"] is True
    assert restored["room"]["round_id"] == before["room"]["round_id"] + 1
    assert restored["room"]["buzzed"] == "p_1"
    assert restored["room"]["deck"] == before["room"]["deck"]
    assert restored["expires_at"] == event["expires_at"]
    states.fail = True
    with pytest.raises(OSError):
        second.change(event["id"], lambda room, value: room.next_question())
    assert second.read() == restored


def test_competing_buzz_and_stale_ai(environment: Any) -> None:
    settings, states, objects = environment
    first = TournamentService(settings, states, objects)
    second = TournamentService(settings, states, objects)
    event = first.start(archive(), 24)
    def prepare(room: Any, value: Any) -> Any:
        room.join("one", None)
        room.join("two", None)
        room.start_question()
    first.change(event["id"], prepare)
    def buzz(service: Any, player: Any) -> Any:
        return service.change(event["id"], lambda room, value: execute(
            room, value, SimpleNamespace(type="buzz", round_id=1), player, False))[1].accepted
    with ThreadPoolExecutor() as pool:
        results = list(pool.map(lambda pair: buzz(*pair), [(first, "p_1"), (second, "p_2")]))
    assert results.count(True) == 1
    assert first.read()["room"]["phase"] == "buzzed"


def test_end_expiry_and_auth_rate(environment: Any) -> None:
    settings, states, objects = environment
    now = [1000.0]
    service = TournamentService(settings, states, objects, lambda: now[0])
    event = service.start(archive(), 1)
    now[0] = event["expires_at"]
    with pytest.raises(HTTPException) as error:
        service.change(event["id"], lambda room, value: room.join("late", None))
    assert error.value.status_code == 410
    assert service.heartbeat()["status"] == "ended"
    for _ in range(5):
        with pytest.raises(HTTPException) as error:
            service.check_password("wrong", "address")
        assert error.value.status_code == 401
    with pytest.raises(HTTPException) as error:
        service.check_password("password", "address")
    assert error.value.status_code == 429
    now[0] += 301
    service.check_password("password", "address")


def test_http_authorization_and_lifecycle(environment: Any) -> None:
    settings, states, objects = environment
    app = create_app(settings, states, objects)
    headers = {"Origin": settings.public_url, "X-Quiz-Request": "1"}
    with TestClient(app, base_url=settings.public_url) as client:
        assert client.get("/api/questions").status_code == 401
        assert client.post("/api/session", json={"password": "password"}).status_code == 403
        assert client.post("/api/tournament", content=archive(), headers=headers).status_code == 401
        response = client.post("/api/session", json={"password": "password"}, headers=headers)
        assert response.status_code == 200
        assert "HttpOnly" in response.headers["set-cookie"]
        assert "Secure" in response.headers["set-cookie"]
        response = client.post("/api/tournament", content=archive(), headers=headers)
        assert response.status_code == 200
        event_id = response.json()["id"]
        assert client.get("/api/questions").status_code == 200
        assert client.get("/api/room").json()["join_url"].startswith(settings.public_url)
        assert client.get("/quiz_data/questions.csv").status_code == 404
        join_url = client.get("/api/room").json()["join_url"]
        with client.websocket_connect("wss://quiz.example/ws?role=host", headers={"origin": settings.public_url}) as host:
            host.send_json({"type": "host_hello"})
            assert host.receive_json()["type"] == "welcome"
            assert host.receive_json()["type"] == "room_state"
            query = join_url.split("?", 1)[1]
            with client.websocket_connect("wss://quiz.example/ws?" + query, headers={"origin": settings.public_url}) as player:
                player.send_json({"type": "join", "name": "参加者"})
                assert player.receive_json()["type"] == "welcome"
                state = player.receive_json()
                assert state["question"] is None
                assert state["players"][0]["name"] == "参加者"
                player.send_json({"type": "start_question"})
                assert player.receive_json()["code"] == "forbidden"
                assert client.post("/api/tournament/end", headers=headers).status_code == 200
                # 終了通知より前の更新が入る可能性がある。
                while (message := player.receive_json())["type"] != "error":
                    pass
                assert message["code"] == "ended"
        assert client.get("/api/questions").status_code == 401
        client.post("/api/session", json={"password": "password"}, headers=headers)
        response = client.post("/api/tournament", content=archive(), headers=headers)
        assert response.json()["id"] != event_id
    with TestClient(app, base_url=settings.public_url) as anonymous:
        for path in ["/api/questions", "/api/llm/health", "/api/judge/health", "/quiz_data/questions.csv"]:
            assert anonymous.get(path).status_code == 401


def test_ai_context_and_confirmed_answer_survive_takeover(environment: Any) -> None:
    settings, states, objects = environment
    now = [1000.0]
    first = TournamentService(settings, states, objects, lambda: now[0])
    second = TournamentService(settings, states, objects, lambda: now[0])
    event = first.start(archive(), 24)
    def command(service: Any, **fields: Any) -> Any:
        return service.change(event["id"], lambda room, value: execute(room, value, SimpleNamespace(**fields), None, True))
    command(first, type="ai_toggle", enabled=True)
    command(first, type="start_question", question_id="csvonly/0")
    assert command(first, type="ai_buzz", round_id=1)[1].accepted
    command(first, type="ai_context", round_id=1, read_text="問題")
    now[0] += 16
    restored = second.heartbeat()
    assert restored["ai_enabled"] is True
    assert restored["ai_context"] == "問題"
    assert restored["room"]["buzzed"] is not None
    with pytest.raises(HTTPException):
        command(second, type="check", round_id=2)
    command(second, type="resume")
    # 再起動前の応答は受理しない。
    assert command(second, type="ai_answer", round_id=1, answer="古い", reason="", models=[], read_text="問題")[1] is False
    command(second, type="ai_answer", round_id=2, answer="答え", reason="合議", models=[], read_text="問題")
    command(second, type="check", round_id=2)
    command(second, type="judge", round_id=2, correct=True)
    before = second.read()
    now[0] += 16
    finished = first.heartbeat()
    assert finished["room"]["judgement"] == before["room"]["judgement"]
    assert finished["room"]["ai_answer"] == before["room"]["ai_answer"]
    assert finished["room"]["phase"] == "result"
    assert finished["paused"] is False


def test_session_is_bound_to_event_and_origin(environment: Any) -> None:
    settings, states, objects = environment
    app = create_app(settings, states, objects)
    headers = {"Origin": settings.public_url, "X-Quiz-Request": "1"}
    with TestClient(app, base_url=settings.public_url) as client:
        client.post('/api/session', json={"password": "password"}, headers=headers)
        client.post('/api/tournament', content=archive(), headers=headers)
        old_cookie = client.cookies.get('quiz_host')
        query = client.get('/api/room').json()['join_url'].split('?', 1)[1]
        from starlette.websockets import WebSocketDisconnect
        with pytest.raises(WebSocketDisconnect) as error:
            with client.websocket_connect('wss://quiz.example/ws?' + query,
                                          headers={"origin": "https://evil.example"}):
                pass
        assert error.value.code == 4403
        client.post('/api/tournament/end', headers=headers)
        client.post('/api/session', json={"password": "password"}, headers=headers)
        client.post('/api/tournament', content=archive(), headers=headers)
        client.cookies.set('quiz_host', old_cookie, domain='quiz.example', path='/')
        assert client.get('/api/questions').status_code == 410
        with pytest.raises(WebSocketDisconnect) as error:
            with client.websocket_connect('wss://quiz.example/ws?' + query,
                                          headers={"origin": settings.public_url}):
                pass
        assert error.value.code == 4404


def test_firestore_adapter_saves_mutations_and_skips_unchanged_values() -> None:
    from app.cloud.store import FirestoreStore
    value = {"count": 1}
    writes = []
    class Reference:
        def get(self, transaction: Any=None) -> Any:
            return SimpleNamespace(to_dict=lambda: copy.deepcopy(value))
    class Transaction:
        def set(self, ref: Any, updated: Any) -> Any:
            value.clear()
            value.update(copy.deepcopy(updated))
            writes.append(copy.deepcopy(updated))
    store = FirestoreStore.__new__(FirestoreStore)
    store._collection = SimpleNamespace(document=lambda key: Reference())
    store._client = SimpleNamespace(transaction=lambda **kwargs: Transaction())
    store._firestore = SimpleNamespace(transactional=lambda operation: operation)
    def increment(previous: Any) -> Any:
        previous['count'] += 1
        return previous, previous['count']
    assert store.update('auth-test', increment) == 2
    assert writes == [{"count": 2}]
    assert store.update('auth-test', lambda previous: (previous, 'unchanged')) == 'unchanged'
    assert len(writes) == 1


def test_authenticated_audio_delivery_and_expired_socket(environment: Any) -> None:
    settings, states, objects = environment
    app = create_app(settings, states, objects)
    headers = {"Origin": settings.public_url, "X-Quiz-Request": "1"}
    data = archive(files={
        'csvonly/0-csvonly.wav': b'RIFF' + b'0' * 32,
        'csvonly/0-csvonly.txt': '問題です',
        'csvonly/0-csvonly.lab': '0 10000000 a\n',
    })
    with TestClient(app, base_url=settings.public_url) as client:
        client.post('/api/session', json={"password": "password"}, headers=headers)
        client.post('/api/tournament', content=data, headers=headers).raise_for_status()
        audio = client.get('/quiz_data/csvonly/0-csvonly.wav', headers={"Range": "bytes=0-3"})
        assert audio.status_code == 206
        assert audio.content == b'RIFF'
        assert audio.headers['cache-control'] == 'no-store'
        lab = client.get('/quiz_data/csvonly/0-csvonly.lab')
        assert lab.status_code == 200
        assert client.get('/quiz_data/csvonly/0-csvonly.txt').status_code == 404
        query = client.get('/api/room').json()['join_url'].split('?', 1)[1]
        with client.websocket_connect('wss://quiz.example/ws?' + query,
                                      headers={"origin": settings.public_url}) as player:
            player.send_json({"type": "join", "name": "期限検証"})
            assert player.receive_json()['type'] == 'welcome'
            assert player.receive_json()['type'] == 'room_state'
            # ストアのTTL削除ではなく、各操作のサーバ時刻検証で拒否する。
            now = app.state.service.clock()
            app.state.service.clock = lambda: now + 86401
            player.send_json({"type": "buzz", "round_id": 0})
            assert player.receive_json()['code'] == 'ended'
        assert client.get('/quiz_data/csvonly/0-csvonly.wav').status_code == 401


def test_new_host_takes_over_while_previous_revision_is_alive(environment: Any) -> None:
    settings, states, objects = environment
    first = TournamentService(settings, states, objects)
    second = TournamentService(settings, states, objects)
    event = first.start(archive(), 24)
    def prepare(room: Any, value: Any) -> Any:
        room.join('参加者', None)
        room.start_question()
        room.buzz('p_1', room.round_id)
    first.change(event['id'], prepare)
    # 旧リビジョンが生存しリースを更新し続ける場合も、主催者は新プロセスへ復帰できる。
    value, _ = second.change(event['id'], lambda room, document: execute(
        room, document, SimpleNamespace(type='host_hello'), None, True), take_over=True)
    assert value['paused'] is True
    assert value['owner'] == second.owner
    assert value['room']['round_id'] == 2
    assert value['room']['buzzed'] == 'p_1'
    assert first.heartbeat()['owner'] == second.owner
    with pytest.raises(HTTPException):
        first.change(event['id'], lambda room, document: execute(
            room, document, SimpleNamespace(type='check', round_id=2), None, True))
    second.change(event['id'], lambda room, document: execute(
        room, document, SimpleNamespace(type='resume'), None, True))
    assert first.read()['paused'] is False


def _receive_until(websocket: Any, message_type: str) -> Any:
    while True:
        message = websocket.receive_json()
        if message["type"] == message_type:
            return message


def test_cloud_websocket_rejoin_renames_with_own_token(environment: Any) -> None:
    """参加済み接続は本人トークン付きの再 join で名前だけ更新できる。"""
    settings, states, objects = environment
    app = create_app(settings, states, objects)
    headers = {"Origin": settings.public_url, "X-Quiz-Request": "1"}
    with TestClient(app, base_url=settings.public_url) as client:
        client.post("/api/session", json={"password": "password"}, headers=headers)
        client.post("/api/tournament", content=archive(), headers=headers)
        query = client.get("/api/room").json()["join_url"].split("?", 1)[1]
        with client.websocket_connect(
            "wss://quiz.example/ws?" + query, headers={"origin": settings.public_url}
        ) as player:
            player.send_json({"type": "join", "name": "旧名"})
            welcome = _receive_until(player, "welcome")
            state = _receive_until(player, "room_state")
            assert len(state["players"]) == 1
            assert state["players"][0]["name"] == "旧名"

            player.send_json({"type": "join", "name": "新名", "token": welcome["token"]})
            renamed = _receive_until(player, "welcome")
            assert renamed["player_id"] == welcome["player_id"]
            updated = _receive_until(player, "room_state")
            assert len(updated["players"]) == 1
            assert updated["players"][0]["id"] == welcome["player_id"]
            assert updated["players"][0]["name"] == "新名"


def test_cloud_websocket_rejoin_rejects_without_own_token(environment: Any) -> None:
    """トークン無し・他人のトークン・出題者からの join は 409 相当で拒否する。"""
    settings, states, objects = environment
    app = create_app(settings, states, objects)
    headers = {"Origin": settings.public_url, "X-Quiz-Request": "1"}
    with TestClient(app, base_url=settings.public_url) as client:
        client.post("/api/session", json={"password": "password"}, headers=headers)
        client.post("/api/tournament", content=archive(), headers=headers)
        query = client.get("/api/room").json()["join_url"].split("?", 1)[1]

        with client.websocket_connect(
            "wss://quiz.example/ws?role=host", headers={"origin": settings.public_url}
        ) as host:
            host.send_json({"type": "host_hello"})
            _receive_until(host, "welcome")
            _receive_until(host, "room_state")
            host.send_json({"type": "join", "name": "主催者"})
            error = _receive_until(host, "error")
            assert error["code"] == "invalid_operation"
            assert error["message"] == "この接続は参加済みです。"
            assert len(states.read("current")["room"]["players"]) == 0

        with client.websocket_connect(
            "wss://quiz.example/ws?" + query, headers={"origin": settings.public_url}
        ) as first:
            first.send_json({"type": "join", "name": "一人目"})
            first_welcome = _receive_until(first, "welcome")
            _receive_until(first, "room_state")

            with client.websocket_connect(
                "wss://quiz.example/ws?" + query, headers={"origin": settings.public_url}
            ) as second:
                second.send_json({"type": "join", "name": "二人目"})
                second_welcome = _receive_until(second, "welcome")
                _receive_until(second, "room_state")
                # 一人目にも二人目参加の room_state が届く
                _receive_until(first, "room_state")

                first.send_json({"type": "join", "name": "なりすまし"})
                error = _receive_until(first, "error")
                assert error["code"] == "invalid_operation"
                assert error["message"] == "この接続は参加済みです。"

                first.send_json({
                    "type": "join",
                    "name": "なりすまし",
                    "token": second_welcome["token"],
                })
                error = _receive_until(first, "error")
                assert error["code"] == "invalid_operation"
                assert error["message"] == "この接続は参加済みです。"

                names = {player["name"] for player in states.read("current")["room"]["players"]}
                assert names == {"一人目", "二人目"}
                assert first_welcome["player_id"] != second_welcome["player_id"]


def test_cloud_websocket_rejoin_rejects_after_connection_takeover(environment: Any) -> None:
    """別タブが接続を奪った後、古いタブからの再 join は拒否し、新接続の早押しは通る。"""
    settings, states, objects = environment
    app = create_app(settings, states, objects)
    headers = {"Origin": settings.public_url, "X-Quiz-Request": "1"}
    with TestClient(app, base_url=settings.public_url) as client:
        client.post("/api/session", json={"password": "password"}, headers=headers)
        client.post("/api/tournament", content=archive(), headers=headers)
        query = client.get("/api/room").json()["join_url"].split("?", 1)[1]

        with client.websocket_connect(
            "wss://quiz.example/ws?role=host", headers={"origin": settings.public_url}
        ) as host:
            host.send_json({"type": "host_hello"})
            _receive_until(host, "welcome")
            _receive_until(host, "room_state")

            with client.websocket_connect(
                "wss://quiz.example/ws?" + query, headers={"origin": settings.public_url}
            ) as old_tab:
                old_tab.send_json({"type": "join", "name": "たけ"})
                welcome = _receive_until(old_tab, "welcome")
                _receive_until(old_tab, "room_state")
                _receive_until(host, "room_state")

                with client.websocket_connect(
                    "wss://quiz.example/ws?" + query, headers={"origin": settings.public_url}
                ) as new_tab:
                    new_tab.send_json({"type": "join", "name": "たけ", "token": welcome["token"]})
                    new_welcome = _receive_until(new_tab, "welcome")
                    assert new_welcome["player_id"] == welcome["player_id"]
                    _receive_until(new_tab, "room_state")
                    _receive_until(old_tab, "room_state")
                    _receive_until(host, "room_state")

                    old_tab.send_json({
                        "type": "join",
                        "name": "奪還",
                        "token": welcome["token"],
                    })
                    error = _receive_until(old_tab, "error")
                    assert error["code"] == "invalid_operation"
                    assert error["message"] == "この接続は参加済みです。"

                    host.send_json({"type": "start_question"})
                    state = _receive_until(new_tab, "room_state")
                    round_id = state["round_id"]
                    new_tab.send_json({
                        "type": "buzz",
                        "round_id": round_id,
                        "client_sent_at": 1,
                    })
                    accepted = _receive_until(new_tab, "buzz_accepted")
                    assert accepted["player_id"] == welcome["player_id"]


# ---- 問題セットの差し替え（Issue #43） ----

def archive_of(batch: Any, count: int, text: str, files: Any = None) -> Any:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as output:
        rows = "".join(f"{i},{text}{i},答え{i},\n" for i in range(count))
        output.writestr(f"{batch}/questions.csv", "seq,text,answer,alt_answers\n" + rows)
        for key, value in (files or {}).items():
            output.writestr(key, value)
    return buffer.getvalue()


def logged_in(app: Any, settings: Any) -> Any:
    headers = {"Origin": settings.public_url, "X-Quiz-Request": "1"}
    client = TestClient(app, base_url=settings.public_url)
    client.__enter__()
    client.post("/api/session", json={"password": "password"}, headers=headers).raise_for_status()
    return client, headers


def ws_open(client: Any, settings: Any, query: str) -> Any:
    return client.websocket_connect("wss://quiz.example/ws?" + query, headers={"origin": settings.public_url})


def test_replace_keeps_tournament_and_players(environment: Any) -> None:
    settings, states, objects = environment
    app = create_app(settings, states, objects)
    client, headers = logged_in(app, settings)
    with client:
        client.post("/api/tournament", content=archive(), headers=headers).raise_for_status()
        join_url = client.get("/api/room").json()["join_url"]
        before = states.read("current")
        query = join_url.split("?", 1)[1]
        with ws_open(client, settings, query) as player:
            player.send_json({"type": "join", "name": "参加者"})
            welcome = _receive_until(player, "welcome")
            _receive_until(player, "room_state")
        with ws_open(client, settings, "role=host") as host:
            host.send_json({"type": "host_hello"})
            _receive_until(host, "room_state")
            response = client.post("/api/tournament/questions", content=archive_of("newset", 3, "新問題"), headers=headers)
            assert response.status_code == 200
            assert response.json() == {"question_count": 3}
            state = _receive_until(host, "room_state")
            while state["total_questions"] != 3:
                state = _receive_until(host, "room_state")
            assert state["phase"] == "idle"
            assert state["remaining_questions"] == 3
            assert state["round_id"] > before["room"]["round_id"]
        assert client.get("/api/room").json()["join_url"] == join_url
        assert client.get("/api/room").json()["question_count"] == 3
        assert {q["batch"] for q in client.get("/api/questions").json()} == {"newset"}
        # 同じトークンで同じ参加者として再接続できる。
        with ws_open(client, settings, query) as player:
            player.send_json({"type": "join", "name": "参加者", "token": welcome["token"]})
            assert _receive_until(player, "welcome")["player_id"] == welcome["player_id"]
            assert len(_receive_until(player, "room_state")["players"]) == 1
        after = states.read("current")
        assert after["join_key"] == before["join_key"] and after["expires_at"] == before["expires_at"]
        # 旧オブジェクトは消え、新しい名前で残る。
        assert set(objects.values) == {f"{after['id']}/questions-{after['quiz_set']}.zip"}


def test_replace_twice_deletes_only_previous_set(environment: Any) -> None:
    settings, states, objects = environment
    service = TournamentService(settings, states, objects)
    event = service.start(archive(), 24)
    first = service.prepare_replacement(event["id"], archive_of("a", 2, "一"))
    service.replace_questions(event["id"], first)
    assert f"{event['id']}/questions.zip" not in objects.values
    second = service.prepare_replacement(event["id"], archive_of("b", 2, "二"))
    service.replace_questions(event["id"], second)
    assert set(objects.values) == {second.name}


def test_competing_replace_deletes_by_transaction_previous(environment: Any) -> None:
    """外で先に読んだドキュメントではなく、確定時の previous を消す。"""
    settings, states, objects = environment
    service = TournamentService(settings, states, objects)
    event = service.start(archive(), 24)
    one = service.prepare_replacement(event["id"], archive_of("a", 2, "一"))
    two = service.prepare_replacement(event["id"], archive_of("b", 2, "二"))
    service.replace_questions(event["id"], one)
    service.replace_questions(event["id"], two)
    assert set(objects.values) == {two.name}
    assert service.questions(service.read())[0].batch == "b"


def test_replace_rejected_while_playing_or_paused(environment: Any) -> None:
    settings, states, objects = environment
    app = create_app(settings, states, objects)
    client, headers = logged_in(app, settings)
    with client:
        client.post("/api/tournament", content=archive(), headers=headers).raise_for_status()
        service = app.state.service
        event_id = service.read()["id"]
        service.change(event_id, lambda room, value: room.start_question())
        names = set(objects.values)
        before = states.read("current")
        response = client.post("/api/tournament/questions", content=archive_of("n", 3, "新"), headers=headers)
        assert response.status_code == 409
        assert states.read("current") == before and set(objects.values) == names
        service.change(event_id, lambda room, value: room.next_question() if False else None)
        # paused でも拒否（idle へ戻してから paused を立てる）。
        def reset(room: Any, value: Any) -> None:
            room.phase, room.question, room.buzzed = "idle", None, None
            value["paused"] = True
        service.change(event_id, reset)
        before = states.read("current")
        assert client.post("/api/tournament/questions", content=archive_of("n", 3, "新"),
                           headers=headers).status_code == 409
        assert states.read("current") == before and set(objects.values) == names


def test_replace_invalid_zip_and_auth(environment: Any) -> None:
    settings, states, objects = environment
    app = create_app(settings, states, objects)
    client, headers = logged_in(app, settings)
    with client:
        client.post("/api/tournament", content=archive(), headers=headers).raise_for_status()
        before, names = states.read("current"), set(objects.values)
        assert client.post("/api/tournament/questions", content=b"not a zip", headers=headers).status_code == 422
        assert states.read("current") == before and set(objects.values) == names
        assert client.post("/api/tournament/questions", content=archive(),
                           headers={"Origin": settings.public_url}).status_code == 403
    with TestClient(app, base_url=settings.public_url) as anonymous:
        assert anonymous.post("/api/tournament/questions", content=archive(), headers=headers).status_code == 401


def test_replace_serves_new_assets_even_with_same_path(environment: Any) -> None:
    settings, states, objects = environment
    app = create_app(settings, states, objects)
    client, headers = logged_in(app, settings)
    path = "csvonly/0-csvonly.wav"
    def lab(n: int, text: str) -> dict[str, str]:
        return {f"csvonly/{n}-csvonly.lab": "0 10000000 a\n", f"csvonly/{n}-csvonly.txt": f"{text}{n}"}
    old = archive_of("csvonly", 2, "旧", {path: b"RIFF" + b"0" * 32, "csvonly/1-csvonly.wav": b"RIFF" + b"1" * 32,
                                          **lab(0, "旧"), **lab(1, "旧")})
    new = archive_of("csvonly", 2, "新", {path: b"RIFF" + b"9" * 32, **lab(0, "新")})
    with client:
        client.post("/api/tournament", content=old, headers=headers).raise_for_status()
        assert client.get("/quiz_data/" + path).content == b"RIFF" + b"0" * 32
        client.post("/api/tournament/questions", content=new, headers=headers).raise_for_status()
        assert client.get("/quiz_data/" + path).content == b"RIFF" + b"9" * 32
        # 旧セットにしか無いパスは 404。
        assert client.get("/quiz_data/csvonly/1-csvonly.wav").status_code == 404


def test_legacy_document_without_quiz_set_and_end(environment: Any) -> None:
    settings, states, objects = environment
    service = TournamentService(settings, states, objects)
    event = service.start(archive(), 24)
    assert "quiz_set" not in event
    service.change(event["id"], lambda room, value: room.start_question())
    ended = service.end(event["id"])
    assert ended["status"] == "ended" and objects.values == {}
    # 差し替え後の終了では現在のセットが消える。
    again = service.start(archive(), 24)
    prepared = service.prepare_replacement(again["id"], archive_of("x", 2, "x"))
    service.replace_questions(again["id"], prepared)
    service.end(again["id"])
    assert objects.values == {}


def test_other_instance_follows_replacement(environment: Any) -> None:
    settings, states, objects = environment
    app_a = create_app(settings, states, objects)
    app_b = create_app(settings, states, objects)
    client_a, headers = logged_in(app_a, settings)
    client_b = TestClient(app_b, base_url=settings.public_url)
    client_b.__enter__()
    with client_a, client_b:
        client_a.post("/api/tournament", content=archive(), headers=headers).raise_for_status()
        # B にも同じ大会の Cookie を持たせる。
        client_b.cookies.update(client_a.cookies)
        with ws_open(client_b, settings, "role=host") as host:
            host.send_json({"type": "host_hello"})
            _receive_until(host, "room_state")
            client_a.post("/api/tournament/questions", content=archive_of("fresh", 3, "新鮮"),
                          headers=headers).raise_for_status()
            host.send_json({"type": "start_question"})
            state = _receive_until(host, "room_state")
            while state["phase"] != "reading":
                state = _receive_until(host, "room_state")
            assert state["total_questions"] == 3
            assert state["question"]["text"].startswith("新鮮")


def test_change_converges_after_stale_read(environment: Any) -> None:
    settings, states, objects = environment
    first = TournamentService(settings, states, objects)
    second = TournamentService(settings, states, objects)
    event = first.start(archive(), 24)
    second.change(event["id"], lambda room, value: None)  # second のキャッシュに旧セットを載せる
    stale = second.read()
    first.replace_questions(event["id"], first.prepare_replacement(event["id"], archive_of("n", 3, "新")))
    calls = [0]
    real = second.read

    def read() -> Any:
        calls[0] += 1
        # 1 回目だけ旧ドキュメント（差し替え前）を返す。
        return stale if calls[0] == 1 else real()
    second.read = read  # type: ignore[method-assign]
    _, text = second.change(event["id"], lambda room, value: room.start_question().text)
    assert calls[0] >= 2
    assert text.startswith("新")


def test_change_gives_up_after_retries(environment: Any) -> None:
    settings, states, objects = environment
    first = TournamentService(settings, states, objects)
    second = TournamentService(settings, states, objects)
    event = first.start(archive(), 24)
    first.replace_questions(event["id"], first.prepare_replacement(event["id"], archive_of("n", 3, "新")))
    attempts = [0]
    real_questions = second.questions

    def questions(value: Any) -> Any:
        # 読み込んだ直後にキャッシュが別セットで上書きされる状況を再現する。
        attempts[0] += 1
        result = real_questions(value)
        second._questions = {}
        return result
    second.questions = questions  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        second.change(event["id"], lambda room, value: None)
    assert attempts[0] == 3


def test_stale_document_with_deleted_object_returns_404(environment: Any) -> None:
    """差し替え直後に旧セットを引いたリクエストは、500 ではなく 404 にする（Claude PR レビュー R1-1）。"""
    settings, states, objects = environment
    app = create_app(settings, states, objects)
    client, headers = logged_in(app, settings)
    with client:
        client.post("/api/tournament", content=archive(), headers=headers).raise_for_status()
        # 旧オブジェクトが消え、キャッシュにも無い状態を再現する。
        objects.values.clear()
        app.state.service._questions = {}
        for path in ("/api/questions", "/api/room", "/quiz_data/csvonly/0-csvonly.wav"):
            assert client.get(path).status_code == 404


def test_snapshot_keeps_continuation_flags_and_reads_old_documents(environment: Any) -> None:
    from app.cloud.snapshot import dump_room
    settings, states, objects = environment
    service = TournamentService(settings, states, objects)
    event = service.start(archive(), 24)

    def play(room: Any, value: Any) -> None:
        room.join("one", None)
        room.start_question()
        room.reading_ended(room.round_id)
        room.buzz("p_1", room.round_id)
        room.judge(room.round_id, False)

    value, _ = service.change(event["id"], play)
    saved = value["room"]
    # 人間が押して不正解。AI は押していないので ai_pressed は立たず、再開待ちが保存される
    assert (saved["reading_done"], saved["ai_pressed"], saved["ai_buzzed"], saved["awaiting_resume"]) == (
        True, False, False, True)
    questions = service.questions(value)
    restored = load_room(saved, questions)
    assert restored.phase == "readingEnded" and restored.awaiting_resume is True
    ai = restored.join_ai("AI")
    assert restored.buzz(ai.id, restored.round_id).reason == "wrong_phase"
    restored.continue_reading(restored.round_id)
    assert restored.buzz(ai.id, restored.round_id).accepted is True
    # AI が押したラウンドは、スナップショットから復元しても押し直せない
    pressed = load_room({**saved, "ai_pressed": True, "awaiting_resume": False}, questions)
    ai = pressed.join_ai("AI")
    assert pressed.buzz(ai.id, pressed.round_id).accepted is False
    # キーの無い既存ドキュメントは False として読む。旧 buzzed_once は ai_buzzed から引き継ぐ
    keys = ("reading_done", "ai_buzzed", "ai_pressed", "awaiting_resume")
    legacy = {k: v for k, v in saved.items() if k not in keys}
    old = load_room({**legacy, "buzzed_once": True}, questions)
    assert (old.reading_done, old.ai_buzzed, old.ai_pressed, old.awaiting_resume) == (False, False, False, False)
    assert dump_room(old)["ai_pressed"] is False
    old_ai = load_room({**legacy, "ai_buzzed": True}, questions)
    assert old_ai.ai_pressed is True


def test_cloud_judged_goes_to_host_only_before_room_state(environment: Any) -> None:
    settings, states, objects = environment
    app = create_app(settings, states, objects)
    headers = {"Origin": settings.public_url, "X-Quiz-Request": "1"}
    with TestClient(app, base_url=settings.public_url) as client:
        client.post("/api/session", json={"password": "password"}, headers=headers)
        client.post("/api/tournament", content=archive(), headers=headers)
        query = client.get("/api/room").json()["join_url"].split("?", 1)[1]
        origin = {"origin": settings.public_url}
        with client.websocket_connect("wss://quiz.example/ws?role=host", headers=origin) as host, \
                client.websocket_connect("wss://quiz.example/ws?" + query, headers=origin) as player:
            host.send_json({"type": "host_hello"})
            _receive_until(host, "welcome")
            player.send_json({"type": "join", "name": "一人目"})
            _receive_until(player, "welcome")
            host.send_json({"type": "start_question"})
            round_id = 0
            while round_id < 1:
                round_id = _receive_until(host, "room_state")["round_id"]
            player.send_json({"type": "buzz", "round_id": round_id})
            _receive_until(host, "buzz_accepted")
            host.send_json({"type": "judge", "round_id": round_id, "correct": False})
            seen = []
            while True:
                message = host.receive_json()
                seen.append(message["type"])
                if message["type"] == "room_state" and message["phase"] == "reading" and "judged" in seen:
                    break
                assert len(seen) < 30
            assert seen.index("judged") < len(seen) - 1
            # 回答者には judged を送らない（continuing の room_state まで読み切って確かめる）
            player_types = []
            while True:
                message = player.receive_json()
                player_types.append(message["type"])
                if message["type"] == "room_state" and message["phase"] == "reading" \
                        and message["players"][0]["locked_out"]:
                    break
                assert len(player_types) < 30
            assert "judged" not in player_types


def test_cloud_rejected_judge_does_not_send_judged(environment: Any) -> None:
    settings, states, objects = environment
    app = create_app(settings, states, objects)
    headers = {"Origin": settings.public_url, "X-Quiz-Request": "1"}
    with TestClient(app, base_url=settings.public_url) as client:
        client.post("/api/session", json={"password": "password"}, headers=headers)
        client.post("/api/tournament", content=archive(), headers=headers)
        query = client.get("/api/room").json()["join_url"].split("?", 1)[1]
        origin = {"origin": settings.public_url}
        with client.websocket_connect("wss://quiz.example/ws?role=host", headers=origin) as host, \
                client.websocket_connect("wss://quiz.example/ws?" + query, headers=origin) as player:
            host.send_json({"type": "host_hello"})
            _receive_until(host, "welcome")
            player.send_json({"type": "join", "name": "一人目"})
            _receive_until(player, "welcome")
            host.send_json({"type": "start_question"})
            round_id = 0
            while round_id < 1:
                round_id = _receive_until(host, "room_state")["round_id"]
            player.send_json({"type": "buzz", "round_id": round_id})
            _receive_until(host, "buzz_accepted")
            host.send_json({"type": "judge", "round_id": round_id, "correct": True})
            _receive_until(host, "judged")
            while _receive_until(host, "room_state")["phase"] != "result":
                pass
            # result の後の二度押し（phase が違うので拒否される）には judged を送らない
            host.send_json({"type": "judge", "round_id": round_id, "correct": True})
            host.send_json({"type": "next"})
            seen = []
            while True:
                message = host.receive_json()
                seen.append(message["type"])
                if message["type"] == "room_state" and message["phase"] == "idle":
                    break
                assert len(seen) < 30
            assert "judged" not in seen


# ---------------------------------------------------------------- スマホ操作


class Phone:
    """ホストと司会者スマホを 1 つの TestClient で扱う（Cookie は名前が別なので共存できる）。"""

    def __init__(self, environment: Any) -> None:
        self.settings, self.states, self.objects = environment
        self.app = create_app(self.settings, self.states, self.objects)
        self.headers = {"Origin": self.settings.public_url, "X-Quiz-Request": "1"}
        self.origin = {"origin": self.settings.public_url}

    def __enter__(self) -> "Phone":
        self.client = TestClient(self.app, base_url=self.settings.public_url)
        self.client.__enter__()
        self.client.post("/api/session", json={"password": "password"}, headers=self.headers)
        self.client.post("/api/tournament", content=archive(), headers=self.headers)
        return self

    def __exit__(self, *args: Any) -> None:
        self.client.__exit__(*args)

    def host_ws(self) -> Any:
        return self.client.websocket_connect("wss://quiz.example/ws?role=host", headers=self.origin)

    def phone_ws(self) -> Any:
        return self.client.websocket_connect("wss://quiz.example/ws?role=controller", headers=self.origin)

    def toggle(self, host: Any, enabled: bool) -> None:
        host.send_json({"type": "controller_toggle", "enabled": enabled})

    def pairing_token(self) -> str:
        response = self.client.post("/api/controller/pairing", headers=self.headers)
        assert response.status_code == 200, response.text
        return response.json()["url"].split("pair=")[1]

    def pair(self, token: str) -> Any:
        return self.client.post("/api/controller/session", json={"token": token}, headers=self.headers)

    def enable(self) -> None:
        with self.host_ws() as host:
            host.send_json({"type": "host_hello"})
            _receive_until(host, "welcome")
            self.toggle(host, True)
            while not _receive_until(host, "room_state").get("controller_enabled"):
                pass

    def connect_phone(self) -> str:
        """ペアリングして Cookie を返す。"""
        response = self.pair(self.pairing_token())
        assert response.status_code == 200, response.text
        return self.client.cookies.get("quiz_controller")


def test_pairing_token_is_single_use_and_expires(environment: Any) -> None:
    with Phone(environment) as phone:
        # OFF の間は発行できない
        assert phone.client.post("/api/controller/pairing", headers=phone.headers).status_code == 409
        phone.enable()
        token = phone.pairing_token()
        stored = phone.states.read("current")["controller_pairing"]
        assert token not in json.dumps(stored)  # ハッシュと失効時刻だけを保存する
        assert phone.pair(token).status_code == 200
        assert phone.pair(token).status_code == 403  # 使用後
        assert phone.pair("wrong").status_code == 403
        # 失効後
        token = phone.pairing_token()
        document = phone.states.read("current")
        document["controller_pairing"]["expires_at"] = 0
        phone.states.values["current"] = document
        assert phone.pair(token).status_code == 403


def test_pairing_rejected_while_off_and_after_off(environment: Any) -> None:
    with Phone(environment) as phone:
        phone.enable()
        token = phone.pairing_token()
        with phone.host_ws() as host:
            host.send_json({"type": "host_hello"})
            _receive_until(host, "welcome")
            phone.toggle(host, False)
            while _receive_until(host, "room_state").get("controller_enabled"):
                pass
        assert phone.states.read("current")["controller_pairing"] is None
        assert phone.pair(token).status_code == 403


def test_second_phone_replaces_first(environment: Any) -> None:
    with Phone(environment) as phone:
        phone.enable()
        first_cookie = phone.connect_phone()
        assert phone.client.get("/api/controller/session").status_code == 200
        with phone.phone_ws() as first:
            _receive_until(first, "room_state")
            second_cookie = phone.connect_phone()
            assert second_cookie != first_cookie
            # 前の端末の接続は閉じられる
            error = _receive_until(first, "error")
            assert error["code"] == "forbidden"
        phone.client.cookies.set("quiz_controller", first_cookie)
        assert phone.client.get("/api/controller/session").status_code == 403
        phone.client.cookies.set("quiz_controller", second_cookie)
        assert phone.client.get("/api/controller/session").status_code == 200


def test_controller_cookie_is_not_a_host_cookie(environment: Any) -> None:
    with Phone(environment) as phone:
        phone.enable()
        cookie = phone.connect_phone()
        phone.client.cookies.delete("quiz_host")
        phone.client.cookies.set("quiz_host", cookie)
        assert phone.client.get("/api/room").status_code == 401
        assert phone.client.get("/api/controller/session").status_code == 200


def test_legacy_host_cookie_without_scope_still_works(environment: Any) -> None:
    from app.cloud.auth import session as host_session
    from app.controller import sign
    settings = environment[0]
    legacy = sign(settings.session_secret, {"event": "x", "exp": 9e12})
    request = SimpleNamespace(cookies={"quiz_host": legacy})
    assert host_session(request, settings)["event"] == "x"  # type: ignore[arg-type]


def test_controller_sees_answers_but_projector_does_not(environment: Any) -> None:
    with Phone(environment) as phone:
        phone.enable()
        phone.connect_phone()
        with phone.host_ws() as host, phone.phone_ws() as controller:
            host.send_json({"type": "host_hello"})
            _receive_until(host, "welcome")
            _receive_until(controller, "welcome")
            controller.send_json({"type": "start_question"})
            state = _receive_until(controller, "room_state")
            while state["phase"] != "reading":
                state = _receive_until(controller, "room_state")
            assert state["question"]["answers"] is not None
            assert state["controller_enabled"] is True
            projector = _receive_until(host, "room_state")
            while projector["phase"] != "reading":
                projector = _receive_until(host, "room_state")
            assert projector["question"]["answers"] is None
            assert projector["controller_enabled"] is True


def test_controller_cannot_send_non_progress_operations(environment: Any) -> None:
    with Phone(environment) as phone:
        phone.enable()
        phone.connect_phone()
        with phone.phone_ws() as controller:
            _receive_until(controller, "welcome")
            for kind in ({"type": "ai_buzz", "round_id": 1}, {"type": "check", "round_id": 1},
                         {"type": "controller_toggle", "enabled": False}, {"type": "ai_toggle", "enabled": True},
                         {"type": "host_hello"}):
                controller.send_json(kind)
                assert _receive_until(controller, "error")["code"] == "forbidden"
        assert phone.states.read("current")["controller_enabled"] is True


def test_turning_off_closes_controller_connection(environment: Any) -> None:
    with Phone(environment) as phone:
        phone.enable()
        phone.connect_phone()
        with phone.host_ws() as host, phone.phone_ws() as controller:
            host.send_json({"type": "host_hello"})
            _receive_until(controller, "welcome")
            phone.toggle(host, False)
            assert _receive_until(controller, "error")["code"] == "forbidden"
            with pytest.raises(Exception):
                for _ in range(5):
                    controller.receive_json()
        assert phone.client.get("/api/controller/session").status_code == 403


def test_toggle_on_only_when_idle_but_off_always(environment: Any) -> None:
    settings, states, objects = environment
    service = TournamentService(settings, states, objects)
    event = service.start(archive(), 24)
    service.change(event["id"], lambda room, value: room.start_question())
    with pytest.raises(HTTPException) as error:
        service.change(event["id"], lambda room, value: execute(
            room, value, SimpleNamespace(type="controller_toggle", enabled=True), None, True))
    assert error.value.status_code == 409
    value, _ = service.change(event["id"], lambda room, value: execute(
        room, value, SimpleNamespace(type="controller_toggle", enabled=False), None, True))
    assert value["controller_enabled"] is False


def test_transaction_rechecks_qualification(environment: Any) -> None:
    """接続の寿命や監視ループに頼らず、トランザクションの中で資格を確かめる。"""
    from app.cloud.service import execute_controller
    settings, states, objects = environment
    service = TournamentService(settings, states, objects)
    event = service.start(archive(), 24)

    def prepare(room: Any, value: Any) -> None:
        value["controller_enabled"] = True
        value["controller_epoch"] = 2
        room.start_question()
        room.join("one", None)
        room.buzz("p_1", room.round_id)
    service.change(event["id"], prepare)
    judge = SimpleNamespace(type="judge", round_id=1, correct=True)

    for enabled, epoch in ((True, 1), (False, 2)):
        def tamper(room: Any, value: Any) -> None:
            value["controller_enabled"] = enabled
        service.change(event["id"], tamper)
        before = service.read()
        with pytest.raises(HTTPException) as error:
            service.change(event["id"], lambda room, value: execute_controller(room, value, judge, epoch))
        assert error.value.status_code == 403
        assert service.read() == before

    service.change(event["id"], lambda room, value: value.update(controller_enabled=True))
    value, result = service.change(event["id"], lambda room, v: execute_controller(room, v, judge, 2))
    assert result.accepted and value["room"]["phase"] == "result"
    with pytest.raises(HTTPException):
        service.change(event["id"], lambda room, v: execute_controller(
            room, v, SimpleNamespace(type="check", round_id=1), 2))


def test_phone_continues_reading_after_wrong_answer(environment: Any) -> None:
    """不正解の後は再開待ち。スマホの continue_reading で再開し、早押しが通る。"""
    from app.cloud.service import execute_controller
    settings, states, objects = environment
    service = TournamentService(settings, states, objects)
    event = service.start(archive(), 24)

    def prepare(room: Any, value: Any) -> None:
        value["controller_enabled"] = True
        value["controller_epoch"] = 1
        room.join("one", None)
        room.join("two", None)
        room.start_question()
        room.buzz("p_1", room.round_id)
    service.change(event["id"], prepare)
    judge = SimpleNamespace(type="judge", round_id=1, correct=False)
    value, result = service.change(event["id"], lambda room, v: execute_controller(room, v, judge, 1))
    assert result.accepted and value["room"]["awaiting_resume"] is True
    # 保存されたスナップショットから復元しても待っている（インスタンスが替わっても失われない）
    restored = load_room(value["room"], service.questions(value))
    assert restored.buzz("p_2", restored.round_id).reason == "wrong_phase"

    resume = SimpleNamespace(type="continue_reading", round_id=1)
    value, accepted = service.change(event["id"], lambda room, v: execute_controller(room, v, resume, 1))
    assert accepted is True and value["room"]["awaiting_resume"] is False
    restored = load_room(value["room"], service.questions(value))
    assert restored.buzz("p_2", restored.round_id).accepted is True


def test_controller_session_rejects_when_expired_or_off(environment: Any) -> None:
    with Phone(environment) as phone:
        phone.enable()
        phone.connect_phone()
        document = phone.states.read("current")
        document["controller_enabled"] = False
        phone.states.values["current"] = document
        assert phone.client.get("/api/controller/session").status_code == 403
        document["controller_enabled"] = True
        document["expires_at"] = 1
        phone.states.values["current"] = document
        assert phone.client.get("/api/controller/session").status_code in (401, 410)
