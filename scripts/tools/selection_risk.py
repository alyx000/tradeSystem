"""本机选股风险公告索引。仅查指定风险词，仅核验必要的立案正文，不推送。"""

import argparse
import fcntl
import json
import sys
from collections import Counter
from html import escape
from pathlib import Path
from urllib.parse import urlencode

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


from automations.kaipanla_evidence import shanghai
from services.selection_disclosures import PATH, update
from services.selection_risk import SelectionRisk
from utils.post_archive import atomic_text


def _review_link(url, text):
    if url.startswith(("https://static.cninfo.com.cn/", "https://www.csrc.gov.cn/")):
        return f'<a href="{escape(url)}">{escape(text)}</a>'
    return escape(text)


def _review_table(reviews):
    if not reviews:
        return ""
    hits = [r for r in reviews if r["reason"]]
    codes = {r["code"] for r in hits}
    rows = []
    for r in sorted(reviews, key=lambda r: (not r["reason"], r["date"])):
        link = _review_link(r["url"], "公告原文")
        if r["reference"]:
            link += " · " + _review_link(r["reference"], "身份佐证")
        rows.append(
            f"<tr><td>{escape(r['code'])} · {escape(r['issuer'])}</td>"
            f"<td>{escape(r['reason'] or '本条不剔除')}</td>"
            f"<td>{escape(r['note'])}<br>{escape(r['date'])} · {link}</td></tr>"
        )
    return f"""<details id="subjects"><summary>逐条核验 {len(reviews)} 条公告 · {len(hits)} 条符合剔除条件，涉及 {len(codes)} 个代码</summary>
<p>简称按事件发生时的公司列示。已因其他风险被剔除的代码不重复计算。本条不剔除仅指该公告，其他风险仍有效。</p>
<div><table><thead><tr><th>代码与公司</th><th>本条结论</th><th>主体与依据</th></tr></thead>
<tbody>{"".join(rows)}</tbody></table></div></details>"""


def report(gate):
    audit = gate.audit
    groups = Counter(
        e["reason"] if e.get("id") else "仅开盘啦" for e in gate.blocked.values()
    )
    kpl = audit.get("kaipanla", {})
    reviews = {item["id"]: item for item in gate.reviews}
    rows = []
    for code, row in sorted(
        gate.blocked.items(), key=lambda item: (not item[1].get("kaipanla"), item[0])
    ):
        entries = row.get("kaipanla", [])
        notices = []
        issuer = ""
        if entries:
            issuer = "<br>" + escape(entries[0]["name"])
            for entry in entries:
                notices.append(
                    escape(f"{entry['date']} · {entry['category']} · {entry['reason']}")
                )
        if row.get("id"):
            query = urlencode({"stockCode": code, "announcementId": row["id"]})
            review = reviews.get(row["id"])
            if review:
                link = _review_link(review["url"], row["title"])
                if not issuer:
                    issuer = "<br>" + escape(review["issuer"])
            else:
                link = f'<a href="https://www.cninfo.com.cn/new/disclosure/detail?{escape(query)}">{escape(row["title"])}</a>'
            notices.append(f"{escape(row['time'][:10])} · {link}")
        label = escape(row["reason"]) + (
            "<br>开盘啦预警" if entries and row.get("id") else ""
        )
        rows.append(
            f"<tr><td>{escape(code)}{issuer}</td><td>{label}</td><td>{'<br>'.join(notices)}</td></tr>"
        )
    extra = ""
    if "stocks" in kpl:
        observed = shanghai(kpl["observed_at"])
        extra = (
            f"开盘啦避雷啦 · 来源表 {kpl['source_date']} · {observed:%Y-%m-%d %H:%M} 已核表内 {kpl['base_stocks']} 只，"
            f"计入增量后 {kpl['stocks']} 只，与巨潮重合 {audit['overlap']} 只。"
            "预警仅作为筛选条件，不代表已被 ST 或退市。"
        )
    if kpl.get("status") != "complete":
        extra += " 开盘啦预警未核全。"
    coverage = "部分覆盖" if audit["status"] != "ok" else "关键词分页核对通过"
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>选股风险过滤依据</title>
<style>body{{margin:3% auto;padding:0 18px;max-width:1080px;font:16px/1.6 system-ui;color:#1a3040}}
h1{{font-size:25px}}p{{color:#465d68}}b{{color:#934328}}table{{border-collapse:collapse;width:100%}}
td,th{{padding:9px;text-align:left;border-bottom:1px solid #dfe8ed}}
th{{position:sticky;top:0;background:#164957;color:white}}a{{color:#155565;text-decoration:none}}
a:hover{{text-decoration:underline}}td:nth-child(-n+2){{white-space:nowrap}}tr:nth-child(even){{background:#f3f7f8}}
div{{overflow-x:auto}}input{{padding:8px 12px;border:1px solid #94acb4;border-radius:5px;font-size:16px}}
summary{{cursor:pointer;font-weight:bold;color:#164957}}details{{padding:12px;background:#f2f8f7;margin-bottom:16px}}
</style><h1>选股风险过滤依据</h1>
<p>巨潮资讯 · {escape(audit.get("checked_at", "未核验")[:19].replace("T", " "))} 上海时间 · <b>{coverage}</b></p>
<p>{escape(extra)}</p>
<p>合并去重 <strong>{len(rows)}</strong> 个历史证券代码，含已退市代码。每个代码最多列一条巨潮依据，开盘啦保留各项原因。
ST、退市整理简称另由扫描时检查。未命中不代表没有风险。</p>
<p>{"　".join(f"{escape(k)} {v}" for k, v in groups.most_common())}</p>
<p>范围为上市公司、控股股东和实控人。立案或调查不等于违法认定。退市风险取近一年已知提示并检查撤销。
公告缺码或主体待核 {audit.get("unresolved", "未知")} 条。关键词更新缺口为 {escape("、".join(audit.get("stale", [])) or "无")}。</p>
{_review_table(gate.reviews)}
<label>查找 <input type="search" placeholder="代码、预警简称或公告标题"></label>
<div><table><thead><tr><th>代码</th><th>过滤依据</th><th>日期与预警原因、公告原文</th></tr></thead>
<tbody>{"".join(rows)}</tbody></table></div>
<script>const details=document.querySelector('details');
if(details && location.hash==='#subjects')details.open=true;
document.querySelector('input').oninput=e=>{{
const term=e.target.value.trim();
for(const r of document.querySelectorAll('tbody tr'))r.hidden=!r.textContent.includes(term);
if(details)details.open=!!term&&!!details.querySelector('tbody tr:not([hidden])')
}}</script></html>"""


def refresh_local_report(day):
    gate = SelectionRisk(day)
    if gate.audit["status"] == "missing_data":
        raise ValueError("风险索引回读失败")
    atomic_text(PATH.with_name("index.html"), report(gate))
    return gate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--save", action="store_true")
    parser.add_argument("--input-by")
    args = parser.parse_args()
    if args.save:
        if not (args.input_by or "").strip():
            parser.error("保存需要 --input-by")
        PATH.parent.mkdir(parents=True, exist_ok=True)
        with PATH.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = update(PATH, True, args.input_by)
            gate = refresh_local_report(result["checked_at"][:10])
            result.update(
                status=gate.audit["status"],
                blocked=len(gate.blocked),
                kaipanla=gate.audit.get("kaipanla"),
                overlap=gate.audit.get("overlap"),
                unresolved=gate.audit.get("unresolved"),
            )
    else:
        result = update(PATH, False, args.input_by)
    events = result.pop("events")
    codes = {r.get("subject_review", {}).get("code") or r["code"] for r in events}
    result.update(rows=len(events), codes=len(codes - {""}))
    print(json.dumps(result, ensure_ascii=False))
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
