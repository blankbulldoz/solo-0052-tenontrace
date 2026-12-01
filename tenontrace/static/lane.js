import {action, el, element, feedback, link, post, request} from './http.js';
import {grid} from './panels.js';

export function wireLane(refresh, identityOf = () => null) {
  let state;
  let turn = 0;
  async function show() {
    const selected = el('lane-select').value;
    const ticket = ++turn;
    state = undefined;
    el('lane-current').replaceChildren();
    el('lane-events').replaceChildren();
    if (!selected) return;
    const result = await request(`lanes/${selected}`);
    // A late answer for a previously selected lane must not paint over the
    // current one, and must not become the state the next write is based on.
    if (ticket !== turn || el('lane-select').value !== selected) return;
    state = result.lane;
    el('lane-current').append(element('p', `第 ${state.generation} 代 · ${state.active}`, 'code'),
      link('下载当前镜像', `/api/lanes/${selected}/image`));
    el('lane-events').append(grid(['代数', '操作', '前驱', '结果'], result.events.map(event => [
      event.generation, event.action === 'activate' ? '切换' : '回退', event.before.slice(0, 12), event.after.slice(0, 12),
    ])));
    if (result.truncated) el('lane-events').append(element('p', '显示最近 100 次变化。', 'meta'));
  }
  action('lane-select', 'change', show);
  action('add-lane', 'submit', async () => {
    const source = el('source').value;
    if (!source) throw new Error('请先选择来源。');
    const lane = await post('lanes', {name: el('lane-name').value, source}, identityOf());
    await refresh();
    el('lane-select').value = lane.name;
    await show();
    feedback('通道已开通。');
  });
  async function change(operation, extra) {
    if (!state || state.name !== el('lane-select').value) throw new Error('请先选择通道。');
    try {
      await post(`lanes/${state.name}/${operation}`, {generation: state.generation, ...extra});
      feedback(operation === 'activate' ? '候选已切换。' : '前驱镜像已恢复。');
    } catch (error) {
      if (error.code === 'stale_generation') await show();
      throw error;
    }
    await show();
  }
  action('activate', 'click', async () => {
    const imprint = Number(el('imprint-select').value);
    if (!imprint) throw new Error('请选择封存候选。');
    await change('activate', {imprint});
  });
  action('rollback', 'click', () => change('rollback', {}));
}
