import {action, el, element, feedback, link, options, post, request} from './http.js';
import {grid} from './panels.js';

const STATUS_LABEL = {
  open: '待生效', committed: '已生效', expired: '已过期',
  stale_generation: '代数失效', stale_predecessor: '前驱失效',
};
const STATUS_CLASS = {
  open: 'good', committed: 'good', expired: 'bad',
  stale_generation: 'bad', stale_predecessor: 'bad',
};
const ACTION_LABEL = {activate: '直接切换', rollback: '回退', approval_commit: '批准生效'};
const short = value => (value || '—').slice(0, 12);

export function wireLane(refresh) {
  let state;
  let approvals = [];

  async function show() {
    const selected = el('lane-select').value;
    state = undefined;
    el('lane-current').replaceChildren();
    el('lane-events').replaceChildren();
    el('approvals').replaceChildren();
    el('approval-detail').replaceChildren();
    if (!selected) {
      options('approval-select', [], r => r.id, r => r.id, '选择批准');
      return;
    }
    const result = await request(`lanes/${selected}`);
    if (el('lane-select').value !== selected) return;
    state = result.lane;
    approvals = result.approvals || [];
    el('lane-current').append(
      element('p', `第 ${state.generation} 代 · 当前镜像 ${state.active}`, 'code'),
      link('下载当前镜像', `/api/lanes/${selected}/image`));
    el('lane-events').append(element('h3', '通道履历'),
      grid(['代数', '操作', '前驱', '结果', '批准'], result.events.map(event => [
        event.generation,
        ACTION_LABEL[event.action] || event.action,
        short(event.before),
        short(event.after),
        event.approval ?? '—',
      ])));
    if (result.truncated) el('lane-events').append(element('p', '显示最近 100 次变化。', 'meta'));
    renderApprovals();
  }

  function renderApprovals() {
    options('approval-select', approvals, r => r.id,
      r => `批准 ${r.id} · ${STATUS_LABEL[r.live_status || r.status]} · 候选 ${short(r.candidate)}`,
      '选择批准');
    const box = el('approvals');
    box.replaceChildren(element('h3', '批准清单（候选与前驱在批准时冻结）'));
    if (!approvals.length) {
      box.append(element('p', '尚无批准。', 'meta'));
      return;
    }
    box.append(grid(
      ['编号', '状态', '批准代数', '批准的前驱', '批准的候选', '剩余秒', '失效原因核对'],
      approvals.map(a => [
        a.id,
        STATUS_LABEL[a.live_status || a.status] || a.status,
        a.lane_generation,
        short(a.predecessor),
        short(a.candidate),
        a.status === 'open' ? a.remaining_seconds : '—',
        explain(a),
      ])));
  }

  function explain(a) {
    const status = a.live_status || a.status;
    if (status === 'open') {
      const pred = a.predecessor_matches === false ? '前驱已变化' : '前驱一致';
      const gen = a.generation_matches === false ? '代数已变化' : '代数一致';
      return `${pred} · ${gen}`;
    }
    if (status === 'committed') return `已在事件 ${a.event ?? '—'} 生效`;
    return STATUS_LABEL[status];
  }

  async function showApprovalDetail() {
    const box = el('approval-detail');
    box.replaceChildren();
    const id = el('approval-select').value;
    if (!id) return;
    const detail = await request(`lanes/${state.name}/approvals/${id}`);
    const badge = element('strong', STATUS_LABEL[detail.live_status || detail.status] || detail.status,
      STATUS_CLASS[detail.live_status || detail.status]);
    box.append(badge,
      element('p', `封存候选：${detail.candidate}`, 'code'),
      element('p', `批准时前驱：${detail.predecessor}`, 'code'),
      element('p', `批准时代数：${detail.lane_generation} · 当前代数：${state.generation}`, 'meta'),
      element('p', `有效期 ${detail.ttl_seconds} 秒 · 到期 ${detail.expires_at} · 剩余 ${detail.remaining_seconds} 秒`, 'meta'),
      element('p', `前驱核对：${detail.predecessor_matches ? '仍与当前指针一致' : '当前指针已不是该前驱'} · `
        + `代数核对：${detail.generation_matches ? '一致' : '已变化'}`, 'meta'));
  }

  action('lane-select', 'change', show);
  action('approval-select', 'change', showApprovalDetail);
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
    try {
      await post(`lanes/${state.name}/${operation}`, {generation: state.generation, ...extra});
      feedback(operation === 'activate' ? '候选已直接切换。' : '前驱镜像已恢复。');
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

  action('request-approval', 'click', async () => {
    if (!state) throw new Error('请先选择通道。');
    const imprint = Number(el('imprint-select').value);
    if (!imprint) throw new Error('请选择封存候选。');
    const ttl = Number(el('approval-ttl').value);
    const approval = await post(`lanes/${state.name}/approvals`,
      {generation: state.generation, imprint, ttl_seconds: ttl});
    feedback(`批准 ${approval.id} 已登记，冻结候选与前驱（第 ${approval.lane_generation} 代），指针未移动。`);
    await show();
    el('approval-select').value = String(approval.id);
    await showApprovalDetail();
  });

  action('commit-approval', 'click', async () => {
    if (!state) throw new Error('请先选择通道。');
    const id = Number(el('approval-select').value);
    if (!id) throw new Error('请选择已登记的批准。');
    try {
      const result = await post(`lanes/${state.name}/approvals/${id}/commit`, {});
      feedback(`批准 ${id} 已生效：第 ${result.lane.generation} 代，当前镜像 ${result.lane.active.slice(0, 12)}…`);
    } catch (error) {
      feedback(`批准 ${id} 未能生效：${error.message}`, true);
    }
    await show();
    el('approval-select').value = String(id);
    await showApprovalDetail();
  });
}
