import {action, el, feedback, options, post, request} from './http.js';
import {aliasResult, aliases, catalog, comparison, impact, receipt, statusName} from './panels.js';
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

let planId = '';
async function showPlan({copy = false} = {}) {
  const id = el('plans').value;
  const plan = id ? await request(`blueprints/${id}`) : null;
  if (el('plans').value !== id) return;
  planId = id;
  impact(plan);
  aliases(plan);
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
action('alias-ask', 'submit', async () => {
  if (!planId) throw new Error('请选择已冻结计划作为这代的依据。');
  aliasResult(await request(aliasQuery(planId, 'alias-target', 'alias-fields', 'alias-value')));
});
action('alias-retire', 'submit', async () => {
  if (!planId) throw new Error('请选择已冻结计划。');
  const target = el('retire-target').value.trim();
  const fields = el('retire-fields').value.split(',').map(v => v.trim()).filter(Boolean);
  const value = el('retire-value').value.split(',').map(v => v.trim());
  if (!target || !fields.length || value.some(v => v === '')) throw new Error('请按列数与列值填写撤销的旧键。');
  await post(`blueprints/${planId}/aliases/retire`, {target, fields, value, reason: el('retire-reason').value.trim()});
  await showPlan();
  feedback('等价键已撤销，计划登记进入新代数。');
});
action('compare', 'click', async () => {
  const left = el('runs').value;
  const right = el('compare-to').value;
  if (!left || !right || left === right) throw new Error('请选择两份不同的通过凭证。');
  comparison(await request(`rehearsals/compare?left=${left}&right=${right}`));
});
function aliasQuery(id, targetId, fieldsId, valueId) {
  const target = el(targetId).value.trim();
  const fields = el(fieldsId).value.split(',').map(v => v.trim()).filter(Boolean);
  const value = el(valueId).value.split(',').map(v => v.trim()).filter(Boolean);
  if (!target || !fields.length || value.length !== fields.length) throw new Error('请按键列数给出完整的旧键值。');
  const query = new URLSearchParams({target});
  for (const field of fields) query.append('fields', field);
  query.append('value', value.join(','));
  return `blueprints/${id}/aliases/resolve?${query}`;
}
wireLane(refresh);
refresh().catch(error => feedback(error.message, true));
