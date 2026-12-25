"""司会者のスマホ（コントローラ）接続の、保存先に依らない部分。

ローカル版とクラウド版は WebSocket の処理を別々に持っている（ws.py と
cloud/app.py）。スマホ接続の規則をそれぞれに書き写さずに済むよう、
大会ドキュメントや HTTP に触れない部分をここに集める。

- スマホから送ってよい操作の一覧と、その判定
- スマホ向けの room_state の組み立て
- ペアリングトークンの発行・ハッシュ・検証
- epoch による資格の判定
- 署名付き Cookie の署名と検証（主催者 Cookie と共通。署名鍵と Secure 属性は引数で受ける）

大会ドキュメントの読み書き・トランザクション・HTTP のルーティングは
クラウド版の側に置く。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Any

from .room import Room

# スマホから送ってよい操作。進行に限り、AI の操作・チェック・主催者の
# 操作（大会の終了や ZIP の差し替えを含む）は送れない。
CONTROLLER_OPERATIONS: frozenset[str] = frozenset(
    {"start_question", "time_up", "judge", "release", "continue_reading", "next", "resume"}
)

# ペアリングトークンの有効期間（秒）
PAIRING_SECONDS = 300

SCOPE_HOST = "host"
SCOPE_CONTROLLER = "controller"


def is_allowed_operation(message_type: str) -> bool:
    return message_type in CONTROLLER_OPERATIONS


# ------------------------------------------------------------ 署名付き Cookie


def sign(secret: str, payload: dict[str, Any]) -> str:
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()
    signature = hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{signature}"


def unsign(secret: str, token: str, now: float | None = None) -> dict[str, Any]:
    """署名と期限を検証して中身を返す。不正なら ValueError。"""
    try:
        body, signature = token.split(".")
        expected = hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            raise ValueError("署名が一致しません。")
        value = json.loads(base64.urlsafe_b64decode(body))
        if value["exp"] <= (time.time() if now is None else now):
            raise ValueError("期限切れです。")
        if not isinstance(value, dict):
            raise ValueError("形式が不正です。")
        return value
    except (KeyError, TypeError, json.JSONDecodeError) as error:
        raise ValueError("形式が不正です。") from error


def cookie_options(*, secure: bool, max_age: int) -> dict[str, Any]:
    return {
        "httponly": True,
        "secure": secure,
        "samesite": "strict",
        "max_age": max(1, max_age),
        "path": "/",
    }


# ------------------------------------------------------------ ペアリング


def new_pairing_token() -> str:
    return secrets.token_urlsafe(24)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def pairing_record(token: str, now: float) -> dict[str, Any]:
    """ドキュメントに保存する形。トークン本体は持たず、ハッシュと失効時刻だけ。"""
    return {"hash": hash_token(token), "expires_at": now + PAIRING_SECONDS}


def verify_pairing(record: dict[str, Any] | None, token: str, now: float) -> bool:
    if not record or record.get("expires_at", 0) <= now:
        return False
    return secrets.compare_digest(record["hash"], hash_token(token))


# ------------------------------------------------------------ 資格


def is_qualified(value: dict[str, Any], epoch: int) -> bool:
    """スマホの資格: controller_enabled が真で、Cookie の epoch がドキュメントと一致する。"""
    return bool(value.get("controller_enabled")) and value.get("controller_epoch", 0) == epoch


# ------------------------------------------------------------ 配信


def controller_state(
    room: Room, *, paused: bool, version: int, controller_enabled: bool
) -> dict[str, Any]:
    """スマホ向けの room_state。

    phase に関わらず全文・正解・AI の回答全体を載せる（司会者本人の端末で、
    投影には映らないため）。
    """
    message = room.to_state_message(for_host=False, for_controller=True).model_dump()
    message.update(paused=paused, version=version, controller_enabled=controller_enabled)
    return message
