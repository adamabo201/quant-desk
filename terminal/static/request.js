// Request links (audit improvement 7): a question or change request about a row opens GitHub's new-issue form on the
// repo, pre-filled with the page, the row and its current values. The user reads it and submits it under their own
// login; the orchestrator triages it like any other issue. The terminal stays read-only: this is a plain link built in
// the browser, with no token and no POST, and it carries no personal data (only what the row shows).
import {esc} from './units.js';

export const REPO = 'https://github.com/example-owner/polymarket-research-desk';
const MAX_VALUE = 160, MAX_BODY = 1800;  // GitHub drops very long URLs; one row's values fit well under this

const line = v => String(v ?? '—').replace(/\s+/g, ' ').trim().slice(0, MAX_VALUE) || '—';
// `values`: [[label, value], ...] or {label: value}; `at`: when the page's data was read; `release`: the commit served.
export function requestUrl({page, row = null, values = [], at = null, release = null, kind = 'question'} = {}) {
  const pairs = (Array.isArray(values) ? values : Object.entries(values || {})).filter(([k]) => k);
  const what = row ? `${page}: ${row}` : page;
  const title = `${kind === 'change' ? 'Change request' : 'Question'} from the terminal: ${what}`.slice(0, 120);
  let goal = [`${kind === 'change' ? 'Requested change' : 'Question'}: (write it here)`, '',
    `Page: ${page}${row ? `\nRow: ${line(row)}` : ''}`,
    ...(pairs.length ? ['Values shown:', ...pairs.map(([k, v]) => `- ${line(k)}: ${line(v)}`)] : []),
    `Read: ${at || 'unknown'}${release ? ` · release ${String(release).slice(0, 12)}` : ''}`].join('\n');
  if (goal.length > MAX_BODY) goal = goal.slice(0, MAX_BODY - 1) + '…';
  const q = new URLSearchParams({template: 'task.yml', title, labels: 'source:user', goal, source: `Terminal request link (${page})`});
  return `${REPO}/issues/new?${q.toString()}`;
}
// The link itself: small, never shrinking, opening GitHub in a new tab. `data-req` keeps a row click from also
// opening the row or its chart.
export function requestLink(ctx, text = 'Ask') {
  return `<a class="req" data-req href="${esc(requestUrl(ctx))}" target="_blank" rel="noopener noreferrer" title="Ask the agents about this: opens a pre-filled GitHub issue that you submit yourself (nothing is sent from here)">${esc(text)}</a>`;
}
