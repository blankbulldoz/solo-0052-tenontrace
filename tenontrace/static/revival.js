import {action, el, element, feedback, options, post, request} from './http.js';

const classNames = {matched: '改键/漂移对照', inserted: '新版插入', deleted: '留档删除'};
const stateNames = {
  recovered: '留档找回', derived: '逆投影推回', supplied: '人工补录',
  missing: '缺证待补', conflict: '冲突留证',
};

function revivalReceipt(entry) {
  const area = el('revival-receipt');
  area.replaceChildren();
  el('revival-download').hidden = true;
  if (!entry || !entry.receipt) return;
  const receipt = entry.receipt;
  const passed = receipt.status === 'passed';
  area.append(element('strong', passed ? '恢复通过' : '恢复阻塞', passed ? 'good' : 'bad'));
  if (!passed) {
    area.append(element('p', receipt.error.message), element('p', JSON.stringify(receipt.error.details), 'code'));
    return;
  }
  el('revival-download').hidden = false;
  el('revival-download').href = `/api/revivals/${entry.id}/image`;
  const counts = receipt.row_classes;
  area.append(element('p',
    `对照 ${counts.matched} 行 · 插入 ${counts.inserted} 行 · 删除 ${counts.deleted} 行 · 冲突 ${receipt.conflicts.length} 处 · 缺证 ${receipt.missing.length} 格`, 'meta'));
  const rows = [];
  for (const table of receipt.details) {
    for (const row of table.rows) {
      const states = [...new Set(row.provenance.map(p => stateNames[p.state] || p.state))].join('、');
      rows.push([table.table, classNames[row.class], JSON.stringify(row.old_key ?? row.new_key), states]);
    }
  }
  const grid = element('div', null, 'table-wrap');
  const tableEl = element('table');
  tableEl.append(element('thead'));
  const head = element('tr');
  for (const h of ['旧表', '分类', '键', '单元格来源']) head.append(element('th', h));
  tableEl.querySelector('thead').append(head);
  const body = element('tbody');
  for (const cells of rows) {
    const tr = element('tr');
    for (const value of cells) tr.append(element('td', value));
    body.append(tr);
  }
  tableEl.append(body);
  grid.append(tableEl);
  area.append(grid);
}

export function wireRevival(refresh) {
  action('register-revival', 'click', async () => {
    let draft;
    try {
      draft = JSON.parse(el('revival-plan').value);
    } catch {
      throw new Error('恢复计划需要合法 JSON。');
    }
    const entry = await post('revivals', draft);
    await refresh();
    el('revival-select').value = String(entry.id);
    feedback('恢复计划已登记，可执行恢复。');
  });
  action('run-revival', 'click', async () => {
    const id = el('revival-select').value;
    if (!id) throw new Error('请选择恢复记录。');
    const entry = await post(`revivals/${id}/run`);
    await refresh();
    el('revival-select').value = String(entry.id);
    revivalReceipt(entry);
    feedback(entry.receipt.status === 'passed' ? '旧形状库已恢复。' : '恢复被阻塞，详见凭证。',
      entry.receipt.status !== 'passed');
  });
  el('revival-select').addEventListener('change', async () => {
    const id = el('revival-select').value;
    revivalReceipt(id ? await request(`revivals/${id}`) : null);
  });
}

export function renderRevivalOptions(overview) {
  options(el('revival-select'), overview.revivals, r => r.id,
    r => `${r.id} · ${r.title} · ${r.status || '待执行'}`, '选择恢复记录');
}
