"""验收测试：飞书机器人、企业微信自建应用回调。加解密用测试里独立写的参考实现来生成数据。由总指挥编写，执行者不得修改。"""
import base64
import hashlib
import json
import os
import struct

import pytest
from Crypto.Cipher import AES
from fastapi.testclient import TestClient

from docqa.app import Settings, create_app
from docqa.channels.feishu import decrypt_event, verify_signature
from docqa.channels.wecom import WeComCrypto
from docqa.llm import FakeLLM

POLICY = "年假：入职满一年的员工每年享有 5 天带薪年假。病假工资按基本工资的 80% 发放。"

# ---------- 参考实现（按官方文档） ----------

def ref_feishu_encrypt(key: str, plaintext: str) -> str:
    k = hashlib.sha256(key.encode()).digest()
    iv = os.urandom(16)
    raw = plaintext.encode()
    pad = 16 - len(raw) % 16
    raw += bytes([pad]) * pad
    return base64.b64encode(iv + AES.new(k, AES.MODE_CBC, iv).encrypt(raw)).decode()


def ref_feishu_sign(ts, nonce, key, body: bytes):
    return hashlib.sha256((ts + nonce + key).encode() + body).hexdigest()


AES_KEY = base64.b64encode(os.urandom(32)).decode().rstrip("=")  # 43 位
CORP = "ww1234567890abcdef"
TOKEN = "wecomtoken"


def ref_wecom_encrypt(text: str, corp=CORP) -> str:
    key = base64.b64decode(AES_KEY + "=")
    msg = text.encode()
    raw = os.urandom(16) + struct.pack(">I", len(msg)) + msg + corp.encode()
    pad = 32 - len(raw) % 32
    raw += bytes([pad]) * pad
    return base64.b64encode(AES.new(key, AES.MODE_CBC, key[:16]).encrypt(raw)).decode()


def ref_wecom_sig(ts, nonce, enc, token=TOKEN):
    return hashlib.sha1("".join(sorted([token, ts, nonce, enc])).encode()).hexdigest()


# ---------- 纯函数 ----------

def test_feishu_decrypt_and_signature():
    payload = {"type": "url_verification", "challenge": "c1", "token": "t"}
    enc = ref_feishu_encrypt("ekey", json.dumps(payload))
    assert decrypt_event("ekey", enc) == payload
    body = b'{"encrypt":"abc"}'
    s = ref_feishu_sign("1700000000", "n1", "ekey", body)
    assert verify_signature("1700000000", "n1", "ekey", body, s)
    assert not verify_signature("1700000000", "n1", "ekey", body + b" ", s)


def test_wecom_crypto_compatible_with_reference():
    c = WeComCrypto(TOKEN, AES_KEY, CORP)
    enc = ref_wecom_encrypt("<xml>你好</xml>")
    assert c.decrypt(enc) == "<xml>你好</xml>"
    assert c.verify(ref_wecom_sig("1", "2", enc), "1", "2", enc)
    assert not c.verify("0" * 40, "1", "2", enc)
    with pytest.raises(ValueError):
        c.decrypt(ref_wecom_encrypt("x", corp="ww_other_corp"))
    # 自己加密的也能被自己解开（被动回复要用）
    assert c.decrypt(c.encrypt("回包")) == "回包"


# ---------- 接入 App ----------

@pytest.fixture()
def env(tmp_path):
    sent = {"feishu": [], "wecom": []}
    s = Settings(
        db_path=tmp_path / "kb.sqlite", admin_token="adm", llm_spec="fake",
        feishu_app_id="cli_x", feishu_app_secret="sec", feishu_verification_token="vtok",
        feishu_encrypt_key="",
        wecom_corp_id=CORP, wecom_token=TOKEN, wecom_aes_key=AES_KEY, wecom_agent_id="1000002",
        wecom_secret="wsec",
    )
    app = create_app(
        s, llm=FakeLLM(["满一年 5 天 [1]"]),
        feishu_sender=lambda mid, text: sent["feishu"].append((mid, text)),
        wecom_sender=lambda uid, text: sent["wecom"].append((uid, text)),
    )
    c = TestClient(app)
    c.post("/api/docs", files={"file": ("制度.txt", POLICY.encode(), "text/plain")},
           headers={"X-Admin-Token": "adm"})
    return c, sent, s


def feishu_msg_event(event_id="ev1", token="vtok", text="年假几天"):
    return {
        "schema": "2.0",
        "header": {"event_id": event_id, "event_type": "im.message.receive_v1", "token": token},
        "event": {
            "sender": {"sender_id": {"open_id": "ou_1"}},
            "message": {"message_id": "om_1", "chat_type": "p2p", "message_type": "text",
                        "content": json.dumps({"text": text})},
        },
    }


def test_feishu_url_verification(env):
    c, _, _ = env
    r = c.post("/feishu/events", json={"type": "url_verification", "challenge": "abc", "token": "vtok"})
    assert r.status_code == 200 and r.json() == {"challenge": "abc"}
    r = c.post("/feishu/events", json={"type": "url_verification", "challenge": "abc", "token": "bad"})
    assert r.status_code == 401


def test_feishu_message_reply_and_dedupe(env):
    c, sent, _ = env
    assert c.post("/feishu/events", json=feishu_msg_event()).status_code == 200
    assert sent["feishu"] == [("om_1", "满一年 5 天 [1]")]
    c.post("/feishu/events", json=feishu_msg_event())  # 同一 event_id 重推
    assert len(sent["feishu"]) == 1
    assert c.post("/feishu/events", json=feishu_msg_event("ev2", token="bad")).status_code == 401
    assert len(sent["feishu"]) == 1


def test_feishu_encrypted_event(tmp_path):
    sent = []
    s = Settings(db_path=tmp_path / "kb.sqlite", admin_token="adm", llm_spec="fake",
                 feishu_app_id="a", feishu_app_secret="b", feishu_verification_token="vtok",
                 feishu_encrypt_key="ekey")
    c = TestClient(create_app(s, llm=FakeLLM(["好的"]), feishu_sender=lambda m, t: sent.append(t)))
    c.post("/api/docs", files={"file": ("制度.txt", POLICY.encode(), "text/plain")},
           headers={"X-Admin-Token": "adm"})
    body = json.dumps({"encrypt": ref_feishu_encrypt("ekey", json.dumps(feishu_msg_event("ev9")))}).encode()
    h = {"X-Lark-Request-Timestamp": "1700000000", "X-Lark-Request-Nonce": "n",
         "X-Lark-Signature": ref_feishu_sign("1700000000", "n", "ekey", body),
         "Content-Type": "application/json"}
    assert c.post("/feishu/events", content=body, headers=h).status_code == 200
    assert sent == ["好的"]
    h["X-Lark-Signature"] = "0" * 64
    assert c.post("/feishu/events", content=body, headers=h).status_code == 401


def test_wecom_url_verify(env):
    c, _, _ = env
    echo = ref_wecom_encrypt("echo-123")
    q = {"msg_signature": ref_wecom_sig("1", "2", echo), "timestamp": "1", "nonce": "2", "echostr": echo}
    r = c.get("/wecom/callback", params=q)
    assert r.status_code == 200 and r.text == "echo-123"
    q["msg_signature"] = "0" * 40
    assert c.get("/wecom/callback", params=q).status_code == 403


def wecom_post_body(inner: str, corp=CORP):
    enc = ref_wecom_encrypt(inner, corp=corp)
    xml = f"<xml><ToUserName><![CDATA[{CORP}]]></ToUserName><Encrypt><![CDATA[{enc}]]></Encrypt><AgentID><![CDATA[1000002]]></AgentID></xml>"
    return enc, xml


def test_wecom_message(env):
    c, sent, _ = env
    inner = ("<xml><ToUserName><![CDATA[ww]]></ToUserName><FromUserName><![CDATA[zhangsan]]></FromUserName>"
             "<CreateTime>1</CreateTime><MsgType><![CDATA[text]]></MsgType><Content><![CDATA[年假几天]]></Content>"
             "<MsgId>1</MsgId><AgentID>1000002</AgentID></xml>")
    enc, xml = wecom_post_body(inner)
    q = {"msg_signature": ref_wecom_sig("1", "2", enc), "timestamp": "1", "nonce": "2"}
    r = c.post("/wecom/callback", params=q, content=xml.encode())
    assert r.status_code == 200
    assert sent["wecom"] == [("zhangsan", "满一年 5 天 [1]")]

    q["msg_signature"] = "0" * 40
    assert c.post("/wecom/callback", params=q, content=xml.encode()).status_code == 403

    enc2, xml2 = wecom_post_body(inner, corp="ww_other_corp")
    q2 = {"msg_signature": ref_wecom_sig("1", "2", enc2), "timestamp": "1", "nonce": "2"}
    assert c.post("/wecom/callback", params=q2, content=xml2.encode()).status_code == 403
    assert len(sent["wecom"]) == 1


def test_wecom_rejects_doctype(env):
    c, _, _ = env
    evil = '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><xml><Encrypt>&a;</Encrypt></xml>'
    q = {"msg_signature": "x", "timestamp": "1", "nonce": "2"}
    assert c.post("/wecom/callback", params=q, content=evil.encode()).status_code == 400


def test_channels_disabled_when_not_configured(tmp_path):
    s = Settings(db_path=tmp_path / "kb.sqlite", admin_token="adm", llm_spec="fake")
    c = TestClient(create_app(s, llm=FakeLLM()))
    assert c.post("/feishu/events", json={"type": "url_verification", "challenge": "a", "token": ""}).status_code == 404
    assert c.get("/wecom/callback", params={"msg_signature": "a", "timestamp": "1", "nonce": "2", "echostr": "x"}).status_code == 404
