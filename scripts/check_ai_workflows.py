"""只读复核本机 AI 工作流。只打印摘要，不加载调度器、不启动 MCP、不调用采集入口。"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tomllib
from datetime import datetime
from pathlib import Path

from services.fund_subscription import collector

ROOT = Path(__file__).resolve().parents[1]
PREFIX = 'com.alyx.tradesystem.'
REGRESSION = 'ValueError: listing_coverage_regression'


def read_json(path):
    return json.loads(path.read_bytes())


def checked_path(root, name):
    path = (root / name).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError('路径超出归档')
    return path


def snapshot(root, name):
    path = checked_path(root, name)
    if path.name != 'snapshot.json' or path.parents[2] != root.resolve():
        raise ValueError('快照层级异常')
    doc = read_json(path)
    stamp = datetime.fromisoformat(doc['fetched_at'])
    if (stamp.tzinfo is None or stamp.astimezone(collector.CST).date().isoformat() != path.parent.parent.name
            or doc['source_url'] != collector.URL or doc['coverage_status'] != 'partial'):
        raise ValueError('快照日期或来源不一致')
    return stamp.astimezone(collector.CST), doc


def replay_candidate(root, name, doc, baseline, pointer):
    if (doc['previous_success'] != pointer or doc['collection_status'] != 'source_failed'
            or doc['error'] != REGRESSION):
        raise ValueError('候选与正式基线不匹配')
    attempt, = [a for a in doc['attempts'] if a['status'] == 'success']
    if attempt['attempt'] not in (1, 2):
        raise ValueError('采集轮次异常')
    folder = checked_path(root, name).parent
    raw = checked_path(folder, f"raw-{attempt['attempt']}.js").read_bytes()
    if collector.sha(raw) != attempt['sha256']:
        raise ValueError('原始文件校验失败')
    day = datetime.fromisoformat(doc['fetched_at']).astimezone(collector.CST).date()
    rows = collector.normalize(collector.parse_payload(raw), day)
    delta = collector.changes(baseline, rows)
    before = {r['fund_code']: r for r in baseline}
    missing = {}
    for row in rows:
        code = row['fund_code']
        if code in before:
            for field in ('issue_shares_yi', 'inception_date'):
                if before[code][field] is not None and row[field] is None:
                    missing.setdefault(code, []).append(field)
    if len(rows) < 1000:
        raise ValueError('候选行数不足，不能作增量比较')
    if (delta != doc['candidate_changes'] or sorted(missing) != doc['regressed_codes']
            or not (delta['removed_codes'] or missing)):
        raise ValueError('候选重算与回执不一致')
    return rows, missing


def fund_check(root):
    root = root.resolve()
    latest = read_json(root / 'latest_attempt.json')
    stamp, doc = snapshot(root, latest['path'])
    status = doc['collection_status']
    if latest['collection_status'] != status:
        raise ValueError('尝试指针状态不一致')
    base, pointer = collector.read_baseline(root)
    if not pointer or len(base) < 1000 or len({row['fund_code'] for row in base}) != len(base):
        raise ValueError('无有效成功基线')
    base_stamp, _ = snapshot(root, pointer['path'])
    summary = f"{stamp.date()} {status}，市场覆盖 partial，成功基线 {base_stamp.date()}"
    if status == 'success':
        if latest['path'] != pointer['path']:
            raise ValueError('成功指针不一致')
        return summary, False
    if status != 'source_failed' or stamp <= base_stamp:
        raise ValueError('尝试状态或时间异常')
    if doc.get('error') != REGRESSION:
        return summary + '，本次未通过采集校验，增量未计算', True
    current, missing = replay_candidate(root, latest['path'], doc, base, pointer)
    delta = doc['candidate_changes']
    summary += (f"。候选 {len(current)} 条，相对基线新增 {len(delta['added_codes'])}，"
                f"未见 {len(delta['removed_codes'])}，字段退化 {len(missing)} 条")
    if missing:
        summary += '（' + '、'.join(f"{code} {'/'.join(fields)}"
                                  for code, fields in list(missing.items())[:5]) + '）'
    # 以回执时间排序。同日重跑不充当前日，跨基线不比较，不回写任何指针。
    choices = []
    for path in root.glob('????-??-??/*/snapshot.json'):
        day = path.parent.parent.name
        if not base_stamp.date().isoformat() <= day < stamp.date().isoformat():
            continue
        when, old = snapshot(root, path)
        if when > base_stamp and old.get('error') == REGRESSION and old.get('previous_success') == pointer:
            choices.append((when, path, old))
    # 统计只计不同日期，避免同日多轮尝试抬高复发次数。中间缺日不推断连续。
    days = {when.date() for when, _, _ in choices} | {stamp.date()}
    summary += f'。同基线覆盖退化回执涉及 {len(days)} 个日期'
    if not choices:
        return summary + '。无同基线前期候选，增量未计算', True
    when, path, old = max(choices, key=lambda x: x[0])
    if sum(item[0] == when for item in choices) != 1:
        raise ValueError('前期回执时间不唯一')
    previous, _ = replay_candidate(root, path, old, base, pointer)
    diff = collector.changes(previous, current)
    summary += (f"。对照 {when.date()} 候选，新增 {len(diff['added_codes'])}，"
                f"未见 {len(diff['removed_codes'])}，字段变化 {len(diff['changed_codes'])}")
    return summary, True


def mcp_check(repo):
    servers = read_json(repo / '.mcp.json')['mcpServers']
    spec = servers.get('sqlite-readonly')
    if spec is None:
        return '项目未声明 sqlite-readonly，实际权限未核验', True
    deny = read_json(repo / '.claude/settings.json').get('permissions', {}).get('deny', [])
    tools = ('write_query', 'create_table')
    count = sum('mcp__sqlite-readonly__' + name in deny for name in tools)
    known = any(arg.split('@')[0] == 'mcp-server-sqlite-npx' for arg in spec.get('args', []))
    detail = '已知可写包，未证明服务端只读' if known else '服务实现待复核'
    return f'{detail}。Claude 项目显式拒绝 {count}/2 个写工具，未启动服务', True


def automation_check(directory):
    paths = sorted(directory.glob('*/automation.toml'))
    if not paths:
        raise ValueError('未发现自动化配置')
    affected = {}
    active = 0
    for path in paths:
        task = tomllib.loads(path.read_text(encoding='utf-8'))
        if task['status'] != 'ACTIVE':
            continue
        active += 1
        matches = re.findall(r'\bpython3\s+(?:-B\s+)?(?:\S*/tradeSystem/)?scripts/\S+\.py\b',
                             task['prompt'])
        if matches:
            affected[path.parent.name] = len(matches)
    detail = '、'.join(f'{name} × {count}' for name, count in affected.items())
    return f'启用 {active} 项，旧 Python 示例 {sum(affected.values())} 处。{detail}', bool(affected)


def read_plist(path):
    # 部分 macOS plist 含非标准 XML 注释，按系统原生语义解析，只输出到管道。
    return json.loads(subprocess.check_output(
        ['/usr/bin/plutil', '-convert', 'json', '-o', '-', str(path)], timeout=2, stderr=subprocess.DEVNULL))


def schedule(data):
    times = data.get('StartCalendarInterval', [])
    if isinstance(times, dict):
        times = [times]
    return data.get('StartInterval'), sorted(tuple(sorted(slot.items())) for slot in times)


def loaded_schedule(output):
    interval = re.search(r'run interval = (\d+) seconds', output)
    slots = []
    for block in output.split('stream = com.apple.launchd.calendarinterval')[1:]:
        fields = re.findall(r'"(Hour|Minute|Weekday|Day|Month)" => (\d+)', block.split('}', 1)[0])
        if not fields:
            raise ValueError('无法识别已加载的日历时钟')
        slots.append({key: int(value) for key, value in fields})
    if not interval and not slots:
        raise ValueError('未识别运行时钟')
    return schedule({'StartInterval': int(interval[1]) if interval else None,
                     'StartCalendarInterval': slots})


def loaded_arguments(output):
    match = re.search(r'^\s*arguments = \{\s*\n(.*?)^\s*\}\s*$', output, re.M | re.S)
    if not match:
        raise ValueError('无法识别已加载的入口')
    return [line.strip() for line in match[1].splitlines() if line.strip()]


def launch_jobs(repo, directory, *, only=None):
    """只保留任务名和可公开的核验结果，不回传参数、环境或日志。"""
    rows = []
    for path in sorted(directory.glob(PREFIX + '*.plist')):
        label = path.stem
        if only and label != PREFIX + only:
            continue
        row = dict(name=label[len(PREFIX):], check='未核验', state='未核验', exit_code=None)
        rows.append(row)
        worktree = repo / '.worktrees/intraday-monitor-runtime' if label == PREFIX + 'intraday-monitor' else repo
        try:
            installed = read_plist(path)
            template = read_plist(worktree / 'deploy/launchd' / path.name)
            if (installed['Label'] != label or template['Label'] != label
                    or installed['ProgramArguments'] != template['ProgramArguments']
                    or schedule(installed) != schedule(template)):
                row['check'] = '模板差异'
                continue
            output = subprocess.check_output(
                ['/bin/launchctl', 'print', f'gui/{os.getuid()}/{label}'],
                text=True, stderr=subprocess.DEVNULL, timeout=2)
            if loaded_arguments(output) != installed['ProgramArguments']:
                row['check'] = '加载入口差异'
            elif loaded_schedule(output) != schedule(installed):
                row['check'] = '加载时钟差异'
            else:
                row['check'] = '一致'
            state = re.search(r"^\s*state = (.+)$", output, re.M)
            # launchctl 会把部分退出码打印为 “75: EX_TEMPFAIL”，未运行仍为未知。
            last = re.search(r'^[ \t]*last exit code = (-?\d+)(?::[ \t]*EX_[A-Z_]+)?[ \t]*$', output, re.MULTILINE)
            if state:
                row['state'] = {'running': '运行中', 'not running': '空闲',
                                'waiting': '等待'}.get(state[1].strip(), '未核验')
            if last:
                row['exit_code'] = int(last[1])
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return rows


def launch_check(repo, directory):
    jobs = launch_jobs(repo, directory)
    if not jobs:
        raise ValueError('未发现项目调度配置')
    issues = [PREFIX + row['name'] + ' ' + row['check'] for row in jobs if row['check'] != '一致']
    return f'已安装 {len(jobs)} 项，入口与时钟核对通过 {len(jobs)-len(issues)} 项。' + '、'.join(issues), bool(issues)


def main():
    home = Path.home()
    checks = [
        ('MCP', mcp_check, (ROOT,)),
        ('Codex', automation_check, (home / '.codex/automations',)),
        ('launchd', launch_check, (ROOT, home / 'Library/LaunchAgents')),
        ('公募', fund_check, (collector.ROOT,)),
    ]
    result = 0
    for name, check, args in checks:
        try:
            message, attention = check(*args)
            print(f"[{'待处理' if attention else '核对通过'}] {name}　{message}", flush=True)
            if attention and result == 0:
                result = 2
        except Exception as exc:
            # 不打印异常原文，避免暴露配置或来源内容。
            print(f'[未核验] {name}　{type(exc).__name__}，检查本地文件与证据完整性', flush=True)
            result = 1
    return result


if __name__ == '__main__':
    raise SystemExit(main())
