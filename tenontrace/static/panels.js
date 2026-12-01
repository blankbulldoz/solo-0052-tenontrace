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
  if (proof.aliases) {
    const aliases = proof.aliases;
    const converged = Object.values(aliases.converged || {}).reduce((a, b) => a + b, 0);
    const folded = Object.values(aliases.folded || {}).reduce((a, b) => a + b, 0);
    area.append(meta(`采用第 ${aliases.generation} 代等价键登记 · 同义 ${aliases.entries.filter(e => e.kind === 'alias' && e.status === 'active').length} 条 · 折叠 ${folded} 行 · 收敛 ${converged} 行`));
  }
  if (passed) {
    area.append(meta(`候选 ${short(proof.candidate)}`), grid(['目标表', '行数', '内容指纹'],
      proof.tables.map(t => [t.table, t.rows, short(t.content_sha256)])));
    area.append(meta(proof.error.message), element('p', JSON.stringify(proof.error.details), 'code'));
  }
}

export function comparison(result) {
  el('comparison').replaceChildren(meta(`来源${result.same_source ? '相同' : '不同'} · 文件字节${result.same_bytes ? '相同' : '不同'}`),
    grid(['目标表', '结论', '左 / 右行数'], result.tables.map(t => [
      t.table, statusName(t.state), `${t.left?.rows ?? '—'} / ${t.right?.rows ?? '—'}`,
    ])));
}


const keyText = values => values == null ? '—' : values.join(' / ');

export function aliases(entry, onQuery) {
  const area = el('aliases');
  area.replaceChildren();
  if (!entry?.aliases) {
    area.append(element('h3', '等价键登记'), meta('该计划没有等价键登记。'));
    return;
  }
  const facts = entry.aliases;
  const latest = facts.entries || [];
  area.append(element('h3', '等价键登记（可审核）'),
    meta(`第 ${facts.generation} 代 · 同义 ${latest.filter(e => e.kind === 'alias' && e.status === 'active').length} 条 · 独立 ${latest.filter(e => e.kind === 'distinct').length} 条`),
    grid(['目标表', '整键值', '同义目标', '状态', '依据', '复核'], latest.map(item => [
      item.target, keyText(item.value), item.kind === 'alias' ? keyText(item.same_as) : '独立',
      states[item.status] || item.status, item.reason,
      item.evidence?.source_sha256 ? short(item.evidence.source_sha256) : '—',
    ])));
  const impact = entry.impact?.aliases;
  if (impact) {
    area.append(meta(`冻结依据：折叠 ${Object.values(impact.collapse_rows || {}).reduce((a, b) => a + b, 0)} 行 · 收敛 ${Object.values(impact.converged_rows || {}).reduce((a, b) => a + b, 0)} 行`));
  }
  area.append(element('h3', '代数履历'), grid(['代', '动作', '说明', '生效', '已撤销'],
    facts.generations.map(row => [row.generation, row.action === 'retire' ? '撤销' : '冻结', row.reason, row.active, row.retired])));
  onQuery?.(entry);
}

export function aliasResult(result) {
  const area = el('alias-result');
  area.replaceChildren();
  const verdict = result.equivalent ? '同义' : result.status === 'distinct' ? '独立' : result.status === 'retired' ? '已撤销' : '未登记';
  area.append(element('strong', `查询结论：${verdict}`, result.equivalent ? 'good' : 'bad'),
    meta(`目标 ${result.query.target} 旧键 ${keyText(result.query.value)} → 目标键 ${keyText(result.canonical)}`),
    meta(`依据：${result.as_of.kind} ${result.as_of.record} 的第 ${result.as_of.generation} 代 · ${result.reason || '无登记说明'}`));
  if (result.evidence) {
    area.append(meta(`来源 ${short(result.evidence.source_sha256)} · 父行 ${result.evidence.parent_rows} · 引用 ${JSON.stringify(result.evidence.references || result.evidence.kept_references)}`));
  }
  if (result.basis?.length) {
    area.append(grid(['代', '动作', '状态', '对应目标', '说明'],
      result.basis.map(row => [row.generation, row.action === 'retire' ? '撤销' : '冻结', states[row.status] || row.status, keyText(row.same_as), row.reason])));
  }
  if (result.current) {
    area.append(meta(`当前第 ${result.current.generation} 代：${states[result.current.status] || result.current.status}，目标键 ${keyText(result.current.canonical)}`));
  }
}
