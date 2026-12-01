import {el, element, feedback, link, request} from './http.js';

const states = {passed: '通过', blocked: '阻塞', added: '新增', removed: '移除', equal: '相同', changed: '有差异'};
const bytes = value => value >= 1048576 ? `${(value / 1048576).toFixed(2)} MiB` : `${(value / 1024).toFixed(1)} KiB`;
const evidenceName = {rows: '逐行实测分布', column_maxima: '列最大宽度上界', insufficient: '依据不足'};
const verdictName = {safe: '上界也在盘内', likely: '仅期望值留余量', none: '盘内跑不完'};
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

export function capacity(report) {
  const area = el('capacity');
  area.replaceChildren();
  if (!report) return;
  if (report.status === 'insufficient') {
    area.append(element('strong', '依据不足', 'bad'), meta(report.evidence.note));
    for (const reason of report.evidence.reasons) area.append(element('p', reason, 'code'));
    return;
  }
  const stageRows = Object.entries(report.stages).map(([name, stage]) => [
    {source_copy: '来源副本', candidate: '候选库', index_build: '索引构建', journal: '写入日志'}[name] || name,
    bytes(stage.bytes), stage.bound != null ? bytes(stage.bound) : '—', stage.note,
  ]);
  const chosen = report.chosen_strategy;
  const ranking = report.strategies.slice(0, 6).map(item => [
    item.label, bytes(item.expected_peak), bytes(item.peak),
    item.fits == null ? '未给预算' : item.fits ? '上界可用' : item.likely ? '期望值可用' : '不可用',
  ]);
  const boundsOnly = report.evidence.level !== 'rows';
  area.append(
    element('strong', `${verdictName[report.verdict] || report.verdict} · ${evidenceName[report.evidence.level] || report.evidence.level}`,
      report.fits === false ? 'bad' : 'good'),
    meta(report.recommendation),
    grid(['阶段', '期望字节', '上界字节', '说明'], stageRows),
    chosen ? meta(`选用策略：${chosen.label} · ` +
      (boundsOnly ? `上界 ${bytes(chosen.peak)}` : `期望峰值 ${bytes(chosen.expected_peak)} · 上界 ${bytes(chosen.peak)}`)) : null,
    grid(['策略', '期望峰值', '上界', '判定'], ranking));
  if (report.verdict === 'none') {
    area.append(meta(boundsOnly
      ? `最低上界 ${bytes(report.bound_minimum.peak)}。`
      : `最低期望峰值 ${bytes(report.minimum.expected_peak)}，最低上界 ${bytes(report.bound_minimum.peak)}。`));
  }
}

export function calibration(report) {
  const area = el('calibration');
  area.replaceChildren();
  if (!report) return;
  const summary = report.summary;
  area.append(element('strong',
      summary.accuracy_ok && summary.bounds_hold && summary.starved_failed ? '校准通过' : '校准有偏差',
      summary.accuracy_ok && summary.bounds_hold && summary.starved_failed ? 'good' : 'bad'),
    meta(`最大误差 ${summary.max_abs_error_pct}%（限 ${summary.accuracy_limit_pct}%）· ` +
      `平均误差 ${summary.mean_abs_error_pct}% · 上界${summary.bounds_hold ? '全部成立' : '有失效'} · ` +
      `盘不足${summary.starved_failed ? '确实失败' : '未失败'}`),
    summary.spill_sampled
      ? meta(`排序临时文件${summary.spill_bound_holds ? '实测不超过上界' : '存在超出上界的样本'}`)
      : null,
    summary.spill_note ? meta(summary.spill_note) : null);
  for (const fixture of report.fixtures) {
    area.append(element('h3', `${fixture.name} · 源 ${bytes(fixture.source_bytes)}`));
    area.append(grid(['场景', '盘预算', '判定', '期望峰值', '上界', '实测峰值', '误差', '结果'],
      fixture.scenarios.map(scene => [
        scene.label, bytes(scene.budget), verdictName[scene.verdict] || scene.verdict,
        bytes(scene.expected_peak), bytes(scene.bound_peak),
        bytes(scene.measured_peak), scene.error_pct == null ? '—' : `${scene.error_pct}%`,
        scene.verified ? '符合预期' : '不符预期',
      ])));
  }
}

export function comparison(result) {
  el('comparison').replaceChildren(meta(`来源${result.same_source ? '相同' : '不同'} · 文件字节${result.same_bytes ? '相同' : '不同'}`),
    grid(['目标表', '结论', '左 / 右行数'], result.tables.map(t => [
      t.table, statusName(t.state), `${t.left?.rows ?? '—'} / ${t.right?.rows ?? '—'}`,
    ])));
}
