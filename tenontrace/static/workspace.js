import {action, el, element, feedback, link, options, post, request, upload} from './http.js';
import {catalog, comparison, impact, rebindDraft, receipt, shortDigest, sourceName, statusName} from './panels.js';
import {gate, parse, same} from './route.js';
import {wireLane} from './lane.js';

const overviewGate = gate();
const planGate = gate();
const receiptGate = gate();
const catalogGate = gate();

let overview = {cartridges: [], blueprints: [], rehearsals: [], imprints: [], lanes: []};
let tab = {mode: 'browse', source: null, plan: null};
let shown = null;

function navigate(hash) {
  if (location.hash === hash) return apply();
  location.hash = hash;
}

const sourceLabel = r => `${r.title} · ${r.total_rows} 行 · ${r.digest.slice(0, 8)}`;
const planLabel = r => `${r.id} · ${r.title} · ${shortDigest(r.source)}`;
const templateLabel = r => `模板 ${r.id} · ${r.title} · 来源 ${shortDigest(r.source)}`;
const runLabel = r => `${r.id} · 计划 ${r.blueprint} · ${statusName(r.status)}`;

const cartridge = identity => overview.cartridges.find(r => r.digest === identity);
const planFor = identity => overview.blueprints.find(r => r.source === identity);

function scoped(rows) {
  return tab.source ? rows.filter(r => r.source === tab.source) : rows;
}

function remember() {
  if (tab.mode !== 'draft' || !tab.source) return;
  const text = el('plan').value;
  if (text) sessionStorage.setItem(`tenon-draft:${tab.source}`, text);
  else sessionStorage.removeItem(`tenon-draft:${tab.source}`);
}

async function refresh() {
  const ticket = overviewGate.open();
  const result = await request('workspace');
  if (!ticket.current()) return;
  overview = result;
  renderDirectory();
  el('source-count').textContent = overview.cartridges.length === 100 ? '100+' : String(overview.cartridges.length);
  options('source', overview.cartridges, r => r.digest, sourceLabel, '选择来源');
  options('plans', tab.mode === 'draft' ? overview.blueprints : scoped(overview.blueprints),
    r => r.id, tab.mode === 'draft' ? templateLabel : planLabel, '选择计划');
  options('runs', scoped(overview.rehearsals), r => r.id, runLabel, '选择凭证');
  options('compare-to', overview.rehearsals.filter(r => r.status === 'passed'), r => r.id, r => `凭证 ${r.id}`, '选择对照凭证');
  options('lane-select', overview.lanes, r => r.name, r => r.name, '选择通道');
  options('imprint-select', scoped(overview.imprints), r => r.id, r => `封存 ${r.id} · ${r.checksum.slice(0, 12)}`, '选择候选');
}

function renderDirectory() {
  const sources = el('source-list');
  sources.replaceChildren();
  if (!overview.cartridges.length) sources.append(element('p', '尚未登记来源。', 'meta'));
  for (const item of overview.cartridges.slice(0, 12)) {
    const line = element('div', 'source-line');
    line.append(element('strong', item.title),
      element('code', `${item.digest.slice(0, 16)}… · ${item.total_rows} 行`, 'code'));
    const actions = element('div', 'links');
    const review = planFor(item.digest);
    if (review) actions.append(link('复查该来源的冻结计划', `#/review/${review.id}`));
    actions.append(link('从该来源起草新计划', `#/draft/${item.digest}`));
    line.append(actions);
    sources.append(line);
  }
  const plans = el('plan-list');
  plans.replaceChildren();
  if (!overview.blueprints.length) plans.append(element('p', '尚未冻结计划。', 'meta'));
  for (const item of overview.blueprints.slice(0, 12)) {
    const line = element('div', 'source-line');
    const actions = element('div', null, 'links');
    actions.append(link('在复查标签页打开', `#/review/${item.id}`));
    line.append(element('strong', `${item.id} · ${item.title}`),
      element('code', `${item.source.slice(0, 16)}… · 投影 ${item.rows_copied ?? '—'} 行`, 'code'),
      actions);
    plans.append(line);
  }
}

function paintIdentity() {
  const banner = el('identity');
  const badge = el('mode-badge');
  const links = el('identity-links');
  const note = el('identity-note');
  links.replaceChildren();
  if (tab.mode === 'browse') {
    banner.hidden = true;
    note.hidden = true;
    return;
  }
  banner.hidden = false;
  note.hidden = false;
  if (tab.mode === 'review') {
    badge.textContent = '复查标签页';
    badge.className = 'badge review';
    el('identity-title').textContent = shown ? `冻结计划 ${shown.id} · ${shown.plan.title}` : `冻结计划 ${tab.plan}`;
    el('identity-digest').textContent = tab.source ? `来源 ${tab.source}` : '';
    if (tab.source) {
      links.append(
        link('下载冻结来源快照', `/api/cartridges/${tab.source}/image`),
        link('另开起草标签页', `#/draft/${tab.source}`),
      );
    }
    note.textContent = '本标签页的查询与深链接固定指向计划冻结时的来源；目录、样本和凭证都按这个摘要读取。';
  } else {
    badge.textContent = '起草标签页';
    badge.className = 'badge draft';
    el('identity-title').textContent = `新计划草稿 · ${sourceName(cartridge(tab.source), tab.source)}`;
    el('identity-digest').textContent = `来源 ${tab.source}`;
    links.append(link('下载来源快照', `/api/cartridges/${tab.source}/image`));
    const existing = planFor(tab.source);
    if (existing) links.append(link(`复查该来源的计划 ${existing.id}`, `#/review/${existing.id}`));
    note.textContent = '基于此新来源的冻结、演练与封存都显式绑定到这个新摘要；沿用旧摘要的草稿会被拒绝，可用模板并重新绑定。';
  }
}

async function showCatalog(identity) {
  const ticket = catalogGate.open();
  // In a pinned tab the identity is fixed; in browse mode the source select
  // decides. Either way the guard reflects what the panel is currently showing,
  // so a response for a source this tab has left is never painted.
  const stillCurrent = () => ticket.current()
    && (tab.mode === 'browse' ? el('source').value === identity : tab.source === identity);
  await catalog(identity, stillCurrent);
}

function setEditable(editable) {
  el('plan').readOnly = !editable;
  el('plan-actions').hidden = !editable;
  const register = el('register-plan');
  if (register) register.disabled = !editable;
}

async function showPlan() {
  const id = el('plans').value;
  const ticket = planGate.open();
  const plan = id ? await request(`blueprints/${id}`) : null;
  if (!ticket.current() || el('plans').value !== id) return;
  shown = plan;
  if (!plan) {
    impact(null);
    el('plan-binding').hidden = true;
    return;
  }
  if (tab.mode === 'review') {
    el('plan').value = plan.plan_text;
    setEditable(false);
    el('plan-binding').hidden = false;
    el('plan-binding').textContent = `冻结计划 ${plan.id} 绑定来源 ${plan.source}`;
    impact(plan);
  } else if (tab.mode === 'draft') {
    // Draft mode: a selected plan is only a template, rebound to this source.
    const {text, rebound} = rebindDraft(plan.plan_text, tab.source);
    el('plan').value = text;
    setEditable(true);
    el('plan-binding').hidden = false;
    el('plan-binding').textContent = rebound
      ? `以计划 ${plan.id} 为模板，source 已重绑定到 ${tab.source}`
      : `以计划 ${plan.id} 为模板，来源与草稿一致`;
    impact(null);
    remember();
  } else {
    // Browse mode is read-only introspection; show the plan but never rewrite
    // its source. To edit, the user opens a draft tab from the source.
    el('plan').value = plan.plan_text;
    setEditable(false);
    el('plan-binding').hidden = false;
    el('plan-binding').textContent = `计划 ${plan.id} 绑定来源 ${plan.source}（浏览视图，只读）`;
    impact(plan);
  }
}

async function showReceipt() {
  const id = el('runs').value;
  const ticket = receiptGate.open();
  const entry = id ? await request(`rehearsals/${id}`) : null;
  if (!ticket.current() || el('runs').value !== id) return;
  receipt(entry, entry && overview.imprints.find(r => r.rehearsal === entry.id));
}

async function resetDraft(identity) {
  // The draft text is persisted per source identity. Re-reading it through
  // rebindDraft guarantees a stale digest can never survive into the new draft.
  const stored = sessionStorage.getItem(`tenon-draft:${identity}`) || '';
  const rebound = rebindDraft(stored, identity);
  el('plan').value = rebound.text;
  if (rebound.rebound) feedback('草稿已重新绑定到本标签页的新来源摘要。');
  setEditable(true);
  el('plans').value = '';
  el('plan-binding').hidden = false;
  el('plan-binding').textContent = `草稿绑定来源 ${identity}`;
  impact(null);
  receipt(null, null);
}

async function apply() {
  const next = parse(location.hash);
  const changed = !same(next, tab);
  if (changed) {
    // Drop every in-flight response aimed at the identity we are leaving.
    overviewGate.bump();
    planGate.bump();
    receiptGate.bump();
    catalogGate.bump();
    shown = null;
  }
  tab = {mode: next.mode, plan: next.plan ?? null, source: next.source ?? null};
  el('comparison').replaceChildren();
  el('runs').value = '';
  el('sealed-download').hidden = true;

  if (tab.mode === 'review') {
    const plan = await request(`blueprints/${tab.plan}`);
    if (tab.mode !== 'review' || tab.plan !== plan.id) return;
    tab.source = plan.source;
    shown = plan;
    await refresh();
    el('source').value = plan.source;
    el('source').disabled = true;
    el('plans').value = String(plan.id);
    el('plan').value = plan.plan_text;
    setEditable(false);
    el('plan-binding').hidden = false;
    el('plan-binding').textContent = `冻结计划 ${plan.id} 绑定来源 ${plan.source}`;
    impact(plan);
    paintIdentity();
    await showCatalog(plan.source);
    const runs = plan.rehearsals || [];
    el('runs').value = runs.length ? String(runs[0].id) : '';
    await showReceipt();
    return;
  }

  if (tab.mode === 'draft') {
    await refresh();
    if (tab.mode !== 'draft') return;
    el('source').value = tab.source;
    el('source').disabled = true;
    paintIdentity();
    await showCatalog(tab.source);
    await resetDraft(tab.source);
    return;
  }

  el('source').disabled = false;
  setEditable(false);
  el('plan-binding').hidden = true;
  el('plans').value = '';
  impact(null);
  receipt(null, null);
  paintIdentity();
  await showCatalog(el('source').value || null);
}

function tabSource() {
  return tab.source || el('source').value || null;
}

action('source', 'change', async () => {
  if (tab.mode === 'browse') await showCatalog(el('source').value || null);
});

action('plans', 'change', () => showPlan());
action('runs', 'change', async () => {
  el('comparison').replaceChildren();
  await showReceipt();
});
action('plan', 'input', () => remember());

action('rebind', 'click', () => {
  const identity = tabSource();
  if (!identity) throw new Error('请先从来源起草。');
  const result = rebindDraft(el('plan').value, identity);
  el('plan').value = result.text;
  feedback(result.rebound ? '草稿已绑定到本标签页来源。' : '草稿已引用同一来源。');
  remember();
});

action('example', 'click', async () => {
  const sample = await post('example');
  const entry = await post('blueprints', sample.blueprint, sample.cartridge.digest);
  await refresh();
  navigate(`#/review/${entry.id}`);
  feedback(`旧镜像 ${sample.cartridge.digest.slice(0, 12)} 与冻结计划 ${entry.id} 已就绪。`);
});

action('mirror', 'click', async () => {
  const sample = await post('example/mirror');
  // The mirror's own blueprint is already identified to the new digest; seed it
  // into this source's draft slot before switching tabs so the draft opens ready.
  sessionStorage.setItem(`tenon-draft:${sample.cartridge.digest}`, JSON.stringify(sample.blueprint, null, 2));
  await refresh();
  navigate(`#/draft/${sample.cartridge.digest}`);
  feedback(`换镜像来源 ${sample.cartridge.digest.slice(0, 12)} 已登记，可在本标签页起草新计划。`);
});

action('upload', 'submit', async () => {
  const file = el('snapshot').files[0];
  if (!file) throw new Error('请选择 SQLite 文件。');
  const stored = await upload('cartridges', file);
  await refresh();
  navigate(`#/draft/${stored.digest}`);
  feedback('来源快照已登记。');
});

action('register-plan', 'click', async () => {
  let draft;
  try {
    draft = JSON.parse(el('plan').value);
  } catch {
    throw new Error('计划编辑区需要合法的 JSON。');
  }
  if (!draft || Array.isArray(draft) || typeof draft !== 'object') throw new Error('计划须为 JSON 对象。');
  const identity = tabSource();
  if (!identity) throw new Error('请先选择来源。');
  if (!draft.source || draft.source !== identity) {
    throw new Error('计划的 source 须与本标签页来源摘要一致；可先点「绑定到本标签页来源」。');
  }
  const entry = await post('blueprints', draft, identity);
  await refresh();
  if (tab.mode === 'draft') {
    el('plans').value = String(entry.id);
    el('plan-binding').hidden = false;
    el('plan-binding').textContent = `计划 ${entry.id} 已冻结，绑定来源 ${entry.source}；可继续修改后再冻结`;
    // Stay editable: a draft tab is where a colleague iterates on a new source.
    setEditable(true);
    remember();
  } else {
    el('plans').value = String(entry.id);
    await showPlan();
  }
  feedback(`迁移计划 ${entry.id} 已冻结并绑定来源 ${identity.slice(0, 12)}。`);
});

// A write may only run against a plan frozen on this tab's source; selecting a
// foreign plan as a JSON template must not become a rehearsal on the other side.
async function planOnThisSource(id, identity) {
  const plan = await request(`blueprints/${id}`);
  if (plan.source !== identity) {
    throw new Error(`计划 ${id} 绑定来源 ${shortDigest(plan.source)}，与本标签页 ${shortDigest(identity)} 不同。`);
  }
  return plan;
}

action('run', 'click', async () => {
  const id = el('plans').value;
  if (!id) throw new Error('请先冻结本标签页的计划。');
  const identity = tabSource();
  await planOnThisSource(id, identity);
  const run = await post(`blueprints/${id}/rehearse`, {}, identity);
  await refresh();
  el('runs').value = String(run.id);
  el('comparison').replaceChildren();
  await showReceipt();
  feedback(run.receipt.status === 'passed' ? '演练完成。' : '演练已阻塞，详情见凭证。', run.receipt.status !== 'passed');
});

action('seal', 'click', async () => {
  const id = el('runs').value;
  if (!id) throw new Error('请选择通过的演练。');
  await post(`rehearsals/${id}/seal`, {}, tabSource());
  await refresh();
  await showReceipt();
  feedback('候选已封存。');
});

action('compare', 'click', async () => {
  const left = el('runs').value;
  const right = el('compare-to').value;
  if (!left || !right || left === right) throw new Error('请选择两份不同的通过凭证。');
  comparison(await request(`rehearsals/compare?left=${left}&right=${right}`));
});

wireLane(refresh, () => tab.source);
window.addEventListener('hashchange', () => apply().catch(error => feedback(error.message, true)));
refresh().then(apply).catch(error => feedback(error.message, true));
