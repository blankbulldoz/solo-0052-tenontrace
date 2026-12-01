import {action, el, feedback, options, post, request} from './http.js';
import {catalog, comparison, derivation, impact, receipt, statusName} from './panels.js';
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
  el('derive-report').replaceChildren();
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
action('derive', 'click', async () => {
  const id = el('plans').value;
  if (!id) throw new Error('请选择要派生的已冻结计划。');
  const text = el('derive-edits').value.trim();
  let edits = [];
  if (text) {
    try {
      edits = JSON.parse(text);
    } catch {
      throw new Error('派生调整区需要合法的 JSON 清单。');
    }
    if (!Array.isArray(edits)) throw new Error('派生调整须为 JSON 数组。');
  }
  try {
    const result = await post(`blueprints/${id}/derive`, {edits});
    await refresh();
    el('plans').value = String(result.blueprint.id);
    await showPlan();
    derivation(result.report, null);
    feedback(`已派生并冻结为计划 ${result.blueprint.id}，沿用与待确认项见派生报告。`);
  } catch (error) {
    if (error.details && error.details.report) {
      derivation(error.details.report, error.message);
      feedback(error.message, true);
      return;
    }
    throw error;
  }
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
wireLane(refresh);
refresh().catch(error => feedback(error.message, true));
