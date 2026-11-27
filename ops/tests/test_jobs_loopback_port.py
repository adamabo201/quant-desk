"""The routine jobs read the desk over loopback on the port the service listens on (terminal/service.py main):
production sets no PORT, and a default of 8765 left the desk analyst and brief jobs on load_error from the move to GCP
until 2026-11-03."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT = re.compile(r"os\.environ\.get\('PORT', '(\d+)'\)")


class LoopbackPort(unittest.TestCase):
    def test_every_loopback_default_is_the_services(self):
        family = [ROOT / 'terminal/service.py', *sorted((ROOT / 'terminal').glob('view_*.py'))]  # its parts: #2491
        service = [port for p in family for port in DEFAULT.findall(p.read_text(encoding='utf-8'))]
        self.assertEqual(set(service), {'8080'})
        for path in ('ops/jobs/desk_brief.py', 'ops/jobs/desk_analyst.py', 'terminal/scheduler.py'):
            self.assertEqual(set(DEFAULT.findall((ROOT / path).read_text(encoding='utf-8'))), {'8080'}, path)


if __name__ == '__main__':
    unittest.main()
