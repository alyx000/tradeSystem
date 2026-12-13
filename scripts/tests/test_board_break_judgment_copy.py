"""判断、名次、数字和缺口必须对应。空行、分组和标点可变。"""
from copy import deepcopy

import pytest

from services.board_break_intraday import copy_check, final_copy

FACTS = dict(日期='2026-12-11', 时点='09:40', 延迟=False, 环境评估='谨慎', 行业快照='09:32:08',
             状态='采集与评估已完成', 汇总=dict(数值候选=2, 正式观察=0, PK场次=1), PK状态='已完成',
             补充事实=['09:35 → 09:40｜甲股 2→1、乙股 1→2', '同源重叠 10 根，0 根有变化'],
             数据缺口=['乙股（600002.SH） 同行最多缺1家，按区间比较'],
             PK名次=[
                 dict(名称='甲股', 代码='600001.SH', 名次=1, 并列=False, 胜场=1, 负场=0,
                      观察='不纳入', 逐股判断='低开放量翻红，待确认承接'),
                 dict(名称='乙股', 代码='600002.SH', 名次=2, 并列=False, 胜场=0, 负场=1,
                      观察='证据不足', 逐股判断='缩量回落，待核量价')])
BODY = ('环境谨慎，候选2只，正式观察0只，PK 1场。行业快照09:32:08\n'
        '1. **甲股 600001.SH** 不纳入\n低开放量翻红，待确认承接\n\n'
        '乙股（600002.SH）｜第2名｜证据不足：缩量回落，待核量价\n'
        '乙股：同行最多缺1家，按区间比较。\n'
        '09:35→09:40：乙股1→2、甲股2→1。\n同源重叠10根，0根有变化。')


def validate(body, facts=FACTS):
    return copy_check.check(dict(status='SUCCESS', response=body), facts, 18000)


@pytest.mark.parametrize('body', [
    BODY, BODY.replace('乙股：同行', '乙股：\n同行'), BODY.replace('不纳入\n', '不纳入 · 1胜0负 · '),
    BODY.replace('1. **甲股 600001.SH** 不纳入', '第1名｜甲股（600001.SH）\n不纳入'),
    BODY.replace('1. **甲股 600001.SH** 不纳入', '|1|甲股|600001.SH|不纳入|')
])
def test_preserve_layout(body):
    assert validate(body) == [body]
    brief = final_copy._brief(FACTS)
    assert '胜场' not in brief['PK名次'][0] and '逐股判断' in brief['PK名次'][0]


@pytest.mark.parametrize('before,after', [
    ('1. **甲股', '2. **甲股'), ('第2名', '并列第2名'), ('600001.SH', '600002.SH'),
    ('乙股：同行', '乙股：同行完整，甲股：同行'),
    ('乙股：同行', '乙股：\n甲股：同行'),
    ('甲股 600001.SH', '甲股 600001.SH（并列）'),
    ('低开放量翻红', '乙股：低开放量翻红'),
    ('证据不足', '证据不足，列入正式观察'),
    ('环境谨慎', '乙股居首，环境谨慎'), ('环境谨慎', '甲股排名第二，环境谨慎'),
    ('低开放量翻红', '低开缩量翻红'), ('待确认承接', '待核量价'), ('不纳入', '纳入正式观察'),
    ('不纳入', '0胜1负 不纳入'), ('证据不足', '不纳入'), ('证据不足', ''),
    ('候选2', '候选3'), ('缺1家', '缺2家'), ('乙股：同行', '甲股：同行'),
    ('甲股2→1', '甲股1→2'), ('10根','11根'), ('0根有变化', '1根有变化'),
    ('09:32:08','09:32:09'), ('按区间比较','数据齐全'), ('不纳入','不纳入，胜乙股'),
])
def test_invalid_facts_fail_closed(before, after):
    with pytest.raises(ValueError):
        validate(BODY.replace(before, after))


def test_group_range_must_cover_the_stated_members():
    facts = deepcopy(FACTS)
    facts['PK名次'][0]['观察'] = '证据不足'
    grouped = BODY.replace('1. **', '第1–2名｜证据不足\n1. **').replace('不纳入','').replace('｜证据不足：','｜')
    assert validate(grouped, facts) == [grouped]
    with pytest.raises(ValueError):
        validate(grouped.replace('1–2','1–3'), facts)
    with pytest.raises(ValueError):
        validate(grouped, FACTS)
