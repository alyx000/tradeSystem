"""仅回环地址可用的本地回测工作台。运行请求通过原标准 CLI，固定禁推。"""

from __future__ import annotations

import json
import re
from html import escape
from ipaddress import ip_address
from subprocess import TimeoutExpired
from subprocess import run as invoke
from threading import Lock
from typing import Annotated

from backtest.config import INCOMPLETE, Strict, parse_json
from backtest.registry import catalog as signal_catalog
from backtest.registry import strategy
from backtest.reports import archive
from backtest.scorecard import render as score_render
from backtest.scorecard import storage as score_store
from backtest.service import Job, actor_name
from backtest.workbench import present
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse
from fastapi.routing import APIRoute
from pydantic import field_validator

SINGLE = Lock()
LOCAL = re.compile(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::\d{1,5})?", re.IGNORECASE)


def _local(request: Request, response: Response):
    host = request.headers.get("host", "")
    origin = request.headers.get("origin")
    try:
        loopback = request.client and ip_address(request.client.host).is_loopback
    except ValueError:
        loopback = False
    if (
        not loopback
        or not LOCAL.fullmatch(host)
        or (
            origin is not None
            and origin
            not in (
                f"{request.url.scheme}://{host}",
                "http://localhost:5173",
                "http://127.0.0.1:5173",
            )
        )
    ):
        raise HTTPException(403, "回测工作台仅在本机开放")
    response.headers["Cache-Control"] = "no-store"


class JobRoute(APIRoute):
    """在 FastAPI 将重复键折叠成一个值前，核对原始字节。限制也适用于分块请求。"""

    def get_route_handler(self):
        handle = super().get_route_handler()
        if "POST" not in self.methods:
            return handle

        async def checked(request: Request):
            if (
                request.headers.get("content-type", "").split(";")[0].strip().lower()
                != "application/json"
            ):
                raise HTTPException(415, "仅支持 JSON 实验配置")
            buf = bytearray()
            async for block in request.stream():
                if len(buf) + len(block) > 1024 * 1024:
                    raise HTTPException(413, "实验配置不能超过 1 MiB")
                buf.extend(block)
            try:
                obj = parse_json(buf.decode("utf-8"))
                # 严格 UTF-8 复编码，拒绝孤立的代理码位。
                raw = json.dumps(obj, ensure_ascii=False, allow_nan=False).encode()
            except (ValueError, RecursionError, UnicodeError) as exc:
                raise HTTPException(
                    422, "JSON 配置无效，字段不能重复，数值必须有限"
                ) from exc

            async def receive():
                return {"type": "http.request", "body": raw, "more_body": False}

            return await handle(Request(request.scope, receive))

        return checked


router = APIRouter(
    route_class=JobRoute,
    prefix="/api/backtest",
    tags=["backtest"],
    dependencies=[Depends(_local)],
)


class Submit(Strict):
    input_by: str
    job: Job

    @field_validator("job")
    @classmethod
    def selectable_strategies(cls, job):
        for name in job.strategies:
            strategy(name, include_history=False)
        return job

    @field_validator("input_by")
    @classmethod
    def valid_actor(cls, value):
        return actor_name(value)


@router.get("/strategies")
def catalog():
    return {
        "local_only": True,
        "strategies": [s.describe() for s in signal_catalog()],
        "frameworks": archive.frameworks(),
    }


@router.get("/scorecards")
def scorecards(limit: Annotated[int, Query(ge=1, le=100)] = 30):
    """只读最近档案，每个候选包的四份文件都通过校验后才可见。"""
    try:
        return score_store.history(archive.destination(), limit)
    except (OSError, ValueError) as exc:
        raise HTTPException(409, "本地成绩目录不可用") from exc


def _score_file(score_id: str, name: str):
    try:
        return score_store.read(archive.destination(), score_id, name)
    except (OSError, ValueError) as exc:
        raise HTTPException(404, "未找到通过完整校验的本地成绩单") from exc


@router.get("/scorecards/{score_id}")
def score_data(score_id: str):
    # 只开放报告使用的结构化汇总。原始证据、逐条来源和请求者不出本地归档。
    return Response(
        _score_file(score_id, "scorecard.json"),
        media_type="application/json",
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/scorecards/{score_id}/report", response_class=HTMLResponse)
def score_page(score_id: str):
    raw = _score_file(score_id, "index.html")
    try:
        script = (score_render.HERE / "page.js").read_text()
    except (OSError, UnicodeError):
        script = ""
    policy = score_render.security_policy(script)
    # 只允许本机已安装的展示代码。旧版页面保留可读的静态汇总，不放宽脚本限制。
    if not script or ("<script>" + script + "</script>").encode() not in raw:
        policy = (
            "default-src 'none'; script-src 'none'; base-uri 'none'; form-action 'none'"
        )
        try:
            doc = parse_json(_score_file(score_id, "scorecard.json"))
            raw = (
                "<!doctype html><html lang=zh-CN><meta charset=utf-8><title>策略每日成绩单</title>"
                '<meta name="viewport" content="width=device-width,initial-scale=1">'
                "<h1>策略每日成绩单</h1>"
                f"<p>{escape(doc['start'])} 至 {escape(doc['date'])} · "
                f"{score_render.STATUS[doc['status']]} · {len(doc['strategies'])} 个策略</p>"
                "<p>历史展示版本的 T+1 汇总。观察口径含部分批次，信号收益未计成本。"
                "交互明细请查看原本机归档。</p>"
                + score_render.fallback(doc)
                + "</html>"
            ).encode()
        except (KeyError, ValueError, TypeError, AttributeError, RecursionError) as exc:
            raise HTTPException(409, "成绩单与当前版本不兼容") from exc
    return HTMLResponse(
        raw,
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "sandbox allow-scripts; "
            + policy
            + "; frame-ancestors 'none'",
        },
    )


@router.get("/runs")
def history(limit: Annotated[int, Query(ge=1, le=500)] = 50):
    try:
        return archive.list_runs(archive.destination(), limit)
    except (OSError, ValueError) as exc:
        raise HTTPException(409, "本地回测目录不可用") from exc


@router.get("/compare")
def compare(runs: Annotated[list[str], Query(min_length=2, max_length=12)]):
    try:
        return archive.compare(archive.destination(), runs)
    except (OSError, ValueError) as exc:
        raise HTTPException(422, "请选取 2 至 12 个不同且能通过文件校验的实验") from exc


def _verified(run_id):
    try:
        run = archive.load(archive.destination(), run_id)
    except (ValueError, OSError) as exc:
        raise HTTPException(404, "未找到通过完整校验的本地实验") from exc
    if archive.summary_for(run.manifest)["status"] == "superseded":
        raise HTTPException(409, "旧版网格未核全时槽，请使用新版重验")
    return run


@router.get("/runs/{run_id}")
def detail(run_id: str):
    try:
        return present(_verified(run_id))
    except ImportError as exc:
        raise HTTPException(503, "查看明细需在独立研究环境安装 PyArrow") from exc
    except (ValueError, KeyError, TypeError, OSError) as exc:
        raise HTTPException(409, "回测文件与本版字段不兼容") from exc


@router.get("/runs/{run_id}/report", response_class=HTMLResponse)
def report(run_id: str):
    run = _verified(run_id)
    return HTMLResponse(
        run.files["report.html"],
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
        },
    )


def _worker(source, body):
    job = body.job
    # 子进程隔离引擎全局状态。拒绝路径、任意命令、外部参数和调用方指定的输出。
    argv = [
        str(archive.ROOT / "scripts/project-python"),
        "-B",
        "scripts/main.py",
        "backtest",
        job.operation,
        "--source-root",
        str(source),
        "--input-by",
        body.input_by,
        "--config",
        "-",
        "--no-push",
        "--json",
    ]
    try:
        output = archive.destination()
        before = archive.existing_ids(output)
        result = invoke(
            argv,
            cwd=archive.ROOT,
            input=job.model_dump_json().encode(),
            capture_output=True,
            check=False,
            timeout=1800,
        )
        if result.returncode not in (0, 2, 3):
            raise ValueError("工作进程异常退出")
        payload = parse_json(result.stdout)
        if result.returncode == 2:
            detail = payload.get("message", "")
            if not detail.startswith(
                (
                    "SSE 日历",
                    "区间无 SSE",
                    "找不到本地 data/trade.db",
                    "缺少独立回测依赖",
                    "开放日不足",
                    "训练和验证",
                    "训练窗",
                )
            ):
                detail = "回测条件未通过，检查日期、训练窗长度、本地依赖及历史覆盖"
            raise HTTPException(422, detail[:160])
        if payload["run_id"] in before:
            raise ValueError("工作进程返回既有记录")
        run = archive.load(output, payload["run_id"])
        summary = archive.summary_for(run.manifest)
        if (
            payload.get("local_only") is not True
            or run.manifest["actor"] != body.input_by
            or run.json("config") != job.model_dump(mode="json")
            or any(
                key not in payload or payload[key] != v for key, v in summary.items()
            )
            or result.returncode != (3 if summary["status"] in INCOMPLETE else 0)
            or summary["status"] == "superseded"
        ):
            raise ValueError("实验回执与请求不符")
        # 只传固定展示页名，忽略工作进程的其他路径或附带文本。
        failed_views = payload.get("view_errors")
        if isinstance(failed_views, list) and "experiments.html" in failed_views:
            return {**summary, "view_errors": ["experiments.html"]}
        return summary
    except TimeoutExpired as exc:
        raise HTTPException(504, "计算超时，请核对实验记录后缩小范围") from exc
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise HTTPException(502, "未收到可验证的完整实验回执，请核对本地记录") from exc


@router.post("/runs", status_code=201)
def create(request: Request, body: Submit):
    if not SINGLE.acquire(blocking=False):
        raise HTTPException(409, "已有本地实验正在运行，请稍后查看记录")
    try:
        source = getattr(request.app.state, "backtest_source_root", archive.ROOT)
        return _worker(source, body)
    finally:
        SINGLE.release()
