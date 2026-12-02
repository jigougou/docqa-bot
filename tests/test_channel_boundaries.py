"""验证验签失败、XML 实体及加密载荷的边界，不接触外部平台。"""

import base64
import hashlib
import json
import os
import struct

import httpx
import pytest
from Crypto.Cipher import AES
from fastapi.testclient import TestClient

from docqa.answer import NOT_FOUND_TEXT
from docqa.app import Settings, create_app
from docqa.channels.feishu import decrypt_event
from docqa.channels.wecom import WeComCrypto
from docqa.llm import FakeLLM


def event(text="年假几天", *, event_id="ev", chat_type="p2p", message_type="text"):
    return {"schema": "2.0", "header": {"token": "unit-test", "event_id": event_id,
            "event_type": "im.message.receive_v1"}, "event": {"message": {
                "message_id": "message", "chat_type": chat_type, "message_type": message_type,
                "content": json.dumps({"text": text}),
            }}}


def encrypted_feishu(payload):
    iv = os.urandom(16)
    plain = json.dumps(payload).encode()
    padding = 16 - len(plain) % 16
    cipher = AES.new(hashlib.sha256(b"unit-key").digest(), AES.MODE_CBC, iv)
    return base64.b64encode(iv + cipher.encrypt(plain + bytes([padding]) * padding)).decode()


def test_feishu_empty_knowledge_base_rejects_even_with_encryption(tmp_path):
    sent, llm = [], FakeLLM(["不应使用无文档的模型答案"])
    settings = Settings(db_path=tmp_path / "kb.sqlite", feishu_verification_token="unit-test",
                        feishu_encrypt_key="unit-key")
    with TestClient(create_app(settings, llm=llm, feishu_sender=lambda mid, text: sent.append(text))) as client:
        body = json.dumps({"encrypt": encrypted_feishu(event())}).encode()
        signature = hashlib.sha256(b"123nonceunit-key" + body).hexdigest()
        headers = {"X-Lark-Request-Timestamp": "123", "X-Lark-Request-Nonce": "nonce",
                   "X-Lark-Signature": signature}
        assert client.post("/feishu/events", content=body).status_code == 401
        assert client.post("/feishu/events", content=body, headers=headers).status_code == 200
        assert sent == [NOT_FOUND_TEXT] and llm.calls == []


def test_feishu_groups_mentions_nontext_and_dedupe(tmp_path):
    sent, llm = [], FakeLLM(["五天 [1]"])
    settings = Settings(db_path=tmp_path / "kb.sqlite", feishu_verification_token="unit-test")
    app = create_app(settings, llm=llm, feishu_sender=lambda mid, text: sent.append(text))
    app.state.kb.add_document("制度", "年假五天。")
    with TestClient(app) as client:
        assert client.post("/feishu/events", json=event(chat_type="group")).status_code == 200
        assert sent == []
        mentioned = event("@_user_1 年假几天", chat_type="group")
        client.post("/feishu/events", json=mentioned)
        client.post("/feishu/events", json=mentioned)
        assert sent == ["五天 [1]"]
        assert llm.calls[0][-1]["content"] == "年假几天"
        client.post("/feishu/events", json=event(event_id="image", message_type="image"))
        assert sent[-1] == "目前只支持文字提问"
        assert client.post("/feishu/events", json=[]).status_code == 400


@pytest.mark.parametrize("raw", ["%%%%", "", base64.b64encode(b"x" * 17).decode()])
def test_bad_feishu_ciphertext(raw):
    with pytest.raises(ValueError):
        decrypt_event("unit-key", raw)


@pytest.mark.parametrize("ending", [b"\0" * 12, b"\x21" * 12, b"\x0b" * 11 + b"\x0c"])
def test_wecom_rejects_bad_padding(ending):
    key = os.urandom(32)
    crypto = WeComCrypto("unit-test", base64.b64encode(key).decode().rstrip("="), "corp")
    plain = os.urandom(16) + struct.pack(">I", 0) + ending
    encrypted = base64.b64encode(AES.new(key, AES.MODE_CBC, key[:16]).encrypt(plain)).decode()
    with pytest.raises(ValueError):
        crypto.decrypt(encrypted)


def test_wecom_limits_and_inner_xml_entities(tmp_path):
    aes_key = base64.b64encode(os.urandom(32)).decode().rstrip("=")
    crypto = WeComCrypto("unit-test", aes_key, "corp")
    settings = Settings(db_path=tmp_path / "kb.sqlite", wecom_corp_id="corp",
                        wecom_token="unit-test", wecom_aes_key=aes_key)
    with TestClient(create_app(settings, wecom_sender=lambda *args: None)) as client:
        assert client.post("/wecom/callback", content=b"x" * (64 * 1024 + 1)).status_code == 413
        evil = '<!DOCTYPE xml [<!ENTITY x "evil">]><xml><Content>&x;</Content></xml>'
        encrypted = crypto.encrypt(evil)
        signature = hashlib.sha1("".join(sorted(["unit-test", "1", "n", encrypted])).encode()).hexdigest()
        body = f"<xml><Encrypt>{encrypted}</Encrypt></xml>"
        query = {"msg_signature": signature, "timestamp": "1", "nonce": "n"}
        assert client.post("/wecom/callback", params=query, content=body).status_code == 400
        assert client.post("/wecom/callback", content="<xml>".encode("utf-16")).status_code == 400


def test_signed_events_verify_before_decryption_and_bootstrap(tmp_path, monkeypatch):
    from docqa.channels import feishu
    settings = Settings(db_path=tmp_path / "kb.sqlite", feishu_verification_token="unit-test",
                        feishu_encrypt_key="unit-key")
    with TestClient(create_app(settings)) as client:
        challenge = {"type": "url_verification", "token": "unit-test", "challenge": "abc"}
        assert client.post("/feishu/events", json={"encrypt": encrypted_feishu(challenge)}).json() == {"challenge": "abc"}
        def forbidden(*args):
            pytest.fail("错误签名不能进入解密")
        monkeypatch.setattr(feishu, "decrypt_event", forbidden)
        headers = {"X-Lark-Request-Timestamp": "1", "X-Lark-Request-Nonce": "n", "X-Lark-Signature": "bad"}
        assert client.post("/feishu/events", json={"encrypt": "invalid"}, headers=headers).status_code == 401


def test_feishu_lru_eviction(tmp_path):
    sent = []
    settings = Settings(db_path=tmp_path / "kb.sqlite", feishu_verification_token="unit-test")
    with TestClient(create_app(settings, feishu_sender=lambda mid, text: sent.append(text))) as client:
        for i in range(1001):
            assert client.post("/feishu/events", json=event(event_id=f"event-{i}", message_type="image")).status_code == 200
        client.post("/feishu/events", json=event(event_id="event-500", message_type="image"))
        assert len(sent) == 1001
        client.post("/feishu/events", json=event(event_id="event-0", message_type="image"))
        assert len(sent) == 1002


def test_default_senders_cache_tokens_and_use_protocols(monkeypatch):
    from docqa.channels.feishu import FeishuSender
    from docqa.channels.wecom import WeComSender
    requests = []
    original_client = httpx.Client
    def transport(request):
        requests.append(request)
        if request.url.path.endswith("/tenant_access_token/internal"):
            return httpx.Response(200, json={"code": 0, "tenant_access_token": "test-token", "expire": 7200})
        if request.url.path.endswith("/gettoken"):
            assert request.url.params["corpsecret"] == "unit-test"
            return httpx.Response(200, json={"errcode": 0, "access_token": "test-token", "expires_in": 7200})
        payload = json.loads(request.content)
        if request.url.host == "open.feishu.cn":
            assert request.headers["authorization"] == "Bearer test-token"
            assert json.loads(payload["content"]) == {"text": "回复"}
        else:
            assert payload["touser"] == "user" and payload["agentid"] == 1001
            assert request.url.params["access_token"] == "test-token"
        return httpx.Response(200, json={"code": 0, "errcode": 0})
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: original_client(
        transport=httpx.MockTransport(transport), **kwargs))
    feishu = FeishuSender("app", "unit-test")
    wecom = WeComSender("corp", "unit-test", "1001")
    for _ in range(2):
        feishu("message", "回复")
        wecom("user", "回复")
    assert len(requests) == 6  # 各认证一次，各发消息两次。
