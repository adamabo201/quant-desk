// System -> Wiki (#system/wiki[/<page>]): the project wiki, the repo's own docs/wiki/*.md read through GET /api/wiki and
// rendered by markdown.js. One question: "Where is it explained?" Its answer line: how many pages, and when the newest
// one was updated. The page list is on the left (a chip row on a phone), the rendered page on the right.
import {renderMarkdown, REPO_URL} from './markdown.js';
import {esc} from './units.js';
import {answerBlock, skeleton, button} from './v2-ui.js';

export const WIKI_HOME = 'Home';
// The same shape the service accepts (terminal/service.py WIKI_NAME): a name outside it is "not found" without a request.
export const WIKI_NAME = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}(\/[A-Za-z0-9][A-Za-z0-9_.-]{0,63}){0,3}$/;
export const wikiHash = name => `#system/wiki/${String(name).split('/').map(encodeURIComponent).join('/')}`;
export const wikiName = id => id || WIKI_HOME;
export const wikiPageUrl = name => `/api/wiki?page=${encodeURIComponent(name)}`;
const day = iso => /^\d{4}-\d\d-\d\d/.test(iso || '') ? iso.slice(0, 10) : null;

export function wikiAnswer(list) {
  const pages = list?.pages || [];
  const newest = pages.map(p => p.updated).filter(Boolean).sort().at(-1);
  return answerBlock({
    headline: pages.length ? `${pages.length} wiki pages, read straight from the repo's docs/wiki.` : 'The wiki is not available in this build.',
    asof: newest ? `newest edit ${day(newest)}` : '', asofTitle: newest ? `Newest file modified time, UTC: ${newest}` : '', id: 'wiki-answer'});
}

function nav(list, name) {
  if (!list) return `<nav class="wiki-nav" aria-label="Wiki pages">${skeleton({kind: 'rows', rows: 5, label: 'Loading the page list'})}</nav>`;
  const items = list.pages.map(p => `<li><a href="${esc(wikiHash(p.name))}" title="${esc(p.path)}"${p.name === name ? ' aria-current="page"' : ''}>${esc(p.title)}</a></li>`);
  return `<nav class="wiki-nav" aria-label="Wiki pages"><ul>${items.join('')}</ul></nav>`;
}

function doc(list, name, entry, failure) {
  const notFound = (why = 'This page is not in the wiki.') => `<p class="v-empty" role="status">${esc(why)} <a href="${esc(wikiHash(WIKI_HOME))}">Open the wiki home</a>.</p>`;
  if (!WIKI_NAME.test(name) || (list && !list.pages.some(p => p.name === name))) return notFound();
  if (failure) {
    return `<p class="v-empty warn-line read-fail" role="status">The page could not be read (${esc(failure.status || 'no response')}). ${button('Retry', {size: 'sm', attrs: 'data-retry="wiki"'})}
      You can still read <a class="md-out" target="_blank" rel="noopener noreferrer" href="${esc(`${REPO_URL}/blob/develop/docs/wiki/${name.split('/').map(encodeURIComponent).join('/')}.md`)}">docs/wiki/${esc(name)}.md on GitHub</a>.</p>`;
  }
  if (!entry) return `<div class="wiki-loading">${skeleton({kind: 'lines', rows: 6, label: 'Loading the page'})}</div>`;
  if (!entry.markdown?.trim()) return `<p class="v-empty" role="status">This page is empty. Its source is <code>${esc(entry.path)}</code>.</p>`;
  const link = `${REPO_URL}/blob/develop/${entry.path.split('/').map(encodeURIComponent).join('/')}`;
  return `<p class="wiki-meta"><span title="File modified time, UTC: ${esc(entry.updated)}">Updated ${esc(day(entry.updated) || 'unknown')}</span>
    <a class="md-out" href="${esc(link)}" target="_blank" rel="noopener noreferrer" title="Opens on GitHub">${esc(entry.path)}</a></p>
    <div class="md">${renderMarkdown(entry.markdown, entry.name)}</div>`;
}

// state: {list (the /api/wiki body or null), listFailure, id (the route's page), entry (/api/wiki?page= body or null), entryFailure}
export function wikiPage({list = null, listFailure = null, id = null, entry = null, entryFailure = null} = {}) {
  const name = wikiName(id);
  if (listFailure && !list) {
    return `<section class="wiki-state">${wikiAnswer(null)}<p class="v-empty warn-line read-fail" role="status">The wiki list could not be read (${esc(listFailure.status || 'no response')}). ${button('Retry', {size: 'sm', attrs: 'data-retry="wiki"'})}</p></section>`;
  }
  if (list && !list.pages.length) {
    return `<section class="wiki-state">${wikiAnswer(list)}<p class="v-empty" role="status">No pages are shipped with this build. The wiki lives in <a class="md-out" target="_blank" rel="noopener noreferrer" href="${esc(`${REPO_URL}/tree/develop/docs/wiki`)}">docs/wiki on GitHub</a>.</p></section>`;
  }
  return `<section class="wiki-wrap">${wikiAnswer(list)}<div class="wiki">${nav(list, name)}<article class="wiki-doc" aria-label="${esc(name)}">${doc(list, name, entry, entryFailure)}</article></div></section>`;
}

// Command-bar records: one per page, found by title or name (workspace.js recordItems).
export function wikiItems(list) {
  return (list?.pages || []).map(p => ({kind: 'Wiki', scope: 'page', label: p.title, hint: p.name === WIKI_HOME ? 'Wiki' : `Wiki · ${p.name}`, href: wikiHash(p.name),
    keys: `wiki ${p.name} ${p.title} docs help guide explain`, description: `Wiki page ${p.path}`, source: 'Repo · docs/wiki (GET /api/wiki)', at: p.updated,
    timeLabel: 'File updated', basis: 'Project documentation, not live data', related: []}));
}
