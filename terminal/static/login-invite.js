// The invite link a guest opens on /login (`/login#guest=<user>:<password>`, built by guests.js inviteLink). Kept
// apart from the owner's dialog so the public sign-in page loads only this.
// The credentials in `#guest=<user>:<password>` (each URL-encoded), or null for any other hash.
export function parseInvite(hash) {
  const match = /^#guest=([^:]+):(.+)$/.exec(typeof hash === 'string' && hash.length <= 512 ? hash : '');
  if (!match) return null;
  try { return {username: decodeURIComponent(match[1]), password: decodeURIComponent(match[2])}; } catch { return null; }
}

export function inviteFailure(error) {
  if (error?.code === 'invalid_credentials') return 'This invite link has expired or was revoked. Ask the owner for a new one.';
  if (error?.status === 429) return 'Too many attempts. Wait a minute, then open the invite link again.';
  return 'Could not sign in with this invite link. Reload this page or ask the owner for a new one.';
}
