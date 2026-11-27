// One definition of a phone tap target for every render spec (issue: UI batch D, phone craft): every visible interactive element
// in the whole document (header, page, footer, tab bar) is at least 44 px in BOTH dimensions, by its own box or by its hit box.
// A hit box is what a finger lands on: the box plus its pseudo-element or transparent border, so each short side is walked outwards from
// the centre with elementFromPoint until it leaves the control. The one exemption is a link inside a sentence (an answer's, .answer-pts, or a wiki page, .md; not
// its source chips): it is the sentence, a whole line or more of text.
export const INTERACTIVE = 'a[href], button, [role=button], [role=tab], summary, select, textarea, input:not([type=hidden]), [data-tip][tabindex], [data-w][tabindex]';

// Returns ["a#id.class "label" 36x44", ...] for every visible control whose hit box is under 44 px on a side.
export const shortTapTargets = (page, {skip = '.answer-pts a:not(.src-chip), .md a'} = {}) => page.evaluate(({selector, skip}) => {
  const shown = el => el.getClientRects().length > 0 && el.checkVisibility({visibilityProperty: true}) && !(el.tagName === 'SUMMARY' ? el.parentElement.parentElement : el).closest('details:not([open])');
  const name = e => `${e.tagName.toLowerCase()}${e.id ? '#' + e.id : ''}${e.classList[0] ? '.' + e.classList[0] : ''} "${(e.getAttribute('aria-label') || e.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 18)}"`;
  const hits = (el, x, y) => { const t = document.elementFromPoint(x, y); return !!t && (el === t || el.contains(t)); };
  const out = [];
  for (const el of document.querySelectorAll(selector)) {
    if (!shown(el) || (skip && el.matches(skip)) || el.closest('[inert], [aria-hidden=true]')) continue;
    let r = el.getBoundingClientRect();
    if (r.width >= 43.5 && r.height >= 43.5) continue;
    el.scrollIntoView({block: 'center', inline: 'center'});
    r = el.getBoundingClientRect();
    const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
    // The hit span through the centre: step outwards while the point still lands on the control (or something inside it).
    const span = (dx, dy) => { let n = 0; for (const s of [-1, 1]) for (let d = 1; d <= 60 && hits(el, cx + s * d * dx, cy + s * d * dy); d++) n++; return n + 1; };
    const okW = r.width >= 43.5 || span(1, 0) >= 44, okH = r.height >= 43.5 || span(0, 1) >= 44;
    if (!(okW && okH)) out.push(`${name(el)} ${Math.round(r.width)}x${Math.round(r.height)}`);
  }
  return out;
}, {selector: INTERACTIVE, skip});
