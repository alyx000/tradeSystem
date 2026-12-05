"""在行业归属不全时核验板块异动，保留已知样本和可能归属的界限。"""
from statistics import median


def _direction_bounds(known, optional, rules):
    """单方向的区间中位数和同向占比在每种可行归属下都须过原门槛。"""
    available = [value for value in optional if value is not None]
    center = median(known)
    low = high = center
    if available:
        # 以同一最小/最大涨跌代替可选成员，可包住任意子集的中位数而无须枚举。
        low = min(center, median(known + [min(available)] * len(available)))
        high = max(center, median(known + [max(available)] * len(available)))
    bounds = {}
    for direction, sign in (('up', 1), ('down', -1)):
        floor, ceiling = (low, high) if sign == 1 else (-high, -low)
        hits = sum(sign * value > 0 for value in known)
        extra_hits = sum(sign * value > 0 for value in available)
        count = len(known)
        best_ratio = 100 * (hits + extra_hits) / (count + extra_hits)
        worst_ratio = 100 * hits / (count + len(available) - extra_hits)
        if (count + len(available) >= rules['sector_min_members']
                and ceiling >= rules['sector_move_pct'] and best_ratio >= rules['sector_direction_ratio']):
            certain = (len(available) == len(optional) and count >= rules['sector_min_members']
                       and floor >= rules['sector_move_pct'] and worst_ratio >= rules['sector_direction_ratio'])
            bounds[direction] = dict(low=floor, high=ceiling, certain=certain)
    return bounds


def membership_cases(known, optional, rules):
    if len(optional) == 1:
        # 单一证券的归属在冻结日内固定。两条时间序列各自计算连续窗口及去重。
        return {'excluded': _direction_bounds(known, [], rules),
                'included': _direction_bounds(known + optional, [], rules) if optional[0] is not None else {}}
    return {'bounds': _direction_bounds(known, optional, rules)}


def _advance(bounds, sign, market, focused, last):
    low, high = bounds['low'] - sign * market, bounds['high'] - sign * market
    streak = last.get('streak', 0) + 1
    minimum = last.get('min_streak', last.get('streak', 0)) + 1 if bounds['certain'] else 0
    opposite = sign * market < 0
    state = dict(streak=streak, gap=high, opposite=opposite and high >= 1.0)
    if minimum != streak:
        state['min_streak'] = minimum
    reason = None
    certain_opposite = bounds['certain'] and opposite and low >= 1.0
    widened = focused and minimum == streak == 2 and low >= .6 and low - last['gap'] >= .3
    if (certain_opposite and not last.get('opposite')) or widened:
        reason = '逆市' if certain_opposite else '连续两窗分化扩大'
    return state, reason


def select_sectors(analysis, market, focused, previous_state):
    active = set(analysis['active'])
    selected, state = [], {}
    for row in analysis['sectors']:
        name, stats = row['sector'], row['metrics']
        for direction, sign in (('up', 1), ('down', -1)):
            key = f'sector:{name}:{direction}'
            last = previous_state.get(key, {})
            if 'membership_cases' in row:
                cases = row['membership_cases']
                states, reasons = {}, {}
                for case, moves in cases.items():
                    if direction in moves:
                        updated, reason = _advance(moves[direction], sign, market, name in focused,
                                                   last.get('cases', {}).get(case, {}))
                        states[case] = updated
                        if reason:
                            reasons[case] = reason
                if states:
                    state[key] = dict(cases=states)
                if not reasons or len(reasons) != len(cases):
                    continue
                distinct = set(reasons.values())
                reason = next(iter(distinct)) if len(distinct) == 1 else '两种归属均达标'
                streak = min(s.get('min_streak', s['streak']) for s in states.values())
            else:
                if key not in active:
                    continue
                move = sign * stats['median_pct']
                state[key], reason = _advance(dict(low=move, high=move, certain=True),
                                              sign, market, name in focused, last)
                if not reason:
                    continue
                streak = state[key]['streak']
            candidate = dict(name=name, median_pct=stats['median_pct'], gap=sign * (stats['median_pct'] - market),
                             count=stats['count'], up_ratio_pct=stats['up_ratio_pct'], streak=streak, reason=reason)
            if 'membership_cases' in row:
                candidate['unmapped_count'] = row['unmapped_count']
                candidate['membership_reasons'] = reasons
            selected.append(candidate)
    selected.sort(key=lambda item: (-item['gap'], item['name']))
    return selected, state
