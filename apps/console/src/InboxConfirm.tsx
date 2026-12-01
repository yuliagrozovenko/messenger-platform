import { useEffect, useRef, type ReactNode } from 'react';

export default function InboxConfirm({ lang, title, children, onCancel, onConfirm }: { lang: 'ru' | 'en'; title: string; children: ReactNode; onCancel: () => void; onConfirm: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => { const dialog = ref.current; dialog?.showModal(); return () => { if (dialog?.open) dialog.close(); }; }, []);
  return <dialog ref={ref} className="inbox-confirm" aria-label={title} onCancel={event => { event.preventDefault(); onCancel(); }}><h3>{title}</h3>{children}<div className="inbox-private-actions"><button className="secondary" autoFocus onClick={onCancel}>{lang === 'ru' ? 'Отмена' : 'Cancel'}</button><button className="primary" onClick={onConfirm}>{lang === 'ru' ? 'Подтвердить действие' : 'Confirm action'}</button></div></dialog>;
}
