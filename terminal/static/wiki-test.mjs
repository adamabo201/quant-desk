// System -> Wiki (#2053): the markdown renderer and its safety, the link rules, the page states, the segment, the route
// and the command bar. The renderer is the only place wiki text becomes HTML, so its tests are the XSS tests.
import test from 'node:test';
import assert from 'node:assert/strict';
import {existsSync, readFileSync, readdirSync} from 'node:fs';
import {renderMarkdown, resolveImage, resolveLink, REPO_URL} from './markdown.js';
import {esc} from './units.js';
import {wikiPage, wikiItems, wikiHash, wikiName, WIKI_NAME} from './wiki.js';
import * as M from './v2-model.js';
import * as W from './workspace.js';

const md = (s, page) => renderMarkdown(s, page);
const GH = `${REPO_URL}/blob/develop`;

test('headings, paragraphs, bold, italic and inline code', () => {
  assert.equal(md('# Title\n\nSome **bold**, _italic_, *also* and `code`.'),
    '<h2>Title</h2><p>Some <strong>bold</strong>, <em>italic</em>, <em>also</em> and <code>code</code>.</p>');
  assert.equal(md('### Deep\n#### Deeper\n###### Deepest'), '<h4>Deep</h4><h5>Deeper</h5><h6>Deepest</h6>');
  assert.equal(md('one\ntwo\n\nthree'), '<p>one two</p><p>three</p>');
  assert.equal(md('snake_case_name and 2 * 3 * 4'), '<p>snake_case_name and 2 * 3 * 4</p>');
});

test('lists nest by indent, ordered and unordered stay apart', () => {
  assert.equal(md('- a\n  - b\n  - c\n- d'), '<ul><li>a<ul><li>b</li><li>c</li></ul></li><li>d</li></ul>');
  assert.equal(md('1. one\n   continued\n2. two'), '<ol><li>one continued</li><li>two</li></ol>');
  assert.equal(md('- a\n\n1. b'), '<ul><li>a</li></ul><ol><li>b</li></ol>');
});

test('tables with alignment, escaped pipes and short rows', () => {
  const html = md('| a | b |\n|:--|--:|\n| 1 | x \\| y |\n| 2 |');
  assert.match(html, /<th>a<\/th><th class="md-r">b<\/th>/);
  assert.match(html, /<td data-label="a">1<\/td><td class="md-r" data-label="b">x \| y<\/td>/);
  assert.match(html, /<td data-label="a">2<\/td><td class="md-r" data-label="b"><\/td>/);
  assert.equal(md('a | b\nnot a table'), '<p>a | b not a table</p>');
});

test('fenced code is shown as text, with its language as a class only', () => {
  assert.equal(md('```js\n<b>x</b> & `y`\n```'), '<pre class="md-pre"><code class="lang-js">&lt;b&gt;x&lt;/b&gt; &amp; &#96;y&#96;</code></pre>');
  assert.equal(md('~~~\nplain\n~~~\nafter'), '<pre class="md-pre"><code>plain</code></pre><p>after</p>');
  assert.equal(md('```js"onmouseover="x\ncode\n```'), '<pre class="md-pre"><code class="lang-js">code</code></pre>');  // the class takes \w+- only
  assert.equal(md('```\nnever closed'), '<pre class="md-pre"><code>never closed</code></pre>');
});

test('block quotes, rules and backslash escapes', () => {
  assert.equal(md('> quoted\n> more\n\n---'), '<blockquote><p>quoted more</p></blockquote><hr>');
  assert.equal(md(String.raw`\*not italic\* and \[not a link\](x)`), '<p>*not italic* and [not a link](x)</p>');
});

test('XSS: raw HTML is shown as text, never rendered', () => {
  for (const attack of ['<script>alert(1)</script>', '<img src=x onerror=alert(1)>', '<svg onload=alert(1)>', '<a href="javascript:alert(1)">x</a>',
    '<iframe src="https://evil"></iframe>', '"><script>alert(1)</script>', '<style>*{display:none}</style>']) {
    const html = md(`before ${attack} after\n\n${attack}`);
    assert.doesNotMatch(html, /<(script|img|svg|iframe|style|a href="javascript)/i, attack);
    assert.match(html, /&lt;/, attack);
  }
  assert.equal(md('<!-- hidden <script>alert(1)</script> -->\n\ntext'), '<p>text</p>');  // a comment is dropped, not passed through
  assert.doesNotMatch(md('<!--\n<script>x</script>\n-->\ntext'), /script/);
});

test('XSS: an onerror or onclick attribute cannot ride in a link, image or heading', () => {
  const html = md('![x](x" onerror="alert(1))\n\n[a" onclick="alert(1)](https://example.com/" onmouseover="x)\n\n# <img src=x onerror=alert(1)>');
  assert.doesNotMatch(html, /<img/);
  assert.doesNotMatch(html, /<[^>]*\son\w+\s*=/, html);  // the text may say onerror=, no tag may carry it
  assert.doesNotMatch(md('[x](https://example.com/a"onfocus="alert(1))'), /onfocus="/);
});

test('XSS: only https, wiki and repo targets become links', () => {
  for (const bad of ['javascript:alert(1)', 'JaVaScRiPt:alert(1)', ' javascript:alert(1)', 'java\tscript:alert(1)', 'data:text/html,<script>alert(1)</script>',
    'vbscript:x', 'http://example.com', 'mailto:a@b.c', 'ftp://example.com', '//evil.example/x', 'file:///etc/passwd', '%6aavascript:alert(1)',
    '\\\\evil\\share', '#only-an-anchor', '', 'https://']) {
    assert.equal(resolveLink(bad, 'Home'), null, bad);
    const html = md(`[label](${bad})`);
    assert.doesNotMatch(html, /<a /, bad);
  }
  assert.equal(md('[label](javascript:alert(1))'), '<p>label</p>');
  assert.match(md('[x](javascript&colon;alert(1))'), /<a href="https:\/\/github\.com\//);  // entities are not decoded: it is a file name, not a scheme
  assert.deepEqual(resolveLink('https://example.com/a?b=1#c'), {kind: 'external', href: 'https://example.com/a?b=1#c'});
});

test('links: wiki pages open in the terminal, repo files on GitHub in a new tab, https in a new tab', () => {
  assert.deepEqual(resolveLink('Glossary.md', 'Home'), {kind: 'wiki', href: '#system/wiki/Glossary'});
  assert.deepEqual(resolveLink('Sessions/2026-11-09.md', 'Home'), {kind: 'wiki', href: '#system/wiki/Sessions/2026-11-09'});
  assert.deepEqual(resolveLink('../Home.md', 'Sessions/2026-11-09'), {kind: 'wiki', href: '#system/wiki/Home'});
  assert.deepEqual(resolveLink('Glossary.md#pass', 'Home'), {kind: 'wiki', href: '#system/wiki/Glossary'});
  assert.deepEqual(resolveLink('../../CLAUDE.md', 'Home'), {kind: 'repo', href: `${GH}/CLAUDE.md`});
  assert.deepEqual(resolveLink('../../../CLAUDE.md', 'Sessions/2026-11-09'), {kind: 'repo', href: `${GH}/CLAUDE.md`});
  assert.deepEqual(resolveLink('../product/ui-spec.md', 'Home'), {kind: 'repo', href: `${GH}/docs/product/ui-spec.md`});
  assert.deepEqual(resolveLink('../releases/', 'Home'), {kind: 'repo', href: `${REPO_URL}/tree/develop/docs/releases`});
  assert.deepEqual(resolveLink('Sessions/', 'Home'), {kind: 'repo', href: `${REPO_URL}/tree/develop/docs/wiki/Sessions`});
  assert.equal(resolveLink('../../../../../etc/passwd', 'Home'), null);  // climbing out of the repo
  assert.equal(resolveLink('a b.md', 'Home'), null);
  const html = md('[w](Glossary.md) [r](../../AGENTS.md) [x](https://example.com)');
  assert.match(html, /<a href="#system\/wiki\/Glossary">w<\/a>/);  // in the terminal: no target
  assert.match(html, /<a href="[^"]*\/blob\/develop\/AGENTS\.md" target="_blank" rel="noopener noreferrer" class="md-out"/);
  assert.match(html, /<a href="https:\/\/example\.com\/" target="_blank" rel="noopener noreferrer" class="md-out"/);
  assert.equal([...html.matchAll(/target="_blank"/g)].length, [...html.matchAll(/rel="noopener noreferrer"/g)].length);
});

test('images: a repo diagram is shown from the same origin; any other image is a link, never an <img>', () => {
  assert.equal(resolveImage('../architecture/diagrams/runtime.svg', 'Home'), '/diagrams/runtime.svg');
  assert.equal(resolveImage('../../architecture/diagrams/pc-loop.svg', 'Sessions/2026-11-09'), '/diagrams/pc-loop.svg');
  for (const other of ['https://example.com/x.svg', '../architecture/diagrams/x.png', '../architecture/diagrams/Up.svg',
    '../architecture/diagrams/sub/x.svg', '../architecture/x.svg', 'data:image/svg+xml,x', '//evil/x.svg', '../architecture/diagrams/README.md']) {
    assert.equal(resolveImage(other, 'Home'), null, other);
  }
  assert.equal(md('![Runtime](../architecture/diagrams/runtime.svg)'), '<p><a href="/diagrams/runtime.svg" target="_blank" '
    + 'rel="noopener noreferrer" class="md-figure" title="Opens the full-size diagram"><img class="md-img" src="/diagrams/runtime.svg" '
    + 'alt="Runtime" loading="lazy"></a></p>');
  assert.equal(md('![a "b" <c>](https://example.com/x.png)'), '<p><a href="https://example.com/x.png" target="_blank" '
    + 'rel="noopener noreferrer" class="md-out" title="External link">a &quot;b&quot; &lt;c&gt;</a></p>');
  assert.equal(md('![x](javascript:alert)'), '<p>x</p>');
  assert.equal(md('[![x](../architecture/diagrams/runtime.svg)](Home.md)'), '<p><a href="#system/wiki/Home">x</a></p>');
});

test('a link label is rendered once, with no link inside a link', () => {
  assert.equal(md('[**b** and `c`](Glossary.md)'), '<p><a href="#system/wiki/Glossary"><strong>b</strong> and <code>c</code></a></p>');
  assert.equal((md('[[a](Home.md) b](Glossary.md)').match(/<a /g) || []).length, 1);
});

test('every page in docs/wiki renders: no raw tag, no script, no event handler, links resolved', () => {
  const dir = new URL('../../docs/wiki/', import.meta.url);
  const files = readdirSync(dir, {recursive: true}).filter(f => f.endsWith('.md')).map(f => f.replaceAll('\\', '/'));
  assert.ok(files.length >= 7, 'the wiki ships its pages');
  for (const file of files) {
    const html = md(readFileSync(new URL(file, dir), 'utf8'), file.slice(0, -3));
    assert.doesNotMatch(html, /<(?!\/?(h[2-6]|p|ul|ol|li|a|em|strong|code|pre|blockquote|hr|div|table|thead|tbody|tr|th|td|img)\b)/, file);
    assert.doesNotMatch(html, /\son\w+=|javascript:|<script/i, file);
    for (const [, src] of html.matchAll(/<img [^>]*src="([^"]*)"/g)) {  // an image is a shipped diagram, same origin
      assert.match(src, /^\/diagrams\/[a-z0-9-]+\.svg$/, `${file}: ${src}`);
      assert.ok(existsSync(new URL(`../../docs/architecture${src}`, import.meta.url)), `${file}: ${src}`);
    }
    for (const [, href] of html.matchAll(/<a href="([^"]*)"/g)) assert.match(href, /^(#system\/wiki\/[\w./%-]+|https:\/\/[^\s"]+|\/diagrams\/[a-z0-9-]+\.svg)$/, `${file}: ${href}`);
    assert.doesNotMatch(html, /href="#system\/wiki\/[^"]*\.md/, file);  // the .md suffix never reaches a route
  }
});

test('esc covers the characters that break out of text and attributes', () => {
  assert.equal(esc(`<>&"'\``), '&lt;&gt;&amp;&quot;&#39;&#96;');
  assert.equal(esc(null), '');
});

const LIST = {at: '2026-11-09T18:00:00Z', pages: [
  {name: 'Home', title: 'Research Desk wiki', path: 'docs/wiki/Home.md', updated: '2026-11-09T10:00:00Z'},
  {name: 'Glossary', title: 'Glossary', path: 'docs/wiki/Glossary.md', updated: '2026-11-08T09:00:00Z'},
  {name: 'Sessions/2026-11-09', title: 'Session 2026-11-09', path: 'docs/wiki/Sessions/2026-11-09.md', updated: '2026-11-09T16:30:00Z'}]};
const ENTRY = {...LIST.pages[0], markdown: '# Research Desk wiki\n\nSee [Glossary](Glossary.md) and `AGENTS.md`.'};

test('the page: the answer line first, the list, then the page with "Updated <date>" and its source', () => {
  const html = wikiPage({list: LIST, id: null, entry: ENTRY});
  assert.ok(html.indexOf('class="answer"') < html.indexOf('wiki-nav') && html.indexOf('wiki-nav') < html.indexOf('wiki-doc'));
  assert.match(html, /3 wiki pages, read straight from the repo/);
  assert.match(html, /newest edit 2026-11-09/);
  assert.match(html, /<a href="#system\/wiki\/Home" title="docs\/wiki\/Home\.md" aria-current="page">Research Desk wiki<\/a>/);
  assert.match(html, /<a href="#system\/wiki\/Sessions\/2026-11-09"/);
  assert.match(html, /Updated 2026-11-09/);
  assert.match(html, /href="https:\/\/github\.com\/[^"]*\/blob\/develop\/docs\/wiki\/Home\.md" target="_blank" rel="noopener noreferrer"/);
  assert.match(html, /<h2>Research Desk wiki<\/h2>/);
  assert.match(html, /<a href="#system\/wiki\/Glossary">Glossary<\/a>/);
  assert.doesNotMatch(html, /\sstyle=|\sonclick=/);
});

test('the page: loading, empty, error, not found and an empty file each say what is going on', () => {
  assert.match(wikiPage({}), /role="status" aria-label="Loading the page list"/);
  assert.match(wikiPage({list: LIST, id: 'Glossary'}), /aria-label="Loading the page"/);
  assert.match(wikiPage({list: {pages: []}}), /No pages are shipped with this build[\s\S]*docs\/wiki on GitHub/);
  const down = wikiPage({listFailure: {status: 'HTTP 500'}});
  assert.match(down, /could not be read \(HTTP 500\)/);
  assert.match(down, /data-retry="wiki"/);
  const page = wikiPage({list: LIST, id: 'Glossary', entryFailure: {status: 'no response'}});
  assert.match(page, /could not be read \(no response\)[\s\S]*data-retry="wiki"[\s\S]*docs\/wiki\/Glossary\.md on GitHub/);
  assert.match(page, /aria-current="page">Glossary/);  // the list stays usable when one page fails
  assert.match(wikiPage({list: LIST, id: 'Nope'}), /This page is not in the wiki\. <a href="#system\/wiki\/Home">Open the wiki home/);
  assert.match(wikiPage({list: LIST, id: '../etc/passwd'}), /not in the wiki/);
  assert.match(wikiPage({list: LIST, id: null, entry: {...ENTRY, markdown: '  \n'}}), /This page is empty/);
});

test('a page name is checked before any request, with the same shape the service allows', () => {
  for (const ok of ['Home', 'Sessions/2026-11-09', 'How-the-desk-works']) assert.ok(WIKI_NAME.test(ok), ok);
  for (const bad of ['', '../x', '/etc/passwd', 'a/../b', '.hidden', 'a//b', 'a\\b', 'a.md\0', 'x'.repeat(65), 'a/b/c/d/e']) assert.ok(!WIKI_NAME.test(bad), bad);
  assert.equal(wikiName(null), 'Home');
  assert.equal(wikiHash('Sessions/2026-11-09'), '#system/wiki/Sessions/2026-11-09');
});

test('the segment: System holds Wiki (no sixth tab) and #system/wiki[/page] routes to it', () => {
  assert.equal(M.PAGES.length, 5);
  assert.deepEqual(M.tabOf('system').segments.map(s => s.id), ['health', 'settings', 'wiki']);
  assert.deepEqual(M.parseHash('#system/wiki'), {page: 'wiki', id: null});
  assert.deepEqual(M.parseHash('#system/wiki/Glossary'), {page: 'wiki', id: 'Glossary'});
  assert.deepEqual(M.parseHash('#system/wiki/Sessions/2026-11-09'), {page: 'wiki', id: 'Sessions/2026-11-09'});
  assert.deepEqual(W.parseRoute('#system/wiki/Sessions/2026-11-09'), {page: 'wiki', id: 'Sessions/2026-11-09'});
  assert.deepEqual(M.tabFor('wiki'), {tab: 'system', segment: 'wiki'});
  assert.equal(M.hashFor('wiki'), '#system/wiki');
  assert.equal(M.hashFor('wiki', 'Sessions/2026-11-09'), '#system/wiki/Sessions/2026-11-09');
  assert.equal(M.viewOf('wiki').tab, 'system');
  assert.equal(M.legacyRedirect('#system/wiki/Home'), null);
});

test('the command bar: the WIKI code, the System · Wiki page, and wiki pages by title', () => {
  const code = W.FUNCTIONS.find(f => f.code === 'WIKI');
  assert.equal(code.href, '#system/wiki');
  const items = W.recordItems({wiki: LIST});
  assert.ok(items.some(i => i.kind === 'Page' && i.label === 'System · Wiki' && i.href === '#system/wiki'));
  const found = W.searchRecords(items, 'glossary');
  assert.equal(found[0].kind, 'Wiki');
  assert.equal(found[0].href, '#system/wiki/Glossary');
  assert.equal(W.searchRecords(items, 'research desk wiki')[0].href, '#system/wiki/Home');
  assert.equal(W.searchRecords(items, '2026-11-09')[0].href, '#system/wiki/Sessions/2026-11-09');
  assert.deepEqual(wikiItems(null), []);
  assert.match(W.previewHtml(found[0]), /Project documentation, not live data/);
});

test('the shell: the brand menu links to the wiki, the module is served, and the page uses no inline style', () => {
  const html = readFileSync(new URL('./index.html', import.meta.url), 'utf8');
  assert.match(html, /<a id="wiki-link" href="#system\/wiki">Open the wiki<\/a>/);
  const src = readFileSync(new URL('./v2.js', import.meta.url), 'utf8');
  assert.match(src, /if \(ui\.page === 'wiki'\) return wikiHtml\(\)/);
  assert.match(src, /key === 'wiki'/);
  assert.doesNotMatch(readFileSync(new URL('./markdown.js', import.meta.url), 'utf8'), /innerHTML|document\.write|eval\(/);
});

test('tables: each body cell carries its column header as data-label (the phone shows cards), and no fixed-width nav', async () => {
  const {renderMarkdown} = await import('./markdown.js');
  const html = renderMarkdown('| Name | `Code` |\n|---|--:|\n| a | b |', 'Home');
  assert.match(html, /<td data-label="Name">a<\/td>/);
  assert.match(html, /<td class="md-r" data-label="Code">b<\/td>/);
  assert.doesNotMatch(html, /<th[^>]*data-label/);
  const {readFileSync} = await import('node:fs');
  const css = readFileSync(new URL('./theme.css', import.meta.url), 'utf8');
  assert.doesNotMatch(css, /\.wiki \{[^}]*grid-template-columns: 220px/);
  assert.match(css, /\.wiki \{[^}]*minmax\(12rem, 16rem\)/);
  assert.doesNotMatch(css, /\.md \.md-table \{[^}]*overflow-x/);
  assert.doesNotMatch(css, /\.md th \{[^}]*nowrap/);
});
