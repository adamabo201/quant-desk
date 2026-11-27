#!/usr/bin/env python3
"""Rebuilds ops/diagrams/icons.json, the brand marks the architecture diagram draws, from a pinned source.

Source, each file checked against the sha256 in SOURCES before use (a changed upstream file stops the run):
- brand marks from Simple Icons at a pinned commit (the icon data is CC0; the marks stay their owners' trademarks
  and are used only to name the service the diagram shows, with no claim of affiliation or endorsement).
No Google Cloud product icon is bundled: Google's icon pack is not under an open-source licence, so a Google Cloud
service is drawn as a plain monogram tile (ops/diagrams/svgdraw.py, Diagram.node).
Every SVG is reduced to plain shapes: no script, style, link, image, text or foreign element and no attribute
outside SHAPE_ATTRS survives, so the committed diagram embeds geometry only. Downloads stay in memory.

    python3 ops/diagrams/vendor_icons.py          # then: python3 ops/diagrams/render.py architecture
"""
from __future__ import annotations

import hashlib
import json
import re
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

OUT = Path(__file__).resolve().parent / 'icons.json'
SIMPLE = 'https://raw.githubusercontent.com/simple-icons/simple-icons/d4e6ba93e48f178898707f0145ec285f28b64b38/icons/'
# name -> (source, Simple Icons slug, sha256 of the source file, brand colour)
SOURCES: dict[str, tuple[str, str, str, str]] = {
    'actions': ('simple', 'githubactions', 'e8b23379b4d89e96731ae354ea9cd3d8ceddf67f411bde39853f215138843777', '#2088FF'),
    'caddy': ('simple', 'caddy', '3ce50619d72dd473413d0b774f8956691b36f7224f3850a08e23b4da1f69f3ff', '#1F88C0'),
    'cloudflare': ('simple', 'cloudflare', '408096d99907fd99e0863cb5d73f77a72537c6a85fd8d5e2704178a83a891f08', '#F38020'),
    'coinbase': ('simple', 'coinbase', '94dd360e4a750ce3a902c8bd7c83d9db8078bf923e4a040b538d92e0967a9d4d', '#0052FF'),
    'docker': ('simple', 'docker', '65571291c261ef869c31540a38f3ca0f0ee3bb73f179c172211c8860f19a6359', '#2496ED'),
    'gemini': ('simple', 'googlegemini', 'a6228d8846040401e941a39ed17459785e8324dbb7b870ce84233c9b3e9863a0', '#8E75B2'),
    'github': ('simple', 'github', '3bf8cceead820aec50d4ee825a3fd02c5a1cd6665cc9cf4cbf3d9c8861a204bb', '#181717'),
    'googlecloud': ('simple', 'googlecloud', '534a0359c2784e152f5c88ce64a56976036d7336c7831775c995977fd3432713', '#4285F4'),
    'okx': ('simple', 'okx', '244d928e45ae7025b7d7755cb92ad85a68b9f9d3fa10677505d0a1867c424ef5', '#000000'),
    'ollama': ('simple', 'ollama', '9c62bf0159ee96c8b58c86a732f33b002b4b3bb165ec86e8ecca51ad6a82dab6', '#000000'),
    'python': ('simple', 'python', 'ad9468e1c4903f73ae7eebfbe980f0f727a10db695be3d914e7d8bd25356a862', '#3776AB'),
    'ubuntu': ('simple', 'ubuntu', 'b0aca674c881a07bb60b26afbcee07093ae419e29ee38e376f938817fa66ae03', '#E95420'),
}
SHAPES = {'g', 'path', 'circle', 'rect', 'polygon', 'polyline', 'ellipse', 'line'}
SHAPE_ATTRS = {'d', 'fill', 'fill-rule', 'clip-rule', 'transform', 'cx', 'cy', 'r', 'rx', 'ry', 'x', 'y', 'width',
               'height', 'points', 'x1', 'y1', 'x2', 'y2', 'stroke', 'stroke-width', 'opacity', 'fill-opacity',
               'stroke-linecap', 'stroke-linejoin'}
SAFE_VALUE = re.compile(r'^[#\w\s.,\-()%]*$')


def fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={'User-Agent': 'desk-diagram-vendor'})
    with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310 (https only, pinned above)
        return resp.read()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def clean(svg: bytes) -> tuple[str, str]:
    """(viewBox, inner markup of plain shapes) of one SVG; anything else is dropped, a bad value refused."""
    root = ET.fromstring(svg)
    view = root.get('viewBox') or f'0 0 {root.get("width", "24").rstrip("px")} {root.get("height", "24").rstrip("px")}'
    # Some icon packs colour shapes by class (`.cls-1{fill:#4285f4;}` in a <style>): keep those colours as plain
    # attributes, read from the simple class rules only; the <style> itself never survives.
    styles = ''.join(el.text or '' for el in root.iter() if el.tag.rsplit('}', 1)[-1] == 'style')
    classes = {name: dict(re.findall(r'(fill|stroke|fill-opacity|opacity)\s*:\s*([#\w.]+)', body))
               for name, body in re.findall(r'\.([\w-]+)\s*\{([^}]*)\}', styles)}

    def walk(el: ET.Element) -> str:
        tag = el.tag.rsplit('}', 1)[-1]
        if tag not in SHAPES:
            return ''
        attrs = [f'{k}="{v}"' for k, v in classes.get(el.get('class', ''), {}).items()
                 if SAFE_VALUE.match(v) and k not in el.attrib]
        for key, value in el.attrib.items():
            key = key.rsplit('}', 1)[-1]
            if key not in SHAPE_ATTRS:
                continue
            if 'url(' in value or not SAFE_VALUE.match(value):
                raise ValueError(f'unsafe {key}={value!r}')
            attrs.append(f'{key}="{value}"')
        inner = ''.join(walk(child) for child in el)
        open_tag = f'<{tag}{" " if attrs else ""}{" ".join(attrs)}'
        return f'{open_tag}>{inner}</{tag}>' if inner else f'{open_tag}/>'
    return view, ''.join(walk(child) for child in root)


def main() -> int:
    icons: dict[str, dict[str, str]] = {}
    for name, (source, ref, digest, color) in sorted(SOURCES.items()):
        data = fetch(f'{SIMPLE}{ref}.svg')
        if sha256(data) != digest:
            raise SystemExit(f'{name}: {ref} changed upstream ({sha256(data)}); review it, then pin it')
        view, body = clean(data)
        icons[name] = {'viewBox': view, 'body': body, 'color': color,
                       'source': f'{SIMPLE}{ref}.svg', 'sha256': digest,
                       'basis': 'Simple Icons, CC0 icon data; trademarks retained by their owners'}
    OUT.write_text(json.dumps(icons, indent=1, sort_keys=True, ensure_ascii=False) + '\n', encoding='utf-8',
                   newline='\n')
    print(f'{OUT.name}: {len(icons)} icons')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
