// The desk's owner-only guest access dialog (#3256, moved from the account page): visibility, the guest list, the shown-once credential block,
// the audit lines and the in-page revoke confirm. Fixture shapes are GET/POST /auth/guests (terminal/auth.py).
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import * as G from './guests.js';
import * as I from './login-invite.js';

const list = {
  active: 2, max_active: 20, as_of: '2026-11-22T10:00:00Z', can_create: true, retry_after_s: null,
  guests: [
    {username: 'guest-a1b2c3', label: 'Dana', created_at: '2026-11-22T09:00:00Z', expires_at: '2026-11-23T09:00:00Z',
     expires_in_s: 82800, sessions: 1},
    {username: 'guest-zz9900', label: 'Board', created_at: '2026-11-21T10:30:00Z', expires_at: '2026-11-22T10:30:00Z',
     expires_in_s: 1800, sessions: 0},
  ],
  audit: [{ts: '2026-11-22T09:05:00Z', event: 'guest_login_ok', guest: 'guest-a1b2c3', label: 'Dana', client: '203.0.113.9'},
          {ts: '2026-11-22T09:00:00Z', event: 'guest_created', guest: 'guest-a1b2c3', label: 'Dana', client: '198.51.100.1'}],
};

test('the guest section is for the owner only', () => {
  assert.equal(G.isOwner({authenticated: true, role: 'owner'}), true);
  for (const state of [{authenticated: true, role: 'viewer'}, {authenticated: true, role: 'guest'},
                       {authenticated: false}, null, undefined]) {
    assert.equal(G.isOwner(state), false);
  }
});

test('the list answers who holds access and for how long', () => {
  assert.equal(G.summary(list), '2 guest logins active of 20. As of 2026-11-22 10:00 UTC.');
  assert.equal(G.summary({...list, active: 0, guests: []}), 'No guest logins active. As of 2026-11-22 10:00 UTC.');
  assert.match(G.summary({...list, can_create: false, retry_after_s: 1800}), /New logins wait 30 min\./);
  assert.deepEqual(G.guestRows(list), [
    {username: 'guest-a1b2c3', label: 'Dana', expires: 'expires in 23 h 0 min', sessions: '1 session open'},
    {username: 'guest-zz9900', label: 'Board', expires: 'expires in 30 min', sessions: 'not signed in'},
  ]);
  assert.equal(G.expiresIn(30), 'under a minute');
});

test('a new credential is shown once with its expiry', () => {
  const block = G.credentialBlock({username: 'guest-a1b2c3', password: 'p'.repeat(32), label: 'Dana',
                                   expires_at: '2026-11-23T09:00:00Z', shown_once: true});
  assert.equal(block.password, 'p'.repeat(32));
  assert.match(block.note, /^Shown once\./);
  assert.equal(block.expiry, 'Dana · works for 24 hours, until 2026-11-23 09:00 UTC.');
});

test('audit lines name the guest and the event, never the client address', () => {
  const rows = G.auditRows(list.audit);
  assert.deepEqual(rows[0], {when: '2026-11-22 09:05 UTC', text: 'guest-a1b2c3 · Dana · signed in'});
  assert.equal(G.auditRows(Array(30).fill(list.audit[0])).length, 10);
  assert.doesNotMatch(JSON.stringify(rows), /203\.0\.113/);
});

test('revoke asks in the page, and failures say what to do', () => {
  assert.equal(G.confirmText(G.guestRows(list)[0]), 'Revoke Dana (guest-a1b2c3)? Their sessions end on their next request.');
  assert.match(G.failureText({code: 'guest_limit', retry: '600'}), /One frees in 10 min/);
  assert.match(G.failureText({status: 403, code: 'owner_required'}), /sign in again/);
  const source = readFileSync(new URL('./guests.js', import.meta.url), 'utf8');
  for (const banned of ['confirm(', 'innerHTML', 'localStorage', 'sessionStorage']) assert.ok(!source.includes(banned), banned);
});

test('the invite link keeps the secret in the fragment and round-trips any password', () => {
  const link = G.inviteLink('https://example.com', 'guest-a1b2c3', 'p:w/d?#%&=+ é');
  assert.ok(link.startsWith('https://example.com/login#guest=guest-a1b2c3:'));
  assert.equal(new URL(link).search, '', 'nothing in the query: only the fragment holds the secret');
  assert.deepEqual(I.parseInvite(new URL(link).hash), {username: 'guest-a1b2c3', password: 'p:w/d?#%&=+ é'});
});

test('only a well-formed invite fragment is read', () => {
  for (const hash of ['', '#desk', '#guest=', '#guest=onlyuser', '#guest=:pw', '#guest=u:%E0%A4%A', null, undefined, '#guest=u:' + 'x'.repeat(600)]) {
    assert.equal(I.parseInvite(hash), null, String(hash).slice(0, 30));
  }
});

test('a failed invite says plainly it expired or was revoked', () => {
  assert.match(I.inviteFailure({code: 'invalid_credentials', status: 401}), /expired or was revoked/);
  assert.match(I.inviteFailure({status: 429}), /Too many attempts/);
  assert.match(I.inviteFailure(new Error('x')), /ask the owner/);
});

test('the desk offers Copy invite link and says how long the link works', () => {
  const html = readFileSync(new URL('./index.html', import.meta.url), 'utf8');
  assert.match(html, /id="guest-copy-invite"[^>]*>Copy invite link</);
  assert.match(html, /works exactly as long as the login: 24 hours, or until you revoke it/);
});

test('login.js clears the fragment before any request and signs in once', () => {
  const src = readFileSync(new URL('./login.js', import.meta.url), 'utf8');
  const clear = src.indexOf('history.replaceState'), firstRequest = src.indexOf("request('/auth/session')");
  assert.ok(clear > 0 && clear < firstRequest, 'cleared before the first request');
  assert.equal((src.match(/attempt\(inviteFailure\)/g) || []).length, 1);
  assert.match(src, /already signed in\. Sign out first/);
});

test('the account page no longer holds the guest panel and only points to the desk', () => {
  const html = readFileSync(new URL('./login.html', import.meta.url), 'utf8');
  const js = readFileSync(new URL('./login.js', import.meta.url), 'utf8');
  assert.doesNotMatch(html, /guest-panel|guest-form|guest-create/);
  assert.doesNotMatch(js, /guests\.js|mountGuests/);
  assert.match(js, /Guest links are in the desk: Settings → Guest access\./);
  assert.match(js, /login-invite\.js/);
});

test('the desk menu line and Settings panel are owner-only and open the one dialog', () => {
  const html = readFileSync(new URL('./index.html', import.meta.url), 'utf8');
  assert.match(html, /<p class="pop-link" id="guests-pop" hidden><button[^>]*data-open-guests>Guest access</);
  assert.match(html, /id="guests" class="v-dialog"[^>]*hidden>/);
  const v2 = readFileSync(new URL('./v2.js', import.meta.url), 'utf8');
  assert.match(v2, /\$\('guests-pop'\)\.hidden = !account\.owner/);
  assert.match(v2, /if \(!account\.owner \|\| sessionAccess\.ended\) return;/);
  assert.match(v2, /owner: account\.owner/);
});

test('Settings shows the Guest access panel for the owner and nothing for anyone else', async () => {
  const {settingsPage} = await import('./settings.js');
  const owner = settingsPage({}, {owner: true}), other = settingsPage({}, {}), viewer = settingsPage({}, {owner: false});
  assert.match(owner, /id="guest-access"/);
  assert.match(owner, /data-open-guests/);
  assert.doesNotMatch(other, /guest-access|data-open-guests/);
  assert.doesNotMatch(viewer, /guest-access|data-open-guests/);
});

test('mounting for a viewer or guest fetches nothing and keeps no credential', () => {
  const calls = [];
  const nodes = new Map();
  const node = () => ({textContent: '', hidden: false, dataset: {}, value: '', children: [], addEventListener() {}, querySelectorAll: () => [],
                       replaceChildren() {}, append() {}, focus() {}});
  const doc = {getElementById: id => nodes.get(id) || nodes.set(id, node()).get(id), defaultView: {location: {origin: 'https://x'}}};
  const m = G.mountGuests(doc, async path => { calls.push(path); return {}; });
  assert.equal(m.show({authenticated: true, role: 'viewer', csrf: 'c'}), false);
  assert.equal(m.show({authenticated: true, role: 'guest', csrf: 'c'}), false);
  assert.equal(m.show({authenticated: false}), false);
  assert.deepEqual(calls, []);
  assert.equal(m.show({authenticated: true, role: 'owner', csrf: 'c'}), true);
  assert.deepEqual(calls, ['/auth/guests']);
});
