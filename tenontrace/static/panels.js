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
  const lineage = entry.plan.lineage;
  if (lineage) {
    const renames = Object.entries(lineage.renames)
      .flatMap(([table, map]) => Object.entries(map).map(([oldName, newName]) => `${table}.${oldName}→${newName}`));
    el('impact').append(meta(`由计划 ${lineage.from_blueprint} 对齐而来 · 改名 ${renames.join('、') || '无'} · ` +
      `显式保留 ${lineage.reclaimed.length} 项 · 显式舍弃 ${lineage.discarded.length} 项`));
  }
}

const columnStates = {exact: '同名沿用', renamed: '自动改名', decided: '裁决改名', ambiguous: '歧义待裁决', missing: '无等价候选', literal: '字面值'};
const itemKinds = {ambiguous_column: '歧义列', missing_column: '无候选列', failed_evidence: '规则证据不足',
  unsupported_key: '键证据不足', unsupported_foreign: '外键证据不足', new_table: '新来源新表'};
const cellText = ([kind, value]) => value == null ? types[kind] : `${types[kind]} · ${String(value).slice(0, 40)}`;

export function alignment(record) {
  const area = el('alignment');
  area.replaceChildren();
  if (!record) return;
  const report = record.report;
  area.append(element('h3', '来源对齐报告'),
    meta(`基准计划 ${report.blueprint} · 新来源 ${short(report.source)} · ` +
      (report.status === 'aligned' ? '全部条目可确定，可直接冻结' : `待裁决 ${report.open_items.length} 项`)));
  for (const table of report.tables) {
    const item = element('details');
    item.open = true;
    item.append(element('summary', `${table.source} → ${table.target}`),
      grid(['目标列', '旧源列', '状态', '新源列', '规则证据'], table.columns.map(c => [
        c.target, c.from.column ?? '—', columnStates[c.state] || c.state, c.to ?? '—',
        c.evidence ? (c.evidence.ok ? `通过 ${c.evidence.checked} 行` : `失败 ${c.evidence.failures.map(f => f.code).join('、')}`) : '—',
      ])),
      meta(`键 ${table.key.columns.join(' / ')}：${table.key.carried ? '沿用' : '证据不足，需显式保留'}`),
      ...table.foreign.map(f => meta(`外键 ${f.columns.join(' / ')} → ${f.table}：${f.carried ? '沿用' : '证据不足，需显式保留或舍弃'}`)));
    if (table.new_columns.length) item.append(meta(`新来源未投影列：${table.new_columns.join('、')}`));
    area.append(item);
  }
  for (const item of report.open_items) {
    const box = element('details');
    box.open = true;
    box.append(element('summary', `${itemKinds[item.kind] || item.kind}：${item.target ?? item.table ?? item.target_table}`));
    if (item.candidates) {
      box.append(grid(['候选列', '声明类型', '主键序', '唯一索引', '外键', '重合/旧值/新值', '规则证据'], item.candidates.map(c => [
        c.column, c.declared || '未声明', c.roles.primary_key || '—', c.roles.unique_indexes.join('、') || '—',
        c.roles.foreign_keys.map(f => f.parent).join('、') || '—',
        `${c.overlap.shared} / ${c.overlap.old_distinct} / ${c.overlap.new_distinct}`,
        c.rule.ok ? `通过 ${c.rule.checked} 行` : `失败 ${c.rule.failures.map(f => f.code).join('、')}`,
      ])));
      if (item.related_rows) box.append(meta('相关行（主键与候选列）'),
        grid(item.related_rows.columns, item.related_rows.rows.map(row => row.map(cellText))));
    } else if (item.kind === 'new_table') {
      box.append(meta(`${item.rows} 行 · 在裁决 omit 中列出以明确舍弃`));
    } else {
      box.append(element('p', JSON.stringify(item.evidence), 'code'));
    }
    area.append(box);
  }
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
