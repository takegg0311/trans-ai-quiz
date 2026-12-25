"""Cloud Run 専用アプリ。from_environment を uvicorn --factory で起動する。"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import mimetypes
import os
import tempfile
from contextlib import asynccontextmanager
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from ..judge.router import router as judge_router
from ..llm.router import health as llm_health, predict as llm_predict
from ..protocol import (BuzzAcceptedMessage, BuzzRejectedMessage, ClientMessage, ErrorMessage,
                        JudgedMessage, WelcomeMessage)
from ..quiz import REPO_ROOT, QuizDataError
from ..room import Room
from ..web_static import html_response
from ..ws import ConnectionManager
from .archive import MAX_ZIP_BYTES, unpack
from ..controller import cookie_options, controller_state, is_allowed_operation, is_qualified
from .auth import CONTROLLER_COOKIE, COOKIE, check_origin, controller_session, issue, issue_controller, session
from .service import Settings, TournamentService, execute, execute_controller, object_name
from .snapshot import load_room
from .store import CloudStorageStore, Document, FirestoreStore, IObjectStore, IStateStore

logger = logging.getLogger(__name__)


class Login(BaseModel):
    password: str = Field(max_length=1024)


class Pairing(BaseModel):
    token: str = Field(max_length=256)


def create_app(settings: Settings, states: IStateStore, objects: IObjectStore) -> FastAPI:
    service = TournamentService(settings, states, objects)
    manager = ConnectionManager()
    # 同一プロセス内は受信順にトランザクションへ進める。
    lock = asyncio.Lock()
    sockets: dict[WebSocket, str] = {}
    last_version: dict[WebSocket, int] = {}
    deadlines: dict[WebSocket, float] = {}
    # 司会者のスマホ接続。接続ごとの epoch は deadlines と同じ形で持ち、後始末も揃える
    controller_epochs: dict[WebSocket, int] = {}
    changed = asyncio.Event()
    asset_cache: dict[str, tempfile.TemporaryDirectory] = {}
    adapter = TypeAdapter(ClientMessage)

    async def publish(value: Document) -> None:
        room = load_room(value["room"], await asyncio.to_thread(service.questions, value))
        for socket in list(sockets):
            if sockets[socket] != value["id"]:
                continue
            if socket in controller_epochs and not is_qualified(value, controller_epochs[socket]):
                # OFF にされた・別の端末に切り替わった。正解が流れ続けないよう閉じる
                await drop(socket, code=4403, reason="forbidden")
                continue
            if last_version.get(socket, -1) >= value["version"]:
                continue
            last_version[socket] = value["version"]
            if socket in controller_epochs:
                message = controller_state(room, paused=value["paused"], version=value["version"],
                                           controller_enabled=True)
            else:
                message = room.to_state_message(for_host=socket in manager.hosts).model_dump()
                message.update(paused=value["paused"], version=value["version"],
                               controller_enabled=value.get("controller_enabled", False))
            if socket in manager.hosts:
                message.update(ai_enabled=value.get("ai_enabled", False), ai_read_text=value.get("ai_context", ""))
            try:
                await socket.send_json(message)
            except (RuntimeError, WebSocketDisconnect):
                pass

    async def drop(socket: WebSocket, *, code: int, reason: str = "") -> None:
        try:
            await socket.send_json({"type": "error", "code": "forbidden",
                                    "message": "スマホの接続が無効になりました。"})
            await socket.close(code=code, reason=reason)
        except (RuntimeError, WebSocketDisconnect):
            pass
        forget(socket)

    def forget(socket: WebSocket) -> None:
        sockets.pop(socket, None)
        deadlines.pop(socket, None)
        last_version.pop(socket, None)
        controller_epochs.pop(socket, None)
        manager.hosts.discard(socket)

    async def close_ended(value: Document | None) -> None:
        for socket, event_id in list(sockets.items()):
            if (value and service.active(value) and event_id == value["id"]
                    and deadlines.get(socket, 0) > service.clock()):
                continue
            try:
                await socket.send_json({"type": "error", "code": "ended", "message": "大会は終了しました。"})
                await socket.close(code=4404)
            except (RuntimeError, WebSocketDisconnect):
                pass
            forget(socket)
            for player_id, player_socket in list(manager.players.items()):
                if player_socket is socket:
                    manager.players.pop(player_id, None)
        # 現在の大会の現在のセット以外は消す（差し替え前のセットも含む）。
        current_name = object_name(value) if value and service.active(value) else None
        for name in list(asset_cache):
            if name != current_name:
                asset_cache.pop(name).cleanup()

    async def monitor() -> None:
        next_heartbeat = 0.0
        latest = None
        while True:
            try:
                async with lock:
                    heartbeat_due = asyncio.get_running_loop().time() >= next_heartbeat
                    latest = await asyncio.to_thread(service.heartbeat if heartbeat_due else service.read)
                    if heartbeat_due:
                        next_heartbeat = asyncio.get_running_loop().time() + 2
                    await close_ended(latest)
                    if service.active(latest):
                        await publish(latest)
            except Exception:
                logger.exception("大会状態の同期に失敗しました。")
                # 保存先に接続できない場合も、既知の終了日時を越えて接続を維持しない。
                await close_ended(latest)
            try:
                await asyncio.wait_for(changed.wait(), timeout=2)
                changed.clear()
            except TimeoutError:
                pass

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        nonlocal lock, changed
        lock = asyncio.Lock()
        changed = asyncio.Event()
        loop = asyncio.get_running_loop()
        watch = states.watch("current", lambda: loop.call_soon_threadsafe(changed.set)) if hasattr(states, "watch") else None
        task = asyncio.create_task(monitor())
        yield
        if watch is not None:
            await asyncio.to_thread(watch.unsubscribe)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        for directory in asset_cache.values():
            directory.cleanup()
        asset_cache.clear()

    app = FastAPI(title="trans-ai-quiz cloud", lifespan=lifespan)
    app.state.service = service

    @app.middleware("http")
    async def protect(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        try:
            if request.url.path.startswith(("/api/", "/quiz_data/")):
                if request.method not in ("GET", "HEAD"):
                    check_origin(request, settings)
                    if request.headers.get("x-quiz-request") != "1":
                        raise HTTPException(403, "操作ヘッダーが必要です。")
                response = await call_next(request)
                response.headers["Cache-Control"] = "no-store"
                return response
            return await call_next(request)
        except HTTPException as error:
            return JSONResponse({"detail": error.detail}, status_code=error.status_code)

    async def host(request: Request) -> Document:
        credential = session(request, settings, service.clock())
        value = await asyncio.to_thread(service.read)
        return service.require(value, credential["event"])

    async def load_questions(value: Document) -> list[Any]:
        # 差し替え直後に旧ドキュメントを見たリクエストは、旧オブジェクトが消えていて NotFound になる。
        try:
            return await asyncio.to_thread(service.questions, value)
        except FileNotFoundError:
            raise HTTPException(404, "問題データが見つかりません。") from None

    async def setup(request: Request) -> None:
        credential = session(request, settings, service.clock())
        if credential["event"] != "setup":
            raise HTTPException(403, "新しい大会を開始するには再認証してください。")

    def set_cookie(response: Response, value: Document | None) -> None:
        event_id = value["id"] if service.active(value) else "setup"
        until = value["expires_at"] if service.active(value) else service.clock() + 600
        response.set_cookie(COOKIE, issue(settings, event_id, until), httponly=True,
                            secure=settings.secure_cookie, samesite="strict",
                            max_age=max(1, int(until - service.clock())), path="/")

    async def controller_credential(request: Request) -> tuple[dict[str, Any], Document]:
        """スマホの Cookie が今も有効か。OFF・epoch の食い違い・期限切れは拒否する。"""
        credential = controller_session(request, settings, service.clock())
        value = await asyncio.to_thread(service.read)
        value = service.require(value, credential["event"])
        if not is_qualified(value, credential["epoch"]):
            raise HTTPException(403, "スマホの接続が無効です。大会設定の QR から接続し直してください。")
        return credential, value

    @app.exception_handler(QuizDataError)
    async def invalid_quiz(request: Request, error: QuizDataError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=422)

    @app.get("/api/health")
    async def healthz() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/api/cloud")
    async def cloud_info() -> dict[str, object]:
        return {"cloud": True, "max_zip_bytes": MAX_ZIP_BYTES}

    @app.post("/api/session")
    async def login(body: Login, request: Request, response: Response) -> dict[str, bool]:
        # Cloud Run の ingress 経路で付与された接続元を利用。任意の XFF は信用しない。
        address = request.client.host if request.client else "unknown"
        await asyncio.to_thread(service.check_password, body.password, address)
        value = await asyncio.to_thread(service.read)
        set_cookie(response, value)
        return {"active": service.active(value)}

    @app.get("/api/session")
    async def session_info(request: Request) -> dict[str, object]:
        value = await host(request)
        return {"active": True, "id": value["id"], "expires_at": value["expires_at"]}

    @app.post("/api/controller/pairing")
    async def controller_pairing(request: Request) -> dict[str, object]:
        value = await host(request)
        async with lock:
            token, expires_at = await asyncio.to_thread(service.issue_pairing, value["id"])
        return {"url": f"{settings.public_url.rstrip('/')}/controller?pair={token}", "expires_at": expires_at}

    @app.post("/api/controller/session")
    async def controller_pair(body: Pairing, response: Response) -> dict[str, object]:
        value = await asyncio.to_thread(service.read)
        if not service.active(value):
            raise HTTPException(410, "大会は終了しています。")
        async with lock:
            epoch, expires_at = await asyncio.to_thread(service.pair_controller, value["id"], body.token)
            response.set_cookie(CONTROLLER_COOKIE, issue_controller(settings, value["id"], epoch, expires_at),
                                **cookie_options(secure=settings.secure_cookie,
                                                 max_age=int(expires_at - service.clock())))
            # 前の端末をすぐ締め出す（監視ループを待たない）
            await publish(await asyncio.to_thread(service.read))
        return {"active": True, "expires_at": expires_at}

    @app.get("/api/controller/session")
    async def controller_session_info(request: Request) -> dict[str, object]:
        _, value = await controller_credential(request)
        return {"active": True, "id": value["id"], "expires_at": value["expires_at"]}

    async def receive_zip(request: Request) -> bytes:
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > MAX_ZIP_BYTES:
                raise HTTPException(413, "ZIP は24 MiB以下にしてください。")
            data.extend(chunk)
        return bytes(data)

    @app.post("/api/tournament", dependencies=[Depends(setup)])
    async def start(request: Request, response: Response, hours: float = 24) -> dict[str, object]:
        data = await receive_zip(request)
        async with lock:
            value = await asyncio.to_thread(service.start, data, hours)
            await close_ended(value)
        set_cookie(response, value)
        return {"id": value["id"], "expires_at": value["expires_at"]}

    @app.post("/api/tournament/questions")
    async def replace_questions(request: Request) -> dict[str, int]:
        value = await host(request)
        data = await receive_zip(request)
        # 24 MiB の検証・保存はロックの外で行い、出題中の操作を止めない。
        prepared = await asyncio.to_thread(service.prepare_replacement, value["id"], data)
        async with lock:
            # 確定しなかった場合の新オブジェクトの削除は service 側で行う。
            committed = await asyncio.to_thread(service.replace_questions, value["id"], prepared)
            await publish(committed)
        return {"question_count": len(prepared.questions)}

    @app.post("/api/tournament/end")
    async def end(request: Request, response: Response) -> dict[str, bool]:
        value = await host(request)
        async with lock:
            ended = await asyncio.to_thread(service.end, value["id"])
            await close_ended(ended)
        response.delete_cookie(COOKIE, path="/")
        return {"ended": True}

    @app.get("/api/room")
    async def room_info(request: Request) -> dict[str, object]:
        value = await host(request)
        questions = await load_questions(value)
        return {"join_url": f"{settings.public_url.rstrip('/')}/player?event={value['id']}&key={value['join_key']}",
                "question_count": len(questions), "expires_at": value["expires_at"]}

    @app.get("/api/questions")
    async def questions(request: Request) -> list[dict[str, object]]:
        value = await host(request)
        items = await load_questions(value)
        return [{"id": q.id, "text": q.text, "answers": q.answers,
                 "audio_url": q.audio_url(), "lab_url": q.lab_url(), "has_audio": q.has_audio,
                 "batch": q.batch, "seq": q.seq} for q in items]

    @app.get("/quiz_data/{path:path}")
    async def quiz_file(path: str, request: Request) -> FileResponse:
        value = await host(request)
        event_id = value["id"]
        # 音声/LAB のみ配信。CSV・txt等の一括取得口は設けない。
        items = await load_questions(value)
        allowed = {p for q in items for p in (q.wav, q.lab) if p}
        if path not in allowed:
            raise HTTPException(404, "ファイルがありません。")
        # キャッシュと取得先は、最初に読んだドキュメントのセット名で固定する。
        name = object_name(value)
        async with lock:
            if name not in asset_cache:
                directory = tempfile.TemporaryDirectory(prefix="quiz-assets-")
                try:
                    data = await asyncio.to_thread(objects.get, name)
                    await asyncio.to_thread(unpack, data, Path(directory.name))
                    asset_cache[name] = directory
                except FileNotFoundError:
                    # 差し替え直後に旧ドキュメントを見たリクエスト。
                    directory.cleanup()
                    raise HTTPException(404, "ファイルがありません。")
                except Exception:
                    directory.cleanup()
                    raise
            # 展開中に終了・差し替えがあった場合も拒否する（旧セットの内容を返さない）。
            latest = service.require(await asyncio.to_thread(service.read), event_id)
            if object_name(latest) != name:
                raise HTTPException(404, "ファイルがありません。")
            return FileResponse(Path(asset_cache[name].name) / path,
                                media_type=mimetypes.guess_type(path)[0])

    ai_router = APIRouter(dependencies=[Depends(host)])
    ai_router.add_api_route("/api/llm/health", llm_health, methods=["GET"])
    ai_router.add_api_route("/api/llm/predict", llm_predict, methods=["POST"])
    app.include_router(ai_router)
    app.include_router(judge_router, dependencies=[Depends(host)])

    @app.websocket("/ws")
    async def websocket(socket: WebSocket) -> None:
        player_id: str | None = None
        # welcome で返したトークン。参加済み接続からの名前変更用の再 join で本人確認に使う
        player_token: str | None = None
        connection_id = os.urandom(16).hex()
        event_id = ""
        is_host = False
        # 司会者のスマホ。資格は接続時・各操作のトランザクション内・publish の 3 か所で確かめる
        controller_epoch: int | None = None
        try:
            check_origin(socket, settings)
            async with lock:
                value = await asyncio.to_thread(service.read)
                event_id = socket.query_params.get("event", "")
                if socket.query_params.get("role") == "host":
                    credential = session(socket, settings, service.clock())
                    event_id = credential["event"]
                    is_host = True
                elif socket.query_params.get("role") == "controller":
                    credential = controller_session(socket, settings, service.clock())
                    event_id = credential["event"]
                    controller_epoch = credential["epoch"]
                value = service.require(value, event_id)
                if controller_epoch is not None and not is_qualified(value, controller_epoch):
                    raise HTTPException(403, "スマホの接続が無効です。")
                if not is_host and controller_epoch is None \
                        and not secrets_equal(socket.query_params.get("key", ""), value["join_key"]):
                    raise HTTPException(403, "参加 URL が無効です。")
                await socket.accept()
                sockets[socket] = event_id
                deadlines[socket] = value["expires_at"]
                if controller_epoch is not None:
                    controller_epochs[socket] = controller_epoch
                    last_version[socket] = value["version"]
                    await manager.send(socket, WelcomeMessage(player_id="controller", token="", role="controller"))
                    room = load_room(value["room"], await asyncio.to_thread(service.questions, value))
                    await socket.send_json(controller_state(room, paused=value["paused"],
                                                            version=value["version"], controller_enabled=True))
            while True:
                raw = await socket.receive_text()
                if len(raw) > 65536:
                    raise HTTPException(413, "メッセージが大きすぎます。")
                try:
                    message = adapter.validate_json(raw)
                    if controller_epoch is not None and not is_allowed_operation(message.type):
                        raise HTTPException(403, "この操作はスマホからは行えません。")
                    # 出題者からの join は拒否。参加済み回答者は本人トークン付きの再 join（名前変更）だけ通す
                    if message.type == "join" and is_host:
                        raise HTTPException(409, "この接続は参加済みです。")
                    if message.type == "join" and player_id is not None:
                        token = message.token or ""
                        if player_token is None or not secrets_equal(token, player_token):
                            raise HTTPException(409, "この接続は参加済みです。")
                    if message.type == "host_hello" and not is_host:
                        raise HTTPException(403, "主催者認証が必要です。")
                    async with lock:
                        def operation(room: Room, document: Document) -> Any:
                            if player_id and message.type == "buzz":
                                if document.get("connections", {}).get(player_id) != connection_id:
                                    raise HTTPException(403, "新しい接続へ切り替わっています。")
                            # 別タブが接続を奪った後に、古いタブから名前変更で奪い返さない
                            if player_id and message.type == "join":
                                if document.get("connections", {}).get(player_id) != connection_id:
                                    raise HTTPException(409, "この接続は参加済みです。")
                            if controller_epoch is not None:
                                return execute_controller(room, document, message, controller_epoch)
                            result = execute(room, document, message, player_id, is_host)
                            if message.type == "join":
                                document.setdefault("connections", {})[result.id] = connection_id
                            return result
                        value, result = await asyncio.to_thread(service.change, event_id, operation,
                            take_over=is_host and message.type == "host_hello")
                        if message.type == "join":
                            player_id = result.id
                            player_token = result.token
                            manager.players[player_id] = socket
                            await manager.send(socket, WelcomeMessage(player_id=result.id, token=result.token, role="player"))
                        elif message.type == "host_hello":
                            manager.hosts.add(socket)
                            await manager.send(socket, WelcomeMessage(player_id="host", token="", role="host"))
                        elif message.type in ("buzz", "ai_buzz"):
                            if result.accepted:
                                room = load_room(value["room"], service.questions(value))
                                await manager.broadcast_raw(BuzzAcceptedMessage(round_id=room.round_id,
                                    player_id=result.player.id, name=room.display_names()[result.player.id]))
                            else:
                                await manager.send(socket, BuzzRejectedMessage(round_id=message.round_id,
                                    reason=result.reason or "wrong_phase"))
                        elif message.type == "judge" and result.accepted and result.player_id is not None:
                            # SE は出題者接続にだけ送り、room_state より先に届ける
                            judged = JudgedMessage(round_id=message.round_id, player_id=result.player_id,
                                                   correct=result.correct)
                            for host_socket in list(manager.hosts):
                                await manager.send(host_socket, judged)
                        await publish(value)
                except ValidationError:
                    await manager.send(socket, ErrorMessage(code="invalid_message", message="メッセージの形式が不正です。"))
                except HTTPException as error:
                    code = "ended" if error.status_code == 410 else "forbidden" if error.status_code in (401, 403) else "invalid_operation"
                    await manager.send(socket, ErrorMessage(code=code, message=str(error.detail)))
                    if code == "ended":
                        await socket.close(code=4404)
                        break
                except Exception:
                    logger.exception("大会操作を保存できませんでした。")
                    await manager.send(socket, ErrorMessage(code="storage_unavailable", message="保存できませんでした。再接続してください。"))
                    await socket.close(code=1011)
                    break
        except HTTPException as error:
            await socket.close(code=4404 if error.status_code == 410 else 4403)
        except WebSocketDisconnect:
            pass
        finally:
            forget(socket)
            if player_id:
                if manager.players.get(player_id) is socket:
                    manager.players.pop(player_id, None)
                try:
                    async with lock:
                        def disconnect(room: Room, document: Document) -> None:
                            if document.get("connections", {}).get(player_id) == connection_id:
                                room.disconnect(player_id)
                        value, _ = await asyncio.to_thread(service.change, event_id, disconnect)
                        await publish(value)
                except Exception:
                    pass

    dist = REPO_ROOT / "web" / "dist"
    if dist.is_dir():
        @app.get("/")
        @app.get("/host")
        async def host_page() -> FileResponse:
            return html_response(dist / "host.html")

        if (dist / "controller.html").is_file():
            @app.get("/controller")
            async def controller_page() -> FileResponse:
                return html_response(dist / "controller.html")

        @app.get("/player")
        async def player_page() -> FileResponse:
            return html_response(dist / "player.html")

        # 静的配信はビルド資産のみに限定し、別の HTML への迂回を作らない。
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")
    sound = REPO_ROOT / "sound"
    if sound.is_dir():
        app.mount("/sound", StaticFiles(directory=sound), name="sound")
    return app


def secrets_equal(first: str, second: str) -> bool:
    import secrets
    return secrets.compare_digest(first, second)


def from_environment() -> FastAPI:
    settings = Settings(password=os.environ["QUIZ_HOST_PASSWORD"],
                        session_secret=os.environ["QUIZ_SESSION_SECRET"],
                        public_url=os.environ["QUIZ_PUBLIC_URL"].rstrip("/"),
                        project=os.getenv("GOOGLE_CLOUD_PROJECT"),
                        bucket=os.environ["QUIZ_BUCKET"],
                        collection=os.getenv("QUIZ_COLLECTION", "quiz"),
                        database=os.getenv("QUIZ_DATABASE", "(default)"))
    return create_app(settings, FirestoreStore(settings.project, settings.collection, settings.database),
                      CloudStorageStore(settings.project, settings.bucket))
