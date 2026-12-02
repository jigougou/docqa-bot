"""量化结果的持久化、隐私边界及评测分母验证。"""

import base64
import hashlib
import json
import sqlite3
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from docqa.answer import NOT_FOUND_TEXT, answer_and_log
from docqa.app import Settings, create_app
from docqa.channels.wecom import WeComCrypto
from docqa.evaluate import evaluate, load_cases, markdown_report
from docqa.llm import FakeLLM
from docqa.store import KnowledgeBase


def test_logs_persist_feedback_overwrites_and_document_deletion(tmp_path):
    path = tmp_path / "kb.sqlite"
    app = create_app(Settings(db_path=path, admin_token="token"))
    with TestClient(app) as client:
        doc_id = app.state.kb.add_document("制度.md", "年假为 5 天。")
        first = client.post("/api/ask", json={"question": "年假"}).json()
        assert UUID(first["id"]).version == 4 and len(first["id"]) == 32
        assert client.post("/api/feedback", json={
            "id": first["id"], "helpful": False, "comment": "旧评论",
        }).status_code == 200
        assert client.post("/api/feedback", json={
            "id": first["id"], "helpful": True,
        }).status_code == 200
        assert client.post("/api/feedback", json={
            "id": first["id"], "helpful": "false",
        }).status_code == 422
        assert app.state.kb.delete_document(doc_id)
        for _ in range(3):
            client.post("/api/ask", json={"question": "量子纠缠"})
        for index in range(12):
            client.post("/api/ask", json={"question": f"不存在的资料{index}"})
    with TestClient(create_app(Settings(db_path=path, admin_token="token"))) as client:
        stats = client.get("/api/stats", headers={"X-Admin-Token": "token"}).json()
        assert (stats["total"], stats["helpful"], stats["unhelpful"]) == (16, 1, 0)
        assert stats["not_found"] == 15 and stats["by_channel"] == {"web": 16}
        assert len(stats["top_unanswered"]) == 10
        assert stats["top_unanswered"][0] == {"question": "量子纠缠", "count": 3}
    with sqlite3.connect(path) as connection:
        row = connection.execute(
            "SELECT comment, doc_names, created_at FROM question_logs WHERE id = ?",
            (first["id"],),
        ).fetchone()
        assert row[0] == "" and json.loads(row[1]) == ["制度.md"] and row[2]


@pytest.mark.parametrize("value,expected", [("false", False), ("0", False), (" TRUE ", True)])
def test_privacy_environment_boolean(monkeypatch, value, expected):
    monkeypatch.setenv("DOCQA_LOG_QUESTIONS", value)
    assert Settings.from_env().log_questions is expected


def test_privacy_retains_metadata_without_question_or_answer(tmp_path):
    path = tmp_path / "private.sqlite"
    kb = KnowledgeBase(path)
    kb.add_document("制度.md", "年假为五天。")
    result = answer_and_log("年假私密问题", kb, FakeLLM("私密答案"), "feishu", False)
    assert kb.stats()["total"] == 1
    assert kb.record_feedback(result.id, False)
    assert kb.stats()["unhelpful"] == 1
    assert kb.stats()["top_unanswered"] == []
    kb.close()
    with sqlite3.connect(path) as connection:
        row = connection.execute(
            "SELECT question, answer, channel, not_found, doc_names FROM question_logs",
        ).fetchone()
        assert row == ("", "", "feishu", 0, '["制度.md"]')
    raw = path.read_bytes()
    assert "私密问题".encode() not in raw and "私密答案".encode() not in raw


@pytest.mark.parametrize("log_questions", [True, False])
def test_channel_logs_share_privacy_and_feishu_deduplication(tmp_path, log_questions):
    key = base64.b64encode(bytes(range(32))).decode().rstrip("=")
    settings = Settings(db_path=tmp_path / "channels.sqlite", log_questions=log_questions,
                        admin_token="token", feishu_verification_token="verify",
                        wecom_corp_id="corp", wecom_token="verify", wecom_aes_key=key)
    app = create_app(settings, feishu_sender=lambda *args: None, wecom_sender=lambda *args: None)
    app.state.kb.add_document("制度.md", "年假为五天。")
    with TestClient(app) as client:
        event = {"schema": "2.0", "header": {"token": "verify", "event_id": "ev1",
                 "event_type": "im.message.receive_v1"}, "event": {"message": {
                     "message_id": "msg1", "message_type": "text", "chat_type": "p2p",
                     "content": json.dumps({"text": "年假"})}}}
        for _ in range(2):
            assert client.post("/feishu/events", json=event).status_code == 200
        crypto = WeComCrypto("verify", key, "corp")
        encrypted = crypto.encrypt("<xml><MsgType>text</MsgType><FromUserName>user</FromUserName>"
                                   "<Content>量子纠缠</Content></xml>")
        signature = hashlib.sha1("".join(sorted(["verify", "1", "n", encrypted])).encode()).hexdigest()
        response = client.post("/wecom/callback", content=f"<xml><Encrypt>{encrypted}</Encrypt></xml>",
                               params={"timestamp": "1", "nonce": "n", "msg_signature": signature})
        assert response.status_code == 200
        stats = client.get("/api/stats", headers={"X-Admin-Token": "token"}).json()
        assert stats["total"] == 2 and stats["by_channel"] == {"feishu": 1, "wecom": 1}
        assert stats["not_found"] == 1
        assert stats["top_unanswered"] == ([{"question": "量子纠缠", "count": 1}]
                                            if log_questions else [])


@pytest.mark.parametrize("content", [
    "{}", "- question: ' '", "- question: 年假\n  expect_keywords: 五天",
    "- question: 年假\n  expect_keywords: ['']", "- question: 年假\n  expect_not_found: 'false'",
    "!!python/object/apply:os.system ['false']",
])
def test_yaml_rejects_invalid_or_unsafe_cases(tmp_path, content):
    import yaml

    path = tmp_path / "cases.yaml"
    path.write_text(content, encoding="utf-8")
    with pytest.raises((TypeError, ValueError, yaml.YAMLError)):
        load_cases(path)


def test_report_escapes_multiline_table_cells_and_html(tmp_path):
    kb = KnowledgeBase(tmp_path / "kb.sqlite")
    report = evaluate(kb, None, [{"question": "<script>|\n问题", "expect_not_found": True}])
    markdown = markdown_report(report)
    assert "<script>" not in markdown and "&lt;script&gt;\\|<br>问题" in markdown
    kb.close()


def test_evaluate_denominators_rejections_and_keyword_matching(tmp_path):
    kb = KnowledgeBase(tmp_path / "kb.sqlite")
    kb.add_document("制度.md", "年假为五天。")
    cases = [
        {"question": "年假", "expect_keywords": ["不存在", "五天"]},
        {"question": "年假", "expect_keywords": ["五天"], "expect_doc": "别的文档"},
        {"question": "量子纠缠", "expect_not_found": True},
        {"question": "年假", "expect_not_found": True},
    ]
    report = evaluate(kb, None, cases)
    assert report["retrieval_hit_rate"] == 0.5 and report["answer_hit_rate"] == 1.0
    assert report["answerable"] == 2 and report["unanswerable"] == 2
    assert report["not_found_correct"] == 1
    assert kb.stats()["total"] == 0  # 评测不污染线上统计。
    empty = evaluate(kb, None, [])
    assert empty["total"] == 0 and empty["retrieval_hit_rate"] == 0.0
    refusals = evaluate(kb, None, [{"question": "量子纠缠", "expect_not_found": True}])
    assert refusals["answer_hit_rate"] == 0.0 and refusals["not_found_correct"] == 1
    model_refusal = evaluate(kb, FakeLLM(NOT_FOUND_TEXT), [
        {"question": "年假", "expect_not_found": True},
    ])
    assert model_refusal["details"][0]["not_found"] is True
    assert model_refusal["not_found_correct"] == 1
    markdown = markdown_report(report)
    assert "补文档" in markdown and "改写问法" in markdown and "调整切块" in markdown
    kb.close()
