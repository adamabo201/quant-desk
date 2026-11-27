import test from 'node:test';
import assert from 'node:assert/strict';
import { PAGES, headerHtml, footerHtml } from './site-shell.js';

test('the header links every public page, marks the current one and keeps Sign in', () => {
  const html = headerHtml('/method');
  for (const [href, label] of PAGES) assert.match(html, new RegExp(`<a href="${href}"[^>]*>${label}</a>`));
  assert.match(html, /<a href="\/method" aria-current="page">Method<\/a>/);
  assert.equal((html.match(/aria-current/g) || []).length, 1);
  assert.match(html, /<a class="btn" href="\/login">Sign in<\/a>/);
  assert.match(html, /<button class="menu-btn" type="button" aria-expanded="false" aria-controls="site-nav">/);
});

test('an unknown path marks no page, and the footer points at the terms', () => {
  assert.doesNotMatch(headerHtml('/nowhere'), /aria-current/);
  assert.match(footerHtml(), /href="\/legal"/);
  assert.doesNotMatch(headerHtml('/') + footerHtml(), /\$|https?:/);
});
