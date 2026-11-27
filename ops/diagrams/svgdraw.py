"""Draws an enterprise-style architecture diagram as plain SVG, with no third-party package and no layout engine.

Every zone, node and route has explicit coordinates, so the picture is the same on every machine and in every
render; edges are orthogonal polylines with rounded elbows, each with a numbered step badge, an optional
protocol/port pill and animated "packets" that show which way the traffic flows (still under
prefers-reduced-motion). The traffic table and the legend are drawn from the same edge list, so a step can never be
on the picture without its row. A source script (ops/diagrams/<name>.py) imports this module, which
ops/repo_standards.py recognises as a diagram source; ops/diagrams/render.py stamps and commits nothing itself.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from html import escape
from pathlib import Path

FONT = "Inter, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif"
MONO = "'JetBrains Mono', 'Cascadia Mono', Consolas, 'SFMono-Regular', Menlo, monospace"
INK, MUTED, FAINT, CANVAS = '#0f172a', '#475569', '#94a3b8', '#f8fafc'
ICONS = Path(__file__).resolve().parent / 'icons.json'  # brand marks, rebuilt by vendor_icons.py


def text_width(text: str, size: float, mono: bool = False) -> float:
    """A close-enough width for layout: no font metrics are available without a browser."""
    return len(text) * size * (0.61 if mono else 0.56)


@dataclass(frozen=True)
class Flow:
    """One kind of traffic: its colour, legend label and whether its lines are dashed (control or async)."""
    key: str
    label: str
    color: str


@dataclass(frozen=True)
class Box:
    x: float
    y: float
    w: float
    h: float

    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    @property
    def cy(self) -> float:
        return self.y + self.h / 2

    @property
    def right(self) -> float:
        return self.x + self.w

    @property
    def bottom(self) -> float:
        return self.y + self.h

    def overlaps(self, other: Box) -> bool:
        return not (self.right <= other.x or other.right <= self.x or self.bottom <= other.y or other.bottom <= self.y)


@dataclass
class Edge:
    step: int
    flow: Flow
    points: list[tuple[float, float]]
    source: str
    target: str
    port: str            # the protocol and port on the wire ('' for a local hand-off), e.g. 'HTTPS 443'
    purpose: str
    dashed: bool = False
    badge_at: float = 0.5  # where along the route the step badge sits, as a fraction of its length
    badge_xy: tuple[float, float] | None = None  # or exactly here (a point on the route)
    pill: str | None = 'right'  # the port pill beside the badge: right, left or above; None leaves it to the table


@dataclass
class Diagram:
    width: int
    height: int
    title: str
    subtitle: str
    zones: list[str] = field(default_factory=list)
    nodes: dict[str, Box] = field(default_factory=dict)
    labels: dict[str, str] = field(default_factory=dict)
    node_svg: list[str] = field(default_factory=list)
    edges: list[Edge] = field(default_factory=list)
    extra: list[str] = field(default_factory=list)
    flows: list[Flow] = field(default_factory=list)
    icons: dict[str, dict[str, str]] = field(default_factory=lambda: json.loads(ICONS.read_text(encoding='utf-8')))
    used_icons: set[str] = field(default_factory=set)

    # ---- zones and nodes -------------------------------------------------------------------------------------
    def zone(self, box: Box, title: str, note: str = '', color: str = '#64748b', fill: str = '#ffffff',
             dashed: bool = False, icon: str = '') -> Box:
        dash = ' stroke-dasharray="6 4"' if dashed else ''
        tx, mark = box.x + 14, ''
        if icon in self.icons:  # an icon that is not bundled (icons.json) leaves the zone title without a mark
            self.used_icons.add(icon)
            tint = self.icons[icon]['color']
            mark = (f'<use href="#ic-{icon}" x="{box.x + 12}" y="{box.y + 7}" width="17" height="17"'
                    + (f' fill="{tint}"' if tint else '') + '/>')
            tx = box.x + 36
        self.zones.append(
            f'<g class="zone"><rect x="{box.x}" y="{box.y}" width="{box.w}" height="{box.h}" rx="14" fill="{fill}" '
            f'stroke="{color}" stroke-width="1.4"{dash}/>'
            f'<path d="M{box.x + 14},{box.y} H{box.right - 14} A14,14 0 0 1 {box.right},{box.y + 14} V{box.y + 30} '
            f'H{box.x} V{box.y + 14} A14,14 0 0 1 {box.x + 14},{box.y} Z" fill="{color}" fill-opacity="0.12"/>'
            f'{mark}<text x="{tx}" y="{box.y + 20}" class="zt" fill="{color}">{escape(title)}</text>'
            + (f'<text x="{box.right - 14}" y="{box.y + 20}" class="zn" text-anchor="end">{escape(note)}</text>'
               if note else '') + '</g>')
        return box

    def node(self, key: str, box: Box, title: str, lines: tuple[str, ...] = (), mark: str = '', color: str = '#4285f4',
             port: str = '', icon: str = '') -> Box:
        """A card: a bundled icon (or, with none in icons.json, a plainly generic monogram tile from ``mark``), a bold
        title, up to three grey lines and an optional listening port."""
        if key in self.nodes:
            raise ValueError(f'node {key!r} drawn twice')
        self.nodes[key], self.labels[key] = box, title
        parts = [f'<g class="node" id="node-{key}">',
                 f'<rect x="{box.x}" y="{box.y}" width="{box.w}" height="{box.h}" rx="9" fill="#ffffff" '
                 f'stroke="#cbd5e1" filter="url(#shadow)"/>',
                 f'<rect x="{box.x}" y="{box.y + 8}" width="3" height="{box.h - 16}" rx="1.5" fill="{color}"/>']
        tx = box.x + 14
        if icon in self.icons:
            parts.append(self._icon(icon, box.x + 12, box.y + 11, 30))
            tx = box.x + 52
        elif mark:
            parts.append(f'<rect x="{box.x + 12}" y="{box.y + 11}" width="30" height="30" rx="7" fill="{color}"/>'
                         f'<text x="{box.x + 27}" y="{box.y + 30.5}" class="mk" text-anchor="middle">'
                         f'{escape(mark)}</text>')
            tx = box.x + 52
        parts.append(f'<text x="{tx}" y="{box.y + 24}" class="nt">{escape(title)}</text>')
        for i, line in enumerate(lines[:3]):
            parts.append(f'<text x="{tx}" y="{box.y + 40 + 14 * i}" class="nl">{escape(line)}</text>')
        if port:
            w = text_width(port, 10, mono=True) + 12
            parts.append(f'<rect x="{box.right - w - 8}" y="{box.y + 9}" width="{w}" height="17" rx="8.5" '
                         f'fill="#0f172a"/><text x="{box.right - w / 2 - 8}" y="{box.y + 21}" class="pp" '
                         f'text-anchor="middle">{escape(port)}</text>')
        parts.append('</g>')
        self.node_svg.append(''.join(parts))
        return box

    def _icon(self, name: str, x: float, y: float, size: float) -> str:
        """A multi-colour product icon on a white tile, or a one-colour brand mark in white on its brand colour."""
        if name not in self.icons:
            raise ValueError(f'no icon {name!r} in {ICONS.name}: add it to vendor_icons.SOURCES')
        self.used_icons.add(name)
        color = self.icons[name]['color']
        tile = (f'<rect x="{x}" y="{y}" width="{size}" height="{size}" rx="7" fill="{color or "#ffffff"}"'
                + ('' if color else ' stroke="#dbe3ee"') + '/>')
        pad = 6 if color else 3
        fill = ' fill="#ffffff"' if color else ''
        return (f'{tile}<use href="#ic-{name}" x="{x + pad}" y="{y + pad}" width="{size - 2 * pad}" '
                f'height="{size - 2 * pad}"{fill}/>')

    # ---- edges -----------------------------------------------------------------------------------------------
    def edge(self, step: int, flow: Flow, points: list[tuple[float, float]], source: str, target: str, port: str,
             purpose: str, dashed: bool = False, badge_at: float = 0.5,
             badge_xy: tuple[float, float] | None = None, pill: str | None = 'right') -> Edge:
        for (x0, y0), (x1, y1) in zip(points, points[1:]):
            if x0 != x1 and y0 != y1:
                raise ValueError(f'step {step}: segment {(x0, y0)} -> {(x1, y1)} is not horizontal or vertical')
        e = Edge(step, flow, points, source, target, port, purpose, dashed, badge_at, badge_xy, pill)
        self.edges.append(e)
        return e

    def note(self, svg: str) -> None:
        self.extra.append(svg)

    # ---- rendering -------------------------------------------------------------------------------------------
    @staticmethod
    def path_d(points: list[tuple[float, float]], radius: float = 9) -> str:
        """An orthogonal polyline with each elbow rounded by up to `radius`."""
        d = [f'M{points[0][0]},{points[0][1]}']
        for i in range(1, len(points) - 1):
            (ax, ay), (bx, by), (cx, cy) = points[i - 1], points[i], points[i + 1]
            r = min(radius, abs(bx - ax + by - ay) / 2, abs(cx - bx + cy - by) / 2)
            sx, sy = _unit(bx - ax), _unit(by - ay)
            ex, ey = _unit(cx - bx), _unit(cy - by)
            d.append(f'L{bx - sx * r},{by - sy * r} Q{bx},{by} {bx + ex * r},{by + ey * r}')
        d.append(f'L{points[-1][0]},{points[-1][1]}')
        return ' '.join(d)

    @staticmethod
    def point_along(points: list[tuple[float, float]], frac: float) -> tuple[float, float, bool]:
        """(x, y, on a vertical segment) at `frac` of the route's length."""
        segs = [(a, b, abs(b[0] - a[0]) + abs(b[1] - a[1])) for a, b in zip(points, points[1:])]
        goal = sum(s[2] for s in segs) * frac
        for (ax, ay), (bx, by), n in segs:
            if goal <= n or n == segs[-1][2]:
                t = goal / n if n else 0
                return ax + (bx - ax) * t, ay + (by - ay) * t, ax == bx
            goal -= n
        return points[-1][0], points[-1][1], False

    def _edge_svg(self, e: Edge) -> tuple[str, str]:
        d = self.path_d(e.points)
        dash = ' stroke-dasharray="7 5"' if e.dashed else ''
        line = (f'<path d="{d}" fill="none" stroke="{e.flow.color}" stroke-width="2" stroke-linejoin="round"{dash} '
                f'marker-end="url(#arrow-{e.flow.key})"/>'
                f'<path d="{d}" class="pkt" fill="none" stroke="#ffffff" stroke-width="2.6" stroke-linecap="round"/>')
        x, y = e.badge_xy or self.point_along(e.points, e.badge_at)[:2]
        label = [f'<circle cx="{x}" cy="{y}" r="10" fill="{e.flow.color}" stroke="#ffffff" stroke-width="2"/>'
                 f'<text x="{x}" y="{y + 3.8}" class="bn" text-anchor="middle">{e.step}</text>']
        if e.port and e.pill:
            w = text_width(e.port, 10, mono=True) + 14
            px, py = {'right': (x + 14, y - 9), 'left': (x - 14 - w, y - 9), 'above': (x - w / 2, y - 33)}[e.pill]
            label.append(f'<rect x="{px}" y="{py}" width="{w}" height="18" rx="9" fill="#ffffff" '
                         f'stroke="{e.flow.color}" stroke-width="1.2"/>'
                         f'<text x="{px + w / 2}" y="{py + 12.5}" class="pl" text-anchor="middle" '
                         f'fill="{e.flow.color}">{escape(e.port)}</text>')
        return line, ''.join(label)

    def table(self, box: Box, title: str) -> None:
        """The traffic table: one row per step, grouped by flow, in step order."""
        row, y = 21, box.y + 58
        out = [f'<g class="table"><rect x="{box.x}" y="{box.y}" width="{box.w}" height="{box.h}" rx="14" '
               f'fill="#ffffff" stroke="#cbd5e1"/>',
               f'<text x="{box.x + 18}" y="{box.y + 28}" class="tt">{escape(title)}</text>',
               f'<text x="{box.x + 18}" y="{box.y + 46}" class="th">#</text>'
               f'<text x="{box.x + 48}" y="{box.y + 46}" class="th">FROM → TO</text>'
               f'<text x="{box.x + box.w - 18}" y="{box.y + 46}" class="th" text-anchor="end">PROTOCOL · PORT</text>']
        current = None
        for e in sorted(self.edges, key=lambda e: e.step):
            if e.flow is not current:
                current = e.flow
                y += 6
                out.append(f'<rect x="{box.x + 12}" y="{y - 1}" width="{box.w - 24}" height="18" rx="4" '
                           f'fill="{e.flow.color}" fill-opacity="0.10"/>'
                           f'<text x="{box.x + 18}" y="{y + 12}" class="tg" fill="{e.flow.color}">'
                           f'{escape(e.flow.label.upper())}</text>')
                y += row + 9
            src, dst = self.labels.get(e.source, e.source), self.labels.get(e.target, e.target)
            out.append(f'<circle cx="{box.x + 26}" cy="{y + 4}" r="8" fill="{e.flow.color}"/>'
                       f'<text x="{box.x + 26}" y="{y + 7.5}" class="bs" text-anchor="middle">{e.step}</text>'
                       f'<text x="{box.x + 44}" y="{y + 2}" class="tr">{escape(src)} → {escape(dst)}</text>'
                       f'<text x="{box.x + 44}" y="{y + 15}" class="tp">{escape(e.purpose)}</text>'
                       f'<text x="{box.x + box.w - 18}" y="{y + 2}" class="tc" text-anchor="end">'
                       f'{escape(e.port or "local")}</text>')
            y += row + 11
        out.append('</g>')
        if y > box.bottom:
            raise ValueError(f'the traffic table needs {y - box.y:.0f}px, the box has {box.h}')
        self.extra.append(''.join(out))

    def render(self) -> str:
        overlapping = [(a, b) for i, (a, ba) in enumerate(self.nodes.items())
                       for b, bb in list(self.nodes.items())[i + 1:] if ba.overlaps(bb)]
        if overlapping:
            raise ValueError(f'overlapping nodes: {overlapping}')
        unknown = [(e.step, k) for e in self.edges for k in (e.source, e.target) if k not in self.labels]
        if unknown:
            raise ValueError(f'edges name unknown nodes: {unknown}')
        steps = sorted(e.step for e in self.edges)
        if steps != list(range(1, len(steps) + 1)):
            raise ValueError(f'steps must run 1..n without gaps or repeats: {steps}')
        markers = ''.join(
            f'<marker id="arrow-{f.key}" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="7" markerHeight="7" '
            f'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="{f.color}"/></marker>'
            for f in self.flows)
        symbols = ''.join(f'<symbol id="ic-{n}" viewBox="{self.icons[n]["viewBox"]}">{self.icons[n]["body"]}</symbol>'
                          for n in sorted(self.used_icons))
        lines, labels = zip(*(self._edge_svg(e) for e in self.edges)) if self.edges else ((), ())
        style = (
            f'text{{font-family:{FONT}}}'
            f'.title{{font-size:26px;font-weight:700;fill:{INK}}}.sub{{font-size:13px;fill:{MUTED}}}'
            f'.zt{{font-size:12.5px;font-weight:700;letter-spacing:.02em}}.zn{{font-size:11px;fill:{MUTED}}}'
            f'.nt{{font-size:13px;font-weight:650;fill:{INK}}}.nl{{font-size:11px;fill:{MUTED}}}'
            f'.mk{{font-size:11px;font-weight:700;fill:#ffffff;letter-spacing:.02em}}'
            f'.pp{{font-family:{MONO};font-size:10px;fill:#ffffff}}.pl{{font-family:{MONO};font-size:10px;'
            f'font-weight:600}}.bn{{font-size:11px;font-weight:700;fill:#ffffff}}'
            f'.bs{{font-size:9.5px;font-weight:700;fill:#ffffff}}'
            f'.tt{{font-size:15px;font-weight:700;fill:{INK}}}.th{{font-size:10px;font-weight:700;fill:{FAINT};'
            f'letter-spacing:.06em}}.tg{{font-size:10px;font-weight:700;letter-spacing:.06em}}'
            f'.tr{{font-size:11.5px;font-weight:600;fill:{INK}}}.tp{{font-size:10.5px;fill:{MUTED}}}'
            f'.tc{{font-family:{MONO};font-size:10.5px;fill:{INK}}}'
            f'.lg{{font-size:11.5px;fill:{INK}}}.lm{{font-size:11px;fill:{MUTED}}}'
            f'.warn{{font-size:11px;fill:#b45309;font-weight:600}}'
            '.pkt{stroke-dasharray:1.5 15;animation:flow 1.4s linear infinite;opacity:.95}'
            '@keyframes flow{to{stroke-dashoffset:-16.5}}'
            '@media (prefers-reduced-motion:reduce){.pkt{animation:none}}')
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.width}" height="{self.height}" '
            f'viewBox="0 0 {self.width} {self.height}" role="img" aria-label="{escape(self.title)}">\n'
            f'<title>{escape(self.title)}</title>\n'
            f'<style>{style}</style>\n'
            f'<defs><filter id="shadow" x="-10%" y="-10%" width="120%" height="140%">'
            f'<feDropShadow dx="0" dy="1.5" stdDeviation="1.6" flood-color="#0f172a" flood-opacity="0.10"/></filter>'
            f'<pattern id="grid" width="24" height="24" patternUnits="userSpaceOnUse"><path d="M24 0H0V24" '
            f'fill="none" stroke="#e2e8f0" stroke-width="0.6"/></pattern>{markers}{symbols}</defs>\n'
            f'<rect width="100%" height="100%" fill="{CANVAS}"/><rect width="100%" height="100%" fill="url(#grid)" '
            f'opacity="0.55"/>\n'
            f'<text x="36" y="48" class="title">{escape(self.title)}</text>'
            f'<text x="36" y="72" class="sub">{escape(self.subtitle)}</text>\n'
            + '\n'.join(self.zones) + '\n' + '\n'.join(lines) + '\n' + '\n'.join(self.node_svg) + '\n'
            + '\n'.join(labels) + '\n' + '\n'.join(self.extra) + '\n</svg>\n')


def _unit(v: float) -> int:
    return (v > 0) - (v < 0)
