import { useEffect, useRef, useState } from 'react';
import QRCode from 'qrcode';
import AccessManagement from './AccessManagement';
import InvitationManagement from './InvitationManagement';
import WebhookManagement from './WebhookManagement';
import TeamManagement from './TeamManagement';
import { Icon } from './ConsoleShell';
import { canViewReports, readWorkspaceLocation, saveWorkspaceLocation, type ConsoleView, type WorkspaceView } from './sessionLocation';

export type MfaReplacement={id:string;expires_at:string};
export type UserSession={workspaceId:string;workspaceName?:string;csrf:string;email:string;userId?:string;role?:string;locale?:string;timezone?:string;consoleView?:ConsoleView;accountId?:string;sessionId?:string;mfaVerified?:boolean;mfaEnrolled?:boolean;mfaEnrollmentExpiresAt?:string|null;authenticationMethod?:string;recoveryCodesRemaining?:number;recoveryReplacementExpiresAt?:string|null;mfaReplacement?:MfaReplacement|null};
type IdentityStatus={id?:string;locale?:string;timezone?:string;mfa_verified:boolean;mfa_enrolled?:boolean;mfa_enrollment_expires_at?:string|null;session_id?:string;authentication_method?:string;recovery_codes_remaining?:number;recovery_replacement_expires_at?:string|null;mfa_replacement?:MfaReplacement|null};
type Workspace={id:string;name:string;region:string;role:string};
type Account={id:string;name:string;connector_type:string;status:string;test_mailbox?:string};
type LocalConnector = 'simulator' | 'web_chat' | 'telegram_bot_api' | 'email';
type Scope = { session: number; workspace: number };
type SimulatorOperation = 'start' | 'stop' | 'restart';
class ContextChanged extends Error {}
class IdentityFailure extends Error { constructor(message:string,readonly uncertain=false){super(message)} }

export type WorkspaceContext = Pick<UserSession, 'workspaceId' | 'workspaceName' | 'accountId' | 'role'>;

type Props = {
  lang: 'ru' | 'en';
  onOpen: (session: UserSession) => void;
  onAuthenticated: (session: UserSession) => void;
  onWorkspaceChange: (workspace: WorkspaceContext) => void;
  initialSession?: UserSession;
  onSignedOut: () => void;
  onSessionRenewed: (csrf: string, sessionId?: string, status?: Partial<UserSession>) => void;
  restoreView?: WorkspaceView;
};

export default function IdentityPanel({lang,onOpen,onAuthenticated,onWorkspaceChange,initialSession,onSignedOut,onSessionRenewed,restoreView='access'}: Props) {
  const t=(ru:string,en:string)=>lang==='ru'?ru:en;
  const [mode,setMode]=useState<'login'|'register'|'verify'|'reset'|'reset-complete'>('login');
  const [email,setEmail]=useState(initialSession?.email??'');const [password,setPassword]=useState('');const [otp,setOtp]=useState('');
  const [loginFactor,setLoginFactor]=useState<'otp'|'recovery'>('otp');const [recoveryCode,setRecoveryCode]=useState('');
  const [verification,setVerification]=useState('');const [resetToken,setResetToken]=useState('');const [csrf,setCsrf]=useState(initialSession?.csrf??'');const [logged,setLogged]=useState(Boolean(initialSession));
  const [mfa,setMfa]=useState(initialSession?.mfaVerified??false);const [qr,setQr]=useState('');
  const [mfaEnrolled,setMfaEnrolled]=useState(initialSession?.mfaEnrolled??false);
  const [mfaPending,setMfaPending]=useState<string|null>(initialSession?.mfaEnrollmentExpiresAt??null);
  const [authenticationMethod,setAuthenticationMethod]=useState(initialSession?.authenticationMethod??'password');
  const [recoveryRemaining,setRecoveryRemaining]=useState<number|null>(initialSession?.recoveryCodesRemaining??null);
  const [recoveryWindow,setRecoveryWindow]=useState<string|null>(initialSession?.recoveryReplacementExpiresAt??null);
  const [replacement,setReplacement]=useState<MfaReplacement|null>(initialSession?.mfaReplacement??null);
  const [replacementQr,setReplacementQr]=useState('');const [replacementOtp,setReplacementOtp]=useState('');
  const [recoveryCodes,setRecoveryCodes]=useState<string[]>([]);
  const [securityAction,setSecurityAction]=useState<'rotate'|'replace'|null>(null);
  const [securityPassword,setSecurityPassword]=useState('');const [securityOtp,setSecurityOtp]=useState('');const [securityCode,setSecurityCode]=useState('');
  const [securityFactor,setSecurityFactor]=useState<'otp'|'recovery'|'recovery_session'>('otp');
  const [clock,setClock]=useState(Date.now());
  const mfaVerified=useRef(initialSession?.mfaVerified??false);const sessionId=useRef(initialSession?.sessionId??'');
  const userId=useRef(initialSession?.userId??'');
  const userLocale=useRef(initialSession?.locale),userTimezone=useRef(initialSession?.timezone);
  const [workspaces,setWorkspaces]=useState<Workspace[]>([]);const [workspace,setWorkspace]=useState('');const [workspaceName,setWorkspaceName]=useState('');
  const [accounts,setAccounts]=useState<Account[]>([]);const [accountName,setAccountName]=useState('');const [account,setAccount]=useState('');
  const [telegramTestAvailable,setTelegramTestAvailable]=useState(false);
  const [emailTestAvailable,setEmailTestAvailable]=useState(false);
  const [teamOpen,setTeamOpen]=useState(false);
  const [simulatorConfirmation,setSimulatorConfirmation]=useState<SimulatorOperation|null>(null);
  const [unknownSimulator,setUnknownSimulator]=useState('');
  const [keyLabel,setKeyLabel]=useState('Integration');const [keySecret,setKeySecret]=useState('');
  const [keyRevision,setKeyRevision]=useState(0);
  const simulatorCreation=useRef<{name:string;id:string;connector:LocalConnector}|null>(null);
  const workspaceVersion=useRef(0);
  const sessionVersion=useRef(0);
  const operationVersion=useRef(0);
  const busyRef=useRef(false);
  const mounted=useRef(true);
  const [busy,setBusy]=useState(false);const [error,setError]=useState('');const [notice,setNotice]=useState('');
  function applyIdentityStatus(data:IdentityStatus){
    if(data.id)userId.current=data.id;
    if(typeof data.locale==='string')userLocale.current=data.locale;if(typeof data.timezone==='string')userTimezone.current=data.timezone;
    mfaVerified.current=data.mfa_verified;setMfa(data.mfa_verified);setMfaEnrolled(data.mfa_enrolled??data.mfa_verified);
    setMfaPending(data.mfa_enrollment_expires_at??null);if(data.session_id)sessionId.current=data.session_id;
    setAuthenticationMethod(data.authentication_method??(data.mfa_verified?'totp':'password'));
    setRecoveryRemaining(data.recovery_codes_remaining??null);setRecoveryWindow(data.recovery_replacement_expires_at??null);
    setReplacement(data.mfa_replacement??null);
  }
  useEffect(()=>{if(!recoveryWindow)return;const delay=new Date(recoveryWindow).getTime()-Date.now();if(delay<=0)return;const timer=window.setTimeout(()=>setClock(Date.now()),delay+10);return()=>clearTimeout(timer)},[recoveryWindow]);
  useEffect(()=>{if(!replacement)return;const delay=new Date(replacement.expires_at).getTime()-Date.now();if(delay<=0)return;const timer=window.setTimeout(()=>setClock(Date.now()),delay+10);return()=>clearTimeout(timer)},[replacement?.expires_at]);
  const recentRecovery=authenticationMethod==='recovery_code'&&Boolean(recoveryWindow&&new Date(recoveryWindow).getTime()>clock&&new Date(recoveryWindow).getTime()>Date.now());
  useEffect(()=>{setError('');setNotice('')},[lang]);
  const captureScope=():Scope=>({session:sessionVersion.current,workspace:workspaceVersion.current});
  function assertScope(scope:Scope){if(!mounted.current||scope.session!==sessionVersion.current||scope.workspace!==workspaceVersion.current)throw new ContextChanged('context_changed')}
  async function api(path:string,method='GET',body?:unknown,context=workspace,csrfOverride=csrf,headers?:Record<string,string>) {
    // Fence UI consumption only: an ignored POST may have committed; never retry it automatically.
    const scope=captureScope();
    let response:Response;
    try{response=await fetch(path,{method,credentials:'same-origin',cache:'no-store',
      headers:{'Content-Type':'application/json',...(csrfOverride?{'X-CSRF-Token':csrfOverride}:{}),...(context?{'X-Workspace-ID':context}:{}),...headers},
      ...(body===undefined?{}:{body:JSON.stringify(body)})})}catch{assertScope(scope);throw new IdentityFailure(t('Нет подтверждённого ответа сервера.','No confirmed server response.'),true)}
    assertScope(scope);
    let data;try{data=response.status===204?{}:await response.json()}catch{assertScope(scope);throw new IdentityFailure(t('Не удалось прочитать ответ сервера.','Could not read the server response.'),true)}
    assertScope(scope);
    if(!response.ok)throw new IdentityFailure(`${response.status} · ${data.error?.code??'request_failed'}`,response.status>=500);
    return data;
  }
  async function perform(task:()=>Promise<unknown>){
    if(busyRef.current)return;
    const operation=++operationVersion.current;
    const current=()=>mounted.current&&operation===operationVersion.current;
    busyRef.current=true;setBusy(true);setError('');setNotice('');
    try{await task()}catch(e){if(current()&&!(e instanceof ContextChanged))setError((e as Error).message)}finally{if(current()){busyRef.current=false;setBusy(false)}}
  }
  function clearRecoverySecrets(){setRecoveryCode('');setRecoveryCodes([]);setSecurityPassword('');setSecurityOtp('');setSecurityCode('');setSecurityAction(null);setReplacementQr('');setReplacementOtp('')}
  async function loadWorkspaces(){const rows:Workspace[]=(await api('/v1/workspaces')).items;setWorkspaces(rows);return rows}
  async function chooseWorkspace(id:string,choices=workspaces,preferredAccount='',loadAccounts=true){
    const selected=choices.find(item=>item.id===id);const next=selected?id:'';
    const version=++workspaceVersion.current;if(next!==workspace){setTeamOpen(false);simulatorCreation.current=null;}setSimulatorConfirmation(null);setWorkspace(next);setAccounts([]);setTelegramTestAvailable(false);setEmailTestAvailable(false);setAccount('');setKeySecret('');clearRecoverySecrets();
    const context = { workspaceId: next, workspaceName: selected?.name, role: selected?.role };
    onWorkspaceChange({ ...context, accountId: '' });
    saveWorkspaceLocation(next);
    if(id&&!selected)setNotice(t('Пространство из ссылки недоступно. Выберите доступное пространство.','The linked workspace is unavailable. Select an accessible workspace.'));
    if(loadAccounts&&next&&selected?.role!=='billing_viewer'&&(selected?.role!=='owner'||mfaVerified.current)){
      const data=await api('/v1/accounts','GET',undefined,next);if(version!==workspaceVersion.current)return '';
      const rows:Account[]=data.items;setTelegramTestAvailable(data.telegram_test_available===true);setEmailTestAvailable(data.email_test_available===true);
      const chosen=rows.some(item=>item.id===preferredAccount)?preferredAccount:rows[0]?.id??'';
      setAccounts(rows);setUnknownSimulator('');setAccount(chosen);onWorkspaceChange({...context, accountId: chosen});
      saveWorkspaceLocation(next,chosen);return chosen;
    }
    return '';
  }
  function clearIdentity(){simulatorCreation.current=null;sessionVersion.current++;workspaceVersion.current++;operationVersion.current++;busyRef.current=false;sessionId.current='';userId.current='';userLocale.current=undefined;userTimezone.current=undefined;mfaVerified.current=false;saveWorkspaceLocation();setBusy(false);setLogged(false);setCsrf('');setPassword('');setOtp('');setVerification('');setResetToken('');setQr('');setMfa(false);setMfaEnrolled(false);setMfaPending(null);setWorkspace('');setWorkspaces([]);setAccounts([]);setTelegramTestAvailable(false);setEmailTestAvailable(false);setAccount('');setSimulatorConfirmation(null);setUnknownSimulator('');setKeySecret('');setMode('login');setLoginFactor('otp');clearRecoverySecrets();setReplacement(null);setRecoveryWindow(null);setRecoveryRemaining(null);setAuthenticationMethod('password');onSignedOut()}
  useEffect(()=>{mounted.current=true;if(initialSession)void perform(async()=>{
    const me=await api('/v1/auth/me');
    if(initialSession.sessionId&&me.session_id!==initialSession.sessionId){clearIdentity();setNotice(t('Сессия изменилась. Войдите снова.','The session changed. Sign in again.'));return}
    applyIdentityStatus(me);const rows=await loadWorkspaces();
    const selected=rows.find(item=>item.id===initialSession.workspaceId);
    const chosen=await chooseWorkspace(initialSession.workspaceId,rows,initialSession.accountId,restoreView!=='billing');
    if(restoreView==='reports'&&selected&&canViewReports(selected.role,mfaVerified.current)){
      onOpen({...initialSession,workspaceId:selected.id,workspaceName:selected.name,accountId:chosen,role:selected.role,consoleView:'reports',...statusProps(me)});
      return;
    }
    if(restoreView==='billing'&&selected&&['owner','admin','billing_viewer'].includes(selected.role)&&(selected.role!=='owner'||mfaVerified.current)){
      saveWorkspaceLocation(selected.id,'','billing');
      onOpen({...initialSession,workspaceId:selected.id,workspaceName:selected.name,accountId:'',role:selected.role,consoleView:'billing',...statusProps(me)});
      return;
    }
    if((restoreView==='messages'||restoreView==='inbox')&&chosen&&selected&&['owner','admin','supervisor','operator'].includes(selected.role)){
      saveWorkspaceLocation(selected.id,chosen,restoreView);
      onOpen({...initialSession,workspaceId:selected.id,workspaceName:selected.name,accountId:chosen,role:selected.role,consoleView:restoreView,...statusProps(me)});
    }
  });return()=>{mounted.current=false;busyRef.current=false;sessionVersion.current++;workspaceVersion.current++;operationVersion.current++}},[]);
  async function importMail(file:File,purpose:'verify_email'|'reset_password'){
    const scope=captureScope();
    if(file.size>16384)throw new Error(t('Файл письма слишком большой.','Mail file is too large.'));
    let data;try{data=JSON.parse(await file.text())}catch{throw new Error(t('Не удалось прочитать письмо.','Could not read the mail file.'))}
    assertScope(scope);
    if(data?.purpose!==purpose||typeof data.token!=='string'||data.token.length<40||data.token.length>150)throw new Error(t('Файл не содержит подходящий код.','The file does not contain the required token.'));
    if(purpose==='verify_email')setVerification(data.token);else setResetToken(data.token);
    if(typeof data.recipient==='string')setEmail(data.recipient);
  }
  const selectedRole=workspaces.find(item=>item.id===workspace)?.role;
  const workspaceAccessible=selectedRole!=='owner'||mfa;
  const canManageKeys=workspaceAccessible&&['owner','admin','developer'].includes(selectedRole??'');
  const canUseMessages=workspaceAccessible&&['owner','admin','supervisor','operator'].includes(selectedRole??'');
  const canUseBilling=workspaceAccessible&&['owner','admin','billing_viewer'].includes(selectedRole??'');
  const canCreateAccounts=workspaceAccessible&&['owner','admin'].includes(selectedRole??'');
  const currentWorkspace = workspaces.find(item => item.id === workspace);
  const localAccount = accounts.find(item => item.id === account && ['simulator', 'web_chat', 'telegram_bot_api', 'email'].includes(item.connector_type));
  const simulatorActions: Record<SimulatorOperation, string> = {
    start: t('Запустить','Start'),
    stop: t('Остановить','Stop'),
    restart: t('Перезапустить','Restart'),
  };
  async function changeLocalAccount(id: string, operation: SimulatorOperation, connector = localAccount?.connector_type ?? 'simulator') {
    const expected = operation === 'stop' ? 'disconnected' : 'connected';
    try {
      const result = await api(`/v1/accounts/${id}/${operation}`,'POST');
      if (result?.account_id !== id || result.status !== expected || (connector === 'web_chat' ? typeof result.synthetic !== 'boolean' : result.synthetic !== true)) {
        throw new IdentityFailure(t('Сервер не подтвердил состояние аккаунта.','The server did not confirm the account state.'), true);
      }
    } catch (failure) {
      if (failure instanceof IdentityFailure && failure.uncertain) {
        setUnknownSimulator(id);
        throw new IdentityFailure(t('Результат неизвестен. Обновите список аккаунтов перед повтором действия.','The outcome is unknown. Refresh the account list before repeating the action.'));
      }
      throw failure;
    }
    setAccounts(rows => rows.map(item => item.id === id ? { ...item, status: expected } : item));
    setNotice(t('Состояние аккаунта обновлено.','Account state updated.'));
  }
  async function createLocalAccount(connector:LocalConnector) {
    const name=accountName.trim();
    if (!name) throw new IdentityFailure(t('Введите название аккаунта.','Enter an account name.'));
    const previous=simulatorCreation.current;
    const operation=previous?.name===name&&previous.connector===connector?previous:{name,connector,id:crypto.randomUUID()};
    simulatorCreation.current=operation;
    const created = await api('/v1/accounts','POST',{name,connector_type:connector},workspace,csrf,
      {'Idempotency-Key':operation.id});
    if (typeof created?.id !== 'string' || created.connector_type !== connector) {
      throw new IdentityFailure(t('Сервер не подтвердил создание аккаунта.','The server did not confirm account creation.'),true);
    }
    simulatorCreation.current=null;
    setAccountName('');
    await chooseWorkspace(workspace,workspaces,created.id);
    // Create and start are separate operations. The account stays visible if startup fails.
    await changeLocalAccount(created.id,'start',connector);
  }
  async function enrollMfa(){const scope=captureScope();const data=await api('/v1/auth/mfa/enroll','POST');const image=await QRCode.toDataURL(data.provisioning_uri,{width:220,margin:2});assertScope(scope);setMfaPending(new Date(Date.now()+(data.expires_in??300)*1000).toISOString());setQr(image)}
  async function createIntegrationKey(){
    setKeySecret('');
    const data=await api('/v1/api-keys','POST',{label:keyLabel,account_ids:[account],actions:selectedRole==='developer'?['accounts:read']:['accounts:read','messages:read','messages:send'],expires_in_days:30});
    setKeySecret(data.secret);setKeyRevision(value=>value+1);
  }
  async function copyIntegrationKey(){const scope=captureScope();await navigator.clipboard.writeText(keySecret);assertScope(scope);setNotice(t('Ключ скопирован','Key copied'))}
  async function submitIdentity(){
    if(mode==='register') {await api('/v1/auth/register','POST',{email,password});setPassword('');setMode('verify');setNotice(t('Запрос принят. Проверочное письмо появится в локальной почте после обработки.','Request accepted. The verification message will appear in local mail after processing.'));return}
    if(mode==='verify') {await api('/v1/auth/verify-email','POST',{token:verification});setVerification('');setMode('login');setNotice(t('Email подтверждён. Войдите с паролем.','Email verified. Sign in with your password.'));return}
    if(mode==='reset') {await api('/v1/auth/password-reset','POST',{email});setMode('reset-complete');setPassword('');setNotice(t('Если аккаунт существует, инструкция появится в локальной почте после обработки.','If the account exists, a reset instruction will appear in local mail after processing.'));return}
    if(mode==='reset-complete'){await api('/v1/auth/password-reset/complete','POST',{token:resetToken,password});clearIdentity();setNotice(t('Пароль изменён. Все прежние сессии завершены. Войдите снова.','Password changed. All previous sessions were revoked. Sign in again.'));return}
    const data=await api('/v1/auth/login','POST',{email,password,...(loginFactor==='recovery'?{recovery_code:recoveryCode}:otp?{otp}:{})});
    if (typeof data.csrf_token !== 'string' || !data.csrf_token) {
      throw new IdentityFailure(t('Сервер не подтвердил вход.','The server did not confirm sign-in.'), true);
    }
    const location=readWorkspaceLocation();
    onAuthenticated({workspaceId:location.workspaceId,accountId:location.accountId,csrf:data.csrf_token,
      email,sessionId:data.session_id,...statusProps(data)});
  }
  function statusProps(data:IdentityStatus):Partial<UserSession>{return {...(data.id?{userId:data.id}:{}),...(typeof data.locale==='string'?{locale:data.locale}:{}),...(typeof data.timezone==='string'?{timezone:data.timezone}:{}),mfaVerified:data.mfa_verified,mfaEnrolled:data.mfa_enrolled??data.mfa_verified,mfaEnrollmentExpiresAt:data.mfa_enrollment_expires_at??null,authenticationMethod:data.authentication_method,recoveryCodesRemaining:data.recovery_codes_remaining,recoveryReplacementExpiresAt:data.recovery_replacement_expires_at??null,mfaReplacement:data.mfa_replacement??null}}
  function renewSession(data:IdentityStatus&{csrf_token:string}){sessionVersion.current++;clearRecoverySecrets();setCsrf(data.csrf_token);applyIdentityStatus(data);onSessionRenewed(data.csrf_token,data.session_id,statusProps(data));setQr('');setOtp('')}
  async function mfaMutation(path:string,body:unknown){
    try{return await api(path,'POST',body,'')}
    catch(cause){if(cause instanceof IdentityFailure&&cause.uncertain)throw new IdentityFailure(t('Результат изменения MFA неизвестен. Обновите страницу, чтобы проверить сессию, прежде чем повторять изменение. Одноразовые коды из потерянного ответа восстановить нельзя.','The MFA change outcome is unknown. Reload to check your session before repeating the change. One-time codes from a lost response cannot be recovered.'));throw cause}
  }
  async function confirmMfa(){
    const data=await mfaMutation('/v1/auth/mfa/confirm',{otp});renewSession(data);
    const refresh=workspace?chooseWorkspace(workspace):Promise.resolve('');
    setRecoveryCodes(data.recovery_codes??[]);setNotice(t('MFA включена. Сессия обновлена.','MFA enabled. Session renewed.'));
    await refresh;
  }
  async function refreshRecovery(){const data=await api('/v1/auth/mfa/recovery-codes','GET',undefined,'');setRecoveryRemaining(data.remaining)}
  async function refreshMfaStatus(){const data=await api('/v1/auth/me','GET',undefined,'');if(sessionId.current&&data.session_id!==sessionId.current){clearIdentity();return}if(data.mfa_replacement?.id!==replacement?.id){setReplacementQr('');setReplacementOtp('')}applyIdentityStatus(data)}
  function beginSecurity(action:'rotate'|'replace'){
    setRecoveryCodes([]);setSecurityPassword('');setSecurityOtp('');setSecurityCode('');setSecurityFactor(action==='replace'&&recentRecovery?'recovery_session':'otp');setSecurityAction(action);setError('');setNotice('');
  }
  async function submitSecurity(){
    const scope=captureScope();const factor=securityFactor==='recovery'?{recovery_code:securityCode}:securityFactor==='otp'?{otp:securityOtp}:{};
    try{
      if(securityAction==='rotate'){
        const data=await mfaMutation('/v1/auth/mfa/recovery-codes/rotate',{password:securityPassword,...factor});
        clearRecoverySecrets();setRecoveryCodes(data.recovery_codes);setRecoveryRemaining(data.remaining);setNotice(t('Резервные коды заменены. Прежние коды больше не действуют.','Recovery codes replaced. Previous codes no longer work.'));
      }else{
        const data=await mfaMutation('/v1/auth/mfa/replacement/start',{password:securityPassword,...factor});
        const image=await QRCode.toDataURL(data.provisioning_uri,{width:220,margin:2});assertScope(scope);
        setReplacement(data.mfa_replacement??{id:data.replacement_id,expires_at:data.expires_at});setReplacementQr(image);setReplacementOtp('');setSecurityAction(null);
        setNotice(t('Добавьте новый аутентификатор и подтвердите код. Прежний остаётся действующим до подтверждения.','Add the new authenticator and confirm its code. The previous authenticator remains active until confirmation.'));
      }
    }finally{try{assertScope(scope);setSecurityPassword('');setSecurityOtp('');setSecurityCode('')}catch{/* A newer identity owns the fields. */}}
  }
  async function confirmReplacement(){
    if(!replacement)return;
    const data=await mfaMutation('/v1/auth/mfa/replacement/confirm',{replacement_id:replacement.id,otp:replacementOtp});renewSession(data);
    const refresh=workspace?chooseWorkspace(workspace):Promise.resolve('');
    setRecoveryCodes(data.recovery_codes??[]);setNotice(t('Аутентификатор заменён. Прежний аутентификатор, резервные коды и другие сессии отозваны. Сохраните новые коды.','Authenticator replaced. The previous authenticator, recovery codes and other sessions were revoked. Save the new codes.'));
    await refresh;
  }
  async function cancelReplacement(){if(!replacement)return;await mfaMutation('/v1/auth/mfa/replacement/cancel',{replacement_id:replacement.id});setReplacement(null);setReplacementQr('');setReplacementOtp('');setNotice(t('Замена отменена. Прежний аутентификатор продолжает работать.','Replacement cancelled. The previous authenticator remains active.'))}
  async function copyRecoveryCodes(){const scope=captureScope();await navigator.clipboard.writeText(recoveryCodes.join('\n'));assertScope(scope);setNotice(t('Резервные коды скопированы. Сохраните их в безопасном месте.','Recovery codes copied. Store them in a safe place.'))}
  function openConsole(view:'messages'|'inbox'|'billing'='messages'){saveWorkspaceLocation(workspace,account,view);onOpen({workspaceId:workspace,workspaceName:currentWorkspace?.name,accountId:account,csrf,email,userId:userId.current,role:selectedRole,locale:userLocale.current,timezone:userTimezone.current,consoleView:view,sessionId:sessionId.current,mfaVerified:mfa,mfaEnrolled,mfaEnrollmentExpiresAt:mfaPending,authenticationMethod,recoveryCodesRemaining:recoveryRemaining??undefined,recoveryReplacementExpiresAt:recoveryWindow,mfaReplacement:replacement})}
  return <section className={logged ? 'panel identity-panel identity-workspace' : 'panel identity-panel'}>
    <div className="panel-title">
      {logged ? <h1>{t('Управление пространством','Workspace settings')}</h1> : <h2>{t('Вход в кабинет','Sign in to your workspace')}</h2>}
    </div>
    <div className="identity-content">{!logged?<>
      <div className="identity-tabs">{(['login','register','verify','reset'] as const).map((item,index)=><button key={item} disabled={busy} className={mode===item||(item==='reset'&&mode==='reset-complete')?'selected':''} onClick={()=>{setMode(item);setPassword('');setOtp('');setRecoveryCode('');setLoginFactor('otp');setVerification('');setResetToken('');setError('');setNotice('')}}>{[t('Вход','Sign in'),t('Регистрация','Register'),t('Проверка email','Verify email'),t('Сброс пароля','Reset password')][index]}</button>)}</div>
      <p className="muted small">{t('Локальная разработка: письма остаются на этом компьютере. Реальные каналы и платежи отключены.','Local development: mail stays on this computer. Real channels and payments are disabled.')}</p>
      <form onSubmit={event=>{event.preventDefault();void perform(submitIdentity)}}>
        {mode!=='verify'&&mode!=='reset-complete'&&<label>Email<input type="email" autoComplete="username" value={email} onChange={event=>setEmail(event.target.value)} required/></label>}
        {(mode==='login'||mode==='register'||mode==='reset-complete')&&<label>{mode==='reset-complete'?t('Новый пароль','New password'):t('Пароль','Password')}<input type="password" minLength={12} maxLength={128} autoComplete={mode==='login'?'current-password':'new-password'} value={password} onChange={event=>setPassword(event.target.value)} required/></label>}
        {mode==='login'&&<><label>{t('Способ подтверждения MFA','MFA verification method')}<select value={loginFactor} disabled={busy} onChange={event=>{setLoginFactor(event.target.value as 'otp'|'recovery');setOtp('');setRecoveryCode('')}}><option value="otp">{t('Код аутентификатора','Authenticator code')}</option><option value="recovery">{t('Резервный код','Recovery code')}</option></select></label>{loginFactor==='otp'?<label>{t('Код MFA, если включён','MFA code, if enabled')}<input inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{6}" value={otp} onChange={event=>setOtp(event.target.value)} maxLength={6}/></label>:<><label>{t('Одноразовый резервный код','One-time recovery code')}<input type="password" autoComplete="off" spellCheck={false} minLength={40} maxLength={40} required value={recoveryCode} onChange={event=>setRecoveryCode(event.target.value)}/></label><p className="muted small">{t('Код используется один раз вместе с паролем. Вход по резервному коду завершает прежние сессии.','Use the code once with your password. Recovery-code sign-in revokes previous sessions.')}</p></>}</>}
        {mode==='verify'&&<><label>{t('Код из проверочного письма','Verification token from email')}<input type="password" autoComplete="off" minLength={40} maxLength={150} value={verification} onChange={event=>setVerification(event.target.value)} required/></label><label>{t('Или открыть файл локального письма','Or open the local mail file')}<input type="file" accept="application/json,.json" disabled={busy} onChange={event=>{const file=event.target.files?.[0];event.target.value='';if(file)void perform(()=>importMail(file,'verify_email'))}}/></label><label>{t('Email для повторного письма','Email for a new verification message')}<input type="email" autoComplete="email" value={email} onChange={event=>setEmail(event.target.value)}/></label><button className="quiet" type="button" disabled={busy||!email} onClick={()=>void perform(async()=>{await api('/v1/auth/verification-request','POST',{email});setVerification('');setNotice(t('Если email ожидает подтверждения, новое письмо появится в локальной почте после обработки. Прежний код больше не действует.','If the email awaits verification, a new message will appear in local mail after processing. The previous token is no longer valid.'))})}>{t('Запросить новое проверочное письмо','Request new verification mail')}</button></>}
        {mode==='reset-complete'&&<><label>{t('Код сброса из письма','Password reset token from email')}<input type="password" autoComplete="off" minLength={40} maxLength={150} value={resetToken} onChange={event=>setResetToken(event.target.value)} required/></label><label>{t('Или открыть файл локального письма','Or open the local mail file')}<input type="file" accept="application/json,.json" disabled={busy} onChange={event=>{const file=event.target.files?.[0];event.target.value='';if(file)void perform(()=>importMail(file,'reset_password'))}}/></label><p className="muted small">{t('После смены пароля все прежние сессии будут завершены.','Changing the password revokes all previous sessions.')}</p></>}
        <button className="primary" disabled={busy} type="submit">{mode==='login'?t('Войти','Sign in'):mode==='register'?t('Создать пользователя','Register user'):mode==='verify'?t('Подтвердить email','Verify email'):mode==='reset-complete'?t('Сохранить новый пароль','Save new password'):t('Запросить сброс','Request reset')} →</button>
        {mode==='reset'&&<button className="quiet" disabled={busy} type="button" onClick={()=>{setMode('reset-complete');setPassword('')}}>{t('У меня уже есть код сброса','I already have a reset token')}</button>}
      </form>
    </>:<>
      <nav className="identity-shortcuts" aria-label={t('Настройки кабинета','Settings navigation')}>
        <a href="#workspace-settings"><Icon name="team"/>{t('Пространство','Workspace')}</a>
        <a href="#personal-security"><Icon name="shield"/>{t('Безопасность','Security')}</a>
        {workspace&&canCreateAccounts&&<a href="#workspace-team"><Icon name="team"/>{t('Команда','Team')}</a>}
        {workspace&&account&&canManageKeys&&<a href="#workspace-integrations"><Icon name="access"/>{t('Интеграции','Integrations')}</a>}
      </nav>
      <div className="identity-grid identity-settings-grid" id="workspace-settings" aria-label={t('Настройки пространства','Workspace settings')}><section className="identity-settings-card"><h3>{t('Рабочие пространства','Workspaces')}</h3><label>{t('Выбрать пространство','Select workspace')}<select disabled={busy} value={workspace} onChange={event=>void perform(()=>chooseWorkspace(event.target.value))}><option value="">{t('Выберите…','Select…')}</option>{workspaces.map(w=><option key={w.id} value={w.id}>{w.name} · {w.role}</option>)}</select></label><form onSubmit={event=>{event.preventDefault();void perform(async()=>{const data=await api('/v1/workspaces','POST',{name:workspaceName,region:'local'});setWorkspaceName('');const rows=await loadWorkspaces();await chooseWorkspace(data.id,rows)})}}><label>{t('Новое пространство','New workspace')}<input required maxLength={100} value={workspaceName} onChange={event=>setWorkspaceName(event.target.value)} placeholder={t('Название команды','Team name')}/></label><button className="secondary" disabled={busy||!mfa}>{t('Создать в локальном регионе','Create in local region')}</button></form></section>
      {workspace&&workspaceAccessible&&selectedRole!=='billing_viewer'&&<section className="identity-settings-card"><h3>{t('Аккаунты каналов','Channel accounts')}</h3><label>{t('Аккаунт','Account')}<select disabled={busy} value={account} onChange={event=>{setAccount(event.target.value);setSimulatorConfirmation(null);setKeySecret('');clearRecoverySecrets();onWorkspaceChange({workspaceId:workspace,workspaceName:currentWorkspace?.name,role:selectedRole,accountId:event.target.value});saveWorkspaceLocation(workspace,event.target.value)}}><option value="">{t('Выберите…','Select…')}</option>{accounts.map(a=><option key={a.id} value={a.id}>{a.name} · {a.status}</option>)}</select></label>{canCreateAccounts&&<form onSubmit={event=>{event.preventDefault();const button=(event.nativeEvent as SubmitEvent).submitter as HTMLButtonElement|null;void perform(()=>createLocalAccount(button?.value==='web_chat'||button?.value==='telegram_bot_api'||button?.value==='email'?button.value:'simulator'))}}><label>{t('Новый аккаунт','New account')}<input required maxLength={100} value={accountName} onChange={event=>setAccountName(event.target.value)} placeholder={t('Название аккаунта','Account name')}/></label><div className="simulator-actions"><button className="secondary" type="submit" value="simulator" disabled={busy}>{t('Добавить симулятор','Add simulator')}</button><button className="secondary" type="submit" value="web_chat" disabled={busy}>{t('Добавить веб-чат','Add web chat')}</button>{telegramTestAvailable&&<button className="secondary" type="submit" value="telegram_bot_api" disabled={busy}>{t('Добавить тестовый Telegram','Add test Telegram')}</button>}{emailTestAvailable&&<button className="secondary" type="submit" value="email" disabled={busy}>{t('Добавить тестовый Email','Add test Email')}</button>}</div></form>}{canCreateAccounts&&localAccount&&['created','connected','disconnected'].includes(localAccount.status)&&<div className="simulator-controls">
        {localAccount.connector_type==='telegram_bot_api'&&<p>{t('Telegram Bot · Тестовый канал','Telegram Bot · Test channel')}</p>}
        {localAccount.connector_type==='email'&&localAccount.test_mailbox&&<p className="test-mailbox">
          <strong>{t('Тестовый почтовый адрес','Test mailbox')}</strong> <code>{localAccount.test_mailbox}</code>
        </p>}
        <p><strong>{t('Состояние','Status')}</strong> <span className="state">{localAccount.status==='connected'?t('Подключён','Connected'):localAccount.status==='created'?t('Создан','Created'):t('Остановлен','Stopped')}</span></p>
        <div className="simulator-actions">
          {localAccount.status==='connected'
            ? <><button className="secondary" type="button" disabled={busy||unknownSimulator===localAccount.id} onClick={()=>setSimulatorConfirmation('stop')}>{simulatorActions.stop}</button>
              <button className="secondary" type="button" disabled={busy||unknownSimulator===localAccount.id} onClick={()=>setSimulatorConfirmation('restart')}>{simulatorActions.restart}</button></>
            : <button className="secondary" type="button" disabled={busy||unknownSimulator===localAccount.id}
                onClick={()=>void perform(()=>changeLocalAccount(localAccount.id,'start'))}>{simulatorActions.start}</button>}
          <button className="quiet" type="button" disabled={busy} onClick={()=>void perform(()=>chooseWorkspace(workspace,workspaces,account))}>{t('Обновить аккаунты','Refresh accounts')}</button>
        </div>
        {simulatorConfirmation&&<div className="simulator-confirmation" role="group" aria-label={t('Подтверждение действия','Confirm action')}>
          <p>{simulatorActions[simulatorConfirmation]} «{localAccount.name}»?</p>
          <div className="simulator-actions">
            <button className="primary" type="button" disabled={busy} onClick={()=>{
              setSimulatorConfirmation(null);void perform(()=>changeLocalAccount(localAccount.id,simulatorConfirmation));
            }}>{t('Подтвердить действие','Confirm action')}</button>
            <button className="secondary" type="button" onClick={()=>setSimulatorConfirmation(null)}>{t('Отмена','Cancel')}</button>
          </div>
        </div>}
      </div>}</section>}
      </div>
      <div className="identity-user" id="personal-security"><span className="avatar">{email[0]?.toUpperCase()}</span><div>{email}<small>{mfa?t('MFA подтверждена','MFA verified'):t('Для владельца требуется MFA','Workspace owners require MFA')}</small></div><button className="quiet" disabled={busy} onClick={()=>void perform(async()=>{await api('/v1/auth/logout','POST');clearIdentity()})}>{t('Выйти из аккаунта','Sign out of account')}</button></div>
      {!mfa&&<div className="mfa-card"><h3>{t('Защитите аккаунт владельца','Protect the owner account')}</h3>
        {mfaEnrolled?<><p>{t('MFA уже настроена, но текущая сессия её не подтверждает. Войдите снова с кодом аутентификатора.','MFA is enrolled but not verified for this session. Sign in again with your authenticator code.')}</p><button className="secondary" disabled={busy} onClick={()=>void perform(async()=>{await api('/v1/auth/logout','POST');clearIdentity();setNotice(t('Войдите снова с кодом аутентификатора.','Sign in again with your authenticator code.'))})}>{t('Перейти к повторному входу','Sign in again')}</button></>:<>
          <p>{t('Добавьте аккаунт в приложение аутентификации и подтвердите шестизначным кодом.','Add the account to your authenticator and confirm with a six-digit code.')}</p>
          {!qr&&mfaPending&&<p>{t('Прежняя настройка ожидает подтверждения до','The previous enrollment awaits confirmation until')} {new Date(mfaPending).toLocaleString(lang==='ru'?'ru-RU':'en-US')}. {t('После перезагрузки создайте новый QR; прежний код настройки перестанет действовать.','After a reload, create a new QR; the previous enrollment secret will be replaced.')}</p>}
          {!qr?<button className="secondary" disabled={busy} onClick={()=>void perform(enrollMfa)}>{mfaPending?t('Начать настройку MFA заново','Restart MFA setup'):t('Настроить MFA','Set up MFA')}</button>:<form onSubmit={event=>{event.preventDefault();void perform(confirmMfa)}}><img src={qr} alt={t('QR для настройки MFA','MFA setup QR')} width="220" height="220"/><label>{t('Код аутентификатора','Authenticator code')}<input inputMode="numeric" autoComplete="one-time-code" required pattern="[0-9]{6}" maxLength={6} value={otp} onChange={event=>setOtp(event.target.value)}/></label><button className="primary" disabled={busy}>{t('Подтвердить MFA','Confirm MFA')}</button></form>}
        </>}
      </div>}
      {mfa&&<section className="mfa-card mfa-recovery" aria-label={t('Восстановление MFA','MFA recovery')}>
        <div className="access-heading"><h3>{t('Резервные коды и аутентификатор','Recovery codes & authenticator')}</h3><button className="quiet" disabled={busy} onClick={()=>void perform(refreshRecovery)}>{t('Обновить число кодов','Refresh code count')}</button></div>
        <p>{t('Осталось резервных кодов','Recovery codes remaining')}: {recoveryRemaining??'—'}</p>
        {authenticationMethod==='recovery_code'&&<p className="muted small">{t('Вход выполнен с резервным кодом. Для замены утраченного аутентификатора повторно введите пароль. Первые 5 минут после входа текущая сессия может заменить дополнительный фактор.','You signed in with a recovery code. Enter your password again to replace a lost authenticator. During the first 5 minutes after sign-in, this session can substitute for the additional factor.')}</p>}
        {recoveryCodes.length>0&&<div className="key-reveal recovery-reveal" aria-label={t('Новые резервные коды','New recovery codes')}>
          <p>{t('Сохраните коды сейчас: сервер не покажет их повторно. Каждый код используется один раз вместе с паролем.','Save these codes now: the server cannot show them again. Each code can be used once with your password.')}</p>
          <label>{t('Резервные коды: сохраните сейчас','Recovery codes: save now')}<textarea readOnly rows={10} autoComplete="off" spellCheck={false} value={recoveryCodes.join('\n')}/></label>
          <button className="quiet" disabled={busy} onClick={()=>void perform(copyRecoveryCodes)}>{t('Скопировать резервные коды','Copy recovery codes')}</button><button className="quiet" onClick={()=>{setRecoveryCodes([]);setNotice('')}}>{t('Скрыть резервные коды','Dismiss recovery codes')}</button>
        </div>}
        <div className="mfa-security-actions"><button className="secondary" disabled={busy||Boolean(replacement)} onClick={()=>beginSecurity('rotate')}>{t('Заменить резервные коды','Replace recovery codes')}</button><button className="secondary" disabled={busy||Boolean(replacement)} onClick={()=>beginSecurity('replace')}>{t('Заменить аутентификатор','Replace authenticator')}</button></div>
        {securityAction&&<form className="mfa-security-form" onSubmit={event=>{event.preventDefault();void perform(submitSecurity)}}>
          <h4>{securityAction==='rotate'?t('Новый комплект резервных кодов','New set of recovery codes'):t('Настройка нового аутентификатора','Set up a new authenticator')}</h4>
          <p className="muted small">{securityAction==='rotate'?t('После подтверждения прежние резервные коды перестанут действовать. Сохраните новый комплект.','After confirmation, previous recovery codes stop working. Save the new set.'):t('Прежний аутентификатор продолжит работать до подтверждения нового. Затем прежний фактор, резервные коды и другие сессии будут отозваны.','The previous authenticator stays active until the new one is confirmed. Then the old factor, recovery codes and other sessions will be revoked.')}</p>
          <label>{t('Текущий пароль для изменения MFA','Current password for MFA change')}<input type="password" autoComplete="current-password" minLength={12} maxLength={128} required value={securityPassword} onChange={event=>setSecurityPassword(event.target.value)}/></label>
          <label>{t('Подтверждение изменения MFA','Confirm MFA change with')}<select disabled={busy} value={securityFactor} onChange={event=>{setSecurityFactor(event.target.value as typeof securityFactor);setSecurityOtp('');setSecurityCode('')}}><option value="otp">{t('Код аутентификатора','Authenticator code')}</option><option value="recovery">{t('Резервный код','Recovery code')}</option>{securityAction==='replace'&&<option value="recovery_session" disabled={!recentRecovery}>{t('Недавний вход с резервным кодом (5 минут)','Recent recovery-code sign-in (5 minutes)')}</option>}</select></label>
          {securityFactor==='otp'?<label>{t('Текущий код аутентификатора','Current authenticator code')}<input inputMode="numeric" autoComplete="one-time-code" required pattern="[0-9]{6}" maxLength={6} value={securityOtp} onChange={event=>setSecurityOtp(event.target.value)}/></label>:securityFactor==='recovery'?<label>{t('Резервный код для изменения MFA','Recovery code for MFA change')}<input type="password" autoComplete="off" spellCheck={false} required minLength={40} maxLength={40} value={securityCode} onChange={event=>setSecurityCode(event.target.value)}/></label>:<p className="muted small">{recentRecovery?t('Дополнительный код не нужен: сервер проверит недавний вход с резервным кодом. Пароль обязателен.','No additional code is needed: the server checks your recent recovery-code sign-in. Your password is required.'):t('Пять минут истекли. Выберите код аутентификатора или резервный код.','Five minutes have passed. Choose an authenticator or recovery code.')}</p>}
          <button className="primary" disabled={busy||(securityFactor==='recovery_session'&&!recentRecovery)}>{securityAction==='rotate'?t('Подтвердить замену резервных кодов','Confirm recovery code replacement'):t('Получить QR нового аутентификатора','Get new authenticator QR')}</button><button type="button" className="quiet" disabled={busy} onClick={()=>{setSecurityAction(null);setSecurityPassword('');setSecurityOtp('');setSecurityCode('')}}>{t('Отменить изменение MFA','Cancel MFA change')}</button>
        </form>}
        {replacement&&<div className="mfa-replacement" aria-label={t('Ожидающая замена аутентификатора','Pending authenticator replacement')}>
          <p>{t('Замена ожидает подтверждения до','Replacement awaits confirmation until')} {new Date(replacement.expires_at).toLocaleString(lang==='ru'?'ru-RU':'en-US')}.</p>
          {replacementQr&&new Date(replacement.expires_at).getTime()>clock&&new Date(replacement.expires_at).getTime()>Date.now()?<form onSubmit={event=>{event.preventDefault();void perform(confirmReplacement)}}>
            <img src={replacementQr} alt={t('QR нового аутентификатора','New authenticator QR')} width="220" height="220"/>
            <label>{t('Код нового аутентификатора','New authenticator code')}<input inputMode="numeric" autoComplete="one-time-code" required pattern="[0-9]{6}" maxLength={6} value={replacementOtp} onChange={event=>setReplacementOtp(event.target.value)}/></label>
            <button className="primary" disabled={busy}>{t('Подтвердить новый аутентификатор','Confirm new authenticator')}</button>
          </form>:<p className="muted small">{t('QR больше не показывается. Обновите состояние или отмените прежнюю замену и начните заново.','The QR is no longer displayed. Refresh the state or cancel the previous replacement and start again.')}</p>}
          <button className="quiet" disabled={busy} onClick={()=>void perform(refreshMfaStatus)}>{t('Обновить состояние MFA','Refresh MFA state')}</button><button className="quiet" disabled={busy} onClick={()=>void perform(cancelReplacement)}>{t('Отменить замену аутентификатора','Cancel authenticator replacement')}</button>
        </div>}
      </section>}
      {workspace&&account&&<div className="identity-grid" id="workspace-integrations">{canManageKeys&&<section><h3>{t('Ключ интеграции','Integration key')}</h3><p className="muted small">{selectedRole==='developer'?t('Ключ разработчика разрешает только чтение метаданных выбранного аккаунта.','Developer keys allow only metadata access for the selected account.'):t('Этот ключ даёт чтение аккаунта и чтение/отправку сообщений только выбранного аккаунта.','This key allows account metadata and message read/send for the selected account only.')}</p><form onSubmit={event=>{event.preventDefault();void perform(createIntegrationKey)}}><label>{t('Название ключа','Key name')}<input required maxLength={64} value={keyLabel} onChange={event=>setKeyLabel(event.target.value)}/></label><button className="secondary" disabled={busy||!canManageKeys}>{t('Создать ключ на 30 дней','Create 30-day key')}</button></form>{keySecret&&<div className="key-reveal"><label>{t('Сохраните ключ: он показывается один раз','Save the key: shown once')}<input readOnly type="password" autoComplete="off" value={keySecret}/></label><button className="quiet" onClick={()=>void perform(copyIntegrationKey)}>{t('Скопировать ключ','Copy key')}</button><button className="quiet" onClick={()=>setKeySecret('')}>{t('Скрыть','Dismiss')}</button></div>}</section>}{canUseMessages&&<section><h3>{t('Проверить отправку','Test messaging')}</h3><p className="muted">{t('Откройте кабинет с текущей пользовательской сессией. Сообщения останутся в симуляторе.','Open the console with your current user session. Messages stay in the simulator.')}</p><button className="primary" onClick={()=>openConsole()}>{t('Открыть кабинет','Open console')} →</button><button className="secondary inbox-open" disabled={busy} onClick={()=>openConsole('inbox')}>{t('Открыть общий inbox','Open shared inbox')} →</button></section>}</div>}
      {workspace&&canUseBilling&&<section className="access-list"><h3>{t('Подписка и лимиты','Subscription and limits')}</h3><p className="muted small">{t('Период, отправки, аккаунты и места команды. Локальный тестовый режим без оплаты.','Period, sends, accounts and team seats. Local test mode without payments.')}</p><button className="secondary" disabled={busy} onClick={()=>openConsole('billing')}>{t('Открыть подписку','Open subscription')} →</button></section>}
      <div id="workspace-team">
      {workspace&&canCreateAccounts&&<details className="access-list team-section" key={`team-${workspace}`}
        onToggle={event=>setTeamOpen(event.currentTarget.open)}>
        <summary>{t('Участники и роли','Members and roles')}</summary>
        {teamOpen&&<TeamManagement lang={lang} csrf={csrf} workspace={workspace} accounts={accounts}
          onOwnAccessChanged={async()=>{const rows=await loadWorkspaces();await chooseWorkspace(workspace,rows,account)}}/>}
      </details>}
      <AccessManagement key={workspace} lang={lang} csrf={csrf} workspace={workspace} accounts={accounts} keysEnabled={canManageKeys} keyRevision={keyRevision} onSignOut={clearIdentity}/>
      {canCreateAccounts&&workspace&&account&&<WebhookManagement key={`webhooks-${workspace}-${account}`} lang={lang} csrf={csrf} workspace={workspace} account={account} role={selectedRole}/>}
      <InvitationManagement key={`invitations-${workspace}`} lang={lang} csrf={csrf} workspace={workspaceAccessible?workspace:""} role={workspaceAccessible?selectedRole:undefined} accounts={accounts} onAccepted={async id=>{const rows=await loadWorkspaces();await chooseWorkspace(id,rows);setNotice(t('Приглашение принято.','Invitation accepted.'))}}/>
      </div>
    </>}
    {error&&<div className="feedback error" role="alert">{error}</div>}{notice&&<div className="feedback success" role="status">{notice}</div>}
    </div></section>;
}
