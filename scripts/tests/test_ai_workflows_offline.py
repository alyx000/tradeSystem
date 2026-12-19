"""临时目录与伪造进程输出，禁止访问真实调度、模型和业务库。"""
import json
from datetime import datetime
from pathlib import Path

import pytest

import check_ai_workflows as audit
from services.fund_subscription import collector


@pytest.fixture
def archives(tmp_path, monkeypatch):
    monkeypatch.setattr(collector, 'parse_payload', json.loads)

    def record(day, omit=None, missing=None, hour=21, size=1001):
        class Clock(datetime):
            @classmethod
            def now(cls, tz):
                return datetime(2026, 12, day, hour, tzinfo=tz)

        monkeypatch.setattr(collector, 'datetime', Clock)
        rows = []
        for i in range(size):
            if i != omit:
                rows.append([f'{i:06}', '样本', '公司', '', '类别', '' if missing == i else '0',
                             '2026-10-01'] + [''] * 12)
        raw = json.dumps(rows).encode()
        result = collector.collect('test', root=tmp_path, downloader=lambda _: raw, parser=json.loads)
        return Path(result['snapshot_path'])

    record(1)
    return record


def files(root):
    return {p: p.read_bytes() for p in root.rglob('*') if p.is_file()}


def test_two_comparisons_preserve_status_pointers_and_disk(tmp_path, archives):
    archives(2, omit=1)
    archives(3, omit=2, hour=19)
    archives(3, omit=3, missing=4)
    before = files(tmp_path)
    summary, warning = audit.fund_check(tmp_path)
    assert warning and 'source_failed' in summary and 'partial' in summary
    assert '成功基线 2026-12-01' in summary and '000004 issue_shares_yi' in summary
    assert '涉及 2 个日期' in summary
    assert '对照 2026-12-02 候选，新增 1，未见 1，字段变化 1' in summary
    assert files(tmp_path) == before


def test_truncated_source_is_not_an_increment(tmp_path, archives):
    archives(2, size=999)
    with pytest.raises(ValueError, match='行数不足'):
        audit.fund_check(tmp_path)


def test_missing_baseline_and_missing_local_config_are_not_success(tmp_path):
    with pytest.raises(FileNotFoundError):
        audit.fund_check(tmp_path)
    with pytest.raises(ValueError):
        audit.automation_check(tmp_path)
    with pytest.raises(ValueError):
        audit.launch_check(tmp_path, tmp_path)


def test_calendar_order_ignored_but_additional_tick_required():
    slots = [{'Weekday': day, 'Hour': 9, 'Minute': 59} for day in (1, 2)]
    assert audit.schedule({'StartCalendarInterval': slots}) == audit.schedule(
        {'StartCalendarInterval': slots[::-1]})
    assert audit.schedule({'StartInterval': 180, 'StartCalendarInterval': slots[0]}) != (
        audit.schedule({'StartInterval': 180}))


def test_new_baseline_separates_candidates(tmp_path, archives):
    archives(2, omit=1)
    archives(3)
    summary, warning = audit.fund_check(tmp_path)
    assert not warning and '市场覆盖 partial' in summary
    archives(4, omit=2)
    assert '增量未计算' in audit.fund_check(tmp_path)[0]


def test_failed_latest_never_substitutes_old_candidate(tmp_path, archives):
    archives(2, omit=1)
    path = archives(3, omit=2)
    doc = audit.read_json(path)
    doc['error'] = 'ValueError: all_attempts_failed'
    path.write_text(json.dumps(doc))
    message, warning = audit.fund_check(tmp_path)
    assert warning and '增量未计算' in message and '对照' not in message


@pytest.mark.parametrize('bad', ['escape', 'previous', 'latest', 'base', 'date', 'delta', 'pointer', 'source'])
def test_reject_inconsistent_evidence(tmp_path, archives, bad):
    previous = archives(2, omit=1)
    path = archives(3, omit=2)
    if bad == 'escape':
        (tmp_path / 'latest_attempt.json').write_text(json.dumps({'path': '../snapshot.json'}))
    elif bad in ('previous', 'latest'):
        target = path if bad == 'latest' else previous
        (target.parent / 'raw-1.js').write_bytes(b'broken')
    elif bad == 'base':
        (tmp_path / audit.read_json(tmp_path / 'latest_success.json')['path']).write_bytes(b'broken')
    else:
        doc = audit.read_json(path)
        if bad == 'date':
            doc['fetched_at'] = '2026-12-01T21:00:00+08:00'
        elif bad == 'delta':
            doc['candidate_changes']['removed_codes'] = []
        elif bad == 'pointer':
            doc['previous_success'] = None
        else:
            doc['source_url'] = 'other'
        path.write_text(json.dumps(doc))
    with pytest.raises(ValueError):
        audit.fund_check(tmp_path)


@pytest.mark.parametrize('denied', [[], ['write_query'], ['write_query', 'create_table']])
def test_client_deny_never_proves_server_readonly(tmp_path, denied):
    (tmp_path / '.claude').mkdir()
    config = {'args': ['-y', 'mcp-server-sqlite-npx', 'private-path']}
    (tmp_path / '.mcp.json').write_text(json.dumps({'mcpServers': {'sqlite-readonly': config}}))
    deny = ['mcp__sqlite-readonly__' + name for name in denied]
    (tmp_path / '.claude/settings.json').write_text(json.dumps({'permissions': {'deny': deny}}))
    message, warning = audit.mcp_check(tmp_path)
    assert warning and f'{len(denied)}/2' in message
    assert '未证明服务端只读' in message and 'private-path' not in message


def test_only_active_examples_without_prompt_dump(tmp_path):
    for key, status in [('on', 'ACTIVE'), ('paused', 'PAUSED')]:
        (tmp_path / key).mkdir()
        (tmp_path / key / 'automation.toml').write_text(
            f'status="{status}"\nprompt="private-text python3 -B scripts/a.py '
            'python3 /Users/demo/tradeSystem/scripts/b.py scripts/project-python scripts/c.py"')
    message, warning = audit.automation_check(tmp_path)
    assert warning and 'on × 2' in message and 'paused' not in message and 'private-text' not in message


@pytest.mark.parametrize('change', ['none', 'runner', 'clock', 'template', 'missing', 'format'])
def test_launchd_checks_runtime_tree_and_loaded_contract(tmp_path, monkeypatch, change):
    label = audit.PREFIX + 'intraday-monitor'
    installed = tmp_path / (label + '.plist')
    installed.touch()
    runtime = tmp_path / '.worktrees/intraday-monitor-runtime/deploy/launchd' / installed.name
    config = {'Label': label, 'StartInterval': 180, 'StartCalendarInterval': {'Hour': 9, 'Minute': 59},
              'ProgramArguments': ['/runtime/run.sh']}

    def read(path):
        assert path in (installed, runtime)
        if path == runtime and change == 'template':
            return dict(config, StartInterval=300)
        return config

    def local(cmd, **kwargs):
        assert cmd[:2] == ['/bin/launchctl', 'print']
        if change == 'missing':
            raise FileNotFoundError
        if change == 'format':
            return 'unknown format'
        return ('arguments = {\n' + ('/other' if change == 'runner' else '/runtime/run.sh') +
                '\n}\nrun interval = ' + ('300' if change == 'clock' else '180') +
                ' seconds\nstream = com.apple.launchd.calendarinterval\n"Minute" => 59\n"Hour" => 9\n}')

    monkeypatch.setattr(audit, 'read_plist', read)
    monkeypatch.setattr(audit.subprocess, 'check_output', local)
    message, warning = audit.launch_check(tmp_path, tmp_path)
    assert warning == (change != 'none')
    if change in ('format', 'missing'):
        assert '未核验' in message


@pytest.mark.parametrize('text, expected', [('75: EX_TEMPFAIL', 75), ('1', 1), ('0', 0),
                                            ('(never exited)', None), ('75 invalid', None)])
def test_launchd_exit_code_with_symbolic_suffix(tmp_path, monkeypatch, text, expected):
    label = audit.PREFIX + 'daily-leaders'
    (tmp_path / (label + '.plist')).touch()
    config = {'Label': label, 'StartInterval': 180, 'ProgramArguments': ['/runner.sh']}
    monkeypatch.setattr(audit, 'read_plist', lambda _: config)
    output = 'arguments = {\n/runner.sh\n}\nrun interval = 180 seconds\nlast exit code = ' + text + '\n'
    monkeypatch.setattr(audit.subprocess, 'check_output', lambda *a, **kw: output)
    row, = audit.launch_jobs(tmp_path, tmp_path)
    assert row['exit_code'] == expected and row['check'] == '一致'


def test_aggregate_keeps_unknown_and_suppresses_exception_details(monkeypatch, capsys):
    def unavailable(*args):
        raise ValueError('private-exception')

    monkeypatch.setattr(audit, 'mcp_check', unavailable)
    for check in ('automation_check', 'launch_check', 'fund_check'):
        monkeypatch.setattr(audit, check, lambda *args: ('本地核对', True))
    assert audit.main() == 1
    output = capsys.readouterr().out
    assert 'private-exception' not in output and output.count('本地核对') == 3
    monkeypatch.setattr(audit, 'mcp_check', lambda *_: ('待处理', True))
    assert audit.main() == 2
