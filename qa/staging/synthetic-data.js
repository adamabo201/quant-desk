// Hand-authored synthetic values only; no production account or snapshot data.
export const AT = '2026-09-27T12:00:00Z';
export const REF = 'o-synthetic-qa';
export const TRACE = 'dt-synthetic-qa';
export function fixture(state = 'normal') {
  const desk = {at: AT, source: 'synthetic-qa', fixture: true, _fixture_detail: {}, accounts: {
    alpaca_orders: [{ref: REF, symbol: 'SPY', side: 'buy', status: 'partially_filled'}],
  }, venues: [], plan: {at: AT, value: {status: 'preview', computed_at: AT, executed: false,
    session_at: '2026-09-28T13:20:00Z', orders: [{symbol: 'SPY', side: 'buy', qty: '3', why: 'Synthetic equity target rebalance', sleeves: [{name: 'etf-sma-trend'}]}],
    sleeves: {'etf-tsmom-ls': {shorts_skipped: {QQQ: 'Synthetic borrow unavailable'}}},
    crypto: {session_at: '2026-09-28T00:10:00Z', orders: [{symbol: 'BTC/USD', side: 'sell', notional: 120, why: 'Synthetic crypto target reduction', sleeves: [{name: 'crypto-trend'}]}],
      sleeves: {'crypto-trend-basket': {skipped: 'stale_data', symbols: ['ETH/USD']}}},
  }}};
  if (state === 'failed') desk.plan.error = 'Synthetic preview timeout';
  if (state === 'missing') delete desk.plan;
  if (state === 'past') desk.plan.value.session_at = '2026-09-26T13:20:00Z';
  return desk;
}
export const fills = [{id: 'synthetic-fill', order_id: 'synthetic-order', at: AT, venue: 'alpaca', symbol: 'SPY', side: 'buy', qty: 1, price: 500, fee: 0, alpha: 'etf-sma-trend', mainnet_mid: 499.9, slip_bps: 2, fixture: true}];
export function evidence(kind, id) {
  const known = (kind === 'order' && id === REF) || (kind === 'decision' && id === TRACE);
  return {kind, id, status: known ? 'ok' : 'missing', claim: known ? 'Synthetic recorded evidence' : 'Synthetic record missing',
    facts: known ? [{label: 'Source', value: 'Synthetic QA fixture'}] : [], records: [],
    related: kind === 'order' && known ? [{kind: 'decision', id: TRACE, label: 'Synthetic decision'}] : []};
}
