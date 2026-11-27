#!/usr/bin/env python3
"""Renders every diagram of the repository standard (docs/process/repo-standard.md, D1, D2, D5) to
docs/architecture/diagrams/<name>.svg, the only home of the images; the legend is that folder's README.md.

Each SVG starts with a stamp naming its source and the sha256 of the source text (the script, or the Mermaid block
under its heading), so ops/repo_standards.py can tell a stale image from a fresh one without rendering anything.
Never runs in CI or the image (ADR 0013); prerequisites, all local and free:
- a script source (ops/diagrams/<name>.py, drawn with ops/diagrams/svgdraw.py): Python alone;
- the Mermaid views: Node and `npx` (the pinned @mermaid-js/mermaid-cli below), with a Chrome or Chromium that
  puppeteer finds (PUPPETEER_EXECUTABLE_PATH, when its own download is blocked); `MMDC` overrides the command.

    python3 ops/diagrams/render.py [name ...]      # no name: all of them
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
OUT = 'docs/architecture/diagrams'
OVERVIEW = 'docs/architecture/overview.md'
DECISIONS = 'docs/architecture/decision-architecture.md'
MERMAID_CLI = '@mermaid-js/mermaid-cli@12.2.0'
MERMAID_CONFIG = {'theme': 'neutral', 'flowchart': {'htmlLabels': False}}  # plain SVG text: no foreignObject
# name -> (source path, heading of the Mermaid block or None for a script)
DIAGRAMS = {
    'architecture': ('ops/diagrams/architecture.py', None),
    'runtime': (OVERVIEW, 'Runtime: who talks to whom'),
    'delivery': (OVERVIEW, 'Delivery: PR to production and rollback'),
    'pc-loop': (OVERVIEW, "The owner's PC research loop"),
    'decision-layers': (DECISIONS, '1. The six layers'),
    'order-chain': (DECISIONS, '3. Trading: from verdict to order'),
    'ai-lane': (DECISIONS, '4. The AI lane'),
    'job-graph': (DECISIONS, '6. Jobs in the trader process'),
}
STAMP = re.compile(r'<!-- source: (\S+?)(?: > (.+?))? sha256:([0-9a-f]{16}) -->')
HEADING = re.compile(r'^#{1,6}\s+(.*?)\s*$')


def mermaid_blocks(text: str) -> list[tuple[int, str, str]]:
    """[(line of the fence, the heading it sits under, its body)] for every Mermaid block; other fences are skipped,
    so a `#` line inside one is never taken for a heading."""
    out: list[tuple[int, str, str]] = []
    heading, fence, start, body = '', None, 0, []
    for n, line in enumerate(text.replace('\r\n', '\n').split('\n'), 1):
        if fence is not None:
            if line.strip().startswith(fence[0]):
                if fence[1]:
                    out.append((start, heading, '\n'.join(body) + '\n'))
                fence = None
            else:
                body.append(line)
            continue
        m = re.match(r'^\s*(```+|~~~+)\s*(\w*)', line)
        if m:
            fence, start, body = (m.group(1), m.group(2) == 'mermaid'), n, []
            continue
        h = HEADING.match(line)
        if h:
            heading = h.group(1).rstrip('#').strip()
    return out


def mermaid_block(text: str, heading: str) -> str | None:
    """The first Mermaid block under the heading that starts with `heading`."""
    return next((body for _, under, body in mermaid_blocks(text) if under.startswith(heading)), None)


def source_text(root: Path, path: str, heading: str | None) -> str | None:
    file = root / path
    if not file.is_file():
        return None
    text = file.read_text(encoding='utf-8').replace('\r\n', '\n')
    return mermaid_block(text, heading) if heading else text


def digest(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()[:16]


def stamp_of(svg: str) -> tuple[str, str | None, str] | None:
    """(source path, heading or None, digest) from an SVG's stamp, else None."""
    m = STAMP.search(svg[:4096])
    return (m.group(1), m.group(2), m.group(3)) if m else None


def stamped(svg: str, path: str, heading: str | None, text: str) -> str:
    mark = f'<!-- source: {path}{f" > {heading}" if heading else ""} sha256:{digest(text)} -->\n'
    svg = svg.replace('\r\n', '\n')
    at = svg.find('<svg')
    return svg[:at] + mark + svg[at:] + ('' if svg.endswith('\n') else '\n')


ICON = re.compile(r'<image xlink:href="([^"]+\.png)" width="([^"]+)" height="([^"]+)" '
                  r'preserveAspectRatio="([^"]+)" x="([^"]+)" y="([^"]+)"/>')


def inline_icons(svg: str) -> str:
    """Graphviz links each icon by its absolute local path; an SVG shown as an <img> loads nothing external, so each
    icon is embedded as a data URI, once in <defs>, and every node uses it: no local path and no icon twice."""
    defs: dict[tuple[str, str, str, str], str] = {}

    def use(m: re.Match) -> str:
        key = m.group(1, 2, 3, 4)
        if key not in defs:
            defs[key] = f'icon{len(defs)}'
        return f'<use xlink:href="#{defs[key]}" x="{m.group(5)}" y="{m.group(6)}"/>'
    svg = ICON.sub(use, svg)
    if not defs:
        return svg
    images = ''.join(
        f'<image id="{ref}" xlink:href="data:image/png;base64,{base64.b64encode(Path(path).read_bytes()).decode()}" '
        f'width="{w}" height="{h}" preserveAspectRatio="{aspect}"/>\n' for (path, w, h, aspect), ref in defs.items())
    at = svg.index('>', svg.index('<svg')) + 1
    return f'{svg[:at]}\n<defs>\n{images}</defs>{svg[at:]}'


def render_script(root: Path, name: str, path: str) -> str:
    out = Path(tempfile.mkdtemp()) / name
    subprocess.run([sys.executable, str(root / path), '--out', str(out)], check=True, cwd=root)
    svg = out.with_suffix('.svg').read_text(encoding='utf-8')
    names: dict[str, str] = {}  # `diagrams` names each node by a random uuid: number them in order, so a redraw diffs
    svg = re.sub(r'\b[0-9a-f]{32}\b', lambda m: names.setdefault(m.group(0), f'n{len(names) + 1}'), svg)
    return re.sub(r'<!-- Title: .*? -->\n', '', inline_icons(svg))


def render_mermaid(block: str) -> str:
    cmd = shlex.split(os.environ['MMDC']) if os.environ.get('MMDC') else ['npx', '-y', MERMAID_CLI]
    with tempfile.TemporaryDirectory() as tmp:
        src, out, cfg = Path(tmp, 'in.mmd'), Path(tmp, 'out.svg'), Path(tmp, 'config.json')
        src.write_text(block, encoding='utf-8')
        cfg.write_text(json.dumps(MERMAID_CONFIG), encoding='utf-8')
        subprocess.run([*cmd, '-q', '-i', str(src), '-o', str(out), '-c', str(cfg), '-b', 'white'], check=True,
                       shell=os.name == 'nt' and not os.environ.get('MMDC'))  # npx is a .cmd on Windows
        return out.read_text(encoding='utf-8')


def render(root: Path, name: str) -> Path:
    path, heading = DIAGRAMS[name]
    text = source_text(root, path, heading)
    if text is None:
        raise SystemExit(f'{name}: no source at {path}{f" under {heading!r}" if heading else ""}')
    svg = render_mermaid(text) if heading else render_script(root, name, path)
    target = root / OUT / f'{name}.svg'
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(stamped(svg, path, heading, text), encoding='utf-8', newline='\n')
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('names', nargs='*', metavar='name', help='any of ' + ', '.join(DIAGRAMS) + '; default all')
    names = parser.parse_args(argv).names or list(DIAGRAMS)
    unknown = [n for n in names if n not in DIAGRAMS]
    if unknown:
        parser.error(f'unknown diagram {", ".join(unknown)}')
    for name in names:
        target = render(ROOT, name)
        print(f'{target.relative_to(ROOT).as_posix()}: {target.stat().st_size // 1024} KB')
    return 0


if __name__ == '__main__':
    sys.exit(main())
