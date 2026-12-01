import {el, element, feedback, link, post, request} from './http.js';

const short = value => value ? value.slice(0, 12) : '—';
const stamp = value => (value || '').replace('T', ' ').slice(0, 19);

function badge(text, tone) {
  return element('span', text, `badge ${tone || ''}`.trim());
}

export function lineageView(lineage, {activeId} = {}) {
  const wrap = element('div', null, 'chain');
  const steps = lineage.steps || [];
  steps.forEach((step, index) => {
    if (index > 0) wrap.append(element('span', '↑ 前一批', 'chain-arrow'));
    const card = element('button', null, 'chain-card');
    card.type = 'button';
    card.classList.toggle('current', step.delivery === lineage.current);
    card.classList.toggle('active', step.delivery === activeId);
    const head = element('div', null, 'chain-head');
    head.append(badge(`登记 #${step.delivery}`),
      badge(step.same_image ? '同一镜像' : '镜像不同', step.same_image ? 'same' : 'other'),
      step.first ? badge('链首', 'first') : element('span'));
    card.append(head,
      element('p', `${step.title}${step.note ? ` · ${step.note}` : ''}`, 'chain-title'),
      element('code', short(step.digest)),
      element('p', `${stamp(step.created)} · 前一批 ${step.previous ? `#${step.previous}` : '无'}`, 'meta'));
    card.addEventListener('click', () => showDelivery(step.delivery));
    wrap.append(card);
  });
  return wrap;
}

function highlightHistory(id) {
  document.querySelectorAll('#delivery-history .history-row').forEach(row =>
    row.classList.toggle('active', Number(row.dataset.delivery) === id));
}

export async function showDelivery(id) {
  const detail = await request(`deliveries/${id}`);
  renderDeliveryDetail(detail);
  highlightHistory(id);
}

function renderDeliveryDetail(detail) {
  const area = el('delivery-detail');
  area.replaceChildren();
  const entry = detail.delivery;
  const head = element('div', null, 'detail-head');
  head.append(element('h4', `登记 #${entry.id} · ${entry.title}`),
    badge(detail.shared_count > 1 ? `镜像共用 ×${detail.shared_count}` : '独立镜像',
      detail.shared_count > 1 ? 'same' : 'other'));
  area.append(head,
    element('p', entry.note || '无批次备注', 'meta'),
    element('code', entry.digest),
    element('p', `交付时间 ${stamp(entry.created)} · 前一批 ${entry.previous ? `#${entry.previous}` : '无（链首）'}`, 'meta'),
    link('下载该批原始镜像', `/api/cartridges/${entry.digest}/image`),
    element('h5', '来源链（沿 previous 回溯）'),
    lineageView(detail.lineage, {activeId: entry.id}),
    reRegisterForm(entry));
}

function reRegisterForm(entry) {
  const form = element('form', null, 'stack re-register');
  const note = element('input');
  note.type = 'text';
  note.maxLength = 200;
  note.placeholder = '重新登记备注（可选）';
  const button = element('button', '把此批作为新登记重新入链', 'secondary');
  button.type = 'submit';
  form.append(element('label', `以登记 #${entry.id} 的冻结镜像再登记一次`), note, button);
  form.addEventListener('submit', async event => {
    event.preventDefault();
    button.disabled = true;
    try {
      const result = await post('deliveries', {delivery: entry.id, note: note.value});
      window.dispatchEvent(new CustomEvent('deliveries-changed', {detail: result.delivery.id}));
      renderDeliveryDetail(result);
      highlightHistory(result.delivery.id);
      feedback(`已生成登记 #${result.delivery.id}，前一批为 #${entry.id}。`);
    } catch (error) {
      feedback(error.message, true);
    } finally {
      button.disabled = false;
    }
  });
  return form;
}

export async function renderHistory() {
  const area = el('delivery-history');
  const ledger = await request('deliveries');
  area.replaceChildren();
  const shared = new Map(ledger.images.filter(group => group.shared)
    .map(group => [group.digest, group.deliveries]));
  if (!ledger.deliveries.length) {
    area.append(element('p', '尚无交付登记。', 'meta'));
    return;
  }
  for (const entry of ledger.deliveries) {
    const row = element('button', null, 'history-row');
    row.type = 'button';
    row.dataset.delivery = entry.id;
    const mates = shared.get(entry.digest);
    row.append(
      element('span', `#${entry.id}`, 'history-id'),
      element('span', entry.title, 'history-title'),
      element('code', short(entry.digest)),
      badge(mates ? `同镜像 ${mates.length} 批` : '独立', mates ? 'same' : 'other'),
      element('span', entry.previous ? `前批 #${entry.previous}` : '链首', 'meta'),
      element('span', stamp(entry.created), 'meta'));
    row.addEventListener('click', () => showDelivery(entry.id));
    area.append(row);
  }
}

export function clearDetail() {
  el('delivery-detail').replaceChildren();
}
