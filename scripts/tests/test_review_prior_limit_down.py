import sqlite3

import pytest
import yaml

from analyzers import consecutive_limit_down, market_strength
from analyzers.verified_limit_down import SOURCE
from services import review_prior_limit_down as review

DAYS = ["2026-11-23", "2026-11-24", "2026-11-25", "2026-11-26"]
DAY = "2026-11-27"
WEEKEND = "2026-11-28"
A, B, C, ST = "600001.SH", "600002.SH", "600003.SH", "600004.SH"


def limits(day, codes):
    rows = [dict(code=c, name="*ST测试" if c == ST else "甲"+c[:6], is_st=c == ST,
                 close=9., down_limit=9., pct_chg=-10.) for c in codes]
    return dict(_source=SOURCE, status='complete', trade_date=day, count=len(rows),
                count_ex_st=sum(c!=ST for c in codes), stocks=rows,
                coverage=dict(active=10, quoted=9, suspended_without_quote=1))


def strength():
    quotes = [dict(ts_code=c, trade_date=DAY, close=close, pre_close=10., pct_chg=pct)
              for c, close, pct in ((A,9.,-10.),(B,9.2,-8.),(C,10.4,4.))]
    ids = [dict(ts_code=c, name="测试", list_date="20000101") for c in (A, B, C)]
    return market_strength.calculate(quotes, ids, [dict(ts_code=ST)], {c:"行业" for c in (A,B,C)}, DAY,
                                     sources={"quotes":dict(source="tushare:daily",status="success")},min_count=1)


@pytest.fixture
def sources():
    sections = {d: limits(d, codes) for d,codes in zip(DAYS, [[], [A,B,ST], [A,B,C,ST], [A,B,C,ST]])}
    return dict(report_date=WEEKEND, fact_date=DAY, previous_date=DAYS[-1],
                calendar=[(WEEKEND,0)]+[(d,1) for d in reversed(DAYS+[DAY])],
                prior=consecutive_limit_down.calculate(DAYS[-1], DAYS.copy(), sections),
                limits=limits(DAY,[A]), strength=strength(), suspensions={})


def test_rebuilds_prior_members_and_today_states_from_evidence(sources):
    sources["prior"]["rows"] = []  # 汇总不作为输入，保留最高梯队全部并列成员。
    html, gaps = review.render(sources, WEEKEND)
    assert not gaps and '昨日最长 3 日，甲600001、甲600002' in html
    assert '2 只并列。该梯队收盘状态已核 2/2 只，其中 1 只仍跌停；涨跌幅已核 2/2 只，中位数 -9.00%' in html
    assert '连续≥2日全部已核样本 3 只' in html and '1 只上涨，中位数 -8.00%' in html
    assert '≥3日' in html and '>2日<' in html and '*ST测试' not in html
    assert '收盘仍跌停</td><td>-10.00%' in html
    assert '收盘未跌停</td><td>-8.00%' in html and '收盘未跌停</td><td>+4.00%' in html


def test_absent_from_both_sources_not_a_recovery(sources):
    sources["strength"] = None
    html,gaps=review.render(sources,WEEKEND)
    assert '收盘仍跌停</td><td>-10.00%' in html
    assert html.count('收盘状态待核</td><td>待核') == 2 and gaps
    assert "收盘未跌停</td>" not in html


def test_verified_suspension_with_conflicting_quote_not_used(sources):
    r=dict(code=B,date=DAY,full_day=True,suspend_type='S',source='tushare:suspend_d',raw_payload_id=1)
    sources['suspensions']={B:r}
    assert '停牌与交易证据冲突' in review.render(sources,WEEKEND)[0]
    sources['strength']=None
    assert '全天停牌</td><td>—' in review.render(sources,WEEKEND)[0]
    r['date'] = DAYS[-1]
    assert '全天停牌</td><td>—' not in review.render(sources,WEEKEND)[0]


def test_downgraded_list_absence_or_wrong_date_cannot_prove_recovery(sources):
    sources["limits"]["_source"]='tushare:limit_list_d'
    html, gaps=review.render(sources,WEEKEND)
    assert gaps and "收盘状态待核</td><td>+4.00%" in html
    sources["limits"]["_source"]=SOURCE
    sources["limits"]["trade_date"]=DAYS[-1]
    assert "收盘未跌停</td>" not in review.render(sources,WEEKEND)[0]


def test_uncertain_streak_not_promoted_to_exact_rank(sources):
    sources["prior"]["evidence"][DAYS[1]] = None
    html, gaps=review.render(sources,WEEKEND)
    assert gaps and '最高梯队待核' in html and '至少2日，分层待核' in html
    assert '昨日最长 2 日' not in html
    sources["prior"]["evidence"][DAYS[2]] = None
    html,gaps=review.render(sources,WEEKEND)
    assert '连续资格待核' in html and '连续≥2日收盘跌停 0 只' not in html and gaps


@pytest.mark.parametrize("mutation", ["streak_calendar","review_calendar","previous_date","report_date"])
def test_date_mismatch_rejected(sources,mutation):
    if mutation == "streak_calendar":
        sources['prior']['calendar_days'].pop(1)
    elif mutation == "review_calendar":
        sources['calendar'].pop(1)
    else:
        sources[mutation]="2026-10-10"
    html,gaps=review.render(sources,WEEKEND)
    assert gaps and 'data-prior-limit-down-feedback="missing"' in html


def test_load_reads_only_frozen_and_feedback_days_on_weekend(tmp_path,sources):
    db=tmp_path/'trade.db'
    with sqlite3.connect(db) as conn:
        conn.execute('create table trade_calendar(exchange text, date text,is_open integer)')
        conn.executemany("insert into trade_calendar values('SSE',?,?)",sources['calendar'])
    for day, fields in ((DAYS[-1],dict(consecutive_limit_down=sources["prior"])),
                        (DAY,dict(limit_down=sources["limits"],market_strength=sources["strength"]))):
        path=tmp_path/day/'post-market.yaml'
        path.parent.mkdir()
        path.write_text(yaml.safe_dump(dict(date=day,generated_at=day+"T20:30:00",
                                           raw_data=dict(date=day,**fields))))
    html,gaps=review.render(review.load(tmp_path,db,WEEKEND),WEEKEND)
    assert not gaps and f'名单日 {DAYS[-1]}，收盘观察日 {DAY}' in html
    (tmp_path/DAY/'post-market.yaml').write_text(yaml.safe_dump(dict(date=DAY,raw_data=dict(date=DAYS[-1]))))
    html,gaps=review.render(review.load(tmp_path,db,WEEKEND),WEEKEND)
    assert gaps and "昨日最长 3 日" in html and "收盘未跌停</td>" not in html


def test_complete_empty_previous_day(sources):
    prior=sources['prior']
    prior['evidence'][DAYS[-1]]=limits(DAYS[-1],[])
    html,gaps=review.render(sources,WEEKEND)
    assert not gaps and '昨日非ST连续≥2日收盘跌停 0 只' in html


def test_single_leader_headline_uses_own_outcome(sources):
    sources["prior"]["evidence"][DAYS[1]] = limits(DAYS[1], [B,ST])
    headline = review.render(sources, WEEKEND)[0].split("</p>", 1)[0]
    assert "昨日最长 3 日，甲600002，今日收盘未跌停，-8.00%" in headline
    sources["strength"] = None
    headline = review.render(sources, WEEKEND)[0].split("</p>", 1)[0]
    assert "今日收盘状态待核，涨跌幅待核" in headline


def test_tied_leaders_with_no_evidenced_results_not_counted_as_zero(sources):
    sources.update(strength=None, limits=None)
    headline = review.render(sources, WEEKEND)[0].split("</p>", 1)[0]
    assert "收盘状态已核 0/2 只，仍跌停数待核" in headline
    assert "涨跌幅已核 0/2 只，中位数待核" in headline


@pytest.mark.parametrize("inner,outer,valid", [
    ("2026-11-27T20:00:00", "2026-11-27T12:25:00Z", True),
    (None, "2026-11-27T20:25:00", True),
    ("2026-11-27T20:00:00", None, True),
    (None, None, False),
    ("2026-11-27T14:59:59", "2026-11-27T20:25:00", False),
    ("2026-11-27T20:30:00", "2026-11-27T20:25:00", False),
    ("2026-11-27T20:00:00", "2026-11-28T01:00:00", False),
])
def test_post_timestamps_only_use_visible_close_evidence(monkeypatch, inner, outer, valid):
    raw = {"date":DAY}
    envelope = {"date":DAY, "raw_data":raw}
    if inner is not None:
        raw["generated_at"] = inner
    if outer is not None:
        envelope["generated_at"] = outer
    monkeypatch.setattr(review, "_envelope", lambda *_: envelope)
    cutoff = review._timestamp(DAY+"T23:59:59")
    if valid:
        assert review._post("daily", DAY, cutoff)[0] is raw
    else:
        with pytest.raises(ValueError):
            review._post("daily", DAY, cutoff)


@pytest.mark.parametrize("fields", [
    {"trade_date":DAYS[-1]},
    {"fetched_at":DAY+"T14:59:59"},
    {"fetched_at":DAY+"T20:30:01"},
    {"fetched_at":WEEKEND+"T00:01:00"},
])
def test_misdated_quote_does_not_create_recovery(sources, fields):
    sources["visible_until"] = DAY+"T20:30:00"
    sources["strength"]["sources"]["quotes"].update(fields)
    html, gaps = review.render(sources, WEEKEND)
    assert gaps and "收盘未跌停</td>" not in html and "收盘仍跌停</td><td>-10.00%" in html


def test_previous_list_rebuilt_after_auction_is_not_frozen(tmp_path, sources):
    db=tmp_path/'trade.db'
    with sqlite3.connect(db) as conn:
        conn.execute('create table trade_calendar(exchange text, date text,is_open integer)')
        conn.executemany("insert into trade_calendar values('SSE',?,?)",sources['calendar'])
    previous = DAYS[-1]
    path=tmp_path/previous/'post-market.yaml'
    path.parent.mkdir()
    path.write_text(yaml.safe_dump(dict(date=previous,generated_at=DAY+"T09:15:00", raw_data=dict(
        date=previous,generated_at=previous+"T20:00:00",consecutive_limit_down=sources["prior"]))))
    html,gaps=review.render(review.load(tmp_path,db,WEEKEND),WEEKEND)
    assert gaps and "名单日 " not in html and 'data-prior-limit-down-feedback="missing"' in html


def test_regulatory_receipt_inserted_later_cannot_confirm_earlier_suspension(monkeypatch):
    monkeypatch.setattr(review, "load_suspensions", lambda *_: {A:{"code":A,"raw_payload_id":6}})
    cutoff = review._timestamp(DAY+"T23:59:59")
    with sqlite3.connect(":memory:") as conn:
        conn.execute("create table raw_interface_payloads(id integer, inserted_at text)")
        conn.execute("insert into raw_interface_payloads values(6, '2026-11-27 15:59:59')")
        assert A in review._suspensions_at(conn, DAY, cutoff)
        conn.execute("update raw_interface_payloads set inserted_at='2026-11-27 16:00:00'")
        assert not review._suspensions_at(conn, DAY, cutoff)


def test_explicit_misdated_stock_row_is_rejected_independently(sources):
    sources["visible_until"] = DAY+"T20:30:00"
    for row in sources["strength"]["rows"]:
        if row["code"] == B:
            row["trade_date"] = DAYS[-1]
    html,gaps = review.render(sources, WEEKEND)
    assert gaps and "收盘未跌停</td><td>-8.00%" not in html
    assert "收盘未跌停</td><td>+4.00%" in html
