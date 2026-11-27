// Method agreement (/api/desk `agreement`, lab/desk/agreement.py): per instrument, where the rule sleeves, the AI analyst and
// the forecasts line up or pull apart. Pure markup of the served rows; the backend decides every status.
import {plain} from './terms.js';
import * as M from './v2-model.js';

const {esc} = M;
export const STATUS_LABEL = {opposed: 'Opposed', split: 'Split', agree: 'Agree', single: 'One view'};
const STATUS_CLASS = {opposed: 'ag-opposed', split: 'ag-split', agree: 'ag-agree', single: 'ag-single'};
const STANCE = {long: '▲ long', short: '▼ short', flat: '○ out', keep: 'no objection', watch: '⚑ watch', pass: '✕ passed'};

function method(v) {
  if (v.kind === 'rule') return M.shortName(v.method);
  return v.method;
}
export function voteChip(v) {
  const stance = v.stance === 'p' ? v.detail : STANCE[v.stance] || v.stance;
  const cls = v.stance === 'long' ? 'up' : v.stance === 'short' ? 'down' : v.stance === 'watch' ? 'warn' : '';
  return `<span class="ag-vote ag-${esc(v.kind)}" title="${esc(`${v.method}: ${v.detail || stance}`)}"><b>${esc(method(v))}</b> <span class="${cls}">${esc(stance)}</span></span>`;
}
function row(r) {
  const name = r.venue === 'kalshi' ? r.name || r.symbol : r.symbol;
  return `<li class="ag-row ${STATUS_CLASS[r.status] || ''}" data-agreement="${esc(r.venue)}:${esc(r.symbol)}"><p class="ag-head"><b class="ag-badge">${esc(STATUS_LABEL[r.status] || r.status)}</b>${r.watch ? '<b class="ag-badge ag-watch" title="The AI analyst flagged this position">Flagged</b>' : ''}<b class="ag-sym" title="${esc(r.symbol)}">${esc(name)}</b>${r.held ? `<small class="ag-held">held ${esc(r.held)}</small>` : ''}</p><p class="ag-votes">${r.votes.map(voteChip).join('')}</p>${r.venue === 'kalshi' ? `<p class="ag-text">${esc(r.text)}</p>` : ''}</li>`;
}

// What a person reads first: every disagreement, the only rows that change what we do; agreed and one-method rows and the
// basis fold away (owner, 2026-10-24: show only what is used).
export function agreementHtml(a, {shown = 8} = {}) {
  if (!a) return '';
  if (a.error) return `<p class="v-empty">Method agreement unavailable: ${esc(a.error)}</p>`;
  const rows = Array.isArray(a.rows) ? a.rows : [];
  const c = a.counts || {};
  const lead = rows.filter(r => r.status === 'opposed' || r.status === 'split');
  const rest = rows.filter(r => !lead.includes(r));
  const counts = ['opposed', 'split', 'agree', 'single'].map(s => `<span class="${STATUS_CLASS[s]}">${c[s] || 0} ${esc(STATUS_LABEL[s].toLowerCase())}</span>`).join(' · ');
  const top = lead.slice(0, shown), more = [...lead.slice(shown), ...rest];
  return `<div class="ag" id="method-agreement"><h3>Where methods agree</h3><p class="ag-counts">${counts}</p>${top.length ? `<ol class="ag-list">${top.map(row).join('')}</ol>` : '<p class="v-empty">No disagreement between the methods.</p>'}${more.length || a.basis ? `<details class="ag-more" data-session-disclosure="agreement-more"><summary>${more.length ? esc(M.plural(more.length, 'more instrument')) : 'Basis'}</summary>${more.length ? `<ol class="ag-list">${more.map(row).join('')}</ol>` : ''}<p class="ag-basis">${esc(plain(a.basis || ''))}</p></details>` : ''}</div>`;
}
