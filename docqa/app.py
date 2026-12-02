"""Web 应用工厂：uvicorn docqa.app:create_app --factory。"""

import hmac
import os
import tempfile
from contextlib import asynccontextmanager
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI, File, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, StrictBool, field_validator
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers

from docqa.answer import answer_and_log
from docqa.chunk import chunk_text
from docqa.extract import SUPPORTED_EXTENSIONS, extract_text
from docqa.llm import from_spec
from docqa.store import KnowledgeBase

MAX_FILE_BYTES = 10 * 1024 * 1024
# 允许满 10MiB 文件，另留 64KiB 给 multipart 头和字段；总量仍有硬上限。
MAX_UPLOAD_BYTES = MAX_FILE_BYTES + 64 * 1024


@dataclass
class Settings:
    db_path: str | Path = "data/kb.sqlite"
    admin_token: str = ""
    llm_spec: str = ""
    feishu_app_id: str = ""
    feishu_app_secret: str = ""
    feishu_verification_token: str = ""
    feishu_encrypt_key: str = ""
    wecom_corp_id: str = ""
    wecom_token: str = ""
    wecom_aes_key: str = ""
    wecom_agent_id: str = ""
    wecom_secret: str = ""
    log_questions: bool = True
    ask_token: str = ""
    # 兼容已有离线验收回调；生产环境必须显式设为 300。
    callback_max_skew: int = 0

    def __post_init__(self):
        if (type(self.callback_max_skew) is not int or self.callback_max_skew < 0):
            raise ValueError("callback_max_skew 必须为非负整数（秒）")

    @classmethod
    def from_env(cls):
        values = {field.name: os.environ["DOCQA_" + field.name.upper()]
                  for field in fields(cls) if "DOCQA_" + field.name.upper() in os.environ}
        if "log_questions" in values:
            value = values["log_questions"].strip().lower()
            if value not in {"true", "false", "1", "0", "yes", "no", "on", "off"}:
                raise ValueError("DOCQA_LOG_QUESTIONS 必须为布尔值（true/false）")
            values["log_questions"] = value in {"true", "1", "yes", "on"}
        if "callback_max_skew" in values:
            try:
                values["callback_max_skew"] = int(values["callback_max_skew"])
            except ValueError:
                raise ValueError("DOCQA_CALLBACK_MAX_SKEW 必须为非负整数（秒）") from None
        return cls(**values)


def _require_admin(settings: Settings, token: str):
    if not settings.admin_token:
        raise HTTPException(403, "文档管理未启用，请配置 DOCQA_ADMIN_TOKEN")
    if not hmac.compare_digest(token.encode(), settings.admin_token.encode()):
        raise HTTPException(401, "管理员令牌错误")


class UploadGuard:
    """先鉴权，再限量缓冲原始正文，通过后才允许 multipart 解析。"""

    def __init__(self, app, settings: Settings):
        self.app = app
        self.settings = settings

    async def __call__(self, scope, receive, send):
        if (scope["type"] != "http" or scope["method"] != "POST"
                or scope["path"].rstrip("/") != "/api/docs"):
            await self.app(scope, receive, send)
            return
        try:
            _require_admin(self.settings, Headers(scope=scope).get("X-Admin-Token", ""))
        except HTTPException as exc:
            await JSONResponse({"detail": exc.detail}, status_code=exc.status_code)(scope, receive, send)
            return
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            part = message.get("body", b"")
            if len(body) + len(part) > MAX_UPLOAD_BYTES:
                await JSONResponse({"detail": "上传请求总大小不能超过 10MiB + 64KiB"},
                                   status_code=413)(scope, receive, send)
                return
            body.extend(part)
            if not message.get("more_body", False):
                break

        async def replay():
            nonlocal body
            if body is not None:
                buffered = bytes(body)
                body = None
                return {"type": "http.request", "body": buffered, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=1000)

    @field_validator("question")
    @classmethod
    def non_blank(cls, value):
        if not value.strip():
            raise ValueError("问题不能为空白")
        return value


class FeedbackRequest(BaseModel):
    id: str = Field(min_length=1, max_length=100)
    helpful: StrictBool
    comment: str | None = Field(default=None, max_length=500)


def create_app(settings: Settings | None = None, llm=None,
               feishu_sender=None, wecom_sender=None, callback_clock=None) -> FastAPI:
    settings = settings or Settings.from_env()
    model = llm if llm is not None else from_spec(settings.llm_spec)
    kb = KnowledgeBase(settings.db_path)

    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            kb.close()

    app = FastAPI(title="文档问答机器人", lifespan=lifespan)
    app.add_middleware(UploadGuard, settings=settings)
    app.state.kb = kb
    app.state.settings = settings
    app.state.llm = model

    def require_admin(x_admin_token: str = Header(default="")):
        _require_admin(settings, x_admin_token)

    def require_ask(x_ask_token: str = Header(default="")):
        if settings.ask_token and not hmac.compare_digest(
            x_ask_token.encode(), settings.ask_token.encode(),
        ):
            raise HTTPException(401, "问答令牌错误")

    @app.exception_handler(httpx.HTTPError)
    async def upstream_error(request, exc):
        # 不回显异常中的 URL、认证头或上游响应体。
        return JSONResponse({"detail": "模型服务暂不可用，请稍后重试"}, status_code=502)

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(Path(__file__).parent / "static" / "index.html")

    @app.get("/admin", include_in_schema=False)
    def admin():
        return FileResponse(Path(__file__).parent / "static" / "admin.html")

    @app.post("/api/ask", dependencies=[Depends(require_ask)])
    def ask(payload: AskRequest):
        result = answer_and_log(payload.question, kb, model, "web", settings.log_questions)
        return {"id": result.id, "answer": result.text, "used_llm": result.used_llm, "citations": [
            {"id": i, "chunk_id": citation.chunk_id, "doc": citation.doc_name,
             "text": citation.text} for i, citation in enumerate(result.citations, 1)
        ]}

    @app.post("/api/feedback", dependencies=[Depends(require_ask)])
    def feedback(payload: FeedbackRequest):
        if not kb.record_feedback(payload.id, payload.helpful, payload.comment or ""):
            raise HTTPException(404, "问答记录不存在")
        return {"ok": True}

    @app.get("/api/stats", dependencies=[Depends(require_admin)])
    def stats():
        return kb.stats(settings.log_questions)

    @app.get("/api/docs", dependencies=[Depends(require_admin)])
    def documents():
        return kb.list_documents()

    @app.post("/api/docs", dependencies=[Depends(require_admin)])
    async def upload(file: Annotated[UploadFile, File()]):
        name = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
        extension = Path(name).suffix.lower()
        if extension not in SUPPORTED_EXTENSIONS:
            raise HTTPException(400, "仅支持 .txt、.md、.pdf、.docx 文档")
        raw = await file.read(MAX_FILE_BYTES + 1)
        if len(raw) > MAX_FILE_BYTES:
            raise HTTPException(413, "文件不能超过 10MB")

        def save():
            with tempfile.TemporaryDirectory(prefix="docqa-") as directory:
                # 用户文件名仅作为显示元数据，不参与磁盘路径拼接。
                path = Path(directory) / ("upload" + extension)
                path.write_bytes(raw)
                try:
                    text = extract_text(path)
                except Exception:  # noqa: BLE001 -- 第三方文档解析器异常统一转换，避免泄露内容。
                    raise HTTPException(400, "文档解析失败，请检查格式、编码或文件加密状态") from None
            if not text.strip():
                raise HTTPException(400, "文档没有可提取的文字，扫描件请先做 OCR")
            doc_id = kb.add_document(name, text)
            return {"id": doc_id, "name": name, "chunks": len(chunk_text(text))}

        try:
            return await run_in_threadpool(save)
        finally:
            await file.close()

    @app.delete("/api/docs/{doc_id}", dependencies=[Depends(require_admin)])
    def delete(doc_id: int):
        if not kb.delete_document(doc_id):
            raise HTTPException(404, "文档不存在")
        return {"ok": True}

    from docqa.channels.feishu import build_router as feishu_router
    from docqa.channels.wecom import build_router as wecom_router

    app.include_router(feishu_router(settings, kb, model, feishu_sender, clock=callback_clock))
    app.include_router(wecom_router(settings, kb, model, wecom_sender, clock=callback_clock))
    return app
