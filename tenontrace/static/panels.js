import {el, element, feedback, link, request} from './http.js';

const states = {passed: '通过', blocked: '阻塞', added: '新增', removed: '移除', equal: '相同', changed: '有差异'};
const types = {null: '空值', integer: '整数', real: '实数', text: '文本', blob: '二进制'};

export const statusName = value => states[value] || value;
export const shortDigest = value => (value ? value.slice(0, 12) : '—');
const meta = text => element('p', text, 'meta');
const isObject = value => Boolean(value) && typeof value === 'object' && !Array.isArray(value);

export function sourceName(record, identity) {
  if (record && record.title) return record.title;
  return identity ? `来源 ${shortDigest(identity)}` : '来源未定';
}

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

// `current` closes over the identity scope that requested this catalogue. A late
// response that belongs to a source the tab no longer shows is dropped whole,
// so columns and rows from two sources can never be stitched into one panel.
export async function catalog(identity, current = () => true) {
  el('catalog').replaceChildren();
  el('cartridge-links').replaceChildren();
  if (!identity) return;
  const record = await request(`cartridges/${identity}`);
  if (!current()) return;
  const list = document.createDocumentFragment();
  for (const table of record.catalog.tables) {
    const item = element('details');
    const rows = element('div');
    const inspect = element('button', '查看前 16 行', 'secondary');
    inspect.addEventListener('click', async () => {
      inspect.disabled = true;
      try {
        const data = await request(`cartridges/${identity}/rows/${table.name}`);
        if (!current() || !item.isConnected) return;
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
    list.append(item);
  }
  const links = document.createDocumentFragment();
  links.append(link('下载来源快照', `/api/cartridges/${identity}/image`), element('code', identity));
  if (!current()) return;
  el('catalog').append(list);
  el('cartridge-links').append(links);
}

export function impact(entry) {
  el('impact').replaceChildren();
  if (entry) {
    el('plan-state').textContent = `计划 ${entry.id} · 来源 ${shortDigest(entry.source)}`;
  }
  if (!entry) {
    el('plan-state').textContent = '待登记';
    return;
  }
  const facts = entry.impact;
  el('impact').append(element('h3', '结构与数据影响'),
    meta(`计划 ${entry.id} · 来源 ${shortDigest(entry.source)} · 投影 ${facts.rows_copied} 行 · 舍弃 ${facts.rows_omitted} 行`),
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
  const origin = entry.source_title || sourceName(null, entry.source || proof.source);
  area.append(element('strong', passed ? '校验通过' : '演练阻塞', passed ? 'good' : 'bad'),
    meta(`计划 ${entry.blueprint} · 来源「${origin}」${shortDigest(entry.source || proof.source)}`));
  if (passed) {
    area.append(meta(`候选 ${shortDigest(proof.candidate)}`), grid(['目标表', '行数', '内容指纹'],
      proof.tables.map(t => [t.table, t.rows, shortDigest(t.content_sha256)])));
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

// Rewrite only the `source` member of a draft so a plan template is explicitly
// re-identified to the new source this tab is bound to.
export function rebindDraft(text, identity) {
  if (!identity) return {text, rebound: false};
  let draft;
  try {
    draft = JSON.parse(text);
  } catch {
    return {text, rebound: false};
  }
  if (!isObject(draft) || !('source' in draft) || draft.source === identity) return {text, rebound: false};
  draft.source = identity;
  return {text: JSON.stringify(draft, null, 2), rebound: true};
}
