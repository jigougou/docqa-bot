"""安全复审第 1、4、7 项回归：鉴权、上传边界和回调重放。"""

import asyncio
import base64
import hashlib
import json

import pytest
from fastapi.testclient import TestClient
from starlette.formparsers import MultiPartParser

from docqa.app import Settings, create_app
from docqa.channels.wecom import WeComCrypto
from docqa.llm import FakeLLM


def test_ask_and_feedback_require_configured_token(tmp_path):
    settings = Settings(db_path=tmp_path / "kb.sqlite", admin_token="admin")
    settings.ask_token = "员工令牌"
    llm = FakeLLM("五天 [1]")
    app = create_app(settings, llm=llm)
    app.state.kb.add_document("内部制度", "年假五天。")
    with TestClient(app) as client:
        for headers in ({}, {"X-Ask-Token": "wrong"}, {"X-Admin-Token": "admin"}):
            response = client.post("/api/ask", json={"question": "年假"}, headers=headers)
            assert response.status_code == 401
            assert "内部制度" not in response.text
        assert llm.calls == [] and app.state.kb.stats()["total"] == 0
        # HTTP 头为 ASCII；配置本身也允许 Unicode，比较不能抛出异常。
        settings.ask_token = "ask-secret"
        headers = {"X-Ask-Token": "ask-secret"}
        result = client.post("/api/ask", json={"question": "年假"}, headers=headers).json()
        assert result["citations"][0]["doc"] == "内部制度"
        payload = {"id": result["id"], "helpful": True}
        for rejected in ({}, {"X-Ask-Token": "wrong"}):
            assert client.post("/api/feedback", json=payload, headers=rejected).status_code == 401
        assert app.state.kb.stats()["helpful"] == 0
        assert client.post("/api/feedback", json=payload, headers=headers).status_code == 200


async def upload_stream(app, headers, parts):
    """直接传递 ASGI 分块，避免 HTTP 客户端合并后掩盖流式边界。"""
    sent, reads = [], []
    iterator = iter(parts)

    async def receive():
        part = next(iterator)
        reads.append(len(part))
        return {"type": "http.request", "body": part, "more_body": True}

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
             "method": "POST", "scheme": "http", "path": "/api/docs", "raw_path": b"/api/docs",
             "query_string": b"", "root_path": "", "headers": headers,
             "server": ("test", 80), "client": ("test", 1)}
    await app(scope, receive, send)
    return next(message["status"] for message in sent if message["type"] == "http.response.start"), reads


@pytest.mark.parametrize("admin_token,headers,status", [
    ("secret", [], 401), ("secret", [(b"x-admin-token", b"wrong")], 401), ("", [], 403),
])
def test_upload_auth_precedes_body_and_multipart(tmp_path, monkeypatch, admin_token, headers, status):
    async def forbidden_parse(*args, **kwargs):
        pytest.fail("未认证请求不能进入 multipart 解析器")

    monkeypatch.setattr(MultiPartParser, "parse", forbidden_parse)
    app = create_app(Settings(db_path=tmp_path / "kb.sqlite", admin_token=admin_token))
    with TestClient(app):
        result, reads = asyncio.run(upload_stream(app, headers + [
            (b"content-type", b"multipart/form-data; boundary=test"),
        ], []))
        assert result == status and reads == []


@pytest.mark.parametrize("length_headers", [[], [(b"content-length", b"1")]])
def test_upload_total_limit_precedes_multipart(tmp_path, monkeypatch, length_headers):
    async def forbidden_parse(*args, **kwargs):
        pytest.fail("超限请求不能进入 multipart 解析器")

    monkeypatch.setattr(MultiPartParser, "parse", forbidden_parse)
    app = create_app(Settings(db_path=tmp_path / "kb.sqlite", admin_token="secret"))
    with TestClient(app):
        # 文件之外的字段、multipart 开销也计入限制；不能信任 Content-Length。
        parts = [b"x" * (1024 * 1024)] * 12
        result, reads = asyncio.run(upload_stream(app, [
            (b"x-admin-token", b"secret"),
            (b"content-type", b"multipart/form-data; boundary=test"),
            *length_headers,
        ], parts))
        assert result == 413 and len(reads) == 11


def test_exact_max_file_still_uploads(tmp_path):
    settings = Settings(db_path=tmp_path / "kb.sqlite", admin_token="secret")
    with TestClient(create_app(settings)) as client:
        raw = "年假五天。".encode() + b" " * (10 * 1024 * 1024 - len("年假五天。".encode()))
        response = client.post("/api/docs", headers={"X-Admin-Token": "secret"},
                               files={"file": ("policy.txt", raw)})
        assert response.status_code == 200


def wecom_request(crypto, timestamp, msg_id="message-1"):
    inner = ("<xml><MsgType>text</MsgType><FromUserName>user</FromUserName>"
             f"<MsgId>{msg_id}</MsgId><Content>年假</Content></xml>")
    encrypted = crypto.encrypt(inner)
    signature = hashlib.sha1("".join(sorted(["token", timestamp, "nonce", encrypted])).encode()).hexdigest()
    return {"params": {"timestamp": timestamp, "nonce": "nonce", "msg_signature": signature},
            "content": f"<xml><Encrypt>{encrypted}</Encrypt></xml>"}


def test_wecom_msg_id_deduplication(tmp_path):
    key = base64.b64encode(bytes(range(32))).decode().rstrip("=")
    settings = Settings(db_path=tmp_path / "kb.sqlite", wecom_corp_id="corp",
                        wecom_token="token", wecom_aes_key=key)
    sent, llm = [], FakeLLM("五天 [1]")
    crypto = WeComCrypto("token", key, "corp")
    app = create_app(settings, llm=llm, wecom_sender=lambda *args: sent.append(args))
    app.state.kb.add_document("制度", "年假五天。")
    with TestClient(app) as client:
        for timestamp in ("1", "2"):
            assert client.post("/wecom/callback", **wecom_request(crypto, timestamp)).status_code == 200
        assert len(sent) == len(llm.calls) == app.state.kb.stats()["total"] == 1
        assert client.post("/wecom/callback", **wecom_request(crypto, "2", "new")).status_code == 200
        assert len(sent) == 2


@pytest.mark.parametrize("channel", ["feishu", "wecom"])
@pytest.mark.parametrize("offset,accepted", [(-301, False), (-300, True), (300, True), (301, False)])
def test_callback_timestamp_window(tmp_path, channel, offset, accepted):
    key = base64.b64encode(bytes(range(32))).decode().rstrip("=")
    settings = Settings(db_path=tmp_path / "kb.sqlite", feishu_verification_token="token",
                        feishu_encrypt_key="encrypt-key", wecom_corp_id="corp",
                        wecom_token="token", wecom_aes_key=key)
    settings.callback_max_skew = 300
    now = [1_800_000_000]
    sent = []
    app = create_app(settings, callback_clock=lambda: now[0],
                     feishu_sender=lambda *args: sent.append(args),
                     wecom_sender=lambda *args: sent.append(args))
    timestamp = str(now[0] + offset)
    if channel == "wecom":
        url = "/wecom/callback"
        kwargs = wecom_request(WeComCrypto("token", key, "corp"), timestamp)
        rejected = 403
    else:
        url = "/feishu/events"
        payload = {"schema": "2.0", "header": {"token": "token", "event_id": "event",
                   "event_type": "im.message.receive_v1"}, "event": {"message": {
                       "message_id": "message", "message_type": "text", "chat_type": "p2p",
                       "content": json.dumps({"text": "年假"})}}}
        body = json.dumps(payload).encode()
        signature = hashlib.sha256((timestamp + "nonceencrypt-key").encode() + body).hexdigest()
        kwargs = {"content": body, "headers": {"X-Lark-Request-Timestamp": timestamp,
                  "X-Lark-Request-Nonce": "nonce", "X-Lark-Signature": signature}}
        rejected = 401
    with TestClient(app) as client:
        assert client.post(url, **kwargs).status_code == (200 if accepted else rejected)
        assert len(sent) == int(accepted)
        # 即使已处理过，过期回调也须先拒绝，不能因去重直接成功。
        now[0] += 1000
        assert client.post(url, **kwargs).status_code == rejected
        assert len(sent) == int(accepted)


@pytest.mark.parametrize("timestamp", ["", "abc", "NaN", "inf", "1e9", "9" * 100])
def test_channels_reject_invalid_timestamp(tmp_path, timestamp):
    key = base64.b64encode(bytes(range(32))).decode().rstrip("=")
    settings = Settings(db_path=tmp_path / "kb.sqlite", feishu_verification_token="token",
                        wecom_corp_id="corp", wecom_token="token", wecom_aes_key=key)
    settings.callback_max_skew = 300
    with TestClient(create_app(settings, callback_clock=lambda: 1_800_000_000)) as client:
        assert client.post("/wecom/callback", **wecom_request(
            WeComCrypto("token", key, "corp"), timestamp,
        )).status_code == 403
        assert client.post("/feishu/events", json={"type": "url_verification", "token": "token",
                           "challenge": "abc"}, headers={"X-Lark-Request-Timestamp": timestamp}).status_code == 401


def test_wecom_lru_eviction(tmp_path):
    key = base64.b64encode(bytes(range(32))).decode().rstrip("=")
    settings = Settings(db_path=tmp_path / "kb.sqlite", wecom_corp_id="corp",
                        wecom_token="token", wecom_aes_key=key)
    sent = []
    crypto = WeComCrypto("token", key, "corp")
    with TestClient(create_app(settings, wecom_sender=lambda *args: sent.append(args))) as client:
        for index in range(1000):
            assert client.post("/wecom/callback", **wecom_request(crypto, "1", str(index))).status_code == 200
        client.post("/wecom/callback", **wecom_request(crypto, "1", "0"))
        assert len(sent) == 1000
        client.post("/wecom/callback", **wecom_request(crypto, "1", "1000"))
        client.post("/wecom/callback", **wecom_request(crypto, "1", "0"))
        assert len(sent) == 1001  # 最近访问的 0 保留，1 被淘汰。
        client.post("/wecom/callback", **wecom_request(crypto, "1", "1"))
        assert len(sent) == 1002


def test_security_settings_from_environment(monkeypatch):
    monkeypatch.setenv("DOCQA_ASK_TOKEN", "ask-secret")
    monkeypatch.setenv("DOCQA_CALLBACK_MAX_SKEW", "300")
    settings = Settings.from_env()
    assert settings.ask_token == "ask-secret" and settings.callback_max_skew == 300


@pytest.mark.parametrize("value", ["-1", "", "abc", "300.5"])
def test_invalid_callback_window_configuration(monkeypatch, value):
    monkeypatch.setenv("DOCQA_CALLBACK_MAX_SKEW", value)
    with pytest.raises(ValueError):
        Settings.from_env()


def test_wecom_url_verification_checks_timestamp(tmp_path):
    key = base64.b64encode(bytes(range(32))).decode().rstrip("=")
    crypto = WeComCrypto("token", key, "corp")
    settings = Settings(db_path=tmp_path / "kb.sqlite", wecom_corp_id="corp",
                        wecom_token="token", wecom_aes_key=key, callback_max_skew=300)
    encrypted = crypto.encrypt("echo")
    with TestClient(create_app(settings, callback_clock=lambda: 1_800_000_000)) as client:
        for timestamp, expected in [("1799999700", 200), ("1799999699", 403)]:
            signature = hashlib.sha1("".join(sorted(["token", timestamp, "nonce", encrypted])).encode()).hexdigest()
            response = client.get("/wecom/callback", params={"timestamp": timestamp, "nonce": "nonce",
                                  "msg_signature": signature, "echostr": encrypted})
            assert response.status_code == expected
            if expected == 200:
                assert response.text == "echo"
