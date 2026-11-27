// Every chart names its locale (#3624): on a daily range the chart library writes its own date labels in
// navigator.language, and a browser reporting a tag Intl rejects ('en-US@posix') threw and left the Desk chart blank.
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';

const read = f => readFileSync(new URL(f, import.meta.url), 'utf8');

test('the page charts and the public record charts pin the locale in every localization they set', () => {
  for (const f of ['./v2-charts.js', './site-record.js']) {
    const src = read(f);
    const made = src.match(/localization: \{/g) || [];
    const pinned = src.match(/localization: \{ ?locale: 'en-US'/g) || [];
    assert.ok(made.length > 0, `${f} sets no localization`);
    assert.equal(pinned.length, made.length, `${f}: a chart's localization does not name its locale`);
  }
});

test('the detail charts pin the locale in the options every one of them is built from', () => {
  const src = read('./charts.js');
  assert.ok(src.includes("...extra, localization: {locale: 'en-US', ...extra.localization}};"));
  for (const call of src.match(/createChart\([^\n]*/g)) assert.match(call, /baseOptions\(/, call);
});
