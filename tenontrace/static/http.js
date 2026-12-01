export const el = id => document.getElementById(id);

export function bound(identity, options = {}) {
  return identity ? {...options, headers: {...(options.headers || {}), 'X-Tenon-Source': identity}} : options;
}

export async function request(path, options = {}) {
  const response = await fetch(`/api/${path}`, options);
  const body = await response.json();
  if (!response.ok) {
    const error = new Error(body.error?.message || '请求失败。');
    error.details = body.error?.details;
    error.code = body.error?.code;
    throw error;
  }
  return body;
}

export function post(path, body = {}, identity = null) {
  return request(path, bound(identity, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)}));
}

export function upload(path, file, identity = null) {
  return request(path, bound(identity, {
    method: 'POST', headers: {'Content-Type': 'application/vnd.sqlite3', 'X-Tenon-Title': file.name}, body: file,
  }));
}

export function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = String(text);
  if (className) node.className = className;
  return node;
}

export function feedback(message, error = false) {
  const box = el('feedback');
  box.textContent = message;
  box.classList.toggle('error', error);
  box.hidden = !message;
}

export function action(target, event, work) {
  const node = typeof target === 'string' ? el(target) : target;
  if (!node) return;
  node.addEventListener(event, async e => {
    e.preventDefault();
    const control = e.submitter || e.currentTarget;
    const managesDisabled = 'disabled' in control;
    if (managesDisabled) control.disabled = true;
    try {
      await work(e);
    } catch (error) {
      const detail = error.details && Object.keys(error.details).length ? ` ${JSON.stringify(error.details)}` : '';
      feedback(error.message + detail, true);
    } finally {
      if (managesDisabled) control.disabled = false;
    }
  });
}

export function options(id, rows, value, title, empty) {
  const node = typeof id === 'string' ? el(id) : id;
  const current = node.value;
  const items = rows.map(row => new Option(title(row), value(row)));
  node.replaceChildren(new Option(empty, ''), ...items);
  if (items.some(item => item.value === current)) node.value = current;
}

export function link(text, href) {
  const node = element('a', text);
  node.href = href;
  return node;
}
