from datetime import datetime, timedelta
import json
from pathlib import Path

import pytest
import requests

from services.board_break_intraday import data, push_report, store


def report(count=2, stage='tail'):
    day = '2026-11-27'
    slot = '14:50' if stage == 'tail' else '09:40'
    candidates = [dict(code=f'{600000+i}.SH', name=f'候选{i}') for i in range(count)]
    rows = [dict(**r, rank=i+1, wins=count-i-1, losses=i,
                 reason=f"共{count-i-1}胜{i}负。对手交手中按行业与承接裁决")
            for i, r in enumerate(candidates)]
    verdicts = [dict(code=r['code'], assessment='不纳入', reason='缺少前排证据') for r in candidates]
    sector = dict(captured_at=day + ('T14:46:36+08:00' if stage == 'tail' else 'T09:38:12+08:00'))
    return dict(stage=stage, date=day, cutoff=f'{day}T{slot}:00+08:00', mode='live', status='complete',
                candidates=candidates, candidate_count=count, candidate_coverage=True, selected_codes=[],
                pk=dict(rows=rows, evidence=dict(sector=sector), status='complete' if count else 'not_needed'),
                evaluation=(dict(status='complete', response=dict(environment='谨慎', candidates=verdicts))
                            if count else dict(status='not_needed')))


class Pusher:
    def __init__(self, fail_on=None):
        self.calls = []
        self.fail_on = fail_on

    def initialize(self):
        return True

    def send_markdown(self, title, body):
        self.calls.append((title, body))
        ok = len(self.calls) != self.fail_on
        self.platform = dict(http_status=200, errcode=0 if ok else 310000)
        return ok


def deliver(tmp_path, r, pusher):
    manifest = store.save(tmp_path, r, '已核验报告')
    return store.deliver(tmp_path, manifest, 'launchd', pusher_factory=lambda: pusher,
                         now=datetime.fromisoformat(r['cutoff']))


def test_no_formal_observations_still_send_all_ranks_and_reasons(tmp_path):
    r, pusher = report(), Pusher()
    r['pk']['rows'][1]['rank'] = 1
    receipt = deliver(tmp_path, r, pusher)
    assert receipt['status'] == 'sent' and receipt['pages_sent'] == 1
    body = pusher.calls[0][1]
    for row in r['pk']['rows']:
        assert f"并列第1名　{row['name']}（{row['code']}）" in body
        assert row['reason'] in body
    assert '环境评估「谨慎」 · 数值候选 2 只 · 正式观察 0 只' in body
    assert '14:46:36' in body and '观察｜不纳入。缺少前排证据' in body


def test_morning_distinguishes_intersection_from_current_verdict():
    r = report(2, 'open-review')
    for verdict in r['evaluation']['response']['candidates']:
        verdict.update(assessment='观察', reason='手写前排依据成立')
    r['selected_codes'] = [r['candidates'][0]['code']]
    body, = push_report.messages(r)
    assert '09:40 开盘十分钟复核' in body and '09:38:12' in body
    assert '正式观察 1 只' in body and '观察｜纳入正式观察。' in body
    assert '前一交易日未列入正式观察' in body


def test_structured_match_reasons_are_condensed_in_rank_order():
    r = report(3, 'open-review')
    a, b, c = [row['code'] for row in r['candidates']]
    r['evaluation']['response']['candidates'][0]['reason'] = 'handwritten.raw缺少前排依据；分时尚未修复。'
    r['pk']['evidence']['sector']['by_code'] = {a: dict(industry='渔业')}
    r['pk']['matches'] = [
        dict(a=a, b=b, state='valid', winner=a, decision='sector_dominance'),
        dict(a=a, b=c, state='valid', winner=a, decision='corroborated'),
        dict(a=b, b=c, state='valid', winner=b, decision='trend_precedence'),
    ]
    body, = push_report.messages(r)
    assert body.index('正式观察 0 只') < body.index('申万二级行业快照 09:38:12') < body.index('第1名')
    assert '第1名　候选0（600000.SH） · 2 胜 0 负' in body
    assert 'PK｜胜候选1（渔业中位涨幅与上涨占比均领先）' in body
    assert 'PK｜胜候选2（承接与走势分歧，按截止走势判胜），负于候选0（渔业中位涨幅与上涨占比均领先）' in body
    assert 'PK｜负于候选1（承接与走势分歧，按截止走势判胜）' in body
    assert all(row['reason'] not in body for row in r['pk']['rows'])
    assert body.count('观察｜不纳入。') == 3
    assert '手写复盘原文缺少前排依据。分时尚未修复。' in body


def test_empty_coverage_sends_one_brief_and_deduplicates(tmp_path):
    r, pusher = report(0), Pusher()
    assert deliver(tmp_path, r, pusher)['status'] == 'sent'
    assert '数值候选 0 只' in pusher.calls[0][1]
    assert deliver(tmp_path, r, pusher)['status'] == 'already_attempted' and len(pusher.calls) == 1


@pytest.mark.parametrize('defect', ['coverage', 'count', 'incomplete', 'missing_row', 'no_verdict'])
def test_unverified_standings_never_send(tmp_path, defect):
    r, pusher = report(0 if defect == 'coverage' else 2), Pusher()
    if defect == 'coverage':
        r['candidate_coverage'] = False
    elif defect == 'count':
        r['candidate_count'] = None
    elif defect == 'incomplete':
        r['pk']['status'] = 'incomplete'
    elif defect == 'missing_row':
        r['pk']['rows'].pop()
    else:
        r['evaluation']['response']['candidates'].pop()
    with pytest.raises(data.EvidenceError):
        deliver(tmp_path, r, pusher)
    assert not pusher.calls


@pytest.mark.parametrize('fail_on', [None, 2])
def test_pagination_and_slot_receipt(tmp_path, fail_on):
    r, pusher = report(35), Pusher(fail_on)
    for row in r['pk']['rows']:
        row['reason'] += '。行业未能区分，承接与走势同向' * 24
    receipt = deliver(tmp_path, r, pusher)
    assert receipt['pages_total'] > 2
    assert receipt['status'] == ('failed' if fail_on else 'sent')
    assert receipt['pages_sent'] == (1 if fail_on else receipt['pages_total'])
    assert len(receipt['pages']) == len(pusher.calls)
    bodies = [body for _, body in pusher.calls]
    assert all(len(body.encode()) <= push_report.MAX_BODY_BYTES for body in bodies)
    if not fail_on:
        for row in r['pk']['rows']:
            assert sum(f"（{row['code']}）" in body and row['reason'] in body for body in bodies) == 1
    assert deliver(tmp_path, r, pusher)['status'] == 'already_attempted'
    assert len(pusher.calls) == len(bodies)


@pytest.mark.parametrize('http,body,status', [
    (200, {'errcode': 0}, 'sent'), (200, {'errcode': 310000}, 'failed'),
    (403, {'errcode': 310000}, 'failed'), (503, {'errcode': 0}, 'unknown'),
    (200, {'errcode': False}, 'unknown'), (200, {'errcode': '0'}, 'unknown'),
    (200, {}, 'unknown'), (200, [], 'unknown'), (200, ValueError(), 'unknown'),
    (None, requests.ReadTimeout(), 'unknown'), (None, requests.ConnectTimeout(), 'unknown'),
])
def test_http_acknowledgement_evidence(tmp_path, monkeypatch, http, body, status):
    r = report()
    monkeypatch.setenv('DINGTALK_WEBHOOK_TOKEN', 'test-only')
    monkeypatch.setenv('DINGTALK_WEBHOOK_SECRET', 'test-only')
    seen = []

    def post(session, url, *, data, headers, **kwargs):
        seen.append(json.loads(data))
        if http is None:
            raise body
        class Response:
            status_code = http

            def json(self):
                if isinstance(body, Exception):
                    raise body
                return body
        return Response()

    monkeypatch.setattr(requests.Session, 'post', post)
    manifest = store.save(tmp_path, r, '已核验报告')
    clock = datetime.fromisoformat(r['cutoff'])
    result = store.deliver(tmp_path, manifest, 'launchd', now=clock)
    assert len(seen) == 1 and r['candidates'][0]['code'] in seen[0]['markdown']['text']
    assert result['status'] == status
    assert result['pages_attempted'] == 1 and result['pages_sent'] == int(status == 'sent')
    second = store.deliver(tmp_path, manifest, 'launchd', now=clock)
    assert len(seen) == 1
    assert second == dict(status='already_attempted', receipt=result['receipt'])
    assert json.loads(Path(second['receipt']).read_text())['status'] == status


@pytest.mark.parametrize('pages_before_timeout', [0, 1])
def test_check_window_before_first_and_each_subsequent_page(tmp_path, monkeypatch, pages_before_timeout):
    r, pusher = report(35), Pusher()
    for row in r['pk']['rows']:
        row['reason'] += '行业数据相近，承接与走势同向。' * 24
    cutoff = datetime.fromisoformat(r['cutoff'])
    ticks = iter([cutoff] * (1 + pages_before_timeout) + [cutoff + timedelta(seconds=601)])
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return next(ticks)
    manifest = store.save(tmp_path, r, '已核验报告')
    monkeypatch.setattr(store, 'datetime', Clock)
    receipt = store.deliver(tmp_path, manifest, 'launchd', pusher_factory=lambda: pusher)
    assert len(pusher.calls) == receipt['pages_sent'] == receipt['pages_attempted'] == pages_before_timeout
    assert receipt['status'] == 'failed' and receipt['pages'][-1]['status'] == 'not_sent'
    assert receipt['pages_unattempted'] == receipt['pages_total'] - pages_before_timeout


def test_interrupted_delivery_keeps_its_slot_marker(tmp_path):
    r = report()
    class Interrupted(Pusher):
        def send_markdown(self, title, body):
            raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        deliver(tmp_path, r, Interrupted())
    pusher = Pusher()
    retry = deliver(tmp_path, r, pusher)
    assert retry['status'] == 'already_attempted' and not pusher.calls
    assert json.loads(Path(retry['receipt']).read_text())['status'] == 'attempting'
