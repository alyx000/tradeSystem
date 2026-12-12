"""日期截面、原文约束、相邻开放日、缺口与量能独立回验。"""
from datetime import date, timedelta
import json
import sqlite3

import pytest
import yaml

from services import review_due_market_conditions as service


SOURCE = '2026-11-25'
FIRST = '2026-11-26'
SECOND = '2026-11-27'
DUE = '2026-11-30'
TEXT = '【老师观点】科创50指数今日形成的向下跳空缺口，须最迟在未来三个交易日内回补。接下来两个交易日内，沪深两市成交额需要达到1.8万亿元。'


def envelope(day, high, close, turnover):
    low = 110 if day == '2026-11-24' else min(96,close)
    raw = dict(date=day, generated_at=day+'T20:00:00', indices=dict(star50=dict(
        code='000688.SH', trade_date=day, _source='tushare:index_daily', high=high, close=close,
        open=low, low=low)), total_volume=dict(_source='tushare:index_daily', total_billion=turnover,
        shanghai_billion=turnover/2, shenzhen_billion=turnover/2))
    return dict(date=day, generated_at=day+'T20:01:00', raw_data=raw)


@pytest.fixture
def archives(tmp_path):
    db = tmp_path/'trade.db'
    with sqlite3.connect(db) as c:
        c.executescript("""
        CREATE TABLE trade_calendar(date TEXT PRIMARY KEY,is_open INTEGER,exchange TEXT);
        CREATE TABLE teachers(id INTEGER,name TEXT);
        INSERT INTO teachers VALUES(6,'鞠磊');
        CREATE TABLE teacher_notes(id INTEGER,teacher_id INTEGER,date TEXT,title TEXT,raw_content TEXT,
                                   created_at TEXT,published_at TEXT,fetched_at TEXT,content_sha256 TEXT);
        CREATE TABLE daily_market(date TEXT PRIMARY KEY,raw_data TEXT);
        """)
        for i in range(20):
            day = date(2026,11,22)+timedelta(days=i)
            c.execute("INSERT INTO trade_calendar VALUES(?,?,'SSE')",(day.isoformat(),int(day.weekday()<5)))
        c.execute("INSERT INTO teacher_notes VALUES(10,6,?, '课程 <回验>',?,?,NULL,NULL,NULL)",
                  (SOURCE,TEXT,SOURCE+' 11:00:00'))
        for day,high,close,total in [
            ('2026-11-24',125,119,19900),(SOURCE,103,100,15000),(FIRST,110,99,16000),
            (SECOND,112,110,18000),(DUE,113,107,17500),('2026-12-01',114,112,21000)]:
            e = envelope(day, high,close,total)
            c.execute("INSERT INTO daily_market VALUES(?,?)",(day,json.dumps(e)))
            folder = tmp_path/'daily'/day
            folder.mkdir(parents=True)
            (folder/'post-market.yaml').write_text(yaml.safe_dump(e))
    return tmp_path/'daily',db


def rows(payload):
    return payload['notes'][0]['rows']


def test_cutoff_and_separate_close_touch(archives):
    daily,db = archives
    first = service.load(None,db,FIRST)
    assert first['gaps'] == []
    gap,vol = rows(first)
    assert (gap['lower'],gap['upper'],gap['due']) == (103,110,DUE)
    assert '已于2026-11-26兑现' in gap['intraday'] and '未到期' in gap['closing']
    assert (vol['due'],vol['threshold']) == (SECOND,18000)
    assert '未到期' in vol['result']
    second = service.load(None,db,SECOND)
    assert second == service.load(daily,db,SECOND)
    assert rows(second)[0]['closing'] == '已于2026-11-27兑现'
    assert rows(second)[1]['result'] == '已于2026-11-27兑现'
    assert rows(service.load(None,db,'2026-11-28')) == rows(second)
    html,gaps = service.render(second,SECOND)
    assert not gaps and '&lt;回验&gt;' in html and 'data-due-market-conditions' in html
    assert '2026-11-27T20:01:00+08:00' in html
    with pytest.raises(ValueError):
        service.render(second,FIRST)


@pytest.mark.parametrize('text',[
    '科创50指数今日形成的向下跳空缺口，须最迟在未来三个交易日内回补？',
    '如果科创50指数今日形成的向下跳空缺口，须最迟在未来三个交易日内回补。',
    '不要求沪深两市成交额在随后2个交易日内达到1.8万亿元。',
    '有人说沪深两市成交额在随后2个交易日内达到1.8万亿元。',
    '有人举例：\n沪深两市成交额在随后2个交易日内达到1.8万亿元。',
    '两市成交额需在未来三天内达到1.8万亿元。',
    '科创50缺口要尽快回补。',
])
def test_ambiguous_or_quoted_not_scored(archives,text):
    _,db=archives
    with sqlite3.connect(db) as c:
        c.execute('update teacher_notes set raw_content=?',(text,))
    assert not service.load(None,db,FIRST)['notes']


def test_no_future_note_or_late_capture(archives):
    _,db=archives
    with sqlite3.connect(db) as c:
        c.execute("UPDATE teacher_notes SET created_at='2026-11-26 02:00:00'")
    assert service.load(None,db,SOURCE)['notes'] == []
    p=service.load(None,db,FIRST)
    assert p['notes'] == [] and '观察开始后' in p['gaps'][0]


def test_gap_expires_with_explicit_evidence_or_stays_unknown(archives):
    _,db=archives
    with sqlite3.connect(db) as c:
        c.execute("UPDATE daily_market SET raw_data=json_set(raw_data,'$.raw_data.indices.star50.close',99) WHERE date=?", (SECOND,))
    p=service.load(None,db,'2026-12-01')
    assert rows(p)[0]['closing'] == '到期未兑现'  # 晚于期限的收盘不参与计算。
    with sqlite3.connect(db) as c:
        c.execute("DELETE FROM daily_market WHERE date=?", (FIRST,))
    p=service.load(None,db,DUE)
    assert rows(p)[0]['closing'] == '证据不足'
    assert rows(p)[0]['intraday'] == '已核至迟于2026-11-27兑现'
    assert p['gaps']


@pytest.mark.parametrize('path,value',[('$.date','2026-11-24'),('$.raw_data.date','2026-11-24'),
                                       ('$.generated_at','2027-01-01T20:00:00'),
                                       ('$.raw_data.generated_at','2026-11-27T08:00:00')])
def test_archive_dates_rejected(archives,path,value):
    _,db=archives
    with sqlite3.connect(db) as c:
        c.execute('UPDATE daily_market SET raw_data=json_set(raw_data,?,?) WHERE date=?',(path,value,SECOND))
    assert all(SECOND in r['missing'] for r in rows(service.load(None,db,SECOND)))


def test_invalid_market_identity_is_isolated(archives):
    _,db=archives
    with sqlite3.connect(db) as c:
        c.execute("UPDATE daily_market SET raw_data=json_set(raw_data,'$.raw_data.indices.star50.code','000001.SH') "
                  "WHERE date=?",(FIRST,))
    g,v=rows(service.load(None,db,FIRST))
    assert g['missing'] == [FIRST] and v['missing'] == []


def test_invalid_calendar_cannot_shift_deadline(archives):
    _,db=archives
    with sqlite3.connect(db) as c:
        c.execute("DELETE FROM trade_calendar WHERE date='2026-11-29'")
    p=service.load(None,db,FIRST)
    assert p['gaps'] and [r['kind'] for r in rows(p)] == ['turnover']


def test_pending_sources_distinguished(archives):
    _,db=archives
    with sqlite3.connect(db) as c:
        c.execute("UPDATE teacher_notes SET raw_content='观察科创50缺口能否回补。'")
    p=service.load(None,db,FIRST)
    assert not p['notes'] and p['pending'][0]['note_id']==10
    assert '未计入到期结果' in service.render(p,FIRST)[0]


def test_unqualified_increase_uses_adjacent_session_only(archives):
    _,db=archives
    with sqlite3.connect(db) as c:
        c.execute("UPDATE teacher_notes SET raw_content='明日两市成交额需要较今日增加。'")
    v,=rows(service.load(None,db,SECOND))
    assert v['due'] == FIRST and v['result'] == '已于2026-11-26兑现'
    assert '+1,000.00' in v['latest']
    with sqlite3.connect(db) as c:
        c.execute("DELETE FROM daily_market WHERE date=?",(SOURCE,))
    v,=rows(service.load(None,db,SECOND))
    assert v['result'] == '证据不足'


def test_unspecified_duration_independent_of_gap_deadline(archives,monkeypatch):
    _,db=archives
    monkeypatch.setattr(service, '_rules', lambda n:[dict(kind='reference',threshold=17000,quote='本期参照')])
    day='2026-12-01'
    row,=rows(service.load(None,db,day))
    assert row['due'] is None and '21,000.00' in row['latest'] and '2 天维持' in row['maintenance']


def test_existing_note_edit_invalidates_manual_mapping():
    changed={'id':1320,'date':SOURCE,'raw_content':'旧ID新原文'}
    with pytest.raises(ValueError,match='指纹变化'):
        service._rules(changed)


def test_weekend_explicit_next_session_and_today_gap(archives):
    _,db=archives
    text = '下一交易日两市成交额须较前一交易日增加。上证指数今日的向下缺口须在未来两个交易日内回补。'
    with sqlite3.connect(db) as c:
        c.execute("UPDATE teacher_notes SET date='2026-11-28', created_at='2026-11-28 04:00:00', raw_content=?", (text,))
    weekend=service.load(None,db,'2026-11-28')
    assert rows(weekend)[0]['result'] == '未到期，尚未兑现'
    p=service.load(None,db,DUE)
    v,=rows(p)
    assert v['due']==DUE and v['result']=='到期未兑现'
    assert '-500.00' in v['latest']
    assert any('形成日非SSE开放日' in reason for reason in p['gaps'])


def test_mismatched_immutable_source_does_not_score(archives):
    _,db=archives
    with sqlite3.connect(db) as c:
        c.execute("UPDATE teacher_notes SET content_sha256='bad'")
    p=service.load(None,db,FIRST)
    assert not p['notes'] and '原文与来源校验值' in p['gaps'][0]


@pytest.mark.parametrize('as_of,expected', [
    (SOURCE, '次日 11-26 待观察，本周 11-27 待观察'),
    (FIRST, '次日 11-26 盘中已补、收盘未补，本周 11-27 盘中已补、收盘待观察'),
    (SECOND,'次日 11-26 盘中已补、收盘未补，本周 11-27 已补'),
    (DUE, '最终截止 2026-11-30（盘中已于2026-11-26兑现；收盘已于2026-11-27兑现）'),
])
def test_staged_gap_visible_before_fold(archives,monkeypatch,as_of,expected):
    _,db = archives
    monkeypatch.setattr(service, '_rules', lambda n:[dict(kind='gap',subject='科创50',sessions=3,
                        milestones=(('次日',1),('本周',2)),quote='三天里面要补掉')])
    html, gaps=service.render(service.load(None,db,as_of),as_of)
    visible,details=html.split('<details',1)
    assert not gaps and expected in visible and '最终截止 2026-11-30' in visible
    assert '次日观察 2026-11-26' in details and '本周观察 2026-11-27' in details


def test_weekend_explicit_today_has_no_turnover(archives):
    _,db=archives
    with sqlite3.connect(db) as c:
        c.execute("UPDATE teacher_notes SET date='2026-11-28', created_at='2026-11-28 04:00:00', "
                  "raw_content='下一交易日两市成交额须较今日增加。'")
    p=service.load(None,db,DUE)
    assert not p['notes'] and '来源日休市' in p['gaps'][0]
