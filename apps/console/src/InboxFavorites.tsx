import { useEffect, useRef, useState } from 'react';
import { type PrivateRequest, record, text, uuid } from './inboxPrivate';

type Favorite = { id: string; destination: { kind: 'chat' | 'user'; id: string } };

function isFavorite(value: unknown): value is Favorite {
  return record(value) && uuid(value.id) && record(value.destination)
    && (value.destination.kind === 'chat' || value.destination.kind === 'user') && text(value.destination.id, 512);
}

export default function InboxFavorites({lang, account, selected, request, onOpen, navigationDisabled}: {
  lang: 'ru' | 'en'; account: string; selected: string; request: PrivateRequest;
  onOpen: (id: string) => void; navigationDisabled: boolean;
}) {
  const ru = lang === 'ru';
  const [favorites, setFavorites] = useState<Favorite[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  const lifecycle = useRef(0);
  const pending = useRef(false);
  const path = `/v1/accounts/${account}/inbox-favorites`;

  async function refresh(id?: string, method?: 'PUT' | 'DELETE') {
    if (pending.current) return;
    const generation = lifecycle.current;
    pending.current = true;
    setBusy(true);setError(false);
    try {
      if (id && method) await request(`${path}/${id}`, {method});
      if (generation !== lifecycle.current) return;
      const data = await request(path);
      if (!record(data) || !Array.isArray(data.items) || data.items.length > 100 || !data.items.every(isFavorite)) {
        throw new Error('invalid_inbox_favorites');
      }
      if (generation === lifecycle.current) setFavorites(data.items);
    } catch {
      if (generation === lifecycle.current) setError(true);
    } finally {
      if (generation === lifecycle.current) {
        pending.current = false;setBusy(false);
      }
    }
  }

  useEffect(() => {
    void refresh();
    return () => {lifecycle.current++;pending.current = false;};
  }, []);

  return <section className="panel inbox-saved-views" aria-label={ru ? 'Избранные диалоги' : 'Favorite conversations'}>
    <div className="inbox-private-heading">
      <h3>{ru ? 'Избранные диалоги' : 'Favorite conversations'}</h3>
      <button className="secondary" type="button" disabled={busy} onClick={() => void refresh()}>
        {ru ? 'Обновить избранное' : 'Refresh favorites'}
      </button>
    </div>
    {favorites && <>
      {!favorites.length && <p className="muted">{ru ? 'Избранных диалогов пока нет.' : 'No favorite conversations yet.'}</p>}
      <ul>{favorites.map(item => <li key={item.id}>
        <button className="secondary" type="button" disabled={navigationDisabled} onClick={() => onOpen(item.id)}>
          {item.destination.kind}:{item.destination.id}
        </button>
        <button className="quiet" type="button" disabled={busy}
          aria-label={`${ru ? 'Убрать из избранного' : 'Remove favorite'}: ${item.destination.id}`}
          onClick={() => void refresh(item.id, 'DELETE')}>{ru ? 'Убрать' : 'Remove'}</button>
      </li>)}</ul>
      {selected && !favorites.some(item => item.id === selected) && <button className="secondary" type="button"
        disabled={busy} onClick={() => void refresh(selected, 'PUT')}>
        {ru ? 'Добавить открытый диалог' : 'Add open conversation'}
      </button>}
    </>}
    {error && <p role="alert" className="feedback error">
      {ru ? 'Не удалось подтвердить состояние избранного. Обновите список.' : 'Could not confirm favorites. Refresh the list.'}
    </p>}
  </section>;
}
