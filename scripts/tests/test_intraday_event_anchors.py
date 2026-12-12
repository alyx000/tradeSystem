from datetime import datetime
from pathlib import Path

import pytest

from services.intraday_events.anchors import load_anchors
from services import handwritten_review as hw


@pytest.fixture
def archive(tmp_path,monkeypatch):
    class Earlier(datetime):
        @classmethod
        def now(cls,tz=None): return datetime.fromisoformat('2025-08-15T20:00:00+08:00')
    monkeypatch.setattr(hw,'datetime',Earlier)
    root=tmp_path/'archive'
    def add(day,raw,rows,header='固定对象',conditions='待核'):
        source=tmp_path/(day+'.txt'); source.write_text(raw)
        supplement=tmp_path/(day+'.md')
        supplement.write_text('## 前日锚点逐条验证\n待核\n## 固定对象跨日反馈\n'
            '| 方向／角色 | '+header+' | 反馈 |\n| --- | --- | --- |\n'+rows+
            '\n## 次日具体条件\n'+conditions+'\n## 原文待核事项\n待核\n')
        hw.import_entry(root,day,source,supplement,'USER')
    return root,add


def basic():
    return [dict(ts_code='009971.SZ',name='样本甲股'),dict(ts_code='309971.SZ',name='样本乙股'),
            dict(ts_code='309972.SZ',name='样本丙股')]


def test_monday_uses_only_friday_review_and_never_guesses_alias(archive):
    root,add=archive
    add('2025-08-05','市场锚点：样本甲股补跌\n样甲继续新高','| 情绪核心 | 样甲／样本甲股 | 待核 |')
    add('2025-08-15','负反馈的锚点：样本乙股、样本丙股','| 负反馈 | 样本乙股、样本丙股、样甲 | 待核 |')
    result=load_anchors(basic(),'2025-08-18','2025-08-15',root=root)
    assert {s['code'] for s in result['stocks']}=={'309971.SZ','309972.SZ'}
    assert result['latest_source_date']=='2025-08-15'
    assert any(r['original_name']=='样甲' for r in result['unresolved'])
    assert result['status']=='partial'
    assert result['stocks'][0]['references'][0]['original_mentions'][0]['quote']


def test_retrospective_table_alone_cannot_introduce_object(archive):
    root,add=archive
    add('2025-08-15','只有样本甲股','| 观察 | 样本乙股 | 待核 |')
    result=load_anchors(basic(),'2025-08-18','2025-08-15',root=root)
    assert not result['stocks'] and result['unresolved'][0]['reason']=='上一交易日手写原文未点名'


def test_older_original_cannot_supply_evidence_for_previous_review(archive):
    root,add=archive
    add('2025-08-05','只有样本甲股','| 观察 | 样本乙股 | 待核 |')
    add('2025-08-15','样本乙股','| 观察 | 样本甲股 | 待核 |')
    result=load_anchors(basic(),'2025-08-18','2025-08-15',root=root)
    assert not result['stocks']
    assert result['unresolved'][0]['original_name']=='样本甲股'


def test_duplicate_name_identity_remains_unresolved(archive):
    root,add=archive
    add('2025-08-15','样本甲股','| 核心 | 样本甲股 | 待核 |')
    result=load_anchors(basic()+[dict(ts_code='600000.SH',name='样本甲股')],'2025-08-18','2025-08-15',root=root)
    assert not result['stocks'] and result['unresolved']


def test_w_suffix_requires_matching_base_name_and_explicit_code(archive):
    root, add = archive
    add('2025-08-15', '样本丁股-W、其他-W', '| 核心 | 样本丁股-W `689971.SH`、其他-W `689971.SH`、样本丁股-W | 待核 |')
    result = load_anchors([dict(ts_code='689971.SH', name='样本丁股')], '2025-08-18', '2025-08-15', root=root)
    assert [s['code'] for s in result['stocks']] == ['689971.SH']
    assert {r['original_name'] for r in result['unresolved']} == {'其他-W', '样本丁股-W'}


def test_corrupt_archive_is_visible_not_silently_skipped(archive):
    root,add=archive
    add('2025-08-05','样本甲股','| 核心 | 样本甲股 | 待核 |')
    add('2025-08-15','样本乙股','| 核心 | 样本乙股 | 待核 |')
    (root/'2025-08-15'/'source.txt').write_text('损坏')
    result=load_anchors(basic(),'2025-08-18','2025-08-15',root=root)
    assert result['status']=='partial' and any('2025-08-15' in e for e in result['errors'])
    assert not result['stocks']


def test_open_after_archive_excluded_without_hindsight(archive,monkeypatch):
    root,add=archive
    class Later(datetime):
        @classmethod
        def now(cls,tz=None): return datetime.fromisoformat('2025-08-18T10:00:00+08:00')
    monkeypatch.setattr(hw,'datetime',Later)
    add('2025-08-15','样本甲股','| 核心 | 样本甲股 | 待核 |')
    result=load_anchors(basic(),'2025-08-18','2025-08-15',root=root)
    assert not result['stocks'] and any('开盘后' in e for e in result['errors'])


def test_missing_handwritten_is_not_zero(archive):
    root,add=archive
    add('2025-08-14','样本甲股','| 核心 | 样本甲股 | 待核 |')
    result=load_anchors(basic(),'2025-08-18','2025-08-15',root=root)
    assert result['status']=='partial' and result['errors'] and not result['stocks']


def test_legacy_original_name_header_is_supported(archive):
    root,add=archive
    add('2025-08-15','样本甲股','| 核心 | 样本甲股 | 待核 |',header='固定对象／原称')
    result=load_anchors(basic(),'2025-08-18','2025-08-15',root=root)
    assert result['status']=='complete' and result['stocks'][0]['name']=='样本甲股'


def test_late_amendment_preserves_old_anchor_without_adopting_new(archive,monkeypatch,tmp_path):
    root,add=archive
    add('2025-08-15','样本甲股、样本乙股','| 核心 | 样本甲股 | 待核 |')
    before=hw.load_entry(root/'2025-08-15')
    class Later(datetime):
        @classmethod
        def now(cls,tz=None): return datetime.fromisoformat('2025-08-18T10:00:00+08:00')
    monkeypatch.setattr(hw,'datetime',Later)
    text=(root/'2025-08-15'/'supplement.md').read_text().replace('| 样本甲股 |','| 样本甲股、样本乙股 |')
    amended=tmp_path/'new.md'; amended.write_text(text)
    hw.amend_entry(root,'2025-08-15',amended,before['meta']['supplement_sha256'],'补充观察','USER')
    result=load_anchors(basic(),'2025-08-18','2025-08-15',root=root)
    assert [s['name'] for s in result['stocks']]==['样本甲股']
    assert result['sources'][0]['revision']==0
    assert result['sources'][0]['ignored_late_revisions']==[1]
    assert any('沿用事前版本0' in e for e in result['errors'])


def test_new_object_tables_check_code_and_ignore_adjacent_sector_table(archive):
    root, add = archive
    rows = """
| 板块 | 今日证据 | 观察 |
| --- | --- | --- |
| 样本丙股 | 无 | 无 |

| 对象（名称及已核验代码） | 用户原角色／来源 |
| --- | --- |
| 样本甲股009971.SZ；样本乙股（代码待核） | 核心 |

| 优先级 | 观察组 | 核心股票 |
| --- | --- | --- |
| 01 | 测试组 | 样本丙股 009971.SZ |
"""
    add('2025-08-15', '样本甲股、样本乙股和样本丙股', rows)
    result = load_anchors(basic(), '2025-08-18', '2025-08-15', root=root)
    assert {row['name'] for row in result['stocks']} == {'样本甲股', '样本乙股'}
    assert [(row['original_name'], row['reason']) for row in result['unresolved']] == [('样本丙股', '名称代码不一致')]


@pytest.mark.parametrize('quote,line_id', [('', 'F0815-01'), ('`', '01')])
def test_same_review_confirmed_target_is_traceable_without_original_mention(archive, quote, line_id):
    root, add = archive
    add('2025-08-15', '根据配图生成复盘', f'| 核心 | 样本甲股{quote}009971.SZ{quote}、样本乙股309971.SZ | 跟踪 |',
        conditions=f'| ID／对象 | 盘中 |\n| --- | --- |\n| {line_id} 样本甲股 {quote}009971.SZ{quote} | 同看样本乙股309971.SZ |')
    result = load_anchors(basic(), '2025-08-18', '2025-08-15', root=root)
    assert [s['name'] for s in result['stocks']] == ['样本甲股']
    stock = result['stocks'][0]
    assert stock['source'] == 'handwritten_review_supplement'
    assert stock['references'][0]['next_session_target'] and not stock['references'][0]['original_mentions']
    assert [s['original_name'] for s in result['unresolved']] == ['样本乙股']


def test_only_explicit_next_session_levels_bind_to_their_object(archive):
    root, add = archive
    conditions = """#### 明日锚点｜8月18日
观察 **上证（MA5=4102.75／4090 缺口）、科创50（MA5=985.25 / MA20=993.50）**。
08-20 观察指数，创业板站稳 2455 点。
港股的平均股价跌破 20 点。
核对 **科创50 能否守住 08-15 前低 960.25**（对照值 970.80）、**中证1000 守住 5190 风险区**、**创业板重返 2130 之上**。
科创50 守住 08-20 前低 950 点。
#### 重点个股
| ID／对象 | 竞价 | 盘中 |
| --- | --- | --- |
| F0815-01 样本甲股 `009971.SZ` | 对比 17.40 元；同看样本乙股(52.50) | 核站稳 18 元；留意样本乙股突破 53 元 |
| F0815-02 样本乙股 `309971.SZ` | 观察竞价 | 若样本甲股跌破 18 元，观察样本乙股的承接 |
| F0815-03 样本丙股 `309972.SZ` | 对比 72.45 元；结合 08-15 夜盘 | 站稳 75 元（仅 08-20 核验） |
#### 市场与延续条件
| F0815-02 指数 | 创业板站稳 MA5(2225)并试探 2250 | 成交额 12345 亿 |
| F0815-03 宽基／08-18 | 科创50 止跌收复 975 | 科创50 有效失守 940 |
#### 未来一周
创业板站稳 2800 点。
"""
    add('2025-08-15', '样本甲股、样本乙股、样本丙股；上证历史 4020', '| 核心 | 样本甲股、样本乙股、样本丙股 | 待核 |', conditions=conditions)
    result = load_anchors(basic(), '2025-08-18', '2025-08-15', root=root)
    levels = result['key_levels']
    assert {(r['code'], r['level']) for r in levels} == {
        ('000001.SH', 4102.75), ('000001.SH', 4090), ('000688.SH', 985.25),
        ('000688.SH', 993.50), ('399006.SZ', 2225), ('399006.SZ', 2250),
        ('009971.SZ', 17.40), ('009971.SZ', 18), ('309972.SZ', 72.45),
        ('000688.SH', 960.25), ('000688.SH', 975), ('000688.SH', 940),
        ('000852.SH', 5190), ('399006.SZ', 2130)}
    assert all(r['source_date']=='2025-08-15' and r['supplement_sha256']==result['sources'][0]['supplement_sha256']
               and r['quotes'] for r in levels)


@pytest.mark.parametrize('observed,expected', [('：**2025-08-18**', ['样本甲股']), ('为2025/08/19', []),
                                              ('：2025年8月19日', []), ('为2025-08-19', [])])
def test_focus_table_confirms_primary_objects_and_local_index_levels(archive, observed, expected):
    root, add = archive
    rows = """
| 序号 | 股票 | 角色 | 今日事实 | 明日核心观察点 |
| --- | --- | --- | --- | --- |
| 01 | **样本甲股** `009971.SZ` | 核心 | 事实 | 承接 |
| 02 | **样本乙股** `309971.SZ` | 对照 | 事实 | 承接 |
| 03 | **样本丙股** `309972.SZ` | 观察 | 事实 | 承接 |
"""
    conditions = f"""> 观察日期{observed}
#### 明日四大观察锚
上证 4321／MA5(4298)、科创50 1099–1157 箱体，创业板 2513（条件）。
上证 4,321 点，科创50 1,099。中证500 5,12 点。
上证 900 亿元、中证500 2.5%、海外的平均股价 18（历史）和创业板 08/20 均非点位。
#### 重点 3 股分时／收盘条件
| ID / 标的 | 09:25 竞价锚 | 盘中核心观察 |
| --- | --- | --- |
| H0815-01 **样本甲股** | 锚 **37.42**；同看样本乙股(85) | 盘中承接 |
| H0815-02 **样本丙股** 009971.SZ | 锚 100 | 代码冲突 |
#### 未来一周
创业板站稳 2800 点。
##### 重点个股
| ID / 标的 | 09:25 竞价锚 | 盘中核心观察 |
| --- | --- | --- |
| H0815-03 **样本乙股** | 锚 85 | 未来观察 |
"""
    add('2025-08-15', '样本甲股、样本乙股、样本丙股', rows, conditions=conditions)
    result = load_anchors(basic(), '2025-08-18', '2025-08-15', root=root)
    assert [row['name'] for row in result['stocks']] == expected
    levels = {(row['code'], row['level']) for row in result['key_levels']}
    if expected:
        assert levels == {('000001.SH', 4321), ('000001.SH', 4298), ('000688.SH', 1099),
                          ('000688.SH', 1157), ('399006.SZ', 2513), ('009971.SZ', 37.42)}
        assert {row['original_name'] for row in result['unresolved']} == {'样本乙股', '样本丙股'}
    else:
        assert not levels and result['errors']


@pytest.mark.parametrize('label,expected', [('08-18（周一）', 1), ('08-19（周二）', 0), ('08-18（周二）', 0)])
def test_dated_focus_column_requires_correct_day_and_identity(archive, label, expected):
    root, add = archive
    rows = f"""
| 序号 | 角色 | 股票 | 08-15 事实 | {label}核心观察点 |
| --- | --- | --- | --- | --- |
| 01 | 龙头 | **样本甲股** `009971.SZ` | 事实 | 承接 |
| 02 | 对照 | **样本乙股** `309971.SZ` | 事实 | 承接 |
"""
    conditions = """
| ID / 标的 | 08-18 09:25 竞价锚 |
| --- | --- |
| `H0815-01` **样本甲股** | 同看样本乙股 |
"""
    add('2025-08-15', '样本甲股、样本乙股', rows, header='无关', conditions=conditions)
    result = load_anchors(basic(), '2025-08-18', '2025-08-15', root=root)
    assert len(result['stocks']) == expected
    assert result['status'] == 'partial'


def test_condition_date_conflict_never_confirms_focus(archive):
    root, add = archive
    rows = """
| 序号 | 角色 | 股票 | 今日事实 | 08-18（周一）核心观察点 |
| --- | --- | --- | --- | --- |
| 01 | 龙头 | **样本甲股** `009971.SZ` | 事实 | 承接 |
"""
    conditions = """
| ID / 标的 | 08-19 09:25 竞价锚 |
| --- | --- |
| H0815-01 **样本甲股** | 竞价 |
"""
    add('2025-08-15', '样本甲股', rows, conditions=conditions)
    result = load_anchors(basic(), '2025-08-18', '2025-08-15', root=root)
    assert not result['stocks'] and result['errors'] and result['status'] == 'partial'
