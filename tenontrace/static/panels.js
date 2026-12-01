import {el, element, feedback, link, request} from './http.js';

const states = {passed: '通过', blocked: '阻塞', added: '新增', removed: '移除', equal: '相同', changed: '有差异'};
const types = {null: '空值', integer: '整数', real: '实数', text: '文本', blob: '二进制'};
const sizes = [16, 32, 64];

export const statusName = value => states[value] || value;
const short = string => string ? string.slice(0, 12) : '—';
const meta = text => element('p', text, 'meta');

export function grid(headers, rows) {
  const wrap = element('div', null, 'table-wrap');
  const table = element('table');
  const head = element('thead');
  const tr = element('tr');
  for (const name of headers) {
    const th = element('th', name);
    th.scope = 'col';
    tr.append(th);
  }
  head.append(tr);
  const body = element('tbody');
  for (const items of rows) {
    const row = element('tr');
    for (const value of items) row.append(element('td', value));
    body.append(row);
  }
  table.append(head, body);
  wrap.append(table);
  return wrap;
}

function cell([kind, value]) {
  if (value == null) return types[kind] || kind;
  const text = String(value);
  return `${types[kind] || kind} · ${text.length > 60 ? `${text.slice(0, 60)}…` : text}`;
}

export function sampleLink(data) {
  const params = new URLSearchParams({cartridge: data.source, table: data.table, size: String(data.size)});
  if (data.after) params.set('cursor', data.after);
  return `${location.origin}/#${params}`;
}

function viewer(identity, table) {
  const frame = element('div');
  const status = element('p', null, 'meta');
  const linkBox = element('input');
  linkBox.readOnly = true;
  linkBox.className = 'sample-link';
  linkBox.setAttribute('aria-label', '本页样本链接');
  const controls = element('div', null, 'sample-controls');
  const back = element('button', '上一页', 'secondary');
  const forward = element('button', '下一页', 'secondary');
  const sizeBox = element('select');
  const copy = element('button', '复制样本链接', 'secondary');
  back.type = forward.type = copy.type = 'button';
  sizeBox.setAttribute('aria-label', '每页行数');
  for (const size of sizes) sizeBox.append(new Option(`${size} 行/页`, String(size)));
  const rule = meta('排序：按主键逐列，空值 < 数值 < 文本（BINARY）< 二进制；同值再以 typeof 区分整数与实数。游标记录最后一行主键的原值与存储类，下一页严格取其后。');
  controls.append(back, forward, sizeBox, copy);
  const area = element('div', null, 'sample');
  area.append(frame, status, rule, controls, linkBox);
  let page = null;
  let turn = 0;
  let visible = false;
  let loaded = false;

  function settle(busy) {
    back.disabled = busy || !page?.has_previous;
    forward.disabled = busy || !page?.has_more;
    copy.disabled = busy || !page;
    sizeBox.disabled = busy;
  }
  settle(true);

  async function load(cursor = null, size = sizes[0]) {
    if (!visible) return;
    const seq = ++turn;
    settle(true);
    status.textContent = '正在读取样本…';
    try {
      const query = new URLSearchParams({size: String(size)});
      if (cursor) query.set('cursor', cursor);
      const data = await request(`cartridges/${identity}/rows/${encodeURIComponent(table.name)}?${query}`);
      if (seq !== turn) return;
      page = data;
      loaded = true;
      sizeBox.value = String(data.size);
      frame.replaceChildren(grid(data.columns, data.rows.map(row => row.map(cell))));
      const range = data.total === 0 ? '共 0 行' : `第 ${data.start}–${data.end} 行 / 共 ${data.total} 行`;
      status.replaceChildren(element('span', `${range} · 本页 ${data.rows.length} 行`));
      if (data.rows.length) {
        if (data.remaining) status.append(element('span', ` · 后面还有 ${data.remaining} 行`, 'meta'));
        else status.append(element('span', ' · 已到末页', 'notice'));
      }
      for (const notice of data.notices) status.append(element('span', ` ${notice}`, 'notice'));
      linkBox.value = sampleLink(data);
      settle(false);
    } catch (error) {
      if (seq !== turn) return;
      page = null;
      frame.replaceChildren();
      status.textContent = '';
      linkBox.value = '';
      settle(true);
      if (['cursor_source', 'cursor_shape', 'cursor_value', 'page_size'].includes(error.code)) {
        feedback(`${error.message} 已退回这张表的第一页。`, true);
        await load(null, error.code === 'page_size' ? sizes[0] : size);
      } else {
        feedback(error.message, true);
      }
    }
  }

  back.addEventListener('click', () => load(page?.previous ?? null, page?.size));
  forward.addEventListener('click', () => load(page?.next ?? null, page?.size));
  sizeBox.addEventListener('change', () => load(page?.after ?? null, Number(sizeBox.value)));
  copy.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(linkBox.value);
      feedback('样本链接已复制；打开后按链接中的来源和表重新定位到这一页。');
    } catch {
      linkBox.select();
      feedback('无法自动复制，请从链接框中手动复制。', true);
    }
  });

  return {
    area,
    size: sizes[0],
    async show(cursor = null, size = this.size ?? sizes[0]) {
      visible = true;
      this.size = size;
      await load(cursor, size);
    },
    async refresh() {
      if (visible) await load(loaded ? page?.after ?? null : null, page?.size ?? this.size);
    },
    hide() {
      visible = false;
      turn += 1;
    },
  };
}

let catalogTurn = 0;

export async function catalog(identity, focus = null) {
  const turn = ++catalogTurn;
  const board = el('catalog');
  board.replaceChildren();
  el('cartridge-links').replaceChildren();
  if (!identity) return;
  const record = await request(`cartridges/${identity}`);
  // 选来源与打开旧链接可能同时发起：较晚的目录渲染独占画布，避免两份目录叠在一起。
  if (turn !== catalogTurn || el('source').value !== identity) return;
  const viewers = new Map();
  let focused = null;
  for (const table of record.catalog.tables) {
    const item = element('details');
    const sample = viewer(identity, table);
    viewers.set(table.name, sample);
    const match = focus?.table === table.name;
    item.open = match;
    if (match) focused = sample;
    // 旧链接带来的表由下面按游标定位；此时 toggle 事件不应再把它拉回第一页。
    let opened = match;
    item.addEventListener('toggle', () => {
      if (item.open && !opened) {
        opened = true;
        sample.show(null, sample.size);
      } else if (!item.open) {
        sample.hide();
      }
    });
    item.append(element('summary', `${table.name} · ${table.row_count} 行`),
      meta(`主键 ${table.primary_key.join(' / ')}`),
      grid(['列', '声明类型', '必填'], table.columns.map(c => [c.name, c.declared || '未声明', c.not_null ? '是' : '否'])),
      meta(`索引 ${table.indexes.length} 个 · 外键 ${table.foreign_keys.length} 个`),
      ...table.foreign_keys.map(ref => meta(`${ref.columns.join(' / ')} → ${ref.parent}（${ref.references.map(v => v || '主键').join(' / ')}）`)),
      sample.area);
    board.append(item);
  }
  const checksum = element('code', record.digest);
  el('cartridge-links').append(link('下载来源快照', `/api/cartridges/${identity}/image`), checksum);
  if (focused) {
    focused.size = focus.size ?? sizes[0];
    await focused.show(focus.cursor ?? null, focused.size);
    focused.area.closest('details')?.scrollIntoView({block: 'nearest'});
  }
  return {record, viewers, refresh: () => Promise.all([...viewers.values()].map(item => item.refresh()))};
}

export function impact(entry) {
  el('impact').replaceChildren();
  el('plan-state').textContent = entry ? `计划 ${entry.id}` : '待登记';
  if (!entry) return;
  const facts = entry.impact;
  el('impact').append(element('h3', '结构与数据影响'),
    meta(`来源 ${short(entry.source)} · 投影 ${facts.rows_copied} 行 · 舍弃 ${facts.rows_omitted} 行`),
    grid(['来源 → 目标', '行数', '舍弃列', '键投影', '转换列'], facts.tables.map(t => [
      `${t.source} → ${t.target}`, t.rows, t.dropped_columns.join('、') || '—',
      t.key_changes ? '变化' : '保持', t.casts.map(c => c.target).join('、') || '—',
    ])));
  if (facts.omitted.length) el('impact').append(meta(`舍弃表 ${facts.omitted.map(t => `${t.name}（${t.rows} 行）`).join('、')}`));
}

export function receipt(entry, sealed) {
  const area = el('receipt');
  area.replaceChildren();
  el('sealed-download').hidden = !sealed;
  if (sealed) el('sealed-download').href = `/api/imprints/${sealed.id}/image`;
  if (!entry) return;
  const proof = entry.receipt;
  const passed = proof.status === 'passed';
  area.append(element('strong', passed ? '校验通过' : '演练阻塞', passed ? 'good' : 'bad'));
  if (passed) {
    area.append(meta(`候选 ${short(proof.candidate)}`), grid(['目标表', '行数', '内容指纹'],
      proof.tables.map(t => [t.table, t.rows, short(t.content_sha256)])));
  } else {
    area.append(meta(proof.error.message), element('p', JSON.stringify(proof.error.details), 'code'));
  }
}

export function comparison(result) {
  el('comparison').replaceChildren(meta(`来源${result.same_source ? '相同' : '不同'} · 文件字节${result.same_bytes ? '相同' : '不同'}`),
    grid(['目标表', '结论', '左 / 右行数'], result.tables.map(t => [
      t.table, statusName(t.state), `${t.left?.rows ?? '—'} / ${t.right?.rows ?? '—'}`,
    ])));
}
