"""从事前确认稿的固定题材表解析点名样本。复合题材不拆配个股，简称不补猜。"""
from collections import defaultdict
import re

from analyzers.tracked_theme_members import _outside_notes, numbered_theme_groups, theme_table
from services.course_intraday_universe import _manual_groups, _previous_market


def table_groups(conn, prior, cutoff, entry, selection):
    _, names, by_name, identity = _previous_market(conn, prior, cutoff)
    # 只解析证券列的完整、唯一证券名称。较长名称优先，留存原列以供核对简称和歧义。
    names_pattern = '|'.join(re.escape(n) for n in sorted(by_name, key=lambda n: (-len(n), n)) if n)
    matcher = re.compile(r'(?<![\w])(' + names_pattern + r')(?![\w])')
    explicit_roles = {}
    header = None
    for line in entry['sections']['固定对象跨日反馈'].splitlines():
        if not line.startswith('|'):
            header = None
            continue
        cols = [v.strip() for v in line.strip().strip('|').split('|')]
        if '角色' in cols and '股票' in cols:
            header = cols
        elif header and len(cols)==len(header):
            cell = cols[header.index('股票')]
            for code in re.findall(r'(?<!\d)\d{6}\.(?:SH|SZ|BJ)(?![A-Z])',cell):
                if names.get(code) and names[code] in cell:
                    explicit_roles[code] = cols[header.index('角色')]
    result = {}
    for row in theme_table(entry):
        roles = defaultdict(list)
        for role, cell in row['columns'].items():
            for name in matcher.findall(cell.replace('<br>', ' ')):
                codes = by_name[name]
                if len(codes) == 1 and role not in roles[codes[0]]:
                    roles[codes[0]].append(role)
        if roles:
            result['table:' + row['label']] = dict(name=row['label'], kind='prior_named_table',
                members={c:names[c] for c in sorted(roles)}, role_columns=dict(roles),
                explicit_roles={c:explicit_roles[c] for c in roles if c in explicit_roles},
                source=dict(date=prior, quote=row['quote'], handwritten=selection,
                            identity_sha256=identity['identity_sha256']))
    return result


def earlier_named_groups(conn, prior, cutoff, entry, selection, requests):
    _, _, by_name, identity = _previous_market(conn, prior, cutoff)
    if requests and all(r.get('source') == 'handwritten_theme_heading' for r in requests):
        # 保留整组原称，不把复合标题下的个股拆配给某个分支，或冒充官方全成分。
        accepted = {r['quote'] for r in requests}
        result = {}
        for row in numbered_theme_groups(entry):
            if row['quote'] not in accepted:
                continue
            members = {}
            for lines in row['columns'].values():
                for line in lines:
                    for name in re.findall(r'\*\*([^*]+)\*\*', _outside_notes(line)):
                        codes = by_name.get(name.strip(), [])
                        if len(codes) == 1:
                            members[codes[0]] = name.strip()
            if members:
                key = 'named:' + row['name']
                result[key] = {
                    'name': row['name'], 'kind': 'named_core_and_peers', 'members': members,
                    'source': {'date': prior, 'handwritten': selection, 'quote': row['quote'],
                               'columns': row['columns'], 'identity_sha256': identity['identity_sha256']},
                }
        return result
    groups = _manual_groups(entry['sections']['固定对象跨日反馈'], by_name, {r['requested'] for r in requests})
    result = {}
    for label, names in groups.items():
        if label not in {r['requested'] for r in requests}:
            continue
        members = {by_name[n][0]:n for n in names if len(by_name[n])==1}
        if members:
            result['named:'+label] = dict(name=label,kind='named_core_and_peers',members=members,
                source=dict(date=prior,handwritten=selection,identity_sha256=identity['identity_sha256']))
    return result
