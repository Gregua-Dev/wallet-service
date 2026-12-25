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
  const existing = await orders.allTextContents();
  await page.locator('[data-product="standard"]').click();
  await expect(orders).toHaveCount(4);
  const titles = await orders.allTextContents();
  const title = titles.find(value => !existing.includes(value))?.match(/^Заказ №[0-9]+/)?.[0];
  expect(title).toMatch(/^Заказ №[0-9]+$/);
  const order = tab => tab.locator('#orders li').filter({ hasText: title });
  await expect(order(page)).toContainText('CREATED');
  await order(page).getByText('Оплатить').click();
  await expect(order(page)).toContainText('PAID');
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
