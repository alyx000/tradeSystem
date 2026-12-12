"""正式复盘从事实日盘后归档只读呈现 ETF 份额。"""
from html import escape

from utils.etf_flow import etf_previous_session, label_etf_flow


def render(raw_data: dict, fact_date: str) -> str:
    flows = raw_data.get("etf_flow")
    if not flows:
        return ""
    previous = etf_previous_session(fact_date)
    rows = []
    for row in label_etf_flow(flows, fact_date, previous_session=previous):
        change = row.get("shares_change_billion")
        if change is None:
            continue
        name = str(row.get("name") or row.get("code") or "ETF")
        cells = (f"{change:+.2f}", row["date_label"], row["prev_date"] or "—")
        rows.append(f'<tr><th scope="row">{escape(name)}</th>'
                    + "".join(f"<td>{escape(cell)}</td>" for cell in cells) + "</tr>")
    if not rows:
        return ""
    return (
        '<table data-etf-flow="v1">'
        '<caption>重点 ETF 份额变动</caption>'
        '<thead><tr><th scope="col">ETF</th><th scope="col">份额变动（亿份）</th>'
        '<th scope="col">份额日期</th><th scope="col">对比数据日</th></tr></thead>'
        '<tbody>' + "".join(rows) + '</tbody></table>'
    )
