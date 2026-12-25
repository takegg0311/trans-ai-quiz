"""大会単位の状態遷移。外部保存の確定前にはクライアントへ配信しない。"""
from __future__ import annotations

import copy
import hashlib
import json
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeVar

from fastapi import HTTPException

from ..controller import (
    is_allowed_operation,
    is_qualified,
    new_pairing_token,
    pairing_record,
    verify_pairing,
)
from ..protocol import AiAnswerView
from ..quiz import Question
from ..room import BuzzResult, Room
from .archive import validate
from .snapshot import dump_room, load_room
from .store import Document, IObjectStore, IStateStore

T = TypeVar("T")
LEASE_SECONDS = 15
MAX_PLAYERS = 20
MAX_STATE_BYTES = 800_000
MAX_SET_RETRIES = 3


@dataclass(frozen=True)
class Settings:
    password: str
    session_secret: str
    public_url: str
    project: str | None = None
    bucket: str = ""
    collection: str = "quiz"
    database: str = "(default)"
    secure_cookie: bool = True

    def __post_init__(self) -> None:
        if not self.password or len(self.session_secret) < 32:
            raise ValueError("主催者パスワードと32文字以上のセッション署名鍵が必要です。")
        if self.secure_cookie and not self.public_url.startswith("https://"):
            raise ValueError("公開URLには https:// が必要です。")
        from urllib.parse import urlsplit
        url = urlsplit(self.public_url)
        if url.path not in ("", "/") or url.query or url.fragment or url.username:
            raise ValueError("公開URLにはオリジンだけを指定してください。")


class SetNotLoaded(Exception):
    """トランザクション内で、読んだドキュメントの問題セットがキャッシュに無いことを知らせる。"""


@dataclass(frozen=True)
class JudgeResult:
    """judge の結果。judged の送信先と回答者を、呼び出し側へ返す。"""

    accepted: bool
    # 呼び出した時点で判定の対象になった回答者。居なければ None
    player_id: str | None = None
    correct: bool = False


@dataclass(frozen=True)
class PreparedSet:
    set_id: str
    name: str
    questions: list[Question]


def object_name(value: Document) -> str:
    """大会ドキュメントが指す問題ZIPのオブジェクト名。quiz_set が無ければ従来の名前。"""
    set_id = value.get("quiz_set")
    if set_id:
        return f"{value['id']}/questions-{set_id}.zip"
    return f"{value['id']}/questions.zip"


class TournamentService:
    def __init__(self, settings: Settings, states: IStateStore, objects: IObjectStore,
                 clock: Callable[[], float] = time.time) -> None:
        self.settings = settings
        self.states = states
        self.objects = objects
        self.clock = clock
        self.owner = secrets.token_urlsafe(24)
        self._questions: dict[str, list[Question]] = {}

    def active(self, value: Document | None) -> bool:
        return bool(value and value["status"] == "active" and value["expires_at"] > self.clock())

    def read(self) -> Document | None:
        return self.states.read("current")

    def require(self, value: Document | None, event_id: str) -> Document:
        if not self.active(value) or value["id"] != event_id:
            raise HTTPException(410, "大会は終了しています。")
        return value

    def questions(self, value: Document) -> list[Question]:
        # キャッシュはセット（ZIPのオブジェクト名）単位。差し替え後の旧セットを返さない。
        name = object_name(value)
        loaded = self._questions.get(name)
        if loaded is None:
            loaded = validate(self.objects.get(name))
            self._questions = {name: loaded}
        return loaded

    def start(self, data: bytes, hours: float) -> Document:
        import math
        if not math.isfinite(hours) or not 0 < hours <= 168:
            raise HTTPException(422, "開催時間は0時間超、168時間以下で指定してください。")
        questions = validate(data)
        event_id = secrets.token_urlsafe(24)
        name = f"{event_id}/questions.zip"
        self.objects.put(name, data)
        try:
            def create(old: Document | None) -> tuple[Document, Document]:
                if self.active(old):
                    raise HTTPException(409, "既に大会を開催しています。再認証して復帰してください。")
                now = self.clock()
                value = {"id": event_id, "status": "active", "started_at": now,
                         "expires_at": now + hours * 3600, "join_key": secrets.token_urlsafe(24),
                         "version": (old or {}).get("version", 0) + 1,
                         "room": dump_room(Room(questions)), "paused": False,
                         "ai_enabled": False, "ai_context": "",
                         "controller_enabled": False, "controller_epoch": 0,
                         "controller_pairing": None,
                         "owner": self.owner, "lease_until": now + LEASE_SECONDS}
                return value, value
            result = self.states.update("current", create)
        except Exception:
            # トランザクション応答喪失時に、実際には確定したデータを消さない。
            committed = self.read()
            if not committed or committed.get("id") != event_id:
                self.objects.delete(name)
            raise
        self._questions = {name: questions}
        return result

    def prepare_replacement(self, event_id: str, data: bytes) -> PreparedSet:
        """ZIPの検証と別名での保存。ロックの外で行う（受付条件は replace_questions の中で判定する）。"""
        questions = validate(data)
        set_id = secrets.token_urlsafe(12)
        # GCS は同名に上書きできない（if_generation_match=0）。上書き案は途中失敗で旧セットも失うので採らない。
        name = object_name({"id": event_id, "quiz_set": set_id})
        self.objects.put(name, data)
        return PreparedSet(set_id, name, questions)

    def replace_questions(self, event_id: str, prepared: PreparedSet) -> Document:
        """大会（参加者・URL・期限）を保ったまま、問題セットを切り替える。"""
        def apply(current: Document | None) -> tuple[Document, tuple[Document, str]]:
            value = copy.deepcopy(self.require(current, event_id))
            # 他の変更系と同じく先に lease を更新・引き継ぎしてから受付条件を判定する。
            self._take_over(value)
            if value["paused"] or value["room"]["phase"] not in ("idle", "result", "timeUp"):
                raise HTTPException(409, "現在の問題を終了してから差し替えてください。")
            # 削除対象は競合時に正しくなるよう、この中で見た previous から決める。
            previous = object_name(value)
            old = value["room"]
            room = dump_room(Room(prepared.questions))
            room["players"] = [{**player, "locked_out": False} for player in old["players"]]
            room["next_player_number"] = old["next_player_number"]
            # フロントのラウンド単位の状態（AI 判定・一周完了モーダルの閉じた記憶）を捨てさせる。
            room["round_id"] = old["round_id"] + 1
            value["room"] = room
            value["quiz_set"] = prepared.set_id
            value["ai_context"] = ""
            value["version"] += 1
            return value, (value, previous)
        try:
            result, previous = self.states.update("current", apply)
        except Exception:
            # 応答喪失時に確定していたら消さない。自分が保存した名前だけを消す。
            committed = self.read()
            if not committed or committed.get("quiz_set") != prepared.set_id:
                self._discard(prepared.name)
            raise
        self._questions = {prepared.name: prepared.questions}
        if previous != prepared.name:
            self._discard(previous)
        return result

    def _discard(self, name: str) -> None:
        try:
            self.objects.delete(name)
        except Exception:
            import logging
            logging.getLogger(__name__).warning("問題データの削除を再試行してください。")

    def change(self, event_id: str, operation: Callable[[Room, Document], T],
               *, take_over: bool = False) -> tuple[Document, T]:
        # 認可・期限は必ず下のトランザクションで検証する。問題セットは差し替えられうるので、
        # GCS の取得は外で行い、apply の中ではキャッシュにあるかだけ確かめる（再実行されるため）。
        for _ in range(MAX_SET_RETRIES):
            self.questions(self.require(self.read(), event_id))

            def apply(current: Document | None) -> tuple[Document, tuple[Document, T]]:
                value = copy.deepcopy(self.require(current, event_id))
                loaded = self._questions.get(object_name(value))
                if loaded is None:
                    raise SetNotLoaded
                self._take_over(value, force=take_over)
                room = load_room(value["room"], loaded)
                result = operation(room, value)
                if isinstance(result, BuzzResult) and not result.accepted:
                    # 押し負けは状態を変えない。20人競合時の不要な保存・配信を避ける。
                    return current, (current, result)
                value["room"] = dump_room(room)
                value["version"] += 1
                if len(json.dumps(value, ensure_ascii=False).encode()) > MAX_STATE_BYTES:
                    raise HTTPException(413, "大会状態の保存容量を超えました。")
                return value, (value, result)

            try:
                return self.states.update("current", apply)
            except SetNotLoaded:
                continue
        # HTTPException 以外にして、WebSocket 側の既存の except Exception に拾わせる。
        raise RuntimeError("問題セットの切り替えに追従できませんでした。")

    def issue_pairing(self, event_id: str) -> tuple[str, float]:
        """スマホ接続用の使い捨てトークンを発行する。ドキュメントにはハッシュと失効時刻だけを残す。

        発行しただけでは controller_epoch を上げない。新しい端末がつながるまで、
        今の端末を切らないため。
        """
        token = new_pairing_token()
        record = pairing_record(token, self.clock())

        def issue(room: Room, value: Document) -> None:
            if not value.get("controller_enabled"):
                raise HTTPException(409, "スマホ操作が OFF です。")
            value["controller_pairing"] = record
        self.change(event_id, issue)
        return token, record["expires_at"]

    def pair_controller(self, event_id: str, token: str) -> tuple[int, float]:
        """トークンをスマホ用 Cookie の資格（epoch と期限）に引き換える。

        トークンは使った時点で無効にする。接続できるスマホは常に 1 台なので、
        成功のたびに controller_epoch を +1 し、前の端末を締め出す。
        """
        def pair(room: Room, value: Document) -> tuple[int, float]:
            if not value.get("controller_enabled"):
                raise HTTPException(403, "スマホ操作が OFF です。")
            if not verify_pairing(value.get("controller_pairing"), token, self.clock()):
                raise HTTPException(403, "接続用の QR が無効です。大会設定から発行し直してください。")
            value["controller_pairing"] = None
            value["controller_epoch"] = value.get("controller_epoch", 0) + 1
            return value["controller_epoch"], value["expires_at"]
        _, result = self.change(event_id, pair)
        return result

    def _take_over(self, value: Document, *, force: bool = False) -> None:
        now = self.clock()
        if value["owner"] == self.owner:
            value["lease_until"] = now + LEASE_SECONDS
        elif force or value["lease_until"] <= now:
            previous_expired = value["lease_until"] <= now
            value["owner"] = self.owner
            value["lease_until"] = now + LEASE_SECONDS
            if value["room"]["phase"] not in ("idle", "result"):
                value["paused"] = True
                # 再起動前に処理中だった AI 結果・操作を拒否する。
                value["room"]["round_id"] += 1
            if previous_expired:
                for player in value["room"]["players"]:
                    if not player["is_ai"]:
                        player["connected"] = False

    def heartbeat(self) -> Document | None:
        current = self.read()
        if not current or current["status"] != "active":
            return current
        event_id = current["id"]

        def update(value: Document | None) -> tuple[Document, Document]:
            value = copy.deepcopy(value)
            if value["id"] != event_id or value["status"] != "active":
                return value, value
            if value["expires_at"] <= self.clock():
                value["status"] = "ended"
                value["version"] += 1
            else:
                old_paused = value["paused"]
                old_owner = value["owner"]
                self._take_over(value)
                if old_owner != value["owner"] or old_paused != value["paused"]:
                    value["version"] += 1
            return value, value

        return self.states.update("current", update)

    def end(self, event_id: str) -> Document:
        def stop(room: Room, value: Document) -> None:
            value["status"] = "ended"
            value["ended_at"] = self.clock()
        value, _ = self.change(event_id, stop)
        # バケットのライフサイクルでも未確定データ・削除失敗を回収する。
        try:
            self.objects.delete(object_name(value))
        except Exception:
            import logging
            logging.getLogger(__name__).warning("終了済み問題データの削除を再試行してください。")
        self._questions.clear()
        return value

    def check_password(self, password: str, address: str) -> None:
        key = "auth-" + hashlib.sha256(address.encode()).hexdigest()

        def attempt(value: Document | None) -> tuple[Document, bool]:
            now = self.clock()
            if not value or value["until"] <= now:
                value = {"until": now + 300, "count": 0}
            if value["count"] >= 5:
                return value, False
            value["count"] += 1
            return value, True
        if not self.states.update(key, attempt):
            raise HTTPException(429, "認証回数の上限です。5分後に再試行してください。")
        if not secrets.compare_digest(password.encode(), self.settings.password.encode()):
            raise HTTPException(401, "パスワードが違います。")


def execute(room: Room, value: Document, message: Any, player_id: str | None, is_host: bool) -> Any:
    kind = message.type
    if kind not in ("join", "buzz", "host_hello") and not is_host:
        raise HTTPException(403, "この操作は出題者のみ行えます。")
    if kind == "host_hello":
        if not is_host:
            raise HTTPException(403, "主催者認証が必要です。")
        return None
    if kind == "join":
        if message.token and message.token not in room._tokens:
            raise HTTPException(403, "参加者トークンが無効です。再度名前を入力してください。")
        if not message.token and sum(not p.is_ai for p in room.players.values()) >= MAX_PLAYERS:
            raise HTTPException(409, "参加者は20人までです。")
        return room.join(message.name, message.token)
    if kind == "ai_toggle":
        value["ai_enabled"] = message.enabled
        if message.enabled:
            room.join_ai("AI")
        return None
    if kind == "ai_context":
        if (message.round_id == room.round_id and room.buzzed and room.buzzed.is_ai
                and room.question and room.question.text.startswith(message.read_text)):
            value["ai_context"] = message.read_text
        return None
    if kind == "controller_toggle":
        if message.enabled:
            if room.phase not in ("idle", "result", "timeUp"):
                raise HTTPException(409, "現在の問題を終了してから ON にしてください。")
            value["controller_enabled"] = True
        else:
            # OFF はいつでも受け付ける（スマホが使えなくなったときの戻し口）。
            # epoch を上げて既存の Cookie を無効にし、ペアリング中のトークンも捨てる
            if value.get("controller_enabled"):
                value["controller_epoch"] = value.get("controller_epoch", 0) + 1
            value["controller_enabled"] = False
            value["controller_pairing"] = None
        return None
    if kind == "resume":
        value["paused"] = False
        return None
    if value["paused"]:
        raise HTTPException(409, "復元後は主催者が再開してください。")
    if kind == "buzz":
        if player_id is None:
            raise HTTPException(403, "先に参加してください。")
        return room.buzz(player_id, message.round_id)
    if kind == "ai_join":
        return room.join_ai(message.name)
    if kind == "ai_buzz":
        ai = room.ai_player()
        if ai is None or not value.get("ai_enabled", False):
            raise HTTPException(409, "AI が参加していません。")
        return room.buzz(ai.id, message.round_id)
    if kind == "ai_answer":
        return room.set_ai_answer(message.round_id, AiAnswerView(
            answer=message.answer, reason=message.reason, models=message.models, read_text=message.read_text))
    if kind == "start_question":
        # 二重クリックや別タブによる途中の出題の上書きを防ぐ。
        if room.phase not in ("idle", "result"):
            raise HTTPException(409, "現在の問題を終了してください。")
        value["ai_context"] = ""
        if room.start_question(message.question_id) is None:
            raise HTTPException(422, "出題できる問題がありません。")
    elif kind in ("reading_ended", "time_up", "check", "release", "continue_reading"):
        return getattr(room, kind)(message.round_id)
    elif kind == "judge":
        # 継続すると buzzed が空になるので、判定の対象は呼ぶ前に控える
        target = room.buzzed
        accepted = room.judge(message.round_id, message.correct)
        if accepted and room.phase in ("reading", "readingEnded"):
            # 継続: 再開後の AI の文脈を持ち越さない
            value["ai_context"] = ""
        return JudgeResult(accepted, target.id if target else None, message.correct)
    elif kind == "next":
        if room.phase not in ("result", "timeUp"):
            raise HTTPException(409, "現在の問題を終了してください。")
        value["ai_context"] = ""
        room.next_question()


def execute_controller(room: Room, value: Document, message: Any, epoch: int) -> Any:
    """スマホからの操作。トランザクションの中で資格を確かめてから execute へ渡す。

    OFF を処理したプロセスとスマホが繋がっているプロセスが違っても、
    接続の寿命や監視ループの間隔に頼らずすり抜けを止める。
    """
    if not is_qualified(value, epoch):
        raise HTTPException(403, "スマホの接続が無効です。大会設定の QR から接続し直してください。")
    if not is_allowed_operation(message.type):
        raise HTTPException(403, "この操作はスマホからは行えません。")
    return execute(room, value, message, None, True)
