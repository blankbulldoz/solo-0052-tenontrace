import {action, el, feedback, options, post, request} from './http.js';
import {catalog, comparison, impact, receipt, statusName} from './panels.js';
import {wireLane} from './lane.js';

let overview;
let refreshNumber = 0;
async function refresh() {
  const turn = ++refreshNumber;
  const result = await request('workspace');
  if (turn !== refreshNumber) return;
  overview = result;
  el('source-count').textContent = overview.cartridges.length === 100 ? '100+' : String(overview.cartridges.length);
  options('source', overview.cartridges, r => r.digest, r => `${r.title} · ${r.total_rows} 行`, '选择来源');
  options('plans', overview.blueprints, r => r.id, r => `${r.id} · ${r.title}`, '选择计划');
  options('runs', overview.rehearsals, r => r.id, r => `${r.id} · 计划 ${r.blueprint} · ${statusName(r.status)}`, '选择凭证');
  options('compare-to', overview.rehearsals.filter(r => r.status === 'passed'), r => r.id, r => `凭证 ${r.id}`, '选择对照凭证');
  options('lane-select', overview.lanes, r => r.name, r => r.name, '选择通道');
  options('imprint-select', overview.imprints, r => r.id, r => `封存 ${r.id} · ${r.checksum.slice(0, 12)}`, '选择候选');
}

async function showPlan({copy = false} = {}) {
  const id = el('plans').value;
  const plan = id ? await request(`blueprints/${id}`) : null;
  if (el('plans').value !== id) return;
  impact(plan);
  if (copy && plan) {
    el('plan').value = plan.plan_text;
    el('source').value = plan.source;
    clearLocation();
    await catalog(el('source').value);
  }
}

async function showReceipt() {
  const id = el('runs').value;
  const current = id ? await request(`rehearsals/${id}`) : null;
  if (el('runs').value === id) receipt(current, current && overview.imprints.find(r => r.rehearsal === current.id));
}

async function setSource(identity) {
  el('source').value = identity;
  await catalog(identity);
}

// 样本链接里同时带着来源摘要和表名，因此打开它不依赖页面当前选中了哪份来源。
export function parseSample(hash = location.hash) {
  const params = new URLSearchParams(hash.replace(/^#/, ''));
  const cartridge = params.get('cartridge');
  const table = params.get('table');
  if (!cartridge || !table) return null;
  const size = Number(params.get('size'));
  return {
    cartridge,
    table,
    size: Number.isInteger(size) && size > 0 ? size : undefined,
    cursor: params.get('cursor') || null,
  };
}

function clearLocation() {
  if (location.hash) history.replaceState(null, '', location.pathname + location.search);
}

async function ensureSource(identity) {
  const select = el('source');
  const known = overview?.cartridges.some(entry => entry.digest === identity);
  if (!known) {
    const record = await request(`cartridges/${identity}`);
    if (!Array.from(select.options).some(option => option.value === identity)) {
      select.append(new Option(`${record.title} · ${record.catalog.total_rows} 行`, identity));
    }
  }
  select.value = identity;
}

async function openSample(sample) {
  if (!sample) return;
  try {
    await ensureSource(sample.cartridge);
  } catch (error) {
    throw new Error(`链接指向的来源不在当前控制库中（${sample.cartridge.slice(0, 12)}）；没有改用页面当前选中的来源：${error.message}`);
  }
  const opened = await catalog(sample.cartridge, {table: sample.table, cursor: sample.cursor, size: sample.size});
  if (!opened) return;
  if (!opened.viewers.has(sample.table)) {
    feedback(`链接里的表 ${sample.table} 不属于来源 ${sample.cartridge.slice(0, 12)}；目录已按链接来源展开。`, true);
  }
}

action('source', 'change', async () => {
  clearLocation();
  await catalog(el('source').value);
});
action('plans', 'change', () => showPlan({copy: true}));
action('runs', 'change', async () => {
  el('comparison').replaceChildren();
  await showReceipt();
});
action('example', 'click', async () => {
  const sample = await post('example');
  await refresh();
  await setSource(sample.cartridge.digest);
  el('plan').value = JSON.stringify(sample.blueprint, null, 2);
  el('plans').value = '';
  impact(null);
  feedback('锭样来源与计划草稿已载入。');
});
action('upload', 'submit', async () => {
  const file = el('snapshot').files[0];
  if (!file) throw new Error('请选择 SQLite 文件。');
  const stored = await request('cartridges', {method: 'POST', headers: {'Content-Type': 'application/vnd.sqlite3'}, body: file});
  await refresh();
  await setSource(stored.digest);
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
  if (!draft.source || draft.source !== el('source').value) throw new Error('计划的 source 须与当前来源摘要一致。');
  const entry = await request('blueprints', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: el('plan').value});
  await refresh();
  el('plans').value = String(entry.id);
  await showPlan();
  feedback('迁移计划已冻结。');
});
action('run', 'click', async () => {
  const id = el('plans').value;
  if (!id) throw new Error('请选择已冻结计划。');
  const run = await post(`blueprints/${id}/rehearse`);
  await refresh();
  el('runs').value = String(run.id);
  el('comparison').replaceChildren();
  await showReceipt();
  feedback(run.receipt.status === 'passed' ? '演练完成。' : '演练已阻塞，详情见凭证。', run.receipt.status !== 'passed');
});
action('seal', 'click', async () => {
  const id = el('runs').value;
  if (!id) throw new Error('请选择通过的演练。');
  await post(`rehearsals/${id}/seal`);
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

window.addEventListener('hashchange', () => {
  const sample = parseSample();
  if (sample) openSample(sample).catch(error => feedback(error.message, true));
});

wireLane(refresh);
(async () => {
  await refresh();
  const sample = parseSample();
  if (sample) await openSample(sample);
})().catch(error => feedback(error.message, true));
