"""企业微信自建应用：AES 消息体、签名与安全 XML 解析。"""

import base64
import hashlib
import hmac
import os
import struct
import threading
import time
import xml.etree.ElementTree as ET
from collections import OrderedDict

import httpx
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad
from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.responses import PlainTextResponse, Response

from docqa.channels.common import read_limited, send_answer, timestamp_is_fresh


class WeComCrypto:
    def __init__(self, token: str, encoding_aes_key: str, corp_id: str):
        try:
            key = base64.b64decode(encoding_aes_key + "=", validate=True)
        except (ValueError, TypeError) as exc:
            raise ValueError("EncodingAESKey 格式错误") from exc
        if len(encoding_aes_key) != 43 or len(key) != 32:
            raise ValueError("EncodingAESKey 必须是 43 位、对应 32 字节密钥")
        self._key = key
        self._token = token
        self.corp_id = corp_id

    def verify(self, signature: str, timestamp: str, nonce: str, encrypted: str) -> bool:
        expected = hashlib.sha1(
            "".join(sorted([self._token, timestamp, nonce, encrypted])).encode()
        ).hexdigest()
        return hmac.compare_digest(expected.encode(), signature.encode())

    def decrypt(self, encrypted: str) -> str:
        try:
            raw = base64.b64decode(encrypted, validate=True)
            if not raw or len(raw) % 16:
                raise ValueError("无效密文长度")
            plain = unpad(AES.new(self._key, AES.MODE_CBC, self._key[:16]).decrypt(raw), 32)
            if len(plain) < 20:
                raise ValueError("无效消息长度")
            length = struct.unpack(">I", plain[16:20])[0]
            if length > len(plain) - 20:
                raise ValueError("消息长度越界")
            receiver = plain[20 + length:]
            if not hmac.compare_digest(receiver, self.corp_id.encode()):
                raise ValueError("receiveid 不匹配")
            return plain[20:20 + length].decode("utf-8")
        except (ValueError, TypeError, UnicodeError) as exc:
            raise ValueError("企业微信消息解密失败") from exc

    def encrypt(self, text: str) -> str:
        message = text.encode("utf-8")
        plain = os.urandom(16) + struct.pack(">I", len(message)) + message + self.corp_id.encode()
        cipher = AES.new(self._key, AES.MODE_CBC, self._key[:16])
        return base64.b64encode(cipher.encrypt(pad(plain, 32))).decode("ascii")


def _parse_xml(raw: bytes | str) -> ET.Element:
    try:
        text = raw.decode("utf-8-sig") if isinstance(raw, bytes) else raw
    except UnicodeError:
        raise HTTPException(400, "XML 必须使用 UTF-8 编码") from None
    # 同时检查外层和解密后的 XML；拒绝 NUL，避免其他编码绕过声明检查。
    upper = text.upper()
    if "<!DOCTYPE" in upper or "<!ENTITY" in upper or "\x00" in text:
        raise HTTPException(400, "不允许 XML 文档类型或实体声明")
    try:
        return ET.fromstring(text)
    except ET.ParseError:
        raise HTTPException(400, "无效 XML") from None


class WeComSender:
    def __init__(self, corp_id: str, secret: str, agent_id: str):
        self.corp_id = corp_id
        self._secret = secret
        self.agent_id = agent_id
        self._token = ""
        self._expires = 0.0
        self._lock = threading.Lock()

    def __call__(self, user_id: str, text: str):
        base = "https://qyapi.weixin.qq.com/cgi-bin"
        with httpx.Client(timeout=20) as client:
            with self._lock:
                if time.monotonic() >= self._expires:
                    response = client.get(base + "/gettoken", params={
                        "corpid": self.corp_id, "corpsecret": self._secret,
                    })
                    response.raise_for_status()
                    data = response.json()
                    if data.get("errcode", 0) != 0:
                        raise RuntimeError("企业微信认证失败")
                    self._token = data["access_token"]
                    self._expires = time.monotonic() + max(0, int(data["expires_in"]) - 60)
                token = self._token
            response = client.post(base + "/message/send", params={"access_token": token}, json={
                "touser": user_id, "msgtype": "text", "agentid": int(self.agent_id),
                "text": {"content": text},
            })
            response.raise_for_status()
            data = response.json()
            if data.get("errcode", 0) != 0 or data.get("invaliduser"):
                raise RuntimeError("企业微信消息发送失败")


def build_router(settings, kb, llm, sender=None, *, clock=None) -> APIRouter:
    router = APIRouter()
    enabled = bool(settings.wecom_corp_id and settings.wecom_token and settings.wecom_aes_key)
    crypto = WeComCrypto(settings.wecom_token, settings.wecom_aes_key,
                         settings.wecom_corp_id) if enabled else None
    sender = sender if sender is not None else WeComSender(
        settings.wecom_corp_id, settings.wecom_secret, settings.wecom_agent_id,
    )
    seen = OrderedDict()

    def decrypt_checked(signature: str, timestamp: str, nonce: str, encrypted: str) -> str:
        if not (signature and timestamp and nonce and encrypted
                and crypto.verify(signature, timestamp, nonce, encrypted)):
            raise HTTPException(403, "企业微信验签失败")
        if not timestamp_is_fresh(timestamp, settings.callback_max_skew, clock):
            raise HTTPException(403, "企业微信回调时间戳无效或超出允许窗口")
        try:
            return crypto.decrypt(encrypted)
        except ValueError:
            raise HTTPException(403, "企业微信解密失败") from None

    @router.get("/wecom/callback", response_class=PlainTextResponse)
    def verify_url(msg_signature: str = "", timestamp: str = "", nonce: str = "", echostr: str = ""):
        if not enabled:
            raise HTTPException(404, "企业微信渠道未启用")
        return decrypt_checked(msg_signature, timestamp, nonce, echostr)

    @router.post("/wecom/callback")
    async def callback(request: Request, background_tasks: BackgroundTasks,
                       msg_signature: str = "", timestamp: str = "", nonce: str = ""):
        if not enabled:
            raise HTTPException(404, "企业微信渠道未启用")
        outer = _parse_xml(await read_limited(request, 64 * 1024))
        encrypted = outer.findtext("Encrypt", "")
        inner = _parse_xml(decrypt_checked(msg_signature, timestamp, nonce, encrypted))
        if inner.findtext("MsgType") == "text":
            user_id = inner.findtext("FromUserName", "")
            if not user_id:
                raise HTTPException(400, "缺少发送人")
            msg_id = inner.findtext("MsgId", "")
            # 无 await 的检查与插入，与飞书一样在本事件循环内原子入队。
            if msg_id:
                if msg_id in seen:
                    seen.move_to_end(msg_id)
                    return Response(content=b"", status_code=200)
                seen[msg_id] = None
                if len(seen) > 1000:
                    seen.popitem(last=False)
            background_tasks.add_task(send_answer, sender, user_id,
                                      inner.findtext("Content", ""), kb, llm,
                                      "wecom", settings.log_questions)
        return Response(content=b"", status_code=200)

    return router
