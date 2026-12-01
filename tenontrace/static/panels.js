import {el, element, feedback, link, request} from './http.js';

const states = {passed: '通过', blocked: '阻塞', added: '新增', removed: '移除', equal: '相同', changed: '有差异'};
const types = {null: '空值', integer: '整数', real: '实数', text: '文本', blob: '二进制'};
const rowStates = {
  identical: '身份延续·未变', key_changed: '身份延续·仅换键', content_changed: '身份延续·原值变化',
  replaced: '行被替换', merged: '汇入合并组',
};

const keyText = key => key.map(([kind, value]) => `${types[kind]}:${value ?? '∅'}`).join(' / ');
const originText = origins => origins.map(o => `${o.source_table}(${o.source_key.map(([, v]) => v).join(',')})`).join('、');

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
  const area = el('comparison');
  area.replaceChildren(meta(`来源${result.same_source ? '相同' : '不同'} · 文件字节${result.same_bytes ? '相同' : '不同'}`),
    grid(['目标表（左 → 右）', '结论', '左 / 右行数'], result.tables.map(t => [
      `${t.left?.table ?? '—'} → ${t.right?.table ?? '—'}`, statusName(t.state),
      `${t.left?.rows ?? '—'} / ${t.right?.rows ?? '—'}`,
    ])));
  for (const table of result.tables) {
    const rows = table.rows;
    if (!rows) continue;
    const detail = element('details');
    const counts = rows.counts;
    detail.append(element('summary',
      `逐行身份对照 · ${table.left.table} → ${table.right.table}`),
      meta(`延续：未变 ${counts.identical} · 换键 ${counts.key_changed} · 原值变化 ${counts.content_changed} · `
        + `替换 ${counts.replaced} · 合并 ${counts.merged} ｜ 无法配对：左 ${counts.unpaired_left} · 右 ${counts.unpaired_right}`));
    if (rows.identities.length) {
      detail.append(meta('可确定的身份延续（按冻结的来源主键配对）'),
        grid(['来源身份', '结论', '左键 → 右键', '共有非键内容'], rows.identities.map(item => [
          `${item.source_table}(${item.source_key.map(([, v]) => v).join(',')})`,
          rowStates[item.state] || item.state,
          `${keyText(item.left_key)} → ${keyText(item.right_key)}`,
          item.body_equal ? '一致' : '已变化',
        ])));
    }
    if (rows.merge_groups.length) {
      detail.append(meta('合并组：多个旧键汇成一个新方案行'),
        grid(['新目标键', '汇入的旧键', '内容指纹'], rows.merge_groups.map(group => [
          keyText(group.target_key), originText(group.origins), group.content_sha256.slice(0, 12),
        ])));
    }
    const leftOnly = rows.unpaired_left.map(item => [`${item.source_table}(${item.source_key.map(([, v]) => v).join(',')})`,
      keyText(item.target_key), item.content_sha256.slice(0, 12)]);
    const rightOnly = rows.unpaired_right.map(item => [originText(item.origins), keyText(item.target_key),
      item.content_sha256.slice(0, 12)]);
    if (leftOnly.length) detail.append(meta('无法配对的旧行（仅左侧）'), grid(['来源身份', '左键', '内容指纹'], leftOnly));
    if (rightOnly.length) detail.append(meta('无法配对的新行（仅右侧）'), grid(['来源身份', '右键', '内容指纹'], rightOnly));
    area.append(detail);
  }
}
