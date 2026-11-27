"""Regenerate company-glyphs.js and company-manifest.json from pinned Simple Icons commits (CC0-1.0 data).

    python -I terminal/static/vendor/asset-identities/build_company_glyphs.py

Network is used only here, never at runtime. Every download goes to a fresh temp directory and is treated as
untrusted: a file is accepted only if its source URL is one of the two pinned commits, the SVG is a single
`<path d="...">` with a 24x24 viewBox, and the path data holds nothing but path commands and numbers. Only that
data (and the brand colour from the pinned `simple-icons.json`) reaches the module. The script writes the two
output files beside itself and prints the sha256 of every source it used.

Pin A is the newest commit the desk vetted; pin B (v13.21.0, 2024-12-15) still carries brands Simple Icons has since
removed (Amazon, Walmart, Oracle, Adobe, Salesforce, T-Mobile...). A brand is taken from pin A when it is there.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
import sys
import tempfile
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
RAW = 'https://raw.' + 'githubusercontent.com/simple-icons/simple-icons/'
PINS = (
    ('A', 'd4e6ba93e48f178898707f0145ec285f28b64b38', 'data/simple-icons.json'),
    ('B', '3fd92a7d0656c3d780bccdf7b5a3e9b9991dd6e5', '_data/simple-icons.json'),
)
# ticker(s) -> (name the desk shows, Simple Icons title, icon file slug). One row per mark.
BRANDS = (
    (('AAPL',), 'Apple', 'Apple', 'apple'),
    (('ABBV',), 'AbbVie', 'Abbvie', 'abbvie'),
    (('ABT',), 'Abbott', 'Abbott', 'abbott'),
    (('ACN',), 'Accenture', 'Accenture', 'accenture'),
    (('ADBE',), 'Adobe', 'Adobe', 'adobe'),
    (('AMD',), 'AMD', 'AMD', 'amd'),
    (('AMZN',), 'Amazon', 'Amazon', 'amazon'),
    (('ARM',), 'Arm', 'Arm', 'arm'),
    (('AVGO',), 'Broadcom', 'Broadcom', 'broadcom'),
    (('AXP',), 'American Express', 'American Express', 'americanexpress'),
    (('BA',), 'Boeing', 'Boeing', 'boeing'),
    (('BAC',), 'Bank of America', 'Bank of America', 'bankofamerica'),
    (('BKNG',), 'Booking Holdings', 'Booking.com', 'bookingdotcom'),
    (('CAT',), 'Caterpillar', 'Caterpillar', 'caterpillar'),
    (('COIN',), 'Coinbase', 'Coinbase', 'coinbase'),
    (('CRM',), 'Salesforce', 'Salesforce', 'salesforce'),
    (('CSCO',), 'Cisco', 'Cisco', 'cisco'),
    (('DE',), 'Deere', 'John Deere', 'johndeere'),
    (('DELL',), 'Dell Technologies', 'Dell', 'dell'),
    (('F',), 'Ford', 'Ford', 'ford'),
    (('FDX',), 'FedEx', 'FedEx', 'fedex'),
    (('GE',), 'GE Aerospace', 'General Electric', 'generalelectric'),
    (('GM',), 'General Motors', 'General Motors', 'generalmotors'),
    (('GOOGL', 'GOOG'), 'Alphabet / Google', 'Google', 'google'),
    (('GS',), 'Goldman Sachs', 'Goldman Sachs', 'goldmansachs'),
    (('HOOD',), 'Robinhood', 'Robinhood', 'robinhood'),
    (('INTC',), 'Intel', 'Intel', 'intel'),
    (('KO',), 'Coca-Cola', 'Coca-Cola', 'cocacola'),
    (('MA',), 'Mastercard', 'MasterCard', 'mastercard'),
    (('MCD',), "McDonald's", "McDonald's", 'mcdonalds'),
    (('META',), 'Meta', 'Meta', 'meta'),
    (('MMM',), '3M', '3M', '3m'),
    (('MRK',), 'Merck', 'Merck', 'merck'),
    (('MSTR',), 'Strategy (MicroStrategy)', 'MicroStrategy', 'microstrategy'),
    (('NFLX',), 'Netflix', 'Netflix', 'netflix'),
    (('NKE',), 'Nike', 'Nike', 'nike'),
    (('NVDA',), 'NVIDIA', 'NVIDIA', 'nvidia'),
    (('ORCL',), 'Oracle', 'Oracle', 'oracle'),
    (('PANW',), 'Palo Alto Networks', 'Palo Alto Networks', 'paloaltonetworks'),
    (('PLTR',), 'Palantir', 'Palantir', 'palantir'),
    (('PYPL',), 'PayPal', 'PayPal', 'paypal'),
    (('QCOM',), 'Qualcomm', 'Qualcomm', 'qualcomm'),
    (('SBUX',), 'Starbucks', 'Starbucks', 'starbucks'),
    (('SHOP',), 'Shopify', 'Shopify', 'shopify'),
    (('SNOW',), 'Snowflake', 'Snowflake', 'snowflake'),
    (('T',), 'AT&T', 'AT&T', 'atandt'),
    (('TGT',), 'Target', 'Target', 'target'),
    (('TMUS',), 'T-Mobile US', 'T-Mobile', 'tmobile'),
    (('TSLA',), 'Tesla', 'Tesla', 'tesla'),
    (('UBER',), 'Uber', 'Uber', 'uber'),
    (('UPS',), 'UPS', 'UPS', 'ups'),
    (('V',), 'Visa', 'Visa', 'visa'),
    (('VZ',), 'Verizon', 'Verizon', 'verizon'),
    (('WFC',), 'Wells Fargo', 'Wells Fargo', 'wellsfargo'),
    (('WMT',), 'Walmart', 'Walmart', 'walmart'),
)
PATH = re.compile(r'^<svg [^>]*viewBox="0 0 24 24"[^>]*><title>[^<]*</title><path d="([^"]+)"/></svg>\s*$')
PATH_DATA = re.compile(r'^[MmLlHhVvCcSsQqTtAaZz0-9eE+\-., ]+$')


def fetch(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as r:  # noqa: S310 (pinned https URL)
        return r.read()


def luminance(hex6: str) -> float:
    def ch(i: int) -> float:
        v = int(hex6[i:i + 2], 16) / 255
        return v / 12.92 if v <= .03928 else ((v + .055) / 1.055) ** 2.4
    return .2126 * ch(0) + .7152 * ch(2) + .0722 * ch(4)


def foreground(hex6: str) -> str:
    """White when it keeps 3:1 on the brand colour (the usual look), else near-black."""
    return 'FFFFFF' if 1.05 / (luminance(hex6) + .05) >= 3 else '111111'


NUM = re.compile(r'[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?')
FLAG = re.compile(r'[01]')
ARGS = {'M': 2, 'L': 2, 'H': 1, 'V': 1, 'C': 6, 'S': 4, 'Q': 4, 'T': 2, 'A': 7, 'Z': 0}


def arc_points(x0, y0, rx, ry, phi, fa, fs, x1, y1):
    """Sample points of an SVG elliptical arc (endpoint form), for a bounding box."""
    if rx == 0 or ry == 0:
        return [(x1, y1)]
    rx, ry, phi = abs(rx), abs(ry), math.radians(phi)
    c, s = math.cos(phi), math.sin(phi)
    dx, dy = (x0 - x1) / 2, (y0 - y1) / 2
    xp, yp = c * dx + s * dy, -s * dx + c * dy
    lam = xp * xp / (rx * rx) + yp * yp / (ry * ry)
    if lam > 1:
        rx, ry = rx * math.sqrt(lam), ry * math.sqrt(lam)
    num = rx * rx * ry * ry - rx * rx * yp * yp - ry * ry * xp * xp
    den = rx * rx * yp * yp + ry * ry * xp * xp
    k = (-1 if fa == fs else 1) * math.sqrt(max(0, num / den)) if den else 0
    cxp, cyp = k * rx * yp / ry, -k * ry * xp / rx
    cx, cy = c * cxp - s * cyp + (x0 + x1) / 2, s * cxp + c * cyp + (y0 + y1) / 2
    t1 = math.atan2((yp - cyp) / ry, (xp - cxp) / rx)
    dt = math.atan2((-yp - cyp) / ry, (-xp - cxp) / rx) - t1
    if fs and dt < 0:
        dt += 2 * math.pi
    if not fs and dt > 0:
        dt -= 2 * math.pi
    pts = [(x1, y1)]
    for i in range(1, 65):
        t = t1 + dt * i / 64
        pts.append((cx + rx * math.cos(t) * c - ry * math.sin(t) * s, cy + rx * math.cos(t) * s + ry * math.sin(t) * c))
    return pts


def path_box(d: str) -> list[float]:
    """[x, y, width, height] of a path; a curve's control points count, so it can only be a little generous."""
    pts: list[tuple[float, float]] = []
    x = y = sx = sy = 0.0
    i, cmd = 0, ''
    while True:
        while i < len(d) and d[i] in ' ,\n\t':
            i += 1
        if i >= len(d):
            break
        if d[i].isalpha():
            cmd = d[i]
            i += 1
            if cmd in 'Zz':
                x, y = sx, sy
            continue
        up, rel = cmd.upper(), cmd.islower()
        n = []
        for k in range(ARGS[up]):
            while i < len(d) and d[i] in ' ,\n\t':
                i += 1
            m = (FLAG if up == 'A' and k in (3, 4) else NUM).match(d, i)
            if not m:
                raise SystemExit(f'path data not understood at {i}: {d[i:i + 20]!r}')
            n.append(float(m.group()))
            i = m.end()
        ox, oy = (x, y) if rel else (0.0, 0.0)
        if up == 'H':
            x = n[0] + ox
        elif up == 'V':
            y = n[0] + oy
        elif up == 'A':
            ex, ey = n[5] + ox, n[6] + oy
            pts += arc_points(x, y, n[0], n[1], n[2], int(n[3]), int(n[4]), ex, ey)
            x, y = ex, ey
        else:
            for k in range(0, len(n), 2):
                pts.append((n[k] + ox, n[k + 1] + oy))
            x, y = pts[-1]
            if up == 'M':
                sx, sy = x, y
                cmd = 'l' if rel else 'L'
        pts.append((x, y))
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return [round(min(xs), 2), round(min(ys), 2), round(max(xs) - min(xs), 2), round(max(ys) - min(ys), 2)]


def main() -> int:
    work =Path(tempfile.mkdtemp(prefix='si-glyphs-'))
    try:
        titles: dict[str, dict[str, str]] = {}
        for pin, sha, data_path in PINS:
            body = fetch(f'{RAW}{sha}/{data_path}')
            (work / f'{pin}.json').write_bytes(body)
            data = json.loads(body)
            titles[pin] = {i['title']: i['hex'].upper() for i in (data['icons'] if isinstance(data, dict) else data)}
        glyphs, manifest = {}, []
        for symbols, name, title, slug in BRANDS:
            for pin, sha, _ in PINS:
                if title not in titles[pin]:
                    continue
                url = f'{RAW}{sha}/icons/{slug}.svg'
                try:
                    svg = fetch(url)
                except OSError:
                    continue
                m = PATH.match(svg.decode('utf-8'))
                if not m or not PATH_DATA.match(m.group(1)):
                    raise SystemExit(f'{slug}: unexpected SVG shape, refusing it')
                hex6 = titles[pin][title]
                glyphs[slug] = {'name': name, 'hex': hex6, 'fg': foreground(hex6), 'box': path_box(m.group(1)), 'd': m.group(1)}
                for sym in symbols:
                    manifest.append({'symbol': sym, 'slug': slug, 'pin': pin, 'url': url, 'sha256': hashlib.sha256(svg).hexdigest(),
                                     'hex': hex6, 'basis': 'Simple Icons CC0-1.0 path data; trademarks retained'})
                break
            else:
                raise SystemExit(f'{title}: not in either pinned commit')
        symbol_of = {sym: slug for symbols, _, _, slug in BRANDS for sym in symbols}
        lines = ['// Company brand marks: Simple Icons path data and brand colour, generated by build_company_glyphs.py.',
                 '// Provenance: company-manifest.json and README.md. Do not edit by hand.',
                 'export const COMPANY_GLYPHS = {']
        lines += [f'  {json.dumps(slug)}: {json.dumps(g, ensure_ascii=False)},' for slug, g in sorted(glyphs.items())]
        lines += ['};', 'export const COMPANY_SYMBOLS = {']
        lines += [f'  {json.dumps(sym)}: {json.dumps(slug)},' for sym, slug in sorted(symbol_of.items())]
        lines += ['};', '']
        (HERE / 'company-glyphs.js').write_text('\n'.join(lines), encoding='utf-8', newline='\n')
        (HERE / 'company-manifest.json').write_text(json.dumps(sorted(manifest, key=lambda x: x['symbol']), indent=2) + '\n',
                                                    encoding='utf-8', newline='\n')
        print(f'{len(glyphs)} marks for {len(symbol_of)} symbols')
        return 0
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == '__main__':
    sys.exit(main())
