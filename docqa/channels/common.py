"""回调入口与后台回复的公共边界。"""

import inspect
import logging
import time

from fastapi import HTTPException, Request
from starlette.concurrency import run_in_threadpool

from docqa.answer import answer_and_log

logger = logging.getLogger(__name__)


def timestamp_is_fresh(timestamp: str, max_skew: int, clock=None) -> bool:
    if max_skew == 0:
        return True
    if not (0 < len(timestamp) <= 20 and timestamp.isascii() and timestamp.isdecimal()):
        return False
    now = time.time() if clock is None else clock()
    return abs(now - int(timestamp)) <= max_skew


async def read_limited(request: Request, limit: int) -> bytes:
    body = bytearray()
    async for part in request.stream():
        body.extend(part)
        if len(body) > limit:
            raise HTTPException(413, "回调请求体过大")
    return bytes(body)


async def send_answer(sender, recipient: str, question: str | None, kb, llm,
                      channel: str = "web", log_questions: bool = True):
    try:
        if question is None:
            text = "目前只支持文字提问"
        elif not question.strip() or len(question) > 1000:
            text = "请输入 1 到 1000 字的文字问题"
        else:
            try:
                result = await run_in_threadpool(
                    answer_and_log, question, kb, llm, channel, log_questions,
                )
                text = result.text
            except Exception as exc:  # noqa: BLE001 -- 后台任务边界，只记录异常类型。
                logger.warning("渠道回答失败：%s", type(exc).__name__)
                text = "问答服务暂不可用，请稍后重试"
        result = await run_in_threadpool(sender, recipient, text)
        if inspect.isawaitable(result):
            await result
    except Exception as exc:  # noqa: BLE001 -- 回调已确认接收，发送失败记录并终止。
        logger.warning("渠道发送失败：%s", type(exc).__name__)
