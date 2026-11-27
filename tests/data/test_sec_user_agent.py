"""One SEC EDGAR User-Agent (#2496): ``lab.data.filings.UA`` is its only home, and every SEC client sends it. The
network is never touched."""
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lab.data import alt, filings
from lab.research.studies import earnings_drift_data as edd

ROOT = Path(__file__).resolve().parents[2]
HOME = ROOT / 'lab' / 'data' / 'filings.py'
SCANNED = ('lab', 'terminal', 'ops', 'tests')
CONTACT_UA = re.compile(r"""['"]User-Agent['"]\s*:\s*['"][^'"]*@""")


class FakeResponse:
    headers: dict = {}

    def __init__(self, body: bytes):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self.body


def capture(sent: list, body: bytes = b'{}'):
    def urlopen(req, timeout=None):
        sent.append(req)
        return FakeResponse(body)
    return urlopen


class OneHome(unittest.TestCase):
    def test_the_contact_lives_only_in_filings(self):
        contact = next(w for w in filings.UA['User-Agent'].split() if '@' in w)
        offenders = []
        for top in SCANNED:
            for path in (ROOT / top).rglob('*.py'):
                if path == HOME or 'worktrees' in path.relative_to(ROOT).parts:
                    continue
                text = path.read_text(encoding='utf-8', errors='replace')
                if contact in text or CONTACT_UA.search(text):
                    offenders.append(str(path.relative_to(ROOT)))
        self.assertEqual(offenders, [], 'import lab.data.filings.UA instead of defining an SEC User-Agent')


class ClientsSendIt(unittest.TestCase):
    def test_filings_client_sends_the_configured_user_agent(self):
        sent: list = []
        with patch.object(filings.urllib.request, 'urlopen', capture(sent)):
            filings._get(filings.TICKERS)
        self.assertEqual(sent[0].get_header('User-agent'), filings.UA['User-Agent'])

    def test_alt_company_facts_send_the_configured_user_agent(self):
        sent: list = []
        with tempfile.TemporaryDirectory() as tmp, patch.object(alt, 'ALT', Path(tmp)), \
                patch.object(alt.urllib.request, 'urlopen', capture(sent, json.dumps({}).encode())):
            alt.cik_map(refresh=True)
        self.assertEqual(sent[0].get_header('User-agent'), filings.UA['User-Agent'])

    def test_earnings_drift_study_sends_the_configured_user_agent(self):
        sent: list = []
        with patch.object(edd.urllib.request, 'urlopen', capture(sent)):
            edd._get(edd.CIK_LOOKUP, {'Accept-Encoding': 'identity'})
        self.assertEqual(sent[0].get_header('User-agent'), filings.UA['User-Agent'])
        self.assertEqual(sent[0].get_header('Accept-encoding'), 'identity')


if __name__ == '__main__':
    unittest.main()
