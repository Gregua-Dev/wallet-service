'use strict';

const $ = id => document.getElementById(id);
const dollars = new Intl.NumberFormat('en-US');
function money(value) {
  const cents = BigInt(value);
  const absolute = cents < 0n ? -cents : cents;
  const fraction = String(absolute % 100n).padStart(2, '0');
  return (cents < 0n ? '-$' : '$') + dollars.format(absolute / 100n) + '.' + fraction;
}
const date = new Intl.DateTimeFormat('ru', {day:'numeric', month:'short', hour:'2-digit', minute:'2-digit'});
let token = sessionStorage.getItem('walletToken');
let retry = JSON.parse(sessionStorage.getItem('walletRetry'));
let busy = false;
let syncing = false;
let pending = false;
let snapshotError = '';
let operationError = '';

function node(tag, text, style = '') {
  const element = document.createElement(tag);
  element.textContent = text;
  element.className = style;
  return element;
}

function button(label, action) {
  const control = node('button', label);
  control.type = 'button';
  control.onclick = action;
  return control;
}

function feedback() {
  const message = $('message');
  const error = [operationError, snapshotError].filter(Boolean).join(' · ');
  const info = busy ? 'Выполняем операцию…' : syncing && $('dashboard').hidden ? 'Загрузка…' : '';
  message.replaceChildren(error || info);
  message.className = error ? 'error' : '';
  message.hidden = !error && !info;
  if (retry && !busy && !syncing) message.append(button('Повторить', () => execute(retry)));
  $('refresh').disabled = syncing || busy;
  $('logout').disabled = busy || syncing;
  $('refresh').textContent = syncing ? '…' : '↻';
  for (const control of document.querySelectorAll('#dashboard button, #amount')) {
    control.disabled = busy || syncing || !!retry || !!snapshotError;
  }
  $('login').querySelector('button').disabled = syncing;
}

async function api(path, options = {}) {
  const response = await fetch('/api/' + path, {
    method: options.method || 'GET',
    headers: {Authorization: 'Bearer ' + token, ...options.headers},
    body: options.body, cache: 'no-store', signal: AbortSignal.timeout(8000)
  });
  const result = await response.json();
  if (!response.ok) {
    throw Object.assign(new Error(result.code || 'HTTP ' + response.status), {status: response.status});
  }
  return result;
}

function row(title, subtitle, cents, status) {
  const item = node('li', '');
  const detail = node('div', title);
  detail.append(node('small', subtitle));
  item.append(detail, node('span', money(cents), BigInt(cents) > 0n && !status ? 'positive' : ''));
  if (status) item.append(node('span', status, 'tag ' + status));
  return item;
}

function list(id, rows, empty) {
  $(id).replaceChildren(...(rows.length ? rows : [node('small', empty)]));
}

function render(snapshot) {
  $('account').hidden = false;
  $('login').hidden = true;
  $('dashboard').hidden = false;
  $('balance').textContent = money(snapshot.balance_cents);
  pending = snapshot.topups.some(t => t.status === 'PENDING');
  list('topups', snapshot.topups.map(t =>
    row('Пополнение · ' + t.id.slice(0, 8), t.created_at ? date.format(new Date(t.created_at)) : 'Дата неизвестна', t.amount_cents, t.status)), 'Пополнений пока нет');
  list('orders', snapshot.orders.map(order => {
    const item = row('Заказ №' + order.id, order.status, order.amount_cents);
    function action(label, verb) {
      item.append(button(label, () => execute({path: 'orders/' + order.id + '/' + verb})));
    }
    if (order.status === 'CREATED') action('Оплатить', 'pay');
    if (order.status === 'PAID') action('Отменить', 'cancel');
    return item;
  }), 'Заказов пока нет');
  list('ledger', snapshot.ledger.map(entry => {
    const ref = entry.order_id ? '№' + entry.order_id : entry.topup_id.slice(0, 8);
    return row(entry.kind + ' · ' + ref, date.format(new Date(entry.created_at)), entry.delta_cents);
  }), 'Операций пока нет');
}

function reason(error) {
  if (error.name === 'TimeoutError') return 'TIMEOUT';
  return error.status ? error.message : 'Нет ответа от сервера';
}

async function refresh() {
  if (!token || syncing || busy) return;
  syncing = true;
  feedback();
  try {
    const snapshot = await api('wallet?money=string');
    sessionStorage.setItem('walletToken', token);
    snapshotError = '';
    render(snapshot);
  } catch (error) {
    snapshotError = reason(error);
    if (error.status === 401) {
      sessionStorage.removeItem('walletToken');
      sessionStorage.removeItem('walletRetry');
      retry = null;
      operationError = '';
      pending = false;
      $('account').hidden = true;
      token = '';
      $('dashboard').hidden = true;
      $('login').hidden = false;
    }
  } finally {
    syncing = false;
    feedback();
  }
}

async function execute(operation) {
  if (busy || syncing || (retry && retry !== operation)) return;
  busy = true;
  operationError = '';
  sessionStorage.setItem('walletRetry', JSON.stringify(operation));
  feedback();
  try {
    const options = {method: 'POST'};
    if (operation.key) {
      options.headers = {'Content-Type':'application/json', 'Idempotency-Key':operation.key};
      options.body = JSON.stringify(operation.product
        ? {product_id:operation.product} : {amount_cents:operation.cents});
    }
    const result = await api(operation.path, options);
    if (operation.key && result.status === 'PENDING' && result.checkout_url) {
      sessionStorage.removeItem('walletRetry');
      retry = null;
      location.assign(result.checkout_url);
      return;
    }
    if (result.code?.startsWith('ALREADY_')) operationError = result.code;
    retry = null;
  } catch (error) {
    operationError = reason(error);
    retry = !error.status || error.status >= 500 ? operation : null;
  } finally {
    if (!retry) sessionStorage.removeItem('walletRetry');
    busy = false;
    await refresh();
    feedback();
  }
}

for (const control of document.querySelectorAll('[data-product]')) {
  control.onclick = () => execute({path:'orders', product:control.dataset.product, key:crypto.randomUUID()});
}

$('deposit').onsubmit = event => {
  event.preventDefault();
  const amount = $('amount').value.trim().replace(',', '.');
  const [whole, fraction = ''] = amount.split('.');
  const cents = Number(whole) * 100 + Number(fraction.padEnd(2, '0'));
  if (!/^\d{1,6}(\.\d{1,2})?$/.test(amount) || cents < 1 || cents > 10000000) {
    operationError = 'Введите от 0,01 до 100 000 USD, до двух знаков после запятой.';
    return feedback();
  }
  execute({path: 'topups', key: crypto.randomUUID(), cents});
};

$('login').onsubmit = event => {
  event.preventDefault();
  token = $('token').value.trim();
  $('token').value = '';
  refresh();
};
$('logout').onclick = () => {
  sessionStorage.removeItem('walletToken');
  sessionStorage.removeItem('walletRetry');
  location.reload();
};
$('refresh').onclick = refresh;
$('login').hidden = !!token;
$('account').hidden = !token;
if (retry) operationError = 'Проверьте результат прерванной операции.';
window.addEventListener('pageshow', () => {
  token = sessionStorage.getItem('walletToken');
  if (!token) {
    $('dashboard').hidden = true;
    $('account').hidden = true;
    $('login').hidden = false;
    return;
  }
  retry = JSON.parse(sessionStorage.getItem('walletRetry'));
  refresh();
});
document.addEventListener('visibilitychange', () => {
  if (!document.hidden) refresh();
});
setInterval(() => {
  if (pending && !document.hidden) refresh();
}, 5000);
