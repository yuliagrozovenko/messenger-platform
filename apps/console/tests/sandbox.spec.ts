import { expect, test, type Page, type Route } from '@playwright/test';
import { mkdir } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';

// These strings never authorize a real API. Every /v1 request is intercepted.
const ALPHA = 'synthetic-alpha-key-not-a-real-secret';
const BETA = 'synthetic-beta-key-not-a-real-secret';
const ALPHA_ACCOUNT = '00000000-0000-4000-8000-00000000000a';
const BETA_ACCOUNT = '00000000-0000-4000-8000-00000000000b';
const ALPHA_MARKER = 'ALPHA PRIVATE SYNTHETIC MARKER';
const BETA_MARKER = 'BETA PRIVATE SYNTHETIC MARKER';

type SendBody = {
  account_id: string;
  destination: { chat_id: string };
  content: { type: 'text'; text: string };
};
type Message = {
  message_id: string;
  status: string;
  content: { type: 'text'; text: string };
  created_at: string;
  synthetic: boolean;
};
type Submission = { authorization: string; idempotency: string; body: SendBody };

function message(id: string, text: string): Message {
  return {
    message_id: id, status: 'provider_accepted', content: { type: 'text', text },
    created_at: '2026-09-29T08:00:00Z', synthetic: true,
  };
}

async function syntheticBackend(page: Page) {
  const state = {
    submissions: [] as Submission[],
    abortNextSend: false,
    delayAlpha: false,
    held: [] as { route: Route; json: unknown }[],
    messages: {
      [ALPHA_ACCOUNT]: [message('aaaaaaaa-0000-4000-8000-000000000001', ALPHA_MARKER)],
      [BETA_ACCOUNT]: [message('bbbbbbbb-0000-4000-8000-000000000001', BETA_MARKER)],
    } as Record<string, Message[]>,
  };
  const accepted = new Map<string, Message>();
  await page.route('**/v1/**', async route => {
    const request = route.request();
    const url = new URL(request.url());
    const authorization = request.headers().authorization ?? '';
    const isAlpha = authorization === `Bearer ${ALPHA}`;
    if (!isAlpha && authorization !== `Bearer ${BETA}`) {
      await route.fulfill({ status: 401, json: { error: { code: 'invalid_api_key' } } });
      return;
    }
    const account = isAlpha ? ALPHA_ACCOUNT : BETA_ACCOUNT;
    if (url.pathname === '/v1/accounts') {
      await route.fulfill({ json: { items: [{
        id: account, name: isAlpha ? 'Alpha Simulator' : 'Beta Simulator',
        connector_type: 'simulator', status: 'connected', synthetic: true,
      }] } });
    } else if (url.pathname === '/v1/messages' && request.method() === 'POST') {
      const body = request.postDataJSON() as SendBody;
      const idempotency = request.headers()['idempotency-key'];
      state.submissions.push({ authorization, idempotency, body });
      if (body.account_id !== account) {
        await route.fulfill({ status: 404, json: { error: { code: 'not_found' } } });
        return;
      }
      const identity = `${authorization}:${idempotency}`;
      let result = accepted.get(identity);
      if (!result) {
        result = message(`cccccccc-0000-4000-8000-${String(accepted.size + 1).padStart(12, '0')}`, body.content.text);
        accepted.set(identity, result);
        state.messages[account].unshift(result);
      }
      if (state.abortNextSend) {
        state.abortNextSend = false;
        // Models a committed API request whose HTTP response was lost.
        await route.abort('connectionfailed');
      } else {
        await route.fulfill({ status: 202, json: result });
      }
    } else if (url.pathname === '/v1/messages') {
      if (url.searchParams.get('account_id') !== account) {
        await route.fulfill({ status: 404, json: { error: { code: 'not_found' } } });
      } else if (isAlpha && state.delayAlpha) {
        state.held.push({ route, json: { items: state.messages[account] } });
      } else {
        await route.fulfill({ json: { items: state.messages[account] } });
      }
    } else if (url.pathname === '/v1/usage') {
      await route.fulfill({ json: {
        send_limit: 10000, reserved: 0, committed: state.messages[account].length,
        billing_mode: 'synthetic_non_monetary', synthetic: true,
      } });
    } else {
      await route.fulfill({ status: 404, json: { error: { code: 'mock_route_not_defined' } } });
    }
  });
  return state;
}

async function login(page: Page, key = ALPHA) {
  await page.getByRole('button', { name: 'API key', exact: true }).click();
  await page.getByLabel('Ключ API тестового пространства', { exact: true }).fill(key);
  await page.getByRole('button', { name: 'Открыть пространство →', exact: true }).click();
  await expect(page.getByText(key === ALPHA ? ALPHA_MARKER : BETA_MARKER, { exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: '↻ Обновить', exact: true })).toBeEnabled();
}

test('synthetic login, send and history render; saves reviewed screenshot', async ({ page }) => {
  const backend = await syntheticBackend(page);
  await page.goto('/');
  await login(page);
  await expect(page.getByRole('heading', { name: 'Проверка сообщений', exact: true })).toBeVisible();
  await expect(page.getByLabel(/^Текст сообщения/)).toHaveAttribute('maxlength', '4000');
  await page.getByLabel(/^Текст сообщения/).fill('Тестовое сообщение для локальной проверки');
  await page.getByRole('button', { name: 'Отправить в симулятор ↗', exact: true }).click();
  await expect(page.getByRole('status')).toContainText('Сообщение сохранено и принято в обработку');
  await expect(page.getByRole('cell').filter({ hasText: 'Тестовое сообщение для локальной проверки' })).toBeVisible();
  expect(backend.submissions).toHaveLength(1);
  expect(backend.submissions[0].body.account_id).toBe(ALPHA_ACCOUNT);
  expect(backend.submissions[0].idempotency).toMatch(/^[0-9a-f-]{36}$/);
  await expect(page.locator('.banner')).toContainText('синтетические');
  expect(await page.evaluate(() => ({ local: localStorage.length, session: sessionStorage.length }))).toEqual({ local: 0, session: 0 });
  const screenshot = fileURLToPath(new URL('../../../work/console-sandbox.png', import.meta.url));
  await mkdir(fileURLToPath(new URL('../../../work/', import.meta.url)), { recursive: true });
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.screenshot({ path: screenshot, fullPage: true, animations: 'disabled' });
});

test('ambiguous HTTP result retries the exact stored request and idempotency key', async ({ page }) => {
  const backend = await syntheticBackend(page);
  await page.goto('/');
  await login(page);
  backend.abortNextSend = true;
  await page.getByLabel(/^Текст сообщения/).fill('SYNTHETIC LOST RESPONSE');
  await page.getByRole('button', { name: 'Отправить в симулятор ↗', exact: true }).click();
  await expect(page.getByRole('alert')).toBeVisible();
  await page.getByRole('button', { name: 'Повторить тот же запрос', exact: true }).click();
  await expect(page.getByRole('status')).toContainText('Сообщение сохранено');
  expect(backend.submissions).toHaveLength(2);
  expect(backend.submissions[1]).toEqual(backend.submissions[0]);
  expect(backend.messages[ALPHA_ACCOUNT].filter(row => row.content.text === 'SYNTHETIC LOST RESPONSE')).toHaveLength(1);
});

test('late Alpha response cannot reveal Alpha data after logout and Beta login', async ({ page }) => {
  const backend = await syntheticBackend(page);
  await page.goto('/');
  await login(page);
  backend.delayAlpha = true;
  await page.getByRole('button', { name: '↻ Обновить', exact: true }).click();
  await expect.poll(() => backend.held.length).toBeGreaterThan(0);
  await page.getByRole('button', { name: 'Выйти', exact: true }).click();
  await login(page, BETA);
  await expect(page.getByText(ALPHA_MARKER, { exact: true })).toHaveCount(0);
  const late = page.waitForResponse(response => response.url().includes(`account_id=${ALPHA_ACCOUNT}`));
  await Promise.all(backend.held.splice(0).map(held => held.route.fulfill({ json: held.json })));
  await late;
  // Two rendering frames ensure the fulfilled response's state update had a chance to run.
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  await expect(page.getByText(BETA_MARKER, { exact: true })).toBeVisible();
  await expect(page.getByText(ALPHA_MARKER, { exact: true })).toHaveCount(0);
  await expect(page.getByRole('option', { name: 'Beta Simulator' })).toHaveCount(1);
  await expect(page.getByRole('option', { name: 'Alpha Simulator' })).toHaveCount(0);
});

test('RU/EN labels and document language switch without losing workspace', async ({ page }) => {
  await syntheticBackend(page);
  await page.goto('/');
  await login(page);
  await page.getByRole('button', { name: 'EN', exact: true }).click();
  await expect(page.locator('html')).toHaveAttribute('lang', 'en');
  await expect(page.getByRole('heading', { name: 'Message lab', exact: true })).toBeVisible();
  await expect(page.getByLabel(/^Message text/)).toBeVisible();
  await expect(page.getByText(ALPHA_MARKER, { exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'RU', exact: true }).click();
  await expect(page.locator('html')).toHaveAttribute('lang', 'ru');
  await expect(page.getByRole('heading', { name: 'Проверка сообщений', exact: true })).toBeVisible();
});

test('390px viewport keeps the document within its width with synthetic content', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await syntheticBackend(page);
  await page.goto('/');
  await login(page);
  await expect(page.getByLabel(/^Текст сообщения/)).toBeVisible();
  const dimensions = await page.evaluate(() => ({
    viewport: document.documentElement.clientWidth,
    document: document.documentElement.scrollWidth,
    body: document.body.scrollWidth,
  }));
  expect(dimensions.document).toBeLessThanOrEqual(dimensions.viewport + 1);
  expect(dimensions.body).toBeLessThanOrEqual(dimensions.viewport + 1);
});

