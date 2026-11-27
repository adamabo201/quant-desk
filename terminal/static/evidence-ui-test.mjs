// Exercise the real drawer controller with a small DOM boundary, without a browser, network or local fixture state.
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {webcrypto} from 'node:crypto';
import * as M from './v2-model.js';
import * as W from './workspace.js';
import * as V from './v2-views.js';
import {createSessionAccess, signInHref} from './session-access.js';

const source = readFileSync(new URL('./v2.js', import.meta.url), 'utf8').replace(/^import .+;\n/gm, '').replace(/\nboot\(\);\s*$/, '\n');
function harness() {
  const nodes = new Map(), background = [{}, {}, {}], pending = [], timers = [], cleared = [];
  const sessionAccess = createSessionAccess({fetchImpl(url) { return new Promise(resolve => pending.push({url, resolve})); }});
  const document = {activeElement: null, title: '', body: {classList: {contains: () => false, toggle() {}}},
    getElementById(id) { if (id === 'session-sign-in' && !nodes.get('page')?.innerHTML.includes('session-sign-in')) return null; return nodes.get(id) || nodes.set(id, element(id)).get(id); },
    querySelectorAll: selector => selector.startsWith('.workspace-frame') ? background : []};
  function element(id) {
    const attrs = new Map();
    return {id, hidden: ['palette', 'help', 'evidence-drawer'].includes(id), innerHTML: '', textContent: '', disabled: false, isConnected: true,
      replaceChildren() { this.innerHTML = ''; },
      setAttribute(k, v) { attrs.set(k, v); }, getAttribute(k) { return attrs.get(k) ?? null; },
      focus() { document.activeElement = this; }, getClientRects: () => [{}],
      querySelectorAll: () => [], contains: el => el === document.getElementById('evidence-body') || [...nodes.values()].includes(el)};
  }
  const location = {hash: '#execution'}, history = {state: null,
    replaceState(state, _t, hash) { this.state = state; location.hash = hash; },
    pushState(state, _t, hash) { this.state = state; location.hash = hash; }};
  const context = vm.createContext({M, W, V, document, location, history, console, URL, Date, Map, Set, crypto: webcrypto, structuredClone,
    sessionAccess, signInHref, C: {destroyCharts() {}},
    setTimeout(fn, delay) { const id = timers.length + 1; timers.push({id, fn, delay}); return id; },
    clearTimeout(id) { cleared.push(id); }, clearInterval(id) { cleared.push(id); },
    chartIsOpen: () => false, closeChart() {},
    fetch(url) { return new Promise(resolve => pending.push({url, resolve})); }});
  vm.runInContext(source + '\nroute = () => {}; globalThis.api = {get, load, seedPoll: id => {deskPoll = id;}, openEvidence, hideEvidence, closeEvidence, trapFocus, onKey, evidenceState, onEvidenceSubmit, readEvidenceLookupDraft, restoreEvidenceLookupDraft};', context);
  return {api: context.api, nodes, el: id => document.getElementById(id), document, pending, background, location, sessionAccess, timers, cleared};
}
const answer = id => ({kind: 'decision', id, status: 'missing', reason: `No recorded trace for ${id}`, facts: [], records: [], related: []});
const reply = (request, body, status = 200) => request.resolve({ok: status === 200, status, json: async () => body});

test('drawer request race cannot replace a newer record or reopen after close', async () => {
  const h = harness();
  const old = h.api.openEvidence({kind: 'decision', id: 'dt-old'});
  const fresh = h.api.openEvidence({kind: 'decision', id: 'dt-new'});
  assert.equal(h.pending[1].url, '/api/evidence?kind=decision&id=dt-new');
  reply(h.pending[1], answer('dt-new')); await fresh;
  const shown = h.el('evidence-body').innerHTML;
  reply(h.pending[0], answer('dt-old')); await old;
  assert.equal(h.el('evidence-body').innerHTML, shown);
  assert.match(shown, /dt-new/);
  const late = h.api.openEvidence({kind: 'decision', id: 'dt-late'});
  h.api.hideEvidence();
  reply(h.pending[2], answer('dt-late')); await late;
  assert.equal(h.el('evidence-drawer').hidden, true);
  assert.doesNotMatch(h.el('evidence-body').innerHTML, /No recorded trace for dt-late/);
  assert.ok(h.background.every(el => !el.inert));
});

test('401 closes evidence, clears busy state and offers fixed sign-in recovery', async () => {
  const h = harness();
  const rejected = h.api.openEvidence({kind: 'decision', id: 'dt-private'});
  reply(h.pending[0], {}, 401); await rejected;
  assert.equal(h.sessionAccess.ended, true);
  assert.equal(h.el('evidence-drawer').hidden, true);
  assert.equal(h.el('evidence-body').getAttribute('aria-busy'), 'false');
  assert.equal(h.el('page').getAttribute('aria-busy'), 'false');
  assert.match(h.el('page').innerHTML, /Session ended/);
  assert.equal(h.el('session-sign-in').href, '/login#execution');
  assert.equal(h.document.activeElement, h.el('session-sign-in'));
  await h.api.openEvidence({kind: 'decision', id: 'dt-again'});
  assert.equal(h.pending.length, 1);
});

test('mismatched record and server failures stay unknown with their retry available', async () => {
  const h = harness();
  const mismatch = h.api.openEvidence({kind: 'decision', id: 'dt-requested'});
  reply(h.pending[0], answer('dt-wrong')); await mismatch;
  assert.match(h.el('evidence-read-state').textContent, /Read failed/);
  assert.doesNotMatch(h.el('evidence-body').innerHTML, /dt-wrong/);
  const failed = h.api.openEvidence({kind: 'decision', id: 'dt-requested'});
  reply(h.pending[1], {}, 503); await failed;
  assert.match(h.el('evidence-body').innerHTML, /HTTP 503/);
  assert.match(h.el('evidence-body').innerHTML, /state is unknown/);
  assert.equal(h.el('evidence-refresh').disabled, false);
  assert.equal(h.sessionAccess.ended, false);
});

test('session end cancels an existing desk retry and polling; queued retry cannot fetch', async () => {
  const h = harness();
  const failed = h.api.load('desk', '/api/desk', () => {});
  reply(h.pending[0], {}, 503); await failed;
  assert.equal(h.timers.length, 1);
  h.api.seedPoll(99);
  const ended = h.api.get('/api/pulse');
  reply(h.pending[1], {}, 401);
  await assert.rejects(ended, /Session ended/);
  assert.ok(h.cleared.includes(h.timers[0].id));
  assert.ok(h.cleared.includes(99));
  h.timers[0].fn();
  await h.api.load('desk', '/api/desk');
  assert.equal(h.pending.length, 2);
});

test('drawer traps keyboard focus including a focused content region, and Escape restores opener', async () => {
  const h = harness(), opener = h.el('origin-link');
  opener.focus();
  h.api.evidenceState.opener = opener;
  h.api.evidenceState.returnHash = '#execution/fills';
  const request = h.api.openEvidence({kind: 'decision', id: 'dt-focus'});
  assert.equal(h.document.activeElement, h.el('evidence-close'));
  assert.ok(h.background.every(el => el.inert));
  const first = h.el('evidence-close'), last = h.el('related-link');
  h.el('evidence-drawer').querySelectorAll = () => [first, last];
  let prevented = 0;
  last.focus(); h.api.trapFocus({key: 'Tab', preventDefault() { prevented++; }}, h.el('evidence-drawer'));
  assert.equal(h.document.activeElement, first);
  h.el('evidence-body').focus(); h.api.trapFocus({key: 'Tab', shiftKey: true, preventDefault() { prevented++; }}, h.el('evidence-drawer'));
  assert.equal(h.document.activeElement, last);
  h.api.onKey({key: 'Escape', preventDefault() { prevented++; }});
  assert.equal(prevented, 3);
  assert.equal(h.el('evidence-drawer').hidden, true);
  assert.equal(h.location.hash, '#execution/fills');
  assert.equal(h.document.activeElement, opener);
  reply(h.pending[0], answer('dt-focus')); await request;
});

test('Execution entry uses served opaque order refs', () => {
  const d = {accounts: {alpaca_orders: [{symbol: 'SPY', ref: 'o-0123456789abcdef'}, {symbol: 'SECRET', client_order_id: 'private-raw-id'}]}};
  const html = V.decisionEntryPanel(d);
  assert.match(html, /order%3Ao-0123456789abcdef/);
  assert.doesNotMatch(html, /private-raw-id|SECRET/);
  assert.match(html, /No-action and blocked evaluations require their recorded trace ID/);
});

function lookupForm(h, {kind = 'decision', id = 'dt-qa-no-such-record'} = {}) {
  const input = h.el('lookup-id'), select = h.el('lookup-kind'), message = {textContent: ''};
  Object.assign(input, {value: id, selectionStart: 3, selectionEnd: 8,
    setSelectionRange(start, end) { this.selectionStart = start; this.selectionEnd = end; }});
  select.value = kind;
  const form = {id: input, getAttribute: k => k === 'id' ? 'evidence-lookup' : null,
    elements: {namedItem: name => name === 'id' ? input : select}, querySelector: () => message};
  h.nodes.set('evidence-lookup', form);
  return {form, input, select, message};
}

test('real submit handler accepts form with id shadowed by its named control', () => {
  const h = harness(), {form, input, select, message} = lookupForm(h);
  let prevented = 0;
  h.api.onEvidenceSubmit({target: form, preventDefault() { prevented++; }});
  assert.equal(prevented, 1);
  assert.equal(h.location.hash, '#execution/decision%3Adt-qa-no-such-record');
  select.value = 'order'; input.value = 'lab-retry-order';
  h.api.onEvidenceSubmit({target: form, preventDefault() { prevented++; }});
  assert.equal(h.location.hash, '#execution/order%3Alab-retry-order');
  input.value = 'bad/ref';
  h.api.onEvidenceSubmit({target: form, preventDefault() { prevented++; }});
  assert.match(message.textContent, /valid served order/);
  assert.equal(h.location.hash, '#execution/order%3Alab-retry-order');
});

test('background render restores lookup draft, selection, and focused control', () => {
  const h = harness(), old = lookupForm(h);
  old.input.focus(); old.message.textContent = 'validation note';
  const draft = h.api.readEvidenceLookupDraft();
  const fresh = lookupForm(h, {kind: 'order', id: ''});
  h.api.restoreEvidenceLookupDraft(draft);
  assert.equal(fresh.input.value, 'dt-qa-no-such-record');
  assert.equal(fresh.select.value, 'decision');
  assert.equal(fresh.message.textContent, 'validation note');
  assert.equal(h.document.activeElement, fresh.input);
  assert.equal(fresh.input.selectionStart, 3);
  assert.equal(fresh.input.selectionEnd, 8);
});

test('a lookup draft keeps its caret after focus leaves the input', () => {
  const h = harness(), old = lookupForm(h);
  old.select.focus();
  old.input.selectionDirection = 'backward';
  const draft = h.api.readEvidenceLookupDraft();
  const fresh = lookupForm(h, {kind:'order',id:''});
  fresh.input.selectionStart = fresh.input.selectionEnd = 0;
  h.api.restoreEvidenceLookupDraft(draft);
  assert.equal(fresh.input.value,'dt-qa-no-such-record');
  assert.equal(h.document.activeElement,fresh.select);
  assert.equal(fresh.input.selectionStart,3);
  assert.equal(fresh.input.selectionEnd,8);
  assert.equal(draft.direction,'backward');
});
