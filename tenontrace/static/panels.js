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
      ...table.columns.filter(c => c.generated).map(c =>
        meta(`生成列 ${c.name} · ${c.generated.mode === 'stored' ? '存储' : '虚拟'} · ${c.generated.expression || '表达式不可重建'}`)),
      meta(`索引 ${table.indexes.length} 个 · 外键 ${table.foreign_keys.length} 个`),
      ...table.indexes.filter(i => i.partial).map(i =>
        meta(i.predicate
          ? `部分索引 ${i.name} · 谓词 ${i.predicate.all.map(p => `${p.column} ${p.op} ${p.value ?? 'NULL'}`).join(' 且 ')}`
          : `部分索引 ${i.name} · 谓词超出可移植子集`)),
      ...table.foreign_keys.map(ref => meta(`${ref.columns.join(' / ')} → ${ref.parent}（${ref.references.map(v => v || '主键').join(' / ')}）`)),
      inspect, rows);
    el('catalog').append(item);
  }
  const checksum = element('code', record.digest);
  el('cartridge-links').append(link('下载来源快照', `/api/cartridges/${identity}/image`), checksum);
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
  if (proof.guarantees) area.append(guarantees(proof.guarantees));
  if (passed) {
    area.append(meta(`候选 ${short(proof.candidate)}`), grid(['目标表', '行数', '内容指纹'],
      proof.tables.map(t => [t.table, t.rows, short(t.content_sha256)])));
  } else {
    area.append(meta(proof.error.message), element('p', JSON.stringify(proof.error.details), 'code'));
  }
}

const outcomeName = {preserved: '保住', waived: '已放弃', blocked: '阻塞'};

export function guarantees(facts) {
  const wrap = element('div', null, 'guarantees');
  const engine = facts.engine;
  const flags = [];
  if (engine.partial_indexes !== null) flags.push(`部分索引引擎${engine.partial_indexes ? '支持' : '不支持'}`);
  if (engine.generated_columns !== null) flags.push(`生成列引擎${engine.generated_columns ? '支持' : '不支持'}`);
  if (flags.length) wrap.append(meta(flags.join(' · ')));
  for (const table of facts.tables) {
    const entries = [...table.preserved, ...table.waived, ...table.blocked];
    if (!entries.length) continue;
    wrap.append(meta(`保证对账 · ${table.target}`),
      grid(['对象', '保证', '结论', '编码'], entries.map(e => [
        e.object_name, e.guarantee, outcomeName[e.outcome], e.code,
      ])));
  }
  if (facts.accepted_waivings?.length) {
    wrap.append(meta(`已接受放弃：${facts.accepted_waivings.join('、')}（封存前仍会拦截）`));
  }
  return wrap;
}

export function comparison(result) {
  el('comparison').replaceChildren(meta(`来源${result.same_source ? '相同' : '不同'} · 文件字节${result.same_bytes ? '相同' : '不同'}`),
    grid(['目标表', '结论', '左 / 右行数'], result.tables.map(t => [
      t.table, statusName(t.state), `${t.left?.rows ?? '—'} / ${t.right?.rows ?? '—'}`,
    ])));
}
