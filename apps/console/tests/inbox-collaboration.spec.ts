import { test, expect } from '@playwright/test';
import { ACCOUNT, SECOND, THREAD, OTHER, NOTE, MEMBER, COLLEAGUE, USER, CSRF, LABEL, REPLY, TIME, collaborationBackend, message, note, openInbox, openNotes, notePanel, mutations } from './inbox-collaboration-fixture';

test.use({ timezoneId: 'UTC' });

test('quarantine removal confirms the short receipt after a lost response and hides its tombstone', async ({ page }) => {
  const { state } = await collaborationBackend(page);
  Object.assign(state.thread, { media_uploads_available: true });
  const id = '29292929-2929-4292-8929-292929292929';
  const file = { upload_id: id, account_id: ACCOUNT, conversation_id: THREAD, display_filename: 'Synthetic list.txt',
    declared_bytes: 12, declared_mime: 'text/plain', plaintext_sha256: 'a'.repeat(64), created_at: TIME };
  const keys: string[] = [];
  let deleted = false;
  await page.route(`**/v1/conversations/${THREAD}/media?**`, async route => {
    expect(route.request().headers()['x-mp-bootstrap']).toBe('1');
    const item = { ...file, state: deleted ? 'deleted' : 'quarantined', version: deleted ? 3 : 2,
      allowed_actions: deleted ? [] : ['delete'] };
    return route.fulfill({ json: { items: [item], next_cursor: null } });
  });
  await page.route(`**/v1/media/${id}`, async route => {
    const request = route.request();
    expect(request.method()).toBe('DELETE');
    expect(request.postDataJSON()).toEqual({ expected_version: 2 });
    keys.push(request.headers()['idempotency-key']);
    if (!deleted) { deleted = true; return route.abort('failed'); }
    return route.fulfill({ json: { upload_id: id, state: 'deleted', version: 3, deleted_at: TIME,
      payload_expires_at: TIME, allowed_actions: [] } });
  });

  await openInbox(page);
  const panel = page.getByRole('region', { name: 'Файлы в карантине', exact: true });
  await panel.getByRole('button', { name: 'Файлы в карантине', exact: true }).click();
  await panel.getByRole('button', { name: `Удалить ${file.display_filename}`, exact: true }).click();
  await page.getByRole('dialog', { name: 'Удалить файл из карантина?', exact: true })
    .getByRole('button', { name: 'Подтвердить действие', exact: true }).click();
  await panel.getByRole('button', { name: 'Повторить запрос', exact: true }).click();
  await expect(panel.getByRole('status')).toContainText('Файл удалён из списка.');
  await expect(panel.getByRole('listitem')).toHaveCount(0);
  expect(keys).toHaveLength(2);
  expect(keys[0]).toMatch(/^[a-f0-9-]{36}$/);
  expect(keys[1]).toBe(keys[0]);
});

test('StrictMode replacement reads make initial private tools usable while the polling clock is paused', async ({ page }) => {
  await page.clock.install({ time: new Date(TIME) }); await page.clock.pauseAt(new Date(Date.parse(TIME) + 1000)); const { state } = await collaborationBackend(page); await openInbox(page);
  await openNotes(page); await expect(notePanel(page)).toContainText('Внутренних заметок нет.'); await expect(notePanel(page).getByRole('button', { name: 'Добавить заметку', exact: true })).toBeDisabled();
  await page.getByRole('button', { name: 'Метки диалога', exact: true }).click(); await expect(page.getByRole('region', { name: 'Метки диалога', exact: true }).getByRole('checkbox', { name: 'Follow up', exact: true })).toBeEnabled();
  await page.getByRole('button', { name: 'Совместная работа', exact: true }).click(); const tools = page.getByRole('region', { name: 'Совместная работа', exact: true }); await expect(tools.getByRole('region', { name: 'Очередь упоминаний', exact: true }).getByRole('button', { name: 'Обновить упоминания', exact: true })).toBeEnabled();
  await tools.getByRole('button', { name: 'Каталог меток', exact: true }).click(); await expect(tools.getByRole('region', { name: 'Каталог меток', exact: true }).getByRole('button', { name: 'Создать метку', exact: true })).toBeEnabled();
  await tools.getByRole('button', { name: 'Сохранённые ответы', exact: true }).click(); await expect(tools.getByRole('region', { name: 'Сохранённые ответы', exact: true }).getByRole('button', { name: 'Создать шаблон ответа', exact: true })).toBeEnabled();
  expect(state.requests.filter(item => item.method !== 'GET' && !item.path.endsWith('/seen'))).toEqual([]);
});

test('public legacy chat messages render in the conversation list and incoming/outgoing timeline with opaque IDs and microsecond UTC timestamps', async ({ page }) => {
  const errors: string[] = []; page.on('pageerror', error => errors.push(error.message)); const { state } = await collaborationBackend(page), chat = '9007199254740993';
  const incoming = message(1, 'Live customer text', 'live', 'inbound', { chat_id: chat }), outgoing = message(2, 'Legacy chat outgoing', 'live', 'outbound', { chat_id: chat });
  incoming.created_at = '2026-10-13T01:00:00.123456+00:00'; outgoing.created_at = '2026-10-13T01:00:01.654321+00:00';
  state.thread.destination = { kind: 'chat', id: chat }; state.thread.last_activity_at = outgoing.created_at; state.thread.last_message = outgoing; state.messages = [incoming, outgoing];
  await openInbox(page); await expect(page.locator('.inbox-conversation')).toContainText(`chat:${chat}`); await expect(page.locator('.inbox-conversation')).toContainText('Legacy chat outgoing');
  await expect(page.locator('.inbox-message')).toHaveCount(2); for (const item of await page.locator('.inbox-message').all()) await expect(item.locator('.inbox-message-evidence')).toContainText(`chat:${chat}`);
  await expect(page.getByRole('alert')).toHaveCount(0); expect(errors).toEqual([]);
});

test('numeric legacy chat IDs and ambiguous legacy/typed addresses remain unconfirmed instead of rendering a message', async ({ page }) => {
  const errors: string[] = []; page.on('pageerror', error => errors.push(error.message)); const { state } = await collaborationBackend(page);
  state.thread.last_message = message(1, 'Malformed list secret', 'live', 'inbound', { chat_id: 9007199254740993 }); await openInbox(page, false);
  await expect(page.getByRole('alert')).toContainText('response_unconfirmed'); await expect(page.locator('.inbox-conversation')).toHaveCount(0); await expect(page.getByText('Malformed list secret', { exact: true })).toHaveCount(0);
  state.thread.last_message = message(); state.messages = [message(1, 'Ambiguous timeline secret', 'live', 'inbound', { kind: 'user', id: 'user-1', chat_id: 'chat-1' })]; await page.reload(); await page.locator('.inbox-conversation').click();
  await expect(page.getByRole('alert')).toContainText('response_unconfirmed'); await expect(page.locator('.inbox-message')).toHaveCount(0); await expect(page.getByText('Ambiguous timeline secret', { exact: true })).toHaveCount(0); expect(errors).toEqual([]);
});

test('a structured internal note never sends a customer message, executes HTML or changes the customer draft', async ({ page }) => {
  const { state } = await collaborationBackend(page); await openInbox(page);
  await page.getByLabel('Ответ оператора', { exact: true }).fill('Customer draft remains'); await openNotes(page);
  const value = 'PRIVATE <img src=x onerror=alert(1)> @literal'; await notePanel(page).getByLabel('Текст внутренней заметки', { exact: true }).fill(value);
  await notePanel(page).getByLabel('Упомянуть сотрудника', { exact: true }).selectOption([COLLEAGUE]);
  await notePanel(page).getByRole('button', { name: 'Добавить заметку', exact: true }).click();
  await expect(notePanel(page)).toContainText(value); await expect(notePanel(page).locator('img')).toHaveCount(0);
  await expect(page.getByLabel('Ответ оператора', { exact: true })).toHaveValue('Customer draft remains');
  const request = mutations(state, `/v1/conversations/${THREAD}/notes`)[0]; expect(request.body).toEqual({ text: value, mention_membership_ids: [COLLEAGUE] }); expect(request.key).toMatch(/^[0-9a-f-]{36}$/); expect(request.headers['x-csrf-token']).toBe(CSRF); expect(request.headers['x-workspace-id']).toBeTruthy(); expect(request.headers.authorization).toBeUndefined();
  expect(mutations(state, `/v1/conversations/${THREAD}/messages`)).toHaveLength(0);
  expect(state.requests.filter(item => item.method !== 'GET' && ['/v1/messages', '/v1/events', '/v1/usage'].includes(item.path))).toHaveLength(0);
});

for (const failure of ['lost', 'malformed'] as const) test(`${failure} note acknowledgement freezes text, mention IDs and key across hidden panels and current GET`, async ({ page }) => {
  const { state } = await collaborationBackend(page), path = `/v1/conversations/${THREAD}/notes`; state[failure === 'lost' ? 'lost' : 'malformed'].add(path); await openInbox(page); await openNotes(page);
  await notePanel(page).getByLabel('Текст внутренней заметки', { exact: true }).fill('Frozen private note'); await notePanel(page).getByLabel('Упомянуть сотрудника', { exact: true }).selectOption([MEMBER]);
  await notePanel(page).getByRole('button', { name: 'Добавить заметку', exact: true }).click(); await expect(notePanel(page).getByRole('button', { name: 'Повторить действие заметки', exact: true })).toBeVisible();
  const original = mutations(state, path)[0]; await page.getByRole('button', { name: 'Внутренние заметки', exact: true }).click(); await page.getByRole('button', { name: 'Внутренние заметки', exact: true }).click();
  await notePanel(page).getByRole('button', { name: 'Обновить заметки', exact: true }).click(); await expect(notePanel(page).getByLabel('Текст внутренней заметки', { exact: true })).toBeDisabled();
  await notePanel(page).getByRole('button', { name: 'Повторить действие заметки', exact: true }).click(); await expect(notePanel(page).getByRole('button', { name: 'Повторить действие заметки', exact: true })).toHaveCount(0);
  const writes = mutations(state, path); expect(writes).toHaveLength(2); expect(writes[1].key).toBe(original.key); expect(writes[1].body).toEqual(original.body); expect(state.notes).toHaveLength(1);
});

test('note edit appends history, a CAS conflict requires a new explicit edit, and redaction hides all history text', async ({ page }) => {
  const { state, seedNote } = await collaborationBackend(page); seedNote(note('Original retained note')); await openInbox(page); await openNotes(page);
  await notePanel(page).getByRole('button', { name: 'Редактировать заметку', exact: true }).click(); await notePanel(page).getByLabel('Текст редактируемой заметки', { exact: true }).fill('Edited revision');
  state.conflict.add(`/v1/inbox-notes/${NOTE}`); await notePanel(page).getByRole('button', { name: 'Сохранить заметку', exact: true }).click(); await expect(notePanel(page).getByRole('alert')).toContainText('note_version_conflict');
  await expect(notePanel(page).getByLabel('Текст редактируемой заметки', { exact: true })).toHaveCount(0); expect(mutations(state, `/v1/inbox-notes/${NOTE}`)).toHaveLength(1);
  await notePanel(page).getByRole('button', { name: 'Редактировать заметку', exact: true }).click(); await notePanel(page).getByLabel('Текст редактируемой заметки', { exact: true }).fill('Explicit revised note'); await notePanel(page).getByRole('button', { name: 'Сохранить заметку', exact: true }).click();
  await expect(notePanel(page)).toContainText('Explicit revised note'); const edits = mutations(state, `/v1/inbox-notes/${NOTE}`); expect(edits[1].body.expected_version).toBe(2); expect(edits[1].key).not.toBe(edits[0].key);
  await notePanel(page).getByRole('button', { name: 'История заметки', exact: true }).click(); await expect(page.getByRole('region', { name: 'История внутренней заметки', exact: true })).toContainText('Original retained note');
  await notePanel(page).getByRole('button', { name: 'Скрыть текст заметки', exact: true }).click(); await page.getByRole('dialog').getByRole('button', { name: 'Отмена', exact: true }).click(); expect(mutations(state, `/v1/inbox-notes/${NOTE}/redact`)).toHaveLength(0);
  await notePanel(page).getByRole('button', { name: 'Скрыть текст заметки', exact: true }).click(); await page.getByRole('dialog').getByRole('button', { name: 'Подтвердить действие', exact: true }).click(); await expect(notePanel(page)).toContainText('Текст скрыт.');
  await notePanel(page).getByRole('button', { name: 'История заметки', exact: true }).click(); await expect(notePanel(page)).not.toContainText('Original retained note'); await expect(notePanel(page)).not.toContainText('Explicit revised note'); expect(mutations(state, `/v1/conversations/${THREAD}/messages`)).toHaveLength(0);
});

test('labels use their own CAS version; a lost label-set response retries the exact set without changing control or reply', async ({ page }) => {
  const { state } = await collaborationBackend(page); const path = `/v1/conversations/${THREAD}/labels`; state.lost.add(path); await openInbox(page);
  await page.getByRole('button', { name: 'Метки диалога', exact: true }).click(); const panel = page.getByRole('region', { name: 'Метки диалога', exact: true });
  await panel.getByRole('checkbox', { name: 'Follow up', exact: true }).check(); await panel.getByRole('button', { name: 'Сохранить метки диалога', exact: true }).click(); await expect(panel.getByRole('button', { name: 'Повторить набор меток', exact: true })).toBeVisible();
  const original = mutations(state, path)[0]; expect(original.body).toEqual({ expected_labels_version: 1, label_ids: [LABEL] }); await panel.getByRole('button', { name: 'Повторить набор меток', exact: true }).click(); await expect(panel.getByRole('button', { name: 'Повторить набор меток', exact: true })).toHaveCount(0);
  expect(mutations(state, path)[1].key).toBe(original.key); expect(mutations(state, path)[1].body).toEqual(original.body); expect(state.thread.control_version).toBe(1); expect(state.thread.labels.labels_version).toBe(2); expect(mutations(state, `/v1/conversations/${THREAD}/messages`)).toHaveLength(0);
});

test('manager label and saved-reply catalogs create, edit and archive with explicit confirmation', async ({ page }) => {
  const { state } = await collaborationBackend(page); state.labels = []; state.replies = []; await openInbox(page); await page.getByRole('button', { name: 'Совместная работа', exact: true }).click(); const tools = page.getByRole('region', { name: 'Совместная работа', exact: true });
  await tools.getByRole('button', { name: 'Каталог меток', exact: true }).click(); const labels = page.getByRole('region', { name: 'Каталог меток', exact: true }); await labels.getByRole('button', { name: 'Создать метку', exact: true }).click(); await labels.getByLabel('Название метки', { exact: true }).fill('Priority'); await labels.getByLabel('Цвет метки', { exact: true }).selectOption('purple'); await labels.getByRole('button', { name: 'Сохранить запись', exact: true }).click(); await expect(labels).toContainText('Priority');
  await labels.getByRole('button', { name: 'Редактировать запись', exact: true }).click(); await labels.getByLabel('Название метки', { exact: true }).fill('Renamed priority'); await labels.getByRole('button', { name: 'Сохранить запись', exact: true }).click(); await expect(labels).toContainText('Renamed priority');
  await labels.getByRole('button', { name: 'Архивировать', exact: true }).click(); await page.getByRole('dialog').getByRole('button', { name: 'Подтвердить действие', exact: true }).click(); await expect(labels).not.toContainText('Renamed priority'); await labels.getByRole('checkbox', { name: 'Показать архив', exact: true }).check(); await expect(labels).toContainText('Renamed priority');
  await tools.getByRole('button', { name: 'Сохранённые ответы', exact: true }).click(); const replies = page.getByRole('region', { name: 'Сохранённые ответы', exact: true }); await replies.getByRole('button', { name: 'Создать шаблон ответа', exact: true }).click(); await replies.getByLabel('Название шаблона', { exact: true }).fill('Support'); await replies.getByLabel('Текст шаблона', { exact: true }).fill('Plain saved reply'); await replies.getByRole('button', { name: 'Сохранить запись', exact: true }).click(); await expect(replies).toContainText('Plain saved reply');
  await replies.getByRole('button', { name: 'Редактировать запись', exact: true }).click(); await replies.getByLabel('Текст шаблона', { exact: true }).fill('Updated saved reply'); await replies.getByRole('button', { name: 'Сохранить запись', exact: true }).click(); await expect(replies).toContainText('Updated saved reply');
  await replies.getByRole('button', { name: 'Архивировать', exact: true }).click(); await page.getByRole('dialog').getByRole('button', { name: 'Подтвердить действие', exact: true }).click(); await expect(replies.getByRole('button', { name: 'Вставить в ответ', exact: true })).toHaveCount(0); expect(state.labels[0].version).toBe(3); expect(state.replies[0].version).toBe(3); expect(mutations(state, `/v1/conversations/${THREAD}/messages`)).toHaveLength(0);
});

test('saved reply supports cancel, append and replace; only the existing manual send submits customer text', async ({ page }) => {
  const { state } = await collaborationBackend(page); await openInbox(page); const draft = page.getByLabel('Ответ оператора', { exact: true }); await draft.fill('Existing'); await page.getByRole('button', { name: 'Выбрать сохранённый ответ', exact: true }).click();
  const picker = page.getByRole('region', { name: 'Сохранённые ответы', exact: true }); await picker.getByRole('button', { name: 'Вставить в ответ', exact: true }).click(); await page.getByRole('dialog').getByRole('button', { name: 'Отменить вставку', exact: true }).click(); await expect(draft).toHaveValue('Existing');
  await picker.getByRole('button', { name: 'Вставить в ответ', exact: true }).click(); await page.getByRole('dialog').getByRole('button', { name: 'Добавить к черновику', exact: true }).click(); await expect(draft).toHaveValue('Existing\nSaved plaintext reply');
  await picker.getByRole('button', { name: 'Вставить в ответ', exact: true }).click(); await page.getByRole('dialog').getByRole('button', { name: 'Заменить черновик', exact: true }).click(); await expect(draft).toHaveValue('Saved plaintext reply'); expect(mutations(state, `/v1/conversations/${THREAD}/messages`)).toHaveLength(0);
  await page.getByRole('button', { name: 'Отправить ответ', exact: true }).click(); expect(mutations(state, `/v1/conversations/${THREAD}/messages`)[0].body).toEqual({ text: 'Saved plaintext reply', expected_control_version: 1 });
});

test('an operator sees note and assigned label tools but no manager catalog mutations', async ({ page }) => {
  const { state } = await collaborationBackend(page, 'operator'); await openInbox(page); await openNotes(page); await notePanel(page).getByLabel('Текст внутренней заметки', { exact: true }).fill('Operator internal draft'); await expect(notePanel(page).getByRole('button', { name: 'Добавить заметку', exact: true })).toBeEnabled();
  await page.getByRole('button', { name: 'Метки диалога', exact: true }).click(); const assignedLabels = page.getByRole('region', { name: 'Метки диалога', exact: true }); await expect(assignedLabels.getByRole('checkbox', { name: 'Follow up', exact: true })).toBeEnabled();
  state.thread.assignee_membership_id = COLLEAGUE; state.thread.allowed_actions = ['resolve']; await page.getByRole('button', { name: 'Обновить inbox', exact: true }).click(); await expect(assignedLabels.getByRole('checkbox', { name: 'Follow up', exact: true })).toBeDisabled(); await expect(assignedLabels.getByRole('button', { name: 'Сохранить метки диалога', exact: true })).toHaveCount(0);
  await page.getByRole('button', { name: 'Совместная работа', exact: true }).click(); const tools = page.getByRole('region', { name: 'Совместная работа', exact: true }); await tools.getByRole('button', { name: 'Каталог меток', exact: true }).click(); await expect(page.getByRole('button', { name: 'Создать метку', exact: true })).toHaveCount(0); await expect(page.getByRole('button', { name: 'Редактировать запись', exact: true })).toHaveCount(0);
  await tools.getByRole('button', { name: 'Сохранённые ответы', exact: true }).click(); await expect(page.getByRole('button', { name: 'Создать шаблон ответа', exact: true })).toHaveCount(0); await expect(page.getByRole('button', { name: 'Вставить в ответ', exact: true })).toBeVisible(); expect(state.requests.filter(item => item.method !== 'GET' && /inbox-labels|saved-replies/.test(item.path))).toHaveLength(0);
});

test('typed server search opens notes and messages, preserves query scope and exposes no foreign account result', async ({ page }) => {
  const { state, seedNote } = await collaborationBackend(page); seedNote(); await openInbox(page); await page.getByRole('button', { name: 'Совместная работа', exact: true }).click(); const search = page.getByRole('region', { name: 'Поиск в аккаунте', exact: true }); await search.getByLabel('Поисковый запрос', { exact: true }).fill('PRIVATE'); await search.getByLabel('Искать в', { exact: true }).selectOption('notes'); await search.getByRole('button', { name: 'Найти', exact: true }).click();
  await expect(search).toContainText('Внутренняя заметка'); const request = state.requests.find(item => item.path === '/v1/inbox-search')!; expect(request.query.get('account_id')).toBe(ACCOUNT); expect(request.query.get('scope')).toBe('notes'); expect(request.query.get('q')).toBe('PRIVATE');
  await search.locator('article').filter({ hasText: NOTE }).getByRole('button', { name: 'Открыть результат', exact: true }).click(); await expect(notePanel(page)).toContainText(NOTE);
  await search.locator('article').filter({ hasText: 'Live customer match' }).getByRole('button', { name: 'Открыть результат', exact: true }).click(); await expect.poll(() => state.requests.filter(item => item.path.startsWith('/v1/messages/')).length).toBeGreaterThan(0);
  state.searchOverride = { items: [{ kind: 'note', id: NOTE, note_version: 1, account_id: SECOND, conversation_id: OTHER, created_at: TIME, snippet: 'FOREIGN PRIVATE HIT' }], has_more: false, next_cursor: null }; await search.getByRole('button', { name: 'Найти', exact: true }).click(); await expect(search).not.toContainText('FOREIGN PRIVATE HIT'); await expect(page.getByRole('region', { name: 'Совместная работа', exact: true }).getByRole('alert')).toContainText('response_unconfirmed');
});

test('an opened mention loads its authorized note and marks only the mention receipt', async ({ page }) => {
  const { state, seedNote } = await collaborationBackend(page); const item = note('Mention preview'); item.mentions = [{ user_id: 'edededed-eded-4ded-8ded-edededededed', membership_id: MEMBER }]; seedNote(item); await openInbox(page); await page.getByRole('button', { name: 'Совместная работа', exact: true }).click(); await page.getByRole('region', { name: 'Очередь упоминаний', exact: true }).getByRole('button', { name: 'Открыть упоминание', exact: true }).click();
  await expect(notePanel(page)).toContainText('Mention preview'); await notePanel(page).scrollIntoViewIfNeeded(); await expect.poll(() => state.requests.filter(item => item.path.includes('/v1/inbox-mentions/') && item.method === 'POST').length).toBe(1); expect(mutations(state, `/v1/conversations/${THREAD}/messages`)).toHaveLength(0); expect(state.thread.attention.needs_reply).toBe(true);
});

test('a new revision mention for the already focused note marks its own receipt once and preserves the private draft', async ({ page }) => {
  await page.clock.install({ time: new Date(TIME) }); await page.clock.pauseAt(new Date(Date.parse(TIME) + 1000)); const { state, seedNote } = await collaborationBackend(page), item = note('Mention revision one'); item.mentions = [{ user_id: USER, membership_id: MEMBER }]; seedNote(item); await openInbox(page);
  await page.getByRole('button', { name: 'Совместная работа', exact: true }).click(); const queue = page.getByRole('region', { name: 'Очередь упоминаний', exact: true }); await queue.getByRole('button', { name: 'Открыть упоминание', exact: true }).click(); await expect(notePanel(page)).toContainText('Mention revision one'); await notePanel(page).scrollIntoViewIfNeeded();
  const firstReceipt = state.mentionIds.get(`${NOTE}:1`)!; await expect.poll(() => mutations(state, `/v1/inbox-mentions/${firstReceipt}/seen`).length).toBe(1); const originalSeen = state.seenMentions.get(firstReceipt);
  await notePanel(page).getByRole('button', { name: 'Редактировать заметку', exact: true }).click(); await notePanel(page).getByLabel('Текст редактируемой заметки', { exact: true }).fill('Mention revision two'); await notePanel(page).getByRole('button', { name: 'Сохранить заметку', exact: true }).click(); await expect(notePanel(page)).toContainText('Mention revision two');
  await notePanel(page).getByLabel('Текст внутренней заметки', { exact: true }).fill('Keep this independent draft'); state.lost.add(`/v1/conversations/${THREAD}/notes`); await notePanel(page).getByRole('button', { name: 'Добавить заметку', exact: true }).click(); await expect(notePanel(page).getByRole('button', { name: 'Повторить действие заметки', exact: true })).toBeVisible(); const frozen = mutations(state, `/v1/conversations/${THREAD}/notes`)[0];
  await queue.getByRole('button', { name: 'Обновить упоминания', exact: true }).click(); await expect(queue).toContainText('Mention revision two'); const secondReceipt = state.mentionIds.get(`${NOTE}:2`)!; expect(secondReceipt).not.toBe(firstReceipt);
  await queue.getByRole('button', { name: 'Открыть упоминание', exact: true }).click(); await notePanel(page).scrollIntoViewIfNeeded(); await expect.poll(() => mutations(state, `/v1/inbox-mentions/${secondReceipt}/seen`).length).toBe(1); await expect(notePanel(page).getByLabel('Текст внутренней заметки', { exact: true })).toHaveValue('Keep this independent draft');
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange'))); await notePanel(page).getByRole('button', { name: 'Обновить заметки', exact: true }).click(); await expect(notePanel(page)).toContainText('Mention revision two'); await expect(notePanel(page).getByRole('button', { name: 'Повторить действие заметки', exact: true })).toBeVisible(); expect(mutations(state, `/v1/conversations/${THREAD}/notes`)).toEqual([frozen]); expect(mutations(state, `/v1/inbox-mentions/${secondReceipt}/seen`)).toHaveLength(1); expect(mutations(state, `/v1/inbox-mentions/${firstReceipt}/seen`)).toHaveLength(1); expect(state.seenMentions.get(firstReceipt)).toBe(originalSeen); expect(mutations(state, `/v1/conversations/${THREAD}/messages`)).toHaveLength(0);
});

test('panel read marks only visible live incoming and keeps needs-reply and provider status independent', async ({ page }) => {
  await page.addInitScript(() => { let visibility = 'hidden'; Object.defineProperty(document, 'visibilityState', { get: () => visibility }); (window as unknown as { setSyntheticVisibility: (value: string) => void }).setSyntheticVisibility = value => { visibility = value; document.dispatchEvent(new Event('visibilitychange')); }; });
  const { state } = await collaborationBackend(page); state.messages = [message(1), message(2, 'History is not a new incoming', 'history_import'), message(3, 'Outgoing is not inbound', 'public_api', 'outbound')]; await openInbox(page,false); await page.evaluate(() => (window as unknown as { setSyntheticVisibility: (value: string) => void }).setSyntheticVisibility('visible')); await expect(page.locator('.inbox-conversation').first()).toBeVisible(); await page.evaluate(() => (window as unknown as { setSyntheticVisibility: (value: string) => void }).setSyntheticVisibility('hidden')); await page.locator('.inbox-conversation').first().click(); await expect(page.getByRole('region', { name: 'Переписка диалога', exact: true })).toContainText('Live customer text'); expect(mutations(state, `/v1/conversations/${THREAD}/seen`)).toHaveLength(0);
  await page.locator('.inbox-message').first().scrollIntoViewIfNeeded(); await page.evaluate(() => (window as unknown as { setSyntheticVisibility: (value: string) => void }).setSyntheticVisibility('visible'));
  await expect.poll(() => mutations(state, `/v1/conversations/${THREAD}/seen`).length).toBe(1); expect(mutations(state, `/v1/conversations/${THREAD}/seen`)[0].body).toEqual({ incoming_sequence: 1 }); expect(mutations(state, `/v1/conversations/${THREAD}/seen`)[0].key).toBeUndefined(); expect(state.thread.attention.unread).toBe(false); expect(state.thread.attention.needs_reply).toBe(true); await expect(page.locator('.inbox-message').first()).toContainText('provider_accepted');
});

test('an incoming sequence arriving after the visible marker request remains unread until it is actually loaded and shown', async ({ page }) => {
  const { state } = await collaborationBackend(page); state.holdSeen = true; await openInbox(page); await page.locator('.inbox-message').first().scrollIntoViewIfNeeded(); await expect.poll(() => state.seenHeld.length).toBe(1);
  expect(mutations(state, `/v1/conversations/${THREAD}/seen`)[0].body).toEqual({ incoming_sequence: 1 }); state.thread.attention.last_inbound_live_sequence = 4; state.thread.attention.seen_inbound_sequence = 1; state.thread.attention.unread = true;
  state.holdSeen = false; await state.seenHeld[0].fulfill({ json: { conversation_id: THREAD, attention: state.thread.attention } });
  await expect(page.getByRole('region', { name: 'Переписка диалога', exact: true })).toContainText('Не прочитано в панели'); expect(mutations(state, `/v1/conversations/${THREAD}/seen`)).toHaveLength(1); expect(state.thread.attention.needs_reply).toBe(true);
});

test('private note polling joins a held read and clears loading at its bounded response deadline', async ({ page }) => {
  await page.clock.install({ time: new Date(TIME) }); await page.clock.pauseAt(new Date(Date.parse(TIME) + 1000)); const { state } = await collaborationBackend(page); await openInbox(page); await openNotes(page);
  const path = `/v1/conversations/${THREAD}/notes`, baseline = state.requests.filter(item => item.path === path && item.method === 'GET').length, heldBaseline = state.held.length;
  state.hold = path; await notePanel(page).getByRole('button', { name: 'Обновить заметки', exact: true }).click(); await expect.poll(() => state.held.length - heldBaseline).toBe(1);
  const readsSinceRefresh = () => state.requests.filter(item => item.path === path && item.method === 'GET').length - baseline;
  await page.clock.fastForward(5100); expect(readsSinceRefresh()).toBe(1); expect(state.held.length - heldBaseline).toBe(1);
  await page.clock.fastForward(9800); expect(readsSinceRefresh()).toBe(1); await expect(notePanel(page).getByRole('button', { name: 'Обновить заметки', exact: true })).toBeDisabled(); await page.clock.fastForward(200);
  await expect(notePanel(page).getByRole('alert')).toContainText('response_unconfirmed'); await expect(notePanel(page).getByRole('button', { name: 'Обновить заметки', exact: true })).toBeEnabled(); state.hold = '';
  await notePanel(page).getByRole('button', { name: 'Обновить заметки', exact: true }).click(); await expect(notePanel(page).getByLabel('Текст внутренней заметки', { exact: true })).toBeEnabled();
  expect(readsSinceRefresh()).toBeGreaterThanOrEqual(2); expect(readsSinceRefresh()).toBeLessThanOrEqual(3);
});

for (const status of [401, 403, 404]) test(`current ${status} purges private bodies, customer draft, catalogs and frozen note before reading a denial body`, async ({ page }) => {
  const { state, seedNote } = await collaborationBackend(page); seedNote(note('PRIVATE must disappear')); await openInbox(page); await page.getByLabel('Ответ оператора', { exact: true }).fill('Draft must disappear'); await openNotes(page); await expect(notePanel(page)).toContainText('PRIVATE must disappear'); state.deny = '/notes'; state.denialStatus = status;
  state.deny = ''; state.lost.add(`/v1/conversations/${THREAD}/notes`); await notePanel(page).getByLabel('Текст внутренней заметки', { exact: true }).fill('Frozen pending private note'); await notePanel(page).getByRole('button', { name: 'Добавить заметку', exact: true }).click(); await expect(notePanel(page).getByRole('button', { name: 'Повторить действие заметки', exact: true })).toBeVisible(); state.deny = '/notes';
  await notePanel(page).getByRole('button', { name: 'Обновить заметки', exact: true }).click(); await expect(page.getByText('PRIVATE must disappear', { exact: true })).toHaveCount(0); await expect(page.getByLabel('Ответ оператора', { exact: true })).toHaveCount(0); await expect(page.getByRole('region', { name: 'Внутренние заметки', exact: true })).toHaveCount(0);
});

test('a late old-account denied note cannot purge the selected account or restore a private draft', async ({ page }) => {
  const { state } = await collaborationBackend(page); await openInbox(page); await openNotes(page); state.hold = `/v1/conversations/${THREAD}/notes`; await notePanel(page).getByLabel('Текст внутренней заметки', { exact: true }).fill('Old private draft'); await notePanel(page).getByRole('button', { name: 'Добавить заметку', exact: true }).click(); await expect.poll(() => state.held.length).toBe(1);
  await page.getByLabel('Аккаунт inbox', { exact: true }).selectOption(SECOND); await page.locator('.inbox-conversation').first().click(); await expect(page.getByRole('region', { name: 'Переписка диалога', exact: true })).toContainText('Second account customer'); await state.held[0].fulfill({ status: 403, body: 'old account denied' }).catch(() => undefined); await expect(page.getByRole('region', { name: 'Переписка диалога', exact: true })).toContainText('Second account customer'); await expect(page.getByText('Old private draft', { exact: true })).toHaveCount(0);
});

test('malformed note GET is safe, disables note effects and cannot render a foreign private body', async ({ page }) => {
  const errors: string[] = []; page.on('pageerror', error => errors.push(error.message)); const { state } = await collaborationBackend(page); state.notesOverride = { items: [{ ...note('FOREIGN NOTE'), account_id: SECOND, version: 9007199254740992 }], next_before_note_sequence: null }; await openInbox(page); await page.getByRole('button', { name: 'Внутренние заметки', exact: true }).click(); await expect(notePanel(page).getByRole('alert')).toContainText('response_unconfirmed'); await expect(notePanel(page)).not.toContainText('FOREIGN NOTE'); await expect(notePanel(page).getByRole('button', { name: 'Добавить заметку', exact: true })).toBeDisabled(); expect(errors).toEqual([]);
});

test('saved IANA timezone survives cookie bootstrap and RU/EN switch independently of browser timezone on a narrow screen', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 }); await collaborationBackend(page); await openInbox(page); await expect(page.locator('.inbox-timezone')).toContainText('Asia/Novosibirsk'); await expect(page.locator('.inbox-message-meta').first()).toContainText('08:00:00'); await page.getByRole('button', { name: 'EN', exact: true }).click(); await expect(page.locator('.inbox-timezone')).toContainText('Asia/Novosibirsk'); await expect(page.locator('.inbox-message-meta').first()).toContainText('8:00:00'); expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy(); expect(await page.evaluate(() => [localStorage.length, sessionStorage.length])).toEqual([0, 0]);
});
