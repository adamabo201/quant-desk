"""`ops/diagrams/svgdraw.py` and the architecture it draws: the layout guards hold and the picture renders.

The guards are what keep the diagram presentable as it changes: no card on another, no diagonal line, every step
numbered 1..n and listed in the traffic table. Deterministic, pure Python, no network (ADR 0013).
"""
import os
import re
import sys
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'diagrams'))
import architecture  # noqa: E402
import vendor_icons  # noqa: E402
from svgdraw import Box, Diagram, Flow  # noqa: E402

SVG = '{http://www.w3.org/2000/svg}'
F = Flow('f', 'flow', '#000000')


def small() -> Diagram:
    d = Diagram(400, 200, 't', 's')
    d.flows = [F]
    d.node('a', Box(10, 10, 100, 50), 'A')
    d.node('b', Box(200, 10, 100, 50), 'B')
    return d


class Guards(unittest.TestCase):
    def test_a_diagonal_segment_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'not horizontal or vertical'):
            small().edge(1, F, [(110, 35), (200, 40)], 'a', 'b', '', 'x')

    def test_overlapping_cards_are_refused(self):
        d = small()
        d.node('c', Box(50, 30, 100, 50), 'C')
        with self.assertRaisesRegex(ValueError, 'overlapping'):
            d.render()

    def test_steps_must_run_one_to_n(self):
        d = small()
        d.edge(2, F, [(110, 35), (200, 35)], 'a', 'b', '', 'x')
        with self.assertRaisesRegex(ValueError, 'without gaps'):
            d.render()

    def test_an_edge_to_an_unknown_node_is_refused(self):
        d = small()
        d.edge(1, F, [(110, 35), (200, 35)], 'a', 'nowhere', '', 'x')
        with self.assertRaisesRegex(ValueError, 'unknown nodes'):
            d.render()

    def test_elbows_are_rounded_and_end_on_the_target(self):
        d = Diagram.path_d([(0, 0), (100, 0), (100, 50)])
        self.assertIn('Q100,0', d)
        self.assertTrue(d.endswith('L100,50'))


class Architecture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.diagram = architecture.build()
        cls.svg = cls.diagram.render()

    def test_renders_valid_svg(self):
        root = ET.fromstring(self.svg)
        self.assertEqual(root.tag, f'{SVG}svg')
        self.assertTrue(root.find(f'{SVG}title').text)

    def test_every_step_has_a_table_row_and_every_network_edge_a_port(self):
        for e in self.diagram.edges:
            self.assertIn(f'>{e.step}</text><text', self.svg)
        network = [e for e in self.diagram.edges if e.port]
        self.assertTrue(all(e.port.split()[-1].isdigit() or e.port == 'OIDC' for e in network))

    def test_names_no_secret_project_or_address(self):
        # Only public facts: Google's IAP range, localhost and the open-world 0.0.0.0 of the warning.
        text = re.sub(r'<symbol .*?</symbol>', '', self.svg)  # icon path data is numbers, not addresses
        ips = set(re.findall(r'\b\d{1,3}(?:\.\d{1,3}){3}\b', text))
        self.assertLessEqual(ips, {'35.235.240.0', '127.0.0.1', '0.0.0.0'})


class Icons(unittest.TestCase):
    """icons.json holds plain shapes only, each with its pinned source; the cleaner refuses anything else."""

    def test_every_vendored_icon_is_plain_geometry_with_provenance(self):
        icons = Diagram(1, 1, '', '').icons
        self.assertEqual(set(icons), set(vendor_icons.SOURCES))
        for name, icon in icons.items():
            self.assertNotRegex(icon['body'], r'(?i)<(?!/?(?:g|path|circle|rect|polygon|polyline|ellipse|line)\b)',
                                name)
            self.assertNotRegex(icon['body'], r'(?i)href|url\(|script|on\w+=|style', name)
            self.assertEqual(len(icon['sha256']), 64, name)
            self.assertTrue(icon['source'].startswith('https://'), name)

    def test_the_cleaner_keeps_class_colours_and_drops_the_rest(self):
        svg = (b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><defs><style>.a{fill:#4285f4;}'
               b'</style></defs><title>t</title><script>x()</script><rect class="a" width="4" height="2" '
               b'onclick="x()"/><image href="https://example.com/x.png"/></svg>')
        view, body = vendor_icons.clean(svg)
        self.assertEqual(view, '0 0 24 24')
        self.assertEqual(body, '<rect fill="#4285f4" width="4" height="2"/>')

    def test_an_unsafe_value_is_refused(self):
        with self.assertRaises(ValueError):
            vendor_icons.clean(b'<svg xmlns="http://www.w3.org/2000/svg"><path fill="url(#x)" d="M0 0"/></svg>')

    def test_the_architecture_embeds_each_used_icon_once(self):
        svg = architecture.build().render()
        for name in ('cloudflare', 'docker', 'github', 'python'):
            self.assertEqual(svg.count(f'<symbol id="ic-{name}"'), 1)


if __name__ == '__main__':
    unittest.main()
