import {action, el, element, feedback, link, post, request} from './http.js';
import {grid} from './panels.js';

const short = value => (value ? String(value).slice(0, 12) : '—');
const valueText = pairs => pairs.map(([kind, value]) => (kind === 'null' ? '空值' : `${value}`)).join(' / ');
const rangeText = range => (range === null ? '无范围兜底' : valueText(range));

export function wireShards(refresh) {
  let current;
  let sets = [];

  async function show() {
    const selected = el('shard-options').value;
    current = undefined;
    el('shard-summary').replaceChildren();
    el('shard-report').replaceChildren();
    el('shard-manifest').hidden = el('shard-package').hidden = true;
    if (!selected) return;
    const entry = await request(`shard-sets/${selected}`);
    if (el('shard-options').value !== selected) return;
    current = entry;
    const manifest = entry.manifest;
    el('shard-state').textContent = `交付 ${entry.id}`;
    el('shard-summary').append(
      element('p', `候选 ${short(manifest.candidate)} · 计划 ${short(manifest.plan_sha256)} · 范围键 ${manifest.key.join(' / ')}`, 'meta'),
      grid(['分片', '范围', '正本行', '属本片', '复制行', '外部依据'],
        manifest.shards.map(item => [
          item.name, rangeText(item.range),
          Object.values(item.owned).reduce((a, b) => a + b, 0),
          Object.entries(item.owned).map(([t, c]) => `${t} ${c}`).join('，') || '—',
          Object.values(item.copies).reduce((a, b) => a + b, 0),
          item.references.external,
        ])),
      ...manifest.shards.map(item => link(`下载 ${item.name}（${rangeText(item.range)}）`, `/api/shard-sets/${entry.id}/shards/${item.name}`)));
    if ((manifest.primary_index || []).length) {
      el('shard-summary').append(element('h3', '同键出现在多片时的主记录'),
        grid(['表', '父键', '主记录所在片', '主记录范围', '复制到'],
          manifest.primary_index.map(item => [item.table,
            valueText(item.key_values),
            item.primary_shard, rangeText(item.primary_range), item.copied_into.join('、')])));
    }
    el('shard-manifest').href = `data:application/json,${encodeURIComponent(entry.manifest_text)}`;
    el('shard-manifest').download = `tenon-shards-${entry.id}.json`;
    el('shard-package').href = `/api/shard-sets/${entry.id}/package`;
    el('shard-package').download = `tenon-shards-${entry.id}.json`;
    el('shard-manifest').hidden = el('shard-package').hidden = false;
  }

  action('issue-shards', 'click', async () => {
    const imprint = Number(el('imprint-select').value);
    if (!imprint) throw new Error('请先在上方选择已封存候选。');
    const spec = {imprint};
    const key = el('shard-key').value.trim();
    if (key) spec.key = key.split(',').map(part => part.trim()).filter(Boolean);
    const entry = await post('shard-sets', spec);
    await refresh();
    el('shard-options').value = String(entry.id);
    await show();
    feedback(`已按 ${entry.manifest.key.join(' / ')} 发出 ${entry.members.length} 片。`);
  });

  action('verify-shards', 'click', async () => {
    if (!current) throw new Error('请先选择交付批。');
    const report = await request(`shard-sets/${current.id}/verify`);
    const area = el('shard-report');
    area.replaceChildren();
    const state = report.status === 'complete' ? '整批完整' : report.status === 'incomplete' ? '缺片' : '不一致';
    area.append(element('strong', state, report.status === 'complete' ? 'good' : 'bad'),
      element('p', `应有 ${report.shards.length} 片，实到 ${report.present.length} 片。`, 'meta'));
    if (report.missing.length) {
      area.append(element('h3', '缺口'),
        grid(['缺失分片', '范围', '正本行', '丢复制行', '别处引用'],
          report.gap.shards.map(item => [item.shard, rangeText(item.range),
            Object.values(item.owned).reduce((a, b) => a + b, 0),
            Object.values(item.copies_lost).reduce((a, b) => a + b, 0),
            item.dependent_counts.references])),
        grid(['表', '应有行', '已覆盖', '缺口'],
          Object.entries(report.gap.shortfall).map(([table, item]) => [table, item.expected, item.covered, item.missing])));
    }
    for (const problem of report.problems) {
      area.append(element('p', `${problem.code} · ${problem.shard || problem.table || ''} ${JSON.stringify(problem.details || problem.expected || '')}`, 'code'));
    }
    feedback(report.status === 'complete' ? '所有分片合起来覆盖完整。' : '整批核对未通过，见下方缺口。', report.status !== 'complete');
  });

  action('shard-options', 'change', show);

  return async function refreshShards(overview) {
    sets = overview.shard_sets || [];
    const previous = el('shard-options').value;
    el('shard-options').replaceChildren(new Option('选择交付批', ''),
      ...sets.map(item => new Option(`交付 ${item.id} · 范围宽 ${item.width} · ${item.shards} 片`, String(item.id))));
    if (sets.some(item => String(item.id) === previous)) el('shard-options').value = previous;
    else if (!el('shard-options').value) {
      el('shard-state').textContent = '未发片';
      el('shard-summary').replaceChildren();
      el('shard-report').replaceChildren();
      el('shard-manifest').hidden = el('shard-package').hidden = true;
    }
  };
}
