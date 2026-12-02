import { useRef, useState } from 'react';
import InboxConfirm from './InboxConfirm';
import { date, integer, record, text, Unconfirmed, usePrivatePanel, uuid, type PrivateRequest } from './inboxPrivate';
import { useInboxRefresh } from './inboxRefresh';

const MAX_BYTES = 2 * 1024 * 1024;
const PAGE_SIZE = 20;

type Mime = 'image/png' | 'text/plain';
type Item = {
  upload_id: string; display_filename: string; declared_bytes: number; declared_mime: Mime;
  plaintext_sha256: string; state: 'reserved' | 'quarantined' | 'expired' | 'deleted'; version: number;
  created_at: string; allowed_actions: 'delete'[];
};
type Page = { items: Item[]; next: string | null };
type Upload = { kind: 'upload'; key: string; file: File; mime: Mime; digest?: string;
  reservation?: { id: string; ticket: string } };
type Deletion = { kind: 'delete'; key: string; item: Item };
type Command = Upload | Deletion;

function parseItem(value: unknown, account: string, conversation: string): Item {
  if (!record(value) || !uuid(value.upload_id) || value.upload_id !== value.upload_id.toLowerCase()
    || value.conversation_id !== conversation || value.account_id !== account
    || !text(value.display_filename, 256) || !integer(value.declared_bytes, 1) || value.declared_bytes > MAX_BYTES
    || (value.declared_mime !== 'image/png' && value.declared_mime !== 'text/plain')
    || typeof value.plaintext_sha256 !== 'string' || !/^[0-9a-f]{64}$/.test(value.plaintext_sha256)
    || typeof value.state !== 'string' || !['reserved', 'quarantined', 'expired', 'deleted'].includes(value.state)
    || !integer(value.version, 1)
    || !date(value.created_at) || !Array.isArray(value.allowed_actions) || value.allowed_actions.length > 1
    || !value.allowed_actions.every(action => action === 'delete')) throw new Unconfirmed();
  return value as unknown as Item;
}

function token(value: unknown): value is string {
  return typeof value === 'string' && value.length <= 4096 && /^[A-Za-z0-9_.-]+$/.test(value);
}

function fileMime(file: File): Mime | null {
  if (file.type === 'image/png' || file.type === 'text/plain') return file.type;
  if (file.type) return null;
  if (/\.png$/i.test(file.name)) return 'image/png';
  return /\.txt$/i.test(file.name) ? 'text/plain' : null;
}

function matches(item: Item, upload: Upload) {
  return item.display_filename === upload.file.name && item.declared_bytes === upload.file.size
    && item.declared_mime === upload.mime && item.plaintext_sha256 === upload.digest;
}

export default function InboxMedia({ account, conversation, lang, request, formatDate }: {
  account: string; conversation: string; lang: 'ru' | 'en'; request: PrivateRequest;
  formatDate: (value: string) => string;
}) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const heading = t('Файлы в карантине', 'Quarantined files');
  const fileLabel = t('Выбрать файл', 'Choose a file');
  const panel = usePrivatePanel(request);
  const [open, setOpen] = useState(false);
  const [page, setPage] = useState<Page | null>(null);
  const [loading, setLoading] = useState(false);
  const [listError, setListError] = useState(false);
  const [file, selectFile] = useState<{ file: File; mime: Mime } | null>(null);
  const [working, setWorking] = useState(false);
  const [retry, setRetry] = useState<Command | null>(null);
  const [confirm, setConfirm] = useState<Item | null>(null);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  const input = useRef<HTMLInputElement>(null);
  const cursor = useRef<string | null>(null);
  const reading = useRef(false);
  const writing = useRef(false);
  const locked = working || retry !== null;
  const path = `/v1/conversations/${conversation}/media`;

  async function load(after: string | null, background = false) {
    if (reading.current) return false;
    reading.current = true;
    setLoading(true);
    try {
      const query = new URLSearchParams({ limit: String(PAGE_SIZE) });
      if (after) query.set('cursor', after);
      const result = await panel.api(`${path}?${query}`, { headers: {
        'X-MP-Bootstrap': '1', ...(background ? { 'X-MP-Background': '1' } : {}),
      } });
      if (!record(result) || !Array.isArray(result.items) || result.items.length > PAGE_SIZE
        || (result.next_cursor !== null && !token(result.next_cursor))) throw new Unconfirmed();
      const items = result.items.map(item => parseItem(item, account, conversation)).filter(item => item.state !== 'deleted');
      cursor.current = after;
      setPage({ items, next: result.next_cursor });
      setListError(false);
    } catch { if (panel.alive.current) setListError(true); }
    finally {
      reading.current = false;
      if (panel.alive.current) setLoading(false);
    }
  }

  useInboxRefresh(['thread'], () => load(cursor.current, true), open, !loading && !working);

  function clearFile() {
    selectFile(null);
    if (input.current) input.current.value = '';
  }

  async function upload(command: Upload) {
    if (!command.digest) {
      const bytes = await command.file.arrayBuffer();
      const hash = await crypto.subtle.digest('SHA-256', bytes);
      command.digest = Array.from(new Uint8Array(hash), byte => byte.toString(16).padStart(2, '0')).join('');
    }
    if (!command.reservation) {
      const reserved = await panel.api('/v1/media/uploads', {
        method: 'POST', headers: { 'Idempotency-Key': command.key }, body: JSON.stringify({
          conversation_id: conversation, byte_length: command.file.size, sha256: command.digest,
          media_type: command.mime, display_filename: command.file.name,
        }),
      });
      const item = parseItem(reserved, account, conversation);
      if (item.state !== 'reserved' || !matches(item, command) || !record(reserved)) throw new Unconfirmed();
      if (reserved.upload_ticket === null) throw new Error('media_upload_expired');
      if (!token(reserved.upload_ticket)) throw new Unconfirmed();
      command.reservation = { id: item.upload_id, ticket: reserved.upload_ticket };
    }
    const { id, ticket } = command.reservation;
    const item = parseItem(await panel.api(`/v1/media/uploads/${id}/content`, {
      method: 'PUT', headers: { 'Content-Type': 'application/octet-stream', 'X-Media-Upload-Ticket': ticket },
      body: command.file,
    }), account, conversation);
    if (item.upload_id !== id || item.state !== 'quarantined' || !matches(item, command)) throw new Unconfirmed();
  }

  async function run(command: Command) {
    if (writing.current) return;
    writing.current = true;
    setWorking(true);
    setError('');
    setNotice('');
    try {
      if (command.kind === 'upload') {
        await upload(command);
        clearFile();
        setNotice(t('Файл загружен в карантин.', 'The file was uploaded to quarantine.'));
      } else {
        const { item: expected } = command;
        const receipt = await panel.api(`/v1/media/${expected.upload_id}`, {
          method: 'DELETE', headers: { 'Idempotency-Key': command.key },
          body: JSON.stringify({ expected_version: expected.version }),
        });
        if (!record(receipt) || receipt.upload_id !== expected.upload_id || receipt.state !== 'deleted'
          || receipt.version !== expected.version + 1 || !date(receipt.deleted_at)) {
          throw new Unconfirmed();
        }
        setNotice(t('Файл удалён из списка.', 'The file was removed from the list.'));
      }
      setRetry(null);
      await load(null);
    } catch (failure) {
      if (!panel.alive.current) return;
      const problem = failure as { status?: number; message?: string };
      if (problem.status === 410 || problem.message === 'media_upload_expired') {
        setRetry(null);
        clearFile();
        setError(t('Срок загрузки истёк. Выберите файл заново.', 'The upload expired. Select the file again.'));
        await load(null);
      } else if (command.kind === 'delete' && problem.status === 409) {
        setRetry(null);
        setError(t('Файл изменился. Проверьте обновлённый список.', 'The file changed. Check the refreshed list.'));
        await load(null);
      } else {
        setRetry(command);
        setError(t('Не удалось подтвердить действие. Можно повторить запрос.', 'The action was not confirmed. You can retry it.'));
      }
    } finally {
      writing.current = false;
      if (panel.alive.current) setWorking(false);
    }
  }

  const status = {
    reserved: t('Зарезервировано', 'Reserved'), quarantined: t('В карантине', 'Quarantined'),
    expired: t('Срок истёк', 'Expired'), deleted: t('Удалено', 'Deleted'),
  };
  const size = new Intl.NumberFormat(lang);

  return <section className="inbox-media" aria-label={heading}>
    <button className="secondary" type="button" aria-expanded={open}
      onClick={() => {
        if (!open) void load(null);
        setOpen(value => !value);
      }}>{heading}</button>
    {open && <div className="inbox-media-panel">
      <form className="inbox-media-upload" onSubmit={event => {
        event.preventDefault();
        if (file && !locked) void run({ kind: 'upload', key: crypto.randomUUID(), ...file });
      }}>
        <label className="inbox-media-picker">
          <span>{fileLabel}</span>
          <small>{file?.file.name ?? t('Файл не выбран', 'No file selected')}</small>
          <input ref={input} type="file" aria-label={fileLabel} accept="image/png,text/plain,.png,.txt" disabled={locked}
            onChange={event => {
              setNotice('');
              setError('');
              const picked = event.target.files?.[0];
              const mime = picked && fileMime(picked);
              if (!picked) { selectFile(null); return; }
              if (!mime || picked.size < 1 || picked.size > MAX_BYTES || !picked.name.trim()
                || /[\\/\p{Cc}\p{Cf}]/u.test(picked.name) || new TextEncoder().encode(picked.name).length > 256) {
                clearFile();
                setError(t('Выберите PNG или TXT до 2 МиБ с допустимым именем.', 'Choose a PNG or TXT file up to 2 MiB with a valid name.'));
                return;
              }
              selectFile({ file: picked, mime });
            }} />
        </label>
        <button className="primary" type="submit" disabled={locked || loading || !file}>
          {working ? t('Обрабатываем…', 'Working…') : t('Загрузить в карантин', 'Upload to quarantine')}
        </button>
      </form>
      <p className="muted">{t('PNG или TXT, до 2 МиБ на файл.', 'PNG or TXT, up to 2 MiB per file.')}</p>
      {notice && <p role="status">{notice}</p>}
      {error && <p className="feedback error" role="alert">{error}</p>}
      {retry && <div className="inbox-private-actions">
        <button className="secondary" type="button" disabled={working || loading} onClick={() => void run(retry)}>
          {t('Повторить запрос', 'Retry request')}</button>
        <button className="quiet" type="button" disabled={working} onClick={() => {
          setRetry(null); setError(''); clearFile(); void load(null);
        }}>{t('Сбросить попытку', 'Clear attempt')}</button>
      </div>}
      <div className="inbox-private-heading">
        <h3>{t('Загруженные файлы', 'Uploaded files')}</h3>
        <button type="button" className="quiet" disabled={working || loading} onClick={() => void load(null)}>
          {t('Обновить список', 'Refresh list')}</button>
      </div>
      {loading && !page && <p role="status">{t('Загрузка…', 'Loading…')}</p>}
      {listError && <p className="feedback error" role="alert">{t('Не удалось загрузить список файлов.', 'Could not load the file list.')}</p>}
      {page?.items.length ? <ul className="inbox-media-list">{page.items.map(item => <li key={item.upload_id}>
        <div>
          <strong>{item.display_filename}</strong>
          <small>{size.format(item.declared_bytes)} {t('байт', 'bytes')} · {formatDate(item.created_at)}</small>
        </div>
        <span className={`inbox-media-state ${item.state}`}>{status[item.state]}</span>
        {item.allowed_actions.includes('delete') && <button className="secondary" type="button" disabled={locked || loading}
          aria-label={`${t('Удалить', 'Remove')} ${item.display_filename}`} onClick={() => setConfirm(item)}>
          {t('Удалить', 'Remove')}</button>}
      </li>)}</ul> : page && <p className="muted">{page.next || cursor.current
        ? t('На этой странице нет активных файлов.', 'There are no active files on this page.')
        : t('Список пока пуст.', 'There are no files yet.')}</p>}
      {page && (page.next || cursor.current) && <div className="inbox-private-actions">
        {cursor.current && <button type="button" className="quiet" disabled={loading || working} onClick={() => void load(null)}>
          {t('К началу списка', 'Back to first page')}</button>}
        {page.next && <button type="button" className="secondary" disabled={loading || working} onClick={() => void load(page.next)}>
          {t('Следующая страница', 'Next page')}</button>}
      </div>}
    </div>}
    {confirm && <InboxConfirm lang={lang} title={t('Удалить файл из карантина?', 'Remove this file from quarantine?')}
      onCancel={() => setConfirm(null)} onConfirm={() => {
        const item = confirm;
        setConfirm(null);
        void run({ kind: 'delete', key: crypto.randomUUID(), item });
      }}><p>{confirm.display_filename}</p></InboxConfirm>}
  </section>;
}
