import json
from datetime import date

import pytest

from services.fund_subscription import collector as c
from tools.fund_subscription import main


def raw_row(code='000001', amount='0.00', inception='2026-01-01', name='基金A'):
    row = [''] * 19
    row[0:7] = [code, name, '公司', '1', '混合型', amount, inception]
    row[10], row[17] = '25/12/01～25/12/31', 'unverified'
    return row


def universe():
    return [raw_row(f'{n:06d}') for n in range(1000)]


def run(root, rows):
    return c.collect('test', root, downloader=lambda _: b'raw', parser=lambda _: rows)


def test_missing_zero_and_share_classes_are_not_collapsed():
    data = c.normalize([raw_row(), raw_row('000002', '--', name='基金C')], date(2026, 9, 7))
    assert len(data) == 2
    assert data[0]['issue_shares_yi'] == '0.00'
    assert data[0]['amount_status'] == 'source_rounded'
    assert data[1]['issue_shares_yi'] is None
    assert all(r['net_subscription_cny'] is None for r in data)


@pytest.mark.parametrize('value', ['NaN', 'Infinity', '-1', 'oops'])
def test_invalid_numbers_fail(value):
    with pytest.raises(ValueError):
        c.normalize([raw_row(amount=value)], date(2026, 9, 7))


def test_duplicates_schema_and_future_date_fail():
    for rows in [[raw_row(), raw_row()], [raw_row()[:18]], [raw_row(inception='2099-01-01')]]:
        with pytest.raises(ValueError):
            c.normalize(rows, date(2026, 9, 7))


def test_payload_pagination_and_wrapper():
    # The parser must validate the source's declared total, even with valid JSON.
    payload = dict(datas=[raw_row()], record=1, pages=1, curpage=1)
    wrap = lambda obj: ('var newfunddata=' + json.dumps(obj) + ';').encode()
    assert c.parse_payload(wrap(payload)) == payload['datas']
    for key, value in [('record', 2), ('pages', 2), ('curpage', 2), ('datas', [])]:
        with pytest.raises(ValueError):
            c.parse_payload(wrap(dict(payload, **{key: value})))
    with pytest.raises(ValueError):
        c.parse_payload(b'<html>login required</html>')


def test_first_baseline_not_new_and_rerun_idempotent(tmp_path):
    first = run(tmp_path, universe())
    assert first['changes']['baseline_created']
    assert first['changes']['added_codes'] == []
    second = run(tmp_path, universe())
    assert second['changes'] == dict(baseline_created=False, added_codes=[], changed_codes=[], removed_codes=[])
    assert second['snapshot_path'] != first['snapshot_path']
    assert second['coverage_status'] == 'partial'
    assert second['total_net_subscription_cny'] is None


def test_failure_preserves_prior_and_is_audited(tmp_path):
    run(tmp_path, universe())
    before = (tmp_path / 'latest_success.json').read_bytes()
    def fail(_):
        raise TimeoutError('offline')
    result = c.collect('test', tmp_path, downloader=fail)
    assert result['collection_status'] == 'source_failed'
    assert len(result['attempts']) == 2
    assert result['fallback_preserved']
    assert (tmp_path / 'latest_success.json').read_bytes() == before
    assert json.loads((tmp_path / 'latest_attempt.json').read_text())['collection_status'] == 'source_failed'


def test_disappearing_code_rejects_even_large_valid_list(tmp_path):
    run(tmp_path, universe())
    before = (tmp_path / 'latest_success.json').read_bytes()
    result = run(tmp_path, universe()[1:] + [raw_row('002000')])
    assert result['collection_status'] == 'source_failed'
    assert result['candidate_changes']['removed_codes'] == ['000000']
    assert (tmp_path / 'latest_success.json').read_bytes() == before


def test_changed_amount_and_new_code(tmp_path):
    run(tmp_path, universe())
    rows = universe() + [raw_row('002000')]
    rows[1][5] = '2.89'
    result = run(tmp_path, rows)
    assert result['changes']['added_codes'] == ['002000']
    assert result['changes']['changed_codes'] == ['000001']


def test_corrupt_baseline_cannot_be_silently_replaced(tmp_path):
    first = run(tmp_path, universe())
    from pathlib import Path
    Path(first['snapshot_path']).write_text('{}')
    result = run(tmp_path, universe())
    assert result['collection_status'] == 'source_failed'
    assert 'baseline_hash_mismatch' in result['error']


def test_cli_requires_attribution_and_failure_exit(monkeypatch):
    with pytest.raises(SystemExit):
        main(['collect'])
    monkeypatch.setattr('tools.fund_subscription.collect', lambda _: {'collection_status': 'source_failed'})
    assert main(['collect', '--input-by', 'test']) == 2


def test_evidence_archiving_dedup_and_unverified(tmp_path):
    args = ('https://www.sse.com.cn/example.pdf', '公告', 'test')
    a = c.archive_evidence(*args, root=tmp_path, downloader=lambda _: b'%PDF-1.4 fake sample')
    b = c.archive_evidence(*args, root=tmp_path, downloader=lambda _: b'%PDF-1.4 fake sample')
    assert a['file'] == b['file']
    assert a['verification_status'] == 'downloaded_unverified'
    assert len(list((tmp_path / 'evidence').glob('*/*.json'))) == 2
    with pytest.raises(ValueError):
        c.archive_evidence('https://www.sse.com.cn.evil.test/x', 'x', 'test', root=tmp_path)


def test_blank_attribution_refused(tmp_path):
    with pytest.raises(ValueError):
        c.collect(' ', tmp_path)


def test_known_fields_cannot_regress_to_missing(tmp_path):
    run(tmp_path, universe())
    before = (tmp_path / 'latest_success.json').read_bytes()
    rows = universe()
    rows[0][5] = '--'
    rows[1][6] = '--'
    result = run(tmp_path, rows)
    assert result['collection_status'] == 'source_failed'
    assert result['regressed_codes'] == ['000000', '000001']
    assert (tmp_path / 'latest_success.json').read_bytes() == before


def test_csv_disk_failure_cannot_report_success(tmp_path, monkeypatch):
    from pathlib import Path
    original = Path.write_text
    def fail_csv(path, *args, **kwargs):
        if path.name == 'funds.csv':
            raise OSError('disk full')
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'write_text', fail_csv)
    result = run(tmp_path, universe())
    assert result['collection_status'] == 'source_failed'
    assert 'disk full' in result['error']
    assert not (tmp_path / 'latest_success.json').exists()


@pytest.mark.parametrize('corrupt', [True, False])
def test_evidence_missing_or_corrupt_file_is_restored(tmp_path, corrupt):
    from pathlib import Path
    args = ('https://www.sse.com.cn/example.pdf', '公告', 'test')
    raw = b'%PDF-1.4 sample'
    first = c.archive_evidence(*args, root=tmp_path, downloader=lambda _: raw)
    file = Path(first['file'])
    if corrupt:
        file.write_bytes(b'broken')
    else:
        file.unlink()
    second = c.archive_evidence(*args, root=tmp_path, downloader=lambda _: raw)
    assert c.sha(file.read_bytes()) == second['sha256']
    assert second['storage_repaired'] is corrupt
