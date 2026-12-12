"""核对独立撰写的正文中的数量、PK 排名和缺口。"""
import re
from unicodedata import normalize


INTEGER = r'(?:\d+|[零〇一二两三四五六七八九十百]+)'
STOCK_CODE = r'\d{6}\.(?:SH|SZ|BJ)'
NUMBER = re.compile(r'\d|百分之[零〇一二两三四五六七八九十百]+|'
                    r'[零〇一二两三四五六七八九十百]+(?:只|家|场|根|个股|支|胜|负|%|名|位)')
RANK = rf'(?:(?P<tied>并列|同列))?(?:第(?P<rank>{INTEGER})(?:名|位)?|(?P<order>\d+)[.)、])'
SCORE = rf'(?P<wins>{INTEGER})胜(?:[,，、/·]?(?P<losses>{INTEGER})负)?'
UNSAFE = re.compile(r'https?[:：]|[<>@]|\]\(|\{\{|买入|卖出|建仓|加仓|目标价|必涨')
CONFLICT = re.compile(r'并非|不是|实际(?:上)?(?:第|排)|位列|屈居|夺冠|冠军|亚军|季军')
ENVIRONMENTS = r'证据不足|不适合|适合|谨慎'
GAP_CONFLICT = re.compile(r'没有(?:任何)?(?:数据)?缺口|无(?:数据)?缺口|数据齐全|证据齐全|'
                          r'(?:数据|证据|缺口)(?:现|均|已经|均已|已)?(?:补齐|恢复|修复)')
COUNT_LABELS = {
    '数值候选': r'(?:数值)?候选(?:个股|股|总数|数)?',
    '初筛通过': r'(?:已)?(?:通过|入围)(?:数值)?初筛|初筛(?:通过|入围)',
    '已核验排除': r'(?:已核验|已)?(?:排除|剔除)(?:股)?',
    '待核': r'待核(?:验)?(?:对象|股票)?',
    '正式观察': r'正式观察(?:名单|对象|数)?',
    'PK场次': r'PK(?:场次|状态)?(?::)?(?:已完成|完成)?\(?(?:共)?',
}
MISSING = r'未计算|未核全|未确认|未核实|待确认|无法确认|无法计算|未定|待核|未出'
COMPARISON_GAP = (
    rf'(?P<num>{INTEGER})只(?:股票|个股)?(?:仍)?(?:缺(?:少|乏)?|无)可比(?:的|同源)?分钟',
    rf'(?:缺(?:少|乏)?|无)可比(?:的|同源)?分钟(?:的)?(?:股票|个股)?(?:数)?[:为共合计]*(?P<num>{INTEGER})只?',
)


def _text(value):
    return re.sub(r'[\t *_`#]', '', normalize('NFKC', value)).replace('->', '→')


def _number(word):
    if word.isascii():
        return int(word)
    digits = '零一二三四五六七八九'
    units = {'百': 100, '十': 10}
    word = word.replace('〇', '零').replace('两', '二')
    rendered, digit = 0, None
    for char in word:
        if char in units:
            rendered += (1 if digit is None else digit) * units[char]
            digit = None
        else:
            digit = digits.index(char)
    return rendered + (digit or 0)


def _cover(covered, start, end):
    covered.update(range(start, end))


def _remainder(text, covered):
    return ''.join(' ' if i in covered else char for i, char in enumerate(text))


def _counts(text, totals, covered):
    for label, alias in COUNT_LABELS.items():
        expected = totals.get(label)
        unit = '场' if label == 'PK场次' else r'(?:只|家|支|个)'
        count = rf'(?P<num>{INTEGER})(?:{unit}|(?=[|、,。;!\n]|$))'
        patterns = (
            rf'(?:{alias})(?:[:=]|为|有|共|剩|选入|纳入|通过)?{count}',
            rf'(?P<num>{INTEGER}){unit}(?:股票|个股)?(?:进入|纳入|是|为)?(?:{alias})',
        )
        found = False
        for pattern in patterns:
            for match in re.finditer(pattern, text):
                if re.search(r'(?:并无|没有|并未|未曾|不曾)$', text[max(0, match.start() - 4):match.start()]):
                    raise ValueError('正文颠倒了核验数量')
                if expected is None or _number(match['num']) != expected:
                    raise ValueError('数量与扫描结果不符')
                found = True
                _cover(covered, *match.span('num'))
        if found or label not in totals or label == 'PK场次':
            continue
        if label == '正式观察' and expected == 0 and re.search(
                r'(?:均|皆|全部)?未纳入正式观察|(?:无|暂无|没有)正式观察|正式观察(?:名单)?(?:为空|无)', text):
            continue
        if expected is None and re.search(rf'(?:{alias}).{{0,4}}(?:{MISSING})', text):
            continue
        raise ValueError('摘要数量或未计算状态缺失')


def _ranks(text, rows, covered):
    if not rows:
        return
    by_name = {row['名称']: row for row in rows}
    if len(by_name) != len(rows):
        raise ValueError('同名股票需要保留原核验明细')
    names = '|'.join(re.escape(name) for name in sorted(by_name, key=len, reverse=True))
    ident = re.compile(rf'(?P<name>{names})(?:\((?P<code>{STOCK_CODE})\)|(?=$|[^\w(]|\d+胜))')
    label_first = re.compile(rf'^{RANK}[:.·|、-]*')
    label_last = re.compile(rf'^[:.·|、-]*{RANK}')
    bare_score = re.compile(SCORE)
    report = set()
    group = None
    group_headers = set()
    used_headers = set()
    offset = 0
    for raw in text.splitlines(keepends=True):
        line = raw.rstrip('\n')
        prefix = re.match(r'^[-•]+', line)
        start = prefix.end() if prefix else 0
        content = line[start:]
        begin = offset + start
        offset += len(raw)
        if not content:
            group = None
            continue

        heading = label_first.match(content)
        rank = None
        if heading:
            rank = _number(heading['rank'] or heading['order']), bool(heading['tied'])
            base = heading.end()
            score_in_heading = re.match(rf'^\(({SCORE})\)[:.·|、-]*', content[base:])
            tail = base + (score_in_heading.end() if score_in_heading else 0)
            if tail == len(content):
                eligible = [r for r in rows if (r['名次'], r['并列']) == rank]
                if rank in group_headers or not eligible:
                    raise ValueError('无对应股票的名次')
                if score_in_heading and any(
                    _number(score_in_heading['wins']) != row['胜场']
                    or (score_in_heading['losses'] and _number(score_in_heading['losses']) != row['负场'])
                    for row in eligible
                ):
                    raise ValueError('PK 胜负场次不符')
                group_headers.add(rank)
                group = rank, score_in_heading
                _cover(covered, begin, begin + tail)
                continue
            first = ident.match(content, tail)
            score = score_in_heading
            group = None
        else:
            first = ident.match(content)
            tail = 0
            score = None
        if not first:
            continue
        if not heading:
            trailing = label_last.match(content[first.end():])
            if trailing:
                rank = _number(trailing['rank'] or trailing['order']), bool(trailing['tied'])
                _cover(covered, begin + first.end(), begin + first.end() + trailing.end())
                group = None
            elif group:
                rank, score = group
                used_headers.add(rank)
            else:
                continue
        if heading:
            _cover(covered, begin, begin + tail)

        identities = [first]
        end = first.end()
        if rank[1] and heading:
            while content[end:end + 1] in ('、', ',', '/', '与', '和'):
                other = ident.match(content, end + 1)
                if not other:
                    break
                identities.append(other)
                end = other.end()
        for item in identities:
            row = by_name[item['name']]
            if (item['code'] and item['code'] != row['代码']) or row['代码'] in report:
                raise ValueError('PK 股票身份重复或不符')
            if rank != (row['名次'], row['并列']):
                raise ValueError('PK 名次或并列关系不符')
            report.add(row['代码'])
            _cover(covered, begin + item.start(), begin + item.end())
            scores = list(bare_score.finditer(content, end))
            if score:
                scores.append(score)
            for match in scores:
                if _number(match['wins']) != row['胜场'] or (
                        match['losses'] and _number(match['losses']) != row['负场']):
                    raise ValueError('PK 胜负场次不符')
                if match is not score:
                    _cover(covered, begin + match.start(), begin + match.end())
        if group and all(
            row['代码'] in report for row in rows if (row['名次'], row['并列']) == group[0]
        ):
            group = None
    if len(report) != len(rows) or used_headers != group_headers:
        raise ValueError('PK 名次缺失')


def _gap_sections(text, gaps):
    stocks = {
        re.escape(_text(word.split('（', 1)[0]))
        for gap in gaps for word in gap.split() if re.fullmatch(rf'.+（{STOCK_CODE}）', word)
    }
    stock = re.compile('|'.join(sorted(stocks, key=len, reverse=True))) if stocks else None
    offset = 0
    sections = []
    for line in text.splitlines(keepends=True):
        starts = [match.start() for match in stock.finditer(line)] if stock else []
        points = [0, *starts[1:], len(line)]
        sections.extend((offset + start, line[start:end]) for start, end in zip(points, points[1:]))
        offset += len(line)
    return sections


def _gaps(text, gaps, covered):
    sections = _gap_sections(text, gaps)
    for gap in gaps:
        pieces = re.split(r'[，。；、\s]+', gap)
        matches = None
        for offset, line in sections:
            found = []
            for value in filter(None, pieces):
                if re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
                    continue
                token = re.escape(_text(value))
                if re.fullmatch(r'\d{2}:\d{2}:00', value):
                    token = re.escape(value[:-3]) + r'(?::00)?(?![:\d])'
                elif re.fullmatch(rf'.+（{STOCK_CODE}）', value):
                    name, code = _text(value)[:-1].rsplit('(', 1)
                    token = re.escape(name) + rf'(?:\({re.escape(code)}\)|(?=$|[^\w(]|\d{{2}}:))'
                match = re.search(token, line)
                if not match:
                    break
                found.append(match.span())
            else:
                matches = [(offset + start, offset + end) for start, end in found]
                break
        if matches is None:
            raise ValueError('缺口的对象、指标或原因缺失')
        for start, end in matches:
            _cover(covered, start, end)


def check(envelope, facts, max_bytes):
    if not isinstance(envelope, dict) or envelope.get('status') != 'SUCCESS':
        raise ValueError('生成失败')
    response = envelope.get('response')
    if not isinstance(response, str):
        raise ValueError('正文无效')
    response = response.strip()
    if not response or len(response.encode()) > max_bytes or UNSAFE.search(response):
        raise ValueError('正文为空、过长或含不支持的内容')
    text = _text(response)
    if CONFLICT.search(text):
        raise ValueError('正文含无法核验的否定或冲突')
    covered = set()
    _ranks(text, facts['PK名次'], covered)
    _counts(_remainder(text, covered), facts['汇总'], covered)
    _gaps(text, facts['数据缺口'], covered)
    clock = facts.get('行业快照')
    if clock and not re.search(rf'行业[^\n。;]{{0,12}}{re.escape(clock)}', text):
        raise ValueError('行业快照时刻缺失或不符')
    environment = facts.get('环境评估')
    if environment:
        estimates = set(re.findall(rf'环境(?:评估|结论)?[:为是「“]*(?:判断为)?({ENVIRONMENTS})', text))
        if estimates != {environment}:
            raise ValueError('环境评估缺失或不符')
    if facts['延迟'] and not re.search(r'(?<!无)延迟|错过实时', text):
        raise ValueError('延迟状态缺失')
    pk = facts['PK状态']
    if facts['PK名次'] and re.search(
            r'(?:PK(?:结果|排名|名次)?|排名|名次)[:：]?(?:已|已经|尚|仍|暂|尚未)?'
            r'(?:未计算|未完成|未核验|无效|作废|待确认|待核验|未出|缺失|未确定|未生成|未排名|取消)|'
            r'(?:无|没有|未产生|未进行|未完成|未生成)(?:正式|有效|本轮)?(?:排名|名次|PK(?:排名|名次|结果)?)'
            r'(?!依据|变动|变化|差异|争议|冲突)', text, re.I):
        raise ValueError('已核验的 PK 名次不能写作未计算或无效')
    if not facts['PK名次'] and re.search(r'PK(?:已|全部|均)?完成|(?:排[名行]|名次)(?:已出|揭晓)', text):
        if pk != '已完成':
            raise ValueError('未计算的 PK 状态不能写作已完成')
    if facts['数据缺口'] and GAP_CONFLICT.search(text):
        raise ValueError('缺口状态不符')
    expected = facts.get('跨时点缺可比分钟的股票数')
    comparison = [match for pattern in COMPARISON_GAP for match in re.finditer(pattern, text)]
    if bool(comparison) != bool(expected) or any(_number(m['num']) != expected for m in comparison):
        raise ValueError('跨时点缺口数量不符')
    for match in comparison:
        _cover(covered, *match.span())
    if facts['PK名次']:
        for match in re.finditer(rf'PK[^\n。;]{{0,10}}(?:共|合计)(?P<num>{INTEGER})只', text):
            if _number(match['num']) != len(facts['PK名次']):
                raise ValueError('PK 人数不符')
            _cover(covered, *match.span('num'))
    for value in filter(None, (facts['日期'], facts['时点'], clock, *facts['补充事实'])):
        for match in re.finditer(re.escape(_text(value)), text):
            _cover(covered, *match.span())
    unknown = _remainder(text, covered)
    if NUMBER.search(unknown):
        raise ValueError('正文含未核验的数字或名次')
    return [response]
