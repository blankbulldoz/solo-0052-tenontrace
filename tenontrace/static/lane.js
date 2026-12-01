import {action, el, element, feedback, link, options, post, request} from './http.js';
import {grid} from './panels.js';

const ACTIONS = {activate: '切换', rollback: '回退', rebase: '换来源', restore: '跨代恢复'};
const POLICIES = {lineage: '已批准同源范围', history: '曾经生效顺序'};
const short = string => string ? string.slice(0, 12) : '—';
const meta = text => element('p', text, 'meta');

export function wireLane(refresh) {
  let state;

  async function loadOverview() {
    const overview = await request('workspace');
    options('rebase-source', overview.cartridges, r => r.digest, r => `${r.title} · ${r.digest.slice(0, 12)}`, '选择新来源');
  }
  function renderWindow(result) {
    const area = el('recovery-window');
    area.replaceChildren();
    const windowData = result.window;
    area.append(meta(`窗口口径：${POLICIES[windowData.policy]} · 窗口深度：最近 ${windowData.depth} 代 · `
      + `窗口内代数：${windowData.generations.join('、') || '无'}`));
    area.append(grid(['目标代', '镜像', '来源批次', '进入方式', '同源'], windowData.targets.map(target => [
      target.generation, short(target.image), short(target.lineage),
      ACTIONS[target.action] || target.action, target.same_lineage ? '是' : '否',
    ])));
    if (windowData.rejected.length) {
      area.append(meta('窗口内但按当前口径不可恢复：'));
      area.append(grid(['目标代', '镜像', '来源批次', '原因'], windowData.rejected.map(target => [
        target.generation, short(target.image), short(target.lineage),
        target.reason === 'outside_lineage' ? '另一批来源（同源范围外）' : target.reason,
      ])));
    }
    options('restore-target', windowData.targets, r => r.generation,
      r => `第 ${r.generation} 代 · ${short(r.image)} · ${r.same_lineage ? '同源' : '另一批来源'}`, '窗口内无可用目标');
  }

  function renderEvents(events, truncated) {
    el('lane-events').replaceChildren();
    el('lane-events').append(grid(['代数', '操作', '前驱', '结果', '来源批次', '跨越代数'], events.map(event => {
      let crossed = '—';
      if (event.note && event.note.crossed_generations) {
        crossed = event.note.crossed_generations.join('、');
      } else if (event.action === 'rebase') {
        crossed = `原来源 ${short(event.origin_snapshot)}`;
      }
      return [event.generation, ACTIONS[event.action] || event.action, short(event.before),
              short(event.after), short(event.lineage), crossed];
    })));
    if (truncated) el('lane-events').append(element('p', '显示最近 100 次变化。', 'meta'));
  }

  async function show() {
    await loadOverview();
    const selected = el('lane-select').value;
    state = undefined;
    el('lane-current').replaceChildren();
    el('lane-events').replaceChildren();
    el('recovery-window').replaceChildren();
    el('restore-target').replaceChildren();
    if (!selected) return;
    const result = await request(`lanes/${selected}`);
    if (el('lane-select').value !== selected) return;
    state = result.lane;
    el('lane-current').append(element('p', `第 ${state.generation} 代 · ${state.active}`, 'code'),
      link('下载当前镜像', `/api/lanes/${selected}/image`));
    el('window-depth').value = String(state.window_depth);
    el('window-policy').value = state.window_policy;
    renderWindow(result);
    renderEvents(result.events, result.truncated);
  }

  action('lane-select', 'change', show);
  action('add-lane', 'submit', async () => {
    const source = el('source').value;
    if (!source) throw new Error('请先选择来源。');
    const depth = Number(el('lane-window-depth').value);
    const lane = await post('lanes', {
      name: el('lane-name').value, source,
      window_depth: depth, window_policy: el('lane-window-policy').value,
    });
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
  action('rebase-lane', 'submit', async () => {
    if (!state || state.name !== el('lane-select').value) throw new Error('请先选择通道。');
    const source = el('rebase-source').value;
    if (!source) throw new Error('请选择要改挂的来源批次。');
    try {
      await post(`lanes/${state.name}/rebase`, {generation: state.generation, source});
      feedback('通道已改挂新的来源批次。');
    } catch (error) {
      if (error.code === 'stale_generation') await show();
      throw error;
    }
    await show();
  });
  action('window-config', 'submit', async () => {
    if (!state || state.name !== el('lane-select').value) throw new Error('请先选择通道。');
    const depth = Number(el('window-depth').value);
    await post(`lanes/${state.name}/window`, {
      window_depth: depth, window_policy: el('window-policy').value,
    });
    await show();
    feedback('跨代恢复窗口配置已更新。');
  });
  action('restore-lane', 'submit', async () => {
    if (!state || state.name !== el('lane-select').value) throw new Error('请先选择通道。');
    const target = Number(el('restore-target').value);
    if (!target) throw new Error('请选择窗口内的恢复目标代。');
    try {
      await post(`lanes/${state.name}/restore`, {generation: state.generation, target_generation: target});
      feedback(`已跨代恢复到第 ${target} 代镜像。`);
    } catch (error) {
      if (error.code === 'stale_generation') await show();
      throw error;
    }
    await show();
  });

  loadOverview().catch(error => feedback(error.message, true));
  return {refreshOverview: loadOverview};
}
