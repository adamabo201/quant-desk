// Shared formatting helpers. Pure, unit-tested without a DOM.

export const when = value => { const t = Date.parse(value); return Number.isFinite(t) ? new Date(t).toLocaleString('en-GB', {timeZone: 'Asia/Jerusalem', day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit'}) + ' IL' : '—'; };
