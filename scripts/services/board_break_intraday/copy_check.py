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
STATEMENT_SEPARATORS = r'[()「」,。;|、·]'
FORMAL_OBSERVATION = re.compile(r'(?<!不)(?<!未)(?:纳入正式观察|(?:已|均|都|全部)入选)')
DUEL_CLAIM = re.compile(r'(?:战胜|击败|胜过|负于|输给|败给|胜(?!负))(?=[\u3400-\u9fff])')
OBSERVATION_WORDING = {'不纳入': r'(?:不|未)纳入', '纳入正式观察': FORMAL_OBSERVATION.pattern,
                       '仅本轮观察': r'仅本轮观察', '证据不足': r'证据不足',
                       '观察判断未核验': r'观察判断未核验'}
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


def _statement_match(value, text):
    parts = [re.escape(part) for part in re.split(STATEMENT_SEPARATORS, _text(value)) if part]
    if not parts:
        return None
    # 可替换短句间的分隔符。时间里的冒号没有参与拆分，仍须精确匹配。
    return next((match for match in re.finditer(r'[()「」,。;|、·:]*'.join(parts), text)
                 if not re.search(r'(?:未|未能|没有|并非|并不)$', text[max(0, match.start()-4):match.start()])), None)


# 只为逐场裁决定义短称，未识别的历史依据仍按原文校验。
_SHORT_REASONS = {
    '行业占优': '行业',
    '走势占优': '走势',
    '承接占优': '承接',
    '量价承接与走势均占优': '承接与走势',
    '量价承接分出高下': '量价承接',
    '窗口走势分出高下': '窗口走势',
    '承接与走势分歧,承接指标全项领先': '承接全项',
    '承接与走势分歧,走势指标全项领先': '走势全项',
    '承接与走势分歧,按截止走势判胜': '截止走势',
}


def _duels(basis):
    """解析已核验的完整对局，保留每条依据对应的方向与对手。"""
    for clause in re.split(r'(?<=\)),(?=胜|负于)', _text(basis)):
        match = re.fullmatch(r'(胜|负于)([^(),]+)\(([^()]+)\)', clause)
        if not match:
            continue
        direction, opponent, reason = match.groups()
        label = ('行业双项' if reason.endswith('中位涨幅与上涨占比均领先')
                 else _SHORT_REASONS.get(reason))
        if label:
            yield direction, opponent, reason, label


def compact_basis(basis):
    for direction, opponent, _, label in _duels(basis):
        return f'{direction}{opponent}（{label}）'
    return basis


def _basis_matches(duels, text):
    matches = []
    for direction, opponent, reason, label in duels:
        action = r'(?:战胜|击败|胜过|胜)' if direction == '胜' else r'(?:负于|输给|败给)'
        opponent_claim = action + re.escape(opponent)
        why = rf'(?:{re.escape(reason)}|{label}(?:领先|占优)?)'
        # 要求两端为分隔符，避免把“未战胜”或带其他对手的陈述截成合法子串。
        claim = rf'(?:{opponent_claim}(?:\({why}\)|[,·|:]{why})|{why}[,·|:]?{opponent_claim})'
        matches.extend(re.finditer(rf'(?:^|(?<=[,。;:·|、\n])){claim}(?=$|[,。;·|、\n])', text))
    return matches


def _rank_claims(row, text, scores, count, covered, offset):
    observation = row['观察']
    stated = {label for label, pattern in OBSERVATION_WORDING.items() if re.search(pattern, text)}
    if stated != {observation}:
        raise ValueError('逐股观察结论遗漏或不符')
    if count == 1:
        return
    if not any(score['losses'] is not None for score in scores):
        raise ValueError('逐股胜负场次缺失')
    basis = re.sub(r'^共\d+胜\d+负[。.]?', '', _text(row['排名依据']))
    duels = list(_duels(basis))
    found = (_basis_matches(duels, text) if duels else
             [_statement_match(clause, text) for clause in re.split(r'\),|。', basis)])
    if basis and not any(found):
        raise ValueError('逐股排名依据遗漏或不符')
    basis_spans = set()
    for match in filter(None, found):
        _cover(basis_spans, *match.span())
        _cover(covered, offset + match.start(), offset + match.end())
    rest = _remainder(text, basis_spans)
    if duels:
        # 新版依据可缩写，但不能在合法短句后夹带另一位对手、反向胜负或别的裁决。
        rest = re.sub(SCORE, ' ', rest)
        rest = re.sub(OBSERVATION_WORDING[observation], ' ', rest)
        rest = re.sub(r'(?:排名|PK)?依据|战绩|观察结论|逐股判断|PK', ' ', rest)
        if re.search(r'[^\s,。;:·|、./()\-]', rest):
            raise ValueError('逐股排名依据遗漏或不符')
    elif DUEL_CLAIM.search(rest):
        raise ValueError('正文附加了未经核验的逐场胜负')


def _first_screen(text, facts, end, covered):
    if facts['时点'] != '09:40' and not facts.get('榜前核验'):
        return
    prefix = text[:end]
    for fact in facts['补充事实']:
        # 标题可以省略，分类、数量、前日观察交集仍逐项核对。
        match = _statement_match(fact.removeprefix('本轮逐股判断为'), prefix)
        # 只在原句明确给出手写日期时，“当日尾盘”才可指代该日尾盘。
        if not match and re.match(r'^\d{4}-\d{2}-\d{2} 手写复盘', fact) and '。尾盘' in fact:
            match = _statement_match(fact.replace('。尾盘', '。当日尾盘'), prefix)
        if not match:
            raise ValueError('开盘对照或观察名单说明未在榜前保留')
        _cover(covered, *match.span())


def _formal_list(text, facts, covered):
    total = facts['汇总'].get('正式观察')
    selected = {_text(row['名称']): row['代码'] for row in facts['PK名次'] if row['观察'] == '纳入正式观察'}
    names = {label: name for name, code in selected.items() for label in (name, code, f'{name}({code})')}
    declarations = r'(?<!尾盘)正式观察(?:名单|对象)(?::|为|是|包括|仅有|如下:?|(?=\n|$))([^。;|!\n]*)'
    for match in re.finditer(declarations, text):
        value = match[1].strip('「」“”.')
        count = re.fullmatch(rf'({INTEGER})(?:只|家|支|个)?', value)
        if count and _number(count[1]) == total:
            _cover(covered, *match.span(1))
            continue
        if total == 0 and value in ('空', '为空', '无', '暂无'):
            continue
        if total is None and re.fullmatch(MISSING, value):
            continue
        labels = re.split(r'[、,／/]+', value)
        if total and len(labels) == total and {names.get(label) for label in labels} == set(selected):
            _cover(covered, *match.span(1))
        else:
            raise ValueError('正式观察名单与逐股核验结论不符')


def _counts(text, totals, covered, *, all_declined):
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
        if label == '正式观察' and expected == 0 and all_declined:
            continue
        if label == '正式观察' and expected == 0 and re.search(
                r'(?:均|皆|全部)?未纳入正式观察|(?:无|暂无|没有)正式观察|正式观察(?:名单)?(?:为空|无)', text):
            continue
        if expected is None and re.search(rf'(?:{alias}).{{0,4}}(?:{MISSING})', text):
            continue
        raise ValueError('摘要数量或未计算状态缺失')


def _assessment_counts(text, rows, covered):
    """只核对完整榜单能逐股复算的观察分类小计。"""
    verdicts = [row.get('观察') for row in rows]
    if not verdicts or any(v not in ('纳入正式观察', '仅本轮观察', '不纳入', '证据不足') for v in verdicts):
        return False
    all_declined = False
    period = r'(?:本轮|本期|本次)?'
    title = rf'{period}(?:结论|判断|逐股判断)'
    prefix = rf'(?:^|[:,。;、|\n])(?:{title}:|【{title}】:?)?{period}'
    suffix = r'(?=$|[,。;、|\n])'
    subtotal = rf'(?P<label>不纳入|证据不足)[:为]?(?P<num>{INTEGER})只'
    unanimous = rf'(?P<num>{INTEGER})只(?:均|全部|都)(?P<label>不纳入(?:正式观察)?|证据不足)'
    for claim, require_all in ((subtotal, False), (unanimous, True)):
        for match in re.finditer(prefix + claim + suffix, text):
            count = _number(match['num'])
            label = match['label'].removesuffix('正式观察')
            if count != verdicts.count(label) or (require_all and count != len(rows)):
                raise ValueError('观察分类数量与逐股结论不符')
            if require_all and match['label'] == '不纳入正式观察':
                all_declined = True
            _cover(covered, *match.span('num'))
            if '逐股判断' in rows[0]:
                _cover(covered, *match.span('label'))
    return all_declined


def _ranks(text, rows, covered):
    if not rows:
        return
    by_name = {row['名称']: row for row in rows}
    if len(by_name) != len(rows):
        raise ValueError('同名股票需要保留原核验明细')
    names = '|'.join(re.escape(name) for name in sorted(by_name, key=len, reverse=True))
    ident = re.compile(rf'(?P<name>{names})(?:\((?P<code>{STOCK_CODE})\)|(?=$|[^\w(]|\d+胜))')
    rank_label = rf'{RANK}(?P<solo>\((?:非并列|无并列)\))?'
    label_first = re.compile(rf'^{rank_label}[:.·|、-]*')
    label_last = re.compile(rf'^[:.·|、-]*{rank_label}')
    bare_score = re.compile(SCORE)
    report = set()
    group = None
    group_headers = set()
    used_headers = set()
    first_rank = None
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
            if heading['tied'] and heading['solo']:
                raise ValueError('PK 并列说明互相冲突')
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
                if first_rank is None:
                    first_rank = begin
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
                if trailing['tied'] and trailing['solo']:
                    raise ValueError('PK 并列说明互相冲突')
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
        if first_rank is None:
            first_rank = begin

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
            if item['code'] != row['代码'] or row['代码'] in report:
                raise ValueError('PK 股票身份重复或不符')
            if rank != (row['名次'], row['并列']):
                raise ValueError('PK 名次或并列关系不符')
            report.add(row['代码'])
            _cover(covered, begin + item.start(), begin + item.end())
            scores = list(bare_score.finditer(content, end))
            if score:
                scores.append(score)
            # 自由撰稿可能把依据另起一行，只认紧邻该股的说明，不能跨到下一只。
            claim_end = begin + len(content)
            if text.startswith(('依据:', '排名依据:', 'PK依据:', '胜', '负于', '战胜', '败给'), offset):
                claim_end = text.find('\n', offset)
                if claim_end < 0:
                    claim_end = len(text)
            _rank_claims(row, text[begin + end:claim_end], scores, len(rows), covered, begin + end)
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
    if re.search(r'(?:非|无)并列', _remainder(text, covered)):
        raise ValueError('PK 并列说明互相冲突或未绑定名次')
    return first_rank


def _gap_sections(text, gaps, rows=()):
    stocks = {
        re.escape(_text(word.split('（', 1)[0]))
        for gap in gaps for word in gap.split() if re.fullmatch(rf'.+（{STOCK_CODE}）', word)
    }
    if rows:
        # 名称是缺口归属的边界，包括本身没有缺口的候选。允许原因换行。
        stocks.update(re.escape(_text(row['名称'])) for row in rows)
        matcher = re.compile('|'.join(sorted(stocks, key=len, reverse=True)))
        starts = [m.start() for m in matcher.finditer(text)]
        return [(a, text[a:b]) for a, b in zip([0, *starts], [*starts, len(text)])]
    stock = re.compile('|'.join(sorted(stocks, key=len, reverse=True))) if stocks else None
    offset = 0
    sections = []
    for line in text.splitlines(keepends=True):
        starts = [match.start() for match in stock.finditer(line)] if stock else []
        points = [0, *starts[1:], len(line)]
        sections.extend((offset + start, line[start:end]) for start, end in zip(points, points[1:]))
        offset += len(line)
    return sections


def _gaps(text, gaps, covered, rows=()):
    sections = _gap_sections(text, gaps, rows)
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
                if rows and re.fullmatch(rf'.+（{STOCK_CODE}）', value):
                    token = re.escape(name) + rf'(?:\(?{re.escape(code)}\)?|(?=$|[^\w(]|\d{{2}}:))'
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


def _supplements(text, facts, covered):
    """按事实核对跨期变化，允许换行、换序及移动说明位置。"""
    for note in facts['补充事实']:
        if note.startswith('本轮逐股判断为'):
            # 全名单已经逐只计数，正文若另写小计，由 _assessment_counts 单独核对。
            continue
        parts = re.split(r'[｜。]', note)
        if '→' in note:
            parts = [s for part in parts for s in re.split(r'、|（(?=共)', part)]
        for part in filter(None, parts):
            value = _text(part).rstrip(')')
            count = re.fullmatch(r'共(\d+)只变化', value)
            if count:
                every = '(?:均|都|全部)?' if int(count[1]) == len(facts['PK名次']) else ''
                pattern = rf'(?:共)?{count[1]}只(?:名次)?{every}(?:有)?变化'
            else:
                tokens = [re.escape(t) for t in re.split(r'[,。;|、()：:\n]', value) if t]
                pattern = r'[,。;|、():\n·]*'.join(tokens)
            match = re.search(r'(?<![未非不\d])' + pattern + r'(?!\d)', text)
            if not match:
                raise ValueError('跨时点变化或观察说明遗漏')
            _cover(covered, *match.span())


def _group_labels(text, rows, anchors, covered):
    """合并结论须能还原每一只的结论，组内每位成员均须相符。"""
    groups = {}
    labels = '不纳入|证据不足|仅本轮观察|纳入正式观察'
    exception = rf'第(\d+)名[:为]?({labels})[,。;|、\n]+其余(\d+)只(?:均|全|都)?({labels})'
    for match in re.finditer(exception, text):
        rank = int(match[1])
        if (sum(row['名次'] == rank for row in rows) != 1 or int(match[3]) != len(rows)-1 or
                any(row['观察'] != (match[2] if row['名次'] == rank else match[4]) for row in rows)):
            raise ValueError('例外对象或数量不符')
        groups.update({row['代码']: row['观察'] for row in rows})
        _cover(covered, *match.span())
    text = _remainder(text, covered)
    common = rf'(?<![不非未])(?:全部|均|全都|都)({labels})'
    for match in re.finditer(common, text):
        if any(row['观察'] != match[1] for row in rows):
            raise ValueError('统一结论与逐股判断不符')
        groups.update({row['代码']: match[1] for row in rows})
        _cover(covered, *match.span())
    title = rf'(?:第?(\d+)[–—~至-](\d+)名[:·|\n]*({labels})|(?:^|\n)【({labels})】(?=\n))'
    headings = list(re.finditer(title, text))
    for i, header in enumerate(headings):
        end = headings[i+1].start() if i+1 < len(headings) else len(text)
        members = [r for start, _, r in anchors if header.end() <= start < end]
        label = header[3] or header[4]
        if not members or any(r['观察'] != label for r in members):
            raise ValueError('分组名次与结论不符')
        if header[1]:
            low, high = int(header[1]), int(header[2])
            expected = [r for r in rows if low <= r['名次'] <= high]
            if (low != min(r['名次'] for r in members) or high != max(r['名次'] for r in members)
                    or len(members) != len(expected) or any(r not in expected for r in members)):
                raise ValueError('分组名次与结论不符')
        groups.update({r['代码']: label for r in members})
        _cover(covered, *header.span())
    return groups


def _judgments(text, rows, covered, gap_spans):
    """用股票身份划分判断范围，不依赖行首、空行、括号或栏目顺序。"""
    by_name = {_text(row['名称']): row for row in rows}
    names = '|'.join(re.escape(name) for name in sorted(by_name, key=len, reverse=True))
    sep = r'[()【】\[\].、:·|,。\n／/—-]*'
    rank = rf'(?P<tie>并列|同列)?(?:第)?(?P<pos>{INTEGER})(?:名|位)?'
    stock = rf'(?P<name>{names}){sep}(?P<code>{STOCK_CODE})'
    anchors = []
    visible = _remainder(text, covered)
    for pattern in (rf'(?<![未非无不\d]){rank}{sep}{stock}', rf'{stock}{sep}{rank}(?!\d|胜|负)'):
        for match in re.finditer(pattern, visible):
            row = by_name[match['name']]
            if match['code'] != row['代码']:
                raise ValueError('PK 股票身份重复或不符')
            if (_number(match['pos']), bool(match['tie'])) != (row['名次'], row['并列']):
                raise ValueError('PK 名次或并列关系不符')
            anchors.append((match.start(), match.end(), row))
            _cover(covered, *match.span())
        visible = _remainder(text, covered)
    if len(anchors) != len(rows) or len({r['代码'] for _, _, r in anchors}) != len(rows):
        raise ValueError('PK 名次缺失')
    anchors.sort()
    visible = _remainder(text, covered | gap_spans)
    if re.search(r'(?:非|无)并列', visible) and any(row['并列'] for row in rows):
        raise ValueError('PK 并列说明互相冲突')
    if re.search(r'(?<!无)(?<!非)并列|同列', visible):
        raise ValueError('未绑定名次的并列声明')
    groups = _group_labels(visible, rows, anchors, covered)
    visible = _remainder(text, covered | gap_spans)
    for i, (_, start, row) in enumerate(anchors):
        end = anchors[i+1][0] if i+1 < len(anchors) else len(text)
        fragment = visible[start:end]
        # 只允许标点与排版差异，不能把别股的判断移过来或把量价方向反写。
        words = re.split(r'[，,。;、:！!?？\s]+', _text(row['逐股判断']))
        why = r'[,。;、:·|\n]*'.join(re.escape(w) for w in words if w)
        reason = re.search(r'(?<![未非不])' + why, fragment)
        if not reason:
            raise ValueError('逐股判断缺失或错配')
        statement = fragment[:reason.start()] + ' ' + fragment[reason.end():]
        if any(name in statement for name in by_name if name != _text(row['名称'])):
            raise ValueError('逐股判断出现其他股票')
        if re.search(r'(?<!未)(?<!不)(?:列入|加入|选入|入选|进入)(?:正式)?观察', statement):
            raise ValueError('逐股观察存在额外声明')
        labels = {k for k, pattern in OBSERVATION_WORDING.items() if re.search(pattern, statement)}
        if row['代码'] in groups:
            labels.add(groups[row['代码']])
        if labels != {row['观察']} or re.search(r'(?:未|非|不)(?:不纳入|证据不足|仅本轮观察)', statement):
            raise ValueError('逐股观察结论遗漏或不符')
        for score in re.finditer(SCORE, fragment):
            if (_number(score['wins']) != row['胜场']
                    or score['losses'] and _number(score['losses']) != row['负场']):
                raise ValueError('PK 胜负场次不符')
            _cover(covered, start + score.start(), start + score.end())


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
    focus = any('逐股判断' in row for row in facts['PK名次'])
    if focus:
        first_rank = None
        _supplements(text, facts, covered)
    else:
        first_rank = _ranks(text, facts['PK名次'], covered)
        _first_screen(text, facts, first_rank, covered)
    all_declined = _assessment_counts(text, facts['PK名次'], covered)
    _counts(_remainder(text, covered), facts['汇总'], covered, all_declined=all_declined)
    _formal_list(text, facts, covered)
    if focus:
        # 榜内可直接说明缺口，核对缺口时不要遮住名次与代码。
        gap_spans = set()
        _gaps(text, facts['数据缺口'], gap_spans, facts['PK名次'])
        _judgments(text, facts['PK名次'], covered, gap_spans)
        covered.update(gap_spans)
    else:
        _gaps(text[:first_rank] if facts.get('榜前核验') else text, facts['数据缺口'], covered)
    clock = facts.get('行业快照')
    if clock and not re.search(rf'行业[^\n。;]{{0,12}}{re.escape(clock)}', text):
        raise ValueError('行业快照时刻缺失或不符')
    environment = facts.get('环境评估')
    if environment:
        label = r'环境(?:评估|结论)?'
        estimates = set(re.findall(rf'(?:【{label}】|{label})[:为是「“]*(?:判断为)?({ENVIRONMENTS})', text))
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
    if facts['数据缺口'] and (GAP_CONFLICT.search(text) or re.search(
            r'缺口[:为]?(?:无|没有|不存在)|(?:数据|同行)完整', text)):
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
    if focus and re.search(rf'第{INTEGER}|居首|居尾|榜尾|排名{INTEGER}|排在{INTEGER}|'
                           r'(?<!未)(?<!不)(?:列入|加入|选入|入选|进入)(?:正式)?观察', unknown):
        raise ValueError('额外名次或正式观察声明')
    rows = facts['PK名次']
    if rows:
        names = '|'.join(re.escape(_text(row['名称'])) for row in rows)
        if re.search(rf'(?:战胜|击败|胜过|负于|输给|败给|胜)(?:{names})', unknown):
            raise ValueError('正文附加了未经核验的逐场胜负')
        leaders = {_text(row['名称']) for row in rows if row['名次'] == 1}
        named_leaders = re.finditer(
            rf'(?:榜首|头名)(?:[:是为由])?(?P<after>{names})|'
            rf'(?P<before>{names})(?:位居|排名|列|居|为|是|登上|并列)?(?:榜首|头名)', unknown,
        )
        if any((match['after'] or match['before']) not in leaders for match in named_leaders):
            raise ValueError('正文与已核验的榜首不符')
    if facts['汇总'].get('正式观察') in (None, 0) and (
            FORMAL_OBSERVATION.search(unknown)
            or re.search(r'正式观察(?:名单|对象)(?:为|是|包括|仅有)(?!空|无|未核实|未确定)(?=[\u3400-\u9fff])', unknown)):
        raise ValueError('正文附加了未核验的正式观察对象')
    for metric in ('量价承接', '上涨分钟成交额占比', '窗口走势', '窗口距高点幅度'):
        if any(metric + '未计算' in gap for gap in facts['数据缺口']) and re.search(
                rf'{metric}(?:数据|指标)?(?:正常|有效|齐全|已核验|已计算|已恢复)', unknown):
            raise ValueError('正文与已核验的数据缺口冲突')
    if NUMBER.search(unknown):
        raise ValueError('正文含未核验的数字或名次')
    return [response]
