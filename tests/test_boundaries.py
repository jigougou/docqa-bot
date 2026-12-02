"""核心模块的持久化、输入边界及模型协议验证。"""

import json
from itertools import pairwise
from pathlib import Path

import httpx
import numpy as np
import pytest
from docx import Document
from fastapi.testclient import TestClient

from docqa.answer import NOT_FOUND_TEXT, answer
from docqa.app import Settings, create_app
from docqa.chunk import chunk_text
from docqa.extract import extract_text
from docqa.llm import (
    FakeLLM,
    LLMResult,
    OpenAICompatEmbedder,
    OpenAICompatLLM,
    from_spec,
)
from docqa.store import KnowledgeBase


def test_gbk_and_table_extraction(tmp_path):
    path = tmp_path / "制度.TXT"
    path.write_bytes("带薪年假".encode("gbk"))
    assert extract_text(path) == "带薪年假"
    document = Document()
    document.add_paragraph("表格之前")
    document.add_table(rows=1, cols=2).rows[0].cells[1].text = "表格中的制度"
    document.add_paragraph("表格之后")
    path = tmp_path / "制度.docx"
    document.save(path)
    text = extract_text(path)
    assert text.index("表格之前") < text.index("表格中的制度") < text.index("表格之后")


@pytest.mark.parametrize("size,overlap", [(1, 0), (8, 0), (13, 4), (20, 19)])
def test_chunk_coverage_and_exact_overlap(size, overlap):
    text = "甲乙丙丁。第一段\n\n第二段；第三句话！" * 4 + "终点"
    chunks = chunk_text(text, size=size, overlap=overlap)
    assert all(0 < len(chunk) <= size for chunk in chunks)
    reconstructed = chunks[0] + "".join(chunk[overlap:] for chunk in chunks[1:])
    assert reconstructed == text
    if overlap:
        assert all(a[-overlap:] == b[:overlap] for a, b in pairwise(chunks))


@pytest.mark.parametrize("size,overlap", [(0, 0), (4, 4), (4, -1)])
def test_invalid_chunk_parameters(size, overlap):
    with pytest.raises(ValueError):
        chunk_text("文档", size=size, overlap=overlap)


class FixedEmbedder:
    def embed(self, texts):
        return [[1.0, 0.0] if "年假" in text or "休息" in text else [-1.0, 0.0] for text in texts]


def test_vectors_survive_reopen_and_delete(tmp_path):
    path = tmp_path / "kb.sqlite"
    with_vectors = KnowledgeBase(path, embedder=FixedEmbedder())
    relevant = with_vectors.add_document("休假", "年假为五天。")
    with_vectors.add_document("报销", "差旅报销有期限。")
    with_vectors.close()
    kb = KnowledgeBase(path, embedder=FixedEmbedder())
    assert kb.search("休息")[0].doc_name == "休假"
    assert all(hit.score > 0 for hit in kb.search("休息"))
    assert kb.delete_document(relevant)
    assert kb.search("休息") == []
    kb.close()


def test_invalid_vectors_are_atomic(tmp_path):
    class InvalidEmbedder:
        def embed(self, texts):
            return [[np.nan]] * len(texts)
    kb = KnowledgeBase(tmp_path / "kb.sqlite", embedder=InvalidEmbedder())
    with pytest.raises(ValueError):
        kb.add_document("制度", "年假五天")
    assert kb.list_documents() == []
    kb.close()


def test_empty_and_unrelated_do_not_use_llm(tmp_path):
    kb = KnowledgeBase(tmp_path / "kb.sqlite")
    fake = FakeLLM(["不应出现"])
    assert answer("年假", kb, fake).text == NOT_FOUND_TEXT
    kb.add_document("标点", "！！！？？？")
    assert kb.search("年假") == []
    assert fake.calls == []
    kb.close()


def test_compound_terms_do_not_match_unrelated_subwords(tmp_path):
    kb = KnowledgeBase(tmp_path / "kb.sqlite")
    kb.add_document("财务制度", "奖金计算方法由财务部门解释。")
    assert kb.search("量子计算机的原理是什么") == []
    kb.close()


def test_fake_sequence_callback_and_default():
    messages = [{"role": "user", "content": "问" * 80}]
    fake = FakeLLM(["甲", LLMResult("乙")])
    assert [fake.chat(messages).text for _ in range(3)] == ["甲", "乙", "乙"]
    messages[0]["content"] = "变化"
    assert fake.calls[0][0]["content"] == "问" * 80
    assert FakeLLM(lambda m: m[-1]["content"]).chat(messages).text == "变化"
    assert FakeLLM().chat([{"role": "user", "content": "问" * 80}]).text == "FAKE:" + "问" * 50


def test_compatible_clients_and_env(monkeypatch):
    def transport(request):
        payload = json.loads(request.content)
        assert request.headers["authorization"] == "Bearer unit-test"
        if request.url.path.endswith("/embeddings"):
            assert payload["input"] == ["甲", "乙"]
            return httpx.Response(200, json={"data": [
                {"index": 1, "embedding": [0, 1]}, {"index": 0, "embedding": [1, 0]},
            ]})
        return httpx.Response(200, json={"choices": [{"message": {"content": "答 [1]"}}],
                                         "usage": {"prompt_tokens": 10, "completion_tokens": 3}})
    options = {"base_url": "https://model.invalid/v1/", "api_key": "unit-test", "model": "demo",
               "transport": httpx.MockTransport(transport)}
    assert OpenAICompatLLM(**options).chat([]).usage.total_tokens == 13
    assert OpenAICompatEmbedder(**options).embed(["甲", "乙"]) == [[1, 0], [0, 1]]
    monkeypatch.setenv("DEEPSEEK_API_KEY", "unit-test")
    monkeypatch.setenv("DOCQA_BASE_URL", "https://model.invalid/v1")
    assert from_spec("deepseek:custom").model == "custom"
    monkeypatch.setenv("DOCQA_ADMIN_TOKEN", "unit-test")
    assert Settings.from_env().admin_token == "unit-test"


def test_upload_limits_auth_and_bad_documents(tmp_path):
    with TestClient(create_app(Settings(db_path=tmp_path / "off.sqlite"))) as client:
        assert client.get("/api/docs").status_code == 403
        assert client.delete("/api/docs/1").status_code == 403
    settings = Settings(db_path=tmp_path / "on.sqlite", admin_token="unit-test")
    headers = {"X-Admin-Token": "unit-test"}
    with TestClient(create_app(settings)) as client:
        assert client.post("/api/ask", json={"question": "  "}).status_code == 422
        for name, raw, status in [("empty.txt", b" \n", 400), ("broken.pdf", b"broken", 400),
                                   ("big.txt", b"x" * (10 * 1024 * 1024 + 1), 413)]:
            assert client.post("/api/docs", files={"file": (name, raw)}, headers=headers).status_code == status
        response = client.post("/api/docs", files={"file": (r"C:\fakepath\制度.TXT", "年假五天".encode())},
                               headers=headers)
        assert response.status_code == 200 and response.json()["name"] == "制度.TXT"
        assert client.delete("/api/docs/999999", headers=headers).status_code == 404
        assert client.post("/api/ask", json={"question": "年假"}).json()["used_llm"] is False
    assert not (tmp_path / "制度.TXT").exists()
    assert not Path("制度.TXT").exists()
