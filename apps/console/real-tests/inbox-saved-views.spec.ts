import { expect, test } from '@playwright/test';
import { randomUUID } from 'node:crypto';
import { api, ORIGIN, register } from './localIdentity';

test('workspace owner can reopen a personal Inbox view after reload', async ({ browser }) => {
  const context = await browser.newContext({ baseURL: ORIGIN });
  try {
    const actor = await register(context, `saved-view-${randomUUID()}@example.com`, true);
    const workspace = await api(actor, '/v1/workspaces', 'POST', { name: 'Saved views fixture', region: 'local' }, undefined, 201);
    const account = await api(actor, '/v1/accounts', 'POST', { name: 'Inbox view fixture', connector_type: 'simulator' }, workspace.id, 201);
    const page = await context.newPage();
    await page.goto(`/?workspace=${workspace.id}&account=${account.id}&view=inbox`);
    const openViews = () => page.getByRole('button', { name: 'Сохранённые представления', exact: true }).click();
    const panel = page.getByRole('region', { name: 'Сохранённые представления', exact: true });
    const sort = page.getByLabel('Сортировка диалогов', { exact: true });
    await page.getByRole('button', { name: 'Ожидают ответа', exact: true }).click();
    await sort.selectOption('oldest');
    await openViews();
    await panel.getByLabel('Название представления', { exact: true }).fill('Сначала давние');
    await panel.getByRole('button', { name: 'Сохранить текущие фильтры', exact: true }).click();
    await expect(panel.getByRole('button', { name: 'Сначала давние', exact: true })).toBeVisible();

    await page.reload();
    await expect(sort).toHaveValue('newest');
    await openViews();
    await panel.getByRole('button', { name: 'Сначала давние', exact: true }).click();
    await expect(sort).toHaveValue('oldest');
    await expect(page.getByRole('checkbox', { name: 'Требуют ответа', exact: true })).toBeChecked();
  } finally {
    await context.close();
  }
});
