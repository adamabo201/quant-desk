// The shared frame of the public pages (docs/product/public-site.md): the header with the page links and the phone
// menu, and the footer. Every public page loads it; no page imports another page's module.
export const PAGES = [['/record', 'Record'], ['/strategies', 'Strategies'], ['/method', 'Method'], ['/about', 'About']];

const escapeHtml = (s) => String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

export function headerHtml(path) {
  const links = PAGES.map(([href, label]) => `<a href="${href}"${href === path ? ' aria-current="page"' : ''}>${escapeHtml(label)}</a>`).join('');
  return `<a class="brand" href="/" aria-label="Quant Desk, home"><img src="/intro-icon.svg" alt="" width="28" height="28"><span>Quant Desk</span></a>
<button class="menu-btn" type="button" aria-expanded="false" aria-controls="site-nav">Menu</button>
<nav id="site-nav" class="nav" aria-label="Pages">${links}<a class="btn" href="/login">Sign in</a></nav>`;
}

// A public figure's freshness (#3349), as served in the record's ``freshness``: the state, and its age once past its
// limit. The page never computes an age; it only writes the served hours as hours or whole days.
const LABELS = { live: 'Live', delayed: 'Delayed', updating: 'Updating', unavailable: 'Unavailable' };
const fresh = (f) => (f && typeof f === 'object' && LABELS[f.state] ? f : { state: 'unavailable' });
export const isLive = (f) => fresh(f).state === 'live';
export const ageText = (h) => (h < 48 ? `${Math.round(h)} h` : `${Math.floor(h / 24)} days`);

// "Delayed, 5 days old" past the limit; just the state otherwise.
export function freshWords(f) {
  const e = fresh(f);
  const old = (e.state === 'delayed' || e.state === 'updating') && Number.isFinite(e.age_h) ? `, ${ageText(e.age_h)} old` : '';
  return `${LABELS[e.state]}${old}`;
}

export function freshTag(f) {
  const e = fresh(f);
  const limit = Number.isFinite(e.limit_h) ? ` Limit ${ageText(e.limit_h)}.` : '';
  return `<span class="fresh ${e.state}" title="Data freshness.${limit}">${escapeHtml(freshWords(e))}</span>`;
}

export const footerHtml = () => '<span>Quant Desk · paper and demo</span><a href="/legal">Terms, copyright and sources</a>';

function mount(doc) {
  const bar = doc.getElementById('site-bar'), foot = doc.getElementById('site-foot');
  if (!bar) return;
  bar.innerHTML = headerHtml(doc.location.pathname.replace(/\/$/, ''));
  if (foot) foot.innerHTML = footerHtml();
  const button = bar.querySelector('.menu-btn'), nav = bar.querySelector('.nav');
  const set = (open) => { button.setAttribute('aria-expanded', String(open)); nav.classList.toggle('open', open); };
  button.addEventListener('click', () => set(button.getAttribute('aria-expanded') !== 'true'));
  doc.addEventListener('keydown', (e) => { if (e.key === 'Escape' && button.getAttribute('aria-expanded') === 'true') { set(false); button.focus(); } });
}

if (typeof document !== 'undefined') mount(document);
