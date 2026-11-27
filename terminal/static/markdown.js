// A small, safe markdown renderer for the wiki (docs/wiki, System -> Wiki). Headings, paragraphs, lists (nested), tables,
// block quotes, rules, fenced and inline code, bold, italic, links and diagram images; nothing else. The rules that make
// it safe:
//  - every character of the source reaches the output through esc(); no raw HTML is ever passed through (a tag in the
//    source is shown as text, an HTML comment line is dropped);
//  - a link is built only from resolveLink(): https URLs, a wiki page, or a repo file on GitHub; javascript:, data:, http:,
//    mailto:, protocol-relative and any other scheme render as plain text;
//  - an image is shown only when it is a rendered diagram (docs/architecture/diagrams/<name>.svg), from the service's
//    own /diagrams/ route; any other image is a link to its file, never an <img> of a URL taken from the page;
//  - the output holds no style attribute and no event handler (the Content-Security-Policy forbids both anyway).
import {esc} from './units.js';
export const REPO_URL = 'https://github.com/example-owner/polymarket-research-desk';
export const WIKI_HASH = '#system/wiki';
const WIKI_ROOT = 'docs/wiki';

const encodePath = p => p.split('/').map(encodeURIComponent).join('/');

// Where a link in the page `page` (a wiki name such as "Home" or "Sessions/2026-11-09") goes.
//   {kind: 'wiki', href: '#system/wiki/<name>'}  another wiki page, opened in the terminal
//   {kind: 'repo', href: 'https://github.com/.../blob/develop/<path>'}  a repo file, on GitHub
//   {kind: 'external', href}  an https URL
//   null  not a link we follow (the label is shown as text)
export function resolveLink(raw, page = 'Home') {
  const href = String(raw ?? '').trim();
  if (!href || /[\u0000-\u0020\u007f\\"<>`]/.test(href)) return null;
  if (/^https:\/\//i.test(href)) {
    try { const u = new URL(href); return u.protocol === 'https:' && u.hostname ? {kind: 'external', href: u.href} : null; } catch { return null; }
  }
  if (href.startsWith('#') || href.startsWith('//') || /^[a-z][a-z0-9+.-]*:/i.test(href)) return null;
  const [path] = href.split(/[?#]/);
  if (!path) return null;
  let decoded;
  try { decoded = decodeURIComponent(path); } catch { return null; }
  if (/^[a-z][a-z0-9+.-]*:/i.test(decoded) || /[\u0000-\u001f\u007f]/.test(decoded)) return null;  // %6aavascript: is a scheme too
  const parts = path.startsWith('/') ? [] : [...WIKI_ROOT.split('/'), ...String(page).split('/').slice(0, -1)];
  for (const seg of decoded.split('/')) {
    if (seg === '' || seg === '.') continue;
    if (seg === '..') { if (!parts.length) return null; parts.pop(); } else parts.push(seg);
  }
  if (!parts.length) return null;
  const file = parts.join('/');
  if (file.startsWith(WIKI_ROOT + '/') && file.endsWith('.md') && !decoded.endsWith('/')) {
    const name = file.slice(WIKI_ROOT.length + 1, -3);
    return name ? {kind: 'wiki', href: `${WIKI_HASH}/${encodePath(name)}`} : null;
  }
  return {kind: 'repo', href: `${REPO_URL}/${decoded.endsWith('/') ? 'tree' : 'blob'}/develop/${encodePath(file)}`};
}

const DIAGRAM = /^docs\/architecture\/diagrams\/([a-z0-9][a-z0-9-]{0,63})\.svg$/;

// The same-origin URL of a diagram image in the page `page`, else null (the image is then shown as a link).
export function resolveImage(raw, page = 'Home') {
  const target = resolveLink(raw, page), blob = `${REPO_URL}/blob/develop/`;
  if (target?.kind !== 'repo' || !target.href.startsWith(blob)) return null;
  const m = DIAGRAM.exec(target.href.slice(blob.length));
  return m ? `/diagrams/${m[1]}.svg` : null;
}

function imageHtml(alt, raw, page) {
  const src = resolveImage(raw, page);
  if (!src) return linkHtml(esc(alt), raw, page);
  return `<a href="${src}" target="_blank" rel="noopener noreferrer" class="md-figure" title="Opens the full-size diagram">`
    + `<img class="md-img" src="${src}" alt="${esc(alt)}" loading="lazy"></a>`;
}

function linkHtml(label, raw, page) {
  const target = resolveLink(raw, page);
  if (!target) return label;
  const out = target.kind === 'wiki' ? '' : ' target="_blank" rel="noopener noreferrer"';
  return `<a href="${esc(target.href)}"${out}${target.kind === 'wiki' ? '' : ` class="md-out" title="${esc(target.kind === 'repo' ? 'Opens on GitHub' : 'External link')}"`}>${label}</a>`;
}

const INLINE = new RegExp([
  '\\\\([\\\\`*_{}\\[\\]()#+\\-.!|<>~])',                       // 1 backslash escape
  '(`+)([^`]|[^`][\\s\\S]*?[^`])\\2(?!`)',                   // 2,3 code span
  '\\[((?:[^\\[\\]]|\\[[^\\]]*\\])*)\\]\\(\\s*([^()\\s]*(?:\\([^()\\s]*\\)[^()\\s]*)*)(?:\\s+"[^"]*")?\\s*\\)', // 4,5 link
  '\\*\\*(?=\\S)([\\s\\S]*?\\S)\\*\\*',                       // 6 bold
  '(?<![A-Za-z0-9_])__(?=\\S)([\\s\\S]*?\\S)__(?![A-Za-z0-9_])', // 7 bold
  '\\*(?=[^\\s*])([\\s\\S]*?[^\\s*])\\*',                     // 8 italic
  '(?<![A-Za-z0-9_])_(?=[^\\s_])([\\s\\S]*?[^\\s_])_(?![A-Za-z0-9_])', // 9 italic
  '!\\[([^\\[\\]]*)\\]\\(\\s*([^()\\s]+)(?:\\s+"[^"]*")?\\s*\\)', // 10,11 image: its "!" comes first, so it wins over 4,5
].join('|'));

export function inline(text, page = 'Home', inLink = false) {
  const src = String(text ?? '');
  let out = '', last = 0;
  const re = new RegExp(INLINE.source, 'g');  // a fresh cursor per call: the recursion below must not move this one
  for (let m; (m = re.exec(src));) {
    out += esc(src.slice(last, m.index));
    last = re.lastIndex;
    if (m[1] !== undefined) out += esc(m[1]);
    else if (m[3] !== undefined) out += `<code>${esc(m[3].replace(/^ (.*[^ ].*) $/, '$1'))}</code>`;
    else if (m[10] !== undefined) out += inLink ? esc(m[10]) : imageHtml(m[10], m[11], page);
    else if (m[4] !== undefined) out += inLink ? inline(m[4], page, true) : linkHtml(inline(m[4], page, true), m[5], page);
    else if (m[6] !== undefined || m[7] !== undefined) out += `<strong>${inline(m[6] ?? m[7], page, inLink)}</strong>`;
    else out += `<em>${inline(m[8] ?? m[9], page, inLink)}</em>`;
  }
  return out + esc(src.slice(last));
}

const FENCE = /^ {0,3}(`{3,}|~{3,})\s*([\w+-]*)[^`]*$/;
const HEADING = /^ {0,3}(#{1,6})\s+(.*?)(?:\s+#+)?\s*$/;
const RULE = /^ {0,3}([-*_])(?:\s*\1){2,}\s*$/;
const LIST = /^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/;
const QUOTE = /^ {0,3}>\s?/;
const DIVIDER = /^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$/;
const indentOf = s => s.match(/^\s*/)[0].replace(/\t/g, '    ').length;

function cells(line) {
  const row = line.trim().replace(/^\|/, '').replace(/(?<!\\)\|$/, '');
  return row.split(/(?<!\\)\|/).map(c => c.trim().replace(/\\\|/g, '|'));
}
const startsTable = (lines, i) => i + 1 < lines.length && lines[i].includes('|') && lines[i + 1].includes('-') && DIVIDER.test(lines[i + 1])
  && (lines[i + 1].includes('|') || lines[i].trim().startsWith('|')) && cells(lines[i]).length === cells(lines[i + 1]).length;
const startsBlock = (lines, i) => FENCE.test(lines[i]) || HEADING.test(lines[i]) || RULE.test(lines[i]) || LIST.test(lines[i])
  || QUOTE.test(lines[i]) || /^\s*<!--/.test(lines[i]) || startsTable(lines, i);

function list(lines, i, page) {
  const first = LIST.exec(lines[i]), indent = indentOf(first[1]), ordered = /\d/.test(first[2][0]);
  const items = [];
  while (i < lines.length) {
    const m = LIST.exec(lines[i]);
    if (!m || indentOf(m[1]) !== indent || /\d/.test(m[2][0]) !== ordered) break;
    const body = [m[3]];
    let children = '';
    i++;
    while (i < lines.length) {
      const line = lines[i];
      if (line.trim() === '') {
        let j = i;
        while (j < lines.length && lines[j].trim() === '') j++;
        if (j < lines.length && indentOf(lines[j]) > indent) { i = j; continue; }
        break;
      }
      const sub = LIST.exec(line);
      if (sub && indentOf(sub[1]) > indent) { const r = list(lines, i, page); children += r.html; i = r.next; continue; }
      if (sub || indentOf(line) <= indent || FENCE.test(line) || HEADING.test(line)) break;
      body.push(line.trim());
      i++;
    }
    items.push(`<li>${inline(body.join(' '), page)}${children}</li>`);
  }
  const tag = ordered ? 'ol' : 'ul';
  return {html: `<${tag}>${items.join('')}</${tag}>`, next: i};
}

export function blocks(lines, page = 'Home') {
  const out = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (line.trim() === '') { i++; continue; }
    let m = FENCE.exec(line);
    if (m) {
      const body = [], close = new RegExp(`^ {0,3}\\${m[1][0]}{${m[1].length},}\\s*$`);
      i++;
      while (i < lines.length && !close.test(lines[i])) body.push(lines[i++]);
      i++;
      out.push(`<pre class="md-pre"><code${m[2] ? ` class="lang-${esc(m[2])}"` : ''}>${esc(body.join('\n'))}</code></pre>`);
      continue;
    }
    if (/^\s*<!--/.test(line)) {  // an HTML comment is dropped, never rendered
      while (i < lines.length && !lines[i].includes('-->')) i++;
      i++;
      continue;
    }
    if ((m = HEADING.exec(line))) {
      const level = Math.min(m[1].length + 1, 6);  // the page title is the h1 of the terminal page; the file's own h1 is an h2
      out.push(`<h${level}>${inline(m[2], page)}</h${level}>`);
      i++;
      continue;
    }
    if (RULE.test(line)) { out.push('<hr>'); i++; continue; }
    if (startsTable(lines, i)) {
      const head = cells(line), n = head.length, align = cells(lines[i + 1]).map(c => c.startsWith(':') && c.endsWith(':') ? 'c' : c.endsWith(':') ? 'r' : '');
      const rows = [];
      i += 2;
      while (i < lines.length && lines[i].trim() !== '' && lines[i].includes('|')) { rows.push(cells(lines[i])); i++; }
      const label = k => esc((head[k] || '').replace(/[`*_]/g, '').trim());  // a phone shows each row as cards: "header: value" (theme.css .md td)
      const cell = (tag, text, k) => `<${tag}${align[k] ? ` class="md-${align[k]}"` : ''}${tag === 'td' ? ` data-label="${label(k)}"` : ''}>${inline(text, page)}</${tag}>`;
      out.push(`<div class="md-table"><table><thead><tr>${head.map((c, k) => cell('th', c, k)).join('')}</tr></thead><tbody>${
        rows.map(r => `<tr>${Array.from({length: n}, (_, k) => cell('td', r[k] ?? '', k)).join('')}</tr>`).join('')}</tbody></table></div>`);
      continue;
    }
    if (QUOTE.test(line)) {
      const quoted = [];
      while (i < lines.length && QUOTE.test(lines[i])) quoted.push(lines[i++].replace(QUOTE, ''));
      out.push(`<blockquote>${blocks(quoted, page)}</blockquote>`);
      continue;
    }
    if (LIST.test(line)) { const r = list(lines, i, page); out.push(r.html); i = r.next; continue; }
    const para = [line.trim()];
    i++;
    while (i < lines.length && lines[i].trim() !== '' && !startsBlock(lines, i)) para.push(lines[i++].trim());
    out.push(`<p>${inline(para.join(' '), page)}</p>`);
  }
  return out.join('');
}

// The page's markdown as HTML. `page` is its wiki name, so a relative link resolves from its own folder.
export function renderMarkdown(source, page = 'Home') {
  return blocks(String(source ?? '').replace(/\r\n?/g, '\n').replace(/\t/g, '    ').split('\n'), page);
}
