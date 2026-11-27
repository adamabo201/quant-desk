"""The changelog fold writes UTF-8 whatever the platform's default encoding is.

On the owner's Windows PC Python defaults to cp1252, and the fold of a fragment holding a non-Latin-1 character
("→") crashed `ops/release.sh` halfway (2026-11-09): the release stopped and left generated files in the tree.
"""
import builtins
import os
import tempfile
import unittest
from unittest import mock

from ops import changelog


class FoldEncoding(unittest.TestCase):
    def test_the_fold_writes_utf8_and_keeps_every_character(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, changelog.DIR))
            with open(os.path.join(root, changelog.DIR, 'x.md'), 'w', encoding='utf-8') as f:
                f.write('### A → B\nPrices in ¢ and ₪ survive the fold.\n')
            real_open = builtins.open
            seen = []

            def spy(path, mode='r', *args, **kwargs):
                if 'w' in mode and str(path).endswith(changelog.CHANGELOG):
                    seen.append(kwargs.get('encoding'))
                return real_open(path, mode, *args, **kwargs)

            with mock.patch('builtins.open', spy):
                self.assertEqual(changelog.apply(root), ['x.md'])
            self.assertEqual(seen, ['utf-8'])  # never the platform default
            with real_open(os.path.join(root, changelog.CHANGELOG), encoding='utf-8') as f:
                text = f.read()
            self.assertIn('A → B', text)
            self.assertIn('¢ and ₪', text)


if __name__ == '__main__':
    unittest.main()
