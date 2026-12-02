"""按关键词离线评测问答效果，并生成 Markdown 报告。"""

import argparse
import html
from pathlib import Path

import yaml

from docqa.answer import NOT_FOUND_TEXT, answer
from docqa.llm import from_spec
from docqa.store import KnowledgeBase


def load_cases(path: str | Path) -> list[dict]:
    with Path(path).open(encoding="utf-8") as stream:
        cases = yaml.safe_load(stream)
    if not isinstance(cases, list):
        raise TypeError("评测用例必须是 YAML 列表")
    for index, case in enumerate(cases, 1):
        if not isinstance(case, dict):
            raise TypeError(f"第 {index} 条用例必须是对象")
        question = case.get("question")
        keywords = case.get("expect_keywords", [])
        not_found = case.get("expect_not_found", False)
        doc = case.get("expect_doc")
        if not isinstance(question, str) or not question.strip() or len(question) > 1000:
            raise ValueError(f"第 {index} 条 question 必须为 1 到 1000 字的非空问题")
        if not isinstance(not_found, bool):
            raise TypeError(f"第 {index} 条 expect_not_found 必须为布尔值")
        if (not isinstance(keywords, list)
                or any(not isinstance(word, str) or not word.strip() for word in keywords)
                or (not not_found and not keywords)):
            raise ValueError(f"第 {index} 条 expect_keywords 必须为非空字符串列表")
        if doc is not None and (not isinstance(doc, str) or not doc.strip()):
            raise ValueError(f"第 {index} 条 expect_doc 必须为非空字符串")
    return cases


def evaluate(kb, llm, cases: list[dict]) -> dict:
    details = []
    answerable = retrieval_hits = answer_hits = not_found_correct = 0
    for case in cases:
        result = answer(case["question"], kb, llm)
        not_found = result.text == NOT_FOUND_TEXT
        expect_not_found = case.get("expect_not_found", False)
        keywords = case.get("expect_keywords", [])
        doc = case.get("expect_doc")
        retrieval_hit = answer_hit = False
        if expect_not_found:
            not_found_correct += int(not_found)
        else:
            answerable += 1
            retrieval_hit = (any(cite.doc_name == doc for cite in result.citations) if doc
                             else any(word in cite.text for cite in result.citations
                                      for word in keywords))
            answer_hit = any(word in result.text for word in keywords)
            retrieval_hits += int(retrieval_hit)
            answer_hits += int(answer_hit)
        details.append({
            "question": case["question"], "retrieval_hit": retrieval_hit,
            "answer_hit": answer_hit, "not_found": not_found, "answer": result.text,
            "citations": [{"chunk_id": cite.chunk_id, "doc": cite.doc_name, "text": cite.text}
                          for cite in result.citations],
            "expect_not_found": expect_not_found,
        })
    return {"total": len(cases), "answerable": answerable,
            "unanswerable": len(cases) - answerable,
            "retrieval_hit_rate": retrieval_hits / answerable if answerable else 0.0,
            "answer_hit_rate": answer_hits / answerable if answerable else 0.0,
            "not_found_correct": not_found_correct, "details": details}


def _cell(value) -> str:
    return (html.escape(str(value), quote=False).replace("\\", "\\\\").replace("|", "\\|")
            .replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br>"))


def markdown_report(report: dict) -> str:
    lines = ["# 文档问答效果评测报告", "", "## 总览", "", "| 指标 | 结果 |", "| --- | --- |",
             f"| 总用例数 | {report['total']} |",
             f"| 应可回答 / 应拒答 | {report['answerable']} / {report['unanswerable']} |",
             f"| 检索命中率 | {report['retrieval_hit_rate']:.2%} |",
             f"| 答案命中率 | {report['answer_hit_rate']:.2%} |",
             f"| 正确拒答数 | {report['not_found_correct']} / {report['unanswerable']} |", "",
             "命中率仅以应可回答用例为分母；正确拒答要求答案等于系统拒答文本。",
             "关键词命中衡量文本覆盖，不代表答案事实或制度解释完全正确。", "", "## 逐条明细", "",
             "| 问题 | 预期 | 检索命中 | 答案命中 | 拒答 | 回答 | 引用文档 |",
             "| --- | --- | --- | --- | --- | --- | --- |"]
    failures = []
    for detail in report["details"]:
        expected_nf = detail["expect_not_found"]
        citations = "、".join(dict.fromkeys(cite["doc"] for cite in detail["citations"]))
        columns = [detail["question"], "应拒答" if expected_nf else "应可回答",
                   "—" if expected_nf else ("是" if detail["retrieval_hit"] else "否"),
                   "—" if expected_nf else ("是" if detail["answer_hit"] else "否"),
                   "是" if detail["not_found"] else "否", detail["answer"], citations or "无"]
        lines.append("| " + " | ".join(_cell(value) for value in columns) + " |")
        if ((expected_nf and not detail["not_found"])
                or (not expected_nf and (not detail["retrieval_hit"] or not detail["answer_hit"]
                                         or detail["not_found"]))):
            failures.append(detail)
    lines.extend(["", "## 失败用例的改进建议", ""])
    for detail in failures:
        if detail["expect_not_found"]:
            suggestion = "改写问法，明确资料范围；调整切块，排查无关片段误命中；确需支持该问题时补文档。"
        elif not detail["retrieval_hit"]:
            suggestion = "补文档，确认有对应制度；改写问法，使用原文术语；调整切块，保留完整问题上下文。"
        else:
            suggestion = "调整切块，避免答案与条件分离；改写问法，明确所问事项；资料缺少细节时补文档。"
        lines.append(f"- {_cell(detail['question'])}：{suggestion}")
    if not failures:
        lines.append("本组用例全部通过，暂无失败用例；可继续补充真实用户问法。")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", type=Path, help="YAML 用例路径")
    parser.add_argument("--db", type=Path, default=Path("data/kb.sqlite"), help="已有知识库路径")
    parser.add_argument("-o", "--output", type=Path, required=True, help="Markdown 报告路径")
    parser.add_argument("--llm", default="none", help="none（离线抽取）、fake 或 provider[:model]")
    args = parser.parse_args()
    if not args.db.is_file():
        parser.error("知识库不存在，请先上传文档并检查 --db 路径")
    try:
        cases = load_cases(args.cases)
        llm = from_spec(args.llm)
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        parser.error(str(exc))
    kb = KnowledgeBase(args.db)
    try:
        report = evaluate(kb, llm, cases)
    finally:
        kb.close()
    args.output.write_text(markdown_report(report), encoding="utf-8")
    print(f"评测完成：{report['total']} 条，报告已写入 {args.output}")


if __name__ == "__main__":
    main()
