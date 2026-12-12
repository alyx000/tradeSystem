"""逐项核对反重力自由撰写的钉钉正文。"""
import re
from unicodedata import normalize


DIGITS = '零一二三四五六七八九'
NUMBER = r'(?:[0-9]+|[零〇一二两三四五六七八九十]+)'
COUNT_LABELS = {
    '数值候选': r'(?:数值)?候选(?:股|总数|数)?',
    '初筛通过': r'(?:已)?(?:通过|入围)(?:数值)?初筛|初筛(?:通过|入围)',
    '已核验排除': r'(?:已核验|已)?(?:排除|剔除)(?:股)?',
    '待核': r'待核(?:验)?(?:对象|股票)?',
    '正式观察': r'正式观察(?:名单|对象|数)?',
    'PK场次': r'PK(?:场次|已完成|完成|共)?',
}
RANK = re.compile(rf'(?P<tied>并列|同列)?(?:第(?P<explicit>{NUMBER})(?:名|位)?|(?P<order>[0-9]+)[.)、])')
SCORE = re.compile(rf'({NUMBER})胜(?:[,，、/·]?(?:({NUMBER})负))?')
STOCK_CODE = re.compile(r'\(?(\d{6}\.(?:SH|SZ|BJ))\)?')
UNCHECKED_NUMBER = re.compile(
    r'\d|[零〇一二两三四五六七八九十百千万]+(?:只|家|个|支|场|根|胜|负|名|位|%|成|倍|点(?:钟)?)'
    r'|(?:第|排名|位列)[零〇一二两三四五六七八九十百千万]+|(?:位居|位列|排名|夺得|拿下)?榜首'
)
OPENING_GAP = re.compile(r'跨时点缺可比分钟的股票数 (\d+) 只')
GAP_STOCK = re.compile(r'^(?:待核|前一交易日尾盘待核)?[　 ]*(.+?)（(\d{6}\.(?:SH|SZ|BJ))）')
UNSAFE = re.compile(r'https?[:：]|[<>@]|\]\(|\{\{|买入|卖出|建议建仓|目标价|必涨')
BASIS_ALIASES = {
    '承接和走势都占优': r'承接.{0,5}走势.{0,6}(?:占优|领先|更强)',
    '分时承接更强': r'(?:分时|量价)?承接(?:指标全项领先|分出高下|占优|更强)',
    '按分时走势判胜': r'(?:按截止走势判胜|走势指标全项领先|窗口走势分出高下)',
}
GAP_ALIASES = {
    '原尾盘批次未通过完整评估，今早不升级为正式符合': (
        r'(?:上一交易日|前一交易日|原)?尾盘.{0,10}(?:评估.{0,8}(?:不全|不完整|未完成|未通过|未核全)|未通过.{0,8}评估)'
        r'.{0,12}(?:未确认|不升级|暂不列入|待确认)'
    ),
    '分钟成交均价与高低价不符': r'(?:分钟)?成交均价(?:与|和)(?:该分钟)?高低价(?:不符|不一致|冲突)|成交均价超出(?:分钟)?高低价(?:区间|范围)?',
}


def _compact(text):
    return re.sub(r'[^\S\n]|[*_`]', '', normalize('NFKC', text)).replace('−', '-')


def _integer(word):
    if word.isascii():
        return int(word)
    word = word.replace('〇', '零').replace('两', '二')
    before, sep, after = word.partition('十')
    if not sep:
        return DIGITS.index(word)
    return (DIGITS.index(before) if before else 1) * 10 + (DIGITS.index(after) if after else 0)


def _cover(covered, start, end):
    covered.update(range(start, end))


def _literals(text, values, covered):
    for value in filter(None, values):
        for match in re.finditer(re.escape(_compact(value)), text):
            _cover(covered, *match.span())


def _verify_counts(text, totals, covered):
    for label, expected in totals.items():
        alias = COUNT_LABELS[label]
        unit = '场' if label == 'PK场次' else r'(?:只|家|个|支)'
        end = rf'(?:{unit}|(?=[|、,，。;；(]))'
        after = r'(?:[:=]|为|有|共|名单为|剩|是|选入|纳入|通过|锁定|保留|记)?'
        patterns = (
            rf'(?:{alias}){after}\(?(?P<n>{NUMBER}){end}',
            rf'(?:{alias})[:=](?P<n>{NUMBER})(?=$|\n)',
            rf'(?P<n>{NUMBER}){unit}(?:股票|个股)?(?:进入|纳入|为|为本次)?(?:{alias})',
        )
        if label == 'PK场次':
            patterns += (rf'PK场次[:=]?(?P<n>{NUMBER})(?=$|\n)',)
        matches = [m for pattern in patterns for m in re.finditer(pattern, text)]
        for match in matches:
            if expected is None or _integer(match['n']) != expected:
                raise ValueError('数量与扫描结果不符')
            _cover(covered, *match.span('n'))
        absent = rf'(?:暂无|没有|无|未设)(?:{alias})|(?:{alias})(?:名单)?(?:为空|空缺|无)'
        if re.search(absent, text):
            if expected != 0:
                raise ValueError('数量被错误表述为零')
            continue
        if matches or label == 'PK场次':
            continue
        if expected == 0 and label == '正式观察' and '未纳入正式观察' in text:
            continue
        missing = r'未计算|未核全|未确认|未核实|待确认|无法确认|无法计算|未定|待核|未出'
        if expected is None and re.search(rf'(?:{alias}).{{0,5}}(?:{missing})', text):
            continue
        raise ValueError('摘要数量或未计算状态缺失')


def _rank_label(match):
    return _integer(match['explicit'] or match['order']), bool(match['tied'])


def _check_score(match, row):
    if _integer(match[1]) != row['胜场'] or (match[2] and _integer(match[2]) != row['负场']):
        raise ValueError('PK 胜负场次不符')


def _verify_ranks(text, rows, covered):
    names = {_compact(row['名称']): row for row in rows}
    reported = {}
    positions = {(row['名次'], row['并列']) for row in rows}
    group = None
    offset = 0
    sorted_names = sorted(names, key=len, reverse=True)
    for line in text.splitlines(keepends=True):
        content = line.strip().lstrip('-•#')
        start = offset + line.index(content)
        offset += len(line)
        heading = RANK.match(content)
        if heading:
            label = _rank_label(heading)
            rest = content[heading.end():].lstrip(':、.·-')
            score_only = SCORE.fullmatch(rest.strip('()'))
            if not rest or score_only:
                if label not in positions:
                    raise ValueError('PK 名次或并列关系不符')
                score_at = start + content.index(score_only[0]) if score_only else None
                group = label, score_only, score_at, (start, start + heading.end())
                continue
        else:
            rest = content
            label = group[0] if group else None
        name = next((name for name in sorted_names if rest.startswith(name)), None)
        if name is None:
            if heading:
                raise ValueError('PK 排名中的股票未通过核验')
            if not content:
                group = None
            continue
        row = names[name]
        rest = rest[len(name):]
        identity = STOCK_CODE.match(rest)
        if identity and identity[1] != row['代码']:
            raise ValueError('股票名称与代码不符')
        if not label:
            suffix = rest[identity.end():] if identity else rest
            suffix = suffix.lstrip(':、,.·-')
            trailing = RANK.match(suffix)
            if trailing is None:
                continue
            label = _rank_label(trailing)
            rank_at = start + content.index(suffix)
            _cover(covered, rank_at, rank_at + trailing.end())
        if row['代码'] in reported or label != (row['名次'], row['并列']):
            raise ValueError('PK 名次、并列关系或身份不符')
        reported[row['代码']] = start
        if heading:
            _cover(covered, start, start + heading.end())
        elif group:
            _cover(covered, *group[3])
            if group[1]:
                _check_score(group[1], row)
                _cover(covered, group[2], group[2] + len(group[1][0]))
        for score in SCORE.finditer(content):
            _check_score(score, row)
            _cover(covered, start + score.start(), start + score.end())
        if identity:
            begin = start + content.index(name) + len(name)
            _cover(covered, begin, begin + identity.end())
    if reported.keys() != {row['代码'] for row in rows}:
        raise ValueError('PK 名次缺失')
    _literals(text, names, covered)
    if len(rows) > 1:
        marks = sorted((reported[row['代码']], row) for row in rows)
        for i, (start, row) in enumerate(marks):
            end = marks[i + 1][0] if i + 1 < len(marks) else len(text)
            block = text[start:end]
            basis = re.sub(r'^共\d+胜\d+负。', '', _compact(row['排名依据']))
            reasons = re.findall(r'\(([^()]+)\)', basis) or [basis]
            alternatives = [BASIS_ALIASES.get(reason, re.escape(reason)) for reason in reasons if reason]
            for reason in reasons:
                if reason.endswith('板块更强'):
                    industry = re.escape(reason.removesuffix('板块更强'))
                    alternatives.append(industry + r'中位涨幅与上涨占比均领先')
            if not any(re.search(pattern, block) for pattern in alternatives):
                raise ValueError('PK 排名依据缺失')
            for opponent, expected in row.get('交手', {}).items():
                subject = re.escape(_compact(opponent))
                win = re.search(rf'(?:胜(?:于|过|了)?|击败|赢(?:过|了)?)[:：]?{subject}', block)
                loss = re.search(rf'(?:负(?:于)?|输给|不敌)[:：]?{subject}', block)
                if win and expected != '胜' or loss and expected != '负':
                    raise ValueError('逐场交手胜负与核验结果不符')
            if row['观察'] != '纳入正式观察' and re.search(r'(?<!不)(?<!未)纳入正式观察', block):
                raise ValueError('逐股观察结论不符')


def _gap_rules(fact, text, covered):
    if fact in GAP_ALIASES:
        return [GAP_ALIASES[fact]]
    rules = []
    for piece in re.split(r'[，。；、\s]+', fact):
        token = _compact(piece)
        if not token or token in ('待核', '前一交易日尾盘待核'):
            continue
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', token):
            _literals(text, (token,), covered)
            continue
        stock = re.fullmatch(r'(.+)\((\d{6}\.(?:SH|SZ|BJ))\)', token)
        if stock:
            rules.append(re.escape(stock[1]) + rf'(?:\({re.escape(stock[2])}\))?')
        elif re.fullmatch(r'\d\d:\d\d(?::00)?', token):
            rules.append(re.escape(token.removesuffix(':00')) + r'(?::00)?')
        elif token.endswith('未计算'):
            rules.append(re.escape(token.removesuffix('未计算')) + r'(?:未计算|无法计算|未能计算|缺失)')
        else:
            rules.append(GAP_ALIASES.get(piece, re.escape(token)))
    return rules


def _verify_gaps(text, gaps, covered):
    stocks = {_compact(match[1]) for fact in gaps if (match := GAP_STOCK.match(fact))}
    stock_pattern = '|'.join(re.escape(name) for name in sorted(stocks, key=len, reverse=True))
    lines = list(re.finditer(r'[^\n;；]+', text))
    for fact in gaps:
        rules = _gap_rules(fact, text, covered)
        stock = GAP_STOCK.match(fact)
        blocks = []
        for line in lines:
            if not stock:
                blocks.append((line.start(), line[0]))
                continue
            names = list(re.finditer(stock_pattern, line[0]))
            for index, name in enumerate(names):
                if name[0] == _compact(stock[1]):
                    stop = names[index + 1].start() if index + 1 < len(names) else len(line[0])
                    blocks.append((line.start() + name.start(), line[0][name.start():stop]))
        for offset, block in blocks:
            matches = [re.search(rule, block) for rule in rules]
            if all(matches):
                for match in matches:
                    _cover(covered, offset + match.start(), offset + match.end())
                break
        else:
            raise ValueError('缺口的对象、指标或原因缺失')


def check(envelope, facts, max_bytes):
    if not isinstance(envelope, dict) or envelope.get('status') != 'SUCCESS':
        raise ValueError('生成失败')
    response = envelope.get('response')
    if not isinstance(response, str):
        raise ValueError('正文无效')
    response = response.strip()
    if not response or len(response.encode()) > max_bytes or UNSAFE.search(response):
        raise ValueError('正文为空、过长或含不支持的内容')
    body = _compact(response)
    covered = set()
    previous = set()
    for fact in facts['补充事实']:
        prior = re.search(r'尾盘正式观察\s*\d+\s*只', fact)
        if prior:
            _literals(body, (prior[0],), previous)
    current = ''.join(' ' if i in previous else char for i, char in enumerate(body))
    covered.update(previous)
    supplementary = facts['补充事实']
    _literals(body, supplementary, covered)
    for fact in supplementary:
        if '｜' in fact and '→' in fact:
            window, rankings = fact.split('｜', 1)
            _literals(body, [window, *rankings.split('、')], covered)
        elif fact.startswith('同源重叠'):
            for clause in re.split(r'[，（]', fact, maxsplit=2):
                _literals(body, (clause.rstrip('）'),), covered)
    _verify_counts(current, facts['汇总'], covered)
    _verify_ranks(body, facts['PK名次'], covered)
    gaps = facts['数据缺口']
    comparison_gap = next((int(match[1]) for gap in gaps if (match := OPENING_GAP.fullmatch(gap))), None)
    _verify_gaps(body, [gap for gap in gaps if not OPENING_GAP.fullmatch(gap)], covered)
    if comparison_gap:
        missing = [
            *re.finditer(rf'(?P<n>{NUMBER})只(?:股票|个股)?(?:缺|缺少|缺失|无)可比分钟', body),
            *re.finditer(rf'缺可比分钟(?:的)?(?:股票|个股)(?:数)?[:=]?(?P<n>{NUMBER})(?:只|(?=$|\n|[|,，。;；]))', body),
        ]
        if not missing or any(_integer(match['n']) != comparison_gap for match in missing):
            raise ValueError('开盘对照的分钟缺口未保留')
        for match in missing:
            _cover(covered, *match.span('n'))
    clock = facts.get('行业快照')
    if clock and not re.search(rf'行业[^\n。;；]{{0,12}}{re.escape(clock)}', body):
        raise ValueError('行业快照时刻缺失或不符')
    _literals(body, (clock, facts['日期'], facts['时点']), covered)
    environment = facts.get('环境评估')
    if environment and environment not in body:
        raise ValueError('环境评估缺失')
    if facts['延迟'] and not re.search(r'延迟|错过实时', body):
        raise ValueError('延迟状态缺失')
    completed = facts['PK状态'] == '已完成'
    if completed and re.search(r'PK(?:排名)?(?:未计算|未完成|作废)|本榜作废', body):
        raise ValueError('PK 状态不符')
    if not completed and re.search(r'PK(?:状态|排名)?[:=]?(?:已完成|完成|已出炉)', body):
        raise ValueError('PK 状态不符')
    if gaps and re.search(r'没有(?:任何)?(?:数据)?缺口|无(?:已知)?(?:数据)?缺口|数据齐全|证据齐全|数据缺口[:：]无', body):
        raise ValueError('缺口状态不符')
    leftover = ''.join(' ' if i in covered else char for i, char in enumerate(body))
    if UNCHECKED_NUMBER.search(leftover):
        raise ValueError('正文含未核验数字')
    return [response]
