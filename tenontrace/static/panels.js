import {el, element, feedback, link, post, request} from './http.js';

const states = {passed: '通过', blocked: '阻塞', added: '新增', removed: '移除', equal: '相同', changed: '有差异'};
const types = {null: '空值', integer: '整数', real: '实数', text: '文本', blob: '二进制'};
const outcomes = {kept: '保留原值', converted: '发生转换', literal: '字面值'};
const kindName = kind => types[kind.toLowerCase()] || kind;

export const statusName = value => states[value] || value;
const short = string => string ? string.slice(0, 12) : '—';
const meta = text => element('p', text, 'meta');
const typed = ([kind, value]) => value == null ? types[kind] : `${types[kind]} · ${value.length > 60 ? `${value.slice(0, 60)}…` : value}`;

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
    projection(entry.id, area);
  } else {
    area.append(meta(proof.error.message), element('p', JSON.stringify(proof.error.details), 'code'));
  }
}

async function projection(id, area) {
  let document;
  try {
    document = await request(`rehearsals/${id}/projection`);
  } catch (error) {
    feedback(error.message, true);
    return;
  }
  const cover = document.coverage;
  const box = element('div', null, 'evidence');
  const ruleText = element('p',
    `覆盖：${cover.composite_key_tables} 张复合键表 · 抽核 ${cover.selected_rows}/${cover.source_rows} 行 · `
    + `空值 ${cover.null_cells} 格 · BLOB ${cover.blob_cells} 格 · 转换 ${cover.converted_cells} 格 · `
    + `保留 ${cover.kept_cells} 格 · 字面值 ${cover.literal_cells} 格`, 'meta');
  box.append(element('h3', '投影证据 · 原值到候选值'),
    meta(document.selection), ruleText,
    meta(`覆盖情形：${cover.cases.join('、')}`),
    meta(`证据摘要 ${document.projection_sha256}`));
  const download = link('下载投影证据 JSON', `/api/rehearsals/${id}/projection/download`);
  const recheck = element('button', '独立复核选中的行', 'secondary');
  const recheckResult = element('div', null, 'recheck');
  recheck.addEventListener('click', async () => {
    recheck.disabled = true;
    try {
      const result = await post(`rehearsals/${id}/projection/verify`);
      recheckResult.replaceChildren(meta(
        result.status === 'matched'
          ? `复核一致：重开源库与候选库，逐格核对 ${result.checked_rows} 行 ${result.checked_cells} 个单元格，无差异。`
          : `复核发现 ${result.mismatches.length} 处差异。`,
      ), element('p', JSON.stringify(result.mismatches, null, 2), 'code'));
      recheckResult.querySelector('.meta').classList.toggle('good', result.status === 'matched');
      recheckResult.querySelector('.meta').classList.toggle('bad', result.status !== 'matched');
    } catch (error) {
      feedback(error.message, true);
    } finally {
      recheck.disabled = false;
    }
  });
  const actions = element('div', null, 'actions');
  actions.append(download, recheck);
  box.append(actions, recheckResult);
  for (const section of document.tables) {
    box.append(meta(`${section.source} → ${section.target} · 复合键 ${section.source_key_columns.join(' / ')} · `
      + `抽核 ${section.selected_rows}/${section.source_rows} 行`));
    for (const row of section.rows) {
      box.append(meta(`来源键 ${row.source_key.map(typed).join(' / ')}`),
        grid(['目标列', '类型', '规则', '原值', '候选值', '结论'], row.cells.map(cell => [
          cell.target, kindName(cell.kind),
          'literal' in cell.rule ? `字面值 ${cell.rule.literal ?? '空值'}` : `${cell.rule.column} · ${cell.rule.cast}`,
          cell.origin ? typed(cell.origin) : '—',
          typed(cell.candidate),
          outcomes[cell.outcome],
        ])));
    }
  }
  area.append(box);
}

export function comparison(result) {
  el('comparison').replaceChildren(meta(`来源${result.same_source ? '相同' : '不同'} · 文件字节${result.same_bytes ? '相同' : '不同'}`),
    grid(['目标表', '结论', '左 / 右行数'], result.tables.map(t => [
      t.table, statusName(t.state), `${t.left?.rows ?? '—'} / ${t.right?.rows ?? '—'}`,
    ])));
}
