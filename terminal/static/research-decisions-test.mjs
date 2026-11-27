import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {researchPage, researchDecisionState, researchDecisionsHtml} from './v2-views.js';
import {setNow} from './v2-model.js';

const canonical = JSON.parse(readFileSync(new URL('../../lab/research/decisions/shortfall-feasibility-v1.json', import.meta.url), 'utf8'));
const now = Date.parse('2026-09-28T00:00:00Z');
setNow(() => now);
const proposal = () => ({...structuredClone(canonical), fixture: true,
  projection: {owner_event_verification: 'verified'}}); // Synthetic verification only; the backend never emits this.
const source = 'https://github.com/example-owner/polymarket-research-desk/issues/368#issuecomment-1';
// Synthetic source attestations exercise display rules; these are not real owner messages.
const response = (record, extra = {}) => ({id: 'synthetic-response-1', at: '2026-09-27T20:00:00Z',
  response: 'approve', reason: 'Synthetic owner response for display validation.', reviewed_revision: record.revision,
  reviewed_source_revision: record.source_revision, reviewed_scope: record.requested_scope,
  source_event: {kind: 'direct_owner_message', actor: 'owner', event_id: 'synthetic-event-1', at: '2026-09-27T19:59:00Z', url: source},
  attestation: {reviewer: 'Synthetic independent reviewer', at: '2026-09-27T20:00:00Z', url: source}, ...extra});
const render = record => researchDecisionsHtml([record], now, record.research_id);
const page = (records, open = 'crypto-trend-basket') => researchPage({leaderboard: {experiments: [{
  experiment: 'crypto-trend-basket', hypothesis: 'Saved strategy hypothesis', verdict: 'INCUBATE', selected: {},
  owner_decisions: records,
}]}}, {open, stage: 'all'}, {});

test('absent and empty records do not invent decisions or permission', () => {
  assert.match(researchDecisionsHtml(undefined, now), /not supplied in this response/);
  assert.match(researchDecisionsHtml([], now), /No owner decision records in this response/);
  assert.match(researchDecisionsHtml([null], now), /record unavailable/);
  assert.equal(researchDecisionState(null, now).status, 'Record unavailable');
  assert.doesNotMatch(page(undefined), /Owner response recorded|Approved|owner:/);
});

test('the canonical #321 proposal renders in the existing Research expansion with real links and no invented response', () => {
  assert.deepEqual(canonical.responses, []);
  assert.equal(canonical.research_id, 'crypto-trend-basket');
  const html = page([canonical]);
  for (const expected of ['Owner decision', 'Observed facts', 'Interpretation', 'Assumptions', 'Supporting evidence',
    'Opposing evidence', 'No action', 'Exposure', 'Downside', 'Requested scope', 'Invalidation', 'Prerequisites',
    'Response history', 'Owner response absent', 'No owner response is recorded', '182-day window', '67 synthetic checks']) {
    assert.ok(html.includes(expected), expected);
  }
  assert.match(html, /href="https:\/\/github\.com\/example-owner\/polymarket-research-desk\/issues\/321#issuecomment-5857721633"/);
  assert.match(html, new RegExp(`/blob/${canonical.source_revision}/lab/studies/shortfall_preregistration.md`));
  assert.match(html, /<b>pending<\/b>/);
  assert.doesNotMatch(html, /<form|<input|data-approve|SYNTHETIC FIXTURE/);
  assert.match(html, /Read-only record/);
  assert.doesNotMatch(page([canonical], null), /owner:shortfall-feasibility|Response history/);
});

test('opposing evidence remains separate and visible even with a recorded response', () => {
  const record = proposal(); record.responses.push(response(record));
  const before = structuredClone(record), html = render(record);
  assert.equal(researchDecisionState(record, now).status, 'Owner response recorded');
  assert.match(html, /SYNTHETIC FIXTURE/);
  assert.match(html, /Opposing evidence/);
  assert.match(html, /Trace target changes do not prove fill allocation/);
  assert.match(html, /<b>pending<\/b>/);
  assert.match(html, /not authenticated by this browser/);
  assert.match(html, /No response shown here authorizes orders, acquisition or dispatch/);
  assert.deepEqual(record, before, 'rendering does not mutate the proposal or response history');
});

test('expiry invalidates a current affirmative response without deleting its evidence', () => {
  const record = proposal(); record.responses.push(response(record));
  const expired = Date.parse(record.expires_at);
  assert.equal(researchDecisionState(record, expired).status, 'Expired — revalidation needed');
  const html = researchDecisionsHtml([record], expired);
  assert.match(html, /Expired — revalidation needed/);
  assert.match(html, /Synthetic owner response for display validation/);
  assert.match(html, /Opposing evidence/);
  assert.equal(researchDecisionState(record, NaN).status, 'Expiry unavailable');
});

test('changed proposal revision, source revision or scope makes prior responses stale', () => {
  for (const patch of [{revision: 2}, {source_revision: 'a'.repeat(40)}, {requested_scope: 'A different request'}]) {
    const record = proposal(); record.responses.push(response(record)); Object.assign(record, patch);
    assert.equal(researchDecisionState(record, now).status, 'Revised — revalidation needed');
    const html = render(record);
    assert.match(html, /Prior response — revalidation needed/);
    assert.match(html, /Synthetic owner response for display validation/);
    assert.doesNotMatch(html, /<b>Recorded owner response<\/b>/);
  }
});

test('rejected and deferred histories retain reasons and evidence in append order', () => {
  const record = proposal();
  record.responses.push(response(record, {response: 'reject', reason: 'Synthetic rejection: attribution remains unavailable.'}));
  assert.equal(researchDecisionState(record, now).status, 'Rejected');
  assert.match(render(record), /Synthetic rejection: attribution remains unavailable/);
  record.responses.push(response(record, {id: 'synthetic-response-2', response: 'defer', reason: 'Synthetic deferral: inspect a later proposal.'}));
  assert.equal(researchDecisionState(record, now).status, 'Deferred');
  const html = render(record);
  assert.ok(html.indexOf('Synthetic rejection:') < html.indexOf('Synthetic deferral:'));
  assert.match(html, /Trace target changes do not prove fill allocation/);
  assert.equal(record.responses.length, 2);
});

test('missing record and response provenance cannot produce an affirmative status', () => {
  for (const patch of [{source_revision: null}, {source_url: null}, {as_of: null}, {expires_at: null}, {responses: null}]) {
    const record = proposal(); record.responses.push(response(record)); Object.assign(record, patch);
    assert.equal(researchDecisionState(record, now).status, 'Record provenance incomplete');
  }
  for (const patch of [{source_event: null}, {attestation: null}, {reason: ''}, {reviewed_scope: ''}, {reviewed_source_revision: ''}]) {
    const record = proposal(); record.responses.push(response(record, patch));
    assert.equal(researchDecisionState(record, now).status, 'Response provenance incomplete');
    assert.match(render(record), /Unverified response — not owner permission/);
    assert.doesNotMatch(render(record), /<b>Recorded owner response<\/b>/);
  }
  const record = proposal(); record.responses = [null];
  assert.equal(researchDecisionState(record, now).status, 'Response provenance incomplete');
  assert.match(render(record), /Unverified response — not owner permission/);
  record.responses = null;
  assert.match(render(record), /Response history unavailable/);
  assert.doesNotMatch(render(record), /No owner response is recorded/);
});

test('agent reviews and shared-account claims are not treated as owner responses', () => {
  for (const event of [{kind: 'agent_review', actor: 'owner'}, {kind: 'github_login', actor: 'owner'},
    {kind: 'direct_owner_message', actor: 'Claude'}, {kind: 'direct_owner_message', actor: 'Codex'}]) {
    const record = proposal(), reply = response(record);
    Object.assign(reply.source_event, event); record.responses.push(reply);
    assert.equal(researchDecisionState(record, now).status, 'Response provenance incomplete');
    assert.match(render(record), /Unverified response — not owner permission/);
  }
});

test('backend verification is required for every claimed outcome and every history label', () => {
  for (const projection of [undefined, null, {}, {owner_event_verification: false},
    {owner_event_verification: 'unverified'}, {owner_event_verification: true}]) {
    const record = proposal(); record.projection = projection;
    for (const outcome of ['approve', 'reject', 'defer']) {
      record.responses.push(response(record, {id: `synthetic-${outcome}`, response: outcome}));
      assert.equal(researchDecisionState(record, now).status, 'Response unverified');
      const before = structuredClone(record), html = render(record);
      assert.equal((html.match(/Unverified response — not owner permission/g) || []).length, record.responses.length);
      assert.doesNotMatch(html, /Recorded owner response|Owner response recorded|Prior response — revalidation needed/);
      assert.deepEqual(record, before, 'verification does not rewrite source history');
    }
  }
});

test('checkout-local proposal source is visible and distinct from replay or account evidence', () => {
  const record = proposal(); record.projection = {source: 'checkout_canonical', owner_event_verification: 'unverified'};
  assert.match(render(record), /Repository proposal from this service checkout; not account or production replay evidence/);
  assert.equal(researchDecisionState(record, now).status, 'Owner response absent');
});

test('whitespace-only required text is unavailable, including matching empty scopes', () => {
  for (const blank of [' ', '\t\r\n', '\u00a0']) {
    for (const field of ['id', 'requested_scope']) {
      const record = proposal(); record[field] = blank; record.responses.push(response(record));
      assert.equal(researchDecisionState(record, now).status, 'Record provenance incomplete', field);
    }
    for (const change of [reply => { reply.id = blank; }, reply => { reply.reason = blank; },
      reply => { reply.reviewed_scope = blank; }, reply => { reply.source_event.event_id = blank; },
      reply => { reply.attestation.reviewer = blank; }]) {
      const record = proposal(), reply = response(record); change(reply); record.responses.push(reply);
      assert.equal(researchDecisionState(record, now).status, 'Response provenance incomplete');
      assert.match(render(record), /Unverified response — not owner permission/);
      assert.doesNotMatch(render(record), /<b>Recorded owner response<\/b>/);
    }
    const record = proposal(); record.action = blank; record.downside = blank;
    assert.match(render(record), /Owner decision · <span class="muted">Unavailable<\/span>/);
    assert.match(render(record), /Downside<\/dt><dd><span class="muted">Unavailable<\/span>/);
  }
});

test('presence validation does not trim or normalize exact scope equality', () => {
  const record = proposal(); record.responses.push(response(record));
  record.requested_scope = ` ${record.requested_scope}`;
  assert.equal(researchDecisionState(record, now).status, 'Revised — revalidation needed');
  record.responses[0].reviewed_scope = record.requested_scope;
  assert.equal(researchDecisionState(record, now).status, 'Owner response recorded');
  record.requested_scope += '\n';
  assert.equal(researchDecisionState(record, now).status, 'Revised — revalidation needed');
});

test('source revisions require exactly forty lowercase hex characters, including at the final newline', () => {
  const hash = canonical.source_revision;
  for (const malformed of [hash + '\n', hash + '\r\n', hash + '\u2028', hash.slice(1), hash + '0', hash.toUpperCase()]) {
    const record = proposal(); record.source_revision = malformed; record.responses.push(response(record));
    assert.equal(researchDecisionState(record, now).status, 'Record provenance incomplete');
    record.source_revision = hash;
    assert.equal(researchDecisionState(record, now).status, 'Response provenance incomplete');
    assert.doesNotMatch(render(record), /<b>Recorded owner response<\/b>/);
  }
});

test('untrusted prose is escaped and unsafe or unpinned source links are unavailable', () => {
  const record = proposal(); record.action = '<img src=x onerror=alert(1)>';
  record.opposing = [{text: '<script>bad</script>', source_url: 'javascript:alert(1)'}];
  record.responses.push(response(record, {reason: '<svg onload=alert(1)>'}));
  for (const bad of ['https://evil.test/record', 'https://user:pass@github.com/example-owner/polymarket-research-desk/issues/368',
    'https://github.com/example-owner/polymarket-research-desk/blob/main/docs/PROGRAM.md', `${source}?token=secret`]) {
    record.source_url = bad;
    const html = render(record);
    assert.equal(researchDecisionState(record, now).status, 'Record provenance incomplete');
    assert.doesNotMatch(html, /<(?:img|script|svg)\b|href="javascript:|href="https:\/\/evil|token=secret|user:pass/);
    assert.match(html, /&lt;img src=x/);
    assert.match(html, /&lt;script&gt;bad/);
    assert.match(html, /Source unavailable/);
  }
});

test('unknown schema, invalid dates and wrong Research ownership fail closed', () => {
  const record = proposal(); record.schema_version = 2;
  assert.match(render(record), /schema unsupported/);
  record.schema_version = 1; record.expires_at = '2026-02-30T00:00:00Z';
  assert.equal(researchDecisionState(record, now).status, 'Record provenance incomplete');
  record.research_id = 'etf-sma-trend';
  assert.match(page([record]), /different Research record; projection unavailable/);
  assert.doesNotMatch(page([record]), /Review the redacted shortfall feasibility packet/);
});
