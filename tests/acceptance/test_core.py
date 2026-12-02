"""验收测试：文档问答机器人核心（抽取、切块、检索、回答、Web API）。由总指挥编写，执行者不得修改。"""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from docqa.answer import NOT_FOUND_TEXT, answer
from docqa.app import Settings, create_app
from docqa.chunk import chunk_text
from docqa.extract import extract_text
from docqa.llm import FakeLLM
from docqa.store import KnowledgeBase

POLICY = (
    "员工请假制度\n\n"
    "年假：入职满一年的员工每年享有 5 天带薪年假，满十年享有 10 天。年假需提前三个工作日在系统中申请。\n\n"
    "病假：病假需提供医院证明，病假期间工资按基本工资的 80% 发放。\n\n"
    "报销制度\n\n"
    "差旅报销需在出差结束后 15 天内提交，超过期限财务不予受理。住宿标准为一线城市每晚 500 元以内。"
)


def test_extract_txt_md_docx(tmp_path):
    (tmp_path / "a.txt").write_text("你好", encoding="utf-8")
    (tmp_path / "b.md").write_text("# 标题\n内容", encoding="utf-8")
    import docx
    d = docx.Document()
    d.add_paragraph("第一段")
    d.add_paragraph("第二段")
    d.save(tmp_path / "c.docx")
    assert extract_text(tmp_path / "a.txt") == "你好"
    assert "内容" in extract_text(tmp_path / "b.md")
    t = extract_text(tmp_path / "c.docx")
    assert "第一段" in t and "第二段" in t
    (tmp_path / "d.exe").write_bytes(b"MZ")
    with pytest.raises(ValueError):
        extract_text(tmp_path / "d.exe")


def test_chunk_respects_size_and_overlap():
    text = "。".join(f"第{i}句话说明一些内容" for i in range(200)) + "。"
    chunks = chunk_text(text, size=120, overlap=30)
    assert len(chunks) > 5
    assert all(len(c) <= 120 for c in chunks)
    joined = "".join(chunks)
    for i in (0, 57, 199):
        assert f"第{i}句话" in joined
    # 相邻块有重叠
    assert any(chunks[0][-10:] in chunks[1] for _ in [0])
    # 超长无标点文本也能被硬切
    assert all(len(c) <= 50 for c in chunk_text("字" * 300, size=50, overlap=10))
    assert chunk_text("", size=50, overlap=10) == []


def test_kb_add_search_delete(tmp_path):
    kb = KnowledgeBase(tmp_path / "kb.sqlite")
    doc_id = kb.add_document("制度.txt", POLICY)
    docs = kb.list_documents()
    assert len(docs) == 1 and docs[0]["name"] == "制度.txt" and docs[0]["chunks"] >= 1
    hits = kb.search("年假有几天", k=2)
    assert hits and "年假" in hits[0].text and hits[0].doc_name == "制度.txt"
    hits = kb.search("出差报销期限", k=2)
    assert "15 天" in hits[0].text
    # 持久化：重新打开仍可检索
    kb2 = KnowledgeBase(tmp_path / "kb.sqlite")
    assert kb2.search("病假工资", k=1)[0].text.find("80%") >= 0
    kb2.delete_document(doc_id)
    assert kb2.list_documents() == [] and kb2.search("年假", k=2) == []


def test_answer_uses_llm_with_context_and_citations(tmp_path):
    kb = KnowledgeBase(tmp_path / "kb.sqlite")
    kb.add_document("制度.txt", POLICY)
    llm = FakeLLM(["入职满一年有 5 天年假 [1]"])
    a = answer("年假有几天？", kb, llm, k=3)
    assert a.used_llm and a.text == "入职满一年有 5 天年假 [1]"
    assert a.citations and a.citations[0].doc_name == "制度.txt"
    prompt = "\n".join(m["content"] for m in llm.calls[0])
    assert "年假" in prompt and "[1]" in prompt and "年假有几天" in prompt


def test_answer_not_found_does_not_call_llm(tmp_path):
    kb = KnowledgeBase(tmp_path / "kb.sqlite")
    kb.add_document("制度.txt", POLICY)
    llm = FakeLLM(["不应被调用"])
    a = answer("量子计算机的原理是什么", kb, llm)
    assert a.text == NOT_FOUND_TEXT and not a.used_llm and llm.calls == []


def test_answer_without_llm_is_extractive(tmp_path):
    kb = KnowledgeBase(tmp_path / "kb.sqlite")
    kb.add_document("制度.txt", POLICY)
    a = answer("病假工资怎么算", kb, None)
    assert not a.used_llm and "80%" in a.text and a.citations


@pytest.fixture()
def client(tmp_path):
    s = Settings(db_path=tmp_path / "kb.sqlite", admin_token="secret-token", llm_spec="fake")
    app = create_app(s, llm=FakeLLM(["根据制度，满一年 5 天 [1]"]))
    return TestClient(app)


def test_api_upload_requires_token_and_ask(client):
    files = {"file": ("制度.txt", POLICY.encode("utf-8"), "text/plain")}
    assert client.post("/api/docs", files=files).status_code == 401
    assert client.post("/api/docs", files=files, headers={"X-Admin-Token": "wrong"}).status_code == 401
    r = client.post("/api/docs", files=files, headers={"X-Admin-Token": "secret-token"})
    assert r.status_code == 200 and r.json()["chunks"] >= 1
    doc_id = r.json()["id"]
    assert client.get("/api/docs", headers={"X-Admin-Token": "secret-token"}).json()[0]["name"] == "制度.txt"

    r = client.post("/api/ask", json={"question": "年假几天"})
    body = r.json()
    assert r.status_code == 200 and body["answer"].startswith("根据制度")
    assert body["citations"][0]["doc"] == "制度.txt" and body["citations"][0]["text"]

    assert client.post("/api/ask", json={"question": ""}).status_code == 422
    assert client.post("/api/ask", json={"question": "长" * 1001}).status_code == 422
    assert client.delete(f"/api/docs/{doc_id}", headers={"X-Admin-Token": "secret-token"}).status_code == 200


def test_upload_rejects_bad_type_and_traversal_name(client):
    h = {"X-Admin-Token": "secret-token"}
    r = client.post("/api/docs", files={"file": ("x.exe", b"MZ", "application/octet-stream")}, headers=h)
    assert r.status_code == 400
    r = client.post("/api/docs", files={"file": ("../../evil.txt", "内容".encode(), "text/plain")}, headers=h)
    assert r.status_code == 200 and r.json()["name"] == "evil.txt"


def test_chat_page_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
