import {action, el, element, feedback, post, request} from './http.js';
import {grid} from './panels.js';

const size = bytes => {
  if (!bytes) return '0 B';
  const units = ['B', 'KiB', 'MiB', 'GiB'];
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value >= 10 || unit === 0 ? Math.round(value) : value.toFixed(1)} ${units[unit]}`;
};

export function wireMaintenance(refresh) {
  function render(report) {
    el('maintenance-state').textContent = `${report.trials.length} 份可清`;
    el('maintenance-summary').replaceChildren(
      element('p', `主文件 ${size(report.disk.main)} · WAL ${size(report.disk.wal)} · 空闲页 ${report.freelist_pages}（${size(report.free_bytes)}）`, 'meta'),
      element('p', `预计可归还 ${size(report.reclaimable_bytes)}；封存、已发布与回退链上的镜像不会被列入。`, 'meta'),
      grid(['镜像', '大小', '去留', '理由'], report.images.map(image => [
        image.digest.slice(0, 12), size(image.bytes),
        image.reclaimable ? '可清试跑' : image.retained ? '保留' : '无引用',
        image.reclaimable ? '未封存且不在通道与回退链上' : (image.reasons[0] || '—'),
      ])));
    el('maintenance-ledger').replaceChildren(
      report.ledger.length
        ? grid(['维护', '回收', '主文件前后', '空闲页前后'], report.ledger.map(row => {
          const summary = row.summary;
          const before = summary.before || {};
          const after = summary.after || {};
          return [row.id, size(summary.reclaimed_bytes),
            `${size(before.main_bytes ?? 0)} → ${size(after.main_bytes ?? 0)}`,
            `${before.freelist_pages ?? '—'} → ${after.freelist_pages ?? '—'}`];
        }))
        : element('p', '还没有维护记录。', 'meta'));
  }

  async function load() {
    render(await request('maintenance'));
  }

  action('maintenance-run', 'click', async () => {
    const report = await post('maintenance');
    if (!report.pruned.length) {
      feedback('没有可清的试跑，控制库保持不变。');
    } else {
      feedback(`已清理 ${report.pruned.length} 份试跑，归还 ${size(report.reclaimed_bytes)}；主文件 ${size(report.disk.before.main)} → ${size(report.disk.after.main)}，WAL 收尾后 ${size(report.disk.after.wal)}。`);
    }
    await refresh();
    await load();
  });
  load().catch(error => feedback(error.message, true));
}
