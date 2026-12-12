"""按课程原文逐项回验指数缺口和两市成交额；只读指定报告截面。"""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from functools import lru_cache
from hashlib import sha256
from html import escape
import json
import math
from pathlib import Path
import re
import sqlite3
from zoneinfo import ZoneInfo

from services.board_break_intraday.data import valid_source
from services.content_identity import canonical_content_sha256
from services.review_feedback_trends import _read
from services.review_visual_context import load_visual_context

SH = ZoneInfo("Asia/Shanghai")
INDICES = {
    "科创50": ("star50", "000688.SH"), "上证指数": ("shanghai", "000001.SH"),
    "深证成指": ("shenzhen", "399001.SZ"), "创业板指": ("chinext", "399006.SZ"),
}
# 只读明确的独立肯定句。自然语言未明确期限、对象或比较符，留给人工复核。
DAYS = {'一':1,'二':2,'两':2,'三':3,'四':4,'五':5,'六':6,'七':7,'八':8,'九':9,'十':10}
PERIOD = r'(?:(?:最迟|最晚)?(?:在)?(?:未来|随后|接下来|后续|今后)?(?P<count>[1-9]|10|[一二两三四五六七八九十])个?(?:交易日|开放日)(?:之内|以内|内))'
SUBJECT = r'(?P<subject>科创50(?:指数)?|上证指数|深证成指|创业板指)'
FORMATION = r'(?:今天|今日|当日)(?:形成|留下|出现)?的?(?:日线)?(?:向下(?:跳空)?|下跳)缺口'
SHOULD = r'(?:必须|需要|应当|应|要|须|需)?'
AMOUNT = r'(?:沪深)?两市(?:总)?成交额'
THRESHOLD = r'(?:达到|不低于|至少达到)(?P<threshold>[1-9]\d{0,2}(?:\.\d{1,3})?)万亿(?:元)?'
GAP = [re.compile(p) for p in (SUBJECT+FORMATION+SHOULD+PERIOD+'(?:完成)?回补',
                               PERIOD+SUBJECT+FORMATION+SHOULD+'(?:完成)?回补')]
TURNOVER = [re.compile(p) for p in (AMOUNT+SHOULD+PERIOD+SHOULD+THRESHOLD,
                                    PERIOD+AMOUNT+SHOULD+THRESHOLD)]
UNCERTAIN = re.compile(r'(?:回补.{0,8}缺口|缺口.{0,16}(?:补|修复)|两市成交额.{0,16}(?:达到|超过|万亿))')
NEXT_VOLUME = re.compile(r'(?:明日|明天|次一交易日|下一个交易日|下一交易日)(?:沪深)?两市成交额(?:需要|须|需|必须)(?:较(?:今日|今天|前一交易日)增加|补量)')
# 一次性口语条件的人工核对，哈希绑定整份原文，防止同 ID 的修订被当作原条件。
NOV25 = "613d2cdecfe2964abe7230c94df3f12e4f07d9faba507c89a10f79a1280a176a"
GAP_QUOTE = "三天里面要补掉，对吧？那最好就是本周就补掉"
AMOUNT_QUOTE = "一定要放量，那么它的基准成交量一定就在一点七万以上了"
SOURCE = 'tushare:index_daily'


def _rules(note):
    raw = note['raw_content'] or ''
    if note['id'] == 1320 and note['date'] == '2026-11-25':
        if sha256(raw.encode()).hexdigest() != NOV25:
            raise ValueError('原笔记指纹变化，11月25日课中条件待重新核对')
        return [dict(kind='gap', subject='科创50', sessions=3, milestones=(('次日',1),('本周',2)), quote=GAP_QUOTE),
                *[dict(kind='gap', subject=name, sessions=3, quote=GAP_QUOTE, comparison=True)
                  for name in INDICES if name != '科创50'],
                dict(kind='reference', threshold=17000, quote=AMOUNT_QUOTE)]
    reviewed = {
        (1299, '2026-11-23'): ('325bdc2c457a2cf27fe5f813039571aba7f5550c8adafa5b2d755d59b1cd1e50',
                              dict(kind='increase', sessions=1, quote='尚不足以支撑更大级别的持续反弹，明日需要补量')),
        (1142, '2026-11-05'): ('c2ba7c0371d8dd7baa8e3a422522ef716eeca7de639a8afc54aa36e26e2e7ee2',
                              dict(kind='turnover', threshold=20000, strict=True, sessions=1,
                                   quote='对明天来讲呢，市场震荡，成交量依然如果能维持在2万亿之上')),
    }
    known = reviewed.get((note['id'], note['date']))
    if known:
        digest, rule = known
        if sha256(raw.encode()).hexdigest() != digest:
            raise ValueError('原笔记指纹变化，课中量能条件待重新核对')
        return [rule]
    result, seen = [], set()
    for fragment in re.finditer(r'([^。；;！!？?\n]+)([。；;！!？?\n]|$)', raw):
        original, terminal = fragment.groups()
        preceding = raw[max(0, fragment.start()-80):fragment.start()].strip()
        if terminal in ('？', '?') or re.search(r'(?:假设|举例|转述|有人(?:说|问)|如果)[^。！？]{0,30}[：:]$', preceding):
            continue
        clause = re.sub(r'^(?:\[(?:老师观点|课堂原文)\]|【(?:老师观点|课堂原文)】|鞠磊[：:])', '', original.strip())
        clause = re.sub(r'[\s，,]', '', clause)
        for pattern in (*GAP, *TURNOVER, NEXT_VOLUME):
            match = pattern.fullmatch(clause)
            if match is None:
                continue
            token = match.groupdict().get('count', '1')
            sessions = int(token) if token.isdigit() else DAYS[token]
            if pattern is NEXT_VOLUME:
                rule = dict(kind='increase', sessions=1)
                if clause.startswith(('明日','明天')):
                    rule['tomorrow'] = True
                if '较今日' in clause or '较今天' in clause:
                    rule['today_amount'] = True
            elif 'subject' in match.groupdict():
                subject = match['subject'].replace('科创50指数','科创50')
                rule = dict(kind='gap', subject=subject, sessions=sessions)
            else:
                rule = dict(kind='turnover', threshold=float(Decimal(match['threshold'])*10000), sessions=sessions)
            key = tuple(rule.items())
            if key not in seen:
                result.append(dict(**rule, quote=original.strip()))
                seen.add(key)
            break
    return result


def _stamp(text, default_zone):
    stamp = datetime.fromisoformat(text)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=default_zone)
    return stamp.astimezone(SH)


def _calendar(conn, source, count, as_of):
    """只要求上一开放日至截止日的自然日日历齐全；期限可在报告日之后。"""
    prev = conn.execute("SELECT max(date) FROM trade_calendar WHERE exchange='SSE' AND is_open=1 AND date<?",
                        (source,)).fetchone()[0]
    future = conn.execute("SELECT date FROM trade_calendar WHERE exchange='SSE' AND is_open=1 AND date>? "
                          "ORDER BY date LIMIT ?", (source, count or 1)).fetchall()
    if not prev or len(future) != (count or 1):
        raise ValueError('上一开放日或截止日的SSE日历不足')
    first_observation = future[0][0]
    due = future[-1][0] if count else max(source, as_of)
    rows = conn.execute("SELECT date,is_open FROM trade_calendar WHERE exchange='SSE' AND date BETWEEN ? AND ? "
                        "ORDER BY date", (prev, due)).fetchall()
    first, last = date.fromisoformat(prev), date.fromisoformat(due)
    if (len(rows) != (last-first).days+1
            or any(row[0] != (first+timedelta(days=i)).isoformat() or row[1] not in (0, 1)
                   for i, row in enumerate(rows))):
        raise ValueError('SSE日历不连续或非法')
    return prev, [r[0] for r in rows if r[0] > source and r[1]], first_observation, dict(rows)[source]


def _positive(n):
    return type(n) in (float, int) and math.isfinite(n) and n > 0


def _read_market(daily_dir, conn, day, report_date):
    if daily_dir is None:
        record = conn.execute('SELECT raw_data FROM daily_market WHERE date=?', (day,)).fetchone()
        try:
            envelope = json.loads(record[0]) if record else {}
        except (ValueError, TypeError):
            return {}, None
    else:
        envelope = _read(Path(daily_dir)/day/'post-market.yaml', yaml_file=True)
    if not isinstance(envelope, dict):
        return {}, None
    raw = envelope.get('raw_data') or {}
    if envelope.get('date') != day or not isinstance(raw, dict) or raw.get('date') != day:
        return {}, None
    try:
        stamp = _stamp(envelope['generated_at'], SH)
        raw_stamp = _stamp(raw['generated_at'], SH)
    except (KeyError, TypeError, ValueError):
        return {}, None
    close = datetime.combine(date.fromisoformat(day), time(15), SH)
    if not (close <= raw_stamp <= stamp and stamp.date().isoformat() <= report_date):
        return {}, None
    return {key:raw.get(key) for key in ('indices','total_volume')}, stamp.isoformat(timespec='seconds')


def _bar(raw, day, name):
    key, code = INDICES[name]
    indices = raw.get('indices')
    row = indices.get(key) if isinstance(indices, dict) else None
    if (not valid_source(row) or row.get('code') != code or row.get('trade_date') != day
            or row.get('_source') != SOURCE
            or not all(_positive(row.get(k)) for k in ('high', 'low', 'open', 'close'))):
        return None
    if not row['low'] <= min(row['open'], row['close']) <= max(row['open'], row['close']) <= row['high']:
        return None
    return row


def _amount(raw, day):
    row = raw.get('total_volume')
    if (not valid_source(row) or row.get('_source') != SOURCE
            or any(row[k] != day for k in ('trade_date', 'date') if k in row)):
        return None
    values = [row.get(k) for k in ('shanghai_billion','shenzhen_billion','total_billion')]
    if not all(_positive(v) for v in values) or abs(sum(values[:2])-values[2]) > .021:
        return None
    return values[2]


def _outcome(hit_days, missing, reached):
    if hit_days:
        return ('已于' if not any(d < hit_days[0] for d in missing) else '已核至迟于') + hit_days[0] + '兑现'
    if missing:
        return '证据不足'
    return '到期未兑现' if reached else '未到期，尚未兑现'


def _gap_stage(hits, missing, target, fact_day):
    if any(day <= target for day in hits):
        return '已补'
    if any(day <= target for day in missing):
        return '待核'
    return '未补' if target <= fact_day else '待观察'


def _evaluate(rule, source_day, previous, future, fact_day, market):
    due = None if rule['kind'] == 'reference' else future[-1]
    days = [d for d in future if d <= fact_day]
    row = dict(**rule, due=due, observations=[], missing=[])
    if rule['kind'] == 'gap':
        subject = rule['subject']
        before, start = _bar(market(previous)[0], previous, subject), _bar(market(source_day)[0], source_day, subject)
        if not before or not start:
            row.update(result='缺口形成日或前一日行情待核', missing=[d for d,b in ((previous,before),(source_day,start)) if not b])
            return row
        upper, lower = before['low'], start['high']
        if lower >= upper:
            row['result'] = '形成日未出现完整向下跳空'
            return row
        row.update(lower=lower, upper=upper)
        touches, closes = [], []
        for d in days:
            raw, stamp = market(d)
            bar = _bar(raw, d, subject)
            if not bar:
                row['missing'].append(d)
                continue
            if bar['high'] >= upper:
                touches.append(d)
            if bar['close'] >= upper:
                closes.append(d)
            row['observations'].append(f"{d} 最高 {bar['high']:.2f}，收盘 {bar['close']:.2f}（归档 {stamp}）")
        row['intraday'] = _outcome(touches, row['missing'], fact_day >= due)
        row['closing'] = _outcome(closes, row['missing'], fact_day >= due)
        row['result'] = '盘中' + row['intraday'] + '；收盘' + row['closing']
        for label, offset in rule.get('milestones', ()):
            target = future[offset-1]
            issues = [d for d in row['missing'] if d <= target]
            intraday = _outcome([d for d in touches if d <= target], issues, fact_day >= target)
            closing = _outcome([d for d in closes if d <= target], issues, fact_day >= target)
            row['observations'].append(f'{label}观察 {target}，盘中{intraday}；收盘{closing}')
            high_stage = _gap_stage(touches, row['missing'], target, fact_day)
            close_stage = _gap_stage(closes, row['missing'], target, fact_day)
            stage = high_stage if high_stage == close_stage else f'盘中{high_stage}、收盘{close_stage}'
            row.setdefault('stages', []).append(f'{label} {target[5:]} {stage}')
    else:
        threshold = rule.get('threshold')
        hits = []
        amounts = {}
        prev = source_day
        for d in days:
            raw, stamp = market(d)
            value, previous_amount = _amount(raw, d), _amount(market(prev)[0], prev)
            prev = d
            if value is None:
                row['missing'].append(d)
                continue
            amounts[d] = value
            if rule['kind'] == 'increase':
                if previous_amount is None:
                    row['missing'].append(d)
                    continue
                satisfied = value > previous_amount
                benchmark = '成交额增加' if satisfied else '成交额未增加'
            else:
                satisfied = value > threshold if rule.get('strict') else value >= threshold
                benchmark = '满足参照' if satisfied else '未满足参照'
            if satisfied:
                hits.append(d)
            delta = '较前日待核' if previous_amount is None else f'较前日 {value-previous_amount:+,.2f} 亿'
            row['latest'] = f'{d} {value:,.2f} 亿，{delta}'
            row['observations'].append(f"{row['latest']}，{benchmark}（归档 {stamp}）")
        if rule['kind'] == 'reference':
            # 课程中的修复首日没有机械定义，因此不把发言后第二个交易日指定为“修复次日”。
            row['result'] = row.get('latest', '等候可核验成交额')
            if amounts:
                row['result'] += f"；观察窗内{len(hits)}天达到参照（有效{len(amounts)}天）"
            if hits:
                following = [d for d in days if d > hits[0]]
                if not following:
                    row['maintenance'] = '首个已核达标日之后尚无可观察的后续开放日'
                else:
                    matched = sum(amounts[d] >= threshold for d in following if d in amounts)
                    covered = sum(d in amounts for d in following)
                    row['maintenance'] = f'首个已核达标日 {hits[0]} 之后，{len(following)} 个观察日中 {matched} 天维持参照，{covered} 天有有效成交额'
            else:
                row['maintenance'] = '观察窗内尚无已核达标日，后续维持待观察'
        else:
            row['result'] = _outcome(hits, row['missing'], fact_day >= due)
    return row


def _review_rule(rule, note, conn, fact, market, known):
    previous, future, first, source_open = _calendar(conn, note['date'], rule.get('sessions'), fact)
    if rule['kind'] == 'gap' and not source_open:
        raise ValueError('笔记所指的今日缺口形成日非SSE开放日')
    if rule.get('today_amount') and not source_open:
        raise ValueError('笔记比较今日成交额，但来源日休市')
    if rule.get('tomorrow') and date.fromisoformat(first) != date.fromisoformat(note['date'])+timedelta(days=1):
        raise ValueError('笔记所指明日为休市日，目标开放日待核')
    if rule['kind'] == 'reference' and len(future) > 10:
        return None   # 无截止参照展示十个后续开放日；只界定报告篇幅。
    if rule['kind'] != 'reference' and fact > future[-1]:  # 最近到期保留五个后续开放日，之后不再占用每日篇幅。
        elapsed = conn.execute("SELECT count(*) FROM trade_calendar WHERE exchange='SSE' "
                               "AND is_open=1 AND date>? AND date<=?", (future[-1],fact)).fetchone()[0]
        if elapsed > 5:
            return None
    first_open = datetime.combine(date.fromisoformat(first), time(9,15), SH)
    if known >= first_open:
        raise ValueError('该条件在观察开始后才有可核验记录，仅供事后回看')
    return _evaluate(rule, note['date'] if source_open else previous, previous, future, fact, market)


def load(daily_dir, db_path, report_date):
    ctx = load_visual_context(db_path, report_date)
    fact = ctx.get('fact_date')
    payload = dict(report_date=report_date, fact_date=fact, notes=[], pending=[], gaps=[])
    if not fact:
        payload['gaps'].append(ctx['reason'])
        return payload
    since = (date.fromisoformat(fact) - timedelta(days=75)).isoformat()
    try:
        with closing(sqlite3.connect(Path(db_path).resolve().as_uri()+'?mode=ro', uri=True)) as conn:
            conn.row_factory = sqlite3.Row

            @lru_cache(maxsize=None)
            def market(d):
                return _read_market(daily_dir, conn, d, report_date)

            notes = conn.execute('SELECT n.id,n.date,n.title,n.raw_content,n.created_at,n.published_at,n.fetched_at,n.content_sha256 '
                                 'FROM teacher_notes n JOIN teachers t ON n.teacher_id=t.id '
                                 'WHERE t.name=? AND n.date BETWEEN ? AND ? ORDER BY n.date DESC,n.id',
                                 ('鞠磊', since, report_date))
            for note in notes:
                try:
                    known = _stamp(note['created_at'], timezone.utc)
                    if known.date().isoformat() > report_date:
                        continue
                    rules = _rules(note)
                    pending = (not rules and (date.fromisoformat(fact)-date.fromisoformat(note['date'])).days <= 7
                               and UNCERTAIN.search(note['raw_content'] or ''))
                    if not rules and not pending:
                        continue
                    if note['content_sha256'] and canonical_content_sha256(note['raw_content']) != note['content_sha256']:
                        raise ValueError('归档原文与来源校验值不符')
                    for key in ('published_at','fetched_at'):
                        if note[key]:
                            if datetime.fromisoformat(note[key]).tzinfo is None:
                                raise ValueError('来源时间缺少时区')
                            known = max(known, _stamp(note[key], SH))
                    if known.date().isoformat() > report_date:
                        continue
                    entry = dict(note_id=note['id'], source_day=note['date'], title=note['title'],
                                 known_at=known.isoformat(timespec='seconds'), rows=[],
                                 provenance=('原文校验通过' if note['content_sha256'] else '旧档按现存原文回看，原文版本时间未独立核验'))
                    if pending:
                        payload['pending'].append(entry)
                        continue
                    for rule in rules:
                        try:
                            row = _review_rule(rule, note, conn, fact, market, known)
                        except (ValueError, TypeError, OverflowError) as exc:
                            payload['gaps'].append(f"#{note['id']} {rule.get('subject','两市成交额')}：{exc}")
                            continue
                        if row is None:
                            continue
                        entry['rows'].append(row)
                        if row['missing']:
                            payload['gaps'].append(f"#{note['id']} {rule.get('subject','两市成交额')} 缺少有效行情 "
                                                   + '、'.join(row['missing']))
                    if entry['rows']:
                        payload['notes'].append(entry)
                except (ValueError, TypeError, OverflowError) as exc:
                    payload['gaps'].append(f"teacher_notes#{note['id']}：{exc}")
    except (sqlite3.Error, OSError) as exc:
        payload['gaps'].append(f'老师笔记或日历不可读：{exc}')
    return payload


def render(payload, report_date):
    payload = payload or {}
    if payload.get('report_date') != report_date:
        raise ValueError('老师条件复核日不符')
    gaps = payload['gaps']
    out = ['<div class="card" data-due-market-conditions="v1"><h3>老师点名的缺口与补量条件</h3>']
    for note in payload['notes']:
        out.append(f'<p><strong>{escape(note["source_day"])} 鞠磊课 · teacher_notes#{note["note_id"]}</strong>，'
                   f'截至 {escape(payload["fact_date"])}。</p>')
        details = []
        for row in note['rows']:
            name = row.get('subject', '沪深两市成交额')
            if row['kind'] == 'reference':
                heading = f'本课约{row["threshold"]/10000:g}万亿元参照，老师未定截止日'
            elif row['kind'] == 'increase':
                heading = f'较前一开放日增加，截止 {row["due"]}'
            elif row['kind'] == 'turnover':
                comparison = '高于' if row.get('strict') else '达到'
                heading = f'{comparison}{row["threshold"]/10000:g}万亿元，截止 {row["due"]}'
            else:
                heading = f'补缺截止 {row["due"]}'
            result = row['result']
            if row['kind'] in ('increase','turnover') and row.get('latest'):
                result += '；' + row['latest']
            line = escape(f'{name} · {heading}。{result}')
            if not row.get('comparison'):
                if row.get('stages'):
                    stages = '，'.join(row['stages'])
                    final = f'最终截止 {row["due"]}'
                    if payload['fact_date'] >= row['due']:
                        final += '（'+row['result']+'）'
                    out.append('<p>'+escape(f'{name}补缺（盘中／收盘） · {stages}，{final}。')+'</p>')
                else:
                    out.append('<p>'+line+'</p>')
            if row['kind'] == 'reference':
                out.append('<p class="sub">'+escape(row['maintenance'])+'。修复起点和持续天数未量化。</p>')
            details.append(('<b>同日指数对照</b> ' if row.get('comparison') else '') + line)
            if 'upper' in row:
                details.append(f'缺口区间 {row["lower"]:.4f}～{row["upper"]:.4f}')
            details.extend(escape(s) for s in row['observations'])
            if not row.get('comparison'):
                details.append('原文节录「'+escape(row['quote'])+'」')
        out.append(f'<details class="evidence" data-as-of="{escape(payload["fact_date"])}" '
                   f'data-items="{len(note["rows"])}"><summary>来源与逐日行情（{len(note["rows"])}项）</summary>'
                   '<div class="evidence-body"><p>'+ escape(note['title'])+'；笔记最迟可确认时间 '+escape(note['known_at'])
                   +'；'+escape(note['provenance'])+'。行情取同日盘后归档 tushare:index_daily。</p><p>'+'<br>'.join(details)+'</p></div></details>')
    if payload.get('pending'):
        pending = payload['pending']
        out.append(f'<details class="evidence" data-as-of="{escape(payload["fact_date"])}" data-items="{len(pending)}">'
                   f'<summary>其他近期相关笔记，条件待人工核对（{len(pending)}项）</summary><div class="evidence-body">'
                   '<p>以下来源未识别出可独立核对的对象、条件和交易日期限，未计入到期结果。</p>')
        out.extend(f'<p>{escape(n["source_day"])} · teacher_notes#{n["note_id"]} · {escape(n["title"])}</p>'
                   for n in pending)
        out.append('</div></details>')
    if not payload['notes']:
        out.append('<p>本期暂无已核定的具名条件，未量化的口述仍待人工核对。</p>')
    out.extend('<p class="sub">'+escape(g)+'</p>' for g in gaps)
    return ''.join(out)+'</div>', list(gaps)
