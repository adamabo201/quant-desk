// Shared by the page and chart drawer. A 401 ends this document's access until
// an explicit sign-in navigation; successful concurrent responses cannot revive it.
export function signInHref(hash = '') {
  if (typeof hash !== 'string' || hash.length > 2048 || !/^#(?:desk|alpha|markets|execution|research|system|settings)(?:\/[^?#]*)?$/.test(hash)) return '/login';
  let decoded;
  try { decoded = decodeURIComponent(hash); } catch { return '/login'; }
  if (/[\u0000-\u0020\u007f?#]/.test(decoded.slice(1))) return '/login';
  return `/login${hash}`;
}

export class SessionEndedError extends Error {
  constructor() { super('Session ended. Sign in to continue.'); this.name = 'SessionEndedError'; this.status = 401; }
}

export function createSessionAccess({fetchImpl = (...args) => globalThis.fetch(...args)} = {}) {
  let ended = false;
  const requests = new Set(), listeners = new Set();
  const end = () => {
    if (ended) return;
    ended = true;
    for (const controller of requests) controller.abort();
    for (const listener of listeners) listener();
  };
  return {
    get ended() { return ended; },
    onEnd(listener) { listeners.add(listener); if (ended) listener(); return () => listeners.delete(listener); },
    async json(url, options = {}) {
      if (ended) throw new SessionEndedError();
      const controller = new AbortController();
      requests.add(controller);
      const callerSignal = options.signal;
      const cancel = () => controller.abort(callerSignal.reason);
      if (callerSignal?.aborted) cancel();
      else callerSignal?.addEventListener('abort', cancel, {once: true});
      try {
        if (controller.signal.aborted) throw controller.signal.reason;
        const response = await fetchImpl(url, {...options, credentials: 'same-origin', signal: controller.signal});
        if (response.status === 401) end();
        if (ended) throw new SessionEndedError();
        if (controller.signal.aborted) throw controller.signal.reason;
        let body = null;
        try { body = await response.json(); } catch (error) { if (response.ok) throw error; }
        if (ended) throw new SessionEndedError();
        if (controller.signal.aborted) throw controller.signal.reason;
        if (!response.ok) throw Object.assign(Error(`HTTP ${response.status}`), {status: response.status, code: body?.error, reason: body?.reason});
        return body;
      } catch (error) {
        if (ended) throw new SessionEndedError();
        if (controller.signal.aborted) throw controller.signal.reason;
        throw error;
      } finally {
        callerSignal?.removeEventListener('abort', cancel);
        requests.delete(controller);
      }
    },
  };
}

export const sessionAccess = createSessionAccess();

// A dashboard write as the signed-in owner (#2941 step D, POST /api/lookup/rate): the session's CSRF value read first,
// then one same-origin JSON POST through `access`, so a 401 still ends the page's session. The server alone decides
// who may write; a refusal rejects with its `code` and plain `reason`.
export async function postAsOwner(url, doc, access = sessionAccess) {
  const state = await access.json('/auth/session', {cache: 'no-store', headers: {Accept: 'application/json'}});
  return access.json(url, {method: 'POST', cache: 'no-store', body: JSON.stringify(doc),
    headers: {Accept: 'application/json', 'Content-Type': 'application/json', 'X-CSRF-Token': state?.csrf || ''}});
}

// The one sign-out for every signed-in page: read the session's CSRF token, then POST /auth/logout. Resolves when the
// server ended the session (or there was none); rejects with a plain message for the caller to show.
export async function signOut({fetchImpl = (...args) => globalThis.fetch(...args)} = {}) {
  const opts = {credentials: 'same-origin', cache: 'no-store', redirect: 'error'};
  try {
    const state = await (await fetchImpl('/auth/session', opts)).json();
    if (!state?.authenticated) return;
    const response = await fetchImpl('/auth/logout', {...opts, method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': state.csrf || ''}, body: '{}'});
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
  } catch {
    throw new Error('Could not sign out. Reload the page and try again.');
  }
}
