"""Short-card observations. Membership is sealed before this module runs."""
from collections import Counter
from pathlib import Path
from statistics import median
import io
import hashlib

import pandas as pd
from . import persistence
from .enrich import read, sha
from .final_comparison import calendar


def measure(rows, days):
    result = persistence.metrics(rows, days)
    if result['status'] != 'complete':
        return result
    streak = result['streaks']['2']
    today = result['last5'][-1]
    return dict(status='complete', ratio=today['ratio'], previous_ratio=result['last5'][-2]['ratio'],
                volume_change_pct=today['volume_change_pct'], days=streak['days'], at_least=streak['at_least'])


def ratio_text(value):
    if value < 2 and round(value, 2) == 2:
        return '<2.00'
    return f'{value:.2f}'


def pick(rows):
    active = sorted((r for r in rows if r.get('days', 0) > 0),
                    key=lambda r: (-r['ratio'], -r['days'], r['code']))
    if len(active) <= 3:
        return active
    longest = max(active, key=lambda r: r['days'])
    return active[:2] + [active[2] if longest in active[:2] else longest]


def sector_line(candidates, peers):
    totals = Counter(p['industry'] for p in candidates if p.get('industry') not in (None,'','未分类'))
    top = max(totals.values(), default=0)
    if top < 2:
        return ''
    leaders = sorted(k for k,v in totals.items() if v == top)
    if len(leaders)>1:
        return f'A组有{len(leaders)}个板块并列最多，各{top}/{len(candidates)}只'
    sector = leaders[0]
    members = [p for p in peers if p['industry']==sector]
    valid = [p['ratio5'] for p in members if p['status']=='complete']
    label = f'A组集中度 · {sector} {top}/{len(candidates)} 只'
    coverage = f'（可比{len(valid)}/{len(members)}）' if len(valid)<len(members) else ''
    value = f'{median(valid):.2f}倍' if valid else '待核'
    return f'{label}  \n板块5日量倍数中位数 {value}{coverage}'


def prior_focus(run, data, previous):
    if data['changes']['previous_date'] != previous:
        return None
    other = run.parent / previous
    manifest = other / 'enhanced-v2/run-receipt.json'
    if str(manifest) not in data['sources']:
        return None
    if sha(manifest) != data['sources'][str(manifest)]:
        raise ValueError('上期归档摘要不符')
    receipt = read(manifest)
    if receipt['date'] != previous or receipt['validation'] != 'passed':
        raise ValueError('上期日期或核验状态不符')
    validation = receipt.get('phone_card_validation')
    if not validation:
        # A confirmed preview can recover the prior highlights after a wording failure.
        if receipt.get('delivery', {}).get('reason') != 'wording_failed':
            return None
        previews = []
        for path in sorted((other/'enhanced-v2/dingtalk').glob('*.json')):
            entry = read(path)
            if (entry.get('delivery_kind') == 'user_requested_archived_phone_card'
                    and entry.get('date') == previous and entry.get('status') == 'sent'
                    and entry.get('source_archive_sha256') == data['sources'][str(manifest)]):
                previews.append((path,entry))
        if len(previews) != 1:
            return None
        ledger, delivery = previews[0]
        digest = ledger.stem
        validation = Path(delivery['phone_card_validation']).resolve()
        folder = other/'enhanced-v2/final-comparison/phone-cards'
        if (delivery['content_sha256']!=digest or delivery['total_parts']!=1
                or delivery['sent_parts']!=[0] or delivery['part_sha256']!=[digest]
                or not any(x['part']==0 and x['result']=='confirmed_success' for x in delivery['attempts'])
                or sha(ledger.with_suffix('.md'))!=digest
                or validation.parent!=folder or Path(delivery['phone_card']).resolve().parent!=folder
                or sha(delivery['phone_card'])!=digest or sha(validation)!=delivery['phone_card_validation_sha256']
                or sha(validation)!=validation.name.split('.')[0]):
            raise ValueError('上期预览与送达回执不符')
        proof = read(validation)
        if proof['content_sha256']!=digest:
            raise ValueError('上期预览重点不符')
    def checked(path):
        path = Path(path).resolve()
        if sha(path) != receipt['sha256'][str(path.relative_to(other))]:
            raise ValueError('上期重点来源漂移')
        return read(path)
    if receipt.get('phone_card_validation'):
        proof = checked(validation)
    evidence = Path(receipt['full_report']).with_suffix('').with_suffix('.json')
    prior = checked(evidence)
    if (proof['date'] != previous or prior['date'] != previous or proof['status'] != 'passed'
            or proof['evidence_sha256'] != evidence.stem or sha(evidence) != evidence.stem
            or (receipt.get('phone_card_validation') and proof['featured_codes'] != receipt['featured_codes'])):
        raise ValueError('上期短卡未绑定最终名单')
    return {p['code']:p for p in prior['persistence']['candidates'] if p['code'] in proof['featured_codes']}


def build(run, recent, data, history):
    days = calendar(run, data['market_coverage'])[-30:]
    if days != data['persistence']['days'] or days[-5:] != recent['days']:
        raise ValueError('形态、持续性和开放日日历不一致')
    prev = prior_focus(run, data, days[-2])
    path = run / 'cache/daily.pkl'
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if data['sources'][str(path)] != digest:
        raise ValueError('历史量能行情摘要不符')
    frame = pd.read_pickle(io.BytesIO(raw))
    codes = {item['code'] for item in history} | set(prev or {})
    frame = frame.loc[frame.ts_code.isin(codes) & frame.trade_date.isin(days), ['ts_code','trade_date','vol']]
    groups = {code:g.to_dict('records') for code,g in frame.groupby('ts_code')}
    values = {code:measure(groups.get(code, []), days) for code in sorted(codes)}
    rows = [dict(item, **values[item['code']]) for item in history]
    valid = [p for p in rows if p['status']=='complete']
    alerts = []
    pending = 0
    for code, p in (prev or {}).items():
        if p['status']!='complete':
            pending += 1
            continue
        before = p['streaks']['2']
        if not before['days']:
            continue
        m = values[code]
        if (m['status']!='complete' or p['last5'][-1]['date']!=days[-2]
                or p['last5'][-1]['ratio'] != m['previous_ratio']):
            pending += 1
        elif not m['days']:
            alerts.append(dict(code=code, name=p['name'], previous_days=before['days'],
                               at_least=before['at_least'], ratio=m['ratio']))
    alerts.sort(key=lambda p:(-p['previous_days'],p['code']))
    return dict(day=run.name, daily_sha256=digest, rows=rows, samples=pick(valid), verified=len(valid),
                active=sum(p['days']>0 for p in valid), prior_date=days[-2], prior_known=prev is not None,
                prior_pending=pending, breaks=alerts, prior_metrics={k:values[k] for k in (prev or {})},
                concentration=sector_line(data['persistence']['candidates'],data['persistence']['peers']))


def line(p):
    change = p['volume_change_pct']
    arrow = '↑' if change>0 else '↓' if change<0 else '→'
    structure = {'结构已失效':' · 结构失效','待核验':' · 结构待核'}.get(p.get('structure_status'),'')
    return (f"- {p['name']} {p['code'][:6]} · {ratio_text(p['ratio'])}倍{arrow} "
            f"· 连续{'至少' if p['at_least'] else ''}{p['days']}天{structure}")


def sections(t):
    parts = []
    if t['concentration']:
        parts.append(t['concentration'])
    n = len(t['rows'])
    if n:
        count = f"{t['active']}只当日达2倍" if t['verified'] else '量能待核'
        gap = f"（可核{t['verified']}/{n}）" if t['verified']<n else ''
        parts.append(f"**近5日仅历史命中 {n}只** · {count}{gap}")
        if t['samples']:
            parts.append('\n'.join(map(line,t['samples'])))
    if t['breaks']:
        b = t['breaks'][0]
        extra = f"等{len(t['breaks'])}只中断" if len(t['breaks'])>1 else ''
        label = f"上期重点 · {b['name']} {b['code'][:6]}{extra}"
        parts.append(f"{label}  \n连续{'至少' if b['at_least'] else ''}{b['previous_days']}天达2倍后中断，现为{ratio_text(b['ratio'])}倍")
    if not t['prior_known']:
        parts.append('上期重点待核')
    elif t['prior_pending']:
        parts.append(f"上期重点中{t['prior_pending']}只待核")
    return parts
