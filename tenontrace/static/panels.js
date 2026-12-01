import {el, element, feedback, link, request} from './http.js';

const states = {passed: '通过', blocked: '阻塞', added: '新增', removed: '移除', equal: '相同', changed: '有差异'};
const types = {null: '空值', integer: '整数', real: '实数', text: '文本', blob: '二进制'};
const causes = {plan: '方案', source: '来源', action: '通道动作'};
const laneStates = {
  start: '起点', activate: '切换', rollback: '回退',
  shared: '共享节点', shared_window: '窗口内同路径', left_only: '仅左通道', right_only: '仅右通道',
  origin: '原始来源', sealed: '封存候选', common: '共同出现',
};

export const statusName = value => states[value] || value;
const causeName = kinds => (kinds || []).map(kind => causes[kind] || kind).join('、') || '—';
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

const laneLabel = name => (`${name?.lane ?? ''} 第 ${name?.generation ?? '—'} 代`);
const laneCell = node => node
  ? `${laneStates[node.action] || node.action} · ${short(node.after)}`
  : '—';
const causeCell = kinds => causeName(kinds);
const sealText = seal => seal ? `封存 ${seal.imprint} · 方案 ${seal.blueprint}${seal.plan_title ? ` · ${seal.plan_title}` : ''}` : '—';

export function laneComparison(result) {
  const area = el('lane-comparison');
  area.replaceChildren();
  const left = result.left, right = result.right;
  const summary = result.summary;
  const flagged = Object.entries(result.causes || {}).filter(([, on]) => on).map(([kind]) => causes[kind]);
  area.append(
    element('h3', `通道 ${left.name} ↔ ${right.name}`),
    meta(`共同起点${result.same_origin ? '相同' : '不同'} · 共享节点 ${summary.shared_node_count} · 共同候选 ${summary.common_candidate_count} · 分叉共同候选 ${summary.forked_common_candidate_count} · 差异 ${summary.difference_count}`),
    meta(`差异来自：${flagged.length ? flagged.join('、') : '无'}`),
  );
  if (result.window.truncated) {
    area.append(meta(`对照窗口显示最近 ${result.window.limit} 次变化${result.window.left_truncated ? '；左通道已截断' : ''}${result.window.right_truncated ? '；右通道已截断' : ''}。`));
  }

  area.append(element('h3', '共同出现的候选'),
    grid(['候选', '类型', '出现于', '共享节点', '共同但分叉', '回到共享之后', '方案', '来源'],
      result.candidates.map(entry => [
        short(entry.candidate),
        laneStates[entry.kind] || entry.kind,
        entry.relation === 'common' ? '两条通道' : entry.relation === 'left_only' ? `仅 ${left.name}` : `仅 ${right.name}`,
        entry.shared_visit ? '是' : '否',
        entry.common_but_forked ? '是（同文件不同路径）' : '否',
        entry.returned_after_shared ? '是' : '否',
        entry.plan_titles.join('、') || '—',
        (entry.sources || []).map(short).join('、') || '—',
      ])));

  area.append(element('h3', '共享的历史节点'),
    result.shared_nodes.length
      ? grid(['共同代数', '动作', '结果', '前驱', '左', '右'], result.shared_nodes.map(row => [
        `${row.left.generation}`,
        row.action === 'activate' ? '切换' : row.action === 'rollback' ? '回退' : '起点',
        short(row.after),
        short(row.left.before),
        laneLabel(row.left),
        laneLabel(row.right),
      ]))
      : meta('两条通道没有完全同路径的共享节点。'));

  area.append(element('h3', '后来各自做过的动作'),
    grid(['通道', '代数', '动作', '前驱', '结果', '封存与方案'],
      [...result.branches.left.map(node => [left.name, node.generation, laneCell(node).split(' · ')[0], short(node.before), short(node.after), sealText(node.seal)]),
       ...result.branches.right.map(node => [right.name, node.generation, laneCell(node).split(' · ')[0], short(node.before), short(node.after), sealText(node.seal)])]));

  if (result.differences.length) {
    area.append(element('h3', '逐代差异与来源'),
      grid(['代数', '左通道', '右通道', '差异来自'], result.differences.map(item => [
        item.start ? '起点' : item.generation,
        item.left ? laneCell(item.left) : '无此代',
        item.right ? laneCell(item.right) : '无此代',
        causeCell(item.causes),
      ])));
  } else {
    area.append(meta('两条通道在对照窗口内没有可见差异。'));
  }
}
