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

const basisName = {constraint: '受约束保证', observed: '仅样本成立'};
const stateName = {
  guaranteed: '保证', advisory: '亲和提示', unsupported: '无法承接', 'covered_by_key': '由主键覆盖',
  supported: '本批成立', inconclusive: '待复核', contradicted: '已被反例推翻',
};

function keyText(value) {
  return Array.isArray(value) ? value.map(([kind, text]) => `${kind}:${text ?? '∅'}`).join(' / ') : String(value);
}

export function draftPanel(result) {
  const area = el('draft-result');
  area.replaceChildren();
  const reviewNote = result.review
    ? meta(`复核自 ${result.review.prior_source.slice(0, 12)} · 结构相同 · `
      + `确认 ${result.review.confirmed.length} · 推翻 ${result.review.contradicted.length} · `
      + `失效接受 ${result.review.invalidated_accepts.length}`)
    : meta(`结构指纹 ${result.structure.slice(0, 16)}… · 约束建议 `
      + `${result.suggestions.filter(s => s.basis === 'constraint').length} 条 · 归纳建议 `
      + `${result.suggestions.filter(s => s.basis === 'observed').length} 条`);
  area.append(reviewNote);
  if (result.invalidated_accepts.length) {
    area.append(element('p', `跨批失效的已接受规则：${result.invalidated_accepts.join('、')}（已降级为待复核，未改写冻结计划）`, 'bad'));
  }
  const rows = result.suggestions.map(s => {
    const counter = s.counterexamples.length
      ? s.counterexamples.slice(0, 3).map(c => `${keyText(c.source_key)}${c.value != null ? `=${typeof c.value === 'object' ? JSON.stringify(c.value) : c.value}` : ''}`).join('；')
      : '—';
    return [s.table, s.subject || '—', basisName[s.basis], stateName[s.state] || s.state, s.decision, counter];
  });
  area.append(grid(['表', '对象', '依据', '状态', '决定', '反例源键'], rows));
  const use = element('button', '用当前草案填入计划编辑区', 'secondary');
  use.addEventListener('click', () => {
    el('plan').value = JSON.stringify(result.plan, null, 2);
    el('source').value = result.source;
    feedback('草案已填入计划区，确认后可冻结；未接受的歧义不会进入计划。');
  });
  area.append(use);
}
