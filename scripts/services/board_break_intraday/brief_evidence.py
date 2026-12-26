"""只投影已核验的本批数据。原文、全分钟、全部对局及来源仍保存在本地。"""
from collections import Counter
from datetime import datetime
import json
import re

from . import data, push_report
from .windows import WINDOWS


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def themes(raw, result):
    """沿用前夜题材成分核验。题材缺证不阻断筛选，也不从行业推测题材。"""
    from services import course_intraday_universe as universe
    prior = result['previous_trade_day']
    cutoff = datetime.fromisoformat(result['cutoff'])
    opens = result['context'].get('open_days') or []
    labels, sources, gaps = {}, {}, []
    checks = [('theme_launch', universe._theme_groups, ())]
    if len(opens) >= 2 and opens[-1] == prior and 'tracked_theme_members' in raw:
        checks.append(('tracked_theme_members', universe._tracked_groups, (opens[-2],)))
    for source, check, args in checks:
        try:
            groups, receipt, missing = check(raw, prior, cutoff, *args)
            sources[source] = receipt
            if missing:
                gaps.append(source)
            for group, members in groups:
                name = group['name']
                if not re.fullmatch(r'[\w（）()·+/-]{1,32}', name):
                    gaps.append(source)
                    continue
                for row in result['candidates']:
                    if members.get(row['code']) == row['name']:
                        labels.setdefault(row['code'], {})[group['code']] = name
        except universe.SOURCE_ERRORS:
            gaps.append(source)
    return dict(date=prior, sources=sources, gaps=sorted(set(gaps)),
                by_code={c: list(dict.fromkeys(groups.values())) for c, groups in labels.items()})


def _feedback(ctx, codes):
    # 每日保留独立样本分母，累计另列，避免超大单日被当作典型反馈。
    days = ctx.get('feedback') or []
    fields = ('outcome_date','sample_count','close_up_count','relimit_count','limit_down_count',
              'close_mean_pct','close_median_pct')
    detail = ('code','previous_height','break_change_pct','feedback_open_pct','feedback_close_pct','outcome')
    history, failures, partial = [], [], []
    for day in days:
        if day.get('status') != 'ok' or day.get('feedback_coverage_pct') != 100:
            partial.append([day['outcome_date'],day.get('status'),day.get('feedback_coverage_pct'),day.get('empty_reason')])
        bad = [r for r in day.get('details') or [] if r.get('feedback_close_pct') is not None
               and r['feedback_close_pct'] <= 0]
        if bad:
            worst = min(bad, key=lambda r:r['feedback_close_pct'])
            failures.append([day['outcome_date'],worst['code'],worst['previous_height'],worst['feedback_close_pct']])
    for day in ctx.get('stock_history_feedback') or []:
        for row in day.get('details') or []:
            if str(row['code']).split('.')[0] in codes:
                history.append([day['outcome_date'], *[row.get(k) for k in detail]])
    def aggregate(window):
        if len(window)!=5 or any(d.get('status')!='ok' or d.get('feedback_coverage_pct')!=100 for d in window):
            return None
        return [sum(d[k] for d in window) for k in fields[1:5]]
    return dict(每日反馈之日期样本收涨再板跌停均值中位=[[d.get(k) for k in fields] for d in days],
                前五及近五合计之样本收涨再板跌停=[aggregate(days[-10:-5]),aggregate(days[-5:])] if not ctx.get('gaps') else None,
                每日非正最差之日期代码高度涨幅=failures, 非完整日=partial,
                本股近二十日次日反馈非反包胜率=[['反馈日', *detail],*history] if history else [])


def _context(ctx, codes):
    market = ctx.get('market') or {}
    up, down = market.get('limit_up') or {}, market.get('limit_down') or {}
    sectors = market.get('sector_industry') or {}
    breadth = market.get('breadth') or {}
    return dict(
        截至=ctx.get('as_of'), 缺口=ctx.get('gaps'), 节点=ctx.get('nodes'),
        广度=breadth.get('summary'), 广度缺口=breadth.get('gap'),
        指数收盘涨幅={k:v.get('change_pct') for k,v in (market.get('indices') or {}).items() if isinstance(v, dict)},
        非ST涨停最高连板数炸板率=[up.get(k) for k in ('count_ex_st','highest_board_ex_st','consecutive_board_count_ex_st',
                                      'broken_rate_pct_ex_st')],
        涨停行业家数及高度=[[s['industry'],s.get('count'),s.get('max_board')]
                    for s in (up.get('industry_ranking_ex_st') or [])[:5]],
        非ST跌停与连续跌停=[down.get(k) for k in ('count_ex_st','consecutive_down_count_ex_st','consecutive_down_status')],
        行业={k:[[s['name'],s.get('change_pct')] for s in (sectors.get(k) or [])[:3]] for k in ('data','bottom')},
        反馈=_feedback(ctx,codes))


def _identity(notes, name, code):
    """仅抽取本股及肯定身份关系，绝不发送整段笔记或用否定句的子串。"""
    role = r'(?:前排|最票|核心|龙头|中军|高度)'
    stock = re.escape(name) + rf'(?:[（(]{code[:6]}(?:\.{code[-2:]})?[）)])?'
    link = r'[ \t：:·、，,]*(?:仍是|属于|确认为|定位为|是|为|的|属)?[ \t：:·、，,]*'
    # 仅允许已有的身份描述词；不能横跨另一个人名、股名或自由文本。
    pattern = re.compile(rf'(?:{stock}{link}(?:板块|市场|情绪|周期|绝对|短线|行业|短剧|科技|金融|消费|指数|主线|人气|日内|趋势|空间|唯一|辨识度)?{role}|{role}{link}{stock})')
    allowed = []
    for clause in re.split(r'[。；;\n\r！!]', notes.get('raw') or ''):
        if re.search(r'不|非|未|没|否|无|失去|掉队|排除|待|假|疑|或|若|算不上|不能|跟风|[？?]', clause):
            continue
        for match in pattern.finditer(clause):
            quote = match.group()
            if quote not in allowed:
                allowed.append(quote)
    return allowed


def _volume(bars):
    # 均按连续竞价，从第二根起；比较相邻等长区间，避免午休和集合竞价。
    n = min(5, (len(bars)-1)//2)
    earlier, latest = bars[-2*n:-n], bars[-n:]
    if not n or any((b['vol'] == 0) != (b['amount'] == 0) for b in earlier+latest):
        return None
    old, new = (sum(b['amount'] for b in group) for group in (earlier,latest))
    return [n, round(old), round(new), round(new/old, 3) if old else None]


def _sector(info):
    if info.get('status') == 'complete':
        return [info['peer_count'],round(info['median_pct'],4),round(info['up_pct'],4)]
    if info.get('status') == 'bounded':
        return [info.get('peer_count'),[info.get(k) for k in ('median_lower','median_upper')],
                [info.get(k) for k in ('up_pct_lower','up_pct_upper')], info.get('missing_count')]
    return None


def project(result):
    ctx, ranking = result['context'], result['pk']
    evidence = ranking['evidence']
    window = WINDOWS[result['stage']]
    notes = ctx.get('handwritten') or {}
    sector = evidence.get('sector') or {}
    peers = sector.get('by_code') or {}
    cards = {c['code']:c for c in evidence['candidates']}
    raw = {r['code']:r for r in result['candidates']}
    standings = {r['code']:r for r in ranking['rows']}
    opponents = push_report._opponents(ranking)
    ties = Counter(r['rank'] for r in ranking['rows'])
    fields = ['代码','简称','原连板','开盘相对昨收%','较昨收%','较开盘%','距高%','自低%','成交亿元',
              '均价线上成交额%','上涨分钟额%','偏离均价%','窗口涨幅%','窗口距高%','末段涨幅%']
    extra = ['路径(时刻:较昨收%)','末段[分钟数,前段元,末段元,倍数]','行业','剔己[家数,中位%,上涨占比%,缺失数可选]',
             '前夜题材','手写相关原句','PK[名次,并列,胜,同胜组内胜,最近对手依据]']
    rows = []
    for code in standings or cards:
        card = cards[code]
        rank = standings.get(code)
        info = peers.get(code) or {}
        match = None
        if rank:
            basis = push_report._rank_basis(rank,opponents[code],standings,peers)
            match = [rank['rank'], ties[rank['rank']]>1, rank['wins'], rank['direct_wins'], basis]
        rows.append([code, card['name'], card['height'], card['open_pct'], card['pct_chg'], card['from_open_pct'],
                     card['from_high_pct'], card['from_low_pct'], round(card['amount_yuan']/1e8, 4),
                     card['above_vwap_amount_pct'], card['upbar_amount_pct'], card['cutoff_vs_vwap_pct'],
                     card['trend_window_pct'], card['trend_from_high_pct'], card[window.recent_key], card['path'],
                     _volume(raw[code]['minute']['rows']), info.get('industry') or card.get('industry'),
                     _sector(info), result.get('theme_evidence',{}).get('by_code',{}).get(code,[]),
                     _identity(notes, card['name'], code), match])
    if any('turnover' in row for row in raw.values()):
        extra.append('换手率%（断板日收盘或本期估算，空值待核）')
        for row in rows:
            row.append(raw[row[0]]['turnover']['rates'])
        if all('band' in item['turnover'] for item in raw.values()):
            extra.append('换手分档（已核验项取较高档）')
            for row in rows:
                row.append(raw[row[0]]['turnover']['band'])
    return dict(前收环境=_context(ctx,{c[:6] for c in cards}), 手写日期=notes.get('date'),
                截止=result['cutoff'], 连板基线=evidence['baseline_date'], 行业时点=sector.get('captured_at'),
                行业口径=sector.get('basis'), 窗口=window.trend_label, 末段分钟=window.recent_minutes, 变化=result.get('comparison_notes',[]),
                缺口=[*result['gaps'],*push_report.data_gap_lines(ranking)],
                核验表=[fields+extra, *rows])
