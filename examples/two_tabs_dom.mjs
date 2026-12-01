// A focused DOM harness: enough of the browser surface for panels.js to render,
// so the real catalogue code (not a copy) is exercised against out-of-order
// responses from two different sources.
class Node {
  constructor(tag) {
    this.tagName = tag;
    this.children = [];
    this.parent = null;
    this._text = '';
    this._class = '';
    this.hidden = false;
    this.scope = null;
    this.listeners = {};
  }
  append(...nodes) {
    for (const node of nodes) {
      if (node.tagName === '#fragment') {
        this.append(...node.children);
        continue;
      }
      node.parent = this;
      this.children.push(node);
    }
  }
  prepend(...nodes) {
    for (const node of nodes) node.parent = this;
    this.children.unshift(...nodes);
  }
  replaceChildren(...nodes) {
    for (const child of this.children) child.parent = null;
    this.children = [];
    this._text = '';
    this.append(...nodes);
  }
  set textContent(value) {
    for (const child of this.children) child.parent = null;
    this.children = [];
    this._text = String(value);
  }
  get textContent() {
    return this.children.map(child => child.textContent).join('') || this._text;
  }
  set className(value) { this._class = value; }
  get className() { return this._class; }
  get isConnected() {
    let node = this;
    while (node.parent) node = node.parent;
    return node === ROOT;
  }
  addEventListener(event, handler) { (this.listeners[event] ||= []).push(handler); }
  click() { return Promise.all((this.listeners.click || []).map(fn => fn({preventDefault() {}, currentTarget: this}))); }
  get classList() {
    const owner = this;
    return {toggle(name, on) { if (on) owner._class = `${owner._class} ${name}`.trim(); }};
  }
}

class Fragment extends Node { constructor() { super('#fragment'); } }

const ROOT = new Node('root');
const registry = new Map();

globalThis.document = {
  createElement: tag => new Node(tag),
  createDocumentFragment: () => new Fragment(),
  getElementById: id => registry.get(id) || null,
};

function mount(id) {
  const node = new Node('section');
  node.parent = ROOT;
  registry.set(id, node);
  return node;
}

// --- fake server -------------------------------------------------------------
const OLD = 'a'.repeat(64);
const NEW = 'b'.repeat(64);
const sources = {
  [OLD]: {
    digest: OLD,
    title: '旧镜像', tables: [{name: 'old_table', row_count: 1, primary_key: ['id'], columns: [{name: 'old_col'}], indexes: [], foreign_keys: []}],
    rows: {old_table: {columns: ['old_col'], rows: [[['text', 'old-value']]]}},
  },
  [NEW]: {
    digest: NEW,
    title: '新镜像', tables: [{name: 'new_table', row_count: 1, primary_key: ['id'], columns: [{name: 'new_col'}], indexes: [], foreign_keys: []}],
    rows: {new_table: {columns: ['new_col'], rows: [[['text', 'new-value']]]}},
  },
};
const delays = new Map();
const pending = [];

globalThis.fetch = (url, options = {}) => new Promise((resolve, reject) => {
  const path = url.replace(/^\/api\//, '');
  let body;
  const catalogMatch = path.match(/^cartridges\/([0-9a-f]{64})$/);
  const rowsMatch = path.match(/^cartridges\/([0-9a-f]{64})\/rows\/([a-z_]+)$/);
  if (catalogMatch) {
    const source = sources[catalogMatch[1]];
    body = source ? {...source, catalog: {tables: source.tables}} : null;
  } else if (rowsMatch) {
    const source = sources[rowsMatch[1]];
    body = source ? source.rows[rowsMatch[2]] : null;
  }
  if (!body) return reject(new Error(`unexpected ${path}`));
  const delay = delays.get(path) ?? 0;
  const timer = setTimeout(() => resolve({ok: true, json: async () => body}), delay);
  pending.push(timer);
});

const {catalog} = await import('../tenontrace/static/panels.js');
const {gate} = await import('../tenontrace/static/route.js');

const catalogPanel = mount('catalog');
const linksPanel = mount('cartridge-links');
mount('feedback');

// Each tab render owns a gate; leaving a source bumps it. This mirrors the
// guard wired into showCatalog in workspace.js.
const tabGate = gate();

async function render(identity) {
  const ticket = tabGate.open();
  await catalog(identity, () => ticket.current());
}

// Old source requested first but answers last; the tab has already moved on.
delays.set(`cartridges/${OLD}`, 60);
delays.set(`cartridges/${NEW}`, 5);
const slowOld = render(OLD);
tabGate.bump(); // tab switched to the new source before the old answer landed
const fastNew = render(NEW);
await Promise.all([slowOld, fastNew]);
await new Promise(resolve => setTimeout(resolve, 120));

const text = catalogPanel.textContent;
const details = catalogPanel.children.filter(node => node.tagName === 'details');
const tableNames = details.map(node => node.children[0].textContent);
assertOnlyNew(text, tableNames, 'catalogue');
if (linksPanel.textContent.includes(OLD.slice(0, 12)) || !linksPanel.textContent.includes(NEW)) {
  throw new Error(`stale download link: ${linksPanel.textContent}`);
}

// Now rows: the new table is expanded, then a stale old row answer arrives.
const newDetails = details.find(node => node.children[0].textContent.startsWith('new_table'));
const inspect = newDetails.children.find(node => node.tagName === 'button');
delays.set(`cartridges/${NEW}/rows/new_table`, 5);
await inspect.click();
const rowArea = newDetails.children[newDetails.children.length - 1];
if (!rowArea.textContent.includes('new_col') || !rowArea.textContent.includes('new-value')) {
  throw new Error(`new rows not painted: ${rowArea.textContent}`);
}

console.log(JSON.stringify({
  catalogue_tables: tableNames,
  contains_old: text.includes('old_col') || text.includes('old_table'),
  contains_new: text.includes('new_col') || text.includes('new_table'),
  rows_isolated: rowArea.textContent.includes('new-value') && !rowArea.textContent.includes('old-value'),
}));

function assertOnlyNew(body, names, label) {
  if (body.includes('old_col') || body.includes('old_table')) {
    throw new Error(`${label} leaked the stale source: ${body}`);
  }
  if (!body.includes('new_col') || !body.includes('new_table')) {
    throw new Error(`${label} missing the current source: ${body}`);
  }
  if (names.some(name => name.startsWith('old_table'))) {
    throw new Error(`${label} rendered a stale table: ${names.join(',')}`);
  }
}
