"""FastAPI 层：只做参数校验和 JSON 序列化，逻辑都在 service.py。"""

from __future__ import annotations

import json
import logging
import unicodedata
from datetime import date
from itertools import batched
from threading import Lock
from typing import Annotated, Any, Optional

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, StringConstraints, field_validator

from .service import Service

app = FastAPI(title="经营看板 + 问答服务", version="0.9.3")
_service: Optional[Service] = None
_startup_lock = Lock()


def service() -> Service:
    global _service
    # 同步端点由多个线程调用。仅首次构建串行，失败后释放锁，后续请求可重试。
    if _service is None:
        with _startup_lock:
            if _service is None:
                _service = Service()
    return _service


def _as_text(value: Any) -> str:
    """把请求里的标量原样变成字符串。

    契约 §5 要求 `/api/chat` 无论如何都返回 200，所以这里对类型宽容：
    数字、布尔的 `session_id` 或 `question` 一律当字符串收下，`null` 当没填。
    """
    if value is None:
        return ""
    if isinstance(value, (str, int, float, bool)):
        return str(value).strip()
    return json.dumps(value, ensure_ascii=False)


class ChatRequest(BaseModel):
    session_id: Optional[Any] = None
    question: Optional[Any] = None


class RetrieveRequest(BaseModel):
    # 检索契约只接受文本，不能复用聊天接口的宽松转换，否则数组也会被当作问题。
    query: Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1)]
    #: 只要求是正整数；超过索引片段总数时由服务按总数封顶（契约 §4）。
    top_k: int = Field(default=5, ge=1, strict=True)

    @field_validator("query")
    @classmethod
    def visible_query(cls, value: str) -> str:
        # 保留正常换行、表情和混排文本，拒绝 NUL、孤立代理码以及纯不可见字符。
        if any(unicodedata.category(c) in {"Cc", "Cs"} and not c.isspace() for c in value):
            raise ValueError("查询包含无效控制字符")
        if not any(c.isprintable() and not c.isspace() for c in value):
            raise ValueError("查询必须包含可见字符")
        return value


@app.exception_handler(Exception)
async def unexpected_error(request, exc):
    # 详细路径和堆栈只写服务日志，客户端始终能按 JSON 解析启动或查询失败。
    logging.getLogger(__name__).exception("请求处理失败", exc_info=exc)
    return JSONResponse(status_code=500, content={"error": "服务暂时不可用，请检查服务日志"})


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, exc: RequestValidationError):
    # Invalid input can itself be non-JSON (e.g. NaN). Return actionable errors
    # without echoing raw input or validation context.
    detail = [
        {key: error[key] for key in ("loc", "msg", "type")}
        for error in exc.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": detail})


def _bad_filters(
    request: Request, start: str, end: str, store_id: Optional[str], product_id: Optional[str]
) -> Optional[JSONResponse]:
    # 标量绑定会静默丢弃重复参数。先查原始列表，避免同一请求被不同客户端解释成不同报表。
    for key in ("start", "end", "store_id", "product_id"):
        if len(request.query_params.getlist(key)) > 1:
            return JSONResponse(status_code=400, content={"error": f"{key} 只能提供一次"})
    # SQLite 用规范日期文本做闭区间比较。fromisoformat 单独使用还会接受紧凑日期和周日期。
    for value in (start, end):
        try:
            if date.fromisoformat(value).isoformat() != value:
                raise ValueError
        except (TypeError, ValueError):
            return JSONResponse(
                status_code=400,
                content={"error": "日期格式必须是 YYYY-MM-DD，收到 %r" % value},
            )
    if start > end:
        return JSONResponse(status_code=400, content={"error": "开始日期不能晚于结束日期"})
    if any(v is not None and not v.strip() for v in (store_id, product_id)):
        return JSONResponse(status_code=400, content={"error": "门店或商品编号不能为空"})
    return None


@app.get("/api/health")
def health() -> dict:
    return service().health()


@app.get("/api/metrics/summary")
def metrics_summary(
    request: Request,
    start: str = Query(...),
    end: str = Query(...),
    store_id: Optional[str] = None,
    product_id: Optional[str] = None,
):
    bad = _bad_filters(request, start, end, store_id, product_id)
    return bad or service().metrics_summary(start, end, store_id, product_id)


@app.get("/api/metrics/daily")
def metrics_daily(
    request: Request,
    start: str = Query(...),
    end: str = Query(...),
    store_id: Optional[str] = None,
    product_id: Optional[str] = None,
):
    bad = _bad_filters(request, start, end, store_id, product_id)
    if bad:
        return bad
    # 契约要求无交易日也要返回，不能截断长区间。短查询保留常规序列化路径。
    if (date.fromisoformat(end) - date.fromisoformat(start)).days < 366:
        return service().metrics_daily(start, end, store_id, product_id)
    rows = service().tools.iter_daily(start, end, store_id, product_id)
    # 开始发送后无法改回 422。按实际编码字节限制，不截断日期，也不拒绝能装下的长区间。
    payload = bytearray()
    for part in _daily_json(rows):
        payload.extend(part.encode("utf-8"))
        if len(payload) > 2 * 1024 * 1024:
            return JSONResponse(status_code=422, content={"error": "日表超过 2 MiB，请缩短日期区间或分段查询"})
    return Response(bytes(payload), media_type="application/json")


def _daily_json(rows):
    # 按批编码同一个 JSON 数组，限制补零占用的内存，同时减少逐行网络写入。
    yield '{"days":['
    separator = ""
    for batch in batched(rows, 256):
        yield separator + ",".join(json.dumps(row, allow_nan=False) for row in batch)
        separator = ","
    yield "]}"


@app.post("/api/retrieve")
def retrieve(request: RetrieveRequest) -> dict:
    return service().retrieve(request.query, request.top_k)


@app.post("/api/chat")
def chat(request: ChatRequest) -> dict:
    session_id = _as_text(request.session_id) or None
    return service().chat(session_id, _as_text(request.question))


@app.get("/api/trace/{trace_id}")
def trace(trace_id: str):
    payload = service().get_trace(trace_id)
    if payload is None:
        return JSONResponse(status_code=404, content={"error": "没有这个 trace_id：%s" % trace_id})
    return payload


@app.get("/api/data_quality")
def data_quality() -> dict:
    """第一关的“数据质量”面板：清洗掉了多少行、各因为什么。"""
    current = service()
    return {
        "cleaning_report": current.tools.cleaning_report(),
        "data_period": current.data_period,
        "kb_warnings": current.index.warnings,
    }
