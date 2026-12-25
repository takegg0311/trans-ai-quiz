"""WebSocket エンドポイント。接続の管理とメッセージの振り分け。

状態遷移そのものは room.py が持ち、ここは「誰が送ってよいメッセージか」の
検証と送信を担当する。

回答者が起こせる遷移は buzz ひとつだけで、他はすべて host_token で弾く。
同一 LAN のクローズドな利用が前提なので、認証は起動時に生成した
host_token 1 本で足りる。オープンネットワークへ出す段になったら見直す。
"""

from __future__ import annotations

import json
import logging

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import TypeAdapter, ValidationError
from starlette.websockets import WebSocketState

from .protocol import (
    AiAnswerView,
    BuzzAcceptedMessage,
    BuzzRejectedMessage,
    ClientMessage,
    ErrorMessage,
    JudgedMessage,
    WelcomeMessage,
)
from .controller import controller_state, is_allowed_operation
from .local_controller import LocalController
from .room import Room

logger = logging.getLogger(__name__)

router = APIRouter()

_client_message_adapter: TypeAdapter[ClientMessage] = TypeAdapter(ClientMessage)


class ConnectionManager:
    """接続中のクライアントを保持し、ブロードキャストする。

    出題者と回答者で送る内容が違う（問題文と正解は出題者だけ）ため、
    別々に持つ。
    """

    def __init__(self, controller: LocalController | None = None) -> None:
        # player_id -> WebSocket
        self.players: dict[str, WebSocket] = {}
        self.hosts: set[WebSocket] = set()
        # 司会者のスマホ。judged は hosts にだけ送るので、hosts には入れない
        self.controllers: set[WebSocket] = set()
        self.controller = controller if controller is not None else LocalController()

    async def close_controllers(self, code: int = 4403) -> None:
        """スマホ接続を閉じる。OFF にしたとき・別の端末がペアリングしたとき。

        ローカル版は 1 プロセスなので、クラウド版のような監視ループは要らない。
        """
        for websocket in list(self.controllers):
            self.controllers.discard(websocket)
            if websocket.client_state is WebSocketState.CONNECTED:
                try:
                    await websocket.send_text(
                        ErrorMessage(
                            code="forbidden", message="スマホの接続が無効になりました。"
                        ).model_dump_json()
                    )
                    await websocket.close(code=code, reason="forbidden")
                except (WebSocketDisconnect, RuntimeError):
                    logger.debug("スマホ接続は切断済みでした", exc_info=True)

    async def send(self, websocket: WebSocket, message: object) -> None:
        """1 件送る。切断済みなら黙って捨てる。"""
        if websocket.client_state is not WebSocketState.CONNECTED:
            return
        try:
            await websocket.send_text(message.model_dump_json())  # type: ignore[attr-defined]
        except (WebSocketDisconnect, RuntimeError):
            # 送信中に切れることは普通に起きる。ここで落とさない
            logger.debug("送信先が切断済みでした", exc_info=True)

    async def send_dict(self, websocket: WebSocket, message: dict[str, object]) -> None:
        if websocket.client_state is not WebSocketState.CONNECTED:
            return
        try:
            await websocket.send_text(json.dumps(message))
        except (WebSocketDisconnect, RuntimeError):
            logger.debug("送信先が切断済みでした", exc_info=True)

    async def broadcast_state(self, room: Room) -> None:
        """全員へ現在の状態を送る。

        差分ではなく丸ごと送るので、受け取った側は上書きするだけでよい。
        """
        # 出題者にだけ、スマホ操作が ON かを載せる（クラウド版の room_state と同じキー）
        host_message = room.to_state_message(for_host=True).model_dump()
        host_message["controller_enabled"] = self.controller.enabled
        player_message = room.to_state_message(for_host=False)

        for websocket in list(self.hosts):
            await self.send_dict(websocket, host_message)
        if self.controllers:
            phone_message = controller_state(
                room, paused=False, version=0, controller_enabled=True
            )
            for websocket in list(self.controllers):
                await self.send_dict(websocket, phone_message)
        for websocket in list(self.players.values()):
            await self.send(websocket, player_message)

    async def broadcast_raw(self, message: object) -> None:
        """同じ内容を全員へ送る。buzz_accepted のように区別が要らないもの用。"""
        for websocket in list(self.hosts):
            await self.send(websocket, message)
        for websocket in list(self.players.values()):
            await self.send(websocket, message)


def _get_room(websocket: WebSocket) -> Room | None:
    """ルームを返す。出題データを読めていない場合は None。

    main.py が questions.csv の検証に失敗した場合、サーバは LLM 中継のために
    起動を続けるがルームは作らない。その状態で早押しを受け付けると
    問題 0 件のまま遊べてしまうため、接続の時点で閉じる。
    """
    return websocket.app.state.room


def _get_manager(websocket: WebSocket) -> ConnectionManager:
    return websocket.app.state.connections


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    await websocket.accept()

    room = _get_room(websocket)
    if room is None:
        await websocket.close(code=1011, reason="quiz data unavailable")
        return

    manager = _get_manager(websocket)
    host_token: str = websocket.app.state.host_token
    controller: LocalController = manager.controller

    # この接続の素性。最初の join / host_hello で決まる
    player_id: str | None = None
    is_host = False
    # スマホ接続の Cookie の epoch。None ならスマホではない
    controller_epoch: int | None = None

    if websocket.query_params.get("role") == "controller":
        # accept の後で閉じる。accept 前に閉じるとブラウザには 1006 として届き、
        # useConnection が再接続を続ける（4403 / 4404 だけが終わりとして扱われる）
        try:
            controller_epoch = controller.credential(websocket)["epoch"]
        except HTTPException:
            await websocket.close(code=4403, reason="forbidden")
            return
        manager.controllers.add(websocket)
        await manager.send(
            websocket, WelcomeMessage(player_id="controller", token="", role="controller")
        )
        await manager.send_dict(
            websocket,
            controller_state(room, paused=False, version=0, controller_enabled=True),
        )

    try:
        while True:
            raw = await websocket.receive_text()

            try:
                message = _client_message_adapter.validate_json(raw)
            except ValidationError:
                await manager.send(
                    websocket,
                    ErrorMessage(code="invalid_message", message="メッセージの形式が不正です。"),
                )
                continue

            if controller_epoch is not None:
                # スマホは許可された操作だけ。資格は各操作の直前にも確かめる
                # （OFF や別の端末への切り替えを、接続の寿命に頼らず止める）
                if not is_allowed_operation(message.type) or not controller.qualified(
                    controller_epoch
                ):
                    await _deny(manager, websocket)
                    continue

            match message.type:
                case "join":
                    player = room.join(message.name, message.token)
                    player_id = player.id
                    is_host = False
                    manager.players[player.id] = websocket
                    await manager.send(
                        websocket,
                        WelcomeMessage(player_id=player.id, token=player.token, role="player"),
                    )
                    await manager.broadcast_state(room)

                case "host_hello":
                    if message.host_token != host_token:
                        await manager.send(
                            websocket,
                            ErrorMessage(code="forbidden", message="出題者用トークンが違います。"),
                        )
                        continue
                    is_host = True
                    manager.hosts.add(websocket)
                    await manager.send(
                        websocket,
                        WelcomeMessage(player_id="host", token=host_token, role="host"),
                    )
                    await manager.broadcast_state(room)

                case "buzz":
                    if player_id is None:
                        await manager.send(
                            websocket,
                            ErrorMessage(code="not_joined", message="先に参加してください。"),
                        )
                        continue

                    # 判定は同期的に完了する。詳細は Room.buzz のコメントを参照
                    result = room.buzz(player_id, message.round_id)

                    if not result.accepted or result.player is None:
                        await manager.send(
                            websocket,
                            BuzzRejectedMessage(
                                round_id=message.round_id,
                                reason=result.reason or "wrong_phase",
                            ),
                        )
                        continue

                    # 音声停止のレイテンシに直結するので、状態の組み立てを待たず先に送る
                    display_name = room.display_names().get(
                        result.player.id, result.player.name
                    )
                    await manager.broadcast_raw(
                        BuzzAcceptedMessage(
                            round_id=room.round_id,
                            player_id=result.player.id,
                            name=display_name,
                        )
                    )
                    await manager.broadcast_state(room)

                case "start_question":
                    if not _require_host(is_host or controller_epoch is not None):
                        await _deny(manager, websocket)
                        continue
                    # 二重クリックや別タブによる、出題中の問題の差し替え（1 問の消費）を防ぐ。
                    # スマホの「出題」の二度押しもここで止まる。出題者の接続にも掛ける
                    if room.phase not in ("idle", "result"):
                        await manager.send(
                            websocket,
                            ErrorMessage(
                                code="invalid_operation",
                                message="現在の問題を終了してください。",
                            ),
                        )
                        continue
                    if room.start_question(message.question_id) is None:
                        await manager.send(
                            websocket,
                            ErrorMessage(code="no_question", message="出題できる問題がありません。"),
                        )
                        continue
                    await manager.broadcast_state(room)

                case "reading_ended":
                    if not _require_host(is_host or controller_epoch is not None):
                        await _deny(manager, websocket)
                        continue
                    if room.reading_ended(message.round_id):
                        await manager.broadcast_state(room)

                case "time_up":
                    if not _require_host(is_host or controller_epoch is not None):
                        await _deny(manager, websocket)
                        continue
                    if room.time_up(message.round_id):
                        await manager.broadcast_state(room)

                case "ai_join":
                    # AI の登録は出題者フロントからのみ。回答者が勝手に
                    # AI を増やせると、投影の一覧が荒れる
                    if not _require_host(is_host or controller_epoch is not None):
                        await _deny(manager, websocket)
                        continue
                    room.join_ai(message.name)
                    await manager.broadcast_state(room)

                case "ai_buzz":
                    # AI の早押しは出題者フロントからのみ。Jev の判定は
                    # 文字位置を持つ出題者フロントで行っている
                    if not _require_host(is_host or controller_epoch is not None):
                        await _deny(manager, websocket)
                        continue

                    ai = room.ai_player()
                    if ai is None:
                        await manager.send(
                            websocket,
                            ErrorMessage(
                                code="not_joined", message="AI が参加していません。"
                            ),
                        )
                        continue

                    # 判定は Room.buzz に委ねる。排他も locked_out も人間と同じ
                    result = room.buzz(ai.id, message.round_id)

                    if not result.accepted or result.player is None:
                        await manager.send(
                            websocket,
                            BuzzRejectedMessage(
                                round_id=message.round_id,
                                reason=result.reason or "wrong_phase",
                            ),
                        )
                        continue

                    display_name = room.display_names().get(
                        result.player.id, result.player.name
                    )
                    await manager.broadcast_raw(
                        BuzzAcceptedMessage(
                            round_id=room.round_id,
                            player_id=result.player.id,
                            name=display_name,
                        )
                    )
                    await manager.broadcast_state(room)

                case "ai_answer":
                    if not _require_host(is_host or controller_epoch is not None):
                        await _deny(manager, websocket)
                        continue
                    # 受け取っても phase は変えない。判定は出題者が
                    # judge を押したときに行う
                    if room.set_ai_answer(
                        message.round_id,
                        AiAnswerView(
                            answer=message.answer,
                            reason=message.reason,
                            models=message.models,
                            read_text=message.read_text,
                        ),
                    ):
                        await manager.broadcast_state(room)

                case "check":
                    if not _require_host(is_host or controller_epoch is not None):
                        await _deny(manager, websocket)
                        continue
                    if room.check(message.round_id):
                        await manager.broadcast_state(room)

                case "judge":
                    if not _require_host(is_host or controller_epoch is not None):
                        await _deny(manager, websocket)
                        continue
                    # 継続（buzzed からの不正解）では judge の後に buzzed が空になる
                    # ので、判定の対象は呼ぶ前に控える
                    target = room.buzzed
                    if room.judge(message.round_id, message.correct):
                        if target is not None:
                            # SE は投影（出題者接続）だけで鳴らす。回答者や
                            # 物理ボタン中継器へは送らないので broadcast_raw は使わない。
                            judged = JudgedMessage(
                                round_id=room.round_id,
                                player_id=target.id,
                                correct=message.correct,
                            )
                            for host_socket in list(manager.hosts):
                                await manager.send(host_socket, judged)
                        await manager.broadcast_state(room)

                case "continue_reading":
                    if not _require_host(is_host or controller_epoch is not None):
                        await _deny(manager, websocket)
                        continue
                    if room.continue_reading(message.round_id):
                        await manager.broadcast_state(room)

                case "release":
                    if not _require_host(is_host or controller_epoch is not None):
                        await _deny(manager, websocket)
                        continue
                    if room.release(message.round_id):
                        await manager.broadcast_state(room)

                case "next":
                    if not _require_host(is_host or controller_epoch is not None):
                        await _deny(manager, websocket)
                        continue
                    if room.phase not in ("result", "timeUp"):
                        await manager.send(
                            websocket,
                            ErrorMessage(
                                code="invalid_operation",
                                message="現在の問題を終了してください。",
                            ),
                        )
                        continue
                    room.next_question()
                    await manager.broadcast_state(room)

                case "controller_toggle":
                    # スマホ操作の ON/OFF は出題者（投影）だけ。スマホからは送れない
                    if not is_host:
                        await _deny(manager, websocket)
                        continue
                    reason = controller.toggle(message.enabled, room.phase)
                    if reason is not None:
                        await manager.send(
                            websocket,
                            ErrorMessage(code="invalid_operation", message=reason),
                        )
                        continue
                    if not message.enabled:
                        await manager.close_controllers()
                    await manager.broadcast_state(room)

    except WebSocketDisconnect:
        pass
    finally:
        if is_host:
            manager.hosts.discard(websocket)
        manager.controllers.discard(websocket)
        if player_id is not None:
            # 同じ player_id で新しい接続に差し替わっている場合は消さない
            if manager.players.get(player_id) is websocket:
                del manager.players[player_id]
            room.disconnect(player_id)
            await manager.broadcast_state(room)


def _require_host(is_host: bool) -> bool:
    return is_host


async def _deny(manager: ConnectionManager, websocket: WebSocket) -> None:
    await manager.send(
        websocket,
        ErrorMessage(code="forbidden", message="この操作は出題者のみ行えます。"),
    )
