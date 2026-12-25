"""署名付き HttpOnly セッション。開始前の認証は10分、大会中は開催期限まで。

主催者 Cookie（quiz_host）と司会者スマホ Cookie（quiz_controller）は同じ署名鍵で
署名する。署名と検証は controller.py にあり、ここでは scope を見て取り違えを防ぐ。
"""
from __future__ import annotations

from typing import Any

from fastapi import HTTPException, Request, WebSocket

from ..controller import SCOPE_CONTROLLER, SCOPE_HOST, sign, unsign
from .service import Settings

COOKIE = "quiz_host"
CONTROLLER_COOKIE = "quiz_controller"


def issue(settings: Settings, event_id: str, expires_at: float) -> str:
    return sign(settings.session_secret, {"event": event_id, "exp": expires_at, "scope": SCOPE_HOST})


def issue_controller(settings: Settings, event_id: str, epoch: int, expires_at: float) -> str:
    return sign(settings.session_secret, {"event": event_id, "exp": expires_at,
                                          "scope": SCOPE_CONTROLLER, "epoch": epoch})


def session(connection: Request | WebSocket, settings: Settings, now: float | None = None) -> dict[str, Any]:
    token = connection.cookies.get(COOKIE, "")
    try:
        value = unsign(settings.session_secret, token, now)
        # scope の無い既存の Cookie は host とみなす。host 以外（スマホ用）は主催者として通さない
        if value.get("scope", SCOPE_HOST) != SCOPE_HOST:
            raise ValueError("scope が違います。")
        return value
    except ValueError:
        raise HTTPException(401, "主催者認証が必要です。") from None


def controller_session(connection: Request | WebSocket, settings: Settings,
                       now: float | None = None) -> dict[str, Any]:
    token = connection.cookies.get(CONTROLLER_COOKIE, "")
    try:
        value = unsign(settings.session_secret, token, now)
        if value.get("scope") != SCOPE_CONTROLLER or not isinstance(value.get("epoch"), int):
            raise ValueError("scope が違います。")
        return value
    except ValueError:
        raise HTTPException(401, "スマホの接続が必要です。") from None


def check_origin(connection: Request | WebSocket, settings: Settings) -> None:
    if connection.headers.get("origin") != settings.public_url.rstrip("/"):
        raise HTTPException(403, "許可されない接続元です。")
