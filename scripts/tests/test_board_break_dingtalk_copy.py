import json

import pytest

from services.board_break_intraday import copy_check, dingtalk_copy, final_copy
from services.board_break_intraday.data import digest


FACTS = {
    '日期': '2026-12-10', '时点': '14:50', '阶段': '14:50 尾盘', '延迟': False,
    '状态': '采集与评估已完成',
    '汇总': {'数值候选': 3, '正式观察': 0, 'PK场次': 3},
    'PK状态': '已完成', '环境评估': '谨慎', '行业快照': '14:42:05',
    'PK名次': [
        dict(名称=name, 代码=code, 名次=1, 并列=True, 胜场=1, 负场=1, 观察='不纳入', 排名依据='分时承接更强')
        for name, code in [('甲股', '600000.SH'), ('乙股', '600001.SH'), ('丙股', '600002.SH')]
    ],
    '补充事实': [],
    '数据缺口': [
        '甲股（600000.SH） 量价承接未计算。11:21 分钟成交均价与高低价不符',
        '乙股（600001.SH） 量价承接未计算。14:05 分钟成交均价与高低价不符',
    ],
}
BODY = (
    '环境谨慎，3只数值候选，正式观察0只，PK 3场。行业快照14:42:05。\n\n'
    '- 并列第1 甲股（600000.SH） · 1胜1负。分时承接更强，不纳入。\n'
    '- 并列第1 乙股（600001.SH） · 1胜1负。分时承接更强，不纳入。\n'
    '- 并列第1 丙股（600002.SH） · 1胜1负。分时承接更强，不纳入。\n\n'
    + '\n'.join(FACTS['数据缺口'])
)


def test_astra_free_prose_checks_assessment_count_against_verified_rows():
    body = BODY.replace('正式观察0只', '正式观察0只，不纳入3只')
    def check(text, rows):
        return copy_check.check(dict(status='SUCCESS', response=text), dict(FACTS, PK名次=rows), 8000)

    rows = FACTS['PK名次']
    assert check(body, rows) == [body]
    with pytest.raises(ValueError):
        check(body.replace('不纳入3只', '不纳入2只'), rows)
    with pytest.raises(ValueError):
        check(body, [dict(rows[0], 观察='证据不足'), *rows[1:]])
    with pytest.raises(ValueError):
        check(body, [dict(rows[0], 观察='观察判断未核验'), *rows[1:]])


@pytest.mark.parametrize('draft', [
    BODY.replace('甲股（600000.SH）', '甲股（600000.SH）（非并列）', 1),
    BODY.replace('不纳入。', '纳入正式观察。', 1),
])
def test_rejects_conflicting_claim_after_stock_identity(draft):
    with pytest.raises(ValueError):
        copy_check.check(dict(status='SUCCESS', response=draft), FACTS, 18000)


def test_astra_detached_basis_must_belong_to_the_preceding_stock():
    rows = [dict(row, 排名依据=basis) for row, basis in zip(
        FACTS['PK名次'], ('分时承接更强', '窗口走势占优', '行业双项领先'))]
    facts = dict(FACTS, PK名次=rows)
    body = BODY
    for row in rows:
        body = body.replace('分时承接更强，不纳入。', '不纳入。\n依据：' + row['排名依据'], 1)
    assert copy_check.check(dict(status='SUCCESS', response=body), facts, 18000) == [body]
    with pytest.raises(ValueError):
        copy_check.check(dict(status='SUCCESS', response=body.replace('分时承接更强', '窗口走势占优')), facts, 18000)


def test_generation_passes_facts_and_uses_unmodified_markdown(monkeypatch):
    monkeypatch.setattr(final_copy, '_facts', lambda *_: FACTS)

    def generate(prompt, *, timeout):
        assert 0 < timeout <= 27
        guidance, payload = prompt.split('\n\n', 1)
        assert json.loads(payload) == FACTS
        assert not any(word in guidance for word in ('{{', '原样', '每只一行', 'JSON'))
        return BODY

    monkeypatch.setattr(final_copy.astra_api, 'generate', generate)
    pages, audit = dingtalk_copy.generate(dict(date=FACTS['日期']), 30)
    assert pages == ['### 断板反包 PK · 2026-12-10 · 14:50 尾盘\n\n' + BODY]
    assert audit['status'] == 'complete'
    assert audit['body_sha256'] == dingtalk_copy.digest(pages)

    raw_pages, raw_audit = final_copy.generate(dict(date=FACTS['日期']), 30)
    assert raw_pages == [BODY]
    assert raw_audit['status'] == 'complete'
    assert raw_audit['body_sha256'] == digest(raw_pages)


def test_dingtalk_copy_header_overflow_falls_back(monkeypatch):
    monkeypatch.setattr(final_copy, '_facts', lambda *_: FACTS)
    monkeypatch.setattr(final_copy, 'generate', lambda *a, **kw: ([BODY], dict(status='complete')))
    monkeypatch.setattr(dingtalk_copy.push_report, 'MAX_BODY_BYTES', len(BODY.encode()) + 4)
    pages, audit = dingtalk_copy.generate(dict(date=FACTS['日期']), 30)
    assert pages is None
    assert audit['status'] == 'fallback'
    assert audit['reason'] == 'message_too_large'


@pytest.mark.parametrize('draft', [
    BODY + '\n乙股实际位列第二名。',
    BODY + '\n最终正式观察名单：甲股。',
    BODY + '\n正式观察名单如下：\n- 甲股',
    BODY + '\n合计入围二十只。',
    BODY + '\nPK排名未计算，结果作废。',
    BODY + 'PK未完成。', BODY + 'PK结果已作废。', BODY + '排名：未计算。', BODY + 'PK名次待确认。',
    BODY + '无正式排名。', BODY + '无排名。', BODY + '未产生排名。',
    BODY + '本轮未进行PK。', BODY + '本轮没有名次。',
    BODY.replace('1胜1负', '99胜99负', 1),
    BODY.replace('11:21', '14:05', 1).replace('14:05 分钟成交均价与', '11:21 分钟成交均价与'),
])
def test_generated_copy_rejects_conflicting_ranks_counts_and_swapped_gap_times(draft):
    with pytest.raises(ValueError):
        copy_check.check(dict(status='SUCCESS', response=draft), FACTS, 18000)


def test_named_formal_observation_list_must_agree_with_all_verified_rows():
    a, *others = FACTS['PK名次']
    facts = dict(FACTS, 汇总=dict(FACTS['汇总'], 正式观察=1),
                 PK名次=[dict(a, 观察='纳入正式观察'), *others])
    body = BODY.replace('正式观察0只', '正式观察1只').replace('不纳入', '纳入正式观察', 1)
    correct = body + '\n正式观察名单：甲股（600000.SH）。'
    assert copy_check.check(dict(status='SUCCESS', response=correct), facts, 18000) == [correct]
    with pytest.raises(ValueError, match='正式观察名单'):
        copy_check.check(dict(status='SUCCESS', response=body + '\n正式观察名单：乙股。'), facts, 18000)


def test_copy_recognizes_explicit_non_tie_without_accepting_a_contradiction():
    facts = dict(
        FACTS, 汇总={'数值候选': 1, '正式观察': 0},
        PK名次=[dict(FACTS['PK名次'][0], 并列=False, 胜场=0, 负场=0)], 数据缺口=[],
    )
    body = '环境谨慎，数值候选1只，正式观察0只。行业快照14:42:05。\n第1名（非并列）甲股（600000.SH），不纳入。'
    assert copy_check.check(dict(status='SUCCESS', response=body), facts, 18000) == [body]
    conflicting = BODY.replace('并列第1 甲股', '并列第1（非并列）甲股')
    with pytest.raises(ValueError, match='并列说明互相冲突'):
        copy_check.check(dict(status='SUCCESS', response=conflicting), FACTS, 18000)


@pytest.mark.parametrize('addition', [
    '乙股胜甲股。',
    '本期榜首是乙股。',
    '正式观察对象为丙股。',
    '甲股量价承接数据有效。',
])
def test_generated_copy_rejects_conflicting_free_text(addition):
    body = BODY
    rows = []
    for order, row in enumerate(FACTS['PK名次'], 1):
        rows.append(dict(row, 名次=order, 并列=False, 胜场=3-order, 负场=order-1))
        body = body.replace(
            f"并列第1 {row['名称']}（{row['代码']}） · 1胜1负",
            f"第{order}名 {row['名称']}（{row['代码']}） · {3-order}胜{order-1}负",
        )
    facts = dict(FACTS, PK名次=rows)
    assert copy_check.check(dict(status='SUCCESS', response=body), facts, 18000) == [body]
    with pytest.raises(ValueError):
        copy_check.check(dict(status='SUCCESS', response=body + '\n' + addition), facts, 18000)


@pytest.mark.parametrize('summary', [
    '本轮结论：不纳入 3 只。',
    '【结论】本轮 3 只均不纳入。',
    '结论：本轮 3 只均不纳入。',
    '三只均不纳入正式观察。',
    '本次判断：3 只全部不纳入。',
])
def test_assessment_summary_accepts_verified_totals_in_either_order(summary):
    facts = dict(FACTS, 时点='09:35')
    body = summary + '\n' + BODY
    assert copy_check.check(dict(status='SUCCESS', response=body), facts, 18000) == [body]


@pytest.mark.parametrize('summary', [
    '本轮结论：不纳入 2 只。',
    '结论：本轮 2 只均不纳入。',
    '本轮 3 只均证据不足。',
    '本轮 3 只均不纳入，另有 4 只。',
    '本轮结论：不纳入 3 只。胜率 99%。',
])
def test_assessment_summary_rejects_mismatched_verdicts_and_extra_numbers(summary):
    with pytest.raises(ValueError):
        copy_check.check(dict(status='SUCCESS', response=summary + '\n' + BODY), FACTS, 18000)


def test_all_requires_the_entire_field_even_when_the_subtotal_is_correct():
    first, *others = FACTS['PK名次']
    mixed = dict(FACTS, PK名次=[dict(first, 观察='证据不足'), *others])
    body = BODY.replace('不纳入', '证据不足', 1)
    summary = '本轮结论：不纳入2只，证据不足1只。\n'
    assert copy_check.check(dict(status='SUCCESS', response=summary + body), mixed, 18000) == [summary + body]
    with pytest.raises(ValueError):
        copy_check.check(dict(status='SUCCESS', response='本轮2只均不纳入。\n' + body), mixed, 18000)



def test_bracketed_environment_preserves_conflict_checks_and_audit(monkeypatch):
    body = BODY.replace('环境谨慎', '【环境评估】谨慎')
    monkeypatch.setattr(final_copy, '_facts', lambda *_: FACTS)
    monkeypatch.setattr(final_copy.astra_api, 'generate', lambda *a, **kw: body)
    assert final_copy.generate({}, 30)[0] == [body]
    for extra, issue in [
        ('【环境评估】适合', 'environment_mismatch'),
        ('本轮结论：不纳入 2 只。', 'assessment_count_mismatch'),
        ('未核实数字 77%', 'unverified_number_or_rank'),
    ]:
        body = BODY + '\n' + extra
        pages, audit = final_copy.generate({}, 30)
        assert pages is None and audit['validation_issue'] == issue
        assert extra not in json.dumps(audit, ensure_ascii=False)


def test_verified_unanimous_exclusion_can_replace_explicit_zero_observations():
    body = BODY.replace('正式观察0只', '本轮3只均不纳入正式观察')
    assert copy_check.check(dict(status='SUCCESS', response=body), FACTS, 18000) == [body]
    for wrong in ('本轮2只均不纳入正式观察', '本轮3只均不纳入正式观察，正式观察1只'):
        with pytest.raises(ValueError):
            copy_check.check(dict(status='SUCCESS', response=BODY.replace('正式观察0只', wrong)), FACTS, 18000)
