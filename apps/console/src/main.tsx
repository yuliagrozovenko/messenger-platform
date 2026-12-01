import React, { useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import IdentityPanel, { type UserSession } from './IdentityPanel';
import Inbox from './Inbox';
import Billing from './Billing';
import { readWorkspaceLocation, saveWorkspaceLocation, type WorkspaceView } from './sessionLocation';
import './style.css';

type Account = { id: string; name?: string; display_name?: string; connector_type?: string; status?: string; connection_state?: string };
type Message = { id?: string; message_id?: string; status: string; content?: {text?: string}; text?: string; created_at?: string; synthetic?: boolean };
type Lang = 'ru'|'en';
const copy = {
  ru: {workspace:'Рабочее пространство', title:'Проверка сообщений', subtitle:'От приёма API до результата — в изолированном симуляторе.', sandbox:'ЛОКАЛЬНАЯ ПЕСОЧНИЦА', accounts:'Аккаунты', connect:'Открыть пространство', key:'Ключ API тестового пространства', keyHint:'Ключ используется только в памяти вкладки. После обновления страницы войдите снова.', refresh:'Обновить', out:'Выйти', history:'История отправок', compose:'Новое тестовое сообщение', destination:'ID тестового диалога', message:'Текст сообщения', send:'Отправить в симулятор', empty:'Сообщений пока нет', loading:'Загрузка…', warning:'Все сообщения здесь синтетические. Отправки в MAX и WhatsApp из этого кабинета отключены.', error:'Запрос не выполнен', noAccounts:'Нет доступных аккаунтов', noMessage:'Введите текст сообщения', accepted:'Сообщение сохранено и принято в обработку', channels:'Реальные каналы', gate:'Нужна отдельная проверка', phase:'Локальный режим', note:'Приём, очередь и результат', retry:'Повторить тот же запрос', retryHint:'Для проверки idempotency повтор использует прежнее тело и ключ.', usage:'Учёт событий', account:'Аккаунт', state:'Состояние', time:'Время', content:'Сообщение', noSelection:'Выберите аккаунт', api:'Спецификация API', reference:'Клиентская ссылка (необязательно)'},
  en: {workspace:'Workspace',title:'Message lab',subtitle:'From API acceptance to result — in an isolated simulator.',sandbox:'LOCAL SANDBOX',accounts:'Accounts',connect:'Open workspace',key:'Test workspace API key',keyHint:'The key stays in tab memory only. Sign in again after refreshing.',refresh:'Refresh',out:'Sign out',history:'Send history',compose:'New test message',destination:'Test conversation ID',message:'Message text',send:'Send to simulator',empty:'No messages yet',loading:'Loading…',warning:'All messages here are synthetic. Sending to MAX and WhatsApp is disabled in this console.',error:'Request failed',noAccounts:'No accessible accounts',noMessage:'Enter message text',accepted:'Message stored and accepted for processing',channels:'Real channels',gate:'Separate verification required',phase:'Local mode',note:'Acceptance, queue and result',retry:'Repeat the same request',retryHint:'Reuses the previous request body and key to check idempotency.',usage:'Event usage',account:'Account',state:'Status',time:'Time',content:'Message',noSelection:'Select an account',api:'API specification',reference:'Client reference (optional)'}
};
function arrayOf<T>(value: unknown): T[] {
  if (Array.isArray(value)) return value;
  const o=value as Record<string, unknown>;
  for (const k of ['items','accounts','messages','data']) if (Array.isArray(o?.[k])) return o[k] as T[];
  return [];
}
function App() {
  const [lang,setLang]=useState<Lang>('ru'); const t=copy[lang];
  const [key,setKey]=useState(''); const [draftKey,setDraftKey]=useState('');
  const [session,setSession]=useState<UserSession|null>(null);const [identityOpen,setIdentityOpen]=useState(false);
  const [managingIdentity,setManagingIdentity]=useState(false);
  const [bootstrap,setBootstrap]=useState<'checking'|'anonymous'|'authenticated'|'unavailable'|'reauthenticate'>('checking');
  const [restoreView,setRestoreView]=useState<WorkspaceView>('access');
  const [hasMessageConsole,setHasMessageConsole]=useState(false);
  const [consoleView,setConsoleView]=useState<'messages'|'inbox'|'billing'>('messages');
  const inboxEnabled=Boolean(session&&['owner','admin','supervisor','operator'].includes(session.role??''));
  const billingEnabled=Boolean(session&&['owner','admin','billing_viewer'].includes(session.role??'')&&(session.role!=='owner'||session.mfaVerified));
  const [accounts,setAccounts]=useState<Account[]>([]); const [account,setAccount]=useState('');
  const [messages,setMessages]=useState<Message[]>([]); const [usage,setUsage]=useState<Record<string,unknown>|null>(null);
  const [destination,setDestination]=useState('synthetic-chat-1'); const [body,setBody]=useState(''); const [reference,setReference]=useState('');
  const [busy,setBusy]=useState(false); const [error,setError]=useState(''); const [notice,setNotice]=useState('');
  const [last,setLast]=useState<{body:unknown;id:string}|null>(null);
  const epoch=useRef(0); const refreshVersion=useRef(0);
  const bootstrapAbort=useRef<AbortController|null>(null);
  async function restoreSession(){
    bootstrapAbort.current?.abort();const controller=new AbortController();bootstrapAbort.current=controller;
    const scope=++epoch.current;const current=()=>scope===epoch.current&&!controller.signal.aborted;
    setBootstrap('checking');setError('');
    try{
      const response=await fetch('/v1/auth/session',{credentials:'same-origin',cache:'no-store',signal:controller.signal,headers:{'X-MP-Bootstrap':'1'}});
      if(!current())return;
      if(response.status===401){setBootstrap('anonymous');return}
      const data=await response.json();if(!current())return;
      if(response.status===409&&data.error?.code==='session_reauthentication_required'){setBootstrap('reauthenticate');setIdentityOpen(true);return}
      if(!response.ok||typeof data.csrf_token!=='string'||!data.csrf_token||typeof data.email!=='string')throw new Error('session_bootstrap_unavailable');
      const location=readWorkspaceLocation();
      setSession({workspaceId:location.workspaceId,accountId:location.accountId,csrf:data.csrf_token,email:data.email,userId:data.id,locale:typeof data.locale==='string'?data.locale:undefined,timezone:typeof data.timezone==='string'?data.timezone:undefined,sessionId:data.session_id,mfaVerified:data.mfa_verified,mfaEnrolled:data.mfa_enrolled,mfaEnrollmentExpiresAt:data.mfa_enrollment_expires_at,authenticationMethod:data.authentication_method,recoveryCodesRemaining:data.recovery_codes_remaining,recoveryReplacementExpiresAt:data.recovery_replacement_expires_at,mfaReplacement:data.mfa_replacement});
      setRestoreView(location.view);setManagingIdentity(true);setKey('__cookie_session__');setIdentityOpen(false);setBootstrap('authenticated');
    }catch{if(current())setBootstrap('unavailable')}
  }
  useEffect(()=>{void restoreSession();return()=>{bootstrapAbort.current?.abort();epoch.current++}},[]);
  function useAnonymousMode(identity:boolean){
    epoch.current++;bootstrapAbort.current?.abort();setBootstrap('anonymous');setConsoleView('messages');setIdentityOpen(identity);setSession(null);setKey('');setManagingIdentity(false);setHasMessageConsole(false);setError('');
  }
  function openConsole(value:UserSession){
    epoch.current++;bootstrapAbort.current?.abort();setBootstrap('authenticated');setSession(value);setKey('__cookie_session__');
    setAccounts([]);setAccount(value.accountId??'');setMessages([]);setUsage(null);setLast(null);setError('');setNotice('');
    const view=value.consoleView==='billing'?'billing':value.consoleView==='inbox'?'inbox':'messages';setConsoleView(view);
    setManagingIdentity(false);setIdentityOpen(false);setHasMessageConsole(true);setRestoreView('access');
    saveWorkspaceLocation(value.workspaceId,value.accountId,view);
  }
  function toggleIdentity(){
    epoch.current++;setManagingIdentity(value=>!value);setRestoreView('access');setBusy(false);
    if(session)saveWorkspaceLocation(session.workspaceId,account,managingIdentity?consoleView:'access');
  }
  async function request(path:string,init:RequestInit={}) {
    const authHeaders:Record<string,string>=session?{'X-Workspace-ID':session.workspaceId,'X-CSRF-Token':session.csrf}:{Authorization:`Bearer ${key}`};
    const r=await fetch(path,{...init,credentials:'same-origin',headers:{'Content-Type':'application/json',...authHeaders,...init.headers},cache:'no-store'});
    const data=await r.json();
    if (!r.ok) throw new Error(`${r.status} · ${data.error?.code ?? data.detail?.code ?? t.error}`);
    return data;
  }
  async function refresh() {
    if(!key||managingIdentity||(session&&!session.workspaceId)||consoleView==='billing') return;
    const scope=epoch.current; const version=++refreshVersion.current;
    const current=()=>scope===epoch.current&&version===refreshVersion.current;
    setBusy(true);setError('');
    try {
      const a=arrayOf<Account>(await request('/v1/accounts'));
      if(!current()) return;
      const chosen=a.some(x=>x.id===account)?account:a[0]?.id ?? '';
      if(consoleView==='inbox'&&session){setAccounts(a);if(chosen!==account)setAccount(chosen);saveWorkspaceLocation(session.workspaceId,chosen,'inbox');return;}
      const results=await Promise.all([chosen?request(`/v1/messages?account_id=${encodeURIComponent(chosen)}`):[],request('/v1/usage')]);
      if(!current()) return;
      setAccounts(a);if(chosen!==account) setAccount(chosen);
      if(session)saveWorkspaceLocation(session.workspaceId,chosen,'messages');
      setMessages(arrayOf<Message>(results[0]));setUsage(results[1]);
    } catch(e) { if(current()){if((e as Error).message.startsWith('401')) logout();if(consoleView==='inbox'&&/^(403|404)/.test((e as Error).message)){setAccounts([]);setAccount('');}setError((e as Error).message);} } finally {if(current())setBusy(false);}
  }
  useEffect(()=>{document.documentElement.lang=lang},[lang]);
  useEffect(()=>{void refresh()},[key,account,managingIdentity,session?.workspaceId,session?.csrf,consoleView]);
  useEffect(()=>{if(!key||!account||managingIdentity||consoleView!=='messages')return; const timer=window.setInterval(()=>{void refresh()},5000); return()=>clearInterval(timer)},[key,account,managingIdentity,session?.workspaceId,session?.csrf,consoleView]);
  async function send(repeat=false) {
    if(!account||(!repeat&&!body.trim())){setError(t.noMessage);return;}
    const payload={account_id:account,destination:{chat_id:destination},content:{type:'text',text:body},...(reference?{client_reference:reference}:{})};
    const submission=last&&(repeat||JSON.stringify(last.body)===JSON.stringify(payload))?last:{id:crypto.randomUUID(),body:payload};
    const scope=epoch.current;
    setLast(submission);
    setBusy(true);setError('');setNotice('');
    try {
      const data=await request('/v1/messages',{method:'POST',headers:{'Idempotency-Key':submission.id},body:JSON.stringify(submission.body)});
      if(scope!==epoch.current)return;
      setNotice(`${t.accepted} · ${data.message_id}`);if(!repeat)setBody('');await refresh();
    } catch(e) {if(scope===epoch.current)setError((e as Error).message);} finally {if(scope===epoch.current)setBusy(false);}
  }
  async function logout(){const scope=++epoch.current;bootstrapAbort.current?.abort();if(session){setBusy(true);try{const response=await fetch('/v1/auth/logout',{method:'POST',credentials:'same-origin',headers:{'X-CSRF-Token':session.csrf}});if(!response.ok&&response.status!==401)throw new Error('session_revocation_failed')}catch{setError(lang==='ru'?'Не удалось отозвать сессию. Повторите выход.':'Session revocation failed. Retry sign out.');setBusy(false);return}}if(scope!==epoch.current)return;setBootstrap('anonymous');setConsoleView('messages');setHasMessageConsole(false);saveWorkspaceLocation();setSession(null);setKey('');setDraftKey('');setAccounts([]);setAccount('');setMessages([]);setUsage(null);setLast(null);setError('');setNotice('');setBody('');setBusy(false);setIdentityOpen(false);setManagingIdentity(false);}
  function chooseAccount(id:string){epoch.current++;setAccount(id);setLast(null);setMessages([]);setNotice('');setError('');setBusy(false);if(session)saveWorkspaceLocation(session.workspaceId,id,managingIdentity?'access':consoleView);}
  function chooseConsoleView(view:'messages'|'inbox'|'billing'){epoch.current++;setConsoleView(view);setMessages([]);setUsage(null);setLast(null);setBody('');setNotice('');setError('');setBusy(false);if(session)saveWorkspaceLocation(session.workspaceId,account,view);}
  function identitySignedOut(){epoch.current++;bootstrapAbort.current?.abort();setBootstrap('anonymous');setConsoleView('messages');setHasMessageConsole(false);saveWorkspaceLocation();setSession(null);setKey('');setDraftKey('');setAccounts([]);setAccount('');setMessages([]);setUsage(null);setLast(null);setError('');setNotice('');setBody('');setBusy(false);setIdentityOpen(true);setManagingIdentity(false);}
  function identitySessionRenewed(csrf:string,sessionId?:string,status?:Partial<UserSession>){epoch.current++;setSession(value=>value?{...value,csrf,sessionId:sessionId??value.sessionId,mfaVerified:true,mfaEnrolled:true,mfaEnrollmentExpiresAt:null,...status}:null);setBusy(false);}
  return <div className="shell">
    <aside><a className="brand" href="/" aria-label="Messenger Platform"><span className="logo">m<span>·</span></span><div>messenger<small>PLATFORM</small></div></a>
      <div className="workspace"><span className="avatar">S</span><div>{t.workspace}<small>Sandbox · local</small></div><span>⌄</span></div>
      <div className="nav active"><span>◫</span>{t.title}</div><a className="nav" href="http://127.0.0.1:8000/docs" target="_blank" rel="noreferrer"><span>⌘</span>{t.api} ↗</a>
      <p className="aside-heading">{t.accounts}</p><div className="account-list">{accounts.map(a=><button className={account===a.id?'account chosen':'account'} key={a.id} onClick={()=>{chooseAccount(a.id)}}><span className="status-dot"/><div>{a.name ?? a.display_name ?? 'Simulator'}<small>{a.connector_type ?? 'simulator'}</small></div></button>)}{!accounts.length&&<p className="muted small">{consoleView==='billing'&&billingEnabled&&!managingIdentity?(lang==='ru'?'Выбор аккаунта не требуется':'No account selection required'):t.noAccounts}</p>}</div>
      <div className="aside-footer"><span className="status-dot"/>{t.phase}<small>v0.1.0 · development</small></div>
    </aside>
    <main><header><div className="breadcrumb">Messenger Platform <span>/</span> Sandbox</div><div className="header-actions"><button className="lang" onClick={()=>setLang(lang==='ru'?'en':'ru')}>{lang==='ru'?'EN':'RU'}</button>{session&&<button className="quiet" disabled={managingIdentity&&!hasMessageConsole} onClick={toggleIdentity}>{managingIdentity?(consoleView==='billing'?(lang==='ru'?'К подписке':'Back to subscription'):(lang==='ru'?'К сообщениям':'Back to messages')):(lang==='ru'?'Управление доступом':'Manage access')}</button>}{key&&<button className="quiet" onClick={logout}>{t.out}</button>}<span className="avatar mini">S</span></div></header>
      <section className="page">{!((consoleView==='inbox'&&inboxEnabled||consoleView==='billing'&&billingEnabled)&&!managingIdentity)&&<><div className="intro"><div><div className="eyebrow">{t.sandbox}</div><h1>{t.title}</h1><p>{t.subtitle}</p></div><button className="secondary" onClick={()=>void refresh()} disabled={!key||busy||managingIdentity}>↻ {t.refresh}</button></div>
      <div className="banner"><span className="banner-icon">◇</span><p>{t.warning}</p><span className="pill">SIMULATOR</span></div></>}
      {key&&(inboxEnabled||billingEnabled)&&!managingIdentity&&<div className="auth-choice inbox-view-switch" aria-label={lang==='ru'?'Раздел кабинета':'Console view'}>{inboxEnabled&&<><button className={consoleView==='messages'?'selected':''} onClick={()=>chooseConsoleView('messages')}>{lang==='ru'?'Лаборатория сообщений':'Message lab'}</button><button className={consoleView==='inbox'?'selected':''} onClick={()=>chooseConsoleView('inbox')}>{lang==='ru'?'Общий inbox':'Shared inbox'}</button></>}{billingEnabled&&<button className={consoleView==='billing'?'selected':''} onClick={()=>chooseConsoleView('billing')}>{lang==='ru'?'Подписка и лимиты':'Subscription and limits'}</button>}</div>}
      {bootstrap==='reauthenticate'&&<div className="feedback error" role="status">{lang==='ru'?'Эта сессия создана до поддержки восстановления. Для продолжения войдите снова; выход на сервере не выполнялся.':'This session predates session restoration. Sign in again to continue; the server session has not been signed out.'}</div>}
      {(bootstrap==='checking'||bootstrap==='unavailable')?<section className="panel signin" aria-label={lang==='ru'?'Проверка сессии':'Session check'}><h2>{bootstrap==='checking'?(lang==='ru'?'Проверяем сессию…':'Checking session…'):(lang==='ru'?'Не удалось проверить сессию':'Could not check the session')}</h2><p>{lang==='ru'?'Состояние входа пока не подтверждено. Можно повторить проверку или выбрать способ входа.':'The sign-in state is not yet confirmed. Retry the check or choose a sign-in method.'}</p><button className="secondary" disabled={bootstrap==='checking'} onClick={()=>void restoreSession()}>{lang==='ru'?'Повторить проверку сессии':'Retry session check'}</button><button className="quiet" onClick={()=>useAnonymousMode(false)}>{lang==='ru'?'Использовать API key':'Use API key'}</button><button className="quiet" onClick={()=>useAnonymousMode(true)}>{lang==='ru'?'Войти с паролем':'Sign in with password'}</button></section>:managingIdentity&&session?<IdentityPanel lang={lang} initialSession={session} onSignedOut={identitySignedOut} onSessionRenewed={identitySessionRenewed} restoreView={restoreView} onOpen={openConsole}/>:!key?<><div className="auth-choice"><button className={!identityOpen?'selected':''} onClick={()=>useAnonymousMode(false)}>API key</button><button className={identityOpen?'selected':''} onClick={()=>useAnonymousMode(true)}>{lang==='ru'?'Вход и регистрация':'Sign in & register'}</button></div>{identityOpen?<IdentityPanel lang={lang} onOpen={openConsole}/>:<section className="panel signin"><div className="number">01</div><h2>{t.connect}</h2><p className="muted">{t.keyHint}</p><form onSubmit={e=>{e.preventDefault();epoch.current++;bootstrapAbort.current?.abort();setBootstrap('anonymous');saveWorkspaceLocation();setSession(null);setKey(draftKey);setDraftKey('')}}><label>{t.key}<input required type="password" autoComplete="off" value={draftKey} onChange={e=>setDraftKey(e.target.value)} placeholder="mp_…"/></label><button className="primary" type="submit">{t.connect} →</button></form></section>}</>:<>
      {consoleView==='billing'&&billingEnabled&&session?<Billing key={`${session.workspaceId}:${session.sessionId??session.userId??''}:${session.csrf}`} lang={lang} workspace={session.workspaceId} csrf={session.csrf} sessionId={session.sessionId??session.userId??''} onSessionInvalid={identitySignedOut}/>:consoleView==='inbox'&&inboxEnabled&&session?<Inbox key={`${session.workspaceId}:${account}:${session.sessionId??session.userId??''}:${session.csrf}`} lang={lang} workspace={session.workspaceId} account={account} csrf={session.csrf} sessionId={session.sessionId??session.userId??''} locale={session.locale} userTimezone={session.timezone} role={session.role} accounts={accounts} onAccountChange={chooseAccount} onSessionInvalid={identitySignedOut}/>:<>
      <div className="stats"><div className="stat"><span>{t.accounts}</span><strong>{accounts.length.toString().padStart(2,'0')}</strong><small>simulator</small></div><div className="stat"><span>{t.history}</span><strong>{messages.length.toString().padStart(2,'0')}</strong><small>{t.note}</small></div><div className="stat"><span>{t.channels}</span><strong>MAX <span className="plus">+ WhatsApp</span></strong><small className="amber">{t.gate}</small></div></div>
      <div className="columns"><section className="panel history"><div className="panel-title"><h2>{t.history}</h2><span className="count">{messages.length}</span></div><div className="table-wrap"><table><thead><tr><th>{t.content}</th><th>{t.state}</th><th>{t.time}</th></tr></thead><tbody>{messages.map(m=><tr key={m.id ?? m.message_id}><td><p className="message-text">{m.content?.text ?? m.text ?? '—'}</p><code>{(m.id??m.message_id??'').slice(0,12)}</code></td><td><span className={`state ${m.status}`}>{m.status}</span><small className="synthetic">synthetic</small></td><td className="time">{m.created_at?new Date(m.created_at).toLocaleString(lang==='ru'?'ru-RU':'en-US'): '—'}</td></tr>)}</tbody></table></div>{!messages.length&&<div className="empty"><span>↗</span><h3>{t.empty}</h3><p>{t.note}</p></div>}</section>
      <section className="panel compose"><div className="panel-title"><h2>{t.compose}</h2></div><form onSubmit={e=>{e.preventDefault();void send()}}><label>{t.account}<select value={account} onChange={e=>{chooseAccount(e.target.value)}} required><option value="" disabled>{t.noSelection}</option>{accounts.map(a=><option key={a.id} value={a.id}>{a.name??a.display_name??a.id}</option>)}</select></label><label>{t.destination}<input value={destination} required maxLength={512} onChange={e=>setDestination(e.target.value)}/></label><label>{t.message}<textarea value={body} maxLength={4000} onChange={e=>setBody(e.target.value)} placeholder={lang==='ru'?'Напишите тестовое сообщение…':'Write a test message…'} rows={5}/><small>{body.length} / 4000</small></label><label>{t.reference}<input value={reference} maxLength={128} onChange={e=>setReference(e.target.value)}/></label><button type="submit" className="primary" disabled={busy||!account||!body.trim()}>{busy?t.loading:t.send} <span>↗</span></button></form>{last&&<div className="retry"><button onClick={()=>void send(true)} className="quiet" disabled={busy}>{t.retry}</button><p>{t.retryHint}</p></div>}</section></div>
      {usage&&<details className="usage"><summary>{t.usage}</summary><pre>{JSON.stringify(usage,null,2)}</pre></details>}
      </>}
      </>}
      {error&&<div role="alert" className="feedback error">{error}</div>}{notice&&<div role="status" className="feedback success">{notice}</div>}
      <footer>Messenger Platform <span>·</span> {t.phase}<span className="footer-right">{lang==='ru'?'Реальные подключения не активированы':'Real connections are not activated'}</span></footer>
      </section></main></div>;
}
createRoot(document.getElementById('root')!).render(<React.StrictMode><App/></React.StrictMode>);
