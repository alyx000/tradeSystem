import json

import pytest

from services.board_break_intraday import copy_check, dingtalk_copy, final_copy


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


def test_generation_passes_facts_and_uses_unmodified_markdown(monkeypatch):
    monkeypatch.setattr(final_copy, '_facts', lambda *_: FACTS)

    def generate(prompt, *, timeout):
        assert 0 < timeout <= 27
        guidance, payload = prompt.split('\n\n', 1)
        assert json.loads(payload) == FACTS
        assert not any(word in guidance for word in ('{{', '原样', '每只一行', 'JSON'))
        return BODY

    monkeypatch.setattr(final_copy.gemini_api, 'generate', generate)
    pages, audit = dingtalk_copy.generate(dict(date=FACTS['日期']), 30)
    assert pages == ['### 断板反包 PK · 2026-12-10 · 14:50 尾盘\n\n' + BODY]
    assert audit['status'] == 'complete'
    assert audit['body_sha256'] == dingtalk_copy.digest(pages)


@pytest.mark.parametrize('draft', [
    BODY + '\n乙股实际位列第二名。',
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
