import {action, el, element, feedback, link, options, post, request} from './http.js';
import {grid} from './panels.js';

export function wireWindows(refresh) {
  let state;

  async function show() {
    const selected = el('window-select').value;
    state = undefined;
    el('window-current').replaceChildren();
    el('window-ledger').replaceChildren();
    if (!selected) return;
    const result = await request(`windows/${selected}`);
    if (el('window-select').value !== selected) return;
    state = result.window;
    const closed = state.status === 'closed';
    el('window-current').append(
      element('p', `${closed ? '已关闭' : '开启中'} · 第 ${state.generation} 代 · 提交序号 ${state.sequence}`, 'code'),
      link('下载工作/审计镜像', `/api/windows/${selected}/image?kind=working`));
    if (closed) {
      el('window-current').append(link('下载退出后的干净目标库', `/api/windows/${selected}/image?kind=clean`));
    }
    el('window-ledger').append(
      grid(['序号', '代数', '侧别', '操作', '表', '主键'], result.ledger.map(row => [
        row.sequence, row.generation, row.side === 'legacy' ? '旧程序' : '新程序',
        row.action === 'upsert' ? '写入' : '删除', row.target_table, row.row_key.slice(0, 24),
      ])));
    if (result.quarantine.length) {
      el('window-ledger').append(
        element('h3', `隔离归宿（${result.quarantine.length}）`),
        grid(['序号', '侧别', '表', '原因'], result.quarantine.map(row => [
          row.sequence, row.side === 'legacy' ? '旧程序' : '新程序', row.target_table, row.reason,
        ])));
    }
    el('legacy-write').disabled = el('new-write').disabled = el('window-close').disabled = closed;
  }

  action('window-select', 'change', show);

  action('open-window', 'submit', async () => {
    const blueprint = Number(el('plans').value);
    const imprint = Number(el('imprint-select-window').value);
    if (!blueprint || !imprint) throw new Error('请先选择已冻结计划和对应的封存凭证。');
    const window = await post('windows', {
      name: el('window-name').value || 'cutover', blueprint, imprint,
    });
    await refresh();
    el('window-select').value = window.name;
    await show();
    feedback('兼容窗口已开启，两套写接口均可提交。');
  });

  function payloadFromForm() {
    let fields;
    try {
      fields = JSON.parse(el('window-fields').value);
    } catch {
      throw new Error('字段区需要合法 JSON。');
    }
    const key = JSON.parse(el('window-key').value);
    return {action: el('window-action').value, table: el('window-table').value, key, fields};
  }

  async function write(side) {
    if (!state) throw new Error('请先选择窗口。');
    const payload = payloadFromForm();
    try {
      const result = await post(`windows/${state.name}/${side}`, payload);
      if (result.quarantined) feedback('该值无法对译，已转入隔离归宿，目标行未改动。', true);
      else feedback(`提交成功：第 ${result.generation} 代，序号 ${result.sequence}。`);
    } catch (error) {
      if (error.code === 'stale_generation') await show();
      throw error;
    }
    await show();
  }

  action('legacy-write', 'click', () => write('legacy'));
  action('new-write', 'click', () => write('new'));
  action('window-close', 'click', async () => {
    if (!state) throw new Error('请先选择窗口。');
    const result = await post(`windows/${state.name}/close`, {});
    await show();
    feedback(`窗口已关闭，干净目标库 ${result.clean_image.slice(0, 16)}… 通过外键与投影合同复验。`);
  });

  return {show};
}

export function windowOptions(overview) {
  options('window-select', overview.windows, r => r.name, r =>
    `${r.name} · ${r.status === 'closed' ? '已关闭' : `第 ${r.generation} 代`}`, '选择兼容窗口');
  options('imprint-select-window', overview.imprints, r => r.id,
    r => `封存 ${r.id} · ${r.checksum.slice(0, 12)}`, '选择封存凭证');
}
