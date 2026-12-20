from unittest.mock import Mock
from datetime import datetime
import sqlite3
import pytest

from tools import repair_market_session as repair


def test_cross_check_closes_and_duplicate_codes():
    q = dict(ts_code='600001.SH', close=10, low=9, high=11, pre_close=10, pct_chg=0)
    repair.cross_check([q],[q])
    for quotes in ([q,q], [dict(q, close=11)], [dict(q, pct_chg=5)], [dict(q, high=9)]):
        with pytest.raises(ValueError):
            repair.cross_check(quotes, [q])


def test_pair_restores_yaml_on_commit_failure_and_blocks_race(tmp_path):
    path = tmp_path/'post-market.yaml'
    path.write_text('original')
    db = Mock()
    db.commit.side_effect = sqlite3.OperationalError()
    with pytest.raises(sqlite3.OperationalError):
        repair.commit_pair(db, path, b'original','new')
    assert path.read_text() == 'original'
    with pytest.raises(ValueError):
        repair.commit_pair(db, path, b'other','new')
    db.commit.assert_called_once()


@pytest.mark.parametrize("flag", [1,0,None])
def test_next_open_blocks_overwrite(monkeypatch,flag):
    monkeypatch.setattr(repair.limit_down_touch,'closed_session',lambda *args: None)
    conn = Mock()
    conn.execute.return_value.fetchone.return_value = (flag,) if flag is not None else None
    now = datetime.fromisoformat('2026-12-19T10:00:00+08:00')
    if flag == 0:
        repair.check_window(conn,'2026-12-18',now)
    else:
        with pytest.raises(ValueError):
            repair.check_window(conn,'2026-12-18',now)


def test_repair_preserves_first_observation(monkeypatch):
    day = '2026-12-18'
    monkeypatch.setattr(repair.timing, 'archive_fact',lambda *_: dict(status='verified',count=6))
    with sqlite3.connect(':memory:') as conn:
        conn.row_factory=sqlite3.Row
        conn.execute('CREATE TABLE market_timing_signal (trade_date,index_code,advance,decline,limit_down_count,fractal_json,updated_at)')
        conn.execute("INSERT INTO market_timing_signal VALUES(?, 'A',1,2,NULL,?,NULL)",(day,'{"pivot":12}'))
        repair.refresh_timing(conn, day, dict(advance=8,decline=4))
        row=dict(conn.execute('SELECT * FROM market_timing_signal').fetchone())
        assert (row['advance'],row['decline'],row['limit_down_count']) == (8,4,6)
        assert repair.timing.recorded_row(row,day)['count'] is None
        assert repair.json.loads(row['fractal_json'])['pivot']==12


def test_supplement_only_one_day(tmp_path, monkeypatch):
    from services import top20_feedback_report
    from services.new_high import repo
    from cli import new_high
    day = '2026-12-18'
    monkeypatch.setattr(repair,'get_readonly_connection',lambda _:sqlite3.connect(':memory:'))
    monkeypatch.setattr(repair,'check_window',lambda *_:None)
    monkeypatch.setattr(repair,'verified_previous_session',lambda *_:'2026-12-17')
    feedback = Mock(return_value=dict(status='complete'))
    new = Mock(return_value=dict(status='ok'))
    monkeypatch.setattr(top20_feedback_report,'run_report', feedback)
    monkeypatch.setattr(new_high, 'run_for_post', new)
    for tail in ['2026-12-16','2026-12-17']:
        monkeypatch.setattr(repo,'get_latest_stats_date',lambda _:tail)
        monkeypatch.setattr(repo,'get_latest_watermark_date',lambda _:tail)
        if tail == '2026-12-16':
            with pytest.raises(ValueError):
                repair.supplement(day, None, tmp_path, 'USER')
            new.assert_not_called()
            feedback.assert_not_called()
        else:
            assert repair.supplement(day, 'source', tmp_path, 'USER')['status']=='complete'
            feedback.assert_called_once_with(day,'USER',registry='source',root=repair.ROOT,collect_history=False)
            new.assert_called_once_with({},day,registry='source')
