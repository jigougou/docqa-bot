"""验收测试：效果量化（问答日志、点赞点踩、统计、离线评测）和管理页。由总指挥编写，执行者不得修改。"""
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from docqa.app import Settings, create_app
from docqa.evaluate import evaluate, load_cases
from docqa.llm import FakeLLM
from docqa.store import KnowledgeBase

ROOT = Path(__file__).resolve().parents[2]
POLICY = ("年假：入职满一年的员工每年享有 5 天带薪年假。\n\n病假工资按基本工资的 80% 发放。\n\n"
          "差旅报销需在出差结束后 15 天内提交。")
H = {"X-Admin-Token": "adm"}


@pytest.fixture()
def client(tmp_path):
    s = Settings(db_path=tmp_path / "kb.sqlite", admin_token="adm", llm_spec="fake")
    c = TestClient(create_app(s, llm=FakeLLM(lambda m: "答：见资料 [1]")))
    c.post("/api/docs", files={"file": ("制度.txt", POLICY.encode(), "text/plain")}, headers=H)
    return c


def test_ask_logs_and_feedback(client):
    r = client.post("/api/ask", json={"question": "年假几天"}).json()
    assert isinstance(r["id"], str) and r["id"]
    nf = client.post("/api/ask", json={"question": "量子计算原理"}).json()
    assert client.post("/api/feedback", json={"id": r["id"], "helpful": True}).status_code == 200
    assert client.post("/api/feedback", json={"id": nf["id"], "helpful": False, "comment": "没答上"}).status_code == 200
    assert client.post("/api/feedback", json={"id": "nope", "helpful": True}).status_code == 404
    assert client.post("/api/feedback", json={"id": r["id"], "helpful": True, "comment": "长" * 501}).status_code == 422

    assert client.get("/api/stats").status_code == 401
    st = client.get("/api/stats", headers=H).json()
    assert st["total"] == 2 and st["helpful"] == 1 and st["unhelpful"] == 1 and st["not_found"] == 1
    assert st["top_unanswered"][0]["question"] == "量子计算原理"


def test_logging_can_be_disabled(tmp_path):
    s = Settings(db_path=tmp_path / "kb.sqlite", admin_token="adm", llm_spec="fake", log_questions=False)
    c = TestClient(create_app(s, llm=FakeLLM()))
    r = c.post("/api/ask", json={"question": "年假几天"}).json()
    st = c.get("/api/stats", headers=H).json()
    assert st["total"] == 1 and st["top_unanswered"] == []
    assert "年假几天" not in Path(tmp_path / "kb.sqlite").read_bytes().decode("utf-8", "ignore")
    assert r["id"]


def test_admin_page(client):
    r = client.get("/admin")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert "adm" not in r.text  # 管理令牌不能写进页面


def test_evaluate(tmp_path):
    kb = KnowledgeBase(tmp_path / "kb.sqlite")
    kb.add_document("制度.txt", POLICY)
    cases = [
        {"question": "年假有几天", "expect_keywords": ["5 天"], "expect_doc": "制度.txt"},
        {"question": "病假工资怎么算", "expect_keywords": ["80%"]},
        {"question": "公司食堂几点开门", "expect_keywords": ["11 点"], "expect_not_found": True},
    ]
    rep = evaluate(kb, None, cases)
    assert rep["total"] == 3
    # 命中率只在“应该答得出”的用例上算；“应该答不出”的用例单独看是否正确拒答
    assert rep["answerable"] == 2 and rep["unanswerable"] == 1
    assert rep["retrieval_hit_rate"] == pytest.approx(1.0)
    assert rep["answer_hit_rate"] == pytest.approx(1.0)
    assert rep["not_found_correct"] == 1
    assert len(rep["details"]) == 3 and rep["details"][2]["not_found"] is True


def test_evaluate_cli(tmp_path):
    db = tmp_path / "kb.sqlite"
    KnowledgeBase(db).add_document("员工手册示例.md", (ROOT / "sample_docs" / "员工手册示例.md").read_text(encoding="utf-8"))
    cases_file = ROOT / "sample_docs" / "评测用例.yaml"
    assert len(load_cases(cases_file)) >= 10
    out = tmp_path / "评测报告.md"
    r = subprocess.run([sys.executable, "-m", "docqa.evaluate", str(cases_file), "--db", str(db), "-o", str(out)],
                       cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    text = out.read_text(encoding="utf-8")
    assert "命中率" in text and "|" in text
