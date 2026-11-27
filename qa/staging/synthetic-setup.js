import {execFileSync} from 'node:child_process';
import {writeFileSync, appendFileSync} from 'node:fs';
import {AT} from './synthetic-data.js';
// Pin the reviewed UI, not a deployed revision. A new frontend needs a new review and pin.
const expected = {
  'index.html': '46a989221276827ae2648b650eb5c5fb51247bcf',
  'v2.js': '83b87a2e5b7ccb2614c65c1cdda3671f826dcdc5',
  'v2-views.js': '002b989fea2e461a5e0914b380963d7ea1b11245',
  'v2-model.js': '0a6ac80cea125f4a594ed622264bac4dc7c486fa',
  'v2.css': '94ff03fea5bfec2d894b02d672ee4c5156bfa129',
  'style.css': 'afa3b90c1fbafed864358c49c7ee93a643614470',
  'desk.css': '1cbdab1abae8bef95bbb1fc9d6e46660de9ad6fa',
  'workspace.js': 'bd5f1f32024f64d9235103de73304dccf4fd0086',
};
export default function setup() {
  const git = args => execFileSync('git', args, {encoding: 'utf8'}).trim();
  const blobs = Object.fromEntries(Object.keys(expected).map(file => [file, git(['hash-object', `../../terminal/static/${file}`])]));
  const observation = {scope: 'Synthetic browser API fixtures; real checkout shell/controller/CSS. No backend or production QA.',
    fixtureAsOf: AT, reviewedFrontend: '54ef32d3af849b981455a125f7c633ece7646ed3', testCheckout: git(['rev-parse', 'HEAD']), blobs,
    matchesReviewed: Object.keys(expected).every(file => blobs[file] === expected[file])};
  writeFileSync('synthetic-observed.json', JSON.stringify(observation, null, 2) + '\n');
  if (process.env.GITHUB_STEP_SUMMARY) appendFileSync(process.env.GITHUB_STEP_SUMMARY,
    `## Synthetic Execution QA\n\n${observation.scope}\n\nSynthetic fixture and fixed browser time: ${AT}\n\nTest checkout: ${observation.testCheckout}\nReviewed frontend: ${observation.reviewedFrontend}\n\nFrontend blobs: \`${JSON.stringify(blobs)}\`\n\nMatches reviewed frontend: ${observation.matchesReviewed}. This records provenance, not a test pass; see the journey step for results.\n`);
  if (!observation.matchesReviewed) throw new Error('Frontend differs from reviewed 54ef32d; review and update synthetic pin before running.');
}
