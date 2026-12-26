from datetime import datetime, timedelta
import json
from pathlib import Path

import pytest
import requests

from services.board_break_intraday import data, final_copy, push_report, status_report, store
from services.board_break_intraday.final_copy import generate as generate_copy


@pytest.fixture(autouse=True)
def no_live_copy_generation(monkeypatch):
    monkeypatch.setattr(final_copy, 'generate', lambda *args, **kwargs: (None, None))


def report(count=2, stage='tail'):
    day = '2026-11-27'
    slot = {'tail': '14:50', 'open-review-5m': '09:35', 'open-review': '09:40'}[stage]
    candidates = [dict(code=f'{600000+i}.SH', name=f'候选{i}') for i in range(count)]
    rows = [dict(**r, rank=i+1, wins=count-i-1, losses=i,
                 reason=f"共{count-i-1}胜{i}负。对手交手中按行业与承接裁决")
            for i, r in enumerate(candidates)]
    verdicts = [dict(code=r['code'], assessment='不纳入', reason='缺少前排证据') for r in candidates]
    sector_time = {'tail': '14:46:36', 'open-review-5m': '09:32:12', 'open-review': '09:38:12'}[stage]
    sector = dict(captured_at=f'{day}T{sector_time}+08:00')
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


def test_first_screen_shows_rank_movement_revision_and_specific_empty_reason():
    r = report(stage='open-review')
    r['context'] = dict(handwritten=dict(raw='只记录指数', date='2026-11-26'))
    r['parent'] = dict(selected_codes=[r['candidates'][0]['code']])
    r['opening_comparison'] = dict(status='complete', ranks=[
        dict(name='候选0', before=2, after=1), dict(name='候选1', before=1, after=2)],
        compared=10, gaps=[], changes=[dict(name='候选0', time='2026-11-27 09:35:00', fields={'vol': [1, 2]})])
    msg, = push_report.messages(r)
    first = msg.split('**第1名')[0]
    assert '候选0 2→1' in first and '候选1 1→2' in first
    assert '重叠 10 根，1 根有变化' in first and '候选0 09:35 量' in first
    assert '手写复盘未点名这 2 只' in first and '尾盘仅观察候选0' in first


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


def test_opening_windows_send_independently_and_each_only_once(tmp_path):
    pusher = Pusher()
    for stage, title in [('open-review-5m', '09:35 开盘五分钟复核'), ('open-review', '09:40 开盘十分钟复核')]:
        r = report(stage=stage)
        receipt = deliver(tmp_path, r, pusher)
        assert receipt['status'] == 'sent' and receipt['pages_sent'] == 1
        assert Path(receipt['receipt']).name == f"{r['date']}-{stage}-result.json"
        assert title in pusher.calls[-1][0]
        assert deliver(tmp_path, r, pusher)['status'] == 'already_attempted'
    assert len(pusher.calls) == 2


@pytest.mark.parametrize('stage', ['open-review-5m', 'open-review', 'tail'])
def test_delivery_uses_final_copy_once_and_keeps_rank_and_data_gaps(tmp_path, monkeypatch, stage):
    r, pusher = report(stage=stage), Pusher()
    source = r['pk']['rows'][0]
    gap = '11:30 分钟成交均价与高低价不符'
    r['pk']['evidence']['candidates'] = [dict(code=source['code'], name=source['name'],
                                              support_evidence=dict(gap=gap))]
    calls = []

    prose = draft(r)

    def run(prompt, **kwargs):
        facts = json.loads(prompt.split('\n\n', 1)[1])
        calls.append(facts['时点'])
        assert all(row['reason'] in facts['PK名次'][i]['排名依据'] for i, row in enumerate(r['pk']['rows']))
        assert gap in facts['数据缺口'][0]
        return prose

    monkeypatch.setattr(final_copy, 'generate', generate_copy)
    monkeypatch.setattr(final_copy.astra_api, 'generate', run)
    sent = deliver(tmp_path, r, pusher)
    assert sent['final_copy']['status'] == 'complete' and sent['final_copy']['used'] is True
    assert pusher.calls[0][1] == prose
    (tmp_path / 'delivery' / f"{r['date']}-{stage}.json").unlink()
    assert deliver(tmp_path, r, pusher)['status'] == 'already_attempted'
    assert calls == [r['cutoff'][11:16]] and len(pusher.calls) == 1


@pytest.mark.parametrize('elapsed', [timedelta(seconds=601), timedelta(days=1)])
def test_five_minute_generated_copy_is_discarded_after_rank_window(tmp_path, monkeypatch, elapsed):
    r, pusher = report(stage='open-review-5m'), Pusher()
    manifest = store.save(tmp_path, r, '已核验报告')
    cutoff = datetime.fromisoformat(r['cutoff'])
    stamp = cutoff

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return stamp

    def generate(result, remaining, delayed):
        nonlocal stamp
        stamp = cutoff + elapsed
        return ['不应发送的实时摘要'], dict(provider='antigravity', status='complete')

    monkeypatch.setattr(final_copy, 'generate', generate)
    monkeypatch.setattr(store, 'datetime', Clock)
    sent = store.deliver(tmp_path, manifest, 'USER', lambda: pusher)
    assert sent['final_copy']['used'] is False
    if elapsed.days:
        assert sent['status'] == 'failed' and sent['pages_attempted'] == 0 and not pusher.calls
    else:
        assert sent['status'] == 'sent' and sent['message_kind'] == 'status'
        assert '延迟通知' in pusher.calls[0][1] and '第1名' not in pusher.calls[0][1]
        assert '不应发送的实时摘要' not in pusher.calls[0][1]


def draft(result, alternative=False):
    stage = result['stage']
    stamp = {'open-review-5m': '09:32:12', 'open-review': '09:38:12', 'tail': '14:46:36'}[stage]
    gap = '候选0（600000.SH）11:30 分钟成交均价与高低价不符，量价承接未计算。'
    supplementary = '\n'.join(final_copy._facts(result, False)['补充事实']) + '\n'
    verdict = '对手交手中按行业与承接裁决，不纳入。'
    if alternative:
        return (
            f'环境谨慎。行业采样快照 {stamp}。\n'
            '正式观察0只，2只数值候选。\n\n'
            + supplementary
            + f'2. 候选1（600001.SH）0胜1负。{verdict}\n1. 候选0（600000.SH）1胜0负。{verdict}\n\n' + gap
        )
    return (
        f'本轮环境谨慎，数值候选 2 只，未纳入正式观察。行业快照 {stamp}。\n\n'
        + supplementary + f'第1名 **候选0（600000.SH）**：1胜0负。{verdict}\n'
        + f'第2名 **候选1（600001.SH）**：0胜1负。{verdict}\n\n' + gap
    )


@pytest.mark.parametrize('stage', ['open-review-5m', 'open-review', 'tail'])
@pytest.mark.parametrize('defect', [
    None, 'count', 'negated_count', 'swap', 'code', 'tie', 'score', 'gap', 'minute',
    'extra_number', 'extra_chinese_number', 'recommendation', 'missing_basis', 'flipped_observation',
])
def test_final_copy_uses_scan_facts_and_checks_written_body(monkeypatch, stage, defect):
    r = report(stage=stage)
    r['context'] = dict(handwritten=dict(raw='仅留本机的手写原文', date='2026-11-26'))
    r['pk']['total'] = 1
    r['pk']['evidence']['candidates'] = [dict(**r['candidates'][0], support_evidence=dict(
        gap='11:30 分钟成交均价与高低价不符'))]
    monkeypatch.setenv('TUSHARE_TOKEN', 'local-test-secret')
    monkeypatch.setenv('LLM_PROVIDER', 'openai')
    monkeypatch.setenv('ANTIGRAVITY_MODEL', 'gemini-4-neon-low')
    text = draft(r)
    revisions = {
        'count': ('数值候选 2 只', '数值候选 0 只'),
        'negated_count': ('数值候选 2 只', '并非是数值候选 2 只'),
        'swap': ('第1名 **候选0', '第2名 **候选0'),
        'code': ('600000.SH）**：1胜', '600001.SH）**：1胜'),
        'tie': ('第1名 **候选0', '并列第1名 **候选0'),
        'score': ('1胜0负', '0胜1负'),
        'gap': ('量价承接未计算。', '无缺口。'),
        'minute': ('11:30', '11:31'),
        'extra_number': ('本轮环境谨慎', '本轮环境谨慎，涨幅2%'),
        'extra_chinese_number': ('本轮环境谨慎', '本轮环境谨慎，胜率百分之九十'),
        'recommendation': ('本轮环境谨慎', '本轮环境谨慎，建议买入'),
        'missing_basis': ('对手交手中按行业与承接裁决，', ''),
        'flipped_observation': ('与承接裁决，不纳入', '与承接裁决，已纳入正式观察'),
    }
    if defect:
        text = text.replace(*revisions[defect])

    def run(prompt, *, timeout, **kwargs):
        prompt, payload = prompt.split('\n\n', 1)
        assert '本机的手写原文' not in payload
        assert '{{' not in prompt and '原样' not in prompt and '每行' not in prompt
        facts = json.loads(payload)
        assert facts['汇总']['数值候选'] == 2 and facts['PK名次'][0]['代码'] == '600000.SH'
        assert '11:30' in facts['数据缺口'][0]
        assert timeout <= 9
        return text

    monkeypatch.setattr(final_copy.astra_api, 'generate', run)
    generated, audit = generate_copy(r, 12)
    assert audit['provider'] == 'openai'
    assert audit['model'] == 'gpt-6.3-astra'
    assert audit['reasoning_effort'] == 'high'
    if defect is None:
        assert audit['status'] == 'complete'
        assert generated == [text]
        assert audit['body_sha256'] == data.digest(generated)
    else:
        assert generated is None and audit['reason'] == 'invalid_response'


def test_accepts_another_layout_with_the_same_facts(monkeypatch):
    r = report(stage='open-review')
    r['pk']['evidence']['candidates'] = [dict(**r['candidates'][0], support_evidence=dict(
        gap='11:30 分钟成交均价与高低价不符'))]
    prose = draft(r, alternative=True)
    monkeypatch.setattr(final_copy.astra_api, 'generate',
                        lambda *args, **kwargs: prose)
    assert generate_copy(r, 30)[0] == [prose]


@pytest.mark.parametrize('defect', [None, 'missing_change', 'late_change', 'missing_empty_reason'])
def test_0940_requires_comparison_and_empty_reason_before_ranks(monkeypatch, defect):
    r = report(stage='open-review')
    r['opening_comparison'] = dict(status='complete', ranks=[
        dict(name='候选0', before=2, after=1), dict(name='候选1', before=1, after=2)],
        compared=10, changes=[], gaps=[])
    r['pk']['evidence']['candidates'] = [dict(**r['candidates'][0], support_evidence=dict(
        gap='11:30 分钟成交均价与高低价不符'))]
    change, _, reason = final_copy._facts(r, False)['补充事实']
    body = draft(r)
    if defect in ('missing_change', 'late_change'):
        body = body.replace(change + '\n', '')
        if defect == 'late_change':
            body += '\n' + change
    elif defect == 'missing_empty_reason':
        body = body.replace(reason + '\n', '')
    monkeypatch.setattr(final_copy.astra_api, 'generate', lambda *a, **kw: body)
    pages, audit = generate_copy(r, 30)
    assert (pages == [body]) if defect is None else (pages is None and audit['reason'] == 'invalid_response')


def test_private_observation_reason_stays_out_of_model_copy_and_fallback():
    r = report(stage='open-review')
    private = '只保留本机的手写复盘原句'
    r['context'] = dict(handwritten=dict(raw=f'候选0 {private}', date='2026-11-26'))
    r['evaluation']['response']['candidates'][0]['reason'] = private
    assert private not in str(final_copy._facts(r, False))
    assert all(private not in page for page in push_report.messages(r))
    r.update(status='partial', gaps=['其他证据未核验'])
    assert all(private not in page for page in status_report.messages(r, delayed=False))


@pytest.mark.parametrize('defect', [None, 'orphan_score', 'swapped_gap_times'])
def test_tied_ranks_and_stock_specific_gaps(monkeypatch, defect):
    r = report(stage='tail')
    for row in r['pk']['rows']:
        row.update(rank=1, wins=1, losses=1)
    r['pk']['evidence']['candidates'] = [
        dict(stock, support_evidence={'gap': f'{minute} 分钟成交均价与高低价不符'})
        for stock, minute in zip(r['candidates'], ('11:30', '14:05'))
    ]
    prose = (
        '环境评估谨慎；行业快照14:46:36。候选2只，正式观察0只。\n'
        '并列第1（1胜1负）\n- 候选0（600000.SH） 对手交手中按行业与承接裁决，不纳入。\n'
        '- 候选1（600001.SH） 对手交手中按行业与承接裁决，不纳入。\n'
        '候选0（600000.SH）11:30 量价承接未计算，分钟成交均价与高低价不符；'
        '候选1（600001.SH）14:05 量价承接未计算，分钟成交均价与高低价不符'
    )
    if defect == 'orphan_score':
        prose = '并列第1（9胜9负）\n' + prose
    elif defect == 'swapped_gap_times':
        prose = prose.replace('候选0（600000.SH）11:30', '候选0（600000.SH）14:05')
        prose = prose.replace('候选1（600001.SH）14:05', '候选1（600001.SH）11:30')
    monkeypatch.setattr(final_copy.astra_api, 'generate',
                        lambda *args, **kwargs: prose)
    assert generate_copy(r, 30)[0] == (None if defect else [prose])


def test_unknown_and_delayed_batches_cannot_gain_ranks(monkeypatch):
    r = report(1, 'open-review')
    summary = '延迟通知。数值候选1只，正式观察0只。\n第1名 候选0（600000.SH）。'
    unknown = '候选总数未计算，正式观察名单未确认。\n原尾盘批次失败或候选覆盖不完整。'

    def run(prompt, **kwargs):
        facts = json.loads(prompt.split('\n\n', 1)[1])
        assert not facts['PK名次']
        text = summary if facts['延迟'] else unknown + '\n第1名 候选0（600000.SH）。'
        return text

    monkeypatch.setattr(final_copy.astra_api, 'generate', run)
    assert generate_copy(r, 30, delayed=True)[1]['reason'] == 'invalid_response'
    r.update(status='source_failed', candidate_coverage=False, candidate_count=None, candidates=[],
             gaps=['原尾盘批次失败或候选覆盖不完整'])
    assert generate_copy(r, 30)[1]['reason'] == 'invalid_response'


def test_deeply_nested_model_response_falls_back(monkeypatch):
    response = '[' * 1100 + ']' * 1100
    monkeypatch.setattr(final_copy.astra_api, 'generate',
                        lambda *args, **kwargs: response)
    generated, audit = generate_copy(report(0), 30)
    assert generated is None and audit['reason'] == 'invalid_response'


def test_notice_discloses_only_each_specific_missing_metric():
    payload = report()
    candidate = payload['candidates'][0]
    payload['pk']['evidence']['candidates'] = [dict(
        **candidate, support_evidence={'direction_gap': '首笔前无成交收价'},
        trend_evidence={'high_gap': '窗口内出现零量额冲突'})]
    body, = push_report.messages(payload)
    assert '上涨分钟成交额占比未计算' in body
    assert '窗口距高点幅度未计算' in body
    assert '量价承接未计算' not in body and '窗口走势未计算' not in body


def test_missing_parent_keeps_original_stock_and_missing_minute(tmp_path):
    r, pusher = report(0, 'open-review'), Pusher()
    r.update(status='source_failed', candidate_coverage=False, candidate_count=None,
             gaps=['原尾盘批次失败或候选覆盖不完整'],
             parent_validation=dict(unverified=[dict(code='001255.SZ', name='博菲电气', source_attempts=[
                 dict(source='tdx:1min', reason='分钟覆盖229/230，首缺2026-11-26 11:30:00')])]))
    sent = deliver(tmp_path, r, pusher)
    body = pusher.calls[0][1]
    assert sent['message_kind'] == 'status'
    assert '原尾盘批次失败或候选覆盖不完整' in body
    assert '前一交易日尾盘待核　博菲电气（001255.SZ）' in body
    assert '229/230，首缺 11:30' in body and '0 只' not in body


@pytest.mark.parametrize('status,elapsed', [('source_failed', 0), ('complete', 601), ('complete', 0)])
def test_status_and_empty_notice_preserve_verified_text_on_generation_failure(tmp_path, monkeypatch, status, elapsed):
    r, pusher = report(0, 'open-review'), Pusher()
    if status == 'source_failed':
        r.update(status=status, candidate_count=None, candidate_coverage=False,
                 gaps=['原尾盘批次失败或候选覆盖不完整'])
    manifest = store.save(tmp_path, r, '已核验报告')
    now = datetime.fromisoformat(r['cutoff']) + timedelta(seconds=elapsed)
    captured = []

    def generate(result, remaining, delayed):
        captured.extend(push_report.messages(result) if result['status'] == 'complete' and not delayed
                        else status_report.messages(result, delayed=delayed))
        return None, dict(provider='antigravity', status='fallback', reason='timeout')

    monkeypatch.setattr(final_copy, 'generate', generate)
    receipt = store.deliver(tmp_path, manifest, 'USER', lambda: pusher, now=now)
    assert receipt['status'] == 'sent' and receipt['final_copy']['used'] is False
    assert [body for _, body in pusher.calls] == captured
    expected = '候选总数未计算' if status == 'source_failed' else '延迟通知' if elapsed else '数值候选 0 只'
    assert expected in captured[0]


@pytest.mark.parametrize('status', ['complete', 'partial'])
def test_five_minute_notice_shows_result_and_shared_pk_basis_once(tmp_path, status):
    r, pusher = report(stage='open-review-5m'), Pusher()
    r['status'] = status
    if status == 'partial':
        r['gaps'] = ['原尾盘批次未通过完整评估，今早不升级为正式符合']
    a, b = [row['code'] for row in r['candidates']]
    r['pk']['matches'] = [dict(a=a, b=b, state='valid', winner=a, decision='sector_dominance')]
    r['pk']['evidence']['sector']['by_code'] = {a: dict(industry='化学原料')}
    r['evaluation']['response']['environment'] = '不适合'
    for row, verdict in zip(r['pk']['rows'], r['evaluation']['response']['candidates']):
        row['reason'] = '行业快照及全部逐场数值。' * 40
        verdict['reason'] = '环境否决。' + '逐条解释筹码、手写复盘与分时路径。' * 40

    receipt = deliver(tmp_path, r, pusher)
    assert receipt['message_kind'] == ('report' if status == 'complete' else 'status')
    body = pusher.calls[0][1]
    assert body.index('数值候选 2 只') < body.index('第1名')
    assert '09:32:12' in body and body.count('化学原料中位涨幅与上涨占比均领先') == 1
    assert '第1名　候选0（600000.SH）** · 1 胜 0 负 · 不纳入' in body
    assert '第2名　候选1（600001.SH）** · 0 胜 1 负 · 不纳入' in body
    assert '全部逐场数值' not in body and '逐条解释筹码' not in body
    if status == 'partial':
        assert '正式观察名单未确认' in body and '正式观察 0 只' not in body
        assert body.index('候选已核验') < body.index('缺口｜上一交易日尾盘评估证据不全') < body.index('第1名')
    else:
        assert body.index('正式观察 0 只') < body.index('第1名')


def test_mismatched_opening_cutoff_cannot_send_or_claim_slot(tmp_path):
    r = report(stage='open-review-5m')
    r['cutoff'] = r['cutoff'].replace('09:35', '09:40')
    pusher = Pusher()
    with pytest.raises(data.EvidenceError):
        deliver(tmp_path, r, pusher)
    assert not pusher.calls and not (tmp_path / 'delivery').exists()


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
    ticks = iter([cutoff] * (2 + pages_before_timeout))
    expired = cutoff + timedelta(seconds=601)
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return next(ticks, expired)
    manifest = store.save(tmp_path, r, '已核验报告')
    monkeypatch.setattr(store, 'datetime', Clock)
    receipt = store.deliver(tmp_path, manifest, 'launchd', pusher_factory=lambda: pusher)
    if pages_before_timeout == 0:
        assert receipt['message_kind'] == 'status' and receipt['status'] == 'sent'
        assert len(pusher.calls) == 1 and '延迟通知' in pusher.calls[0][1] and '第1名' not in pusher.calls[0][1]
        intent = json.loads((tmp_path / 'delivery' / f"{r['date']}-tail.json").read_text())
        assert intent['message_kind'] == 'status' and intent['pages_total'] == 1
        return
    assert len(pusher.calls) == receipt['pages_sent'] == receipt['pages_attempted'] == pages_before_timeout
    assert receipt['status'] == 'failed' and receipt['pages'][-1]['status'] == 'not_sent'
    assert receipt['pages_unattempted'] == receipt['pages_total'] - pages_before_timeout


@pytest.mark.parametrize('elapsed', [timedelta(seconds=601), timedelta(days=1)])
def test_recheck_clock_after_saving_delivery_intent(tmp_path, monkeypatch, elapsed):
    r, pusher = report(stage='open-review-5m'), Pusher()
    cutoff = datetime.fromisoformat(r['cutoff'])
    manifest = store.save(tmp_path, r, '已核验报告')
    current = cutoff
    fsync = store.os.fsync

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return current

    def flush(fd):
        nonlocal current
        fsync(fd)
        current = cutoff + elapsed

    monkeypatch.setattr(store, 'datetime', Clock)
    monkeypatch.setattr(store.os, 'fsync', flush)
    receipt = store.deliver(tmp_path, manifest, 'launchd', pusher_factory=lambda: pusher)
    if elapsed.days:
        assert not pusher.calls and receipt['pages_attempted'] == 0
        assert receipt['status'] == 'failed'
    else:
        assert receipt['status'] == 'sent' and receipt['message_kind'] == 'status'
        assert len(pusher.calls) == 1 and '延迟通知' in pusher.calls[0][1] and '第1名' not in pusher.calls[0][1]
        intent = json.loads((tmp_path / 'delivery' / f"{r['date']}-open-review-5m.json").read_text())
        assert intent['message_kind'] == 'status' and intent['pages_total'] == receipt['pages_total']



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


def test_partial_minutes_show_known_candidates_and_source_coverage(tmp_path):
    r, pusher = report(104), Pusher()
    r.update(status='partial', candidate_coverage=False, candidate_count=None,
             excluded=[{'name': '排除对象'}] * 21,
             gaps=['1只原始对象证据未完成，候选总数未计算', 'LLM未完成有效结构化评估'],
             unverified=[dict(code='002197.SZ', name='证通电子', source_attempts=[
                 dict(source='sina:1min', reason='分钟覆盖224/230'),
                 dict(source='tdx:1min', reason='窗口覆盖229/230，首缺2026-11-27 11:30:00')])])
    r['evaluation'] = dict(status='not_run', reason='候选覆盖不完整')
    # 即使有残留 PK 行，只要候选未核全也不能出名次。
    receipt = deliver(tmp_path, r, pusher)
    body = pusher.calls[0][1]
    assert receipt['status'] == 'sent' and receipt['report_status'] == 'partial' and receipt['pages_sent'] == 1
    assert all(value in body for value in ('候选总数未计算', '已通过数值初筛 104 只', '已核验排除 21 只', '待核 1 只',
               '证通电子（002197.SZ）', '224/230', '229/230', 'PK 排名未计算', '初筛名单和逐股凭据见本地报告'))
    assert all(value not in body for value in ('第1名', '已核验入围', '候选1（600001.SH）'))
    assert body.count('候选总数未计算') == 1
    assert '通达信分钟覆盖 229/230，首缺 11:30' in body
    assert deliver(tmp_path, report(), pusher)['status'] == 'already_attempted' and len(pusher.calls) == 1


def test_partial_with_verified_pk_preserves_ranks_and_industry_time(tmp_path):
    r, pusher = report(), Pusher()
    r.update(status='partial', gaps=['LLM未完成有效结构化评估'], evaluation=dict(status='failed', error='timeout'))
    deliver(tmp_path, r, pusher)
    body = pusher.calls[0][1]
    assert '14:46:36' in body and '正式观察名单未确认' in body
    assert '模型评估超时' in body
    assert all(f"第{row['rank']}名　{row['name']}" in body and row['reason'] in body for row in r['pk']['rows'])


@pytest.mark.parametrize('stage', ['open-review-5m', 'open-review', 'tail'])
def test_partial_ranked_status_explains_missing_sector_snapshot(tmp_path, stage):
    r, pusher = report(2, stage), Pusher()
    r.update(status='partial', gaps=['评估证据不全'])
    r['pk']['evidence']['sector'] = dict(status='unavailable', captured_at=None,
                                         reason='截止前同一交易时段无可用板块采样')
    deliver(tmp_path, r, pusher)
    body = pusher.calls[0][1]
    assert '行业快照未取得，截止前同一交易时段无可用板块采样' in body
    assert '第1名' in body and '第2名' in body



def test_opening_status_separates_verified_prices_from_unconfirmed_watchlist(tmp_path):
    r, pusher = report(2, 'open-review'), Pusher()
    a, b = [stock['code'] for stock in r['candidates']]
    r['candidates'][0]['pct_chg'] = -4.3269
    r['candidates'][1]['pct_chg'] = 3.6364
    r.update(status='partial', gaps=['原尾盘批次未通过完整评估，今早不升级为正式符合'],
             parent=dict(baseline_date='2026-11-25', gaps=['手写复盘未更新至严格前一开放日']))
    r['pk']['matches'] = [dict(a=a, b=b, state='valid', winner=a, decision='sector_dominance',
                               support=dict(direction=b), trend=dict(direction=b))]
    r['evaluation']['response']['environment'] = '不适合'
    receipt = deliver(tmp_path, r, pusher)
    body = pusher.calls[0][1]
    assert receipt['report_status'] == 'partial'
    assert 'PK 已完成' in body and '正式观察名单未确认' in body and '正式观察 0 只' not in body
    assert '2026-11-25 手写复盘' in body.split('第1名')[0]
    assert '较昨收 -4.33%' in body and '较昨收 +3.64%' in body
    assert body.count('行业中位涨幅与上涨占比均领先') == 1
    assert '候选1的分时承接和窗口走势占优' in body


@pytest.mark.parametrize('stage,status,gap,minutes', [
    ('tail', 'skipped', '不在正式采集窗口', 120),
    ('open-review-5m', 'source_failed', '原尾盘批次失败或候选覆盖不完整', 1),
    ('open-review', 'source_failed', '原尾盘批次失败或候选覆盖不完整', 1),
])
def test_no_batch_reports_status_and_no_false_zero(tmp_path, stage, status, gap, minutes):
    r, pusher = report(0, stage), Pusher()
    r.update(status=status, gaps=[gap], candidate_coverage=False, candidate_count=None)
    manifest = store.save(tmp_path, r, '状态回执')
    receipt = store.deliver(tmp_path, manifest, 'USER', lambda: pusher,
                            datetime.fromisoformat(r['cutoff']) + timedelta(minutes=minutes))
    body = pusher.calls[0][1]
    assert receipt['status'] == 'sent' and receipt['message_kind'] == 'status'
    assert gap in body and '候选总数未计算' in body and '0 只' not in body
    assert ('延迟通知' in body) == (minutes > 10)


def test_holiday_and_noncurrent_batches_do_not_post_or_consume_slot(tmp_path, monkeypatch):
    monkeypatch.setattr(final_copy, 'generate', lambda *args, **kwargs: pytest.fail('休市或历史批次不应调用生成'))
    r, pusher = report(0), Pusher()
    r.update(status='skipped', gaps=['目标日为已核验休市日'])
    assert deliver(tmp_path, r, pusher)['status'] == 'not_sent'
    manifest = store.save(tmp_path, r, '归档')
    with pytest.raises(data.EvidenceError):
        store.deliver(tmp_path, manifest, 'USER', lambda: pusher, datetime.fromisoformat(r['cutoff']) + timedelta(days=1))
    assert not pusher.calls and not (tmp_path / 'delivery').exists()


@pytest.mark.parametrize('status', ['skipped', 'source_failed'])
def test_early_run_cannot_consume_slot_even_if_delivery_crosses_cutoff(tmp_path, status):
    r, pusher = report(0), Pusher()
    cutoff = datetime.fromisoformat(r['cutoff'])
    r.update(status=status, started_at=(cutoff - timedelta(milliseconds=50)).isoformat())
    manifest = store.save(tmp_path, r, '提前启动')
    with pytest.raises(data.EvidenceError):
        store.deliver(tmp_path, manifest, 'USER', lambda: pusher, cutoff + timedelta(seconds=1))
    assert not pusher.calls and not (tmp_path / 'delivery').exists()


@pytest.mark.parametrize('defect', [None, 'omitted', 'swapped', 'number'])
def test_partial_industry_coverage_must_survive_astra_copy(monkeypatch, defect):
    from services.board_break_intraday import mobile_brief
    r = report()
    sector = r['pk']['evidence']['sector']
    sector.update(basis='测试', by_code={
        '600000.SH': dict(status='bounded', missing_count=3),
        '600001.SH': dict(status='unavailable', reason='行业归属缺失'),
    })
    r['pk']['evidence']['candidates'] = [dict(**r['candidates'][0], support_evidence=dict(
        gap='11:30 分钟成交均价与高低价不符'))]
    gaps = [line.removeprefix('缺口｜') for line in mobile_brief._industry(sector, r['pk']['rows'])
            if line.startswith('缺口｜')]
    assert len(gaps) == 2 and '最多缺3家' in gaps[0] and '行业归属缺失' in gaps[1]
    prose = draft(r) + '\n' + '\n'.join(gaps)
    if defect == 'omitted':
        prose = prose.replace(gaps[0], '')
    if defect == 'swapped':
        prose = prose.replace(gaps[1], gaps[1].replace('候选1（600001.SH）', '候选0（600000.SH）'))
    if defect == 'number':
        prose = prose.replace('最多缺3家', '最多缺2家')

    def generate(prompt, **kwargs):
        assert set(gaps) <= set(json.loads(prompt.split('\n\n', 1)[1])['数据缺口'])
        return prose

    monkeypatch.setattr(final_copy.astra_api, 'generate', generate)
    pages, audit = generate_copy(r, 30)
    if defect is None:
        assert pages == [prose]
    else:
        assert pages is None and audit['reason'] == 'invalid_response'


@pytest.mark.parametrize("stage", ["open-review-5m", "open-review", "tail"])
def test_launchd_verifies_saved_batch_and_every_page(tmp_path, stage, monkeypatch):
    from cli.board_break_intraday import verified_receipt

    r = dict(report(stage=stage), input_by="launchd")
    monkeypatch.setattr(push_report, "messages", lambda _: ["page one", "page two"])
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat(r["cutoff"]) + timedelta(minutes=1)

    monkeypatch.setattr("cli.board_break_intraday.datetime", Clock)
    manifest = store.save(tmp_path, r, "本期")
    account = Pusher()
    receipt = store.deliver(tmp_path, manifest, "launchd", lambda: account,
                            now=datetime.fromisoformat(r["cutoff"]))
    assert len(account.calls) == 2
    assert verified_receipt(tmp_path, manifest, stage, r["date"], receipt)
    assert not verified_receipt(tmp_path, manifest, stage, "2026-11-26", receipt)
    path = Path(receipt["receipt"])
    original = json.loads(path.read_text())
    pages = original["pages"]
    bad_page = dict(pages[1], platform={"http_status": 200, "errcode": False})
    for change in ({"pages_sent": 1}, {"pages": [pages[0], bad_page]}, {"pages": [pages[0], pages[0]]},
                   {"pages": [dict(pages[0], page=True), pages[1]]},
                   {"pages_attempted": 2.0}, {"pages_unattempted": False},
                   {"input_by": "USER"}, {"manifest_sha256": "bad"}, {"report_status": "source_failed"},
                   {"at": "2026-11-26T14:52:16+08:00"}):
        record = {**original, **change}
        path.write_bytes(store.encode(record))
        assert not verified_receipt(tmp_path, manifest, stage, r["date"], {**record, "receipt": str(path)})
    path.write_bytes(store.encode(original))
    (manifest.parent / "report.md").write_text("其他报告")
    assert not verified_receipt(tmp_path, manifest, stage, r["date"], receipt)


def test_scheduler_never_replaces_original_parent_batch(monkeypatch):
    from cli import board_break_intraday as cli
    from main import build_parser

    clock = datetime.fromisoformat("2026-11-27T09:40:11+08:00")

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock

    monkeypatch.setattr(cli, "datetime", Clock)
    monkeypatch.setenv("TRADE_SLOT_SERVICE", "com.alyx.tradesystem.board-break-intraday")
    monkeypatch.setenv("TRADE_SLOT_DAY", "2026-11-27")
    monkeypatch.setenv("TRADE_SLOT_KEY", "open-review")
    monkeypatch.setattr(cli, "get_readonly_connection", lambda: pytest.fail("must stop before data"))
    parser = build_parser()
    for extra in (["--batch", "old/manifest.json"], ["--date", "2026-11-27"]):
        opts = parser.parse_args(["board-break", "open-review", "--input-by", "launchd",
                                  "--json", "--push", *extra])
        with pytest.raises(SystemExit, match="定时入口"):
            cli.handle(opts)
