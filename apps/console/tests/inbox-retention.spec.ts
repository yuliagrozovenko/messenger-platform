import { test, expect, type Page } from '@playwright/test';
import { COLLEAGUE, TIME, THREAD, collaborationBackend, note, notePanel, openInbox, openNotes } from './inbox-collaboration-fixture';

type Backend = Awaited<ReturnType<typeof collaborationBackend>>;
const notePath = `/v1/conversations/${THREAD}/notes`;
const otherActor = { user_id: 'efefefef-efef-4fef-8fef-efefefefefef', membership_id: COLLEAGUE };
const id = (sequence: number) => `77777777-7777-4777-8777-${String(sequence).padStart(12, '0')}`;
const rows = (page: Page) => notePanel(page).locator('.inbox-note-list > article');
const row = (page: Page, noteId: string) => rows(page).filter({ hasText: noteId });
const history = (page: Page) => page.getByRole('region', { name: 'История внутренней заметки', exact: true });

async function frozenClock(page: Page) {
  await page.clock.install({ time: new Date(TIME) });
  await page.clock.pauseAt(new Date(Date.parse(TIME) + 1000));
}

function seedNotes(backend: Backend, count: number) {
  return Array.from({ length: count }, (_, index) => {
    const sequence = index + 1, item = note(`Retained private note ${sequence}`);
    item.id = id(sequence); item.note_sequence = sequence;
    return backend.seedNote(item);
  });
}

function externalRedaction(backend: Backend, item: ReturnType<typeof note>) {
  // A different actor changed the authoritative server state, without this page
  // issuing a command or receiving its frozen receipt.
  item.version += 1; item.redacted = true; item.text = null; item.mentions = []; item.allowed_actions = [];
  const revisions = backend.state.histories.get(item.id)!;
  for (const revision of revisions) { revision.text = null; revision.redacted = true; revision.mentions = []; }
  revisions.unshift({ id: '55555555-5555-4555-8555-555555555558', note_id: item.id, version: item.version, action: 'redact', text: null, redacted: true, content_expired: false, occurred_at: TIME, actor: otherActor, mentions: [], synthetic: true });
}

function assertNoNoteOrSendCommands(backend: Backend) {
  expect(backend.state.requests.filter(request => request.method !== 'GET' && (request.path.includes('/notes') || request.path.includes('/inbox-notes/') || request.path === `/v1/conversations/${THREAD}/messages`))).toHaveLength(0);
}

for (const refresh of ['manual', 'poll'] as const) {
  test(`${refresh} refresh replaces an older loaded note with the other actor's redaction tombstone`, async ({ page }) => {
    await frozenClock(page); const backend = await collaborationBackend(page), seeded = seedNotes(backend, 120), target = seeded[24], oldBody = target.text!;
    await openInbox(page); await openNotes(page); await expect(rows(page)).toHaveCount(50);
    await expect(notePanel(page).getByText(oldBody, { exact: true })).toHaveCount(0);
    await notePanel(page).getByRole('button', { name: 'Ранние заметки', exact: true }).click(); await expect(rows(page)).toHaveCount(100);
    await expect(row(page, target.id).getByText(oldBody, { exact: true })).toBeVisible();
    await notePanel(page).getByLabel('Текст внутренней заметки', { exact: true }).fill('Unsaved private draft survives refresh');
    externalRedaction(backend, target);
    if (refresh === 'manual') await notePanel(page).getByRole('button', { name: 'Обновить заметки', exact: true }).click();
    else await page.clock.fastForward(5100);
    await expect(row(page, target.id)).toContainText('Текст скрыт.'); await expect(notePanel(page).getByText(oldBody, { exact: true })).toHaveCount(0);
    await expect(rows(page)).toHaveCount(100); await expect(row(page, target.id).getByRole('button', { name: 'Редактировать заметку', exact: true })).toHaveCount(0);
    await expect(notePanel(page).getByLabel('Текст внутренней заметки', { exact: true })).toHaveValue('Unsaved private draft survives refresh');
    expect(backend.state.requests.some(request => request.path === notePath && request.query.has('before_note_sequence'))).toBe(true);
    assertNoNoteOrSendCommands(backend);
  });
}

test('history refresh hides an expired old revision while the current revision remains readable', async ({ page }) => {
  await frozenClock(page); const backend = await collaborationBackend(page), current = backend.seedNote(note('Current unexpired revision'));
  current.version = 2;
  const revisions = [
    { id: '55555555-5555-4555-8555-555555555552', note_id: current.id, version: 2, action: 'edit', text: current.text, content_expired: false, redacted: false, occurred_at: TIME, actor: current.author, mentions: [], synthetic: true },
    { id: '55555555-5555-4555-8555-555555555551', note_id: current.id, version: 1, action: 'create', text: 'Old revision reaches its own retention deadline' as string | null, content_expired: false, redacted: false, occurred_at: TIME, actor: current.author, mentions: [], synthetic: true },
  ];
  backend.state.histories.set(current.id, revisions);
  await openInbox(page); await openNotes(page); await row(page, current.id).getByRole('button', { name: 'История заметки', exact: true }).click();
  await expect(history(page)).toContainText('Old revision reaches its own retention deadline'); await expect(history(page)).toContainText('Current unexpired revision');
  revisions[1].text = null; revisions[1].content_expired = true;
  const firstRead = backend.state.requests.length;
  await notePanel(page).getByRole('button', { name: 'Обновить заметки', exact: true }).click();
  await expect(history(page).getByText('Old revision reaches its own retention deadline', { exact: true })).toHaveCount(0);
  await expect(history(page)).toContainText('Текст недоступен по retention.'); await expect(history(page)).toContainText('Current unexpired revision');
  await expect(row(page, current.id)).toContainText('Current unexpired revision'); await expect(history(page).locator('article')).toHaveCount(2);
  expect(backend.state.requests.slice(firstRead).some(request => request.method === 'GET' && request.path === `/v1/inbox-notes/${current.id}/revisions`)).toBe(true);
  assertNoNoteOrSendCommands(backend);
});

test('refresh of the maximum loaded note window uses at most five bounded pages and updates its oldest retained rows', async ({ page }) => {
  await frozenClock(page); const backend = await collaborationBackend(page), seeded = seedNotes(backend, 550), target = seeded[74], oldBody = target.text!;
  await openInbox(page); await openNotes(page); await expect(rows(page)).toHaveCount(50);
  for (let expected = 100; expected <= 500; expected += 50) {
    await notePanel(page).getByRole('button', { name: 'Ранние заметки', exact: true }).click(); await expect(rows(page)).toHaveCount(expected);
  }
  await expect(notePanel(page).getByRole('button', { name: 'Ранние заметки', exact: true })).toHaveCount(0);
  await expect(row(page, target.id)).toContainText(oldBody); externalRedaction(backend, target);
  const firstRead = backend.state.requests.length;
  await notePanel(page).getByRole('button', { name: 'Обновить заметки', exact: true }).click();
  await expect(row(page, target.id)).toContainText('Текст скрыт.'); await expect(rows(page)).toHaveCount(500);
  await expect(notePanel(page).getByText(oldBody, { exact: true })).toHaveCount(0);
  await expect(notePanel(page).getByRole('button', { name: 'Обновить заметки', exact: true })).toBeEnabled();
  const reads = backend.state.requests.slice(firstRead).filter(request => request.method === 'GET' && request.path === notePath);
  expect(reads.length).toBeGreaterThan(0); expect(reads.length).toBeLessThanOrEqual(5);
  expect(reads.reduce((total, request) => total + Number(request.query.get('limit')), 0)).toBeLessThanOrEqual(500);
  for (const request of reads) { const limit = Number(request.query.get('limit')); expect(Number.isInteger(limit)).toBe(true); expect(limit).toBeGreaterThan(0); expect(limit).toBeLessThanOrEqual(100); }
  expect(reads[0].query.has('before_note_sequence')).toBe(false);
  for (let index = 1; index < reads.length; index += 1) { expect(reads[index].query.has('before_note_sequence')).toBe(true); if (index > 1) expect(Number(reads[index].query.get('before_note_sequence'))).toBeLessThan(Number(reads[index - 1].query.get('before_note_sequence'))); }
  assertNoNoteOrSendCommands(backend);
});
