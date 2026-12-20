"""学习曲线图（spec 9.3）：静态 SVG，B 类召回率和 C 类误报率各一张小图，同一根纵轴 0–100%。

颜色取参考调色板的固定顺序（已验证色觉障碍下可区分），组名直接标在线尾，另有图例；
数值表在报告里，图只负责看趋势。
"""

from html import escape

SURFACE, GRID, TEXT, MUTED, BAND = "#ffffff", "#e6e6e6", "#191919", "#666666", "#f3f3f3"
COLORS = {"G0": "#00b894", "G1": "#257de0", "G2": "#f47230"}  # 槽位 3、1、2：G1、G2 是主角，占前两个
PANELS = (("b_recall", "B 类召回率"), ("c_false_alarm", "C 类误报率"))
WIDTH, HEIGHT, GAP = 380, 260, 40
LEFT, RIGHT, TOP, BOTTOM = 44, 44, 58, 40


def learning_curve_svg(curves, window=100):
    """curves 为 {组: [点]}，点由 stats.learning_curve 给出。"""
    groups = [group for group in COLORS if group in curves]
    longest = max((p["at"] for points in curves.values() for p in points), default=window)
    total = WIDTH * len(PANELS) + GAP * (len(PANELS) - 1)
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{total}" height="{HEIGHT}" viewBox="0 0 {total} {HEIGHT}" '
        f'font-family="system-ui, -apple-system, \'Microsoft YaHei\', sans-serif" font-size="12">',
        f'<rect width="{total}" height="{HEIGHT}" fill="{SURFACE}"/>',
    ]
    for n, group in enumerate(groups):  # 图例
        x = LEFT + n * 70
        parts += [
            f'<line x1="{x}" y1="14" x2="{x + 18}" y2="14" stroke="{COLORS[group]}" stroke-width="2" stroke-linecap="round"/>',
            f'<text x="{x + 24}" y="18" fill="{TEXT}">{group}</text>',
        ]
    for index, (key, title) in enumerate(PANELS):
        parts += _panel(index * (WIDTH + GAP), key, title, groups, curves, longest, window)
    parts.append("</svg>")
    return "\n".join(parts)


def _panel(offset, key, title, groups, curves, longest, window):
    left, right, top, bottom = offset + LEFT, offset + WIDTH - RIGHT, TOP, HEIGHT - BOTTOM
    x = lambda at: left + (right - left) * at / longest  # noqa: E731
    y = lambda value: bottom - (bottom - top) * value  # noqa: E731
    parts = [f'<text x="{left}" y="{top - 16}" fill="{TEXT}" font-weight="600">{escape(title)}（最近 {window} 张）</text>']
    shaded = min(window, longest)
    parts += [
        f'<rect x="{left}" y="{top}" width="{x(shaded) - left:.1f}" height="{bottom - top}" fill="{BAND}"/>',
        f'<text x="{left + 4}" y="{top + 14}" fill="{MUTED}" font-size="11">样本不足</text>',
    ]
    for value in (0, 0.25, 0.5, 0.75, 1):
        parts += [
            f'<line x1="{left}" y1="{y(value):.1f}" x2="{right}" y2="{y(value):.1f}" stroke="{GRID}" stroke-width="1"/>',
            f'<text x="{left - 6}" y="{y(value) + 4:.1f}" fill="{MUTED}" text-anchor="end">{int(value * 100)}%</text>',
        ]
    tick = 50 if longest <= 200 else 100
    for at in range(0, longest + 1, tick):
        parts.append(f'<text x="{x(at):.1f}" y="{bottom + 16}" fill="{MUTED}" text-anchor="middle">{at}</text>')
    parts.append(f'<text x="{(left + right) / 2:.1f}" y="{bottom + 32}" fill="{MUTED}" text-anchor="middle">已审张数</text>')
    ends = []
    for group in groups:
        points = [(p["at"], p[key]) for p in curves[group] if p[key] is not None]
        for segment in _segments(curves[group], key):
            coords = " ".join(f"{x(at):.1f},{y(value):.1f}" for at, value in segment)
            parts.append(f'<polyline points="{coords}" fill="none" stroke="{COLORS[group]}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>')
        if points:
            at, value = points[-1]
            parts.append(f'<circle cx="{x(at):.1f}" cy="{y(value):.1f}" r="4" fill="{COLORS[group]}" stroke="{SURFACE}" stroke-width="2"/>')
            ends.append([y(value), x(at), group])
    ends.sort()
    for n in range(1, len(ends)):  # 线尾的组名靠得太近时上下错开
        ends[n][0] = max(ends[n][0], ends[n - 1][0] + 13)
    parts += [f'<text x="{end_x + 8:.1f}" y="{label_y + 4:.1f}" fill="{TEXT}">{group}</text>' for label_y, end_x, group in ends]
    return parts


def _segments(points, key):
    """没有用例的窗口值为空，线在那里断开，不连过去。"""
    segment = []
    for point in points:
        if point[key] is None:
            if segment:
                yield segment
            segment = []
        else:
            segment.append((point["at"], point[key]))
    if segment:
        yield segment
