import {createSessionAccess, sessionAccess} from './session-access.js';
import {esc} from './units.js';

// notify-1 is a read-only projection. Read state never changes an order or incident.
const TYPES = {
  stop_near: ['positions', 'Stop near'], stop_through: ['positions', 'Stop through'],
  kill_near: ['positions', 'Loss limit near'], plan_change_held: ['positions', 'Held position plan changed'],
  stale_market_order: ['positions', 'Order on an old price'], target_unfilled: ['positions', 'Target not filled'],
  order_submitted: ['orders', 'Order submitted'], order_uncertain: ['orders', 'Order uncertain'],
  order_rejected: ['orders', 'Order rejected'], order_failed: ['orders', 'Order failed'],
  cancel_requested: ['orders', 'Cancellation requested'], cancel_confirmed: ['orders', 'Cancellation confirmed'],
  fill: ['orders', 'Fill recorded'], protection_stopped: ['orders', 'Stop fired'],
  job_failing: ['system', 'Job failing'], job_recovered: ['system', 'Job recovered'],
  source_failing: ['system', 'Source failing'], source_recovered: ['system', 'Source recovered'],
  venue_failing: ['system', 'Venue failing'], venue_recovered: ['system', 'Venue recovered'],
  kill_latched: ['system', 'Loss limit hit'], fence_active: ['system', 'New entries paused'],
  fence_cleared: ['system', 'New entries resumed'], reconciliation_blocked: ['system', 'Reconciliation blocked'],
  reconciliation_cleared: ['system', 'Reconciliation cleared'], service_started: ['system', 'Service started'],
};
const MAX_LOADED = 500, MAX_READ = 2000, PAGE_SIZE = 50;
// lab/core/notifications.py grades (#2214): 'critical' only when the owner alone can clear it (OWNER_ACTION);
// 'actionable' when the bot is handling it; 'info' is record only and carries no badge.
const SEVERITY_BADGE = {
  critical: '<b title="Only you can clear this">Needs you</b>',
  actionable: '<b title="The bot is handling this">Heads-up</b>'};
const record = x => !!x && typeof x === 'object' && !Array.isArray(x);
const str = (x, max = 280) => typeof x === 'string' && x.length > 0 && x.length <= max;
const nullable = (x, check) => x === null || check(x);
const ISO_TIME = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:\d{2})$/;
const iso = x => str(x, 40) && ISO_TIME.test(x) && Number.isFinite(Date.parse(x));
function timestampParts(value) {
  const [,second,fraction = '',zone] = value.match(ISO_TIME);
  // Date normalizes the offset; only whole seconds go through its millisecond
  // precision. Decimal strings retain every supplied digit, with zero tails equal.
  return [Date.parse(second + zone), fraction.replace(/0+$/, '')];
}
function compareTimestamp(a, b) {
  const [aSecond,aFraction] = timestampParts(a), [bSecond,bFraction] = timestampParts(b);
  return aSecond - bSecond || (aFraction < bFraction ? -1 : aFraction > bFraction ? 1 : 0);
}
const laterTimestamp = (a, b) => a === null || compareTimestamp(a, b) < 0 ? b : a;
const decimal = x => str(x, 64) && /^\d+(?:\.\d+)?$/.test(x);
const includes = (xs, x) => xs.includes(x);
export const notificationKey = e => JSON.stringify([e.service_env, e.account_key, e.id]);
const storageKey = (origin, e) => `desk.notifications.read.v1:${JSON.stringify([origin, e.service_env, e.account_key])}`;

export function notificationTarget(target) {
  if (!record(target) || !includes(['execution', 'system', 'desk', 'research'], target.tab) || !nullable(target.anchor, x => str(x, 256))) return null;
  return `#${target.tab}${target.anchor ? '/' + encodeURIComponent(target.anchor) : ''}`;
}
export function parseNotificationPage(raw) {
  if (!record(raw) || raw.contract !== 'notify-1') throw new Error('contract');
  if (!iso(raw.generated_at) || !Array.isArray(raw.items) || raw.items.length > 200 ||
      !nullable(raw.next_cursor, x => str(x, 2048)) || !Array.isArray(raw.sources) || raw.sources.length > 100 ||
      !record(raw.coverage) || !nullable(raw.coverage.since, iso) || typeof raw.coverage.truncated !== 'boolean') throw new Error('malformed');
  for (const s of raw.sources) {
    if (!record(s) || !str(s.id, 160) || !includes(['ok', 'stale', 'error', 'unavailable'], s.status) ||
        !nullable(s.as_of, iso) || !nullable(s.error_code, x => str(x, 160))) throw new Error('malformed');
  }
  for (const e of raw.items) {
    if (!record(e) || !str(e.type, 160) || !includes(['orders', 'system', 'positions'], e.category) || Object.hasOwn(TYPES, e.type) && e.category !== TYPES[e.type][0] ||
        !str(e.id, 512) || !str(e.source_id, 160) || !e.id.startsWith(e.source_id + ':') ||
        !includes(['info', 'actionable', 'critical'], e.severity) || !iso(e.observed_at) || !nullable(e.occurred_at, iso) ||
        !includes(['source', 'observed'], e.time_basis) || (e.time_basis === 'source' && !e.occurred_at) ||
        !includes(['production', 'staging', 'dev'], e.service_env) ||
        !nullable(e.execution_env, x => includes(['paper', 'demo', 'simulated', 'shadow'], x)) ||
        !nullable(e.side, x => includes(['buy', 'sell'], x)) || !str(e.message, 280) ||
        !nullable(e.qty, decimal) || !nullable(e.filled_qty, decimal) ||
        !nullable(e.incident_state, x => includes(['open', 'resolved'], x)) ||
        !nullable(e.target, x => notificationTarget(x) !== null)) throw new Error('malformed');
    for (const key of ['account_key', 'venue', 'symbol', 'strategy', 'order_ref', 'status', 'incident_id']) {
      if (!nullable(e[key], x => str(x, 160))) throw new Error('malformed');
    }
  }
  return raw;
}

export function createNotificationState({origin, storage}) {
  const events = new Map(), eventSnapshots = new Map(), reads = new Map();
  let persistent = !!storage, primed = false, watermark = null, nextCursor = null, paged = false, metadata = null, capped = false, pagingCount = 0;
  function readSet(e) {
    const key = storageKey(origin, e);
    if (!reads.has(key)) {
      let ids = [];
      if (persistent) try {
        const saved = JSON.parse(storage.getItem(key) || '[]');
        if (Array.isArray(saved)) ids = saved.filter(x => str(x, 512)).slice(-MAX_READ);
      } catch { persistent = false; }
      reads.set(key, new Set(ids));
    }
    return reads.get(key);
  }
  const isRead = e => readSet(e).has(e.id);
  const items = () => [...events.values()].sort((a, b) => compareTimestamp(b.observed_at, a.observed_at) || b.id.localeCompare(a.id));
  return {
    ingest(page, {older = false, reset = false} = {}) {
      const added = [], previous = watermark;
      for (const e of page.items) {
        const key = notificationKey(e);
        if (!events.has(key)) { events.set(key, e); eventSnapshots.set(key, page.generated_at); added.push(e); }
        else if (e.incident_state === 'resolved' && e.incident_id &&
            events.get(key).incident_id === e.incident_id &&
            compareTimestamp(page.generated_at, eventSnapshots.get(key)) >= 0) {
          // Event identity/payload are immutable; query overlays a confirmed
          // incident resolution. It must update a loaded row without a new alert.
          events.set(key, {...events.get(key), incident_state: 'resolved'});
        }
        eventSnapshots.set(key, laterTimestamp(eventSnapshots.get(key), page.generated_at));
      }
      // Coverage describes the response snapshot, not the event page's age.
      if (!metadata || compareTimestamp(page.generated_at, metadata.generated_at) > 0) {
        metadata = {generated_at: page.generated_at, sources: page.sources, coverage: page.coverage};
      }
      if (!older) {
        // A changed head may hide an entire page of unseen events above the old tail.
        // Rewalk from this head; immutable IDs absorb overlap with loaded history.
        if (!paged || reset || added.length) {
          nextCursor = page.next_cursor; paged = false; pagingCount = page.items.length; capped = false;
        }
        watermark = laterTimestamp(watermark, page.generated_at);
        for (const e of page.items) watermark = laterTimestamp(watermark, e.observed_at);
      } else { paged = true; nextCursor = page.next_cursor; pagingCount += page.items.length; }
      const alerts = !older && primed ? added.filter(e => compareTimestamp(e.observed_at, previous) >= 0 && e.severity !== 'info' && !isRead(e)) : [];
      if (!older) primed = true;
      const sorted = items();
      // Bound the contiguous cursor walk, not accumulated cache size: old cached
      // rows must not prevent paging across a newly arrived gap at the head.
      capped = pagingCount >= MAX_LOADED;
      for (const e of sorted.slice(MAX_LOADED)) { const key = notificationKey(e); events.delete(key); eventSnapshots.delete(key); }
      if (capped) nextCursor = null;
      return alerts;
    },
    markRead(keys) {
      const touched = new Map();
      for (const key of keys) {
        const e = events.get(key); // No watermark: unseen older or future events cannot be marked read.
        if (!e) continue;
        const ids = readSet(e); ids.delete(e.id); ids.add(e.id);
        while (ids.size > MAX_READ) ids.delete(ids.values().next().value);
        touched.set(storageKey(origin, e), ids);
      }
      if (persistent) for (const [key, ids] of touched) try { storage.setItem(key, JSON.stringify([...ids])); } catch { persistent = false; }
    },
    snapshot() {
      const loaded = items().map(e => ({...e, key: notificationKey(e), read: isRead(e)}));
      return {items: loaded, unread: loaded.filter(e => !e.read).length, nextCursor, metadata, persistent, capped, primed};
    },
  };
}

// One request slot for both polling and pagination, independent of page navigation.
export function createNotificationController({state, fetcher, access = createSessionAccess({fetchImpl: fetcher}), onChange = () => {}, onAttention = () => {},
  setTimer = setTimeout, clearTimer = clearTimeout, isVisible = () => true, Abort = AbortController}) {
  let category = 'any', positionsSupported = null;
  let running = false, busy = false, timer = null, active = null, failures = 0, error = null, generation = 0;
  const snapshot = () => ({...state.snapshot(), busy, error, positionsSupported, ended: access.ended});
  const emit = () => onChange(snapshot());
  const clear = () => { if (timer !== null) clearTimer(timer); timer = null; };
  function schedule() {
    clear();
    if (running && isVisible()) timer = setTimer(() => { timer = null; refresh(); }, Math.min(300000, 30000 * 2 ** Math.min(failures, 4)));
  }
  async function refresh({older = false, reset = false} = {}) {
    if (busy || !running || access.ended || !isVisible()) return false;
    const cursor = older ? state.snapshot().nextCursor : null;
    if (older && !cursor) return false;
    clear(); busy = true; emit();
    const requestGeneration = generation;
    const abort = new Abort(); active = abort;
    const timeout = setTimer(() => abort.abort(), 10000);
    let alert = [];
    try {
      const query = new URLSearchParams({limit: String(PAGE_SIZE), category});
      if (cursor) query.set('cursor', cursor);
      const read = () => access.json(`/api/notifications?${query}`, {method: 'GET', headers: {Accept:'application/json'}, cache:'no-store', signal:abort.signal});
      let raw;
      try { raw = await read(); }
      catch (error) {
        if (category !== 'any' || error?.status !== 400 || error?.code !== 'bad_category') throw error;
        category = 'all'; query.set('category', category); raw = await read();
      }
      const page = parseNotificationPage(raw);
      positionsSupported = category === 'any';
      if (older && page.next_cursor === cursor) throw new Error('cursor');
      if (requestGeneration !== generation || access.ended || abort.signal.aborted) return false;
      alert = state.ingest(page, {older, reset}); failures = 0; error = null;
    } catch (e) {
      if (requestGeneration === generation) {
        failures++;
        error = e?.status === 404 ? 'unavailable' : e?.status === 401 || e?.status === 403 ? 'auth' :
          cursor && e?.status === 400 ? 'cursor' : e?.status ? 'http' : e instanceof SyntaxError ? 'malformed' :
          includes(['cursor','malformed','contract'], e?.message) ? e.message : 'connection';
      }
    } finally {
      clearTimer(timeout);
      if (requestGeneration === generation) {
        busy = false; active = null; emit(); if (alert.length) onAttention(alert); schedule();
      }
    }
    return !error;
  }
  const unsubscribe = access.onEnd(() => {
    stop(); error = 'auth'; emit();
  });
  function stop() { running = false; generation++; clear(); active?.abort(); active = null; busy = false; }
  return {
    snapshot, refresh,
    markRead(keys) { state.markRead(keys); emit(); },
    start() { if (running || access.ended) return; running = true; refresh(); },
    stop,
    destroy() { stop(); unsubscribe(); },
    visibilityChanged() { clear(); if (running && isVisible()) refresh(); },
  };
}

const dateText = value => value ? new Date(value).toLocaleString(undefined, {month:'short', day:'numeric', hour:'2-digit', minute:'2-digit', timeZoneName:'short'}) : 'Not supplied';
const stamp = value => value ? `<time datetime="${esc(value)}">${esc(dateText(value))}</time>` : 'Not supplied';
const ERROR_TEXT = {
  unavailable: 'Notifications unavailable. The endpoint is not available on this service yet.',
  auth: 'Notifications unavailable. Desk access is required.',
  cursor: 'Older history is unavailable with this cursor. Refresh to restart paging.',
  http: 'The desk could not serve notifications. Retrying automatically.',
  connection: 'Cannot reach the desk. Retrying automatically; this is not a venue status.',
  malformed: 'Notifications unavailable: the response was malformed. Retrying automatically.',
  contract: 'Notifications unavailable: this response contract is unsupported. Retrying automatically.',
};
export function notificationPanelHtml(snapshot, filter = 'all', serviceEnv = null) {
  const items = snapshot.items.filter(e => filter === 'all' || e.category === filter);
  const meta = snapshot.metadata, sources = meta?.sources || [];
  const gaps = sources.filter(s => s.status !== 'ok');
  return `<div class="nt-toolbar"><div class="nt-filters" role="group" aria-label="Notification category">${['all','positions','orders','system'].map(f => `<button type="button" data-nt-filter="${f}" aria-pressed="${f === filter}">${f[0].toUpperCase() + f.slice(1)}</button>`).join('')}</div><button type="button" data-nt-action="read" ${!items.some(e => !e.read) ? 'disabled' : ''}>Mark shown read</button></div>
    ${serviceEnv === 'staging' ? '<p class="nt-explainer"><strong>Staging activity.</strong> Production notifications are not replayed here.</p>' : ''}
    ${snapshot.positionsSupported === false ? '<p class="nt-local">Position incidents are not served by this service yet. Order and system history remains available.</p>' : ''}
    ${snapshot.error ? `<p class="nt-error" role="status">${ERROR_TEXT[snapshot.error] || ERROR_TEXT.malformed}${meta ? ' Previously loaded history remains below.' : ''}</p>` : ''}
    ${meta ? `<details class="nt-coverage" data-nt-disclosure="coverage"><summary>${sources.length ? `${gaps.length ? `${gaps.length} of ${sources.length} source${sources.length === 1 ? '' : 's'} ${gaps.length === 1 ? 'has' : 'have'} gaps` : `${sources.length} source${sources.length === 1 ? '' : 's'} reporting`}` : 'Source coverage not supplied'} · ${meta.coverage.truncated ? 'History truncated' : 'Retained history'}</summary><p>${meta.coverage.since ? `Coverage since ${stamp(meta.coverage.since)}.` : 'Coverage start not supplied.'} ${meta.coverage.truncated ? 'Earlier events may be missing.' : 'Coverage is limited to the supplied sources.'}</p><p>Snapshot generated ${stamp(meta.generated_at)}.</p><ul>${sources.map(s => `<li><b>${esc(s.id)}</b><span class="nt-source-${s.status}">${esc(s.status)}</span><small>${s.as_of ? `As of ${stamp(s.as_of)}` : 'No as-of time'}${s.error_code ? ` · ${esc(String(s.error_code).replaceAll('_', ' '))}` : ''}</small></li>`).join('')}</ul></details>` : `<p class="nt-empty">${snapshot.busy ? 'Loading recorded activity…' : 'No notification history has been loaded.'}</p>`}
    ${!snapshot.persistent ? '<p class="nt-local">Read state is kept only for this session; browser storage is unavailable.</p>' : ''}
    ${items.length ? `<p class="nt-count">${items.length} ${filter === 'all' ? '' : filter + ' '}event${items.length === 1 ? '' : 's'} · ${snapshot.unread} unread</p>` : ''}
    <ol class="nt-list" aria-label="Loaded ${esc(filter === 'all' ? 'notifications' : filter + ' notifications')}">${items.map(e => eventHtml(e)).join('')}</ol>
    ${meta && !items.length ? `<p class="nt-empty">No ${filter === 'all' ? '' : filter + ' '}events in loaded history.${snapshot.nextCursor ? ' Older history may contain more.' : ''}${gaps.length ? ` ${gaps.length === sources.length ? 'No source is' : `${gaps.length} of ${sources.length} sources ${gaps.length === 1 ? 'is' : 'are'} not`} fully reporting, so this is not an all-clear.` : ''}</p>` : ''}
    ${meta && !items.length && !snapshot.nextCursor && !snapshot.capped ? '' : `<footer class="nt-paging"><span>${snapshot.capped ? 'Showing the latest 500 loaded events.' : snapshot.nextCursor ? 'Older retained events are available.' : meta ? 'End of supplied history.' : 'Coverage is not yet available.'}</span><button type="button" data-nt-action="older" ${snapshot.busy || !snapshot.nextCursor ? 'disabled' : ''}>Load older</button></footer>`}`;
}
function eventHtml(e) {
  const time = e.time_basis === 'source' ? e.occurred_at : e.observed_at;
  const estimate = e.type === 'kill_near' && e.status === 'estimate';
  const groupedStop = ['stop_near', 'stop_through'].includes(e.type) && e.symbol === null && !!e.strategy;
  // A fill says what happened in plain words: bought or sold, and how many (owner, 2026-10-14).
  const title = e.type === 'fill' && e.side ? `${e.side === 'buy' ? 'Bought' : 'Sold'}${e.qty ? ` ${e.qty}` : ''}` : groupedStop ? `Strategy stops ${e.type === 'stop_near' ? 'near' : 'through'}` : Object.hasOwn(TYPES, e.type) ? TYPES[e.type][1] : 'Recorded event';
  const headline = `${e.execution_env === 'simulated' ? 'Simulated · ' : e.execution_env === 'shadow' ? 'Tracked · ' : ''}${title}${estimate ? ' · estimate' : ''}`;
  const context = [e.execution_env, e.account_key || e.venue, e.strategy].filter(Boolean).join(' · ');
  // The facts a reader acts on; where the record came from sits in one muted line under them.
  const detail = [
    ['Side', e.side], [e.type === 'fill' ? 'Execution quantity' : 'Requested quantity', e.qty], ['Filled quantity supplied', e.filled_qty],
    ['Strategy', e.strategy], ['Account', e.account_key || e.venue], ['Execution', e.execution_env],
    [estimate ? 'Basis' : 'Source status', estimate ? 'Estimate; separate from the session loss limit reading' : e.status],
    ['Incident', e.incident_state], ['Order reference', e.order_ref],
  ].filter(([,value]) => value !== null && value !== undefined);
  const provenance = [e.service_env, e.source_id].filter(Boolean).join(' · ');
  const target = notificationTarget(e.target);
  return `<li class="nt-event nt-${e.severity} ${e.read ? 'nt-read' : 'nt-unread'}"><details data-nt-disclosure="${esc(e.key)}"><summary><span class="nt-dot" role="img" aria-label="${e.read ? 'Read' : 'Unread'}"></span><span class="nt-event-main"><strong>${esc(headline)}${e.symbol ? ` · ${esc(e.symbol)}` : ''}</strong><small>${esc(context)}</small></span><span class="nt-event-time">${SEVERITY_BADGE[e.severity] || ''}<small>${e.time_basis === 'source' ? 'Source' : 'Observed'} ${stamp(time)}</small></span></summary><div class="nt-event-detail"><p>${esc(e.message)}</p>${groupedStop || estimate ? '<p>Recorded when this incident opened; these figures are not a live update.</p>' : ''}<dl>${detail.map(([label,value]) => `<div><dt>${label}</dt><dd>${esc(value)}</dd></div>`).join('')}</dl><p class="nt-provenance">${esc(provenance)} · Source time ${stamp(e.occurred_at)} · Observed time ${stamp(e.observed_at)}</p><div class="nt-event-actions">${target ? `<a href="${esc(target)}" data-nt-target>Open ${esc(e.target.tab)} evidence</a>` : '<span>No evidence link supplied</span>'}<button type="button" data-nt-read="${esc(e.key)}" ${e.read ? 'disabled' : ''}>${e.read ? 'Read' : 'Mark read'}</button></div></div></details></li>`;
}

export function mountNotifications({host, fetcher, access = fetcher ? createSessionAccess({fetchImpl: fetcher}) : sessionAccess, origin = location.origin,
  storage, navigate = href => { location.hash = href; }, document: doc = document, window: win = window} = {}) {
  if (!host) return null;
  if (storage === undefined) try { storage = win.localStorage; } catch { storage = null; }
  // The server marks staging before JS loads, even when the feed is empty or
  // unavailable. Replay holdings do not change this service-local feed's scope.
  const serviceEnv = doc.body.classList.contains('staging') ? 'staging' : null;
  const state = createNotificationState({origin, storage});
  host.classList.add('nt-host');
  host.innerHTML = '<button type="button" class="nt-trigger" aria-label="Notifications, loading" aria-haspopup="dialog" aria-controls="notification-panel"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 17h14l-2-3V9a5 5 0 0 0-10 0v5zM10 20h4"/></svg><span class="nt-trigger-label">Notifications</span><span class="nt-badge" hidden></span></button>';
  const trigger = host.firstElementChild;
  const dialog = doc.createElement('dialog'); dialog.id = 'notification-panel'; dialog.className = 'nt-panel'; dialog.setAttribute('aria-labelledby', 'notification-title');
  dialog.innerHTML = '<header class="nt-heading"><div><span>Activity &amp; status</span><h2 id="notification-title">Notifications</h2></div><button type="button" data-nt-action="refresh">Refresh</button><button type="button" data-nt-action="close" aria-label="Close notifications">Close <kbd>Esc</kbd></button></header><div class="nt-body"></div>';
  const attention = doc.createElement('aside'); attention.className = 'nt-attention'; attention.hidden = true; attention.setAttribute('aria-label', serviceEnv === 'staging' ? 'New staging notifications' : 'New notifications');
  attention.innerHTML = '<p></p><button type="button" data-nt-view>View</button><button type="button" data-nt-dismiss aria-label="Dismiss notification notice">Dismiss</button>';
  const announcement = doc.createElement('p'); announcement.className = 'sr-only'; announcement.setAttribute('role', 'status');
  announcement.setAttribute('aria-live', 'polite'); announcement.setAttribute('aria-atomic', 'true');
  doc.body.append(dialog, attention, announcement);
  const body = dialog.querySelector('.nt-body');
  let filter = 'all', current = null, alertCount = 0, ownerCount = 0;
  function paint(snapshot) {
    current = snapshot;
    if (snapshot.ended) {
      if (dialog.open) dialog.close();
      clearAttention(); trigger.disabled = true;
    }
    const focused = dialog.contains(doc.activeElement) ? doc.activeElement : null;
    const hadBodyFocus = body.contains(focused);
    const focusAttr = ['data-nt-action','data-nt-filter','data-nt-read'].find(key => focused?.hasAttribute(key));
    const focusValue = focusAttr ? focused.getAttribute(focusAttr) : null;
    const focusDisclosure = focused?.closest('details')?.dataset.ntDisclosure;
    const focusLink = focused?.hasAttribute('data-nt-target');
    const disclosures = new Set([...body.querySelectorAll('details[open]')].map(el => el.dataset.ntDisclosure));
    const scroll = body.scrollTop;
    body.innerHTML = notificationPanelHtml(snapshot, filter, serviceEnv);
    for (const el of body.querySelectorAll('details')) if (disclosures.has(el.dataset.ntDisclosure)) el.open = true;
    body.scrollTop = scroll;
    const disclosure = [...body.querySelectorAll('details')].find(el => el.dataset.ntDisclosure === focusDisclosure);
    const control = focusAttr ? [...dialog.querySelectorAll(`[${focusAttr}]`)].find(el => el.getAttribute(focusAttr) === focusValue && !el.disabled) : null;
    (control || (focusLink ? disclosure?.querySelector('a') : null) || (focusDisclosure ? disclosure?.querySelector('summary') : null) || (hadBodyFocus ? dialog.querySelector('[data-nt-action="close"]') : null))?.focus({preventScroll:true});
    dialog.querySelector('[data-nt-action="refresh"]').disabled = snapshot.busy;
    body.setAttribute('aria-busy', String(snapshot.busy));
    const badge = trigger.querySelector('.nt-badge'); badge.hidden = !snapshot.unread && !snapshot.error;
    badge.textContent = snapshot.error ? '!' : snapshot.unread > 99 ? '99+' : String(snapshot.unread);
    trigger.classList.toggle('nt-has-error', !!snapshot.error);
    const label = `${serviceEnv === 'staging' ? 'Staging notifications' : 'Notifications'}, ${snapshot.unread} unread in loaded history${snapshot.error ? ', update unavailable' : ''}`;
    trigger.setAttribute('aria-label', label); trigger.title = label;
  }
  function clearAttention() { attention.hidden = true; announcement.textContent = ''; alertCount = 0; ownerCount = 0; }
  function open() { if (access.ended) return; if (!dialog.open) dialog.showModal(); clearAttention(); }
  function close() { dialog.close(); trigger.focus({preventScroll: true}); }
  const controller = createNotificationController({state, access, isVisible: () => !doc.hidden, onChange: paint, onAttention(events) {
    if (dialog.open) return;
    alertCount += events.length; ownerCount += events.filter(e => e.severity === 'critical').length;
    attention.querySelector('p').textContent = `${serviceEnv === 'staging' ? 'Staging activity: ' : ''}${alertCount} new ${alertCount === 1 ? 'alert' : 'alerts'} from the desk${ownerCount ? `, ${ownerCount} ${ownerCount === 1 ? 'needs' : 'need'} you` : ''}.`;
    attention.hidden = false;
    announcement.textContent = attention.querySelector('p').textContent;
  }});
  trigger.addEventListener('click', e => { e.stopPropagation(); open(); });
  dialog.addEventListener('keydown', e => e.stopPropagation());
  dialog.addEventListener('cancel', e => { e.preventDefault(); close(); });
  dialog.addEventListener('click', e => {
    e.stopPropagation();
    const target = e.target.closest('button, a');
    if (!target) { if (e.target === dialog) { const r = dialog.getBoundingClientRect(); if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) close(); } return; }
    if (target.hasAttribute('data-nt-filter')) { filter = target.dataset.ntFilter; paint(controller.snapshot()); }
    else if (target.hasAttribute('data-nt-read')) controller.markRead([target.dataset.ntRead]);
    else if (target.hasAttribute('data-nt-target')) { e.preventDefault(); close(); navigate(target.getAttribute('href')); }
    else if (target.dataset.ntAction === 'close') close();
    else if (target.dataset.ntAction === 'refresh') controller.refresh({reset:true});
    else if (target.dataset.ntAction === 'older') controller.refresh({older:true});
    else if (target.dataset.ntAction === 'read') controller.markRead(current.items.filter(x => filter === 'all' || x.category === filter).map(x => x.key));
  });
  attention.addEventListener('click', e => { e.stopPropagation(); if (e.target.closest('[data-nt-view]')) open(); if (e.target.closest('[data-nt-dismiss]')) clearAttention(); });
  const visible = () => controller.visibilityChanged(), stop = () => controller.stop(), start = () => controller.start();
  doc.addEventListener('visibilitychange', visible); win.addEventListener('pagehide', stop); win.addEventListener('pageshow', start);
  paint(controller.snapshot()); controller.start();
  return {isOpen: () => dialog.open, open, close, refresh: options => controller.refresh(options), destroy() {
    controller.destroy(); doc.removeEventListener('visibilitychange', visible); win.removeEventListener('pagehide', stop); win.removeEventListener('pageshow', start);
    dialog.remove(); attention.remove(); announcement.remove(); host.replaceChildren();
  }};
}
