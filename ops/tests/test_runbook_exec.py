"""Every documented `docker exec desk` on production passes the trader's state paths (#2419).

`terminal/scheduler.py` sets `LAB_LIVE_DIR` and `LAB_CACHE` only inside the service process, so a bare
`docker exec desk python -m ...` reads lab.trading.live's development default (`/app/data/live`), not the volume.
`lab fence` resolves the volume itself (#373) and is exempt. Deterministic, no AI (ADR 0013).
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NEEDS = ('-e LAB_LIVE_DIR=/app/outputs/trading-desk/data/lab-live', '-e LAB_CACHE=/app/outputs/trading-desk/data/lab-cache')
EXEC = re.compile(r'docker exec\b[^\n`]*')


def bare_execs(text: str) -> list[str]:
    """The `docker exec ... desk` commands in `text` that miss a state path and are not `lab fence`."""
    return [m for m in EXEC.findall(re.sub(r'\s*\\\n\s*', ' ', text))  # a `\` continuation joins its next line
            if re.search(r'\bdesk\b', m) and 'lab fence' not in m and not all(n in m for n in NEEDS)]


def scan() -> dict[str, list[str]]:
    docs = [*ROOT.glob('docs/**/*.md'), *ROOT.glob('.claude/skills/**/*.md'), *ROOT.glob('.claude/agents/*.md')]
    return {p.relative_to(ROOT).as_posix(): found for p in sorted(docs)
            if (found := bare_execs(p.read_text(encoding='utf-8')))}


class RunbookExec(unittest.TestCase):
    def test_every_documented_exec_reads_the_volume(self):
        self.assertEqual(scan(), {}, f'add {" ".join(NEEDS)} after `docker exec` (#2419)')

    def test_a_bare_exec_is_caught(self):
        self.assertEqual(bare_execs('`ssh -- sudo docker exec desk python -m lab.trading.probe`'),
                         ['docker exec desk python -m lab.trading.probe'])
        self.assertEqual(bare_execs(f'sudo docker exec {" ".join(NEEDS)} desk "$@"'), [])
        self.assertEqual(bare_execs('sudo docker exec desk python3 -m lab fence status'), [])
        self.assertEqual(bare_execs('sudo docker exec \\\n  desk python -m lab.trading.live'),
                         ['docker exec desk python -m lab.trading.live'])


if __name__ == '__main__':
    unittest.main()
