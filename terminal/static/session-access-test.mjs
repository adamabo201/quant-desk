import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {createSessionAccess, signInHref, signOut, SessionEndedError} from './session-access.js';
import {ideaLevels, ideaExitAt} from './ai-position.js';

const response = (status, body = {}) => ({status, ok: status >= 200 && status < 300, json: async () => body});
const deferred = () => { let resolve; const promise = new Promise(done => { resolve = done; }); return {promise, resolve}; };

test('sign-in destination remains local and preserves only an app fragment', () => {
  assert.equal(signInHref('#markets'), '/login#markets');
  assert.equal(signInHref('#execution/decision%3Adt-example'), '/login#execution/decision%3Adt-example');
  for (const value of ['', null, '//evil.example', 'https://evil.example/#desk', '/?token=private',
    '#desk?token=private', '#desk/%3Ftoken=private', '#desk/%0asecret', '#desk/%', '#outside', '#desk/' + 'x'.repeat(2048)]) {
    assert.equal(signInHref(value), '/login');
  }
});

test('successful JSON reads preserve data and existing request options', async () => {
  let options;
  const access = createSessionAccess({fetchImpl: async (_url, init) => { options = init; return response(200, {value: 12}); }});
  assert.deepEqual(await access.json('/api/desk', {cache: 'no-store', headers: {Accept: 'application/json'}}), {value: 12});
  assert.equal(options.credentials, 'same-origin');
  assert.equal(options.cache, 'no-store');
  assert.equal(options.headers.Accept, 'application/json');
  assert.ok(options.signal instanceof AbortSignal);
  assert.equal(access.ended, false);
});

test('malformed successful JSON stays a failed read rather than a successful empty payload', async () => {
  const access = createSessionAccess({fetchImpl: async () => ({status: 200, ok: true,
    json: async () => { throw new SyntaxError('malformed synthetic JSON'); }})});
  await assert.rejects(access.json('/api/desk'), SyntaxError);
  assert.equal(access.ended, false);
});

test('non-JSON error bodies preserve HTTP errors and do not latch ordinary server failures', async () => {
  const access = createSessionAccess({fetchImpl: async () => ({status: 503, ok: false,
    json: async () => { throw new SyntaxError('not JSON'); }})});
  await assert.rejects(access.json('/api/desk'), error => error.message === 'HTTP 503' && error.status === 503);
  assert.equal(access.ended, false);
});

test('one 401 aborts pending reads, notifies once and blocks all later requests', async () => {
  const waiting = [], notices = [];
  const access = createSessionAccess({fetchImpl: (url, init) => {
    const wait = deferred(); waiting.push({url, init, ...wait}); return wait.promise;
  }});
  access.onEnd(() => notices.push('ended'));
  const a = access.json('/api/desk'), b = access.json('/api/quotes');
  const rejected = Promise.all([assert.rejects(a, SessionEndedError), assert.rejects(b, SessionEndedError)]);
  waiting[1].resolve(response(401));
  await Promise.resolve();
  assert.ok(waiting.every(item => item.init.signal.aborted));
  waiting[0].resolve(response(200, {retained: 'must not revive'}));
  await rejected;
  assert.deepEqual(notices, ['ended']);
  await assert.rejects(access.json('/api/desk'), SessionEndedError);
  assert.equal(waiting.length, 2);
  access.onEnd(() => notices.push('late listener'));
  assert.deepEqual(notices, ['ended', 'late listener']);
});

test('401 during another response body read discards that late successful body', async () => {
  const body = deferred(), started = deferred();
  const access = createSessionAccess({fetchImpl: async url => url === '/api/slow'
    ? {status: 200, ok: true, json: () => { started.resolve(); return body.promise; }} : response(401)});
  const slow = access.json('/api/slow');
  const rejected = assert.rejects(slow, SessionEndedError);
  await started.promise;
  await assert.rejects(access.json('/api/desk'), SessionEndedError);
  body.resolve({late: true});
  await rejected;
});

test('network errors and 403 retain ordinary error behavior without false session expiry', async () => {
  const denied = createSessionAccess({fetchImpl: async () => response(403, {error: 'forbidden'})});
  await assert.rejects(denied.json('/api/desk'), error => error.status === 403 && error.code === 'forbidden');
  assert.equal(denied.ended, false);
  const offline = createSessionAccess({fetchImpl: async () => { throw Error('offline'); }});
  await assert.rejects(offline.json('/api/desk'), /offline/);
  assert.equal(offline.ended, false);
});

test('a chart-only 401 closes its drawer and clears chart polling through the shared latch', async () => {
  const calls = [], cleared = [], nodes = new Map();
  const access = createSessionAccess({fetchImpl: async url => { calls.push(url); return response(401); }});
  let pageEnded = 0;
  access.onEnd(() => { pageEnded++; });
  const node = id => nodes.get(id) || nodes.set(id, {hidden: false, classList: {remove() {}}, focus() {}}).get(id);
  const source = readFileSync(new URL('./charts.js', import.meta.url), 'utf8').replace(/^import .+;\n/gm, '')
    .replace(/^export \{[^}]*\} from ['"][^'"]+['"];\n/gm, '').replace(/^export /gm, '');
  const context = vm.createContext({sessionAccess: access, Map, Set, ideaLevels, ideaExitAt,
    document: {getElementById: node, body: {classList: {remove() {}}}},
    clearInterval: id => cleared.push(id), matchMedia: () => ({matches: true})});
  vm.runInContext(source + '\nglobalThis.api = {getJSON, state, openChart};', context);
  Object.assign(context.api.state, {open: true, timer: 57, token: 6, chart: {remove() {}}});
  await assert.rejects(context.api.getJSON('/api/quotes?symbols=SPY'), SessionEndedError);
  assert.equal(pageEnded, 1);
  assert.equal(context.api.state.open, false);
  assert.equal(context.api.state.token, 7);
  assert.equal(context.api.state.timer, null);
  assert.ok(cleared.includes(57));
  assert.equal(node('chart-drawer').hidden, true);
  context.api.openChart({kind: 'alpaca', symbol: 'SPY'});
  await assert.rejects(context.api.getJSON('/api/bars?symbol=SPY'), SessionEndedError);
  assert.equal(calls.length, 1);
});

test('the account entry is a static same-origin link even before JavaScript loads', () => {
  const html = readFileSync(new URL('./index.html', import.meta.url), 'utf8');
  assert.match(html, /<a id="account-link"[^>]*href="\/login"[^>]*aria-label="Account and sign out"/);
});

test('an already aborted caller signal prevents a request without ending shared access', async () => {
  let calls=0; const access=createSessionAccess({fetchImpl:async()=>{calls++;return response(200);}});
  const caller=new AbortController(), reason=new Error('caller cancelled before request'); caller.abort(reason);
  await assert.rejects(access.json('/api/notifications',{signal:caller.signal}),error=>error===reason);
  assert.equal(calls,0); assert.equal(access.ended,false);
  await access.json('/api/desk'); assert.equal(calls,1);
});

test('in-flight caller cancellation aborts only that request and removes its signal listener', async () => {
  const caller=new AbortController(), reason=new Error('caller timeout'); let attached=0,removed=0,requestSignal;
  const signal={get aborted(){return caller.signal.aborted;},get reason(){return caller.signal.reason;},
    addEventListener(...args){attached++;caller.signal.addEventListener(...args);},
    removeEventListener(...args){removed++;caller.signal.removeEventListener(...args);}};
  const access=createSessionAccess({fetchImpl:async(url,init)=>{
    if(url==='/api/desk')return response(200,{kept:true});
    requestSignal=init.signal;
    return new Promise((_resolve,reject)=>init.signal.addEventListener('abort',()=>reject(init.signal.reason)));
  }});
  const pending=access.json('/api/notifications',{signal}); const rejected=assert.rejects(pending,error=>error===reason);
  assert.equal(attached,1); caller.abort(reason); await rejected;
  assert.equal(requestSignal.aborted,true); assert.equal(removed,1); assert.equal(access.ended,false);
  assert.deepEqual(await access.json('/api/desk'),{kept:true});
});

test('successful and failed requests both release caller signal listeners', async () => {
  for (const status of [200,503]) {
    const caller=new AbortController(); let attached=0,removed=0;
    const signal={get aborted(){return caller.signal.aborted;},
      addEventListener(...args){attached++;caller.signal.addEventListener(...args);},
      removeEventListener(...args){removed++;caller.signal.removeEventListener(...args);}};
    const access=createSessionAccess({fetchImpl:async()=>response(status)});
    if(status===200)await access.json('/api/notifications',{signal});
    else await assert.rejects(access.json('/api/notifications',{signal}),error=>error.status===status);
    assert.equal(attached,1); assert.equal(removed,1);
  }
});

test('signOut reads the CSRF token, posts the logout with it and reports a failure plainly', async () => {
  const calls = [];
  const ok = async (url, o = {}) => { calls.push([url, o.method || 'GET', o.headers?.['X-CSRF-Token']]); return url === '/auth/session' ? {ok: true, json: async () => ({authenticated: true, csrf: 'tok'})} : {ok: true, json: async () => ({})}; };
  await signOut({fetchImpl: ok});
  assert.deepEqual(calls, [['/auth/session', 'GET', undefined], ['/auth/logout', 'POST', 'tok']]);
  const none = []; await signOut({fetchImpl: async (u) => { none.push(u); return {ok: true, json: async () => ({authenticated: false})}; }});
  assert.deepEqual(none, ['/auth/session']);
  const bad = async (url) => url === '/auth/session' ? {ok: true, json: async () => ({authenticated: true, csrf: 'x'})} : {ok: false, status: 403, json: async () => ({})};
  await assert.rejects(signOut({fetchImpl: bad}), /Could not sign out/);
  await assert.rejects(signOut({fetchImpl: async () => { throw new Error('net'); }}), /Could not sign out/);
});

test('every page has a Sign out control in the header and the brand menu, wired once', () => {
  const html = readFileSync(new URL('./index.html', import.meta.url), 'utf8');
  assert.equal((html.match(/data-sign-out/g) || []).length, 2);
  assert.match(html, /<header class="v-head">[\s\S]*data-sign-out[\s\S]*<\/header>/);
  assert.match(readFileSync(new URL('./v2.js', import.meta.url), 'utf8'), /\['sign-out', 'sign-out-pop'\][\s\S]*signOut\(\)/);
});
