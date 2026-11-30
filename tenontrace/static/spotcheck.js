import {action, el, element, feedback, post} from './http.js';
import {grid} from './panels.js';

export function wireSpotcheck(refresh) {
  action('spot-export', 'click', async () => {
    const imprint = Number(el('spot-imprint').value);
    if (!imprint) throw new Error('请选择封存候选。');
    let keys;
    try {
      keys = JSON.parse(el('spot-keys').value);
    } catch {
      throw new Error('复合键区需要合法 JSON，例如 [["r04", 3]]。');
    }
    if (!Array.isArray(keys) || !keys.length) throw new Error('至少给出一条根表复合键。');
    const pack = await post(`imprints/${imprint}/spotcheck`, {
      root_table: el('spot-table').value.trim(), keys,
    });
    render(pack);
    const blob = new Blob([JSON.stringify(pack, null, 2)], {type: 'application/json'});
    const url = URL.createObjectURL(blob);
    const anchor = element('a', '下载抽查包 JSON');
    anchor.href = url;
    anchor.download = `spotcheck-${imprint}.json`;
    el('spot-result').append(anchor);
    feedback('抽查包已导出，可用 python3 -m tenontrace.spotcheck_cli verify 离线核验。');
    await refresh();
  });
}

function render(pack) {
  const area = el('spot-result');
  area.replaceChildren(
    element('p', `封存 ${pack.imprint} · 根表 ${pack.scope.root_table} · ${pack.scope.keys.length} 个复合键`, 'meta'),
    grid(['目标表', '范围内行', '全表行'], pack.tables.map(t => [t.table, t.scope_count, t.row_hashes.length])),
    element('p', `包摘要 ${pack.pack_sha256.slice(0, 16)}…`, 'code'),
  );
}
