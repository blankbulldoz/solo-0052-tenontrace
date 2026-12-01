// Tab identity is encoded only in the URL fragment. These helpers are pure so
// the same rules can be exercised without a DOM: a refresh, a duplicated tab
// and a shared link all resolve through `parse` to the same dependency.
const DIGEST = /^[0-9a-f]{64}$/;
const PLAN_ID = /^[1-9][0-9]{0,18}$/;

export function parse(hash) {
  const raw = String(hash || '').replace(/^#/, '').replace(/^\//, '');
  const [kind, value = ''] = raw.split('/');
  if (kind === 'review' && PLAN_ID.test(value)) return {mode: 'review', plan: Number(value)};
  if (kind === 'draft' && DIGEST.test(value)) return {mode: 'draft', source: value};
  return {mode: 'browse'};
}

export function format(route) {
  if (route.mode === 'review') return `#/review/${route.plan}`;
  if (route.mode === 'draft') return `#/draft/${route.source}`;
  return '';
}

export function same(a, b) {
  return (a?.mode ?? 'browse') === (b?.mode ?? 'browse')
    && (a?.plan ?? null) === (b?.plan ?? null)
    && (a?.source ?? null) === (b?.source ?? null);
}

// A gate holds a monotonically increasing epoch per render target. Every
// request opens a ticket; a response paints only while its ticket is the
// newest. A slow answer for a source the tab has already left is dropped whole,
// so columns and rows from two sources are never stitched into one panel.
export function gate() {
  let epoch = 0;
  return {
    open() {
      const ticket = ++epoch;
      return {current: () => ticket === epoch};
    },
    bump() {
      epoch += 1;
    },
  };
}
