// Drive the real workspace.js against a live Python server through a minimal DOM
// shim. This exercises the actual route/apply/refresh/catalog wiring, including
// the identity headers, rather than a copy of it.
import {readFileSync} from 'node:fs';

const BASE = process.env.TENON_BASE;
if (!BASE) throw new Error('TENON_BASE is required');

const unhandled = [];
process.on('unhandledRejection', reason => unhandled.push(String(reason)));

const HTML = readFileSync(new URL('../tenontrace/templates/workbench.html', import.meta.url), 'utf8');

class Node {
  constructor(tag) {
    this.tagName = tag;
    this.children = [];
    this.parent = null;
    this._text = '';
    this._class = '';
    this.hidden = false;
    this.disabled = false;
    this.readOnly = false;
    this.value = '';
    this.href = '';
    this.files = [];
    this.listeners = {};
  }
  append(...nodes) { for (const n of nodes) this._insert(n, false); }
  prepend(...nodes) { for (const n of nodes) this._insert(n, true); }
  _insert(node, front) {
    if (node.tagName === '#fragment') return node.children.forEach(c => this._insert(c, front));
    node.parent = this;
    front ? this.children.unshift(node) : this.children.push(node);
  }
  replaceChildren(...nodes) { this.children.forEach(c => { c.parent = null; }); this.children = []; this._text = ''; this.append(...nodes); }
  set textContent(v) { this.children.forEach(c => { c.parent = null; }); this.children = []; this._text = String(v); }
  get textContent() { return this.children.map(c => c.textContent).join('') || this._text; }
  set className(v) { this._class = v; }
  get className() { return this._class; }
  get isConnected() { let n = this; while (n.parent) n = n.parent; return n === ROOT; }
  addEventListener(e, h) { (this.listeners[e] ||= []).push(h); }
  async dispatch(e) {
    const event = {preventDefault() {}, currentTarget: this, submitter: null};
    for (const h of this.listeners[e] || []) await h(event);
  }
  get classList() {
    const owner = this;
    return {toggle(name, on) {
      const parts = new Set(owner._class.split(/\s+/).filter(Boolean));
      on ? parts.add(name) : parts.delete(name);
      owner._class = [...parts].join(' ');
    }};
  }
}

class Fragment extends Node { constructor() { super('#fragment'); } }

const ROOT = new Node('root');
const ids = new Map();
for (const id of HTML.match(/id="([^"]+)"/g).map(m => m.slice(4, -1))) {
  const node = new Node('div');
  node.parent = ROOT;
  ids.set(id, node);
}
const createElement = tag => new Node(tag);

const storage = new Map();
globalThis.sessionStorage = {
  getItem: k => (storage.has(k) ? storage.get(k) : null),
  setItem: (k, v) => storage.set(k, String(v)),
  removeItem: k => storage.delete(k),
};
globalThis.Option = class Option {
  // Browsers coerce an option's value to a string on assignment; match that so
  // comparisons against a hash-derived id behave the same here.
  constructor(text, value) { this.text = String(text); this.value = String(value); }
};
const hashListeners = [];
const loc = {hash: '', get pathname() { return '/'; }};
globalThis.location = new Proxy(loc, {
  set(target, prop, value) {
    if (prop === 'hash') {
      target.hash = value;
      hashListeners.forEach(h => h());
      return true;
    }
    target[prop] = value;
    return true;
  },
  get(target, prop) { return target[prop]; },
});
globalThis.window = {
  addEventListener: (e, h) => { if (e === 'hashchange') hashListeners.push(h); },
};
globalThis.document = {
  createElement,
  createDocumentFragment: () => new Fragment(),
  getElementById: id => ids.get(id) || null,
};

const realFetch = globalThis.fetch;
globalThis.fetch = (url, options = {}) => {
  const full = typeof url === 'string' && url.startsWith('/api/') ? BASE + url : url;
  return realFetch(full, options);
};

await import(new URL('../tenontrace/static/workspace.js', import.meta.url).href);
await settle();

async function settle(ms = 400) { await new Promise(r => setTimeout(r, ms)); }
async function go(hash) { location.hash = hash; await settle(); }
const text = id => ids.get(id).textContent;
const fail = (msg) => { throw new Error(msg); };

function assert(cond, msg) { if (!cond) fail(msg); }

// 1. Load the old sample; it must land on a review tab for the frozen plan.
await ids.get('example').dispatch('click');
await settle();
assert(location.hash.startsWith('#/review/'), `expected review link, got ${location.hash}`);
const reviewHash = location.hash;
const reviewPlan = Number(reviewHash.split('/').pop());
assert(text('mode-badge').includes('复查'), 'review badge missing');
assert(text('identity-title').includes(`冻结计划 ${reviewPlan}`), `review title wrong: ${text('identity-title')}`);
assert(text('plan-binding').includes('绑定来源'), 'review binding missing');
assert(ids.get('plan').readOnly === true, 'review plan must be read-only');
const oldDigest = text('identity-digest').replace('来源 ', '').trim();
assert(/^[0-9a-f]{64}$/.test(oldDigest), `bad old digest: ${oldDigest}`);
assert(text('catalog').includes('ingot'), 'review catalogue empty');

// 2. Register the mirror while still on the review tab; the review tab must not
//    silently follow the new source.
await ids.get('mirror').dispatch('click');
await settle();
assert(location.hash.startsWith('#/draft/'), `expected draft link, got ${location.hash}`);
const newDigest = location.hash.split('/').pop();
assert(newDigest !== oldDigest, 'mirror digest must differ');
assert(text('mode-badge').includes('起草'), 'draft badge missing');
assert(text('identity-digest').includes(newDigest), 'draft digest wrong');
assert(ids.get('plan').readOnly === false, 'draft plan must be editable');
assert(ids.get('plan').value.includes(newDigest), 'draft template not bound to new digest');
assert(!ids.get('plan').value.includes(oldDigest), 'draft leaked the old digest');

// 3. Refresh simulation: reapply the same review hash; it still resolves the old
//    plan and old digest even though the new source exists.
await go(reviewHash);
assert(text('identity-digest').includes(oldDigest), `review lost old digest: ${text('identity-digest')}`);
assert(text('identity-title').includes(`冻结计划 ${reviewPlan}`), 'review lost plan');
assert(ids.get('plan').readOnly === true, 'review must be read-only after refresh');
assert(!text('catalog').includes('new_table'), 'review catalogue mixed the new source');
assert(text('catalog').includes('furnace'), 'review catalogue lost old tables');

// 4. Back to draft after refresh: its identity and editable draft survive.
await go(`#/draft/${newDigest}`);
assert(text('identity-digest').includes(newDigest), 'draft digest lost');
assert(ids.get('plan').readOnly === false, 'draft must stay editable');
assert(ids.get('plan').value.includes(newDigest), 'draft lost its binding');

// 5. Draft freeze must carry the new digest and become rehearsable there.
const before = ids.get('plan-list').textContent;
await ids.get('register-plan').dispatch('click');
await settle();
assert(!text('feedback').includes('不一致'), `freeze rejected: ${text('feedback')}`);
assert(text('feedback').includes('已冻结'), `freeze did not report success: ${text('feedback')}`);
assert(text('plan-list').textContent !== before || text('plan-binding').includes('已冻结'), 'frozen plan not reflected');
assert(ids.get('plans').value, 'frozen draft plan not selected for rehearsal');

await ids.get('run').dispatch('click');
await settle(600);
assert(text('feedback').includes('演练'), `rehearsal did not run: ${text('feedback')}`);
assert(text('receipt').includes('校验通过'), `rehearsal not passed: ${text('receipt')}`);

// 6. The review tab's plan is still the old one and cannot be run against the
//    new identity: a draft tab that picks an old-digest plan as its template
//    must be refused before any rehearsal leaves for the old source.
await go(`#/draft/${newDigest}`);
const oldPlanOption = [...(ids.get('plans').children || [])].find(o => /模板/.test(o.text) && o.value === String(reviewPlan));
assert(oldPlanOption, 'old plan not offered as a template');
ids.get('plans').value = String(reviewPlan);
await ids.get('plans').dispatch('change');
await settle();
ids.get('runs').value = '';
await ids.get('run').dispatch('click');
await settle();
assert(text('feedback').includes('不同'), `foreign plan was not refused: ${text('feedback')}`);
assert(!text('receipt').includes('校验通过'), 'foreign plan rehearsal should not succeed');

// 7. Review tab remains pinned to the old plan and old digest throughout.
await go(reviewHash);
assert(ids.get('plan').readOnly === true, 'review became editable');
assert(text('identity-digest').includes(oldDigest), 'review digest drifted');
assert(!text('catalog').includes('new_table'), 'review catalogue mixed the new source');

// 8. Browse mode (no fragment) is read-only introspection: no plan editing
//    buttons and a locked textarea, so no write can land without a pinned
//    identity.
await go('#/');
assert(ids.get('plan').readOnly === true, 'browse plan must be read-only');
assert(ids.get('plan-actions').hidden === true, 'browse must hide plan actions');
assert(ids.get('register-plan').disabled === true, 'browse freeze button must be disabled');

// 9. Re-pressing the example button must freeze a plan and return to a review
//    tab for the same old digest (registration is idempotent by bytes).
await ids.get('example').dispatch('click');
await settle(600);
assert(location.hash.startsWith('#/review/'), `example did not land on review: ${location.hash}`);
assert(text('identity-digest').includes(oldDigest), `example changed the digest: ${text('identity-digest')}`);
assert(unhandled.length === 0, `unhandled rejections: ${unhandled.join(' | ')}`);

console.log(JSON.stringify({
  review: reviewPlan,
  old: oldDigest.slice(0, 12),
  new: newDigest.slice(0, 12),
  review_readonly: true,
  draft_editable: true,
  refresh_kept_identities: true,
  draft_froze_and_rehearsed: true,
}));
