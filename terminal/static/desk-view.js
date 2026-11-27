// Desk: markup as pure functions of the computed model (desk-model.js), so node tests can check it. The page answers
// "How is the book, and does anything need me?" (docs/product/ui-spec.md "Tidy rules"). The panels that left it stay here as
// functions and render on their new homes: researchHomes and systemHomes.
import * as M from './v2-model.js';
import * as D from './desk-model.js';
import {nev, nevLead, muted, segmented, spark, equityPanel, exposurePanel, provenanceHtml, fold, panel, answerBlock, statStrip, delta, button} from './v2-views.js';
import {requestLink} from './request.js';
import {assetIdentity, assetMark} from './asset-identities.js';
import {agreementHtml} from './agreement.js';
import {deskLens} from './ai-lens.js';
import {analystView, analystViewHtml} from './analyst-view.js';
import {plain} from './terms.js';

const {esc, finite} = M;
const vcls = id => M.VENUES[id] ? `v-${id}` : 'v-other';
const vcode = id => id ? `<i class="vc ${vcls(id)}" title="${esc(M.venueName(id))}">${esc(M.code(id))}</i>` : '<i class="vc v-other tl-sys" title="The bot itself">BOT</i>';
const tone = (v, text) => `<span class="${M.tone(v)}">${text}</span>`;
const dash = '<span class="muted">—</span>';

export const QUESTION = 'How is the book, and does anything need me?';

// ---------------------------------------------------------------- briefing
const stamp = (at, basis = 'as of') => `<small class="desk-stamp"${at ? ` title="${esc(at)}"` : ''}>${esc(basis)} ${at && Number.isFinite(Date.parse(at)) ? `${esc(M.whenIL(at))} IL` : 'time unknown'}</small>`;

// The fold's key figures on the v3 statStrip (#2025): the four account figures, then closest kill, next orders and book
// risk. Every figure keeps its served field; the long detail is the cell's basis, the read time its as-of.
export function accountFigures(k, between = '') {
  if (!k) return between;
  const atIL = t => t && Number.isFinite(Date.parse(t)) ? `${M.whenIL(t)} IL` : 'time unknown';
  const cell = (key,label,value,basis,when,src,note='',more={}) => ({key,label,value,basis,asof:atIL(when),src,title:note,...more});
  const risk=k.risk,r=risk?.risk,dp=k.dayParts,next=k.next;
  const invested=investedParts(k.invested);
  const reading=risk?.reading || D.killReading(r);
  const riskText=risk ? D.killText(reading,r) : 'Unknown';
  const rule=finite(reading.rule) ? `${M.pct(reading.rule,0)} of loss limit (${finite(r?.drawdown) ? M.pct(r.drawdown,1)+' drawdown' : 'drawdown unknown'})` : 'usage unknown';
  const live=r?.live, liveUsed=finite(live?.used_est) && live.used_est >= 0 ? live.used_est : null;
  const liveDrawdown=finite(live?.drawdown_est) && live.drawdown_est <= 0 ? live.drawdown_est : null;
  const liveDetail=liveUsed != null || liveDrawdown != null ? `est. ${liveUsed != null ? M.pct(liveUsed,0)+' of loss limit used' : 'loss-limit use unknown'} (${liveDrawdown != null ? M.pct(liveDrawdown,1)+' drawdown' : 'drawdown unknown'}) at ${live.at && Number.isFinite(Date.parse(live.at)) ? D.whenAt(live.at)+' IL' : 'time unknown'}` : 'current estimate unavailable';
  const riskDetail=risk ? `${M.shortName(risk.id) || risk.name} · rule ${rule} at ${r.as_of && Number.isFinite(Date.parse(r.as_of)) ? D.whenAt(r.as_of)+' IL' : 'time unknown'} · ${liveDetail} · next check ${risk.nextCheck ? M.hmIL(risk.nextCheck)+' IL' : 'unknown'}${finite(risk.headroomVar) ? ` · ${(risk.margin*100).toFixed(1)} pp ≈ ${risk.headroomVar.toFixed(1)}× strategy 1-day VaR95 ${M.kUsd(Math.round(risk.var95))}` : ''}` : 'No usable drawdown / loss-limit pair';
  const dayDetail=(dp ? dp.text : `Open marks ${M.sUsd(k.openDay)} · cutoffs may differ; bridge unavailable`)+ (k.afterHoursUnknown ? ' · marks include after-hours prints' : '');
  const noOrders=(k.noOrderSessions || []).map(n => `${n.et ? 'US '+M.hmET(n.at) : 'Crypto '+D.whenFull(n.at)}: no orders`).join(' · ');
  const nextText=n => `${n.restored ? 'Restored · ' : ''}${n.detail}${n.provisional ? ' · provisional' : ''}`;
  const following=(k.following || []).slice(0,1).map(n => `then ${D.whenAt(n.at)} IL ${n.single || n.detail}${n.provisional ? ' · provisional' : ''}${n.restored ? ' · restored' : ''}`).join('');
  const nextDetail=next ? nextText(next) : k.cryptoPending ? 'Crypto plan pending a fresh preview' : k.planUsable ? `${k.restored ? 'Restored preview · ' : ''}No session orders` : 'Order timing unavailable';
  const cash=k.cashParts;
  // A sleeve that is out of more than three names shows a count; the names sit in the hover (#850).
  const outNames=s => !s.symbols?.length ? '' : s.symbols.length > 3 ? ` <span title="${esc(s.symbols.join(', '))}">(${s.symbols.length} names)</span>` : ` (${esc(s.symbols.join(', '))})`;
  const cashDetail=cash ? [...(cash.sleeves_out || []).map(s => `${esc(M.shortName(s.sleeve))} out${outNames(s)} ${M.kUsd(s.usd)}`),...(finite(cash.treasury_usd) && cash.treasury_usd > 0 ? [`treasury BIL −${M.kUsd(cash.treasury_usd)}`] : []),`caps ${M.kUsd(cash.caps_usd)}`,...(finite(cash.ai_cash_usd) ? [`AI cash ${M.kUsd(cash.ai_cash_usd)}`] : []),...(finite(cash.unbudgeted_usd) ? [`other accounts' share ${M.kUsd(cash.unbudgeted_usd)}`] : []),`short proceeds ${M.kUsd(cash.short_proceeds)}`,`other ${M.kUsd(cash.residual)}`].join(' · ') : esc(`${finite(k.capCashShare) ? M.pct(k.capCashShare,0)+' planned under caps · ' : ''}cash breakdown unavailable`);
  const book=k.bookRisk, bookSource=D.bookRiskProvenance(book), validBook=bookSource.displayable, crypto=validBook ? book.classes?.find(c => c.asset_class === 'Crypto' || c.asset_class === 'crypto') : null;
  const riskSummary=validBook ? `1-day VaR ${M.kUsd(finite(book.book?.var95_1d_usd) ? Math.round(book.book.var95_1d_usd) : null)}${bookSource.current ? '' : ` · ${bookSource.status}`}` : 'Unavailable';
  const bookDetail=validBook ? `top-5 ${M.pct(book.book?.top5_pct_equity,0)} · crypto ${M.pct(crypto?.share,0)} of risk · ${book.coverage?.with_bars ?? '?'} / ${book.coverage?.positions ?? '?'} covered · ${bookSource.status} · last successful read ${bookSource.at ? D.whenAt(bookSource.at)+' IL' : 'time unknown'}${bookSource.status === 'restored' ? ' · saved data; ATR excluded from current ranking' : bookSource.status === 'unknown' ? ' · provenance unknown; ATR excluded from current ranking' : ''}` : bookSource.status === 'failed' ? `Risk job failed · last successful read ${bookSource.at ? D.whenAt(bookSource.at)+' IL' : 'unknown'}${book.error ? ' · '+D.cleanError(book.error) : ''}` : 'Paper book risk not served';
  const horizon=validBook ? book.horizons?.to_us_open : null;
  const overnightDetail=validBook ? `crypto ${M.pct(crypto?.share,0)} of risk · crypto to US open ${finite(horizon?.crypto_var95_usd) ? M.kUsd(Math.round(horizon.crypto_var95_usd)) : 'unknown'} · after plan ${finite(horizon?.crypto_var95_post_plan_usd) ? M.kUsd(Math.round(horizon.crypto_var95_post_plan_usd)) : 'unknown'}${finite(book.post_plan?.var95_1d_usd) ? ` · whole book after plan ${M.kUsd(Math.round(book.post_plan.var95_1d_usd))}` : ''} · ${bookSource.status} ${bookSource.at ? M.hmIL(bookSource.at)+' IL' : 'time unknown'}` : bookDetail;
  const replay=validBook ? D.worstReplay(book.replays) : null;
  const riskCell=cell('risk','Risk · paper',riskSummary,[k.overnight ? overnightDetail : bookDetail,replay?.text].filter(Boolean).join(' · '),bookSource.at,'risk estimate',[book?.method || book?.error,replay?.title].filter(Boolean).join('\n'));
  const primary=[cell('equity','Account equity',M.usd(k.equity),'',k.accountAt,'account read'),
    cell('cash','Cash',M.usd(k.cash),finite(k.cash) ? '' : 'Not in this account read',k.accountAt,'account read'),
    cell('invested','Invested',invested?.value ?? null,invested ? [invested.basis,invested.bills,invested.gross].filter(Boolean).join(' · ') : '',k.invested?.asOf || k.accountAt,k.invested?.source || 'account read',investedTitle(k.invested),{why:k.invested?.why || 'invested is not served'}),
    cell('day','Account day P&L',M.sUsd(k.accountDay),'Includes closed positions',k.accountAt,'account read',dp ? [dp.basis,dp.crypto_basis,dp.unattributed_note,dp.fees_note].filter(Boolean).join(' · ') : 'Account daily change; position open P&L is separate',{tone:M.tone(k.accountDay)})];
  const secondary=[cell('kill','Closest loss limit',riskText,`${riskDetail} · ${k.riskKnown}/${k.riskTotal} rules read`,reading.at,'risk',r?.live?.basis || ''),
    cell('next','Next orders',next ? `<a href="#desk" data-cite="${esc(next.id)}">${esc(D.actionTime(next))}</a>` : k.cryptoPending ? 'Pending' : k.planUsable ? 'No orders' : 'Unknown',[nextDetail,following,next && k.cryptoPending ? 'Crypto plan pending' : '',noOrders].filter(Boolean).join(' · '),k.planAt,k.restored ? 'restored preview' : 'preview',[D.restoredPlanNote(k),next?.quantities,...(k.following || []).map(n=>n.quantities)].filter(Boolean).join(' · ')),
    riskCell];
  const scenarios=validBook ? `<details class="desk-risk-scenarios" data-session-disclosure="desk-risk-scenarios"><summary>Risk inputs &amp; scenarios · linear estimates</summary><ul>${(book.scenarios || []).map(x=>`<li>${esc(x.name)}: ${M.sUsd(x.pnl_usd)}${Array.isArray(x.by_class) ? ' · '+x.by_class.map(c=>`${esc(c.asset_class)} ${M.sUsd(c.pnl_usd)}`).join(' · ') : ''}</li>`).join('')}</ul><p>${esc(bookDetail)}</p></details>` : '';
  const accountState=k.accountStatus === 'current' ? '' : ` · ${k.accountStatus || 'unavailable'} read; figures unknown`;
  return `<p class="desk-account-label">Alpaca · strategy paper account${esc(accountState)}</p> ${stamp(k.accountAt,'account read')} ${statStrip(primary,{label:'Alpaca paper portfolio summary'})}${between}<details class="desk-more-kpis" data-session-disclosure="desk-more-kpis" open><summary>Risk, next orders &amp; account details</summary>${statStrip(secondary,{label:'Risk and next orders'})}<details class="desk-cash-day" data-session-disclosure="desk-cash-day"><summary>Cash &amp; day P&amp;L breakdown</summary><p class="desk-detail">Cash: ${cashDetail}</p><p class="desk-detail" title="${esc(`positions read: ${k.openDayFromPulse ? 'pulse source read unknown' : k.openDayAt || 'unknown'}${k.openDayMixed ? '; mixed account / pulse values' : ''}`)}">Day P&amp;L: ${esc(dayDetail)}</p>${k.sessionDay ? `<p class="desk-detail">US session close + crypto day: ${M.sUsd(k.day)}; account day above includes ETF after-hours prints.</p>` : ''}</details>${scenarios}</details>`;
}
export function briefingPanel(br, {at = null, mood = ''} = {}) {
  // A citation is a row on this page (scrolls and flashes), or another page's link (regime → Markets, kill → Alpha).
  const href = c => c.id === 'regime-link' ? '#markets' : c.id.startsWith('#') ? c.id : null;
  const cite = n => { const c = br.cites.find(x => x.n === n); return c ? `<a class="cite" href="${esc(href(c) || '#desk')}"${href(c) ? '' : ` data-cite="${esc(c.id)}"`} title="${esc(c.label)}">${n}</a>` : ''; };
  // One line per topic, its label in the margin; sentences on the same topic share a line.
  const topics = [];
  for (const s of br.sentences.filter(s => !['Next', 'Attention'].includes(s.k) || (s.k === 'Next' && s.warn))) { const t = topics.find(x => x.k === s.k); if (t) t.s.push(s); else topics.push({k: s.k, s: [s]}); }
  const sent = s => `<span class="bf-s${s.warn ? ' warn-s' : ''}">${esc(s.parts.join(''))}.${s.cites.length ? `<span class="cites">${[...new Set(s.cites)].map(n => cite(n)).join('')}</span>` : ''}</span>`;
  const text = topics.map(t => `<p class="bf-l"><b class="bf-k">${esc(t.k)}</b> <span class="bf-t">${t.s.map(sent).join(' ')}</span></p>`).join('');
  const watch=br.watch?.length ? `<details class="desk-watch" data-session-disclosure="desk-watch"><summary>Watch next (AI) · ${br.watch.length}</summary>${provenanceHtml({routine: 'Desk analyst routine', model: br.watchModel, at: br.watchAt, prompt: br.watchPrompt})}<ul>${br.watch.map(w => `<li><time>${esc(w.when && Number.isFinite(Date.parse(w.when)) ? D.whenAt(w.when)+' IL' : w.when || 'time unknown')}</time> <b>${esc(w.what)}</b>${w.why ? ` · ${esc(w.why)}` : ''}</li>`).join('')}</ul></details>` : '';
  // Healthy sources say nothing here (System owns the all-clear); a warm-up, a stale job or an unknown status says so.
  const healthText = [br.warming, br.health === 'No failed or stale jobs' ? null : br.health].filter(Boolean).join(' · ');
  const health = healthText ? `<p class="${br.warming ? 'desk-warming' : `desk-source-health${br.healthWarn ? ' warn' : ''}`}"><a href="#system">Source health</a> · ${esc(healthText)}</p>` : '';
  // The answer and the market mood sit right under the four headline figures (#788), above the secondary details; a
  // missing answer is a muted gap after them.
  const answer = br.answer ? `<p class="desk-answer${br.answer === D.NO_ANSWER ? ' na' : ''}">${esc(br.answer)}</p>` : '';
  const [lead, tail] = br.answer === D.NO_ANSWER ? [mood, answer] : [answer + mood, ''];
  return `<section class="v-panel d-brief" id="briefing"><header class="v-bar"><h2>Briefing</h2><span class="v-tag">recorded account context${at ? ` · payload ${esc(M.hmIL(at))} IL` : ''}</span></header>
    <div class="v-body"><p class="briefing-justification cap" title="Justification for retaining this panel">Risk inputs, cash and day P&amp;L detail and the AI watch list. Exceptions that need you are on the Desk.</p>${accountFigures(br.kpis, lead)}${tail}<div class="bf">${text}</div>${health}${br.pagingOff ? '<span class="desk-paging-chip">Paging off · owner decision</span>' : ''}<p class="desk-market-link"><a href="#markets">Market context &amp; analyst read</a></p>${watch}</div></section>`;
}

// ---------------------------------------------------------------- AI analyst (labelled, never blended into the facts)
// The analyst's AI exit calls the bot did not act on, and the ones the inbox rejected (#80).
const exitsLine = x => {
  if (!x) return '';
  const parts = [x.ignored != null && `${x.ignored} ignored`, x.rejected != null && `${x.rejected} rejected`].filter(Boolean).join(' · ');
  const recent = (x.recent || []).slice(-3).map(r => `${r.symbol}: ${r.why || ''}`).join('\n');
  return `<p class="ai-counts${x.ignored || x.rejected ? ' warn' : ''}" title="${esc(`Exit reviews on AI ideas that closed nothing (ignored) or that the inbox refused (rejected)${recent ? `\n${recent}` : ''}`)}">AI exit calls: ${esc(parts)}</p>`;
};
// The AI analyst's decisions (owner, 2026-10-23: "show us on the UI what he is deciding for us"): what its latest run
// decided, the ideas it took and the ones it passed on with the reason, its calls on held positions, what it learned
// from its own record, and where the methods agree (`agreement`, lab/desk/agreement.py). The market commentary itself lives
// on Markets ("Analyst read"); this panel is the decisions only.
const ideaLine = i => `<li><p class="ai-n">${vcode(i.venue === 'kalshi' ? 'kalshi' : 'alpaca')}<b class="sym">${esc(i.name)}</b>${i.side ? `<b class="st st-ai">${esc(String(i.side).toUpperCase())}</b>` : ''}${i.sameDay ? '<small class="ai-tag">same day</small>' : ''}${finite(i.stop) ? `<small class="ai-tag">stop ${esc(String(i.stop))}%${finite(i.target) ? ` · target ${esc(String(i.target))}%` : ''}</small>` : ''}</p><span title="${esc(i.thesis || '')}">${esc(i.reason && i.passed ? i.reason : i.thesis || '')}</span></li>`;
const signedPct = x => `${x > 0 ? '+' : ''}${(+x).toFixed(1)}%`;
export const callLine = c => c ? `<p class="ai-p muted ai-call-record">Watch and exit calls on rule positions, scored 5 sessions on: ${esc(M.plural(c.n, 'scored call'))}${c.n ? `, ${c.lost} then lost, held side mean ${signedPct(c.mean)}` : ''}${finite(c.keepMean) ? ` (after keep calls ${signedPct(c.keepMean)})` : ''}${c.pending ? ` · ${c.pending} pending` : ''} · <b>${esc(c.verdict)}</b> · hypothetical.</p>` : '';
export const passLine = p => `<p class="ai-p muted ai-pass-record">Passed ideas are scored as if taken. ${p ? `Record: ${esc(M.plural(p.n, 'scored pass', 'scored passes'))}${p.n ? `, ${p.lost} would have lost, mean ${signedPct(p.mean)}${p.ci ? ` (${signedPct(p.ci[0])} to ${signedPct(p.ci[1])})` : ''}` : ''}${p.pending ? ` · ${p.pending} pending` : ''} · <b>${esc(p.verdict)}</b> · hypothetical.` : 'Record unavailable.'}</p>`;
export function aiPanel(ai, agreement = null, view = '') {
  if (!ai) return `<section class="v-panel d-ai" id="ai-analyst"><header class="v-bar"><h2>AI analyst</h2><b class="st st-ai">AI</b></header><div class="v-body">${view || muted('No analyst post yet.')}${agreementHtml(agreement)}</div></section>`;
  const ideas = ai.ideas;
  const decided = ideas?.summary || ai.headline || '';
  // Passed ideas fold under their names: the Decision line already says why, and the reasons run long on a phone.
  const passed = (ideas?.passed || []).map(i => ideaLine({...i, passed: true})).join('');
  const rev = ai.reviews;
  const counts = rev ? Object.entries(rev.counts).map(([k, n]) => `${n} ${k}`).join(' · ') : '', fold = reviewExceptions(ai);
  const flaggedNames = verdict => (rev?.flagged || []).filter(f => f.verdict === verdict).map(f => f.name || f.symbol);
  const calls = rev ? ['exit', 'watch'].map(v => flaggedNames(v).length ? `<b>${v === 'exit' ? 'Exit' : 'Watch'}</b> ${esc(flaggedNames(v).join(', '))}` : '').filter(Boolean).join(' · ') : '';
  const learned = ideas?.lesson ? `<h3>What it learned</h3><p class="ai-p">${esc(ideas.lesson)}</p>` : '';
  // The scored records and the next learning step fold under their verdicts: one line says whether passing and calling
  // help; the counts are one tap away (owner, 2026-10-24: as short as possible).
  const nextLine = ideas?.lesson && ideas.next ? `<p class="ai-p muted">Next: ${esc(ideas.next.kind === 'unavailable' ? 'nothing new to learn from' : ideas.next.kind.replace('_', ' '))}${ideas.next.detail ? ` · ${esc(ideas.next.detail)}` : ''}</p>` : '';
  const record = `<details class="ai-sources ai-record" data-session-disclosure="ai-record"><summary>Track record · ${(pv => !ai.calls ? `passes ${esc(pv)}` : ai.calls.verdict === pv ? esc(pv) : `passes ${esc(pv)} · calls ${esc(ai.calls.verdict)}`)(ai.passes?.verdict || 'unavailable')}</summary>${passLine(ai.passes)}${callLine(ai.calls)}${nextLine}</details>`;
  const src = ai.sources.map((s, i) => `<li><span class="n">${i + 1}</span><a href="${esc(s.url)}" target="_blank" rel="noopener noreferrer" title="${esc(s.url)}">${esc(s.title)}</a></li>`).join('');
  return `<section class="v-panel d-ai" id="ai-analyst"><header class="v-bar"><h2>AI analyst · decisions</h2><b class="st st-ai">AI</b><span class="v-tag" title="Written by the desk analyst routine (Claude). Opinion, not data: it never feeds the briefing or the bot's rules.">AI · opinion</span></header>
    <div class="v-body">${view}${view ? '<details class="ai-sources ai-full" data-session-disclosure="ai-full"><summary>Full decision log</summary>' : ''}${provenanceHtml({routine: 'Desk analyst routine', model: ai.model, at: ai.at, prompt: ai.prompt})}${view ? '' : ai.off_schedule ? '<p class="v-empty">Not scheduled (weekend): the analyst posts on weekdays; this is Friday\'s post.</p>' : ai.stale ? '<p class="v-empty">Last post is more than 12 hours old.</p>' : ''}
    <div class="ai-cols"><div class="ai-col">${decided ? `<h3>Decision</h3><p class="ai-h">${esc(decided)}</p>` : ''}
    <h3>Vetoed · ${(ideas?.passed || []).length}</h3>${passed ? `<details class="ai-sources" data-session-disclosure="ai-passed"><summary>${esc((ideas.passed || []).map(i => i.name).join(', '))} · why vetoed (traded at 25% size)</summary><ul class="ai-list ai-passed">${passed}</ul></details>` : '<p class="v-empty">No vetoed idea in the latest post.</p>'}
    ${rev ? `<h3>Position calls</h3>${calls ? `<p class="ai-p">${calls}</p>` : ''}${fold || (counts ? `<p class="ai-counts">Position reviews: ${esc(counts)}</p>${exitsLine(rev.exits)}` : '')}` : ''}${learned}${record}</div>
    <div class="ai-col">${agreementHtml(agreement)}</div></div>
    ${src ? `<details class="ai-sources" data-session-disclosure="ai-sources"><summary>Sources · ${ai.sources.length}</summary><ol class="ai-src">${src}</ol></details>` : ''}${view ? '</details>' : ''}<p class="desk-market-link"><a href="#markets">Market read by the analyst</a></p></div></section>`;
}

// Position reviews are distinct from the market brief. Preserve their verdicts/reasons without repeating it.
export function reviewExceptions(ai) {
  const rev = ai?.reviews;
  if (!rev) return '';
  const flagged = rev.visibleFlagged || rev.flagged || [], folded=rev.folded || [], foldedCount=folded.reduce((n,g)=>n+g.n,0);
  const calls = exitsLine(rev.exits);
  if (!flagged.length && !foldedCount && !rev.exits?.ignored && !rev.exits?.rejected) return '';
  const counts = Object.entries(rev.counts || {}).map(([k, n]) => `${n} ${plain(k)}`).join(' · ');
  return `<details class="desk-reviews" data-session-disclosure="desk-reviews"><summary>AI position reviews · ${rev.counts?.watch || 0} watch${rev.counts?.exit ? ' · '+rev.counts.exit+' exit' : ''}${foldedCount ? ' · '+foldedCount+' rule-only coin reviews' : ''}${rev.planChange ? ' · superseded by plan change' : rev.superseded ? ' · superseded by later fill' : ''}</summary>
    <p class="v-empty">Opinion, not order authority · review snapshot ${rev.at ? `${esc(M.whenIL(rev.at))} IL (${esc(M.ago(rev.at))})` : 'time unavailable'}</p>
    ${rev.planChange ? `<p class="warn">Superseded by plan change at ${esc(D.whenAt(rev.planChange.plan_at))} IL: ${esc((rev.planChange.changes || []).join(' · '))}${finite(rev.planChange.regime_now) ? ` · regime ${esc(M.regimeScore(rev.planChange.regime_now))}` : ''}.</p>` : ''}${rev.fillAt ? `<p class="warn">Superseded: a later fill was observed (${esc(rev.fillTimeBasis)} ${esc(M.whenIL(rev.fillAt))} IL).${rev.contradictions?.length ? ` ${esc(rev.contradictions.join(' · '))}.` : ''}</p>` : ''}${rev.summary ? `<p>${esc(plain(rev.summary))}</p>` : ''}${counts ? `<p>${esc(counts)}</p>` : ''}${calls}
    ${foldedCount ? `<details data-session-disclosure="desk-rule-reviews"><summary>${M.plural(foldedCount, 'rule-only coin review')}</summary><ul>${folded.map(g=>`<li>${g.n} ${esc(plain(g.verdict))} (${esc(g.symbols.join(', '))}): ${esc(plain(g.why))}</li>`).join('')}</ul></details>` : ''}<ul class="ai-list">${flagged.map(f => `<li><p class="ai-n">${vcode(D.reviewVenue(f))}<b class="sym" title="${esc(f.symbol)}">${esc(f.name || f.symbol)}</b><b class="st st-${f.verdict === 'exit' ? 'warn' : 'ai'}">${esc(plain(f.verdict))}</b></p><span>${esc(plain(f.why || 'Reason unavailable'))}</span></li>`).join('')}</ul></details>`;
}

// ---------------------------------------------------------------- the blotter
const COLS = [
  {k: 'name', h: 'Position', p: 1, cls: 'c-name', essential: true},  // ticker and name; never squeezed (desk.css)
  {k: 'side', h: 'Side', p: 1, cls: 'c-side', essential: true},
  {k: 'qty', h: 'Qty', p: 1, cls: 'c-qty', n: 1, essential: true},
  {k: 'entry', h: 'Avg entry', p: 1, cls: 'c-entry', n: 1, essential: true},
  {k: 'mark', h: 'Price', p: 1, cls: 'c-mark', n: 1, essential: true, title: 'Latest price served by the account, not a live quote; read and stale labels apply'},
  {k: 'value', h: 'Value', p: 1, n: 1, cls: 'c-val', essential: true},
  {k: 'pnl', h: 'Open P&L', p: 1, n: 1, cls: 'c-pnl', essential: true, title: 'Unrealized profit or loss on this open position at the account mark; separate from account daily change'},
  {k: 'strategy', h: 'Strategy', p: 2, cls: 'c-strat'},
  {k: 'sleeve', h: 'Strategy plan', p: 2, cls: 'c-sleeve', title: 'What each owning strategy plans for this holding'},
  {k: 'pct', h: '% eq', p: 3, n: 1, cls: 'c-pct', title: "Share of that venue's account equity, from the same account value as the Value column"},
  {k: 'day', h: 'Open day P&L', p: 3, n: 1, cls: 'c-day', title: 'Day marks of positions still open; ETFs use session closes outside regular hours. Equity and crypto day cutoffs may differ.'},
  {k: 'stop', h: 'Stop · Δ', p: 1, n: 1, cls: 'c-stop'},
  {k: 'target', h: 'Target', p: 3, cls: 'c-target', n: 1, title: 'Price target (AI ideas); the trend strategies exit on their rules, not at a price'},
  {k: 'age', h: 'Age', p: 3, cls: 'c-age', n: 1},
  {k: 'next', h: 'Next', p: 1, cls: 'c-next', title: 'What the bot will do with it, and when (Israel time)'},
];
// The simple view (owner, 2026-10-14): what is held, how many, at what price, the profit, which strategy owns it and how
// it exits. Everything else stays one tap away: the row's chart drawer, or "All details" for the full table above.
const SIMPLE_COLS = [
  {k: 'name', h: 'Ticker', p: 1, cls: 'c-name'},
  {k: 'side', h: 'Side', p: 1, cls: 'c-side'},  // the sortable header "SIDE" plus its arrow needs 72px
  {k: 'qty', h: 'Shares', p: 1, n: 1, cls: 'c-qty', title: 'Shares, coins or contracts held'},
  {k: 'mark', h: 'Price', p: 1, n: 1, cls: 'c-mark', title: 'Latest price from the account, not a live quote'},
  {k: 'pnl', h: 'Profit', p: 1, n: 1, cls: 'c-pnl', title: 'Open profit or loss on this position, and its percent of the cost'},
  {k: 'strategy', h: 'Strategy', p: 1, cls: 'c-strat'},
  {k: 'exit', h: 'Exit plan', p: 1, cls: 'c-exit', title: 'How this position exits: its stop, rule or the next planned order'},
];
// Prices: Kalshi in ¢; a sub-cent coin keeps three significant figures ("0.00000372"), never a clipped cell.
const px = (r, v) => r.venue === 'kalshi' ? M.cents(v, v != null && v < 0.1 ? 1 : 0) : finite(v) && Math.abs(v) < 0.01 && v !== 0 ? String(+v.toPrecision(3)) : M.price(v);
const chartable = r => r.venue === 'alpaca' || r.venue === 'kalshi';
// A position's Request link (audit improvement 7): the row's own figures go into a pre-filled GitHub issue.
export const positionAsk = (r, desk) => requestLink({page: 'Desk', row: `${r.name} (${M.venueName(r.venue)} ${r.symbol})`, at: desk?.at, release: desk?.source,
  values: [['strategy', r.strategy], ['side', r.side], ['qty', M.qty(r.qty)], ['entry', px(r, r.avg)], ['account price', px(r, D.portfolioPrice(r))], ['value', M.usd(D.portfolioValue(r))],
    ['open P&L', M.sUsd(r.pnl)], ['stop', finite(r.stop) ? px(r, r.stop) : '—'], ['next', r.next ? `${r.next.text}${r.next.at ? ` ${D.whenAt(r.next.at)}` : ''}` : '—'], ...(r.demo ? [['label', 'demo, not evidence']] : [])]});
function cell(r, k, desk) {
  switch (k) {
    case 'name': return `<span class="nmb">${assetIdentity(r.symbol)}${r.assetName ? `<span class="nm-stack" title="${esc(r.full)}"><span class="nm nm-tk">${esc(r.name)}</span><small class="nm-full">${esc(r.assetName)}</small></span>` : `<span class="nm" title="${esc(r.full)}">${esc(r.name)}</span>`}${r.stopState ? `<b class="st st-warn" tabindex="0" data-tip="${esc(r.stopReference ? 'Quote mid reference relative to an in-force stop' : 'Broker mark relative to an in-force stop')}">${esc(r.stopState.toUpperCase())}</b>` : ''}${r.demo ? nev(r, 'demo') : ''}${r.flag ? `<b class="st st-warn" tabindex="0" data-tip="${esc(r.flag === 'GAP' ? r.review || '' : 'No strategy owns this position')}">${r.flag}</b>` : ''}${r.part ? '<small class="part" title="This strategy\'s part of a shared position">part</small>' : ''}${positionAsk(r, desk)}<small class="desk-mobile-money" aria-hidden="true" title="Value · open P&amp;L (the same figures as the Value and Open P&amp;L columns)">${esc(M.usd(D.portfolioValue(r)))} · ${tone(r.pnl, esc(M.sUsd(r.pnl)))}</small>${r.quoteStale ? `<small class="desk-mobile-stale warn" title="${esc(D.quoteAge(r))}">stale ${r.quoteAt ? esc(M.age(r.quoteAt)) : 'age unknown'}</small>` : ''}</span>`;
    case 'strategy': return ownerLinks(r);
    case 'side': return `<span class="side ${esc(r.side)}">${esc(String(r.side || '').toUpperCase())}</span>`;
    case 'qty': return `<span title="${esc(String(r.qty ?? ''))}">${M.qty(r.qty)}</span>`;
    case 'entry': return px(r, r.avg);
    case 'mark': return `${px(r, D.portfolioPrice(r))}${r.sessionClose ? `<small class="quote-age" title="${esc(`${r.sessionClose.basis || 'unknown feed'} session close ${r.sessionClose.session || 'date unknown'}: ${px(r,r.sessionClose.price)}; account read time is not trade time`)}">account mark · ${r.markAt ? esc(M.hmIL(r.markAt))+' IL read' : 'read time unknown'}</small>` : ''}<small class="quote-age${r.quoteStale ? ' warn' : ''}" title="${esc([r.quoteAt, r.quoteReason].filter(Boolean).join(' · ') || 'quote age unknown; account read time is separate')}">${r.quoteStale ? esc(D.quoteAge(r)) : ''}</small>`;
    case 'value': return `<span${r.part ? ` class="share" title="${esc(`This strategy's part of ${M.usd(r.whole?.value)}`)}"` : ''}>${M.usd(D.portfolioValue(r))}</span>`;
    case 'pct': return finite(r.pct) ? M.pct(r.pct, r.pct < 0.01 ? 1 : 0) : dash;
    case 'day': return finite(r.day) ? tone(r.day, M.sUsd(r.day)) : `<span class="muted" title="${esc(r.venue === 'kalshi' ? 'Kalshi reports no day P&L' : 'No day figure served for this venue')}">—</span>`;
    case 'pnl': return `<span class="${M.tone(r.pnl)}"${r.demo ? ` title="${esc(M.evidenceTitle(r))}"` : ''}>${M.sUsd(r.pnl)}</span>`;
    case 'stop': {
      const rules = (r.rules || []).map(rule => `<span class="muted-2 stop-rule" title="${esc(rule.sleeve)}">${esc(rule.text)}</span>`).join('');
      if (r.stops?.length) return r.stops.map(s => {
        // Shared or mismatched ownership retains per-stop attribution; a sole owner is in its strategy cell.
        const ownerNamed = r.stops.length === 1 && r.owners?.length === 1 && r.owners[0] === s.sleeve;
        return `<span class="stop-sleeve${!s.blocked && s.distance != null && s.distance <= 0 ? ' warn' : ''}" title="${esc([s.sleeve, s.rule, `protects: ${D.stopSide(s,r) || 'side unknown'}`, `size: ${r.review || 'unknown'}`].filter(Boolean).join(' · '))}">${s.sleeve && !ownerNamed ? `<small class="stop-owner">${esc(M.shortName(s.sleeve))}</small>` : ''}${px(r,s.level)}${s.sleeve === 'ai-ideas' ? ` · AI ${finite(s.stop_pct) ? s.stop_pct+'%' : esc(String(s.rule || '').match(/([\d.]+)%/)?.[0] || 'stop')} ·` : ''} ${esc(D.stopTrigger(s))}${s.sleeve === 'ai-ideas' ? ' <small>checked in US hours only</small>' : ''} <small class="stop-distance">${s.blocked ? 'blocked' : `${D.distanceText(s.distance)}${s.distance != null ? s.distance <= 0 ? ' through' : ' to stop' : ''}`}${r.stopReference ? ' · quote mid' : r.quoteStale ? ' · stale mark' : ''}${finite(s.share_usd) ? ` · ${M.kUsd(s.share_usd)}` : ''}${!r.stopReference && finite(s.rulePrice) ? ` · rule price ${px(r,s.rulePrice)} ${D.distanceText(s.ruleDistance)} ${finite(s.ruleDistance) ? s.ruleDistance <= 0 ? 'through' : 'to stop' : ''}` : ''}</small></span>`;
      }).join('') + rules;
      if (rules) return rules;
      return `<span class="muted" title="${esc(r.ownershipMissing ? M.SNAPSHOT_UNAVAILABLE : 'Stop data unavailable')}">—</span>`;
    }
    case 'target': return finite(r.target) ? px(r, r.target) : dash;
    case 'age': return r.age ? `<span title="${esc(`${M.dayIL(r.age)} ${M.hmIL(r.age)} IL`)}">${esc(M.age(r.age))}</span>` : dash;
    case 'sleeve': return positionSleevePlans(r, desk);
    case 'next': {
      const n = r.next;
      if (!n || !n.side && !n.horizon && !n.pending && r.venue !== 'kalshi') return '';
      const cls = n.side === 'buy' || n.side === 'sell' ? 'nx-act' : 'muted-2';
      const condition = n.condition ? `<details class="nx-condition warn" data-session-disclosure="desk-condition-${esc(r.key)}"><summary>${r.stopped?.provisional ? 'Provisional stop exit' : 'Stop preview'}</summary><p>${esc(n.condition)}</p></details>` : '';
      return `<div class="nx" title="${esc([n.why, D.restoredPlanNote(n), n.at ? `${M.dayIL(n.at)} ${M.hmIL(n.at)} IL · ${r.cls === 'crypto' ? new Date(n.at).toISOString().slice(11,16)+' UTC' : M.hmET(n.at)}` : ''].filter(Boolean).join('\n'))}"><span class="${cls}">${esc(n.text)}${n.provisional && !n.condition ? ' · provisional' : ''}</span>${n.at ? ` <small>${esc(D.whenAt(n.at))}</small>` : ''}${condition}</div>`;
    }
  }
  return '';
}
// Open profit as a percent of what the position cost; null when the cost is unknown.
const costPct = r => finite(r.pnl) && finite(r.qty) && finite(r.avg) && r.qty * r.avg !== 0 ? r.pnl / Math.abs(r.qty * r.avg) : null;
// The exit plan in plain words, at most two lines: the stop (or the strategy's rule), then the next planned order.
export const exitHistory = r => r.next?.past ? `Past preview${r.next.restored ? ' (restored)' : ''}${r.next.at ? ` ${D.whenAt(r.next.at)}` : ''} · outcome unknown` : '';
export function exitPlan(r, desk) {
  const lines = [], s = (r.stops || []).find(x => finite(x.level));
  if (s) lines.push({text: `Stop ${px(r, s.level)}${s.blocked ? ' (blocked)' : finite(s.distance) ? ` · ${D.distanceText(s.distance)} ${s.distance <= 0 ? 'through' : 'away'}` : ''}`, warn: !s.blocked && finite(s.distance) && s.distance <= 0});
  const n = r.next, next = n?.text && (n.side || n.horizon || n.pending || r.venue === 'kalshi');
  // A planned order already says how the rule exits, so the rule line gives way to it.
  if (!s && !(next && !n.past) && r.rules?.length) lines.push({text: r.rules[0].plain || r.rules[0].text});
  // A past preview is history, not the exit plan: it stays in the cell's hover (`exitHistory`), never a line (#2606).
  // "Planned buy 1 · Mon 16:00": the dot keeps the quantity from reading as part of the day.
  if (next && !n.past) lines.push({text: `${n.text[0].toUpperCase()}${n.text.slice(1)}${n.at ? ` · ${D.whenAt(n.at)}` : ''}`, act: n.side === 'buy' || n.side === 'sell'});
  if (finite(r.target)) lines.push({text: `Target ${px(r, r.target)}`});
  return lines.slice(0, 2);
}
function simpleCell(r, k, desk) {
  switch (k) {
    case 'name': return `<span class="nmb"><span class="nm-stack" title="${esc(r.full)}"><span class="nm nm-tk">${esc(r.name)}</span>${r.assetName ? `<small class="nm-full">${esc(r.assetName)}</small>` : ''}</span>${r.stopState ? `<b class="st st-warn">${esc(r.stopState.toUpperCase())}</b>` : ''}${r.demo ? nev(r, 'demo') : ''}${r.flag ? `<b class="st st-warn" title="${esc(r.flag === 'GAP' ? r.review || '' : 'No strategy owns this position')}">${r.flag}</b>` : ''}</span>`;
    case 'mark': return `${px(r, D.portfolioPrice(r))}${r.quoteStale ? `<small class="quote-age warn" title="${esc(D.quoteAge(r))}">stale</small>` : ''}`;
    case 'pnl': { const pct = costPct(r); return `<span class="${M.tone(r.pnl)}">${M.sUsd(r.pnl)}</span>${finite(pct) ? `<small class="${M.tone(pct)}">${M.sPct(pct)}</small>` : ''}`; }
    case 'exit': {
      const lines = exitPlan(r, desk);
      const history = exitHistory(r);
      return lines.length ? `<div class="exit-plan"${history ? ` title="${esc(history)}"` : ''}>${lines.map(l => `<span class="${l.warn ? 'warn' : l.act ? 'nx-act' : ''}">${esc(l.text)}</span>`).join('')}</div>` : dash;
    }
    default: return cell(r, k, desk);
  }
}
const fullCell = (r, k, desk) => cell(r, k, desk);
// The Strategy cell: one link per owner to its Alpha row (`#alpha/<id>`), so a position reaches its strategy and forward
// record in one click. `data-req` keeps the click from also opening the row's chart (v2.js exempts it; see C12 on #122).
// A position no strategy owns stays plain text ("none", "perps overlay", "shared").
export function ownerLinks(r) {
  if (!r.owners?.length) return `<span class="${r.orphan ? 'warn' : 'muted-2'}" title="${esc(r.ownershipMissing ? M.SNAPSHOT_UNAVAILABLE : r.purpose || '')}">${esc(r.strategy)}</span>`;
  // The risk check vetoed this idea and the bot bought it at 25% size by design, to measure the veto (ADR 0029, 0035).
  const veto = r.ideaVetoed ? ` <small class="muted-2" title="The risk check vetoed this idea. The bot buys a vetoed idea at 25% size on purpose, to measure the veto.">vetoed · 25% size</small>` : '';
  return `<span class="muted-2" title="${esc(r.owners.join(', '))}">${r.owners.map(o => `<a href="${esc(M.routeFor('alpha', o))}" data-req title="${esc(`${o}: its record on Research`)}">${esc(M.shortName(o))}</a>`).join(' + ')}${veto}</span>`;
}

export function blotterPanel(b, groups, {sort = {key: 'value', dir: 'desc'}, group = 'venue', desk = null, collapsed = {}, view = 'full'} = {}) {
  const simple = view === 'simple', cell = simple ? simpleCell : fullCell;
  // Consider the whole selected grouping, including collapsed rows, so collapsing a group cannot move columns.
  const rows = groups.flatMap(g => g.rows);
  const cols = simple ? SIMPLE_COLS : COLS.filter(c => c.essential || rows.some(r => {
    const text = cell(r, c.k, desk).replace(/<[^>]*>/g, '').trim();
    return text && text !== '—';
  }));
  const th = c => {
    const on = sort.key === c.k, arrow = on ? (sort.dir === 'asc' ? '▴' : '▾') : '';
    return `<th class="p${c.p}${c.n ? ' n' : ''} ${c.cls || ''}"${c.title ? ` title="${esc(c.title)}"` : ''} aria-sort="${on ? (sort.dir === 'asc' ? 'ascending' : 'descending') : 'none'}"><button type="button" class="sort${on ? ' on' : ''}" data-sort="${c.k}">${esc(c.h)}${arrow ? `<i>${arrow}</i>` : ''}</button></th>`;
  };
  const td = (c, html) => `<td class="p${c.p}${c.n ? ' n' : ''} ${c.cls || ''}${['', '—'].includes(html.replace(/<[^>]*>/g, '').trim()) ? ' is-empty' : ''}" data-label="${esc(c.h)}">${html}</td>`;
  // `data-id` is the position's route id (`#desk/<symbol>`, SYNC-20260926-C12): the router selects and scrolls to it.
  const line = r => `<tr class="row pos${chartable(r) ? '' : ' nochart'}" id="${esc(r.id)}"${chartable(r) ? ` data-pos="${esc(r.key)}" title="Open the chart"` : ` title="${esc(r.demo ? 'No chart for demo perps yet' : '')}"`} data-id="${esc(r.symbol)}" data-position-key="${esc(r.key)}"${r.exception ? ' data-desk-exception="true"' : ''}>${cols.map(c => td(c, cell(r, c.k, desk))).join('')}</tr>`;
  const head = g => {
    const apart = g.venue && !g.inTotal && !g.demo ? '<small class="g-apart" title="Pre-funded testnet; separate account">testnet</small>' : '';
    const multiple = g.rows.length > 1 || collapsed[`${group}:${g.id}`];
    const exposure = g.referenceOnly || g.rows.length === 1 ? '' : `<span>${esc(D.exposureText({...g,...D.portfolioExposure(g.rows,g.size)}))}</span>`;
    const closeRows=g.rows.some(r=>r.sessionClose);
    const rowBasis=closeRows ? '<span class="muted-2" title="Price, value and open P&amp;L use the account mark. ETF open-day P&amp;L uses the regular-session close outside market hours.">ETF day: session close</span>' : '';
    // Only a served strategy sleeve has sleeve money; other groups (No strategy, Ownership unavailable) sum their rows.
    const sleeveMoney=g.money ? `<span>Paper${closeRows ? ' (broker marks)' : ''} ${M.kUsd(g.money.gross_usd)}${finite(g.equity) && g.equity > 0 && finite(g.money.gross_usd) ? ` (${M.pct(g.money.gross_usd/g.equity,0)} of equity)` : ''} · ${esc(D.killText(g.killReading || D.killReading(g.money.risk),g.money.risk,{compact:true}))}</span>` : g.sleeve ? '<span>Paper strategy money unavailable</span>' : '';
    const figure = (v, part, what) => finite(v) ? tone(v,M.sUsd(v)) : part ? `${tone(part.value,M.sUsd(part.value))} <small class="muted" title="${esc(`Sum of the ${part.known} rows with a ${what} figure; ${part.n-part.known} unknown`)}">partial · ${part.known} of ${part.n}</small>` : `<span class="muted" title="${esc(`Group ${what} figures are unavailable`)}">—</span>`;
    const figures = multiple || sleeveMoney ? `<div class="desk-group-figures">${sleeveMoney}${sleeveMoney ? '' : exposure}${rowBasis}${cols.some(c => c.k === 'day') ? `<span>Open day${g.money && closeRows ? ' · broker marks' : ''} ${g.money ? figure(g.money.today_pl,null,'day') : figure(g.day,g.partial?.day,'day')}</span>` : ''}<span>Open P&amp;L${closeRows ? ' · broker marks' : ''} ${g.money ? figure(g.money.open_pl,null,'open P&L') : figure(g.pnl,g.partial?.pnl,'open P&L')}</span></div>` : '';
    // The simple view keeps one group figure: the open profit.
    const simpleFigures = multiple || sleeveMoney ? `<div class="desk-group-figures"><span>Open profit ${g.money ? figure(g.money.open_pl,null,'open P&L') : figure(g.pnl,g.partial?.pnl,'open P&L')}</span></div>` : '';
    const label = `<span class="nmb">${g.venue ? vcode(g.venue) : ''}<span class="nm g-l" title="${esc(g.title || g.label)}">${esc(g.label)}</span><small class="g-n">${g.rows.length}</small>${g.demo ? nevLead({venue: g.venue, label: g.label2}) : ''}${apart}${g.orphan ? '<b class="st st-warn">ORPHAN</b>' : ''}</span>`;
    const referenceAlpha = !g.venue ? g.money || desk?.alphas?.find(a => a.id === g.title) : null;
    const referenceLink = M.hasForwardReference(referenceAlpha) ? `<a class="desk-reference-link" data-req href="${esc(M.routeFor('sleeve',referenceAlpha.id))}" title="Reference context in Research; strategy mark basis unverified">Reference · ${esc(M.forwardReferenceStatus(referenceAlpha).state)}</a>` : '';
    // Full-width group headers use fitSpans' responsive expansion contract, like the folded basket.
    // Account figures remain labelled and separate rather than squeezing into the Position column.
    return `<tr class="gsum exp${g.rows.length > 1 ? '' : ' one'}" id="${esc(g.id)}"><td colspan="${cols.length}"><div class="desk-group-summary"><button type="button" class="desk-group-toggle" data-desk-group="${esc(`${group}:${g.id}`)}" aria-expanded="${!collapsed[`${group}:${g.id}`]}" aria-controls="${esc(`rows-${g.id}`)}" aria-label="${collapsed[`${group}:${g.id}`] ? 'Expand' : 'Collapse'} ${esc(g.label)} positions"><span aria-hidden="true">${collapsed[`${group}:${g.id}`] ? '▸' : '▾'}</span>${label}</button>${referenceLink}${simple ? simpleFigures : figures}</div></td></tr>`;
  };
  const groupBody = g => {
    const basket = g.rows.filter(r => r.basketOnly && !r.exception), primary = g.rows.filter(r => !basket.includes(r));
    const basketKey = `${group}:${g.id}:basket`, folded = collapsed[basketKey] === true;
    const basketId = `rows-${g.id}-basket`;
    const basketRow = basket.length ? `<tr class="exp desk-basket-summary"><td colspan="${cols.length}"><button type="button" class="desk-group-toggle" data-desk-group="${esc(basketKey)}" aria-expanded="${!folded}" aria-controls="${esc(basketId)}"><span aria-hidden="true">${folded ? '▸' : '▾'}</span>Coin basket · ${M.plural(basket.length, 'holding')}${(n => n ? ` · ${n} flagged above` : '')(g.rows.filter(r => r.basketOnly && r.exception).length)}</button></td></tr>` : '';
    return `<tbody class="grp${g.demo ? ' demo' : ''}">${head(g)}</tbody><tbody class="grp desk-group-rows${g.demo ? ' demo' : ''}" id="${esc(`rows-${g.id}`)}"${collapsed[`${group}:${g.id}`] ? ' hidden' : ''}>${[...D.sortRows(primary.filter(r => r.exception), sort), ...D.sortRows(primary.filter(r => !r.exception), sort)].map(line).join('')}${basketRow}</tbody>${basket.length ? `<tbody class="grp desk-group-rows desk-basket" id="${esc(basketId)}"${folded || collapsed[`${group}:${g.id}`] ? ' hidden' : ''}>${D.sortRows(basket,sort).map(line).join('')}</tbody>` : ''}`;
  };
  const body = D.sortGroups(groups.filter(g => !g.referenceOnly), sort).map(groupBody).join('');
  const references = groups.filter(g => g.referenceOnly).map(g => `<details class="desk-references" data-session-disclosure="desk-reference-${esc(g.venue)}"><summary>${esc(g.label)} · ${M.plural(g.rows.length, 'reference balance')} · no order path</summary><p class="v-empty">Pre-funded testnet reference; excluded from strategy holdings and risk totals.</p><div class="tbl-wrap desk-position-scroll" data-desk-scroll="reference-${esc(g.venue)}" tabindex="0" role="region" aria-label="Position details"><table class="tbl blot"><thead><tr>${cols.map(th).join('')}</tr></thead>${groupBody(g)}</table></div></details>`).join('');
  const tools = `<label class="desk-sort-control"><span>Sort</span><select id="desk-sort" aria-label="Sort positions">${[...(!['value:desc','pnl:desc','pnl:asc','day:desc','name:asc'].includes(`${sort.key}:${sort.dir}`) ? [[`${sort.key}:${sort.dir}`, `${COLS.find(c => c.k === sort.key)?.h || sort.key} · ${sort.dir === 'asc' ? 'ascending' : 'descending'}`]] : []), ['value:desc','Largest value'],['pnl:desc','Highest P&L'],['pnl:asc','Lowest P&L'],['day:desc','Open day P&L'],['name:asc','Name A–Z']].map(([value,label]) => `<option value="${value}"${value === `${sort.key}:${sort.dir}` ? ' selected' : ''}>${label}</option>`).join('')}</select></label>` + segmented('dgroup', [['venue', 'By venue'], ['strategy', 'By strategy']], group, {size: 'sm'}) + segmented('dview', [['simple', 'Simple'], ['full', 'All details']], simple ? 'simple' : 'full', {size: 'sm'});
  // A missing Alpaca account read is said, so an absent Alpaca group never reads as "holds nothing".
  const missing = M.alpacaMissing(desk) ? '<p class="v-empty ns warn-line">Alpaca paper: no account read in this payload, so its positions are unknown (not zero).</p>' : '';
  const sortNote = muted(['value', 'pnl', 'day'].includes(sort.key) ? `Exceptions first · groups by ${sort.key === 'value' ? 'gross value' : sort.key === 'day' ? 'reported day P&L' : 'reported open P&L'}; unavailable totals last. Accounts stay separate.` : 'Exceptions first · groups by name; prices, quantities and account percentages are not summed.');
  const help = simple ? '' : sortNote + '<p class="desk-position-help">Prices and values are the latest account read, not live quotes. Open P&amp;L is unrealized; account day P&amp;L is separate.</p>';
  const table = help + missing + (b.rows.length ? `<div class="tbl-wrap desk-position-scroll" data-desk-scroll="positions" tabindex="0" role="region" aria-label="Position details"><table class="tbl blot${simple ? ' blot-simple' : ''}" id="blotter"><thead><tr>${cols.map(th).join('')}</tr></thead>${body}</table></div>${references}` : missing ? '' : muted('No open positions on any paper or demo account.'));
  return `<section class="v-panel d-blot" id="positions"><header class="v-bar"><h2>Positions</h2><span class="v-tag">${b.rows.filter(r => !r.referenceOnly).length} on ${M.plural(b.groups.filter(g => !g.referenceOnly).length, 'account')} · ${simple ? 'tap a row for details' : 'click a row for its chart'}</span><div class="v-tools">${tools}</div></header><div class="v-body">${venueLine(D.venuePresence(desk, b))}${table}</div></section>`;
}

// Where the desk trades: one line per venue with an order path (D.venuePresence), its account, what it holds and its
// orders today. Demo perps are tagged as not evidence, as their blotter group is.
export function venueLine(vs) {
  if (!vs?.length) return '';
  const chip = v => {
    const parts = [v.size != null ? M.kUsd(v.size) : 'not read', v.open ? `${v.open} open` : 'flat', v.orders ? `${v.orders} orders 24 h` : null].filter(Boolean);
    const title = `${v.label}: account ${v.size != null ? M.kUsd(v.size) : 'not read'}, ${v.open} positions on the Desk, ${v.orders ?? 'unknown'} orders in 24 h, ${v.fills ?? 'unknown'} fills recorded${v.demo ? '; demo, not evidence of an edge' : ''}`;
    return `<span class="vp-chip${v.open || v.orders ? '' : ' muted'}" title="${esc(title)}">${vcode(v.id)}<b>${esc(v.label)}</b> ${esc(parts.join(' · '))}</span>`;
  };
  return `<p class="vp" id="venues">${vs.map(chip).join('')}</p>`;
}

// The road to real money (D.realMoney): how many of the seven preconditions are met, and each one's count, linked to
// where its evidence lives. The owner's three are marked his; nothing reads as met unless its evidence says so.
export function realMoneyLine(rm, id = 'real-money') {
  if (!rm?.items?.length) return '';
  const chip = i => {
    const body = `<b>${esc(i.label)}</b> ${esc(i.detail)}`, cls = `rm-chip${i.met ? ' up' : i.owner ? ' muted' : ''}`;
    return i.href ? `<a class="${cls}" href="${esc(i.href)}" title="${esc(i.title)}">${body}</a>` : `<span class="${cls}" title="${esc(i.title)}">${body}</span>`;
  };
  const owner = rm.items.filter(i => i.owner && !i.met);
  const ownerChip = owner.length ? `<span class="rm-chip muted" title="${esc(owner.map(i => i.title).join('. '))}"><b>Owner</b> ${esc(owner.map(i => i.label.toLowerCase() === 'adr' ? 'ADR' : i.label.toLowerCase()).join(', '))}</span>` : '';
  return `<details class="rm" data-session-disclosure="research-real-money"${id ? ` id="${esc(id)}"` : ''}><summary class="rm-head" title="docs/strategy/live-roadmap.md §4: all seven are needed before any real money"><b>Real money: ${rm.met} of ${rm.total} met</b></summary><p class="rm-chips">${rm.items.filter(i => !owner.includes(i)).map(chip).join('')}${ownerChip}</p></details>`;
}

// ---------------------------------------------------------------- the page
// Budgets (docs/product/ui-spec.md "Tidy rules" 4; enforced by desk-budget-test.mjs).
export const POSITIONS_SHOWN = 8, SIDE_ITEMS = 3;
// Whole dollars, rounding the size and keeping the sign, so "down $32" and "−$32" always agree.
const whole = v => Math.sign(v) * Math.round(Math.abs(v));
const roundUsd = v => M.usd(whole(v)).replace(/\.00$/, '');
const bigUsd = v => finite(v) ? roundUsd(v) : dash;
const bigSigned = v => finite(v) ? tone(v, M.sUsd(whole(v)).replace(/\.00$/, '')) : dash;
// The page's one plain sentence: the book, today's change and what is waiting. A count never claims "nothing" before
// the records that could disprove it have loaded.
// Only an owner action "needs you" (desk-attention.js); what the bot handles is counted apart, as "to watch".
export function deskSentence(k, needs_ = [], watching = []) {
  const n = needs_.length, w = watching.length;
  const watch = w ? `${w} to watch.` : '';
  // "Nothing needs you" is claimed only once the records that could disprove it have loaded.
  const claim = n ? `${n === 1 ? '1 thing needs' : `${n} things need`} you.` : k?.exceptionsComplete ? 'Nothing needs you.' : w ? '' : 'No exceptions in the records read so far.';
  const needs = [claim, watch].filter(Boolean).join(' ');
  if (!finite(k?.equity)) return `Account figures unavailable. ${needs}`;
  const day = k.accountDay;
  const change = !finite(day) ? 'change today unknown' : whole(day) === 0 ? 'flat today' : `${day > 0 ? 'up' : 'down'} ${roundUsd(Math.abs(day))} today`;
  return `${roundUsd(k.equity)}, ${change}. ${needs}`;
}
const share = (v, of) => finite(v) && finite(of) && of > 0 ? `${M.pct(v / of, 0)} of equity` : '';
// The Invested figures (D.investedReading, served by `accounts.alpaca_strategy.invested`): what is at risk leads, the treasury buffer
// and the gross sit beside it, each named plainly. The page never sums positions for it.
const investedParts = inv => !finite(inv?.value) ? null : {value: roundUsd(inv.value), basis: `at risk${finite(inv.pct) ? ` · ${M.pct(inv.pct, 0)} of equity` : ''}`,
  bills: finite(inv.bills) ? `${roundUsd(inv.bills)} in T-bills${inv.symbols ? ` (${inv.symbols})` : ''}` : '', gross: finite(inv.gross) ? `${roundUsd(inv.gross)} gross` : ''};
const investedTitle = inv => [inv?.basis, inv?.source].filter(Boolean).join(' · ');
const readTime = at => at && Number.isFinite(Date.parse(at)) ? `${M.whenIL(at)} IL` : '';
// The 3-month T-bill's pace for one calendar day (the desk's cash benchmark, /api/market_read rates), or null.
const billDay = read => { const b = D.tbillRate(read); return b ? b.rate / 365 : null; };
const signedWhole = v => M.sUsd(whole(v)).replace(/\.00$/, '');
// The stat strip under the answer (UI_SPEC "Design system v3"): equity, day P&L, invested, cash and the closest sleeve's
// drawdown against its kill. Every cell is a real field; one the account did not serve is a dash with its reason.
export function deskStats(k, equity = null, at = null, read = null) {
  const when = readTime(at), dayBase = finite(k?.equity) && finite(k?.accountDay) ? k.equity - k.accountDay : null;
  const dayPct = dayBase > 0 ? k.accountDay / dayBase : null, bill = billDay(read);
  const reading = k?.risk?.reading, r = k?.risk?.risk, used = reading?.used;
  const line = equity?.points?.length > 1 ? spark(equity.points, 'dk-spark') : '';
  const gone = 'Not in this account read';
  const inv = investedParts(k?.invested);
  const items = [
    {key: 'equity', label: 'Equity', value: finite(k?.equity) ? roundUsd(k.equity) : null, why: gone, asof: when, src: 'account read', basis: 'Alpaca paper', spark: line,
      delta: finite(dayPct) ? delta(k.accountDay, M.sPct(dayPct), 'vs prior close') : null},
    {key: 'day', label: 'Day P&L', value: finite(k?.accountDay) ? signedWhole(k.accountDay) : null, tone: M.tone(k?.accountDay), why: 'No day change in this account read', asof: when, src: 'account read',
      basis: finite(bill) ? `incl. closed · T-bill ${M.sPct(bill, 2)}/day` : 'incl. closed positions', href: '#trades/journal',
      title: 'Account daily change against the prior close. The T-bill pace is the 3-month yield over 365 days.'},
    {key: 'invested', label: 'Invested', value: inv?.value ?? null, why: k?.invested?.why || 'invested is not served', asof: readTime(k?.invested?.asOf) || when, src: k?.invested?.source || 'account read',
      basis: inv ? [inv.bills, inv.gross].filter(Boolean).join(' · ') : '', delta: inv ? {text: inv.basis, tone: '', basis: ''} : null, href: '#desk/positions',
      title: ['Risk exposure without the treasury buffer fund, which is cash, not risk; the gross counts it. Alpaca paper positions only: a demo position (Kalshi, OKX, Bybit) is listed in Positions with its own chip and is not counted here.', investedTitle(k?.invested)].filter(Boolean).join(' ')},
    {key: 'cash', label: 'Cash', value: finite(k?.cash) ? roundUsd(k.cash) : null, why: gone, asof: when, src: 'account read', basis: share(k?.cash, k?.equity) || 'account cash'},
    {key: 'kill', label: `${k?.risk?.id ? M.shortName(k.risk.id) || k.risk.name : 'Closest strategy'} drawdown`, value: finite(reading?.drawdown) ? M.pct(reading.drawdown, 1) : null, why: 'No usable drawdown and loss-limit pair in the risk records',
      asof: readTime(reading?.at), src: 'risk', basis: `${finite(r?.kill) ? `of its ${M.pct(r.kill, 0)} loss limit · not the account` : 'loss limit unknown'}${k?.riskPaused?.length ? ` · ${k.riskPaused.length} paused not counted` : ''}`,
      title: [`One strategy's ${reading?.estimated ? 'live estimate' : 'drawdown'} against its own loss limit, not the account's drawdown.`, k?.riskPaused?.length ? `Paused strategies trade nothing and are not ranked: ${k.riskPaused.join(', ')}` : ''].filter(Boolean).join(' '),
      delta: finite(used) ? {text: `${M.pct(used, 0)} used`, tone: '', basis: ''} : null, meter: finite(used) ? {value: used, tone: used >= .5 ? 'warn' : '', label: 'Share of the loss limit used'} : null,
      warn: finite(used) && used >= .5, href: k?.risk?.id ? M.routeFor('alpha', k.risk.id) : ''},
  ];
  return `<section class="dk-stats" data-block="figures" aria-label="Account figures">${statStrip(items, {label: 'Account figures'})}</section>`;
}
// One line each, each linking to where the detail lives: a position's row here, the plan on Trades, a sleeve on
// Research, anything else on System's health table. The owner's exceptions live here and nowhere else.
const oneLine = (t, n = 76) => M.clip(String(t ?? '').split(' · ')[0], n);
export function needsHome(entry, rows = []) {
  const id = String(entry?.id || '');
  if (id.startsWith('#')) return id;
  const row = rows.find(r => r.id === id);
  if (row) return M.routeFor('position', row.symbol);
  return /^(tl|nx)-/.test(id) ? '#trades' : '#system/health';
}
// Entries as plain-word lines: `needs` are owner actions with their action, `watching` is what the bot handles.
export const attentionItems = (attention = [], rows = []) => {
  const {needs, watching} = D.splitAttention(attention, e => needsHome(e, rows));
  const line = i => ({text: i.short, full: i.full, href: i.href, action: i.owner?.action || null});
  return {needs: needs.map(line), watching: watching.map(line)};
};
// The plan's home is Trades; the Desk keeps one chip: the next session that sends orders (else the next event), its time
// and its order count. null when nothing is planned.
export function nextChip(next = []) {
  const n = next.find(x => x.plan && x.orderCount > 0) || next[0];
  if (!n) return null;
  const when = n.at && Number.isFinite(Date.parse(n.at)) ? `${D.whenAt(n.at)} IL` : '';
  const what = n.pending ? 'crypto plan pending' : n.plan && n.orderCount > 0 ? M.plural(n.orderCount, 'order') : oneLine(n.text, 40);
  return {text: `Next${when ? ` ${when}` : ''} · ${what}`, full: [n.text, n.why].filter(Boolean).join(' · '), href: '#trades'};
}
// The TL;DR block: the sentence, what changed, what it means for the book, and what needs the owner (or what comes next).
export function deskAnswer(k, items = {needs: [], watching: []}, next = [], read = null, lens = null) {
  const when = readTime(k?.accountAt), stale = !!k?.accountStatus && k.accountStatus !== 'current';
  const day = k?.accountDay, dayBase = finite(k?.equity) && finite(day) ? k.equity - day : null, bill = billDay(read);
  const reading = k?.risk?.reading, used = reading?.used;
  const sources = [
    {label: 'Alpaca strategy paper account read (/api/desk)', href: '#system/health', asof: when},
    {label: 'Strategy drawdown and loss-limit rules (/api/desk alphas)', href: '#system/health', asof: readTime(reading?.at)},
    {label: 'Bot orders, activity and job records', href: '#system/health'},
  ];
  const takeaways = [];
  // The strip under this block holds the day, invested, cash and kill figures; a takeaway says what they mean, never restates them.
  if (finite(day) && dayBase > 0 && finite(bill)) {
    const gap = day / dayBase - bill;
    takeaways.push({text: `${gap >= 0 ? 'Ahead of' : 'Behind'} a T-bill by ${(Math.abs(gap) * 100).toFixed(2)} pp today.`, tone: gap === 0 ? '' : gap > 0 ? 'up' : 'down', title: `Day return ${M.sPct(day / dayBase)} against a T-bill's ${M.sPct(bill, 2)} a day (3-month yield over 365).`, cites: [1]});
  }
  const kill = k?.risk?.risk?.kill, dd = reading?.drawdown;
  // Headroom inside the loss limit is the drawdown stat's own line ("75% used of its −12% loss limit") and a Watching row;
  // only a limit already passed is a takeaway (the April test strip took the room, ui-spec "Page budgets").
  if (finite(kill) && finite(dd) && k?.risk?.id && Math.abs(dd) > Math.abs(kill)) {
    takeaways.push({text: `${M.shortName(k.risk.id) || k.risk.name} is ${((Math.abs(dd) - Math.abs(kill)) * 100).toFixed(1)} pp past its ${M.pct(kill, 0)} loss limit.`,
      tone: 'warn', cites: [2], href: M.routeFor('alpha', k.risk.id)});
  }
  const {needs, watching} = items;
  if (needs.length) takeaways.push({text: `Needs you: ${needs[0].text}.`, tone: 'warn', href: needs[0].href, title: needs[0].full, cites: [3]});
  return answerBlock({headline: deskSentence(k, needs, watching), asof: `${stale ? `Account read ${k.accountStatus}` : 'Alpaca paper'}${when ? ` · as of ${when}` : ''}`, asofTitle: k?.accountAt || '', stale, takeaways, sources, lens,
    follow: [{label: 'Strategies', href: '#research/strategies', title: 'Each strategy, its record and its loss limit, on Research'}, {label: 'Orders', href: '#trades', title: 'The plan, working orders and fills, on Trades'}, {label: 'System health', href: '#system/health', title: 'Jobs, feeds and errors, on System'}]});
}
// Held-name alerts the service already serves (`intel.alerts`, importance 2 or more) are exceptions like any other: one line each,
// linking to the news on Markets. Without one, a held story in the news is one chip with its count, never the list.
const NEWS_HOME = '#markets/market-news';
export const newsNeeds = desk => M.holdingsAlerts(desk).map((a, i) => ({id: NEWS_HOME, key: `news:${i}`, news: true, text: `${a.symbol ? `${a.symbol}: ` : ''}${a.text}`}));
// "Needs you" shows only owner actions, each with its action; "Watching" lists what the bot handles, the first SIDE_ITEMS
// open and the rest in one disclosure; "Next" is one chip to Trades.
// The April 2027 test (ADR 0025, D.aprilTest; ADR 0041's band): one component for the Desk and for Research's road to real money.
// The reading is one plain sentence (D.aprilReading); the four figures are the design system's stat strip, each from its served
// field, a missing one a dash with its reason. The ADR 0041 band is not served yet, and the panel says so.
export function aprilTestBody(t, {title = false} = {}) {
  if (!t) return '';
  const r = D.aprilReading(t), when = t.asOf ? `${M.whenIL(t.asOf)} IL` : '';
  const share = (n, of) => finite(n) && of > 0 ? n / of : null;
  const items = [
    {key: 'april-return', label: 'Actual value', value: finite(t.result) ? M.sPct(t.result, 2) : null, tone: M.tone(t.result), why: 'no reconciled fill record is served',
      basis: t.since ? `since ${M.dayIL(t.since)}` : '', delta: finite(t.excess) ? {text: M.pp(t.excess), tone: M.tone(t.excess), basis: 'vs T-bills'} : null, asof: when, src: 'strategy records'},
    {key: 'april-sessions', label: 'Sessions', value: t.sessions !== null ? `${t.sessions} of ${t.bar}` : null, why: 'no fill record is served', asof: when, src: 'strategy records',
      meter: t.sessions !== null ? {value: share(t.sessions, t.bar), label: 'Share of the sessions the test needs'} : null},
    {key: 'april-weeks', label: 'Clean weeks', value: t.weeks ? `${t.weeks.done} of ${t.weeks.of}` : null, why: 'the books record is not served', src: 'reconciliation record', asof: t.weeksAt ? `${M.whenIL(t.weeksAt)} IL` : '',
      meter: t.weeks ? {value: share(t.weeks.done, t.weeks.of), label: 'Share of the clean weeks the test needs'} : null},
    {key: 'april-days', label: 'Days left', value: String(t.daysLeft), basis: `to ${t.deadline}`, asof: M.dayIL(new Date(M.NOW()).toISOString()), src: 'calendar'},
  ];
  const tip = `ADR 0025: the money goal is dropped on ${t.deadline} unless ETF trend's fill NAV (net of fees) is positive after ${t.bar} live sessions and the books reconcile clean ${t.weeks?.of ?? 'several'} weeks in a row`;
  return `<div class="apr" id="april-test">${title ? '<h3 class="apr-h">April test</h3>' : ''}<p class="apr-line" title="${esc(tip)}"><a href="${esc(t.href)}"><b class="apr-s ${esc(r.tone)}">${esc(r.word[0].toUpperCase() + r.word.slice(1))}:</b> ${esc(r.text)}</a></p>`
    + `${statStrip(items, {label: 'April test figures', cls: 'apr-strip'})}<p class="apr-foot">Return band (ADR 0041): not served yet${when ? ` · fill record as of ${esc(when)}` : ''}</p></div>`;
}
export const aprilTestPanel = t => t ? panel('April test', aprilTestBody(t), {id: 'april', cls: 'dk-april'}).replace('<section ', '<section data-block="april" ') : '';
// A strategy's forward return beside its declared benchmark and the 3-month T-bills over the same sessions (D.returnBeside), one
// cell for the Desk's table and Research's rows: "+2.1% SPY +3.4% · T-bills +0.8% · 62 sessions". Each figure is served, no
// difference is shown (none is served), a part the API could not give is a dash and its reason is in the hover.
export function besideHtml(b, {sessions = true} = {}) {
  if (!b?.any) return `<span class="muted" tabindex="0" data-tip="${esc(b?.benchWhy || 'no return is served')}">—</span>`;
  const part = (label, v) => `${esc(label)} ${finite(v) ? esc(M.sPct(v, 1)) : '—'}`;
  const own = finite(b.own) ? `<b class="beside-own ${esc(M.tone(b.own))}">${esc(M.sPct(b.own, 1))}</b>` : '<span class="muted">—</span>';
  const rest = [part(b.name, b.bench), part('T-bills', b.bills), sessions && b.sessions !== null ? `${b.sessions} sessions` : ''].filter(Boolean).join(' · ');
  return `<span class="beside" tabindex="0" data-tip="${esc(b.title)}">${own}<small>${rest}</small></span>`;
}
// The Desk's strategies (D.strategyRows): one row each, linking to its Research drawer. Values are served, never summed here.
export function strategiesPanel(rows) {
  const open = '<section ';
  if (!rows) return panel('Strategies', muted('Strategies are not served, so none is listed.'), {id: 'strategies'}).replace(open, `${open}data-block="strategies" `);
  const na = why => `<span class="muted" tabindex="0" data-tip="${esc(why)}">—</span>`;
  const line = r => {
    const risk = r.used !== null && finite(r.drawdown) && r.kill !== null
      ? `<span class="${r.used >= .5 ? 'warn' : ''}" title="${esc(`${D.killText({used: r.used, estimated: r.estimated, drawdown: r.drawdown}, {kill: r.kill}, {compact: true})}${r.riskAt ? ` · as of ${M.whenIL(r.riskAt)} IL` : ''}`)}">${esc(`${r.estimated ? '≈' : ''}${M.sPct(r.drawdown, 1)}`)} <small>of ${esc(M.pct(r.kill, 0))}</small></span><progress class="stat-meter${r.used >= .5 ? ' warn' : ''}" max="1" value="${Math.min(1, r.used)}" aria-label="${esc(`Share of the ${r.name} loss limit used`)}"></progress>`
      : na(r.riskWhy || 'no loss-limit reading is served');
    return `<tr class="row" data-strategy="${esc(r.id)}"><td class="dk-st-name"><a class="nm" href="${esc(r.href)}" data-subject="strategy:${esc(r.id)}">${esc(r.name)}</a></td>`
      + `<td class="n dk-st-value" data-label="Value">${finite(r.value) ? `<span title="${esc(r.valueAt ? `as of ${M.whenIL(r.valueAt)} IL` : '')}">${roundUsd(r.value)}</span>` : na(r.valueWhy)}</td>`
      + `<td class="n dk-st-day" data-label="Day">${finite(r.day) ? bigSigned(r.day) : na(r.dayWhy)}</td><td class="dk-st-ret" data-label="Return">${besideHtml(r.beside, {sessions: false})}</td><td class="n dk-st-risk" data-label="Drawdown of loss limit">${risk}</td>`
      + `<td class="dk-st-state"><span class="${r.state.warn ? 'warn' : ''}"${r.state.why ? ` title="${esc(r.state.why)}"` : ''}>${esc(r.state.word)}</span></td></tr>`;
  };
  const head = [['Strategy', ''], ['Value', ' n'], ['Day', ' n'], ['Return', ''], ['Drawdown of loss limit', ' n'], ['State', '']].map(([h, c]) => `<th class="p1${c}" scope="col"${h === 'Return' ? ' title="Forward return beside its declared benchmark and the 3-month T-bills over the same sessions"' : ''}>${h}</th>`).join('');
  const table = rows.length ? `<div class="tbl-wrap"><table class="tbl dk-table dk-strat" id="strategies-table"><thead><tr>${head}</tr></thead><tbody>${rows.map(line).join('')}</tbody></table></div>` : muted('No strategy is trading.');
  return panel('Strategies', table, {id: 'strategies', tag: rows.length ? String(rows.length) : ''}).replace(open, `${open}data-block="strategies" `);
}
function deskSide(items, next, stories = 0) {
  const {needs, watching} = items, chip = nextChip(next), heldChip = !watching.some(i => i.href === NEWS_HOME) && stories > 0;
  const li = i => `<li><a href="${esc(i.href)}" title="${esc(i.full)}">${esc(i.text)}</a>${i.action ? `<b class="dk-action" title="${esc(i.action)}">Only you can do this</b>` : ''}</li>`;
  const more = watching.slice(SIDE_ITEMS);
  const needsBlock = needs.length ? `<h2 class="dk-attn">Needs you</h2><ul class="dk-lines">${needs.map(li).join('')}</ul>` : '';
  const watchBlock = watching.length ? `<h2 class="dk-watch-h">Watching · ${watching.length}</h2><ul class="dk-lines">${watching.slice(0, SIDE_ITEMS).map(li).join('')}</ul>${more.length ? `<details class="dk-more-line" data-session-disclosure="desk-more-needs"><summary>${more.length} more</summary><ul class="dk-lines">${more.map(li).join('')}</ul></details>` : ''}` : '';
  const storyChip = heldChip ? `<p class="dk-next"><a href="${NEWS_HOME}" title="Stories on names we hold, in the news on Markets">${M.plural(stories, 'story', 'stories')} on holdings →</a></p>` : '';
  const nextBlock = storyChip + (chip ? `<p class="dk-next"><a href="${esc(chip.href)}" title="${esc(chip.full)}">${esc(chip.text)} →</a></p>` : '<p class="v-empty dk-next">Nothing planned in the latest preview.</p>');
  return `<section class="v-panel dk-side" id="desk-side" data-block="next" aria-label="Needs you, what the bot is watching and the next session"><div class="v-body">${needsBlock}${watchBlock}${nextBlock}</div></section>`;
}
// ---------------------------------------------------------------- tidy desk
const normSym = s => String(s || '').replace('/', '').toUpperCase();

// What each strategy sleeve plans for a position row:
export function positionSleevePlans(r, desk, read = null) {
  const alphas = desk?.alphas || [];
  const parts = [];
  for (const a of alphas) {
    const l = (a.leanings || []).find(x => normSym(x.symbol || x.asset) === normSym(r.symbol));
    if (!l) continue;
    const shortLabel = a.short || M.SHORT[a.id] || a.name || a.id;
    const compact = q => !finite(q) ? 'unknown' : q === 0 ? 'out' : l.held_unit === 'usd' ? M.usd(q) : M.sNum(q, 0);
    const unchanged = finite(l.held_qty) && finite(l.planned_qty) && l.held_qty === l.planned_qty;
    const state = unchanged ? `${compact(l.held_qty)}→same` : finite(l.held_qty) && finite(l.planned_qty) ? `${compact(l.held_qty)}→${compact(l.planned_qty)}` : finite(l.planned_qty) ? `planned ${compact(l.planned_qty)}` : l.signal ? `signal ${l.signal}` : 'active';
    const pending = l.pending ? ` · ${l.pending}` : '';
    parts.push(`<a href="${esc(M.routeFor('alpha', a.id))}" title="${esc(`${a.id}: ${state}${pending}`)}">${esc(shortLabel)}: ${esc(state)}${esc(pending)}</a>`);
  }
  if (!parts.length && r.against?.length) {
    for (const l of r.against) {
      parts.push(`<a href="${esc(M.routeFor('alpha', l.sleeve))}" title="${esc(`${l.sleeve}: signal ${l.signal || 'against'}`)}">${esc(M.shortName(l.sleeve))}: signal ${esc(l.signal || 'against')}</a>`);
    }
  }
  if (!parts.length && r.rules?.length) {
    for (const rule of r.rules) {
      parts.push(`<span class="muted-2" title="${esc(rule.sleeve || '')}">${esc(rule.plain || rule.text)}</span>`);
    }
  }
  return parts.length ? parts.join(' / ') : '<span class="muted">—</span>';
}

// One compact table: the position (logo, ticker, name, long or short), its size, P&L and one exit-plan phrase. A row opens the shared drawer.
const COMPACT = [['name', 'Position', ''], ['value', 'Size', 'n dk-value'], ['pnl', 'P&L', 'n dk-pnl'], ['strategy', 'Strategy', 'dk-strategy'], ['exit', 'Exit plan', 'dk-exit']];
// What the size means in words: shares for a stock, coins for crypto, contracts for an event.
const sizeUnit = r => M.unitWord(r.qty, r.venue === 'kalshi' ? 'contracts' : r.cls === 'crypto' || r.cls === 'perp' ? 'coins' : 'shares', M.coinOf(r) || r.symbol);
// A long-only desk marks no row "Long": only a short position carries its side.
const sideTag = r => String(r.side || '').toLowerCase() === 'long' ? '' : `<b class="dk-side dk-side-${esc(String(r.side || '').toLowerCase())}">${esc(sideLabel(r))}</b>`;
export const sideLabel = r => ({long: 'Long', short: 'Short'}[String(r.side || '').toLowerCase()] || String(r.side || '').toUpperCase());
export function positionSize(r) {
  const v = D.portfolioValue(r), q = finite(r.qty) ? `${M.qty(Math.abs(r.qty))} ${sizeUnit(r)}` : '';
  return `<span class="dk-size-v">${finite(v) ? roundUsd(Math.abs(v)) : dash}</span>${q ? `<small class="dk-size-q">${esc(q)}</small>` : ''}`;
}
export function positionPnl(r) {
  const pct = costPct(r);
  return `${bigSigned(r.pnl)}${finite(pct) ? `<small class="${M.tone(pct)}">${M.sPct(pct)}</small>` : ''}`;
}
export function positionsPanel(b, {sort = {key: 'value', dir: 'desc'}, desk = null, all = false, id = null, moreHtml = ''} = {}) {
  const all_ = b.rows.filter(r => !r.referenceOnly), isDust = r => finite(r.value) && Math.abs(r.value) < 1 && !r.demo && r.symbol !== id;
  const held = all_.filter(r => !isDust(r)), dustN = all_.length - held.length;
  const sorted = D.sortRows(held, sort), linked = id != null && sorted.findIndex(r => r.symbol === id) >= POSITIONS_SHOWN;
  const open = all || linked, shown = open ? sorted : sorted.slice(0, POSITIONS_SHOWN);
  const th = ([k, h, cls]) => {
    if (k === 'exit') return `<th class="${cls}">${esc(h)}</th>`;
    const on = sort.key === k, arrow = on ? (sort.dir === 'asc' ? '↑' : '↓') : '';
    return `<th class="${cls}" aria-sort="${on ? (sort.dir === 'asc' ? 'ascending' : 'descending') : 'none'}"><button type="button" class="sort${on ? ' on' : ''}" data-sort="${k}">${esc(h)}${arrow ? `<i aria-hidden="true">${arrow}</i>` : ''}</button></th>`;
  };
  const flags = r => `${r.stopState ? `<b class="st st-warn" title="${esc(r.stopReference ? 'Quote mid reference relative to an in-force stop' : 'Broker mark relative to an in-force stop')}">${esc(r.stopState)}</b>` : ''}${r.flag ? `<b class="st st-warn" title="${esc(r.flag === 'GAP' ? r.review || '' : 'No strategy owns this position')}">${esc(r.flag)}</b>` : ''}${r.demo || r.venue === 'kalshi' ? nev(r, r.venue === 'kalshi' ? 'Kalshi demo' : 'demo') : ''}`;
  const exitText = r => {
    const l = exitPlan(r, desk)[0];
    const sp = positionSleevePlans(r, desk).replace(/<[^>]*>/g, '');
    const text = l ? l.text : sp || dash;
    const title = [sp, exitPlan(r, desk).map(x => x.text).join(' · ')].filter(Boolean).join(' · ');
    return `<span class="${l?.warn ? 'warn' : ''}"${title && title !== text ? ` tabindex="0" data-tip="${esc(title)}"` : ''}>${esc(text)}</span>`;
  };
  const line = r => `<tr class="row pos" id="${esc(r.id)}"${chartable(r) ? ` data-pos="${esc(r.key)}" title="Open the chart"` : ''} data-id="${esc(r.symbol)}" data-position-key="${esc(r.key)}"${r.exception ? ' data-desk-exception="true"' : ''}>`
    + `<td class="dk-ticker"><span class="dk-pos">${assetMark(r.symbol, r.venue === 'kalshi' ? {mono: 'KAL'} : {})}<span class="dk-id"><span class="dk-id-top"><a class="nm" href="${esc(M.routeFor('position', r.symbol))}" data-subject="asset:${esc(r.key)}" title="${esc(r.full)}">${esc(r.name)}</a>${sideTag(r)}${flags(r)}</span>${r.assetName ? `<small class="dk-full">${esc(r.assetName)}</small>` : ''}</span></span></td>`
    + `<td class="n dk-value">${positionSize(r)}</td><td class="n dk-pnl"${finite(r.pnl) ? ` title="${esc(M.sUsd(r.pnl))}"` : ''}>${positionPnl(r)}</td><td class="dk-strategy">${ownerLinks(r)}</td><td class="dk-exit">${exitText(r)}</td></tr>`;
  const missing = M.alpacaMissing(desk) ? '<p class="v-empty ns warn-line">Alpaca paper: no account read in this payload, so its positions are unknown (not zero).</p>' : '';
  const table = held.length ? `<div class="tbl-wrap" data-desk-scroll="positions"><table class="tbl dk-table" id="blotter"><thead><tr>${COMPACT.map(th).join('')}</tr></thead><tbody>${shown.map(line).join('')}</tbody></table></div>` : missing ? '' : muted('No open positions on any paper or demo account.');
  const toggle = held.length > POSITIONS_SHOWN && !linked ? button(open ? `Show top ${POSITIONS_SHOWN}` : `Show all ${held.length}`, {size: 'sm', attrs: `data-desk-all aria-expanded="${open}"`}) : '';
  const details = held.length ? button('All details', {size: 'sm', variant: 'ghost', attrs: 'data-desk-view="full"'}) : '';
  return panel('Positions', `${missing}${table}${dustN ? `<p class="dk-expo">${M.plural(dustN, 'position')} under $1 in All details.</p>` : ''}${moreHtml}`, {mn: 'POS', tools: toggle + details, id: 'positions', cls: 'dk-positions'}).replace('<section ', '<section data-block="positions" ');
}
// Accounts, once the header's chips: one line each, behind "Show more".
export function accountsList(desk, pulse) {
  const chips = M.accountChips(desk, pulse);
  if (!chips.length) return '';
  const line = c => `<li title="${esc(c.at ? `Read ${M.whenIL(c.at)} IL` : c.why || '')}"><span class="nm">${esc(M.venueName(c.venue))} ${esc(c.env || '')}</span><b class="n">${c.error ? `<span class="muted">${esc(c.error)}</span>` : finite(c.value) ? M.usd(c.value) : finite(c.baseline) ? `${M.sUsd(c.baseline)} vs base` : '—'}</b>${!c.error && finite(c.day) ? `<span class="n ${M.tone(c.day)}">${M.sUsd(c.day)}</span>` : ''}</li>`;
  return `<h3 class="dk-sub-h">Accounts</h3><ul class="lines dk-accounts">${chips.map(line).join('')}</ul>`;
}
// data: {pulse, read, system, activity, orders, korders, fills, equity}; ui: {sort, group, view, all, account, id, expoAll, expoOpen}.
function deskModel(desk, data) {
  const b = D.blotter(desk, data.pulse, data.fills);
  const tl = D.timeline({desk, activity: data.activity, orders: data.orders, korders: data.korders, system: data.system});
  const next = D.nextActions(desk, data.pulse, b);
  const br = D.briefing({desk, pulse: data.pulse, read: data.read, b, tl, next, system: data.system, activity: data.activity, ordersComplete: Array.isArray(data.activity) && Array.isArray(data.orders) && Array.isArray(data.korders)});
  return {b, tl, next, br};
}
export function deskPage(desk, data = {}, ui = {}) {
  const {b, next, br} = deskModel(desk, data), k = br.kpis || {};
  const expo = D.deskExposure(desk), held = b.groups.filter(g => !g.referenceOnly);
  const totals = k.portfolioExposure;
  const expoLine = held.length && finite(totals?.gross) ? `<p class="dk-expo" title="Alpaca strategy paper account; demo accounts stay separate">Net exposure: ${esc(D.exposureLine(totals))}</p>` : '';
  const exportBar = '<p class="dk-export-bar" id="dk-blotter-export"><span>Export CSV</span> <a href="/api/export?kind=positions" download>positions</a> · <a href="/api/export?kind=fills" download>fills</a> · <a href="/api/export?kind=orders" download>orders</a> · <a href="/api/export?kind=trades" download>closed trades</a></p>';
  const more = `<details class="dk-more" data-session-disclosure="desk-more"><summary>Show more</summary>${expoLine}${exportBar}${venueLine(D.venuePresence(desk, b))}${exposurePanel(expo, {id: ui.id, expoAll: ui.expoAll, expoOpen: ui.expoOpen})}${accountsList(desk, data.pulse)}</details>`;
  const positions = ui.view === 'full'
    ? `<div class="dk-positions">${blotterPanel(b, ui.group === 'strategy' ? D.blotterByStrategy(desk, data.pulse, b) : b.groups, {sort: ui.sort, group: ui.group, desk, collapsed: ui.collapsed, view: 'full'})}${more}</div>`
    : positionsPanel(b, {sort: ui.sort, desk, all: ui.all, id: ui.id, moreHtml: more});
  const items = attentionItems([...newsNeeds(desk), ...(br.attention || [])], b.rows), stories = M.heldStoryCount(data.read, desk);
  return deskAnswer(k, items, next, data.read, deskLens(desk, data.read))
    + `<div class="dk">${deskStats(k, data.equity?.alpaca, k.accountAt, data.read)}`
    + `<div class="dk-chart" data-block="equity">${equityPanel(desk, data.pulse, {account: ui.account || 'alpaca', range: ui.eqrange || M.eqDefault(ui.account || 'alpaca'), equity: data.equity?.[M.eqKey(ui.account || 'alpaca', ui.eqrange || M.eqDefault(ui.account || 'alpaca'))], quiet: true})}</div>${deskSide(items, next, stories)}${aprilTestPanel(D.aprilTest({desk, system: data.system, now: M.NOW()}))}${strategiesPanel(D.strategyRows(desk))}${positions}</div>`;
}
// ---------------------------------------------------------------- the panels' new homes
// The sleeve monitor (v2-research.js sleevesPanel) and the AI analyst view live on Research; orders, fills and closed trades on Trades (one blotter, the
// Journal); the briefing's risk and account detail on System. Exceptions that need the owner stay on the Desk.
export function researchHomes(desk, data = {}) {
  if (!desk) return '';
  const ai = D.aiAnalyst(desk, M.NOW(), data.orders, data.read);
  return fold('research-ai-analyst', 'AI analyst', aiPanel(ai, desk?.agreement, analystViewHtml(analystView(ai, desk), {record: data.record || ''})));
}
export function systemHomes(desk, data = {}) {
  if (!desk) return '';
  const {br} = deskModel(desk, data);
  return fold('system-briefing', 'Risk and account detail',briefingPanel(br, {at: data.pulse?.at || desk?.at}));
}
