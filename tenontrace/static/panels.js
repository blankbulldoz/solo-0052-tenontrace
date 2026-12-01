import {el, element, feedback, link, request} from './http.js';

const states = {passed: '通过', blocked: '阻塞', added: '新增', removed: '移除', equal: '相同', changed: '有差异'};
const types = {null: '空值', integer: '整数', real: '实数', text: '文本', blob: '二进制'};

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

export async function catalog(identity) {
  el('catalog').replaceChildren();
  el('cartridge-links').replaceChildren();
  if (!identity) return;
  const record = await request(`cartridges/${identity}`);
  if (el('source').value !== identity) return;
  for (const table of record.catalog.tables) {
    const item = element('details');
    const rows = element('div');
    const inspect = element('button', '查看前 16 行', 'secondary');
    inspect.addEventListener('click', async () => {
      inspect.disabled = true;
      try {
        const data = await request(`cartridges/${identity}/rows/${table.name}`);
        rows.replaceChildren(grid(data.columns, data.rows.map(row => row.map(([kind, value]) => {
          if (value == null) return types[kind];
          return `${types[kind]} · ${value.length > 60 ? `${value.slice(0, 60)}…` : value}`;
        }))));
      } catch (error) {
        feedback(error.message, true);
      } finally {
        inspect.disabled = false;
      }
    });
    item.append(element('summary', `${table.name} · ${table.row_count} 行`),
      meta(`主键 ${table.primary_key.join(' / ')}`),
      grid(['列', '声明类型', '必填'], table.columns.map(c => [c.name, c.declared || '未声明', c.not_null ? '是' : '否'])),
      meta(`索引 ${table.indexes.length} 个 · 外键 ${table.foreign_keys.length} 个`),
      ...table.foreign_keys.map(ref => meta(`${ref.columns.join(' / ')} → ${ref.parent}（${ref.references.map(v => v || '主键').join(' / ')}）`)),
      inspect, rows);
    el('catalog').append(item);
  }
  const checksum = element('code', record.digest);
  el('cartridge-links').append(link('下载来源快照', `/api/cartridges/${identity}/image`), checksum);
}

export function impact(entry, budget, handlers = {}) {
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
  if (facts.losses) el('impact').append(lossesView(entry, facts.losses, budget, handlers));
}

const ruleText = rule => 'null' in rule ? `${rule.column} ${rule.null ? '为空' : '非空'}` : `${rule.column} = ${rule.equals}`;

function lossesView(entry, losses, budget, handlers) {
  const wrap = element('div');
  wrap.append(element('h3', '损失核算'),
    meta(`字段值损失 ${losses.totals.field_values} · 关系行损失 ${losses.totals.rows}` +
      (budget ? ` · 预算版本 ${short(budget.digest)}` : ' · 未设定预算，仅核算不限制')),
    grid(['来源 → 目标', '字段值损失', '关系行损失', '规则命中'], losses.cells.map(cell => [
      cell.omitted ? `${cell.source}（舍弃）` : `${cell.source} → ${cell.target}`,
      cell.field_values, cell.rows,
      cell.rules.map(rule => `${ruleText(rule)}：${rule.hits}`).join('、') || '—',
    ])));
  if (budget) {
    const caps = budget.document;
    const over = [];
    for (const cell of losses.cells) {
      if (cell.field_values > caps.cell.field_values || cell.rows > caps.cell.rows) over.push(`炉格层 ${cell.source} 超额`);
    }
    if (losses.totals.field_values > caps.plan.field_values || losses.totals.rows > caps.plan.rows) over.push('整份计划层超额');
    wrap.append(element('p', over.length ? over.join('；') : '两层预算内。', over.length ? 'bad' : 'good'));
  }
  if (losses.totals.field_values || losses.totals.rows) {
    const version = budget ? budget.digest : '';
    const confirmed = (entry.approvals || []).some(item => item.budget === version);
    const button = element('button', confirmed ? '损失已确认' : '确认此计划的损失', confirmed ? 'secondary' : undefined);
    button.type = 'button';
    button.disabled = confirmed;
    if (!confirmed) button.addEventListener('click', () => handlers.approve(entry.id));
    wrap.append(element('p', confirmed ? `已按当前预算版本确认，来源、方案或预算变化后须重新核对。` : '含损失的计划须确认一次后才能封存。', 'meta'), button);
  }
  return wrap;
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
  if (proof.losses) {
    const version = proof.budget ? `预算版本 ${short(proof.budget.digest)}` : '未设定预算';
    area.append(meta(`${version} · 字段值损失 ${proof.losses.totals.field_values} · 关系行损失 ${proof.losses.totals.rows}`));
  }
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
