"""SQLite 持久化与中文 BM25 / 向量混合检索。"""

import json
import re
import sqlite3
import threading
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from uuid import uuid4

import jieba
import numpy as np
from rank_bm25 import BM25Plus

from docqa.chunk import chunk_text


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...


@dataclass
class Hit:
    chunk_id: int
    doc_name: str
    text: str
    score: float


_STOPWORDS = frozenset((
    "的", "了", "是", "在", "和", "与", "或", "及", "吗", "呢", "啊", "有", "我", "你", "他",
    "她", "它", "我们", "你们", "请问", "什么", "怎么", "如何", "几", "多少",
))


def _tokens(text: str) -> list[str]:
    return [word.lower() for word in jieba.lcut(text)
            if re.search(r"[\w]", word) and word not in _STOPWORDS]


def _vectors(embedder: Embedder, texts: list[str]) -> np.ndarray:
    vectors = np.asarray(embedder.embed(texts), dtype=np.float32)
    if (vectors.ndim != 2 or vectors.shape[0] != len(texts)
            or vectors.shape[1] == 0 or not np.isfinite(vectors).all()):
        raise ValueError("嵌入接口必须返回与输入等长、维度一致的有限数值向量")
    return vectors


class KnowledgeBase:
    def __init__(self, db_path: str | Path, embedder: Embedder | None = None):
        if str(db_path) != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.embedder = embedder
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(db_path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.executescript("""
            CREATE TABLE IF NOT EXISTS documents (
                id INTEGER PRIMARY KEY, name TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS chunks (
                id INTEGER PRIMARY KEY, doc_id INTEGER NOT NULL,
                text TEXT NOT NULL, embedding BLOB,
                FOREIGN KEY(doc_id) REFERENCES documents(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS chunks_doc_id ON chunks(doc_id);
            CREATE TABLE IF NOT EXISTS question_logs (
                id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                channel TEXT NOT NULL,
                question TEXT NOT NULL,
                answer TEXT NOT NULL,
                not_found INTEGER NOT NULL,
                doc_names TEXT NOT NULL,
                helpful INTEGER,
                comment TEXT NOT NULL DEFAULT ''
            );
        """)

    def close(self):
        with self._lock:
            self._db.close()

    def record_answer(self, question: str, text: str, channel: str,
                      not_found: bool, doc_names: list[str], log_questions: bool = True) -> str:
        log_id = uuid4().hex
        with self._lock, self._db:
            self._db.execute("""
                INSERT INTO question_logs(id, channel, question, answer, not_found, doc_names)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (log_id, channel, question if log_questions else "",
                  text if log_questions else "", int(not_found),
                  json.dumps(list(dict.fromkeys(doc_names)), ensure_ascii=False)))
        return log_id

    def record_feedback(self, log_id: str, helpful: bool, comment: str = "") -> bool:
        with self._lock, self._db:
            return self._db.execute("""
                UPDATE question_logs SET helpful = ?, comment = ? WHERE id = ?
            """, (int(helpful), comment, log_id)).rowcount > 0

    def stats(self, log_questions: bool = True) -> dict:
        with self._lock:
            totals = self._db.execute("""
                SELECT COUNT(*) AS total, COALESCE(SUM(helpful = 1), 0) AS helpful,
                       COALESCE(SUM(helpful = 0), 0) AS unhelpful,
                       COALESCE(SUM(not_found), 0) AS not_found FROM question_logs
            """).fetchone()
            channels = self._db.execute("""
                SELECT channel, COUNT(*) AS count FROM question_logs GROUP BY channel
            """).fetchall()
            unanswered = self._db.execute("""
                SELECT question, COUNT(*) AS count FROM question_logs
                WHERE not_found = 1 AND question <> ''
                GROUP BY question ORDER BY count DESC, question ASC LIMIT 10
            """).fetchall() if log_questions else []
        return {**dict(totals), "by_channel": {row["channel"]: row["count"] for row in channels},
                "top_unanswered": [dict(row) for row in unanswered]}

    def add_document(self, name: str, text: str) -> int:
        chunks = chunk_text(text)
        vectors = _vectors(self.embedder, chunks) if self.embedder and chunks else None
        with self._lock, self._db:
            if vectors is not None:
                existing = self._db.execute(
                    "SELECT embedding FROM chunks WHERE embedding IS NOT NULL LIMIT 1"
                ).fetchone()
                if existing and len(existing[0]) != vectors.shape[1] * 4:
                    raise ValueError("向量维度与知识库不一致，请使用同一嵌入模型重新建库")
            doc_id = self._db.execute("INSERT INTO documents(name) VALUES (?)", (name,)).lastrowid
            self._db.executemany(
                "INSERT INTO chunks(doc_id, text, embedding) VALUES (?, ?, ?)",
                [(doc_id, text, vectors[i].tobytes() if vectors is not None else None)
                 for i, text in enumerate(chunks)],
            )
        return doc_id

    def list_documents(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute("""
                SELECT d.id, d.name, d.created_at, COUNT(c.id) AS chunks
                FROM documents d LEFT JOIN chunks c ON c.doc_id = d.id
                GROUP BY d.id ORDER BY d.id
            """).fetchall()
        return [dict(row) for row in rows]

    def delete_document(self, doc_id: int) -> bool:
        with self._lock, self._db:
            return self._db.execute("DELETE FROM documents WHERE id = ?", (doc_id,)).rowcount > 0

    def search(self, question: str, k: int = 4) -> list[Hit]:
        if k <= 0 or not question.strip():
            return []
        with self._lock:
            rows = self._db.execute("""
                SELECT c.id, d.name, c.text, c.embedding FROM chunks c
                JOIN documents d ON d.id = c.doc_id ORDER BY c.id
            """).fetchall()
        if not rows:
            return []
        corpus = [_tokens(row["text"]) for row in rows]
        query = _tokens(question)
        lexical = {}
        if query and any(corpus):
            # BM25Plus 的 IDF 在单文档库中仍为正。delta=0 消除未命中的基线分数。
            scores = BM25Plus(corpus, delta=0).get_scores(query)
            lexical = {i: float(score) for i, score in enumerate(scores) if score > 0}
        semantic = {}
        if self.embedder and any(row["embedding"] is not None for row in rows):
            vector = _vectors(self.embedder, [question])[0]
            query_norm = float(np.linalg.norm(vector))
            for i, row in enumerate(rows):
                if row["embedding"] is None:
                    continue
                stored = np.frombuffer(row["embedding"], dtype=np.float32)
                if stored.shape != vector.shape:
                    raise ValueError("查询向量与知识库维度不一致")
                denominator = query_norm * float(np.linalg.norm(stored))
                cosine = float(np.dot(vector, stored) / denominator) if denominator else 0.0
                if cosine > 0:
                    semantic[i] = cosine
        scores = lexical
        if self.embedder:
            scores = defaultdict(float)
            for ranking in (lexical, semantic):
                for rank, index in enumerate(sorted(ranking, key=ranking.get, reverse=True), 1):
                    scores[index] += 1 / (60 + rank)
        indices = sorted(scores, key=scores.get, reverse=True)[:k]
        return [Hit(rows[i]["id"], rows[i]["name"], rows[i]["text"], scores[i]) for i in indices]
