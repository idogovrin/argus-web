"""Signed tokens for the approve/decline links (no login needed to act on them)."""
from __future__ import annotations

import base64
import hashlib
import hmac


def _sig(secret: str, payload: str) -> str:
    digest = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest[:18]).decode().rstrip("=")


def make_token(secret: str, request_id: int, uid: str) -> str:
    return f"{request_id}.{_sig(secret, f'decide:{request_id}:{uid}')}"


def parse_request_id(token: str) -> int | None:
    head, _, _ = token.partition(".")
    return int(head) if head.isdigit() else None


def verify_token(secret: str, token: str, request_id: int, uid: str) -> bool:
    return hmac.compare_digest(token, make_token(secret, request_id, uid))
