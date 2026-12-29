"""采集底座 API。"""
from __future__ import annotations

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException

from api.deps import get_provider_registry, provider_network
from providers.base import DataResult
from providers.registry import ProviderRegistry
from services.ingest_service import IngestService

router = APIRouter(prefix="/api/ingest", tags=["ingest"])


class _IngestRegistry:
    """每个写请求独享。空批次或无可重试组时不发出初始化请求。"""

    def __init__(self, registry):
        self._registry = registry
        self.providers = registry.providers
        self._started = False
        self._active = None

    def _initialize(self):
        self._started = True
        ready = self._registry.initialize_all()
        if ready and all(ready.values()):
            self._active = self._registry
            return
        # 注册器按优先级降级，不能把初始化失败的来源留在调用链里。
        active = ProviderRegistry()
        for provider in self.providers:
            if ready.get(provider.name):
                active.register(provider)
        self._active = active

    def call(self, method, *args, **kwargs):
        # 此时采集已经登记 running。异常也必须交还服务层写入终态。
        try:
            with provider_network():
                if not self._started:
                    self._initialize()
                if self._active is None or not any(p.supports(method) for p in self._active.providers):
                    return DataResult(None, "registry", error="支持此接口的数据源初始化失败")
                return self._active.call(method, *args, **kwargs)
        except Exception:
            return DataResult(None, "registry", error="采集数据源初始化或调用异常")


def _writer(registry) -> IngestService:
    if registry is None or not registry.providers:
        raise HTTPException(503, "采集数据源不可用，请检查服务配置。")
    return IngestService(registry=_IngestRegistry(registry))


def _target_day(body: dict) -> str:
    value = body.get("date")
    try:
        if date.fromisoformat(value).isoformat() == value:
            return value
    except (TypeError, ValueError):
        pass
    raise HTTPException(422, "请提供有效的业务日期，格式为 YYYY-MM-DD。")


@router.get("/interfaces")
def list_ingest_interfaces():
    service = IngestService()
    return service.list_interfaces()


@router.get("/inspect")
def inspect_ingest(date: str, interface: Optional[str] = None, stage: Optional[str] = None):
    service = IngestService()
    return service.inspect(date, interface_name=interface, stage=stage)


@router.get("/runs")
def list_ingest_runs(date: str, interface: Optional[str] = None, stage: Optional[str] = None):
    service = IngestService()
    return service.inspect(date, interface_name=interface, stage=stage)["runs"]


@router.get("/errors")
def list_ingest_errors(date: str, interface: Optional[str] = None, stage: Optional[str] = None):
    service = IngestService()
    return service.inspect(date, interface_name=interface, stage=stage)["errors"]


@router.post("/run")
def run_ingest_stage(body: dict, registry=Depends(get_provider_registry)):
    if not isinstance(body.get("stage"), str) or not body["stage"]:
        raise HTTPException(422, "missing field: stage")
    day = _target_day(body)
    return _writer(registry).execute_stage(
        stage=body["stage"], target_date=day, triggered_by="api", input_by=body.get("input_by"),
    )


@router.post("/run-interface")
def run_ingest_interface(body: dict, registry=Depends(get_provider_registry)):
    if not isinstance(body.get("name"), str) or not body["name"]:
        raise HTTPException(422, "missing field: name")
    day = _target_day(body)
    result = _writer(registry).execute_interface(
        name=body["name"], target_date=day, triggered_by="api", input_by=body.get("input_by"),
    )
    if result["status"] == "not_found":
        raise HTTPException(404, "interface not found")
    return result


@router.get("/retry")
def retry_ingest_summary(interface: Optional[str] = None, stage: Optional[str] = None):
    service = IngestService()
    return service.retry_summary(interface_name=interface, stage=stage)


@router.get("/health")
def ingest_health_summary(
    date: str,
    days: int = 7,
    limit: int = 10,
    stage: Optional[str] = None,
    interface: Optional[str] = None,
):
    service = IngestService()
    return service.health_summary(
        end_date=date,
        days=days,
        limit=limit,
        stage=stage,
        interface_name=interface,
    )


@router.get("/health/dashboard")
def ingest_dashboard_health_summary(
    date: str,
    days: int = 7,
    limit: int = 10,
):
    service = IngestService()
    return service.dashboard_health_summary(
        end_date=date,
        days=days,
        limit=limit,
    )


@router.post("/reconcile")
def reconcile_ingest_runs(body: Optional[dict] = None):
    service = IngestService()
    body = body or {}
    return service.reconcile_stale_runs(stale_minutes=int(body.get("stale_minutes", 5)))


@router.post("/retry-run")
def retry_ingest_groups(body: Optional[dict] = None, registry=Depends(get_provider_registry)):
    body = body or {}
    limit = body.get("limit")
    if isinstance(limit, str):
        try:
            limit = int(limit)
        except ValueError as exc:
            raise HTTPException(422, "重试组数上限须为非负整数。") from exc
    if limit is not None and (type(limit) is not int or limit < 0):
        raise HTTPException(422, "重试组数上限须为非负整数。")
    return _writer(registry).retry_unresolved_groups(
        limit=limit,
        triggered_by="api",
        input_by=body.get("input_by"),
    )


@router.get("/operations")
def ingest_operations(date: str):
    """只读面板，不提供远程补采操作。"""
    from ingest.operations import overview
    try:
        return overview(date)
    except ValueError as exc:
        raise HTTPException(422, "日期须为 YYYY-MM-DD") from exc
