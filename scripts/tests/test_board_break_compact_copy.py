"""短句可变，逐股对手、胜负、决胜依据和缺口仍须逐项对应。"""
import pytest

from services.board_break_intraday import copy_check, final_copy

FACTS = dict(日期='2026-12-11', 时点='14:50', 延迟=False, 环境评估='谨慎',
             汇总=dict(数值候选=2, 正式观察=0, PK场次=1), PK状态='已完成',
             补充事实=['尾盘重筛，与09:40的2只重合0只，不跨池比较名次。'],
             数据缺口=['乙股（600002.SH） 同行最多缺1家，按区间比较'],
             榜前核验=True,
             PK名次=[
                 dict(名称='甲股', 代码='600001.SH', 名次=1, 并列=False, 胜场=1, 负场=0,
                      观察='不纳入', 排名依据='胜乙股（半导体中位涨幅与上涨占比均领先）'),
                 dict(名称='乙股', 代码='600002.SH', 名次=2, 并列=False, 胜场=0, 负场=1,
                      观察='证据不足', 排名依据='负于甲股（半导体中位涨幅与上涨占比均领先）')])
COPY = ('环境谨慎，数值候选2只，正式观察0只，PK 1场。\n'
        '尾盘重筛，与09:40的2只重合0只，不跨池比较名次。\n'
        '乙股（600002.SH）同行最多缺1家，按区间比较。\n'
        '第1名 甲股（600001.SH）1胜0负，行业双项胜乙股，不纳入。\n'
        '第2名 乙股（600002.SH）0胜1负，负于甲股（行业双项），证据不足。')


def check(body):
    return copy_check.check(dict(status='SUCCESS', response=body), FACTS, 18000)


@pytest.mark.parametrize('basis', ['行业双项胜乙股', '战胜乙股（行业双项领先）', '行业双项占优，胜乙股',
                                    '胜乙股（半导体中位涨幅与上涨占比均领先）'])
def test_equivalent_basis_preserves_body(basis):
    body = COPY.replace('行业双项胜乙股', basis)
    assert check(body) == [body]


@pytest.mark.parametrize('before,after', [
    ('行业双项胜乙股', '行业双项负于乙股'), ('行业双项胜乙股', '行业双项胜丙股'),
    ('行业双项胜乙股', '承接胜乙股'), ('行业双项胜乙股', '未战胜乙股（行业双项）'),
    ('行业双项胜乙股', '行业双项胜乙股，负于丙股'), ('行业双项胜乙股', '胜乙股'),
    ('行业双项胜乙股', '行业双项胜乙股（走势）'), ('0胜1负', '1胜0负'),
    ('证据不足', '不纳入'), ('证据不足', '不纳入，证据不足'), ('缺1家', '缺2家'),
    ('重合0只', '重合1只'), ('行业双项胜乙股', '行业双项胜乙股和丙股'),
    ('行业双项胜乙股', '行业双项胜乙股、丙股'),
    ('行业双项胜乙股', '被乙股击败；行业双项胜乙股'),
    ('行业双项胜乙股', '行业双项胜乙股，实际凭窗口走势分出高下'),
    ('行业双项胜乙股', '行业双项胜乙股，承接全项'),
])
def test_compact_does_not_waive_fact_checks(before, after):
    with pytest.raises(ValueError):
        check(COPY.replace(before, after))


@pytest.mark.parametrize('line', [1, 2])
def test_comparison_and_gaps_must_precede_list(line):
    lines = COPY.splitlines()
    lines.append(lines.pop(line))
    with pytest.raises(ValueError):
        check('\n'.join(lines))


def test_failure_audit_omits_unverified_prose(monkeypatch):
    monkeypatch.setattr(final_copy, '_facts', lambda *_: FACTS)
    monkeypatch.setattr(final_copy.astra_api, 'generate', lambda *a, **kw: COPY.replace('行业双项胜乙股', '胜错误股'))
    pages, audit = final_copy.generate({}, 30)
    assert pages is None and audit['validation_issue'] == 'rank_basis_mismatch'
    assert '错误股' not in str(audit)


def test_comparison_separator_can_change_but_clock_and_ranks_cannot():
    line = '较前日尾盘（复核后重排）｜甲股 2→1、乙股 1→2'
    facts = dict(FACTS, 时点='09:35', 补充事实=[line])
    text = COPY.replace(FACTS['补充事实'][0], line.replace('｜', '：'))
    assert copy_check.check(dict(status='SUCCESS', response=text), facts, 18000) == [text]
    with pytest.raises(ValueError):
        copy_check.check(dict(status='SUCCESS', response=text.replace('2→1', '1→2')), facts, 18000)
    with pytest.raises(ValueError):
        check(COPY.replace('09:40', '09:41'))


def test_verdict_counts_without_boilerplate_still_bind_to_each_category():
    facts = dict(FACTS, 补充事实=[*FACTS['补充事实'], '本轮逐股判断为不纳入1只、证据不足1只。'])
    text = '逐股判断：不纳入1只、证据不足1只。\n' + COPY
    assert copy_check.check(dict(status='SUCCESS', response=text), facts, 18000) == [text]
    for invalid in (COPY, text.replace('不纳入1只', '不纳入2只'), text.replace('证据不足1只', '')):
        with pytest.raises(ValueError):
            copy_check.check(dict(status='SUCCESS', response=invalid), facts, 18000)


def test_parent_watch_count_requires_correct_date_reference():
    reason = '2026-12-10 手写复盘未点名这 2 只，缺前排身份依据。尾盘正式观察 0 只。'
    facts = dict(FACTS, 时点='09:40', 补充事实=[reason])
    body = COPY.replace(FACTS['补充事实'][0], reason.replace('。尾盘', '；当日尾盘'))
    assert copy_check.check(dict(status='SUCCESS', response=body), facts, 18000) == [body]
    for bad in [body.replace('当日', '今日'), body.replace('12-10', '12-09'),
                body.replace('尾盘正式观察 0', '尾盘正式观察 1')]:
        with pytest.raises(ValueError):
            copy_check.check(dict(status='SUCCESS', response=bad), facts, 18000)


@pytest.mark.parametrize('basis', ['走势', '承接', '行业'])
def test_short_decision_never_implies_two_industry_metrics(basis):
    reason = '胜乙股（' + basis + '占优）'
    assert copy_check.compact_basis(reason) == '胜乙股（' + basis + '）'
    rows = [dict(FACTS['PK名次'][0], 排名依据=reason), FACTS['PK名次'][1]]
    short = COPY.replace('行业双项胜乙股', basis + '胜乙股')
    facts = dict(FACTS, PK名次=rows)
    assert copy_check.check(dict(status='SUCCESS', response=short), facts, 18000) == [short]
    with pytest.raises(ValueError):
        copy_check.check(dict(status='SUCCESS', response=COPY), facts, 18000)
