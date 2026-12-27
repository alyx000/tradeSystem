"""离线回测入口。仅解析命令，不初始化生产配置、行情客户端或发送器。"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

import yaml
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[2]


def _fail(message):
    print(json.dumps({"status": "error", "message": message}, ensure_ascii=False))
    raise SystemExit(2)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        if "--json" in sys.argv:
            _fail(message)
        super().error(message)


def register_subparser(subparsers):
    top = subparsers.add_parser(
        "backtest", help="本地历史回放、组合模拟与分窗检验", allow_abbrev=False
    )
    sub = top.add_subparsers(dest="bt_command", required=True)
    for name, desc in (
        ("list", "列策略或已归档实验"),
        ("inspect", "查看策略协议，可按区间校验归档"),
        ("signals", "只读查询选股历史库及同日多模型命中"),
        ("weekly-dip", "只读复算单日周线回撤，已收周和未收周分列"),
        ("scorecard", "按开放日生成本地策略成绩单与环境对照"),
        ("run", "信号研究或模拟组合"),
        ("optimize", "双引擎参数网格及样本外验证"),
        ("compare", "校验并并列展示实验"),
    ):
        p = sub.add_parser(name, help=desc, allow_abbrev=False)
        p.add_argument("--json", action="store_true", help="返回机器可读结果")
        p.add_argument(
            "--no-push", action="store_true", default=True, help="固定禁推，不能开启"
        )
        if name == "weekly-dip":
            from ._validators import strict_iso_date

            p.add_argument("--date", required=True, type=strict_iso_date, help="SSE 开放日 YYYY-MM-DD")
            p.add_argument("--source-root", type=Path, default=ROOT, help="可信本机数据所在项目根目录")
            continue
        if name == "signals":
            p.add_argument("--date", help="筛选信号日 YYYY-MM-DD")
            p.add_argument("--code", help="六位代码或带交易所后缀的代码")
            p.add_argument("--strategy", help="筛选模型编号")
            p.add_argument(
                "--overlap", action="store_true", help="只看同日有多个原始模型的证券"
            )
            p.add_argument(
                "--limit", type=int, default=30, help="最多展示 1 到 500 条信号"
            )
            continue
        if name == "scorecard":
            p.add_argument(
                "--sync-signals",
                action="store_true",
                help="先导入新增批次，再从本机信号历史库读取标准名单计分",
            )
            p.add_argument("--date", required=True, help="成绩截止日 YYYY-MM-DD")
            p.add_argument(
                "--lookback", type=int, default=36, help="连续开放日数，默认 36"
            )
            p.add_argument(
                "--strategy",
                dest="strategies",
                action="append",
                help="可重复，默认标准日更策略，补充策略须显式指定",
            )
            p.add_argument(
                "--source-root", type=Path, default=ROOT, help="只读数据所在项目根目录"
            )
            p.add_argument("--input-by", required=True, help="真实请求者")
            continue
        if name == "compare":
            p.add_argument("--runs", nargs="+", required=True, metavar="RUN_ID")
            continue
        if name == "list":
            p.add_argument("--runs", action="store_true", help="仅列本地实验清单")
            continue
        p.add_argument("--start", help="起始日 YYYY-MM-DD")
        p.add_argument("--end", help="截止日 YYYY-MM-DD")
        p.add_argument(
            "--source-root", type=Path, default=ROOT, help="只读数据所在项目根目录"
        )
        if name == "inspect":
            p.add_argument("--strategy", required=True)
            continue
        p.add_argument(
            "--strategy", dest="strategies", action="append", help="可重复指定多个策略"
        )
        p.add_argument("--engine", choices=("vectorbt", "rqalpha"))
        p.add_argument(
            "--config", type=Path, help="本地实验 YAML 或 JSON，命令行参数优先"
        )
        p.add_argument("--input-by", required=True, help="真实请求者，手动用 USER")
        p.add_argument("--seed", type=int)
        p.add_argument(
            "--stage", dest="stages", action="append", help="原始时槽标识，可重复"
        )
        p.add_argument(
            "--cohort",
            help="pk / mechanical / all / ranked / observed / not-observed / rejected",
        )
        p.add_argument("--entry", choices=("next-window", "minute"))
        p.add_argument("--allocation", choices=("equal", "fixed"))
        p.add_argument("--stop-loss", type=_optional_float, help="小数比例或 off")
        p.add_argument(
            "--include-partial",
            action=argparse.BooleanOptionalAction,
            default=None,
            help="仅用于部分批次敏感性实验",
        )
        for key in ("top-k", "hold", "index-ma"):
            p.add_argument("--" + key, type=int)
        for key in (
            "initial-cash",
            "weight",
            "max-exposure",
            "slippage-bps",
            "commission-bps",
            "minimum-fee",
            "participation",
            "min-amount-yi",
            "min-sector-pct",
        ):
            p.add_argument("--" + key, type=float)
        if name == "optimize":
            p.add_argument("--train-days", type=int)
            p.add_argument("--test-days", type=int)


def _optional_float(value):
    return "off" if value == "off" else float(value)


class _Config(yaml.SafeLoader):
    """实验文件只接受简单数据。拒绝引用、重复键与合并，避免歧义。"""

    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            raise ValueError("不支持 YAML 引用")
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        keys = []
        for k, _ in node.value:
            if k.tag != "tag:yaml.org,2002:str" or k.value in keys:
                raise ValueError("实验配置键必须是不同的字符串")
            keys.append(k.value)
        return super().construct_mapping(node, deep)


_Config.add_constructor(
    "tag:yaml.org,2002:timestamp", lambda loader, node: loader.construct_scalar(node)
)


def _config(path):
    from backtest.config import parse_json

    if path is None:
        return {}
    pipe = path == Path("-")
    if not pipe and (not path.is_file() or path.stat().st_size > 1024 * 1024):
        raise ValueError("需要 1 MiB 内的本地实验文件")
    try:
        if pipe:
            data = sys.stdin.buffer.read(1024 * 1024 + 1)
            if len(data) > 1024 * 1024:
                raise ValueError("标准输入配置不能超过 1 MiB")
            content = data.decode("utf-8")
        else:
            content = path.read_text(encoding="utf-8")
        raw = (
            parse_json(content)
            if pipe or path.suffix.lower() == ".json"
            else yaml.load(content, Loader=_Config)
        )
    except (yaml.YAMLError, RecursionError, UnicodeError) as exc:
        raise ValueError("无法解析本地实验文件") from exc
    if not isinstance(raw, dict) or (
        {"push", "input_by", "source_root", "output"} & raw.keys()
    ):
        raise ValueError("文件必须仅包含实验配置，不能包含身份、路径或推送")
    return raw


def _job(args):
    from backtest.config import Params
    from backtest.service import Job

    obj = _config(args.config)
    if "strategy" in obj:
        if "strategies" in obj or not isinstance(obj["strategy"], str):
            raise ValueError("策略列表格式不正确")
        obj["strategies"] = [obj.pop("strategy")]
    if obj.get("operation", args.bt_command) != args.bt_command:
        raise ValueError("实验文件与操作不匹配")
    obj.update(operation=args.bt_command)
    for k in ("start", "end", "strategies", "engine", "seed"):
        if getattr(args, k) is not None:
            obj[k] = getattr(args, k)
    fields = obj.setdefault("params", {})
    if not isinstance(fields, dict):
        raise TypeError("params 须为对象")
    for k in Params.model_fields:
        value = getattr(args, k, None)
        if value is not None:
            fields[k] = None if k == "stop_loss" and value == "off" else value
    if args.bt_command == "optimize":
        grid = obj.setdefault("grid", {})
        if not isinstance(grid, dict):
            raise TypeError("grid 须为对象")
        for k in ("train_days", "test_days"):
            if getattr(args, k) is not None:
                grid[k] = getattr(args, k)
    return Job.model_validate(obj)


def dispatch(args):
    if args.bt_command == "weekly-dip":
        from backtest.weekly_scan import scan

        return scan(args.source_root, args.date)

    from backtest.config import Params
    from backtest.registry import catalog as signal_catalog
    from backtest.registry import strategy
    from backtest.reports import archive
    from backtest.service import Job, execute, inspect

    if args.bt_command == "signals":
        from backtest.signals.query import search

        return search(
            archive.destination(),
            args.date,
            args.code,
            args.strategy,
            args.overlap,
            args.limit,
        )
    if args.bt_command == "scorecard":
        from backtest.scorecard.runner import run

        return run(
            args.source_root,
            archive.destination(),
            args.date,
            args.lookback,
            args.input_by,
            args.strategies,
            sync_signals=args.sync_signals,
        )
    if args.bt_command == "list":
        if args.runs:
            return archive.list_runs(archive.destination())
        return {
            "strategies": [s.describe() for s in signal_catalog()],
            "local_only": True,
            "frameworks": archive.frameworks(),
        }
    if args.bt_command == "compare":
        return archive.compare(archive.destination(), args.runs)
    if args.bt_command == "inspect":
        info = {
            "strategy": strategy(args.strategy).describe(),
            "params": Params(
                cohort="pk" if args.strategy == "board-break" else "all"
            ).model_dump(mode="json"),
            "local_only": True,
            "description": "本机从统一信号历史库读取名单。完整批次默认纳入，TopK 按全榜并列保留。"
            if args.strategy == "board-break"
            else "本机从统一信号历史库读取名单。原档与规则复算分列，默认完整批次，次日窗口成交。",
        }
        if args.start is not None or args.end is not None:
            job = Job.model_validate(
                {"strategies": [args.strategy], "start": args.start, "end": args.end}
            )
            info["coverage"] = inspect(args.source_root, job)
        return info
    job = _job(args)
    output = archive.destination()
    info = execute(args.source_root, output, job, args.input_by)
    return {
        **info,
        "directory": str(output / info["run_id"]),
        "local_only": True,
    }


def handle_command(args):
    try:
        result = dispatch(args)
    except ValidationError as exc:
        issues = exc.errors(
            include_input=False, include_url=False, include_context=False
        )
        _fail(
            "参数不合法，"
            + "，".join(
                f"{'/'.join(map(str, i['loc']))} {i['msg']}" for i in issues[:5]
            )
        )
    except (TypeError, ValueError, RuntimeError, ArithmeticError) as exc:
        _fail(str(exc)[:400])
    except ImportError as exc:
        _fail(f"未能加载回测依赖 {exc.name or ''}，请检查独立研究环境")
    except (sqlite3.Error, OSError) as exc:
        _fail(f"本地数据库或文件不可用，{type(exc).__name__}")
    print(
        json.dumps(
            result, ensure_ascii=False, allow_nan=False, indent=None if args.json else 2
        )
    )
    from backtest.config import INCOMPLETE

    if (
        result.get("status") in INCOMPLETE
        or result.get("signal_history", {}).get("status") in INCOMPLETE
    ):
        raise SystemExit(3)
