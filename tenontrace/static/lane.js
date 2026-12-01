import {action, el, element, feedback, link, post, request} from './http.js';
import {grid} from './panels.js';

const OPERATIONS = {activate: '切换', rollback: '回退', rebind: '换绑'};

export function wireLane(refresh) {
  let state;
  async function show() {
    const selected = el('lane-select').value;
    state = undefined;
    el('lane-current').replaceChildren();
    el('lane-events').replaceChildren();
    if (!selected) return;
    const result = await request(`lanes/${selected}`);
    if (el('lane-select').value !== selected) return;
    state = result.lane;
    const evidence = state.evidence == null
      ? '原始来源（未登记封存）'
      : `封存 ${state.evidence} · 镜像 ${state.evidence_checksum.slice(0, 12)} · 证书 ${state.evidence_certificate_sha256.slice(0, 12)}`;
    el('lane-current').append(element('p', `第 ${state.generation} 代 · ${state.active}`, 'code'),
      element('p', `审核依据：${evidence}`, 'meta'),
      link('下载当前镜像', `/api/lanes/${selected}/image`));
    el('lane-events').append(grid(['代数', '操作', '前驱镜像', '结果镜像', '前驱依据', '结果依据'], result.events.map(event => [
      event.generation,
      event.rebound ? OPERATIONS.rebind : event.action === 'activate' ? OPERATIONS.activate : OPERATIONS.rollback,
      event.before.slice(0, 12), event.after.slice(0, 12),
      event.evidence_before == null ? '—' : String(event.evidence_before),
      event.evidence_after == null ? '—' : String(event.evidence_after),
    ])));
    if (result.truncated) el('lane-events').append(element('p', '显示最近 100 次变化。', 'meta'));
  }
  action('lane-select', 'change', show);
  action('add-lane', 'submit', async () => {
    const source = el('source').value;
    if (!source) throw new Error('请先选择来源。');
    const lane = await post('lanes', {name: el('lane-name').value, source});
    await refresh();
    el('lane-select').value = lane.name;
    await show();
    feedback('通道已开通。');
  });
  async function change(operation, extra) {
    if (!state || state.name !== el('lane-select').value) throw new Error('请先选择通道。');
    let result;
    try {
      result = await post(`lanes/${state.name}/${operation}`, {generation: state.generation, ...extra});
    } catch (error) {
      if (error.code === 'stale_generation') await show();
      throw error;
    }
    if (operation === 'rollback') feedback('前驱镜像已恢复。');
    else if (result.rebound) feedback('审批依据已换绑，镜像文件未改变。');
    else feedback('候选已切换。');
    await show();
  }
  action('activate', 'click', async () => {
    const imprint = Number(el('imprint-select').value);
    if (!imprint) throw new Error('请选择封存候选。');
    await change('activate', {imprint});
  });
  action('rollback', 'click', () => change('rollback', {}));
}
