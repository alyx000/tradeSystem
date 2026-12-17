"""选股专用。只读巨潮风险索引，不改变行情、持仓、人工名单或已封存的信号。"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta
from functools import lru_cache

from services.selection_disclosures import (
    HISTORY,
    PATH,
    RECENT,
    TZ,
    WINDOW,
    ambiguous_notice,
    reviewed_subjects,
)
from services.selection_warnings import warnings_as_of
from utils import is_st_stock

logger = logging.getLogger(__name__)


def history_reason(title):
    """只认风险事件标题。标题省略主语的直接收函、调查进展按发行人风险线索处理。"""
    heading, _, t = re.sub(r"\s+", "", title).partition("关于")
    if not t:
        t = heading
    elif re.search(r"事务所|财务顾问|保荐机构", heading):
        return None
    # 否定只作用于本分句，避免“已立案暨未收到处罚”抹掉立案记录。
    t = re.sub(r"未(?:收到|受到)[^暨，。；]*", "", t)
    if re.search(
        r"问询函|监管工作函|是否存在|核查意见|核查说明|澄清|传闻|未被立案|不予立案|"
        r"承诺函|不存在[^暨]{0,14}立案|非控股股东|遭(?:受|遇).{0,8}诈骗|被.{0,8}诈骗|刑事申诉|反规避|最近.{1,2}年|诉讼|起诉|仲裁|法院|反倾销|破产|报案|债权",
        t,
    ):
        return None
    # 仅提到其他主体时不能把案件归到发行人。公司及其他责任人共同涉及时仍保留。
    issuer = re.search(
        r"^(?:本公司|上市公司|公司)(?:及|与|和|、|被|收到|遭|因|涉嫌|受到)", t
    )
    control = re.search(
        r"(?<!子公司)(?<!子公司的)(?<!孙公司)(?<!孙公司的)(?:控股股东|实际控制人|实控人)(?!的?(?:一致行动人|控股子公司|子公司|关联方))",
        t,
    )
    others = re.search(
        r"子公司|孙公司|附属|分行|下属|所属|先生|女士|参股|分公司|关联方|关联公司|股东|一致行动人|董[事秘]|监事|高管|总经理|"
        r"高级管理人员|财务总监|持股|自然人|个人|交易对方|交易各方|标的公司|发行对象|"
        r"合作方|中介机构|审计机构|会计师|律师事务所|财务顾问|保荐|独董|合伙人",
        t,
    )
    implicit = re.search(
        r"^(?:收到|被|受|遭|接受|接到|涉嫌|立案|行政处罚|公开谴责|财务造假|欺诈发行|因|"
        r"中国证监|中国证券监督|证监|交易所|上海证券交易所|深圳证券交易所|深交所|上交所|对.*股份有限公司)"
        r"|对(?:本)?公司|暨收到立案|股份有限公司(?:及|被|收到|遭|因|涉嫌|受到)",
        t,
    )
    if re.search(
        r"未被.{0,12}立案|未遭.{0,12}立案|未对.{0,10}立案|不涉及.{0,10}立案|不存在财务造假",
        t,
    ):
        return None
    if not control and re.search(r"非本公司|与公司无关|收到被.*诈骗", t):
        return None
    if not issuer and not control and (others or not implicit):
        return None
    if re.search(
        r"立案(?:调查|稽查|告知|通知|决定|侦查|进展|事项|事件)|(?:被|证监会|证监局|公安机关)立案|被.{1,18}立案",
        t,
    ):
        return "历史立案"
    if "调查通知书" in t and re.search(r"证监会|证券监督管理委员会|证监局", t):
        return "证券监管调查"
    if "公开谴责" in t:
        return "公开谴责"
    if "市场禁入" in t:
        return "市场禁入"
    if re.search(r"财务造假|欺诈发行", t):
        return "财务造假或欺诈发行"
    if (
        "行政处罚" in t
        and "不予行政处罚" not in t
        and re.search(
            r"证监|证券监督管理|证券监管|信披|信息披露|重大行政处罚|操纵市场|内幕交易",
            t,
        )
    ):
        return "行政处罚风险"
    return None


def delisting_reason(title):
    t = re.sub(r"\s+", "", title)
    if not re.search(r"退市风险|终止上市|强制退市|退市整理", t):
        return None
    if re.search(
        r"可转债|可转换|公司债|债券|基金|子公司|参股公司|分拆|存托凭证", t
    ) and not re.search(r"(?<!子)(?<!参股)(?<!附属)公司股票", t):
        return None
    if (
        re.search(r"不(?:会|再|存在|触及).*?(?:退市风险|强制退市|终止上市)", t)
        and "继续" not in t
    ):
        return "解除"
    if re.search(r"继续.*退市风险|叠加.*退市风险|可能.*终止上市|可能.*强制退市", t):
        return "退市风险"
    if re.search(r"申请|暂缓|未获|不同意|不予撤销|尚未|拟撤销", t):
        return "退市风险"
    if re.search(r"撤销.*退市风险|解除.*退市风险", t):
        return "解除"
    if re.search(r"预审计|核查意见|核查报告|专项说明|是否|制度|投资者教育", t):
        return None
    return "退市风险"


@lru_cache(maxsize=2)
def _load(path, file_identity):
    doc = json.loads(path.read_text())
    known = {}
    missing = []
    reviews = []
    try:
        ledger = reviewed_subjects()
    except (OSError, KeyError, ValueError, TypeError, AttributeError):
        logger.warning("主体核验表不可用，逐条标记待核，保留其他来源")
        ledger = {}
    for row in doc["events"]:
        stamp = datetime.fromisoformat(row["time"])
        if row.get("verify_version") == 3 or "subject_review" in row:
            review = ledger.get(row["id"])
            try:
                reviewed_at = datetime.fromisoformat(row.get("reviewed_at", ""))
            except (ValueError, TypeError):
                missing.append(stamp)
                continue
            if (
                not review
                or review != row.get("subject_review")
                or reviewed_at.tzinfo is None
                or reviewed_at < stamp
                or row.get("document_sha256") != review["sha256"]
                or review["date"] != row["time"][:10]
                or review["title"] != row["title"]
                or row["code"] not in ("", review["code"])
                or row.get("pdf_sha256", review["sha256"]) != review["sha256"]
            ):
                missing.append(stamp)
                continue
            reviews.append((reviewed_at, review))
            if review["reason"]:
                # 保留原始公告键。后续更名和佐证不进入历史信号与摘要。
                resolved = {
                    k: row[k] for k in ("id", "time", "title", "document_sha256")
                }
                resolved["code"] = review["code"]
                known.setdefault(resolved["code"], []).append(
                    (stamp, review["reason"], None, resolved)
                )
            continue
        if not row["code"]:
            missing.append(stamp)
            continue
        history = history_reason(row["title"])
        if row.get("subject") == "victim_or_civil":
            history = None
        elif (
            history
            and ambiguous_notice(row["title"])
            and row.get("subject") != "target"
        ):
            missing.append(stamp)
            history = None
        risk = delisting_reason(row["title"])
        if history or risk:
            known.setdefault(row["code"], []).append((stamp, history, risk, row))
    for values in known.values():
        values.sort(key=lambda x: x[0])
    return known, missing, doc["checked_at"], doc["through"], doc["errors"], reviews


class SelectionRisk:
    def __init__(self, day, cutoff=None, *, reports_root=None):
        path = (
            PATH
            if reports_root is None
            else reports_root / "selection-risk" / "disclosures.json"
        )
        self.audit = {
            "status": "missing_data",
            "source": "巨潮公告标题",
            "excluded": {},
        }
        self.blocked = {}
        self.reviews = []
        self.warnings = {}
        if not day:
            return
        try:
            target = datetime.strptime(str(day).replace("-", ""), "%Y%m%d").date()
            if isinstance(cutoff, datetime):
                if cutoff.tzinfo is None or cutoff.astimezone(TZ).date() != target:
                    raise ValueError("风险时点缺时区或跨日")
                self.until = cutoff.astimezone(TZ)
            else:
                clock = str(cutoff or "23:59:59").replace(":", "")[:6].ljust(6, "0")
                self.until = datetime.strptime(
                    str(target) + clock, "%Y-%m-%d%H%M%S"
                ).replace(tzinfo=TZ)
            self.until = min(self.until, datetime.now(TZ))
            self.audit["selection_cutoff"] = self.until.isoformat()
            self.warnings, self.audit["kaipanla"] = warnings_as_of(
                path.parent.parent / "kaipanla-daily" / "risk", self.until
            )
            stat = path.stat()
            events, missing, checked, through, errors, reviews = _load(
                path, (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
            )
            self.until = min(self.until, datetime.fromisoformat(checked))
            self.reviews = [r for stamp, r in reviews if stamp <= self.until]
            missing = sum(stamp <= self.until for stamp in missing)
            stale = [k for k in HISTORY + RECENT if through.get(k, "") < str(target)]
            recent_start = datetime.fromisoformat(checked).date() - timedelta(
                days=WINDOW
            )
            if target < datetime.fromisoformat(checked).date():
                self.audit["recent_from"] = str(recent_start)
                self.audit["historical_window_partial"] = True
            self.audit.update(
                status="partial"
                if errors
                or stale
                or missing
                or self.audit.get("historical_window_partial")
                else "ok",
                checked_at=checked,
                as_of=self.until.isoformat(),
                unresolved=missing,
                stale=stale,
                errors=errors,
            )
            if errors or stale:
                logger.warning(
                    "选股风险公告未核全，沿用已知风险，缺口 %s",
                    sorted(set(stale) | set(errors)),
                )
            for code, rows in events.items():
                active = None
                for stamp, history, risk, row in rows:
                    if stamp > self.until:
                        break
                    if history:
                        active = dict(row, reason=history)
                        break
                    if risk and stamp.date() >= target - timedelta(days=WINDOW):
                        active = None if risk == "解除" else dict(row, reason=risk)
                if active:
                    self.blocked[code] = active
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            self.audit["error"] = type(exc).__name__
            logger.warning(
                "巨潮公告索引或日期不可用，历史待核实 (%s)", type(exc).__name__
            )

        self.audit["cninfo_status"] = self.audit["status"]
        self.audit["source"] = "巨潮资讯、开盘啦避雷啦"
        if (self.warnings or self.audit["status"] != "missing_data") and (
            self.audit.get("kaipanla", {}).get("status") != "complete"
            or self.audit["status"] != "ok"
        ):
            self.audit["status"] = "partial"
        self.audit["cninfo_count"] = (
            len(self.blocked) if "checked_at" in self.audit else None
        )
        self.audit["overlap"] = len(self.warnings.keys() & self.blocked.keys())
        for code, entries in self.warnings.items():
            reason = self.blocked.get(code, {"code": code, "reason": "开盘啦预警"})
            self.blocked[code] = {**reason, "kaipanla": entries}

    def excludes(self, code, name=""):
        bare = str(code or "").strip().upper().split(".")[0]
        bare = re.sub(r"^(?:SH|SZ|BJ)", "", bare)
        reason = self.blocked.get(bare)
        if is_st_stock(name):
            reason = reason or {"reason": "ST或退市整理", "name": name}
        if reason:
            self.audit["excluded"][bare] = reason
            return True
        return False

    def keep(self, rows):
        return [
            r
            for r in rows
            if not self.excludes(
                r.get("code") or r.get("ts_code") or r.get("stock_code"),
                r.get("name") or r.get("stock_name"),
            )
        ]
