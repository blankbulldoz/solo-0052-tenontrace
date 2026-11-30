import {action, el, feedback, options, post, request} from './http.js';
import {alignment, catalog, comparison, impact, receipt, statusName} from './panels.js';
import {wireLane} from './lane.js';

let overview;
let currentAlignment = null;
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
  currentAlignment = null;
  el('alignment').replaceChildren();
  el('adjudication-block').hidden = true;
  impact(plan);
  if (copy && plan) {
    el('plan').value = plan.plan_text;
    el('source').value = plan.source;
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

action('source', 'change', () => catalog(el('source').value));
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
action('example-v2', 'click', async () => {
  const sample = await post('example', {revision: 2});
  await refresh();
  await setSource(sample.cartridge.digest);
  el('plan').value = '';
  el('plans').value = '';
  impact(null);
  feedback('第二周快照已登记。选择已冻结计划后可「对齐到当前来源」。');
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
action('realign', 'click', async () => {
  const id = el('plans').value;
  const source = el('source').value;
  if (!id) throw new Error('请选择已冻结计划。');
  if (!source) throw new Error('请选择改名后的新来源。');
  currentAlignment = await post(`blueprints/${id}/realign`, {source});
  alignment(currentAlignment);
  el('adjudication').value = JSON.stringify(
    {title: '', decisions: {}, reclaim: [], discard: [], omit: currentAlignment.report.omit.new_tables}, null, 2);
  el('adjudication-block').hidden = false;
  feedback(currentAlignment.report.status === 'aligned'
    ? '全部条目可确定，可直接冻结对齐版本。'
    : '存在待裁决项，请按相关行与约束证据完成裁决。', currentAlignment.report.status !== 'aligned');
});
action('freeze-aligned', 'click', async () => {
  if (!currentAlignment) throw new Error('请先执行对齐。');
  let payload;
  try {
    payload = JSON.parse(el('adjudication').value);
  } catch {
    throw new Error('裁决编辑区需要合法的 JSON。');
  }
  if (!payload || Array.isArray(payload) || typeof payload !== 'object') throw new Error('裁决须为 JSON 对象。');
  if (!payload.title) delete payload.title;
  const entry = await post(`alignments/${currentAlignment.id}/freeze`, payload);
  await refresh();
  el('plans').value = String(entry.id);
  await showPlan();
  feedback(`对齐版本已冻结为计划 ${entry.id}，可运行演练。`);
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
wireLane(refresh);
refresh().catch(error => feedback(error.message, true));
