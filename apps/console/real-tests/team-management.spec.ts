import { expect, test } from '@playwright/test';
import { randomUUID } from 'node:crypto';
import { api, inviteBillingViewer, ORIGIN, register } from './localIdentity';

test('workspace owner grants and revokes an account-scoped team role', async ({ browser }) => {
  const ownerContext = await browser.newContext({ baseURL: ORIGIN });
  const teammateContext = await browser.newContext({ baseURL: ORIGIN });
  try {
    const suffix = randomUUID();
    const owner = await register(ownerContext, `owner-${suffix}@example.com`, true);
    const teammate = await register(teammateContext, `teammate-${suffix}@example.com`);
    const workspace = await api(owner, '/v1/workspaces', 'POST', { name: 'Team console fixture', region: 'local' }, undefined, 201);
    const a = await api(owner, '/v1/accounts', 'POST', { name: 'Support console fixture', connector_type: 'simulator' }, workspace.id, 201);
    await api(owner, '/v1/accounts', 'POST', { name: 'Private console fixture', connector_type: 'simulator' }, workspace.id, 201);
    await inviteBillingViewer(owner, teammate, workspace.id);
    await api(owner, `/v1/accounts/${a.id}/start`, 'POST', undefined, workspace.id);

    const page = await ownerContext.newPage();
    await page.goto(`/?workspace=${workspace.id}&account=${a.id}&view=access`);
    await page.getByRole('button', { name: 'Остановить', exact: true }).click();
    await page.getByRole('button', { name: 'Подтвердить действие', exact: true }).click();
    await expect(page.getByRole('button', { name: 'Запустить', exact: true })).toBeVisible();
    await page.getByRole('button', { name: 'Запустить', exact: true }).click();
    await expect(page.getByRole('button', { name: 'Перезапустить', exact: true })).toBeVisible();
    await page.getByText('Участники и роли', { exact: true }).click();
    const team = page.getByRole('region', { name: 'Участники команды' });
    await team.getByRole('searchbox').fill(teammate.email);
    await expect(team.getByRole('listitem')).toHaveCount(1);

    const edit = team.getByRole('button', { name: `Изменить доступ: ${teammate.email}` });
    await edit.click();
    const form = team.getByRole('form', { name: 'Права участника' });
    await form.getByLabel('Роль участника').selectOption('operator');
    await form.getByLabel('Support console fixture', { exact: true }).check();
    await form.getByRole('button', { name: 'Сохранить права' }).click();
    await expect(team.getByRole('status')).toContainText('Права участника обновлены.');
    await expect(team.getByRole('listitem')).toContainText('Оператор');
    const visible = await api(teammate, '/v1/accounts', 'GET', undefined, workspace.id);
    expect(visible.items.map((row: { id: string }) => row.id)).toEqual([a.id]);

    await edit.click();
    await form.getByLabel('Состояние доступа').selectOption('revoked');
    await form.getByRole('button', { name: 'Сохранить права' }).click();
    await expect(team.getByRole('listitem')).toContainText('Доступ отозван');
    await api(teammate, '/v1/accounts', 'GET', undefined, workspace.id, 404);
  } finally {
    await Promise.all([ownerContext.close(), teammateContext.close()]);
  }
});
