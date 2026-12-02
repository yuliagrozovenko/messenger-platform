import type { ReactNode } from 'react';
import type { WorkspaceView } from './sessionLocation';
import './ConsoleShell.css';

export type ConsoleIcon = 'mark' | 'messages' | 'inbox' | 'reports' | 'billing' | 'access' | 'docs' | 'arrow' | 'shield' | 'team';

const paths: Record<ConsoleIcon, ReactNode> = {
  mark: <><path d="M5 11a7 7 0 0 1 7-7h4a5 5 0 0 1 0 10h-6l-5 5v-8Z"/><path d="M9 10h8"/></>,
  messages: <><path d="M4 5h16v11H9l-5 4V5Z"/><path d="M8 9h8m-8 3h5"/></>,
  inbox: <><path d="M4 13 7 5h10l3 8v6H4v-6Z"/><path d="M4 13h5l1 2h4l1-2h5"/></>,
  reports: <><path d="M4 4v16h16"/><path d="M8 16v-4m5 4V8m5 8V5"/></>,
  billing: <><rect x="3" y="6" width="18" height="12" rx="2"/><path d="M3 10h18m-14 5h3"/></>,
  access: <><circle cx="9" cy="12" r="3"/><path d="M12 12h8m-3 0v3m3-3v2"/></>,
  docs: <><path d="M6 3h8l4 4v14H6z"/><path d="M14 3v5h4M9 12h6m-6 4h6"/></>,
  arrow: <path d="M6 18 18 6M6 6h12v12"/>,
  shield: <><path d="M12 3 4 6v5c0 5 3 8 8 10 5-2 8-5 8-10V6l-8-3Z"/><path d="m9 12 2 2 4-4"/></>,
  team: <><circle cx="9" cy="8" r="3"/><path d="M3 19v-2a4 4 0 0 1 4-4h4a4 4 0 0 1 4 4v2m1-14a3 3 0 0 1 0 6m5 8v-2a4 4 0 0 0-3-4"/></>,
};

export function Icon({ name }: { name: ConsoleIcon }) {
  return <svg aria-hidden="true" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">{paths[name]}</svg>;
}

type ShellProps = {
  lang: 'ru' | 'en';
  onLanguage: () => void;
  view?: WorkspaceView;
  workspace?: string;
  email?: string;
  views: WorkspaceView[];
  onNavigate: (view: WorkspaceView) => void;
  onSignOut?: () => void;
  children: ReactNode;
};

export default function ConsoleShell({ lang, onLanguage, view, workspace, email, views, onNavigate, onSignOut, children }: ShellProps) {
  const ru = lang === 'ru';
  const labels: Record<WorkspaceView, string> = {
    access: ru ? 'Управление доступом' : 'Manage access',
    messages: ru ? 'Лаборатория сообщений' : 'Message lab',
    inbox: ru ? 'Общий inbox' : 'Shared inbox',
    reports: ru ? 'Отчёты' : 'Reports',
    billing: ru ? 'Подписка и лимиты' : 'Subscription and limits',
  };
  const brand = <a className="console-brand" href="/" aria-label="Messenger Platform">
    <span className="console-brand-mark"><Icon name="mark"/></span>
    <span>Messenger <small>Platform</small></span>
  </a>;
  const language = <button className="console-language" type="button" onClick={onLanguage}>{ru ? 'EN' : 'RU'}</button>;

  if (!view) {
    return <main className="console-entry">
      <header className="console-entry-header">{brand}{language}</header>
      <div className="console-entry-layout">
        <section className="console-entry-story">
          <div className="console-entry-art" aria-hidden="true">
            <span className="console-orbit orbit-outer"/><span className="console-orbit orbit-inner"/>
            <span className="console-art-tile art-message"><Icon name="messages"/></span>
            <span className="console-art-tile art-team"><Icon name="team"/></span>
            <span className="console-art-tile art-inbox"><Icon name="inbox"/></span>
          </div>
          <div className="console-entry-copy">
            <h1>{ru ? 'Переписка команды в одном месте' : 'One place for team conversations'}</h1>
            <p>{ru ? 'Работайте с общим Inbox, управляйте командой и проверяйте отправку сообщений в симуляторе.' : 'Work from a shared inbox, manage your team, and test message delivery in the simulator.'}</p>
          </div>
        </section>
        <section className="console-entry-form" aria-label={ru ? 'Доступ к Messenger Platform' : 'Access Messenger Platform'}>
          {children}
        </section>
      </div>
    </main>;
  }

  return <div className="console-shell">
    <a className="console-skip" href="#console-content">{ru ? 'Перейти к содержимому' : 'Skip to content'}</a>
    <aside className="console-sidebar">
      {brand}
      <div className="console-workspace">
        <span className="console-workspace-icon"><Icon name="team"/></span>
        <div><small>{ru ? 'Рабочее пространство' : 'Workspace'}</small><strong>{workspace || (email ? (ru ? 'Выберите пространство' : 'Select a workspace') : (ru ? 'Локальная песочница' : 'Local sandbox'))}</strong></div>
      </div>
      <nav className="console-nav" aria-label={ru ? 'Разделы кабинета' : 'Workspace navigation'}>
        {views.map(item => <button key={item} type="button" aria-current={item === view ? 'page' : undefined}
          onClick={() => { if (item !== view) onNavigate(item); }}>
          <Icon name={item}/><span>{labels[item]}</span>
        </button>)}
      </nav>
      <div className="console-sidebar-footer">
        <a href="https://github.com/yuliagrozovenko/messenger-platform/blob/main/docs/openapi.json" target="_blank" rel="noreferrer">
          <Icon name="docs"/><span>{ru ? 'Спецификация API' : 'API specification'}</span><Icon name="arrow"/>
        </a>
        <span className="console-local"><i/>{ru ? 'Локальный режим' : 'Local mode'}</span>
      </div>
    </aside>
    <main className="console-main" id="console-content" tabIndex={-1}>
      <header className="console-header">
        <div className="console-location"><span>Messenger Platform</span><span className="console-location-divider">/</span><strong>{labels[view]}</strong></div>
        <div className="console-header-actions">
          {language}
          {onSignOut && <button className="console-signout" type="button" onClick={onSignOut}>{ru ? 'Выйти' : 'Sign out'}</button>}
          {email && <span className="console-user" title={email} aria-label={email}>{email.slice(0, 1).toUpperCase()}</span>}
        </div>
      </header>
      <div className="page console-page">{children}</div>
    </main>
  </div>;
}
