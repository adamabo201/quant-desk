// The desk's owner-only "Guest access" dialog (#3256, moved from the account page; docs/operations/auth.md "Guest logins").
// Pure view functions (tested in guests-test.mjs) and one mount. Nodes are built with textContent only and
// nothing goes to browser storage: a new guest's password lives only in the page until "Done", and the server never
// shows it again.

export const isOwner = state => !!(state && state.authenticated && state.role === 'owner');

export function expiresIn(seconds) {
  const s = Math.max(0, Math.floor(Number(seconds) || 0));
  if (s < 60) return 'under a minute';
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
  return h ? `${h} h ${m} min` : `${m} min`;
}

const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;

export function summary(list) {
  if (!list) return '';
  const head = list.active ? `${plural(list.active, 'guest login')} active of ${list.max_active}.` : 'No guest logins active.';
  const wait = list.can_create ? '' : ` New logins wait ${expiresIn(list.retry_after_s)}.`;
  return `${head}${wait} As of ${clock(list.as_of)}.`;
}

export function guestRows(list) {
  return (list?.guests || []).map(g => ({
    username: g.username,
    label: g.label,
    expires: `expires in ${expiresIn(g.expires_in_s)}`,
    sessions: g.sessions ? `${plural(g.sessions, 'session')} open` : 'not signed in',
  }));
}

// The invite link keeps the secret in the fragment: a browser never sends it to the server, a log or a Referer.
export function inviteLink(origin, username, password) {
  return `${origin}/login#guest=${encodeURIComponent(username)}:${encodeURIComponent(password)}`;
}

export function credentialBlock(created) {
  return {
    username: created.username,
    password: created.password,
    note: 'Shown once. Copy both now: the password cannot be shown again.',
    expiry: `${created.label} · works for 24 hours, until ${clock(created.expires_at)}.`,
  };
}

// The revoke confirm is a line in the page (no window.confirm): the owner presses "Revoke now" to proceed.
export const confirmText = row => `Revoke ${row.label} (${row.username})? Their sessions end on their next request.`;

export const EVENT_TEXT = {
  guest_created: 'created',
  guest_revoked: 'revoked',
  guest_login_ok: 'signed in',
  guest_login_failed: 'failed sign-in',
  guest_login_refused_expired: 'refused: expired',
  guest_login_refused_revoked: 'refused: revoked',
};

export function auditRows(audit, n = 10) {
  return (audit || []).slice(0, n).map(r => ({
    when: clock(r.ts),
    text: [r.guest, r.label, EVENT_TEXT[r.event] || r.event].filter(Boolean).join(' · '),
  }));
}

export function failureText(error) {
  if (error?.code === 'guest_limit') return `All guest places are in use. One frees in ${expiresIn(error.retry)}.`;
  if (error?.code === 'guest_rate_limited') return `Too many guest logins this hour. Try again in ${expiresIn(error.retry)}.`;
  if (error?.code === 'invalid_label') return 'Give the guest a name of 1 to 40 characters.';
  if (error?.status === 401 || error?.status === 403) return 'Your owner session ended. Reload this page and sign in again.';
  return 'Guest access could not be updated. Reload this page and try again.';
}

function clock(iso) {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return 'unknown time';
  return d.toISOString().slice(0, 16).replace('T', ' ') + ' UTC';
}

function el(doc, tag, cls, text) {
  const node = doc.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}

// Same-origin JSON request with the error shape failureText reads (status, code, Retry-After).
export async function request(path, options = {}) {
  const response = await fetch(path, {credentials: 'same-origin', cache: 'no-store', redirect: 'error', ...options});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw Object.assign(new Error('Guest request failed'), {status: response.status, code: data.error, retry: response.headers.get('Retry-After')});
  return data;
}

export function mountGuests(doc, request) {
  const form = doc.getElementById('guest-form');
  const label = doc.getElementById('guest-label');
  const create = doc.getElementById('guest-create');
  const status = doc.getElementById('guest-status');
  const credential = doc.getElementById('guest-credential');
  const list = doc.getElementById('guest-list');
  const audit = doc.getElementById('guest-audit');
  let csrf = null;

  const say = (text, error = false) => { status.textContent = text; status.dataset.error = String(error); };
  const post = (path, body) => request(path, {method: 'POST', body: JSON.stringify(body),
    headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf || ''}});

  function clearCredential() {
    for (const id of ['guest-new-user', 'guest-new-password', 'guest-new-note', 'guest-new-expiry']) doc.getElementById(id).textContent = '';
    credential.hidden = true;
  }

  function renderList(data) {
    list.replaceChildren(...guestRows(data).map(row => {
      const item = el(doc, 'li', 'guest-row');
      const who = el(doc, 'div', 'guest-who');
      who.append(el(doc, 'strong', '', row.label), el(doc, 'code', '', row.username));
      const meta = el(doc, 'div', 'hint', `${row.expires} · ${row.sessions}`);
      const revoke = el(doc, 'button', 'guest-revoke', 'Revoke');
      revoke.type = 'button';
      const ask = el(doc, 'div', 'guest-confirm');
      ask.hidden = true;
      const yes = el(doc, 'button', 'guest-revoke-now', 'Revoke now');
      const no = el(doc, 'button', 'guest-keep', 'Keep');
      yes.type = no.type = 'button';
      ask.append(el(doc, 'p', '', confirmText(row)), yes, no);
      revoke.addEventListener('click', () => { ask.hidden = false; revoke.hidden = true; no.focus(); });
      no.addEventListener('click', () => { ask.hidden = true; revoke.hidden = false; revoke.focus(); });
      yes.addEventListener('click', async () => {
        yes.disabled = true;
        try {
          const done = await post('/auth/guests/revoke', {username: row.username});
          say(`${row.label} revoked${done.sessions_ended ? `; ${plural(done.sessions_ended, 'session')} ended` : ''}.`);
          await load();
        } catch (error) {
          say(failureText(error), true);
          yes.disabled = false;
        }
      });
      item.append(who, meta, revoke, ask);
      return item;
    }));
    if (!list.children.length) list.append(el(doc, 'li', 'hint', 'No active guest logins.'));
    create.disabled = !data.can_create;
  }

  function renderAudit(data) {
    const rows = auditRows(data.audit);
    audit.replaceChildren(...rows.map(r => {
      const item = el(doc, 'li');
      item.append(el(doc, 'time', 'hint', r.when), doc.createTextNode(' ' + r.text));
      return item;
    }));
    if (!rows.length) audit.append(el(doc, 'li', 'hint', 'No guest activity yet.'));
  }

  async function load() {
    try {
      const data = await request('/auth/guests');
      doc.getElementById('guest-summary').textContent = summary(data);
      renderList(data);
      renderAudit(data);
    } catch (error) {
      doc.getElementById('guest-summary').textContent = 'Guest list unavailable.';
      say(failureText(error), true);
    }
  }

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    create.disabled = true;
    say('Creating a guest login…');
    try {
      const block = credentialBlock(await post('/auth/guests', {label: label.value}));
      doc.getElementById('guest-new-user').textContent = block.username;
      doc.getElementById('guest-new-password').textContent = block.password;
      doc.getElementById('guest-new-note').textContent = block.note;
      doc.getElementById('guest-new-expiry').textContent = block.expiry;
      credential.hidden = false;
      label.value = '';
      say('Guest login created.');
      await load();
    } catch (error) {
      say(failureText(error), true);
      create.disabled = false;
    }
  });

  for (const button of credential.querySelectorAll('[data-copy]')) {
    button.addEventListener('click', async () => {
      const text = doc.getElementById(button.dataset.copy).textContent;
      try {
        await navigator.clipboard.writeText(text);
        say('Copied.');
      } catch {
        say('Copy was blocked by the browser; select the text and copy it by hand.', true);
      }
    });
  }
  doc.getElementById('guest-copy-invite').addEventListener('click', async () => {
    const link = inviteLink(doc.defaultView.location.origin, doc.getElementById('guest-new-user').textContent, doc.getElementById('guest-new-password').textContent);
    try {
      await navigator.clipboard.writeText(link);
      say('Invite link copied. Anyone with it can sign in until it expires.');
    } catch {
      say('Copy was blocked by the browser; copy the username and password by hand.', true);
    }
  });
  doc.getElementById('guest-done').addEventListener('click', () => { clearCredential(); say(''); label.focus(); });

  return {
    // Open: owner only. Nothing is fetched or kept for any other role.
    show(state) {
      csrf = isOwner(state) ? state.csrf : null;
      if (!csrf) { clearCredential(); return false; }
      load();
      return true;
    },
    clear() { csrf = null; clearCredential(); say(''); },
  };
}
