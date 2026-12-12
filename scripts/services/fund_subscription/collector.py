"""Append-only public-source archives with explicit coverage boundaries."""
from __future__ import annotations

import csv
import fcntl
import hashlib
import io
import json
import re
import subprocess
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlencode, urlparse

CST = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parents[3] / 'data/reports/fund-subscription/automatic'
URL = 'https://fund.eastmoney.com/data/FundNewIssue.aspx?' + urlencode(
    {'t': 'xcln', 'sort': 'jzrgq,desc', 'y': '', 'page': '1,50000', 'isbuy': '0'})
MISSING = {'', '-', '--', '---', '暂无', 'None', 'null'}
EVIDENCE_DOMAINS = ('sse.com.cn', 'szse.cn', 'csrc.gov.cn', 'cs.com.cn',
                    'yhzqjj.com', 'finance.sina.com.cn')


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def sha(data):
    return hashlib.sha256(data).hexdigest()


@contextmanager
def locked(root):
    root.mkdir(parents=True, exist_ok=True)
    with (root / '.lock').open('a') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('collector_already_running') from None
        yield


def fetch(url):
    """curl bounds connect, whole request, redirects, protocol and payload size."""
    result = subprocess.run(
        ['/usr/bin/curl', '--fail', '--silent', '--show-error', '--location',
         '--proto', '=https', '--proto-redir', '=https', '--max-redirs', '3',
         '--connect-timeout', '10', '--max-time', '90', '--max-filesize', '20000000',
         '--user-agent', 'Mozilla/5.0', url], capture_output=True, timeout=95)
    if result.returncode:
        raise RuntimeError('download_failed: ' + result.stderr.decode(errors='replace')[:300])
    if not result.stdout or len(result.stdout) > 20000000:
        raise ValueError('empty_or_oversized_response')
    return result.stdout


def parse_payload(raw):
    text = raw.decode('utf-8-sig').strip()
    match = re.fullmatch(r'var\s+newfunddata\s*=\s*(\{.*\})\s*;?', text, re.S)
    if not match:
        raise ValueError('unexpected_response_wrapper')
    # This is JavaScript object notation, not executable JavaScript.
    from akshare.utils import demjson
    payload = demjson.decode(match.group(1))
    rows = payload.get('datas')
    if (not isinstance(rows, list) or not rows or
            int(payload.get('record', -1)) != len(rows) or
            int(payload.get('curpage', -1)) != 1 or int(payload.get('pages', -1)) != 1):
        raise ValueError('empty_or_incomplete_pagination')
    return rows


def normalize(rows, today):
    result, seen = [], set()
    for row in rows:
        if not isinstance(row, list) or len(row) != 19:
            raise ValueError('source_schema_changed')
        code = str(row[0])
        if not re.fullmatch(r'\d{6}', code) or code in seen or not row[1]:
            raise ValueError('invalid_or_duplicate_fund_identity')
        seen.add(code)
        raw_amount = str(row[5]).strip()
        amount = None
        if raw_amount not in MISSING:
            try:
                number = Decimal(raw_amount.replace(',', ''))
                if not number.is_finite() or number < 0:
                    raise InvalidOperation
                amount = str(number)
            except InvalidOperation:
                raise ValueError('invalid_issue_shares:' + code) from None
        raw_date = str(row[6]).strip()
        inception = None if raw_date in MISSING else date.fromisoformat(raw_date).isoformat()
        if inception and inception > today.isoformat():
            raise ValueError('future_inception_date:' + code)
        result.append(dict(fund_code=code, fund_name=str(row[1]), issuer=str(row[2]),
                           fund_type=str(row[4]), issue_shares_yi=amount,
                           amount_status='missing_data' if amount is None else 'source_rounded',
                           inception_date=inception, subscription_period_raw=str(row[10]),
                           source_group_id_unverified=str(row[17]),
                           primary_fund_status='unverified', net_subscription_cny=None))
    return sorted(result, key=lambda row: row['fund_code'])


def changes(old, current):
    before = {r['fund_code']: r for r in old}
    after = {r['fund_code']: r for r in current}
    return dict(baseline_created=not bool(old),
                added_codes=sorted(after.keys() - before.keys()) if old else [],
                changed_codes=sorted(k for k in after.keys() & before.keys() if after[k] != before[k]),
                removed_codes=sorted(before.keys() - after.keys()))


def read_baseline(root):
    pointer = root / 'latest_success.json'
    if not pointer.exists():
        return [], None
    info = json.loads(pointer.read_text(encoding='utf-8'))
    location = (root / info['path']).resolve()
    if root.resolve() not in location.parents:
        raise ValueError('invalid_baseline_path')
    raw = location.read_bytes()
    if sha(raw) != info['sha256']:
        raise ValueError('baseline_hash_mismatch')
    snapshot = json.loads(raw)
    if snapshot['collection_status'] != 'success':
        raise ValueError('invalid_baseline_status')
    return snapshot['rows'], info


def collect(input_by, root=ROOT, downloader=fetch, parser=parse_payload):
    if not input_by.strip():
        raise ValueError('input_by_required')
    now = datetime.now(CST)
    with locked(root):
        run = root / now.date().isoformat() / (now.strftime('%H%M%S') + '-' + uuid.uuid4().hex[:8])
        run.mkdir(parents=True)
        receipt = dict(schema_version=1, input_by=input_by, fetched_at=now.isoformat(),
                       source_url=URL, collection_status='source_failed', coverage_status='partial',
                       scope='source_listing_isbuy_0_not_verified_market_universe',
                       primary_fund_dedup_status='unverified', total_net_subscription_cny=None,
                       total_issue_shares_yi=None, attempts=[], snapshot_path=str(run / 'snapshot.json'))
        try:
            old, baseline = read_baseline(root)
            receipt['previous_success'] = baseline
            raw = None
            for attempt in range(1, 3):
                try:
                    raw = downloader(URL)
                    (run / f'raw-{attempt}.js').write_bytes(raw)
                    rows = normalize(parser(raw), now.date())
                    receipt['attempts'].append(dict(attempt=attempt, status='success', sha256=sha(raw)))
                    break
                except Exception as exc:
                    receipt['attempts'].append(dict(attempt=attempt, status='source_failed',
                                                    error=f'{type(exc).__name__}: {exc}'[:400]))
            else:
                raise ValueError('all_attempts_failed')
            delta = changes(old, rows)
            old_by_code = {r['fund_code']: r for r in old}
            regressions = [r['fund_code'] for r in rows if r['fund_code'] in old_by_code
                           and any(old_by_code[r['fund_code']][key] is not None and r[key] is None
                                   for key in ('issue_shares_yi', 'inception_date'))]
            # The endpoint claims a historical list. Any disappearing code needs review;
            # do not silently ratchet the baseline down on a truncated but valid response.
            if len(rows) < 1000 or delta['removed_codes'] or regressions:
                receipt['candidate_changes'] = delta
                receipt['regressed_codes'] = regressions
                raise ValueError('listing_coverage_regression')
            receipt.update(row_count=len(rows), changes=delta,
                           missing_amount_count=sum(r['issue_shares_yi'] is None for r in rows),
                           missing_inception_count=sum(r['inception_date'] is None for r in rows),
                           source_latest_inception=max((r['inception_date'] for r in rows
                                                        if r['inception_date']), default=None),
                           raw_sha256=sha(raw), rows=rows)
            out = io.StringIO(newline='')
            writer = csv.DictWriter(out, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
            (run / 'funds.csv').write_text(out.getvalue(), encoding='utf-8-sig')
            receipt['collection_status'] = 'success'
        except Exception as exc:
            receipt['collection_status'] = 'source_failed'
            receipt['error'] = f'{type(exc).__name__}: {exc}'[:400]
            receipt['fallback_preserved'] = (root / 'latest_success.json').exists()
        dump(run / 'snapshot.json', receipt)
        success = receipt['collection_status'] == 'success'
        summary = (f"# 公募新基金自动采集\n\n采集时间：{now.isoformat()}\n\n"
                   f"采集状态：{receipt['collection_status']}；市场覆盖：partial。\n\n"
                   f"来源：[天天基金新成立基金]({URL})，isbuy=0。\n\n")
        if success:
            delta = receipt['changes']
            summary += (f"当前接口记录 {receipt['row_count']} 条（份额代码口径）；募集份额缺失 "
                        f"{receipt['missing_amount_count']} 条；最新成立日 {receipt['source_latest_inception']}。\n\n"
                        f"建立基线：{delta['baseline_created']}；新增 {len(delta['added_codes'])} 条；"
                        f"字段修订 {len(delta['changed_codes'])} 条。首次基线不视为今日新增。\n\n")
        else:
            summary += f"失败原因：{receipt['error']}。保留已有成功快照。\n\n"
        summary += ('募集份额单位为亿份，来源经过四舍五入，不能改称净认购金额。'
                    'A/C 与主基金关系未核实，不进行全市场求和。'
                    '成立日期不是公告日期；抓取时间不能证明网站没有漏报或延迟。'
                    '基金成立公告与银河统计另存 evidence，当前未自动抽取或核对其数值。\n')
        (run / 'report.md').write_text(summary, encoding='utf-8')
        if success:
            pointer = dict(path=str((run / 'snapshot.json').relative_to(root)),
                           sha256=sha((run / 'snapshot.json').read_bytes()))
            temp = root / '.latest_success.tmp'
            dump(temp, pointer)
            temp.replace(root / 'latest_success.json')
        latest = root / '.latest_attempt.tmp'
        dump(latest, dict(path=str((run / 'snapshot.json').relative_to(root)),
                          collection_status=receipt['collection_status']))
        latest.replace(root / 'latest_attempt.json')
        return {k: v for k, v in receipt.items() if k != 'rows'}


def archive_evidence(url, title, input_by, root=ROOT, downloader=fetch):
    """Archive a discovered document, not an unverified numerical observation."""
    parsed = urlparse(url)
    host = parsed.hostname or ''
    if (parsed.scheme != 'https' or parsed.username or parsed.password or
            parsed.port not in (None, 443) or
            not any(host == d or host.endswith('.' + d) for d in EVIDENCE_DOMAINS)):
        raise ValueError('unsupported_evidence_url')
    if not input_by.strip() or not title.strip():
        raise ValueError('input_by_and_title_required')
    raw = downloader(url)
    suffix = '.pdf' if raw.startswith(b'%PDF') else '.html'
    if suffix == '.html' and b'<html' not in raw[:2000].lower() and b'<!doctype html' not in raw[:2000].lower():
        raise ValueError('unsupported_document_format')
    key = sha(raw)
    with locked(root):
        folder = root / 'evidence' / key
        folder.mkdir(parents=True, exist_ok=True)
        source = folder / ('source' + suffix)
        storage_repaired = source.exists() and sha(source.read_bytes()) != key
        if not source.exists() or storage_repaired:
            temporary = folder / '.source.tmp'
            temporary.write_bytes(raw)
            temporary.replace(source)
        # Each discovery has its own provenance receipt even for identical document bytes.
        receipt = dict(url=url, title=title, fetched_at=datetime.now(CST).isoformat(),
                       input_by=input_by, sha256=key, bytes=len(raw),
                       verification_status='downloaded_unverified',
                       storage_repaired=storage_repaired,
                       origin='syndicated' if host == 'finance.sina.com.cn' else 'publisher_host',
                       file=str(folder / ('source' + suffix)))
        dump(folder / (uuid.uuid4().hex + '.json'), receipt)
        return receipt
