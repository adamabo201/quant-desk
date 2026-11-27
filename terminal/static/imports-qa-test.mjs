// QA (#16, v1 removed): the browser links every module the terminal loads, so a named import that a kept module no
// longer exports fails the whole page at load, and a missing `M.name` on a namespace import fails at first use.
// `node --check` sees neither. This walks the import graph from index.html, loads each module in node (v2.js needs
// the DOM, so its imports are only resolved, not executed) and checks every imported name against real exports.
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync, existsSync} from 'node:fs';

const dir = new URL('./', import.meta.url);
const read = f => readFileSync(new URL('./' + f, dir), 'utf8');
const IMPORT = /\b(?:import\s+(\*\s+as\s+(\w+))|(?:import|export)\s+\{([^}]*)\})\s+from\s+['"]\.\/([\w./-]+)['"]/g;

function importsOf(file) {
  const src = read(file), out = [];
  for (const [, , ns, named, dep] of src.matchAll(IMPORT)) {
    const names = named ? named.split(',').map(s => s.trim().split(/\s+as\s+/)[0]).filter(Boolean) : [];
    // Members used through a namespace import (`M.parseHash`), excluding property reads on other objects.
    const members = ns ? [...new Set([...src.matchAll(new RegExp(`(?<![\\w.$])${ns}\\.(\\w+)`, 'g'))].map(m => m[1]))] : [];
    out.push({dep, names, ns, members});
  }
  // Named reexports load their dependency too. Unsupported module references must not bypass this check.
  assert.doesNotMatch(src.replace(IMPORT, ''), /\bimport\s*(?:\(|['"])/, `${file}: an import form this test does not check`);
  assert.doesNotMatch(src.replace(IMPORT, ''), /\bexport\s+(?:\*|\{[^}]*\}\s*from\b)/, `${file}: a reexport form this test does not check`);
  return out;
}

test('every module the terminal loads exists and exports every name imported from it', async () => {
  const html = read('index.html');
  const entries = [...html.matchAll(/<script[^>]*src="\/([\w.-]+\.js)"[^>]*type="module"|<script[^>]*type="module"[^>]*src="\/([\w.-]+\.js)"/g)].map(m => m[1] || m[2]);
  assert.deepEqual(entries, ['v2.js']);
  const seen = new Set(), queue = [...entries], checked = [];
  while (queue.length) {
    const file = queue.shift();
    if (seen.has(file)) continue;
    seen.add(file);
    assert.ok(existsSync(new URL('./' + file, dir)), `${file} is loaded but missing`);
    for (const {dep, names, ns, members} of importsOf(file)) {
      assert.ok(existsSync(new URL('./' + dep, dir)), `${file} imports ./${dep}, which is missing`);
      const mod = await import(new URL('./' + dep, dir));
      for (const n of names) assert.ok(n in mod, `${file} imports {${n}} from ./${dep}, which does not export it`);
      for (const m of members) assert.ok(m in mod, `${file} uses ${ns}.${m}, which ./${dep} does not export`);
      checked.push(...names, ...members);
      queue.push(dep);
    }
  }
  // The graph is the one the service serves: the trader room and the shared modules it still needs, and no v1 screen.
  assert.deepEqual([...seen].sort(), ['agreement.js', 'ai-lens.js', 'ai-position.js', 'ai-strategy.js', 'analyst-view.js', 'asset-identities.js', 'chart-theme.js', 'charts.js', 'desk-model.js', 'desk-view.js', 'economy.js', 'guests.js', 'journal.js', 'lab-view.js', 'lists.js', 'markdown.js', 'market.js', 'mood.js', 'motion.js', 'names.js', 'notifications.js', 'request.js',
    'session-access.js', 'session-summary.js', 'settings.js', 'sources.js', 'subject.js', 'terms.js', 'units.js', 'v2-charts.js', 'v2-execution.js', 'v2-markets.js', 'v2-model.js', 'v2-research.js', 'v2-ui.js', 'v2-views.js', 'v2.js',
    'vendor/asset-identities/company-glyphs.js', 'vendor/asset-identities/icons.js', 'wiki.js', 'workspace.js']);
  assert.ok(checked.length > 100, `only ${checked.length} imported names checked`);
  // The service serves only the files it lists (Handler.FILES): a module in the graph that it does not list is a 404
  // in production and fails the whole page, although every test here passes.
  const service = readFileSync(new URL('../service.py', dir), 'utf8');
  for (const f of seen) assert.match(service, new RegExp(`'/${f.replace('.', '\\.')}': \\('${f.replace('.', '\\.')}', 'text/javascript'\\)`), `terminal/service.py does not serve /${f}`);
});
