import { useEffect, useRef } from 'react';
import { plain } from './inboxPrivate';

export default function InboxReplyInsert({ lang, text, draft, onCancel, onChoose }: { lang: 'ru' | 'en'; text: string; draft: string; onCancel: () => void; onChoose: (value: string) => void }) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en, ref = useRef<HTMLDialogElement>(null);
  const appended = draft ? `${draft}\n${text}` : text;
  useEffect(() => { const dialog = ref.current; dialog?.showModal(); return () => { if (dialog?.open) dialog.close(); }; }, []);
  return <dialog ref={ref} className="inbox-confirm" aria-label={t('Вставка сохранённого ответа', 'Insert saved reply')} onCancel={event => { event.preventDefault(); onCancel(); }}><h3>{t('Вставка сохранённого ответа', 'Insert saved reply')}</h3><p>{t('Проверьте текст. Выберите, как изменить черновик; клиенту ничего не отправляется.', 'Review the text and choose how to change your draft; nothing is sent to the customer.')}</p><p className="inbox-plain">{text}</p><div className="inbox-private-actions"><button className="secondary" disabled={!plain(appended, 4000, 16000)} onClick={() => onChoose(appended)}>{t('Добавить к черновику', 'Append to draft')}</button><button className="primary" onClick={() => onChoose(text)}>{t('Заменить черновик', 'Replace draft')}</button><button className="quiet" autoFocus onClick={onCancel}>{t('Отменить вставку', 'Cancel insertion')}</button></div></dialog>;
}
