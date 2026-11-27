/* Credentials remain in the form/request only. No browser storage or URL credentials. A module: guest invite links
   (login-invite.js) sign in here; the owner creates them in the desk (Settings, Guest access). */
import {parseInvite, inviteFailure} from '/login-invite.js';

const form = document.getElementById('login-form');
const panel = document.getElementById('session-panel');
const status = document.getElementById('login-status');
const signIn = document.getElementById('sign-in');
const signOut = document.getElementById('sign-out');
const password = document.getElementById('password');
let csrf = null;
// An invite link (`/login#guest=user:password`, login-invite.js): read it and clear it from the address bar before
// anything else runs, so the secret is in no history entry, request or Referer. It signs in once.
const invite = parseInvite(window.location.hash);
if (invite) window.history.replaceState(null, '', window.location.pathname + window.location.search);

function message(text, error = false) {
  status.textContent = text;
  status.dataset.error = String(error);
}

async function request(path, options = {}) {
  const response = await fetch(path, {credentials: 'same-origin', cache: 'no-store', redirect: 'error', ...options});
  const data = await response.json();
  if (!response.ok) {
    const error = new Error('Sign-in request failed');
    error.status = response.status;
    error.code = data.error;
    error.retry = response.headers.get('Retry-After');
    throw error;
  }
  return data;
}

function failure(error) {
  if (error.status === 429) return 'Too many attempts. Wait a minute, then try again.';
  if (error.code === 'invalid_credentials') return 'Username or password was not accepted for this environment.';
  if (error.status === 503) return 'Sign-in is temporarily unavailable. Please try again later.';
  return 'Could not complete sign-in. Reload this page and try again.';
}

async function refresh() {
  try {
    const state = await request('/auth/session');
    csrf = state.authenticated ? state.csrf : null;
    document.getElementById('legacy-warning').hidden = !state.legacy_basic_active;
    form.hidden = !!state.authenticated;
    panel.hidden = !state.authenticated;
    if (state.authenticated) {
      document.getElementById('session-description').textContent = `Signed in as ${state.principal}. This session can read the Desk; it cannot submit orders or analyst posts.${state.role === 'owner' ? ' Guest links are in the desk: Settings → Guest access.' : ''}`;
      message('Your session is active.');
    } else {
      message('Enter your credentials to continue.');
    }
    return !!state.authenticated;
  } catch (error) {
    form.hidden = true;
    panel.hidden = true;
    message(failure(error), true);
    return null;
  }
}

async function attempt(describe = failure) {
  signIn.disabled = true;
  message('Signing in…');
  try {
    const body = JSON.stringify({username: document.getElementById('username').value, password: password.value});
    await request('/auth/login', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Desk-Login': '1'}, body});
    // The password field is never cleared: clearing it breaks password-manager save and autofill.
    // Fixed same-origin destination. A fragment may name a Desk page, never another origin.
    window.location.replace('/' + window.location.hash);
  } catch (error) {
    message(describe(error), true);
    password.focus();
  } finally {
    signIn.disabled = false;
  }
}

form.addEventListener('submit', (event) => { event.preventDefault(); attempt(); });

const reveal = document.getElementById('show-password');
reveal.addEventListener('click', () => {
  const show = password.type === 'password';
  password.type = show ? 'text' : 'password';
  reveal.textContent = show ? 'Hide' : 'Show';
  reveal.setAttribute('aria-pressed', String(show));
});

signOut.addEventListener('click', async () => {
  signOut.disabled = true;
  try {
    const result = await request('/auth/logout', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf || ''}, body: '{}'});
    csrf = null;
    await refresh();
    message(result.legacy_basic_active ? 'Session signed out. Legacy browser access is still active; see the notice above.' : 'Signed out.');
  } catch (error) {
    message('Could not sign out. Reload this page and try again.', true);
  } finally {
    signOut.disabled = false;
  }
});

refresh().then((authenticated) => {
  if (!invite || authenticated === null) return;
  if (authenticated) { message('You are already signed in. Sign out first to use this invite link.', true); return; }
  document.getElementById('username').value = invite.username;
  password.value = invite.password;
  attempt(inviteFailure);
});
