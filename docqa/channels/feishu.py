"""飞书事件验签、解密、去重及消息回复。"""

import base64
import hashlib
import hmac
import json
import re
import threading
import time
from collections import OrderedDict
from urllib.parse import quote

import httpx
from Crypto.Cipher import AES
from Crypto.Util.Padding import unpad
from fastapi import APIRouter, BackgroundTasks, HTTPException, Request

from docqa.channels.common import read_limited, send_answer, timestamp_is_fresh


def decrypt_event(encrypt_key: str, encrypted: str) -> dict:
    try:
        raw = base64.b64decode(encrypted, validate=True)
        if len(raw) < 32 or (len(raw) - 16) % 16:
            raise ValueError("无效密文长度")
        key = hashlib.sha256(encrypt_key.encode()).digest()
        plain = unpad(AES.new(key, AES.MODE_CBC, raw[:16]).decrypt(raw[16:]), 16)
        payload = json.loads(plain.decode("utf-8"))
        if not isinstance(payload, dict):
            raise TypeError("事件必须是对象")
        return payload
    except (ValueError, TypeError, UnicodeError) as exc:
        raise ValueError("飞书事件解密失败") from exc


def verify_signature(ts: str, nonce: str, encrypt_key: str, body: bytes, signature: str) -> bool:
    expected = hashlib.sha256((ts + nonce + encrypt_key).encode() + body).hexdigest()
    return hmac.compare_digest(expected.encode(), signature.encode())


class FeishuSender:
    def __init__(self, app_id: str, app_secret: str):
        self.app_id = app_id
        self._app_secret = app_secret
        self._token = ""
        self._expires = 0.0
        self._lock = threading.Lock()

    def __call__(self, message_id: str, text: str):
        base = "https://open.feishu.cn/open-apis"
        with httpx.Client(timeout=20) as client:
            with self._lock:
                if time.monotonic() >= self._expires:
                    response = client.post(base + "/auth/v3/tenant_access_token/internal", json={
                        "app_id": self.app_id, "app_secret": self._app_secret,
                    })
                    response.raise_for_status()
                    data = response.json()
                    if data.get("code", 0) != 0:
                        raise RuntimeError("飞书认证失败")
                    self._token = data["tenant_access_token"]
                    self._expires = time.monotonic() + max(0, int(data["expire"]) - 60)
                token = self._token
            response = client.post(
                base + "/im/v1/messages/" + quote(message_id, safe="") + "/reply",
                headers={"Authorization": "Bearer " + token},
                json={"msg_type": "text", "content": json.dumps({"text": text}, ensure_ascii=False)},
            )
            response.raise_for_status()
            if response.json().get("code", 0) != 0:
                raise RuntimeError("飞书消息发送失败")


def _object(value) -> dict:
    if not isinstance(value, dict):
        raise HTTPException(400, "事件字段格式错误")
    return value


def build_router(settings, kb, llm, sender=None, *, clock=None) -> APIRouter:
    router = APIRouter()
    sender = sender if sender is not None else FeishuSender(
        settings.feishu_app_id, settings.feishu_app_secret,
    )
    seen = OrderedDict()

    @router.post("/feishu/events")
    async def events(request: Request, background_tasks: BackgroundTasks):
        if not settings.feishu_verification_token:
            raise HTTPException(404, "飞书渠道未启用")
        if not timestamp_is_fresh(request.headers.get("X-Lark-Request-Timestamp", ""),
                                  settings.callback_max_skew, clock):
            raise HTTPException(401, "飞书回调时间戳无效或超出允许窗口")
        raw = await read_limited(request, 1024 * 1024)
        try:
            payload = _object(json.loads(raw))
        except (ValueError, UnicodeError):
            raise HTTPException(400, "无效 JSON") from None
        key = settings.feishu_encrypt_key
        signed = False
        if key:
            signature = request.headers.get("X-Lark-Signature", "")
            ts = request.headers.get("X-Lark-Request-Timestamp", "")
            nonce = request.headers.get("X-Lark-Request-Nonce", "")
            if signature or ts or nonce:
                if not (signature and ts and nonce and verify_signature(ts, nonce, key, raw, signature)):
                    raise HTTPException(401, "飞书验签失败")
                signed = True
            if "encrypt" in payload:
                try:
                    payload = decrypt_event(key, payload["encrypt"])
                except ValueError:
                    raise HTTPException(401, "飞书解密失败") from None
            # URL 首次验证允许无签名；解密后也只能走 challenge 分支。
            if not signed and payload.get("type") != "url_verification":
                raise HTTPException(401, "缺少飞书签名")
        elif "encrypt" in payload:
            raise HTTPException(401, "未配置飞书加密密钥")

        header = _object(payload.get("header", {}))
        token = header.get("token") if payload.get("schema") == "2.0" else payload.get("token")
        if not isinstance(token, str) or not hmac.compare_digest(
            token.encode(), settings.feishu_verification_token.encode(),
        ):
            raise HTTPException(401, "飞书 token 错误")
        if payload.get("type") == "url_verification":
            challenge = payload.get("challenge")
            if not isinstance(challenge, str):
                raise HTTPException(400, "缺少 challenge")
            return {"challenge": challenge}
        event_type = header.get("event_type", payload.get("type"))
        if event_type != "im.message.receive_v1":
            return {"ok": True}
        message = _object(_object(payload.get("event", {})).get("message", {}))
        message_id = message.get("message_id")
        if not isinstance(message_id, str) or not message_id:
            raise HTTPException(400, "缺少 message_id")
        question = None
        if message.get("message_type") == "text":
            try:
                content = _object(json.loads(message.get("content", "{}")))
            except (ValueError, TypeError):
                raise HTTPException(400, "消息内容不是有效 JSON") from None
            question = content.get("text", "")
            if not isinstance(question, str):
                raise HTTPException(400, "消息文字格式错误")
        mentioned = bool(message.get("mentions")) or bool(
            question and re.search(r"@_user_\d+", question)
        )
        if message.get("chat_type") == "group" and not mentioned:
            return {"ok": True}
        if question is not None:
            question = re.sub(r"@_user_\d+", "", question).strip()
        event_id = header.get("event_id") or payload.get("event_id") or message_id
        if not isinstance(event_id, str):
            raise HTTPException(400, "event_id 格式错误")
        # 检查与插入之间没有 await，同一事件循环内不会重复入队。
        if event_id in seen:
            seen.move_to_end(event_id)
            return {"ok": True}
        seen[event_id] = None
        if len(seen) > 1000:
            seen.popitem(last=False)
        background_tasks.add_task(send_answer, sender, message_id, question, kb, llm,
                                  "feishu", settings.log_questions)
        return {"ok": True}

    return router
