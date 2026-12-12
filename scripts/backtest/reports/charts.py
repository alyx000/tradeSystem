"""不依赖脚本、网络或字体文件的 SVG。空值断线，鼠标和键盘均可查表。"""

from __future__ import annotations

from math import ceil, floor, log10

from .formatting import e, pct

TEAL = "#007570"
INK = "#283b64"
BRICK = "#bd512f"


def _chart(title, width, height, parts):
    return (
        f'<div class="chart" tabindex="0"><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'role="img" aria-label="{e(title)}"><title>{e(title)}</title>'
        + "".join(parts)
        + "</svg></div>"
    )


def _line(x, y, x2, y2, stroke="#dde4e6", w=1):
    return f'<line x1="{x:.1f}" y1="{y:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="{stroke}" stroke-width="{w}"/>'


def _label(x, y, v, align="end", color="#526576"):
    return f'<text x="{x:.1f}" y="{y:.1f}" text-anchor="{align}" fill="{color}">{e(v)}</text>'


def series(equity, capital, drawdown=False):
    if not equity:
        return ""
    keys = (
        [("drawdown", "回撤", BRICK)]
        if drawdown
        else [("nav", "组合", TEAL), ("benchmark", "上证指数", INK)]
    )
    keys = [k for k in keys if any(r.get(k[0]) is not None for r in equity)]
    values = []
    for k, name, color in keys:
        values.append(
            [0.0]
            + [
                None if r.get(k) is None else r[k] if drawdown else r[k] / capital - 1
                for r in equity
            ]
        )
    if not values:
        return '<p class="note">无有效净值。</p>'
    days = ["期初", *[r["day"] for r in equity]]
    lo = min(v for vs in values for v in vs if v is not None)
    hi = max(v for vs in values for v in vs if v is not None)
    width, height = 920, 204 if drawdown else 306
    left, right, top, bottom = 80, width - 38, 36, height - 36
    scale = max(hi - lo, 0.001)
    # 以零为精确锚点，避免任意等分刻度紧邻零线造成错误读数。
    target = scale / (3 if drawdown else 5)
    base = 10 ** floor(log10(target))
    step = base * min(
        (1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10), key=lambda x: abs(x * base - target)
    )
    first, last = floor(lo / step), ceil(hi / step)
    if first == last:
        first, last = -1, 0 if drawdown else 1
    lo, hi = (first - 0.13) * step, (last + 0.13) * step

    def x(i):
        return left + (right - left) * i / (len(days) - 1)

    def y(v):
        return top + (bottom - top) * (hi - v) / (hi - lo)

    parts = []
    digits = 1 if round(step * 1000, 6).is_integer() else 2
    for j in range(first, last + 1):
        v = j * step
        parts.extend(
            [
                _line(left, y(v), right, y(v), "#99aeb7" if not j else "#dde4e6"),
                _label(left - 9, y(v) + 4, pct(v, digits)),
            ]
        )
    stride = max(1, (len(days) + 7) // 8)
    for i, day in enumerate(days):
        if i == len(days) - 1 or (i % stride == 0 and i + stride < len(days)):
            parts.append(_label(x(i), bottom + 23, day[-5:], "middle"))
    for j, ((k, name, color), vs) in enumerate(zip(keys, values, strict=True)):
        tail = vs[-1]
        parts.append(
            _label(left + j * 190, 19, name + "  " + pct(tail), "start", color)
        )
        connected = False
        path = []
        points = []
        for i, v in enumerate(vs):
            if v is None:
                connected = False
                continue
            cmd = "L" if connected else "M"
            connected = True
            path.append(f"{cmd}{x(i):.1f},{y(v):.1f}")
            radius = 3.5 if len(days) <= 40 else 1.7
            points.append(
                f'<circle cx="{x(i):.1f}" cy="{y(v):.1f}" r="{radius}" fill="{color}" stroke="white"><title>{days[i]} · {name} {pct(v)}</title></circle>'
            )
        line = " ".join(path)
        parts.append(
            f'<path d="{line}" fill="none" stroke="{color}" stroke-linejoin="round" stroke-width="2.6"/>'
        )
        parts.extend(points)
    return _chart("日末回撤" if drawdown else "净值相对期初变化", width, height, parts)


def intervals(title, rows):
    """同批次差值或分组均值。无区间时只画空心点，横轴以 0 对称。"""
    width = 920
    left, right = 287, 741
    height = 62 + 33 * len(rows)
    bound = (
        max(
            [
                0.005,
                *[
                    abs(v)
                    for _, r in rows
                    for v in ([r["mean"]] + (r["ci"] or []))
                    if v is not None
                ],
            ]
        )
        * 1.08
    )

    def x(v):
        return left + (right - left) * (v / bound + 1) / 2

    parts = [
        _label(10, 18, "样本组", "start"),
        _label(905, 18, "均值  ·  有效数 / 日数"),
    ]
    for i in (-1, -0.5, 0, 0.5, 1):
        u = x(i * bound)
        parts.extend(
            [
                _line(u, 27, u, height - 30, "#8ca7b1" if i == 0 else "#dfe6e8"),
                _label(u, height - 9, pct(i * bound, 1), "middle"),
            ]
        )
    for i, (label, r) in enumerate(rows):
        v, ci = r["mean"], r["ci"]
        y = 43 + i * 33
        parts.extend(
            [
                _label(10, y + 4, label, "start", "#243849"),
                _line(left, y, right, y, "#eef2f4"),
            ]
        )
        if v is None:
            parts.append(_label(905, y + 4, "无配对" if "−" in label else "无样本"))
            continue
        color = BRICK if v > 0 else TEAL
        if ci:
            a, b = ci
            parts.extend(
                [
                    _line(x(a), y, x(b), y, color, 2.2),
                    _line(x(a), y - 5, x(a), y + 5, color, 2),
                    _line(x(b), y - 5, x(b), y + 5, color, 2),
                ]
            )
        parts.append(
            f'<circle cx="{x(v):.2f}" cy="{y}" r="5" fill="{color if ci else "white"}" stroke="{color}" stroke-width="2"><title>{e(label)} {pct(v)}</title></circle>'
        )
        parts.append(_label(835, y + 4, pct(v), "end", color))
        parts.append(_label(905, y + 4, f"{r['n']} / {r['days']}"))
    return _chart(title, width, height, parts)
