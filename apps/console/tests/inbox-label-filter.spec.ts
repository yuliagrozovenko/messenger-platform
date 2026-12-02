import { test, expect } from '@playwright/test';
import { ACCOUNT, OTHER, SECOND, TIME, WORKSPACE, collaborationBackend, conversation, label, message, openInbox } from './inbox-collaboration-fixture';

for (const archived of [false, true]) {
  test(`an operator can discover an off-page conversation using an ${archived ? 'archived' : 'active'} account catalog label`, async ({ page }) => {
    const { state } = await collaborationBackend(page, 'operator'), catalogLabel = label();
    catalogLabel.name = archived ? 'Archived off-page topic' : 'Off-page topic'; catalogLabel.allowed_actions = [];
    catalogLabel.archived_at = archived ? TIME : null; state.labels = [catalogLabel]; state.thread.labels.items = [];
    const hidden = conversation(ACCOUNT, OTHER); hidden.destination = { kind: 'user', id: 'off-page-customer' }; hidden.labels.items = [catalogLabel];
    hidden.last_message = { ...message(1, 'Customer found by catalog label'), account_id: ACCOUNT, conversation_id: OTHER, destination: hidden.destination };
    await page.route('**/v1/conversations?**', async route => {
      const request = route.request(), url = new URL(request.url());
      if (url.searchParams.get('label_id') !== catalogLabel.id) return route.fallback();
      state.requests.push({ path: url.pathname, query: url.searchParams, method: request.method(), body: {}, headers: request.headers() });
      return route.fulfill({ json: { items: [hidden], next_cursor: null } });
    });
    await openInbox(page, false); await expect(page.locator('.inbox-conversation')).not.toContainText('off-page-customer');
    const filter = page.getByLabel('Фильтр по метке', { exact: true });
    await expect(filter.locator('option', { hasText: catalogLabel.name })).toHaveCount(0);
    await page.getByRole('button', { name: 'Совместная работа', exact: true }).click();
    await page.getByRole('region', { name: 'Совместная работа', exact: true }).getByRole('button', { name: 'Каталог меток', exact: true }).click();
    const catalog = page.getByRole('region', { name: 'Каталог меток', exact: true });
    if (archived) await catalog.getByRole('checkbox', { name: 'Показать архив', exact: true }).check();
    const entry = catalog.locator('.inbox-catalog-items > article').filter({ hasText: catalogLabel.id });
    await expect(entry).toContainText(catalogLabel.name); await expect(catalog.getByRole('button', { name: 'Редактировать запись', exact: true })).toHaveCount(0);
    await entry.getByRole('button', { name: 'Фильтровать диалоги', exact: true }).click();
    await expect(filter).toHaveValue(catalogLabel.id); await expect(filter.locator(`option[value="${catalogLabel.id}"]`)).toContainText(catalogLabel.name);
    await expect(page.locator('.inbox-conversation')).toContainText('off-page-customer'); await expect(page.locator('.inbox-conversation')).toContainText('Customer found by catalog label');
    const filtered = state.requests.filter(request => request.path === '/v1/conversations' && request.query.get('label_id') === catalogLabel.id);
    expect(filtered.length).toBeGreaterThan(0); for (const request of filtered) { expect(request.query.get('account_id')).toBe(ACCOUNT); expect(request.query.get('queue')).toBe('all'); expect(request.query.has('status')).toBe(false); expect(request.query.has('unread')).toBe(false); expect(request.query.has('needs_reply')).toBe(false); expect(request.headers['x-workspace-id']).toBe(WORKSPACE); expect(request.headers.authorization).toBeUndefined(); expect(request.query.has('cursor')).toBe(false); }
    expect(state.requests.filter(request => request.method !== 'GET' && /inbox-labels|saved-replies|\/notes|\/messages$/.test(request.path))).toHaveLength(0);
    await page.getByLabel('Аккаунт inbox', { exact: true }).selectOption(SECOND);
    await expect(filter).toHaveValue(''); await expect(filter.locator(`option[value="${catalogLabel.id}"]`)).toHaveCount(0);
    await expect(page.locator('.inbox-conversation')).not.toContainText('off-page-customer');
  });
}

test('quick queues replace advanced filters and keep requests scoped to the selected account', async ({ page }) => {
  const { state } = await collaborationBackend(page, 'operator');
  await openInbox(page, false);
  const queues = page.getByRole('group', { name: 'Быстрые очереди' });
  await expect(queues.getByRole('button', { name: 'Открытые без назначения' })).toHaveAttribute('aria-pressed', 'true');
  await page.getByRole('checkbox', { name: 'Непрочитанные в панели' }).check();
  await expect(queues.getByRole('button', { name: 'Открытые без назначения' })).toHaveAttribute('aria-pressed', 'false');

  for (const [label, queue, status, needsReply] of [
    ['Ожидают ответа', 'all', 'open', 'true'],
    ['Мои открытые', 'mine', 'open', null],
    ['Решённые', 'all', 'resolved', null],
  ] as const) {
    const button = queues.getByRole('button', { name: label, exact: true });
    const from = state.requests.length;
    await button.click();
    await expect(button).toHaveAttribute('aria-pressed', 'true');
    await expect.poll(() => state.requests.slice(from).find(request =>
      request.path === '/v1/conversations' && request.query.get('queue') === queue
        && request.query.get('status') === status && request.query.get('needs_reply') === needsReply
        && request.query.get('account_id') === ACCOUNT && !request.query.has('unread')
        && !request.query.has('label_id') && request.headers['x-workspace-id'] === WORKSPACE,
    )?.method).toBe('GET');
  }
});

test('Inbox requests server ordering without changing the selected account', async ({ page }) => {
  const { state } = await collaborationBackend(page, 'operator');
  await openInbox(page, false);
  const sort = page.getByLabel('Сортировка диалогов', { exact: true });
  const from = state.requests.length;
  await sort.selectOption('oldest');
  await expect.poll(() => state.requests.slice(from).some(request =>
    request.path === '/v1/conversations' && request.query.get('sort') === 'oldest'
      && request.query.get('account_id') === ACCOUNT && !request.query.has('cursor'),
  )).toBe(true);
});

test('a routing team can be created, assigned and used to filter the Inbox', async ({ page }) => {
  const { state } = await collaborationBackend(page, 'owner');
  const teams: { id: string; name: string; archived: boolean; member_ids: string[]; version: number; mine: boolean }[] = [];
  const views: Record<string, unknown>[] = [];
  Object.assign(state.thread, { team_assignment: { team: null, version: 0, can_assign: true } });
  let assignedTeam = '';
  let appliedFilter = '';
  await page.route('**/v1/conversations?**', route => {
    const url = new URL(route.request().url());
    if (url.searchParams.get('account_id') !== ACCOUNT) return route.fallback();
    appliedFilter = url.searchParams.get('team_id') ?? '';
    const items = !appliedFilter || appliedFilter === assignedTeam ? [state.thread] : [];
    return route.fulfill({ json: { items, next_cursor: null, teams_available: true } });
  });
  await page.route(`**/v1/accounts/${ACCOUNT}/inbox-teams`, route =>
    route.fulfill({ json: { items: teams, next_cursor: null, can_manage: true } }));
  await page.route(`**/v1/accounts/${ACCOUNT}/inbox-views`, route => {
    if (route.request().method() === 'GET') return route.fulfill({ json: { items: views, can_share: true } });
    const body = route.request().postDataJSON();
    expect(body.team_id).toBe(teams[0].id);
    const view = { ...body, can_delete: true };
    views.push(view);
    return route.fulfill({ status: 201, json: view });
  });
  await page.route(`**/v1/accounts/${ACCOUNT}/inbox-teams/*`, async route => {
    const body = route.request().postDataJSON();
    expect(body).toMatchObject({ name: 'Доставка', expected_version: 0, archived: false });
    expect(body.member_ids).toHaveLength(1);
    const id = new URL(route.request().url()).pathname.split('/').at(-1)!;
    const saved = { id, name: body.name, archived: false, member_ids: body.member_ids, version: 1, mine: true };
    teams.push(saved);
    return route.fulfill({ json: saved });
  });
  await page.route(`**/v1/accounts/${ACCOUNT}/inbox-team-assignments/${state.thread.id}`, async route => {
    const body = route.request().postDataJSON();
    expect(body).toEqual({ team_id: teams[0].id, expected_version: 0 });
    assignedTeam = body.team_id;
    const assignment = { team: { id: assignedTeam, name: 'Доставка', archived: false }, version: 1, can_assign: true };
    Object.assign(state.thread, { team_assignment: assignment });
    return route.fulfill({ json: { conversation_id: state.thread.id, ...assignment } });
  });
  await openInbox(page);
  await page.getByRole('button', { name: 'Команды маршрутизации', exact: true }).click();
  const panel = page.getByRole('region', { name: 'Команды маршрутизации', exact: true });
  await panel.getByRole('button', { name: 'Создать команду', exact: true }).click();
  await panel.getByRole('textbox', { name: 'Название команды', exact: true }).fill('Доставка');
  await panel.getByRole('checkbox', { name: /synthetic-inbox@example.com/ }).check();
  await panel.getByRole('button', { name: 'Сохранить команду', exact: true }).click();
  await expect(panel).toContainText('Моя команда');
  await page.getByRole('combobox', { name: 'Команда диалога', exact: true }).selectOption(teams[0].id);
  await page.getByRole('button', { name: 'Назначить команду', exact: true }).click();
  await expect(page.locator('.inbox-conversation')).toContainText('Доставка');
  const filter = page.getByRole('combobox', { name: 'Фильтр по команде', exact: true });
  await filter.selectOption(teams[0].id);
  await expect.poll(() => appliedFilter).toBe(teams[0].id);
  await expect(page.locator('.inbox-conversation')).toContainText('Доставка');
  await page.getByRole('button', { name: 'Сохранённые представления', exact: true }).click();
  const presets = page.getByRole('region', { name: 'Сохранённые представления', exact: true });
  await presets.getByRole('textbox', { name: 'Название представления', exact: true }).fill('Очередь доставки');
  await presets.getByRole('button', { name: 'Сохранить текущие фильтры', exact: true }).click();
  await page.getByRole('button', { name: 'Открытые без назначения', exact: true }).click();
  await expect(filter).toHaveValue('');
  await presets.getByRole('button', { name: 'Очередь доставки', exact: true }).click();
  await expect(filter).toHaveValue(teams[0].id);
  await expect.poll(() => appliedFilter).toBe(teams[0].id);
});

test('automatic routing stores the default team and personal availability separately', async ({ page }) => {
  const { state } = await collaborationBackend(page, 'owner');
  const team = '77777777-7777-4777-8777-777777777779';
  const path = `**/v1/accounts/${ACCOUNT}/inbox-auto-routing`;
  let settings = { enabled: false, default_team_id: null as string | null, version: 0 };
  let availability = { capacity: 5, occupied: 1, available_until: null as string | null, version: 0 };
  await page.route('**/v1/conversations?**', route =>
    route.fulfill({ json: { items: [state.thread], next_cursor: null, teams_available: true } }));
  await page.route(`**/v1/accounts/${ACCOUNT}/inbox-teams`, route => route.fulfill({ json: {
    items: [{ id: team, name: 'Доставка', archived: false, version: 1, mine: true, member_ids: [] }],
    next_cursor: null, can_manage: true,
  } }));
  await page.route(path, route => route.fulfill({ json: { settings, availability, can_manage: true } }));
  await page.route(path + '/settings', route => {
    expect(route.request().postDataJSON()).toEqual({ enabled: true, default_team_id: team, expected_version: 0 });
    settings = { enabled: true, default_team_id: team, version: 1 };
    return route.fulfill({ json: settings });
  });
  await page.route(path + '/availability', route => {
    expect(route.request().postDataJSON()).toEqual({ available: true, capacity: 2, expected_version: 0 });
    availability = { capacity: 2, occupied: 1, available_until: new Date(Date.now() + 28_800_000).toISOString(), version: 1 };
    return route.fulfill({ json: availability });
  });
  await openInbox(page, false);
  await page.getByRole('button', { name: 'Автоназначение', exact: true }).click();
  const rules = page.getByRole('region', { name: 'Правило аккаунта', exact: true });
  await rules.getByRole('checkbox', { name: 'Автоназначать новые входящие', exact: true }).check();
  await rules.getByRole('combobox', { name: 'Команда по умолчанию', exact: true }).selectOption(team);
  await rules.getByRole('button', { name: 'Сохранить правило', exact: true }).click();
  await expect(rules).toContainText('Автоназначение включено');
  const personal = page.getByRole('region', { name: 'Доступность оператора', exact: true });
  await personal.getByRole('checkbox', { name: 'Доступен на 8 часов', exact: true }).check();
  await personal.getByRole('spinbutton', { name: 'Лимит открытых диалогов', exact: true }).fill('2');
  await personal.getByRole('button', { name: 'Сохранить доступность', exact: true }).click();
  await expect(personal).toContainText('1 / 2');
  await expect(personal).toContainText('Доступен до');
});

test('a pending first reply refreshes at the server deadline and can be filtered', async ({ page }) => {
  const { state } = await collaborationBackend(page, 'operator');
  const listRequests: { overdue: boolean; background: boolean }[] = [];
  let deadline = 0;
  await page.route('**/v1/conversations?**', async route => {
    const request = route.request();
    const now = Date.now();
    deadline ||= now + 1800;
    const overdue = new URL(request.url()).searchParams.get('sla_overdue') === 'true';
    listRequests.push({ overdue, background: request.headers()['x-mp-background'] === '1' });
    const first_reply_sla = {
      state: now > deadline ? 'overdue' : 'pending', working_minutes: 1,
      received_at: new Date(deadline - 60_000).toISOString(), starts_at: new Date(deadline - 60_000).toISOString(),
      due_at: new Date(deadline).toISOString(), answered_at: null, checked_at: new Date(now).toISOString(),
    };
    return route.fulfill({ json: { items: [{ ...state.thread, first_reply_sla }], next_cursor: null,
      first_reply_sla_available: true } });
  });

  await openInbox(page, false);
  const row = page.locator('.inbox-conversation');
  await expect(row).toContainText('Первый ответ до');
  await expect(row).toContainText('Первый ответ просрочен', { timeout: 3800 });
  expect(listRequests.at(-1)).toEqual({ overdue: false, background: true });
  const filter = page.getByRole('button', { name: 'Просрочен первый ответ', exact: true });
  await filter.click();
  await expect(filter).toHaveAttribute('aria-pressed', 'true');
  await expect.poll(() => listRequests.some(request => request.overdue)).toBe(true);
});

test('contact card appears for an authorized detail and clears on account change', async ({ page }) => {
  const { state } = await collaborationBackend(page, 'operator');
  Object.assign(state.thread, {
    contact: { id: OTHER, account_id: ACCOUNT, provider_user_id: 'contact-fixture',
      identity_evidence: 'verified_fixture', created_at: TIME },
  });
  await openInbox(page);
  const card = page.getByRole('region', { name: 'Карточка контакта' });
  await expect(card).toContainText('contact-fixture');
  await expect(card).toContainText('verified_fixture');
  await page.getByLabel('Аккаунт inbox', { exact: true }).selectOption(SECOND);
  await expect(card).toHaveCount(0);
  await expect(page.getByText('contact-fixture', { exact: true })).toHaveCount(0);
});

test('a contact can be linked to a chat and its previous conversation opened from the card', async ({ page }) => {
  const { state } = await collaborationBackend(page, 'owner');
  await page.clock.install();
  const contactId = '77777777-7777-4777-8777-777777777779';
  const contact = { id: contactId, account_id: ACCOUNT, provider_user_id: 'demo-alina',
    identity_evidence: 'requested_destination', created_at: TIME };
  state.thread.destination = { kind: 'chat', id: 'delivery' };
  state.second = { ...conversation(ACCOUNT, OTHER), destination: { kind: 'user', id: 'demo-alina' } };
  Object.assign(state.thread, { contact_link: { contact_id: null, version: 0, can_edit: true } });
  Object.assign(state.second, { contact });
  await page.route(`**/v1/accounts/${ACCOUNT}/inbox-contact-directory?**`, async route => {
    expect(new URL(route.request().url()).searchParams.get('q')).toBe('Алина');
    return route.fulfill({ json: { items: [{ id: contactId, name: 'Алина Демо', provider_user_id: 'demo-alina' }],
      has_more: false } });
  });
  await page.route(`**/v1/accounts/${ACCOUNT}/inbox-contact-links/${state.thread.id}`, async route => {
    expect(route.request().postDataJSON()).toEqual({ contact_id: contactId, expected_version: 0 });
    const contactLink = { contact_id: contactId, version: 1, can_edit: true };
    Object.assign(state.thread, { contact_link: contactLink, contact });
    return route.fulfill({ json: { conversation_id: state.thread.id, contact_id: contactId, version: 1 } });
  });
  await page.route(`**/v1/accounts/${ACCOUNT}/inbox-contact-history/${contactId}**`, route => {
    const cursor = new URL(route.request().url()).searchParams.get('cursor');
    return route.fulfill({ json: { contact_id: contactId, next_cursor: cursor ? null : 'next',
      items: cursor
        ? [{ id: OTHER, destination_kind: 'user', destination_id: 'demo-alina', status: 'resolved', activity_at: TIME }]
        : [{ id: state.thread.id, destination_kind: 'chat', destination_id: 'delivery', status: 'open', activity_at: TIME }],
    } });
  });
  await openInbox(page);
  await page.getByRole('button', { name: 'Связать с контактом', exact: true }).click();
  await page.getByRole('textbox', { name: 'Имя или ID пользователя', exact: true }).fill('Алина');
  await page.getByRole('button', { name: 'Найти контакт', exact: true }).click();
  await page.getByRole('combobox', { name: 'Контакт', exact: true }).selectOption(contactId);
  await page.getByRole('button', { name: 'Сохранить связь', exact: true }).click();
  const card = page.getByRole('region', { name: 'Карточка контакта' });
  await expect(card).toContainText('Этот чат связан с контактом вручную.');
  await card.getByRole('button', { name: 'История обращений', exact: true }).click();
  const history = card.getByRole('region', { name: 'История обращений', exact: true });
  await expect(history).toContainText('Текущий диалог');
  await history.getByRole('button', { name: 'Ранние диалоги', exact: true }).click();
  await expect(history).toContainText('Решён');
  const listTick = page.waitForResponse(response => {
    const url = new URL(response.url());
    return url.pathname === '/v1/conversations' && url.searchParams.get('account_id') === ACCOUNT
      && response.request().headers()['x-mp-background'] === '1';
  });
  await page.clock.fastForward(6000);
  await listTick;
  await expect(history).toContainText('Решён');
  await history.getByRole('button', { name: 'Обновить историю', exact: true }).click();
  await expect(history).not.toContainText('Решён');
  await history.getByRole('button', { name: 'Ранние диалоги', exact: true }).click();
  await history.getByRole('button', { name: 'Открыть диалог', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'user:demo-alina', exact: true })).toBeVisible();
});

test('a manager can save the shared priority and see the updated badge in the queue', async ({ page }) => {
  const { state } = await collaborationBackend(page, 'owner');
  Object.assign(state.thread, { priority: { value: 'normal', version: 0, can_edit: true } });
  await page.route(`**/v1/accounts/${ACCOUNT}/inbox-priorities/${state.thread.id}`, async route => {
    expect(route.request().method()).toBe('PUT');
    expect(route.request().postDataJSON()).toEqual({ priority: 'urgent', expected_version: 0 });
    const priority = { value: 'urgent', version: 1, can_edit: true };
    Object.assign(state.thread, { priority });
    return route.fulfill({ json: { conversation_id: state.thread.id, ...priority } });
  });
  await openInbox(page);
  const select = page.getByRole('combobox', { name: 'Приоритет диалога', exact: true });
  await expect(select).toHaveValue('normal');
  await select.selectOption('urgent');
  await page.getByRole('button', { name: 'Сохранить приоритет', exact: true }).click();
  await expect(page.locator('.inbox-conversation')).toContainText('Приоритет: Срочный');
  await expect(select).toHaveValue('urgent');
  await expect(page.getByRole('button', { name: 'Сохранить приоритет', exact: true })).toBeDisabled();
});

test('a concurrent priority edit refreshes the form before the manager tries again', async ({ page }) => {
  const { state } = await collaborationBackend(page, 'owner');
  Object.assign(state.thread, { priority: { value: 'normal', version: 0, can_edit: true } });
  await page.route(`**/v1/accounts/${ACCOUNT}/inbox-priorities/${state.thread.id}`, async route => {
    const body = route.request().postDataJSON();
    if (body.expected_version === 0) {
      Object.assign(state.thread, { priority: { value: 'high', version: 1, can_edit: true } });
      return route.fulfill({ status: 409, json: { error: { code: 'priority_version_conflict' } } });
    }
    expect(body).toEqual({ priority: 'urgent', expected_version: 1 });
    const priority = { value: 'urgent', version: 2, can_edit: true };
    Object.assign(state.thread, { priority });
    return route.fulfill({ json: { conversation_id: state.thread.id, ...priority } });
  });
  await openInbox(page);
  const select = page.getByRole('combobox', { name: 'Приоритет диалога', exact: true });
  const save = page.getByRole('button', { name: 'Сохранить приоритет', exact: true });
  await select.selectOption('urgent');
  await save.click();
  await expect(page.getByRole('alert')).toContainText('Приоритет изменился');
  await expect(select).toHaveValue('high');
  await expect(save).toBeDisabled();
  await select.selectOption('urgent');
  await save.click();
  await expect(page.locator('.inbox-conversation')).toContainText('Приоритет: Срочный');
});

test('operators can see a shared priority with no edit control', async ({ page }) => {
  const { state } = await collaborationBackend(page, 'operator');
  Object.assign(state.thread, { priority: { value: 'high', version: 1, can_edit: false } });
  await openInbox(page);
  await expect(page.locator('.inbox-conversation')).toContainText('Приоритет: Высокий');
  await expect(page.getByRole('region', { name: 'Переписка диалога' })).toContainText('Приоритет: Высокий');
  await expect(page.getByRole('button', { name: 'Сохранить приоритет', exact: true })).toHaveCount(0);
});

test('a merge keeps the original history reachable and retries a lost response with the same intent', async ({ page }) => {
  const { state } = await collaborationBackend(page, 'owner');
  state.thread.destination = { kind: 'chat', id: 'merge-source' };
  state.second = { ...conversation(ACCOUNT, OTHER), destination: { kind: 'chat', id: 'merge-main' } };
  Object.assign(state.thread, { merge: { merged_into: null, has_sources: false, can_merge: true } });
  const sourceId = state.thread.id;
  const attempts: unknown[] = [];
  await page.route(`**/v1/accounts/${ACCOUNT}/inbox-merge-targets/${sourceId}?**`, route =>
    route.fulfill({ json: { items: [{ id: OTHER, destination_kind: 'chat', destination_id: 'merge-main',
      control_version: 1 }], has_more: false } }));
  await page.route(`**/v1/accounts/${ACCOUNT}/inbox-merges/${sourceId}`, async route => {
    const body = route.request().postDataJSON();
    attempts.push(body);
    expect(body).toMatchObject({ target_id: OTHER, source_version: 1, source_inbound_sequence: 1, target_version: 1 });
    Object.assign(state.thread, { status: 'resolved', merge: { merged_into: OTHER, has_sources: false, can_merge: false } });
    Object.assign(state.second, { merge: { merged_into: null, has_sources: true, can_merge: false } });
    if (attempts.length === 1) return route.abort();
    return route.fulfill({ status: 201, json: { id: body.id, source_id: sourceId, target_id: OTHER, merged_at: TIME } });
  });
  await page.route(`**/v1/accounts/${ACCOUNT}/inbox-merges/${OTHER}/sources`, route =>
    route.fulfill({ json: { items: [{ id: sourceId, destination_kind: 'chat', destination_id: 'merge-source',
      merged_at: TIME }], next_cursor: null } }));
  await openInbox(page);
  await page.getByRole('button', { name: 'Объединить с диалогом', exact: true }).click();
  await page.getByRole('combobox', { name: 'Основной диалог', exact: true }).selectOption(OTHER);
  await page.getByRole('button', { name: 'Объединить', exact: true }).click();
  const confirmation = page.getByRole('dialog', { name: 'Подтвердить объединение' });
  await expect(confirmation).toContainText('Чат · merge-main');
  await confirmation.getByRole('button', { name: 'Подтвердить действие', exact: true }).click();
  await page.getByRole('button', { name: 'Повторить прежний запрос', exact: true }).click();
  expect(attempts).toHaveLength(2);
  expect(attempts[1]).toEqual(attempts[0]);
  await expect(page.getByRole('heading', { name: 'chat:merge-main', exact: true })).toBeVisible();
  const sources = page.getByRole('region', { name: 'Присоединённые диалоги', exact: true });
  await expect(sources).toContainText('Чат · merge-source');
  await sources.getByRole('button', { name: 'Открыть историю', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'chat:merge-source', exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Открыть основной диалог', exact: true })).toBeVisible();
});

test('a snoozed dialog moves to the snoozed queue and can be resumed early', async ({ page }) => {
  const { state } = await collaborationBackend(page, 'owner');
  let snooze = { until: null as string | null, version: 0, can_edit: true };
  Object.assign(state.thread, { snooze });
  await page.route('**/v1/conversations?**', route => {
    const deferred = new URL(route.request().url()).searchParams.get('snoozed') === 'true';
    return route.fulfill({ json: { items: deferred === Boolean(snooze.until) ? [state.thread] : [], next_cursor: null } });
  });
  await page.route(`**/v1/accounts/${ACCOUNT}/inbox-snoozes/${state.thread.id}`, route => {
    const body = route.request().postDataJSON();
    expect(body.expected_version).toBe(snooze.version);
    expect(body.expected_inbound_sequence).toBe(1);
    snooze = { ...snooze, version: snooze.version + 1, until: body.until };
    Object.assign(state.thread, { snooze });
    return route.fulfill({ json: { conversation_id: state.thread.id, ...snooze } });
  });
  await openInbox(page);
  const future = new Date(Date.now() + 3_600_000).toISOString().slice(0, 16);
  await page.getByLabel('Отложить до (UTC)', { exact: true }).fill(future);
  await page.getByRole('button', { name: 'Отложить диалог', exact: true }).click();
  await expect(page.locator('.inbox-conversation')).toHaveCount(0);
  await page.getByRole('button', { name: 'Отложенные', exact: true }).click();
  await expect(page.locator('.inbox-conversation')).toContainText('Отложен до');
  await page.locator('.inbox-conversation').click();
  await page.getByRole('button', { name: 'Вернуть сейчас', exact: true }).click();
  await expect(page.locator('.inbox-conversation')).toHaveCount(0);
  await page.getByRole('button', { name: 'Открытые без назначения', exact: true }).click();
  await expect(page.locator('.inbox-conversation')).toContainText('Live customer text');
  expect(snooze).toMatchObject({ version: 2, until: null });
});

test('a confirmed transfer opens the destination account and offers an authorized return to the original', async ({ page }) => {
  const { state } = await collaborationBackend(page, 'owner');
  Object.assign(state.thread, { transfer: { sent: false, received: false, has_visible_sources: false,
    target: null, can_transfer: true } });
  const original = state.thread.id;
  await page.route(`**/v1/accounts/${ACCOUNT}/inbox-transfer-targets/${original}?**`, route => {
    expect(new URL(route.request().url()).searchParams.get('target_account_id')).toBe(SECOND);
    return route.fulfill({ json: { items: [{ id: OTHER, destination_kind: 'chat', destination_id: 'target',
      control_version: 1 }], has_more: false } });
  });
  state.second.destination = { kind: 'chat', id: 'target' };
  await page.route(`**/v1/accounts/${ACCOUNT}/inbox-transfers/${original}`, route => {
    const body = route.request().postDataJSON();
    expect(body).toMatchObject({ target_account_id: SECOND, target_id: OTHER, source_version: 1,
      source_inbound_sequence: 1, target_version: 1 });
    Object.assign(state.thread, { status: 'resolved', transfer: { sent: true, received: false, has_visible_sources: false,
      target: { account_id: SECOND, id: OTHER }, can_transfer: false } });
    Object.assign(state.second, { transfer_received: true, transfer: { sent: false, received: true,
      has_visible_sources: true, target: null, can_transfer: true } });
    return route.fulfill({ status: 201, json: { id: body.id, source_id: original, target_account_id: SECOND,
      target_id: OTHER, transferred_at: TIME } });
  });
  await page.route(`**/v1/accounts/${SECOND}/inbox-transfers/${OTHER}/sources`, route =>
    route.fulfill({ json: { items: [{ account_id: ACCOUNT, id: original }], next_cursor: null } }));
  await openInbox(page);
  await page.getByRole('button', { name: 'Передать в другой аккаунт', exact: true }).click();
  await page.getByRole('combobox', { name: 'Целевой аккаунт', exact: true }).selectOption(SECOND);
  await page.getByRole('combobox', { name: 'Целевой диалог', exact: true }).selectOption(OTHER);
  await page.getByRole('button', { name: 'Передать диалог', exact: true }).click();
  await page.getByRole('dialog', { name: 'Подтвердить передачу' })
    .getByRole('button', { name: 'Подтвердить действие', exact: true }).click();
  await expect(page.getByRole('combobox', { name: 'Аккаунт inbox', exact: true })).toHaveValue(SECOND);
  await expect(page.getByRole('heading', { name: 'chat:target', exact: true })).toBeVisible();
  await expect(page.locator('.inbox-conversation')).toContainText('Передано из другого аккаунта');
  await page.getByRole('button', { name: 'Показать исходные диалоги', exact: true }).click();
  await page.getByRole('button', { name: 'Открыть исходный диалог · First account', exact: true }).click();
  await expect(page.getByRole('combobox', { name: 'Аккаунт inbox', exact: true })).toHaveValue(ACCOUNT);
  await expect(page.getByRole('button', { name: 'Открыть целевой диалог', exact: true })).toBeVisible();
});

test('saved views load, save current filters and restore them on demand', async ({ page }) => {
  const { state } = await collaborationBackend(page, 'owner');
  const views: Record<string, unknown>[] = [];
  await page.route(`**/v1/accounts/${ACCOUNT}/inbox-views`, async route => {
    if (route.request().method() === 'GET') return route.fulfill({ json: { items: views, can_share: true } });
    const body = route.request().postDataJSON();
    views.push({ ...body, can_delete: true });
    return route.fulfill({ status: 201, json: views.at(-1) });
  });
  await openInbox(page, false);
  await page.getByRole('button', {name:'Ожидают ответа', exact:true}).click();
  await page.getByLabel('Сортировка диалогов', {exact:true}).selectOption('oldest');
  await page.getByRole('button', {name:'Сохранённые представления', exact:true}).click();
  const panel = page.getByRole('region', {name:'Сохранённые представления', exact:true});
  await panel.getByLabel('Название представления', {exact:true}).fill('Требуют внимания');
  await panel.getByLabel('Доступ', {exact:true}).selectOption('team');
  await panel.getByRole('button', {name:'Сохранить текущие фильтры', exact:true}).click();
  await expect(panel.getByRole('button', {name:'Требуют внимания', exact:true})).toBeVisible();
  expect(views[0]).toMatchObject({scope:'team', queue:'all', status:'open', sort:'oldest', needs_reply:true});

  await page.getByRole('button', {name:'Решённые', exact:true}).click();
  await page.getByLabel('Сортировка диалогов', {exact:true}).selectOption('newest');
  const from = state.requests.length;
  await panel.getByRole('button', {name:'Требуют внимания', exact:true}).click();
  await expect.poll(() => state.requests.slice(from).some(request =>
    request.path === '/v1/conversations' && request.query.get('sort') === 'oldest'
      && request.query.get('status') === 'open' && request.query.get('needs_reply') === 'true',
  )).toBe(true);
});

test('Inbox opens a saved favorite after the conversation selection is cleared', async ({ page }) => {
  const { state } = await collaborationBackend(page, 'operator');
  let favorites: { id: string; destination: typeof state.thread.destination }[] = [];
  await page.route(`**/v1/accounts/${ACCOUNT}/inbox-favorites**`, async route => {
    const method = route.request().method();
    if (method === 'GET') return route.fulfill({ json: { items: favorites } });
    favorites = method === 'PUT' ? [{ id: state.thread.id, destination: state.thread.destination }] : [];
    return route.fulfill({ status: 204 });
  });
  await openInbox(page);
  await page.getByRole('button', {name:'Избранное', exact:true}).click();
  const panel = page.getByRole('region', {name:'Избранные диалоги', exact:true});
  await panel.getByRole('button', {name:'Добавить открытый диалог', exact:true}).click();
  const linkName = `${state.thread.destination.kind}:${state.thread.destination.id}`;
  await expect(panel.getByRole('button', {name:linkName, exact:true})).toBeVisible();

  await page.reload();
  await page.getByRole('button', {name:'Избранное', exact:true}).click();
  await panel.getByRole('button', {name:linkName, exact:true}).click();
  await expect(page.getByRole('region', {name:'Переписка диалога', exact:true})).toContainText('Live customer text');
});

test('contact profiles support versioned editing and safe recovery from a conflicting edit', async ({ page }) => {
  const { state } = await collaborationBackend(page, 'owner');
  Object.assign(state.thread, {
    contact: { id: OTHER, account_id: ACCOUNT, provider_user_id: 'contact-profile-fixture',
      identity_evidence: 'requested_destination', created_at: TIME },
  });
  let profile = { contact_id: OTHER, name: '', organization: '', version: 0, can_edit: true, attributes: [] };
  await page.route(`**/v1/accounts/${ACCOUNT}/inbox-contact-profiles/${OTHER}`, async route => {
    if (route.request().method() === 'GET') return route.fulfill({ json: profile });
    const data = route.request().postDataJSON();
    if (data.expected_version !== profile.version) {
      return route.fulfill({ status:409, json:{error:{code:'contact_profile_version_conflict'}} });
    }
    profile = {...profile, name:data.name, organization:data.organization, attributes:data.attributes, version:profile.version+1};
    return route.fulfill({json:profile});
  });
  await openInbox(page);
  await page.getByRole('button', {name:'Профиль клиента', exact:true}).click();
  const panel = page.getByRole('region', {name:'Профиль клиента', exact:true});
  const name = panel.getByLabel('Имя клиента', {exact:true});
  const save = panel.getByRole('button', {name:'Сохранить профиль', exact:true});
  await name.fill('Тестовый клиент');
  await panel.getByLabel('Организация', {exact:true}).fill('Тестовая команда');
  const add = panel.getByRole('button', {name:'Добавить поле', exact:true});
  await add.click();
  await panel.getByLabel('Название поля 1', {exact:true}).fill('Регион');
  await panel.getByLabel('Значение поля 1', {exact:true}).fill('Сибирь');
  await add.click();
  await panel.getByLabel('Название поля 2', {exact:true}).fill('регион');
  await panel.getByLabel('Значение поля 2', {exact:true}).fill('Дубликат');
  await expect(save).toBeDisabled();
  await panel.getByRole('button', {name:'Удалить поле 2', exact:true}).click();
  await save.click();
  expect(profile.attributes).toEqual([{label:'Регион', value:'Сибирь'}]);
  await expect(panel.getByRole('status')).toContainText('Профиль сохранён.');
  profile = {...profile, name:'Обновление коллеги', version:2};
  await name.fill('Мой черновик');
  await save.click();
  await expect(panel.getByRole('alert')).toContainText('Профиль уже изменился.');
  await expect(name).toHaveValue('Мой черновик');
  await panel.getByRole('button', {name:'Загрузить актуальный профиль', exact:true}).click();
  await expect(name).toHaveValue('Обновление коллеги');
  await expect(panel.getByLabel('Значение поля 1', {exact:true})).toHaveValue('Сибирь');
  await panel.getByRole('button', {name:'Удалить поле 1', exact:true}).click();
  await save.click();
  await expect(panel.getByRole('status')).toContainText('Профиль сохранён.');
  expect(profile.attributes).toEqual([]);
});
