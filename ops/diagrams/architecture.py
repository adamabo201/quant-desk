"""The desk's architecture: every runtime, delivery, operations and research connection, with its protocol and port.

Each node, port and edge is read from the code and config named on it: terraform/prod_vm.tf (firewall prod_web,
prod_ssh_iap), terraform/global/network.tf (the default VPC rules), terraform/prod_vm.cloud-init.yaml (caddy :80/:443,
desk:8080 on the docker network `desk`, desk-watch, secrets at start), terminal/split.py, terminal/scheduler.py,
lab/core/backup.py, terraform/global/monitoring.tf, .github/workflows/deploy.yml
and alerts.yml, and ops/pc/. The Mermaid views of the same facts are in docs/architecture/overview.md:
change both together. Names only: no project id, IP address (Google's published IAP range aside), account number or
secret value.

Drawn with ops/diagrams/svgdraw.py (plain SVG, no third-party package). `python3 ops/diagrams/render.py architecture`
writes the committed docs/architecture/diagrams/architecture.svg; run alone, this script writes a preview to the
ignored ops/diagrams/out/.
"""
from __future__ import annotations

import argparse
from pathlib import Path

from svgdraw import Box, Diagram, Flow

DEFAULT_OUT = Path(__file__).resolve().parent / 'out' / 'desk-architecture'

REQUEST = Flow('request', 'Request path', '#2563eb')
TRADING = Flow('trading', 'Trading and data (outbound)', '#059669')
DELIVERY = Flow('delivery', 'Delivery: commit to production', '#7c3aed')
OPS = Flow('ops', 'Operations, security and monitoring', '#d97706')
RESEARCH = Flow('research', "Research on the owner's PC", '#0891b2')

GCP, GH, CF, PY, PC = '#4285f4', '#24292f', '#f38020', '#3776ab', '#0078d4'


def build() -> Diagram:
    d = Diagram(2270, 1380, 'Research desk · production architecture',
                'Paper and demo accounts only · one GCP VM behind Cloudflare at example.com · every line is '
                'numbered, carries its protocol and port, and moves in the direction the traffic flows')
    d.flows = [REQUEST, TRADING, DELIVERY, OPS, RESEARCH]

    # ---- zones ------------------------------------------------------------------------------------------------
    d.zone(Box(30, 160, 260, 170), 'USERS')
    d.zone(Box(330, 160, 220, 170), 'CLOUDFLARE EDGE', color='#c2410c', icon='cloudflare')
    d.zone(Box(580, 110, 765, 1160), 'GOOGLE CLOUD PROJECT', 'europe-west4 · us-central1', color='#1a73e8', icon='googlecloud',
           fill='#f8fbff')
    d.zone(Box(600, 150, 710, 480), 'VM desk-prod · e2-small · Container-Optimized OS', 'europe-west4-a · static IP', icon='gce',
           color='#1e40af')
    d.zone(Box(620, 300, 670, 190), 'CONTAINER desk', 'tini · DESK_PROCESS=split · docker network desk', icon='docker',
           color='#3776ab', dashed=True)
    d.zone(Box(600, 660, 710, 210), 'PLATFORM SERVICES', 'Google APIs over HTTPS 443', color='#1a73e8')
    d.zone(Box(600, 890, 710, 210), 'DELIVERY · CI/CD', 'us-central1 build · keyless deploy', color='#6d28d9')
    d.zone(Box(30, 870, 510, 235), 'GITHUB', 'github.com', color='#24292f', icon='github')
    d.zone(Box(30, 1130, 510, 215), "OWNER'S PC · WINDOWS 11", 'WSL Ubuntu-24.04', color='#0e7490')
    d.zone(Box(1480, 150, 280, 580), 'EXTERNAL APIS', 'outbound · HTTPS 443', color='#047857')

    # ---- nodes ------------------------------------------------------------------------------------------------
    d.node('owner', Box(50, 205, 220, 80), 'Owner', ('browser or phone', 'reads the terminal (read-only)',
                                                      'merges PRs, owns the switches'), 'YOU', '#334155')
    d.node('cf', Box(345, 205, 190, 80), 'example.com', ('DNS, proxy, TLS Full (strict)', 'set in the dashboard',
                                                            'not in terraform'), 'CF', CF, icon='cloudflare')
    d.node('caddy', Box(655, 200, 230, 70), 'Caddy', ('reverse proxy, automatic TLS', '80 → 443 redirect'),
           'TLS', '#1f88c0', ':443', icon='caddy')
    d.node('web', Box(645, 350, 250, 100), 'Web process', ('terminal/service.py · stdlib HTTP', '/api/*, /healthz, UI',
                                                           'POST only /api/inbox, sign-in'), 'WEB', PY, ':8080', icon='python')
    d.node('trader', Box(1025, 350, 250, 100), 'Trader process', ('terminal/scheduler.py CADENCE jobs',
                                                                 'orders, scanners, ledger, alerts', 'no HTTP port'),
           'BOT', PY, icon='python')
    d.node('disk', Box(720, 530, 280, 70), 'Persistent disk desk-prod-data', ('desk.sqlite (ADR 0028), state.json, jsonl',
                                                                              'snapshot daily 04:00 UTC, kept 14 d'), 'PD',
           GCP, icon='pd')
    d.node('host', Box(1100, 530, 190, 70), 'COS host · systemd', ('desk, caddy, desk-watch', 'metadata server, HTTP 80'), 'OS', GCP, icon='cos')
    d.node('iap', Box(620, 700, 210, 60), 'Identity-Aware Proxy', ('SSH tunnel for operators',), 'IAP', GCP, icon='iap')
    d.node('logging', Box(850, 700, 200, 60), 'Cloud Logging', ('container and host logs',), 'LOG', GCP, icon='logging')
    d.node('secrets', Box(1090, 700, 200, 60), 'Secret Manager', ('switches and API keys',), 'SM', GCP, icon='secrets')
    d.node('monitoring', Box(620, 790, 210, 60), 'Cloud Monitoring', ('uptime /healthz every 300 s',
                                                                      'log alerts → owner e-mail'), 'MON', GCP, icon='monitoring')
    d.node('budget', Box(850, 790, 200, 60), 'Billing budget', ('actual and forecast alerts',), '$', GCP, icon='billing')
    d.node('backups', Box(1090, 790, 200, 60), 'GCS desk-backups', ('us-central1 · hourly + nightly',
                                                                    '14 dailies · 48 hourlies'), 'GCS', GCP, icon='gcs')
    d.node('build', Box(870, 945, 180, 60), 'Cloud Build', ('builds the image',), 'CB', GCP, icon='build')
    d.node('wif', Box(870, 1025, 180, 60), 'Workload Identity', ('OIDC, main branch only',), 'WIF', GCP, icon='wif')
    d.node('registry', Box(1090, 945, 200, 60), 'Artifact Registry', ('desk',), 'AR', GCP, icon='registry')
    d.node('repo', Box(50, 935, 220, 70), 'Repository', ('branches develop, main, data', 'PRs, rulesets, issues'),
           'GH', GH, icon='github')
    d.node('actions', Box(300, 935, 220, 150), 'GitHub Actions', ('hosted arm: deploy.yml,',
                                                                 'infra.yml, gates, alerts', 'watchdog; PC: PR jobs'),
           'GHA', GH, icon='actions')
    d.node('tasks', Box(50, 1185, 220, 60), 'Task Scheduler', ('research weekly, ideas nightly', 'ops/pc/pc_loop.ps1'),
           'TS', PC)
    d.node('wsl', Box(300, 1185, 220, 60), 'WSL research loop', ('pc_loop.sh, research_local.sh', 'runner label pc'),
           'WSL', PC, icon='ubuntu')
    d.node('ollama', Box(300, 1270, 220, 55), 'Ollama', ('local model, LAB_OLLAMA_MODEL',), 'LLM', PC, ':11434', icon='ollama')
    d.node('alpaca', Box(1500, 196, 240, 64), 'Alpaca paper', ('strategy and explore accounts', 'orders, positions, bars'),
           'ALP', '#ca8a04')
    d.node('venues', Box(1500, 282, 240, 64), 'Demo venues', ('OKX demo, Bybit demo', 'Kalshi demo'), 'DMO',
           '#ca8a04')
    d.node('data', Box(1500, 368, 240, 64), 'Market data (read-only)', ('Coinbase, Kalshi, Polymarket,',
                                                                        'FRED, Yahoo, Cboe, SEC, Treasury'), 'MD',
           '#047857')
    d.node('gemini', Box(1500, 454, 240, 64), 'Google AI Studio', ('Gemini, 1 capped call per job run',), 'AI',
           '#047857', icon='gemini')
    d.node('vertex', Box(1500, 540, 240, 64), 'Vertex AI', ('Gemini fallback on an AI Studio error',), 'VTX', GCP, icon='vertex')
    d.node('github_api', Box(1500, 626, 240, 64), 'GitHub REST API', ('issues labelled alert:<class>',), 'GH', GH, icon='github')

    # ---- 1 to 4: the request path -----------------------------------------------------------------------------
    d.edge(1, REQUEST, [(270, 245), (345, 245)], 'owner', 'cf', 'HTTPS 443', 'pages and /api over TLS', badge_xy=(307, 245), pill='above')
    d.edge(2, REQUEST, [(535, 245), (655, 245)], 'cf', 'caddy', 'HTTPS 443',
           'proxied; firewall prod_web admits Cloudflare IPv4 only', badge_xy=(560, 245), pill='above')
    d.edge(3, REQUEST, [(770, 270), (770, 350)], 'caddy', 'web', 'HTTP 8080', 'reverse_proxy desk:8080, docker network', badge_xy=(770, 286))
    d.edge(4, REQUEST, [(800, 450), (800, 530)], 'web', 'disk', '', 'reads SQLite; writes only inbox and sessions')

    # ---- 5 to 13: trading and data ----------------------------------------------------------------------------
    d.edge(5, TRADING, [(1025, 400), (895, 400)], 'trader', 'web', '', 'job records as pickles in /dev/shm',
           dashed=True)
    d.edge(6, TRADING, [(1045, 450), (1045, 565), (1000, 565)], 'trader', 'disk', '',
           'SQLite ledger, state.json, jsonl', badge_at=.35)
    out = [('alpaca', 360, 1380, 'paper orders and fills'), ('venues', 380, 1395, 'demo orders (crypto, Kalshi)'),
           ('data', 400, None, 'quotes, bars, macro, filings'), ('gemini', 420, 1410, 'briefs, forecasts, AI ideas'),
           ('vertex', 435, 1395, 'only after an AI Studio error'), ('github_api', 448, 1380, 'alerts job, hourly')]
    for step, (key, y, corridor, purpose) in enumerate(out, 7):
        ty = d.nodes[key].cy
        pts = [(1275, y), (1500, y)] if corridor is None else [(1275, y), (corridor, y), (corridor, ty), (1500, ty)]
        d.edge(step, TRADING, pts, 'trader', key, 'HTTPS 443', purpose, dashed=key == 'vertex',
               badge_xy=(1450, ty), pill=None)
    d.edge(13, TRADING, [(1250, 450), (1250, 470), (1325, 470), (1325, 820), (1290, 820)], 'trader', 'backups',
           'HTTPS 443', 'GCS JSON API, hourly and nightly archives', badge_xy=(1325, 645), pill=None)

    # ---- 14 to 18: delivery -----------------------------------------------------------------------------------
    d.edge(14, DELIVERY, [(270, 970), (300, 970)], 'repo', 'actions', '', 'push to main, PR events', badge_at=.5)
    d.edge(15, DELIVERY, [(520, 965), (870, 965)], 'actions', 'build', 'HTTPS 443',
           'deploy.yml, hosted: gcloud builds submit', badge_xy=(700, 965), pill='above')
    d.edge(16, DELIVERY, [(1050, 975), (1090, 975)], 'build', 'registry', 'HTTPS 443', 'push desk:<sha12>', pill=None)
    d.edge(17, DELIVERY, [(520, 945), (560, 945), (560, 925), (1062, 925), (1062, 560), (1100, 560)], 'actions', 'host',
           'HTTPS 443', 'set desk-image metadata; desk-watch restarts desk', badge_xy=(1062, 680), pill=None)
    d.edge(18, DELIVERY, [(1110, 945), (1110, 915), (1078, 915), (1078, 585), (1100, 585)], 'registry', 'host',
           'HTTPS 443', 'docker pull the image tag', badge_xy=(1078, 775), pill=None)

    # ---- 19 to 25: operations, security and monitoring --------------------------------------------------------
    d.edge(19, OPS, [(520, 1055), (870, 1055)], 'actions', 'wif', 'OIDC',
           'token exchange for the deploy identity', badge_xy=(700, 1055), pill='above')
    d.edge(20, OPS, [(1195, 700), (1195, 600)], 'secrets', 'host', 'HTTPS 443',
           'read at each container start into the container env', badge_xy=(1195, 645))
    d.edge(21, OPS, [(725, 700), (725, 630)], 'iap', 'host', 'SSH 22', 'prod_ssh_iap: 35.235.240.0/20 only',
           badge_xy=(725, 645))
    d.edge(22, OPS, [(950, 630), (950, 700)], 'host', 'logging', 'HTTPS 443', 'stdout and journal shipped by COS', badge_xy=(950, 645))
    d.edge(23, OPS, [(620, 820), (470, 820), (470, 285)], 'monitoring', 'cf', 'HTTPS 443',
           'GET /healthz from three regions; alert after 2', badge_at=.62)
    d.edge(24, OPS, [(420, 935), (420, 285)], 'actions', 'cf', 'HTTPS 443', 'alerts.yml watchdog GET /healthz, hourly',
           badge_at=.35)

    # ---- 25 to 27: research on the owner's PC -----------------------------------------------------------------
    d.edge(25, RESEARCH, [(270, 1215), (300, 1215)], 'tasks', 'wsl', '', 'wsl.exe starts the scheduled loop')
    d.edge(26, RESEARCH, [(410, 1245), (410, 1270)], 'wsl', 'ollama', '', 'HTTP 127.0.0.1:11434, local model')
    d.edge(27, RESEARCH, [(410, 1185), (410, 1085)], 'wsl', 'actions', 'HTTPS 443',
           'git push, gh pr create, runner long-poll', badge_xy=(410, 1117))

    # ---- the security boundary: what may reach the VM -----------------------------------------------------------
    d.note('<g><rect x="594" y="214" width="12" height="62" rx="3" fill="#b91c1c"/>'
           '<text x="600" y="296" class="warn" text-anchor="middle" fill="#b91c1c">FW</text></g>')
    d.table(Box(1800, 110, 440, 1240), 'Traffic flows')
    legend(d, Box(30, 360, 360, 490))
    return d


def legend(d: Diagram, box: Box) -> None:
    rows = [f'<g class="legend"><rect x="{box.x}" y="{box.y}" width="{box.w}" height="{box.h}" rx="14" '
            f'fill="#ffffff" stroke="#cbd5e1"/><text x="{box.x + 18}" y="{box.y + 28}" class="tt">Legend</text>']
    y = box.y + 54
    for f in d.flows:
        rows.append(f'<line x1="{box.x + 18}" y1="{y}" x2="{box.x + 58}" y2="{y}" stroke="{f.color}" '
                    f'stroke-width="3"/><text x="{box.x + 70}" y="{y + 4}" class="lg">{f.label}</text>')
        y += 22
    y += 4
    rows.append(f'<line x1="{box.x + 18}" y1="{y}" x2="{box.x + 58}" y2="{y}" stroke="{MUTED_LINE}" stroke-width="2" '
                f'stroke-dasharray="7 5"/><text x="{box.x + 70}" y="{y + 4}" class="lg">dashed: async, fallback or '
                f'control</text>')
    y += 24
    rows.append(f'<circle cx="{box.x + 28}" cy="{y}" r="9" fill="{MUTED_LINE}"/><text x="{box.x + 28}" y="{y + 3.6}" '
                f'class="bn" text-anchor="middle">7</text><rect x="{box.x + 42}" y="{y - 9}" width="74" height="18" '
                f'rx="9" fill="#fff" stroke="{MUTED_LINE}"/><text x="{box.x + 79}" y="{y + 3.5}" class="pl" '
                f'text-anchor="middle" fill="{MUTED_LINE}">HTTPS 443</text><text x="{box.x + 126}" y="{y + 4}" '
                f'class="lg">step and protocol on the wire</text>')
    y += 24
    rows.append(f'<rect x="{box.x + 18}" y="{y - 9}" width="44" height="17" rx="8.5" fill="#0f172a"/><text '
                f'x="{box.x + 40}" y="{y + 3}" class="pp" text-anchor="middle">:8080</text><text x="{box.x + 70}" '
                f'y="{y + 4}" class="lg">a listening port</text>')
    y += 34
    rows.append(f'<text x="{box.x + 18}" y="{y}" class="tg" fill="#b91c1c">SECURITY BOUNDARIES</text>')
    for line in ('FW  ingress 80/443: Cloudflare IPv4 only (prod_web)', '      ingress 22: IAP 35.235.240.0/20 only',
                 'Secrets: Secret Manager → container env at start',
                 'Orders: paper and demo endpoints only'):
        y += 18
        rows.append(f'<text x="{box.x + 18}" y="{y}" class="lm">{line}</text>')
    y += 26
    rows.append(f'<text x="{box.x + 18}" y="{y}" class="warn">⚠ default VPC rules still admit 22, 3389 from</text>')
    rows.append(f'<text x="{box.x + 18}" y="{y + 16}" class="warn">   0.0.0.0/0, plus all VPC-internal traffic</text>')
    rows.append('</g>')
    d.note(''.join(rows))


MUTED_LINE = '#475569'


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--out', type=Path, default=DEFAULT_OUT, help='output path without the .svg suffix')
    out = parser.parse_args().out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.with_suffix('.svg').write_text(build().render(), encoding='utf-8', newline='\n')


if __name__ == '__main__':
    main()
