import {el, element, feedback, link, request} from './http.js';

const states = {passed: '通过', blocked: '阻塞', added: '新增', removed: '移除', equal: '相同', changed: '有差异'};
const types = {null: '空值', integer: '整数', real: '实数', text: '文本', blob: '二进制'};
const resolutions = {block: '阻塞', blank: '接受留空'};
const checks = {null: '明确缺测', null_or_marker: '缺测或空读数标记'};

export const statusName = value => states[value] || value;
const short = string => string ? string.slice(0, 12) : '—';
const meta = text => element('p', text, 'meta');
const keyText = key => key.map(([, value]) => value).join('/');
const scalarText = ([kind, value]) => value == null ? types[kind] : value;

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
    grid(['来源 → 目标', '行数', '舍弃列', '键投影', '转换列', '回填列'], facts.tables.map(t => [
      `${t.source} → ${t.target}`, t.rows, t.dropped_columns.join('、') || '—',
      t.key_changes ? '变化' : '保持', t.casts.map(c => c.target).join('、') || '—',
      (t.backfills || []).map(b => `${b.target} ← ${b.reference}`).join('、') || '—',
    ])));
  for (const table of facts.tables) {
    for (const backfill of table.backfills || []) {
      el('impact').append(meta(`${table.target}.${backfill.target}：按 ${backfill.reference}（${backfill.key.join('/')}）补值 · 触发 ${checks[backfill.when]} · 依据缺失时 ${resolutions[backfill.unresolved]}`));
    }
  }
  if (facts.references && facts.references.length) {
    el('impact').append(meta(`参考值组 ${facts.references.map(r => `${r.name}（${r.entries} 组，${r.markers} 组带空读数标记）`).join('、')}`));
  }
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
    for (const table of proof.tables) {
      for (const fill of table.fills || []) {
        area.append(element('h4', `回填 ${table.table}.${fill.column} ← ${fill.from} · 参考 ${fill.reference}`),
          meta(`保持 ${fill.kept} 行 · 补值 ${fill.filled} 行 · 留空 ${fill.blank} 行 · 触发 ${checks[fill.when]} · 依据缺失时 ${resolutions[fill.unresolved]}`),
          grid(['炉格键', '采用值', '补值行', '其中空读数标记行'], fill.basis.map(point => [
            keyText(point.key), scalarText(point.value), point.rows, point.marker_rows,
          ])));
        if (fill.accepted_blank) {
          area.append(meta(`业务接受的留空：${fill.accepted_blank.map(point => `${keyText(point.key)}（${point.rows} 行）`).join('、')}`));
        }
        if (fill.truncated) area.append(meta('参考值依据只显示前 100 个炉格。'));
      }
    }
  } else {
    area.append(meta(proof.error.message), element('p', JSON.stringify(proof.error.details), 'code'));
  }
}

export function comparison(result) {
  el('comparison').replaceChildren(meta(`来源${result.same_source ? '相同' : '不同'} · 文件字节${result.same_bytes ? '相同' : '不同'}`),
    grid(['目标表', '结论', '左 / 右行数', '补值依据'], result.tables.map(t => [
      t.table, statusName(t.state), `${t.left?.rows ?? '—'} / ${t.right?.rows ?? '—'}`,
      t.provenance === 'different' ? '有差异' : t.provenance === 'unavailable' ? '—' : '相同',
    ])));
}
