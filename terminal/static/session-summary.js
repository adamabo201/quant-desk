// Session lead: deterministic market facts and accepted analyst opinion retain separate provenance.
import {finite} from './v2-model.js';
const text = value => typeof value === 'string' ? value : '';
const list = value => Array.isArray(value) ? value : [];
const records = value => list(value).filter(item => item && typeof item === 'object' && !Array.isArray(item));
export function marketSourceStatus(source) {
  const retrieval = source?.error ? 'error' : text(source?.status) || (source?.ok === true ? 'ok' : source?.ok === false ? 'unavailable' : 'unknown');
  return `Retrieval: ${retrieval} · observation freshness: ${text(source?.freshness) || text(source?.freshness?.status) || 'not judged'}`;
}
// Use the served basis and field status together (lab.desk.regime.move_shown); never infer freshness from the clock.
export function marketMoveState(row) {
  const basis = text(row?.today_basis), metricStatus = text(row?.today_metric?.status);
  const basisLabel = ({intraday: 'intraday', session: 'last session', extended: 'outside regular hours', stale: 'stale'});
  const label = Object.hasOwn(basisLabel, basis) ? basisLabel[basis] : 'basis unavailable';
  const valid = basis !== 'stale' && metricStatus === 'ok' && finite(row?.today_pct);
  const state = basis === 'stale' ? 'stale' : !finite(row?.today_pct) ? 'move unavailable' : metricStatus || 'unverified';
  return {valid, label: valid || state === label ? label : `${label} · ${state}`,
    legacy: basis !== 'stale' && !row?.today_metric && finite(row?.today_pct)};
}

// A trading day as the page writes dates ("11 Nov"), never the raw ISO the feed serves; anything else passes through.
export const sessionDay = day => /^\d{4}-\d{2}-\d{2}$/.test(String(day || '')) ? new Date(`${day}T12:00:00Z`).toLocaleDateString('en-GB', {day: 'numeric', month: 'short', timeZone: 'UTC'}) : text(day);
// A snapshot timestamp establishes when a bar was read, not when its close traded. Keep mixed inputs separate.
export function marketObservationText(metric, formatTime = value => text(value) || 'time unavailable') {
  const observation = m => {
    if (m.observed_at_basis === 'snapshot') return [m.observed_session ? `${sessionDay(m.observed_session)} session` : 'session unavailable',
      m.observed_at ? `snapshot taken ${formatTime(m.observed_at)}` : 'snapshot time unavailable'].join(' · ');
    return m.observed_oldest && m.observed_newest && m.observed_oldest !== m.observed_newest
      ? `input range ${formatTime(m.observed_oldest)} → ${formatTime(m.observed_newest)}`
      : m.observed_at ? `observed ${formatTime(m.observed_at)}` : m.observed_session ? `${sessionDay(m.observed_session)} session` : 'observation unavailable';
  };
  const inputs = records(metric?.inputs);
  return inputs.some(input => input.observed_at_basis === 'snapshot')
    ? inputs.map(input => `${text(input.id) || 'Input'}: ${observation(input)}`).join('; ')
    : observation(metric || {});
}

// A daily observation date and the prior supplied record are not live quote times.
export function treasuryObservation(rates) {
  const date = value => typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value)
    && Number.isFinite(Date.parse(value)) && new Date(value).toISOString().slice(0, 10) === value ? value : null;
  const observed = date(rates?.observed_date) || date(rates?.as_of), previous = date(rates?.comparison_date) || date(rates?.previous?.as_of);
  const error = text(rates?.retrieval_error) || text(rates?.error) || (rates?.retrieval_error || rates?.error ? 'details unavailable' : '');
  return {
    status: `${rates?.retrieval_error ? 'retrieval error · ' : rates?.error ? 'source error · ' : ''}${text(rates?.status) || 'status unavailable'}`,
    error, reason:text(rates?.status_reason), publication:text(rates?.publication), retrievedAt:text(rates?.retrieved_at),
    observed: observed ? `Observed ${observed}` : 'Observation date unavailable',
    comparison: previous ? `vs ${previous} record` : 'Comparison date unavailable',
  };
}
