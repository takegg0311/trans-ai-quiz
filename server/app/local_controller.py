"""ローカル版の司会者のスマホ操作: 状態と HTTP の窓口。

保存先に依らない規則（操作の判定・ペアリング・Cookie の署名・資格）は
controller.py にあり、ここはローカル版の側に必要な「メモリ上の状態」と
「スマホ用 API」だけを書く。

状態は app.state に持ち、Room には入れない。Room は出題の状態で、スマホの
資格とは寿命が違うため。署名鍵は起動ごとの乱数で、再起動すると既存の Cookie は
無効になり、ON/OFF も OFF に戻る（HOST_TOKEN が起動ごとに変わるのと同じ考え方。
出題の状態も再起動で消えるので、スマホだけ引き継ぐ意味が無い）。
"""

from __future__ import annotations

import secrets
import time
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request, Response, WebSocket
from pydantic import BaseModel, Field

from .controller import (
    SCOPE_CONTROLLER,
    cookie_options,
    is_qualified,
    new_pairing_token,
    pairing_record,
    sign,
    unsign,
    verify_pairing,
)

CONTROLLER_COOKIE = "quiz_controller"
# Cookie の中の event は、クラウド版と形を揃えるための固定値
LOCAL_EVENT = "local"
# 発行から 24 時間。再起動すれば署名鍵が変わって無効になるので、期限を付けても安全性は変わらない
COOKIE_SECONDS = 24 * 60 * 60

RE_PAIR_MESSAGE = "投影の「スマホ操作」から QR を出し直して接続してください。"


class LocalController:
    """ON/OFF・epoch・ペアリング中のトークン・署名鍵（すべてメモリ）。"""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.clock = clock
        self.enabled = False
        self.epoch = 0
        self.pairing: dict[str, Any] | None = None
        self.secret = secrets.token_urlsafe(32)

    def as_value(self) -> dict[str, Any]:
        """controller.is_qualified に渡す、クラウド版のドキュメントと同じキーの dict。"""
        return {"controller_enabled": self.enabled, "controller_epoch": self.epoch}

    def qualified(self, epoch: int) -> bool:
        return is_qualified(self.as_value(), epoch)

    def toggle(self, enabled: bool, phase: str) -> str | None:
        """ON/OFF を切り替える。拒否するときは理由を返す（cloud/service.py と同じ規則）。"""
        if enabled:
            if phase not in ("idle", "result", "timeUp"):
                return "現在の問題を終了してから ON にしてください。"
            self.enabled = True
            return None
        # OFF はいつでも受け付ける（スマホが使えなくなったときの戻し口）。
        # epoch を上げて既存の Cookie を無効にし、ペアリング中のトークンも捨てる
        if self.enabled:
            self.epoch += 1
        self.enabled = False
        self.pairing = None
        return None

    def issue_pairing(self) -> tuple[str, float]:
        """使い捨てトークンを発行する。epoch は上げない（新しい端末が繋がるまで今の端末を切らない）。"""
        if not self.enabled:
            raise HTTPException(409, "スマホ操作が OFF です。")
        token = new_pairing_token()
        self.pairing = pairing_record(token, self.clock())
        return token, self.pairing["expires_at"]

    def pair(self, token: str) -> tuple[int, float]:
        """トークンを Cookie の資格（epoch と期限）に引き換える。成功のたびに epoch を +1 する。"""
        if not self.enabled:
            raise HTTPException(403, "スマホ操作が OFF です。")
        if not verify_pairing(self.pairing, token, self.clock()):
            raise HTTPException(403, f"接続用の QR が無効です。{RE_PAIR_MESSAGE}")
        self.pairing = None
        self.epoch += 1
        return self.epoch, self.clock() + COOKIE_SECONDS

    def issue_cookie(self, epoch: int, expires_at: float) -> str:
        return sign(
            self.secret,
            {"event": LOCAL_EVENT, "exp": expires_at, "scope": SCOPE_CONTROLLER, "epoch": epoch},
        )

    def credential(self, connection: Request | WebSocket) -> dict[str, Any]:
        """Cookie を検証して中身を返す。無効・OFF・epoch の食い違いは HTTPException。

        cloud/auth.py の controller_session と同じ検証。あちらは Settings に依存しているので
        共通化せず、ローカル版の側に書いている。
        """
        token = connection.cookies.get(CONTROLLER_COOKIE, "")
        try:
            value = unsign(self.secret, token, self.clock())
            if value.get("scope") != SCOPE_CONTROLLER or not isinstance(value.get("epoch"), int):
                raise ValueError("scope が違います。")
        except ValueError:
            raise HTTPException(401, "スマホの接続が必要です。") from None
        if not self.qualified(value["epoch"]):
            raise HTTPException(403, f"スマホの接続が無効です。{RE_PAIR_MESSAGE}")
        return value


class Pairing(BaseModel):
    token: str = Field(max_length=256)


router = APIRouter()


def _state(request: Request) -> LocalController:
    if getattr(request.app.state, "quiz_error", None) is not None:
        raise HTTPException(
            503,
            "出題データを読み込めていないため、オンライン版は利用できません。"
            "サーバの起動ログを確認してください。",
        )
    # ConnectionManager が同じオブジェクトを持つ（接続側と HTTP 側で状態を食い違わせない）
    return request.app.state.connections.controller


@router.post("/api/controller/pairing")
async def controller_pairing(
    request: Request, x_host_token: str = Header(default="")
) -> dict[str, object]:
    state = _state(request)
    # ローカル版に主催者の Cookie は無いので、HOST_TOKEN をヘッダで送らせる
    if not secrets.compare_digest(
        x_host_token.encode(), request.app.state.host_token.encode()
    ):
        raise HTTPException(403, "出題者用トークンが違います。")
    token, expires_at = state.issue_pairing()
    base = request.app.state.controller_base_url()
    return {"url": f"{base}/controller?pair={token}", "expires_at": expires_at}


@router.post("/api/controller/session")
async def controller_pair(body: Pairing, request: Request, response: Response) -> dict[str, object]:
    state = _state(request)
    epoch, expires_at = state.pair(body.token)
    # Secure は付けない。http の LAN 上で使うため、付けるとブラウザが保存しない
    response.set_cookie(
        CONTROLLER_COOKIE,
        state.issue_cookie(epoch, expires_at),
        **cookie_options(secure=False, max_age=int(expires_at - state.clock())),
    )
    # 前の端末をすぐ締め出す
    await request.app.state.connections.close_controllers()
    return {"active": True, "expires_at": expires_at}


@router.get("/api/controller/session")
async def controller_session_info(request: Request) -> dict[str, object]:
    state = _state(request)
    credential = state.credential(request)
    return {"active": True, "id": LOCAL_EVENT, "expires_at": credential["exp"]}
