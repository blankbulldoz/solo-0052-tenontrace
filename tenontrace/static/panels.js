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

const riskStatus = {
  observed: '已全部读取，下界=上界',
  open: '预算内未读完，上界仍含未读尾部',
  zero_structural: '零风险由约束推导，未读取任何行',
};
const riskStrategy = {inherited: '继承源外键', prescan: '预扫描父键集合'};
const proofName = {
  literal_validated: '字面值已验证', source_notnull: '来源 NOT NULL', strict_integer: 'STRICT 整数',
  any_storage: 'ANY 接受任意类型', reference_inherited: '继承来源引用', reference_scanned: '父键已读完',
};

function riskRefNode(ref) {
  const head = `${ref.columns.join(' / ')} → ${ref.table}（${ref.references.join(' / ')}）`;
  const strategy = riskStrategy[ref.strategy] || `唯一索引定位 · ${ref.strategy.slice(6)}`;
  const node = element('div', null, 'risk-ref');
  node.append(meta(`${head} · ${strategy} · ${riskStatus[ref.status]}`),
    element('p', `受影响行下界 ${ref.lower} / 上界 ${ref.upper}` +
      (ref.unread_rows ? ` · ${ref.unread_rows} 行尚未读取` : ''), 'code'));
  if (ref.zero_proofs.length) {
    node.append(meta('零风险依据：' + ref.zero_proofs.map(p => proofName[p.reason] || p.reason).join('、')));
  }
  if (ref.examples.length) {
    node.append(grid(['错误', '列', '来源主键'], ref.examples.map(e => [
      e.code, (e.columns || [e.column]).join(' / '), JSON.stringify(e.source_key),
    ])));
  }
  return node;
}

export function riskReport(report) {
  const area = el('risk-report');
  area.replaceChildren();
  const banner = report.status === 'exhausted'
    ? `读取预算 ${report.budget} 已用完（实际计费 ${report.spent} 次）：已证实下界 ${report.lower} 行，仍有可能的上界 ${report.upper} 行。上界不是确定结论。`
    : `读取预算 ${report.budget} 内完成（计费 ${report.spent} 次）：受影响行下界 ${report.lower} / 上界 ${report.upper}，两者一致即风险已收敛。`;
  area.append(element('h3', '有界行级风险估计'), element('p', banner, report.status === 'exhausted' ? 'bad' : 'good'),
    meta(report.note));
  for (const table of report.tables) {
    const block = element('details', null, 'risk-table');
    block.append(element('summary',
      `${table.source} → ${table.target} · ${table.rows} 行 · 已读 ${table.rows_read} · 下界 ${table.lower} / 上界 ${table.upper}`));
    block.append(meta(`目标类型风险：${riskStatus[table.type.status]} · 下界 ${table.type.lower} / 上界 ${table.type.upper}` +
      (table.type.unread_rows ? ` · 未读 ${table.type.unread_rows} 行` : '')));
    if (table.type.zero_proofs.length) {
      block.append(meta('类型零风险依据：' + table.type.zero_proofs.map(p =>
        `${p.column}（${proofName[p.reason] || p.reason}）`).join('、')));
    }
    if (table.type.examples.length) {
      block.append(grid(['错误', '目标列', '来源主键'], table.type.examples.map(e => [
        e.code, e.column, JSON.stringify(e.source_key),
      ])));
    }
    if (table.references.length) {
      block.append(element('h4', '复合引用风险'));
      table.references.forEach(ref => block.append(riskRefNode(ref)));
    }
    area.append(block);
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
