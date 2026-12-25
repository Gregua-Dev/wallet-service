const { test, expect } = require('@playwright/test');

async function login(page, token) {
  await page.goto('/');
  await page.locator('#token').fill(token);
  await page.getByRole('button', { name: 'Войти' }).click();
  await expect(page.locator('#balance')).toHaveText('$0.00');
}

async function fund(page, operator, amount, peer) {
  await page.locator('#amount').fill(amount);
  await page.getByRole('button', { name: 'Пополнить' }).click();
  await expect(page.getByRole('heading', { name: 'Demo Checkout' })).toBeVisible();
  const session = new URL(page.url()).pathname.split('/').pop();
  expect(page.url()).toBe(process.env.MOCK_PUBLIC_URL + '/checkout/' + session);
  await expect(page.getByText('USD ' + amount + ' · pending')).toBeVisible();

  if (peer) {
    await peer.locator('#refresh').click();
    await expect(peer.locator('#topups li')).toContainText('PENDING');
    await expect(peer.locator('#balance')).toHaveText('$0.00');
  }
  await operator.goto(process.env.MOCK_PUBLIC_URL + '/operator');
  await operator.locator('#token').fill(process.env.MOCK_OPERATOR_TOKEN);
  await operator.getByRole('button', { name: 'Войти' }).click();
  const card = operator.locator('article').filter({ hasText: session });
  await expect(card).toContainText('$' + amount);
  await card.getByRole('button', { name: 'Подтвердить' }).click();
  await expect(card).toContainText('Доставка: HTTP 200');
  await page.getByRole('button', { name: 'Refresh status' }).click();
  await expect(page.getByText('USD ' + amount + ' · success')).toBeVisible();
  await page.getByRole('button', { name: 'Вернуться в кошелёк' }).click();
  await expect(page.locator('#balance')).toHaveText('$' + amount);
  await expect(page.locator('#topups li')).toContainText('SUCCEEDED');
}

test('Checkout, operator, purchase and refund across independent sessions', async ({ page, browser }) => {
  await login(page, process.env.DEMO_TOKEN_1);
  const peer = await browser.newPage({ baseURL: process.env.WALLET_URL });
  await login(peer, process.env.DEMO_TOKEN_1);
  const operator = await browser.newPage();
  await fund(page, operator, '100.00', peer);
  await expect(peer.locator('#balance')).toHaveText('$100.00');

  const orders = page.locator('#orders li');
  await expect(orders).toHaveCount(3);
  const first = 'Заказ №9007199254740992';
  const title = 'Заказ №9007199254740993';
  const standard = page.locator('[data-product="standard"]');
  await standard.click();
  await expect(orders).toHaveCount(4);
  await standard.click();
  await expect(orders).toHaveCount(5);
  const order = tab => tab.locator('#orders li').filter({ hasText: title });
  await expect(order(page)).toContainText('CREATED');
  await order(page).getByText('Оплатить').click();
  await expect(order(page)).toContainText('PAID');
  await expect(orders.filter({ hasText: first })).toContainText('CREATED');
  await expect(page.locator('#balance')).toHaveText('$20.00');

  await peer.locator('#refresh').click();
  await expect(order(peer)).toContainText('PAID');
  await expect(peer.locator('#balance')).toHaveText('$20.00');
  await order(peer).getByText('Отменить').click();
  await expect(order(peer)).toContainText('CANCELED');
  await page.locator('#refresh').click();
  await expect(order(page)).toContainText('CANCELED');
  for (const tab of [page, peer]) {
    await tab.reload();
    await expect(tab.locator('#balance')).toHaveText('$100.00');
    await expect(order(tab)).toContainText('CANCELED');
    await expect(tab.locator('#topups li')).toContainText('SUCCEEDED');
    await expect(tab.locator('#ledger li')).toHaveCount(3);
    for (const kind of ['PURCHASE', 'REFUND']) {
      await expect(tab.locator('#ledger')).toContainText(kind + ' · ' + title.replace('Заказ ', ''));
    }
  }
  await peer.close();
  await operator.close();
});

test.describe('Mobile wallet', () => {
  test.use({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });

  test('fund and pay for a mini order', async ({ page, browser }) => {
    await login(page, process.env.DEMO_TOKEN_2);
    const operator = await browser.newPage();
    await fund(page, operator, '25.00');
    const mini = page.locator('#orders li').filter({ hasText: '$20.00' });
    await mini.getByText('Оплатить').tap();
    await expect(mini).toContainText('PAID');
    await page.reload();
    await expect(page.locator('#balance')).toHaveText('$5.00');
    await expect(mini).toContainText('PAID');
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await operator.close();
  });
});

test('retry survives reload only for the initiating session', async ({ page }) => {
  await page.goto('/');
  const signIn = async token => {
    await page.locator('#token').fill(token);
    await page.getByRole('button', { name: 'Войти' }).click();
    await expect(page.locator('#dashboard')).toBeVisible();
  };
  await signIn(process.env.DEMO_TOKEN_1);
  const retry = page.getByRole('button', { name: 'Повторить' });
  const create = page.locator('[data-product="mini"]');
  const keys = [];
  // Commit on the real backend but lose the first response.
  await page.route('**/api/orders', async route => {
    keys.push(route.request().headers()['idempotency-key']);
    const response = await route.fetch();
    if (keys.length === 1) await route.abort();
    else await route.fulfill({ response });
  });
  const orders = page.locator('#orders li');
  const before = await orders.count();
  await create.click();
  await expect(retry).toBeVisible();
  await page.reload();
  await retry.click();
  await expect(create).toBeEnabled();
  expect(keys).toEqual([expect.any(String), keys[0]]);
  await expect(orders).toHaveCount(before + 1);

  await page.unroute('**/api/orders');
  await page.route('**/api/orders', route => route.abort());
  await create.click();
  await expect(retry).toBeVisible();
  const saved = await page.evaluate(() => sessionStorage.getItem('walletRetry'));
  expect(saved).toBeTruthy();
  expect(saved).not.toContain(process.env.DEMO_TOKEN_1);
  await page.evaluate(() => {
    sessionStorage.removeItem('walletToken');
    window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }));
  });
  await expect(page.locator('#login')).toBeVisible();
  await expect(retry).toHaveCount(0);
  await signIn(process.env.DEMO_TOKEN_2);
  // A stale record from the previous owner must also be rejected on reload.
  await page.evaluate(record => sessionStorage.setItem('walletRetry', record), saved);
  await page.reload();
  await expect(create).toBeEnabled();
  await expect(retry).toHaveCount(0);
  expect(await page.evaluate(() => sessionStorage.getItem('walletRetry'))).toBeNull();

  await create.click();
  await expect(retry).toBeVisible();
  await page.route('**/api/wallet?*', route => route.fulfill({ status: 401, json: { code: 'UNAUTHORIZED' } }));
  await page.reload();
  await expect(page.locator('#login')).toBeVisible();
  await expect(retry).toHaveCount(0);
  expect(await page.evaluate(() => sessionStorage.getItem('walletToken'))).toBeNull();
  expect(await page.evaluate(() => sessionStorage.getItem('walletRetry'))).toBeNull();
});
