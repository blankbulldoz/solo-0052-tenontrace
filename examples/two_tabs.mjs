import assert from 'node:assert/strict';
import {format, gate, parse, same} from '../tenontrace/static/route.js';

const oldDigest = 'c88b89d21046838b92ef379b4d1dfb3d6b6362932ab47e700b67eb02fda0c710';
const newDigest = 'ca0831b488628b9dc5792c9f46b7cc63dbae13b4da9158084ab94587281627b4';

// Deep links round-trip so a refresh lands on the same dependency.
for (const route of [{mode: 'review', plan: 12}, {mode: 'draft', source: oldDigest}]) {
  assert.deepEqual(parse(format(route)), route);
}
assert.deepEqual(parse('#/review/7'), {mode: 'review', plan: 7});
assert.deepEqual(parse('#/draft/' + newDigest), {mode: 'draft', source: newDigest});
assert.deepEqual(parse('#/review/0'), {mode: 'browse'});
assert.deepEqual(parse('#/draft/not-a-digest'), {mode: 'browse'});
assert.deepEqual(parse(''), {mode: 'browse'});
assert.equal(format({mode: 'browse'}), '');

// `same` distinguishes identities so a route change bumps every gate.
assert.ok(same({mode: 'draft', source: oldDigest}, {mode: 'draft', source: oldDigest}));
assert.ok(!same({mode: 'draft', source: oldDigest}, {mode: 'draft', source: newDigest}));
assert.ok(!same({mode: 'review', plan: 1}, {mode: 'review', plan: 2}));
assert.ok(!same({mode: 'review', plan: 1}, {mode: 'browse'}));

// Out-of-order responses: the stale source's late answer is dropped whole, the
// new source renders its own columns and rows, never a mix.
const target = gate();
const oldTicket = target.open();
target.bump(); // tab switched away from the old source before its rows arrived
const newTicket = target.open();
assert.ok(!oldTicket.current(), 'stale response for the old source must be discarded');
assert.ok(newTicket.current(), 'current source response may paint');
const oldPanel = ['serial', 'cell', 'mass_text'];
const newPanel = ['serial', 'cell', 'mass_text', 'coating'];
const painted = newTicket.current() ? newPanel : oldPanel;
assert.deepEqual(painted, newPanel);
assert.notStrictEqual(painted, oldPanel);

console.log(JSON.stringify({routes: 2, ordering: 'stale-dropped'}));
