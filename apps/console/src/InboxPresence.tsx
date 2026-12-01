import { useEffect, useRef, useState } from 'react';
import { date, integer, record, uuid, Unconfirmed, type PrivateRequest } from './inboxPrivate';
import { useInboxRefresh } from './inboxRefresh';
import { type FeedMode } from './inboxRealtime';

type Typing = 'none' | 'reply' | 'note';
type Lease = { token: string; epoch: number };
type Colleague = { membership_id: string; viewing: boolean; typing: Typing; view_expires_at: string; typing_expires_at: string | null; viewUntil: number; typingUntil: number };
type Props = { lang: 'ru'|'en'; workspace: string; conversation: string; account: string; csrf: string; mode: FeedMode; leaseRevision: number; connection: () => Lease | null; request: PrivateRequest; onRestart: () => void; onDenied: (status: number) => void; blocked: boolean };
const exact = (value: unknown, keys: string[]): value is Record<string, unknown> => record(value) && Object.keys(value).length === keys.length && keys.every(key => Object.hasOwn(value,key));
export function presenceView(value: unknown, conversation: string, now = Date.now()): { items: Colleague[]; hasMore: boolean } {
  if (!exact(value,['conversation_id','server_time','items','has_more']) || value.conversation_id !== conversation || !date(value.server_time) || !Array.isArray(value.items) || value.items.length > 20 || typeof value.has_more !== 'boolean') throw new Unconfirmed();
  const server = Date.parse(value.server_time), ids = new Set<string>();
  const items = value.items.map(item => {
    if (!exact(item,['membership_id','viewing','typing','view_expires_at','typing_expires_at']) || !uuid(item.membership_id) || ids.has(item.membership_id) || item.viewing !== true || !['none','reply','note'].includes(String(item.typing)) || !date(item.view_expires_at) || (item.typing === 'none' ? item.typing_expires_at !== null : !date(item.typing_expires_at))) throw new Unconfirmed();
    ids.add(item.membership_id); const viewRemaining = Date.parse(item.view_expires_at) - server, typingRemaining = item.typing_expires_at ? Date.parse(String(item.typing_expires_at)) - server : 0;
    if (viewRemaining <= 0 || viewRemaining > 30_000 || typingRemaining < 0 || typingRemaining > 8000) throw new Unconfirmed();
    return { ...item, viewUntil: now + viewRemaining, typingUntil: now + typingRemaining } as Colleague;
  });
  return { items, hasMore: value.has_more };
}

// A lease has one sequence across every selected conversation. Advisory writes
// carry no draft text and never claim, send, mark seen or change a control version.
export function useInboxPresence(props: Props) {
  const services = useRef(props); services.current = props;
  const generation = useRef(0), sequence = useRef({ epoch: -1, value: 0 }), typing = useRef<Typing>('none'), typedAt = useRef(0), activityAt = useRef(Date.now());
  const signal = useRef<() => void>(() => undefined), flight = useRef<Promise<void> | null>(null), readGeneration = useRef(0);
  const [items,setItems] = useState<Colleague[]>([]), [hasMore,setHasMore] = useState(false), [error,setError] = useState('');
  const context = JSON.stringify([props.workspace,props.account,props.conversation,props.csrf]); const latestContext = useRef(context); latestContext.current = context;
  async function load(freshAfterJoin=false):Promise<void> {
    if (!props.conversation || props.blocked || document.visibilityState !== 'visible' || navigator.onLine === false || ['starting','paused','blocked'].includes(services.current.mode)) return;
    if (flight.current) {const scope=context;await flight.current;if(freshAfterJoin&&scope===latestContext.current)await load();return;}
    const stamp = readGeneration.current, scope = context;
    const run = (async () => {
      try { const value = await services.current.request(`/v1/conversations/${props.conversation}/presence`, { headers: { 'X-MP-Bootstrap':'1','X-MP-Background':'1' } });
        if (stamp !== readGeneration.current || scope !== latestContext.current) return; const parsed = presenceView(value,props.conversation); setItems(parsed.items);setHasMore(parsed.hasMore);setError('');
      } catch { if (stamp === readGeneration.current && scope === latestContext.current) {setItems([]);setHasMore(false);setError(props.lang === 'ru'?'Статус коллег не подтверждён.':'Colleague status unconfirmed.');} }
    })(); flight.current = run; try { await run; } finally {if(flight.current===run)flight.current=null;}
  }
  useInboxRefresh(['presence'],cause => load(cause==='metadata'||cause==='initial'),Boolean(props.conversation)&&!props.blocked&&!['starting','paused','blocked'].includes(props.mode));
  useEffect(() => { readGeneration.current += 1; flight.current=null;setItems([]);setHasMore(false);setError(''); if(props.conversation&&!props.blocked)void load();return()=>{readGeneration.current+=1;flight.current=null;}; },[context,props.blocked]);
  useEffect(() => {
    const stamp = ++generation.current; let stopped = false, lastSent = 0, sentViewing = false, sentTyping: Typing = 'none', retryAfter = 0;
    const controllers = new Set<AbortController>(); const lease = props.connection(); typing.current='none';typedAt.current=0;
    const current = () => !stopped && stamp===generation.current && context===latestContext.current && !services.current.blocked && services.current.connection()?.epoch===lease?.epoch;
    const nextSequence = () => {if(!lease)return null;if(sequence.current.epoch!==lease.epoch)sequence.current={epoch:lease.epoch,value:0};if(sequence.current.value>=Number.MAX_SAFE_INTEGER)return null;return ++sequence.current.value;};
    async function write(viewing: boolean, state: Typing, final=false) {
      if (!lease || !props.conversation || navigator.onLine === false || (!final&&!current()))return; const issued=nextSequence();if(!issued){if(current())services.current.onRestart();return;}
      const controller=new AbortController();controllers.add(controller);const deadline=window.setTimeout(()=>controller.abort(),15_000);
      lastSent=Date.now();sentViewing=viewing;sentTyping=state;
      try { const response=await fetch(`/v1/conversations/${props.conversation}/presence`,{method:'POST',credentials:'same-origin',cache:'no-store',signal:controller.signal,headers:{'Content-Type':'application/json','X-Workspace-ID':props.workspace,'X-CSRF-Token':props.csrf},body:JSON.stringify({viewing,typing:state,connection_token:lease.token,sequence:issued})});
        if(final||!current())return;
        if([401,403,404].includes(response.status)){services.current.onDenied(response.status);return;}
        if([410,422].includes(response.status)){services.current.onRestart();return;}
        if(response.status===429){retryAfter=Date.now()+5000;return;}
        const value:unknown=await response.json();if(!current())return;
        if(!response.ok||!exact(value,['conversation_id','sequence','view_expires_at','typing_expires_at'])||value.conversation_id!==props.conversation||!integer(value.sequence,issued)||!date(value.view_expires_at)||(value.typing_expires_at!==null&&!date(value.typing_expires_at)))throw new Unconfirmed();
      } catch {if(current()&&!final)setError(props.lang==='ru'?'Статус присутствия не подтверждён.':'Presence status unconfirmed.');}
      finally{clearTimeout(deadline);controllers.delete(controller);}
    }
    function tick() {
      if(!current()||!lease||services.current.mode!=='connected'||!props.conversation)return;
      const now=Date.now(), viewing=document.visibilityState==='visible'&&document.hasFocus()&&!document.querySelector('dialog[open]')&&now-activityAt.current<60_000;
      const desired:Typing=viewing&&now-typedAt.current<6000?typing.current:'none';
      if(!viewing){if(sentViewing||sentTyping!=='none')void write(false,'none');return;}
      if(sentTyping!=='none'&&desired!==sentTyping){void write(true,'none');return;}
      if(now>=retryAfter&&now-lastSent>=5000)void write(true,desired);
    }
    signal.current=tick;
    const activity=()=>{activityAt.current=Date.now();tick();}, visibility=()=>tick();
    for(const event of ['pointerdown','keydown','focus'])window.addEventListener(event,activity);
    window.addEventListener('blur',visibility);document.addEventListener('visibilitychange',visibility);document.addEventListener('close',activity,true);
    const dialogs=new MutationObserver(tick);dialogs.observe(document.body,{subtree:true,childList:true,attributes:true,attributeFilter:['open']});
    const timer=window.setInterval(()=>{const now=Date.now();setItems(old=>old.filter(item=>item.viewUntil>now).map(item=>item.typingUntil<=now&&item.typing!=='none'?{...item,typing:'none' as const}:item));tick();},1000);
    tick();
    return()=>{stopped=true;generation.current+=1;signal.current=()=>undefined;clearInterval(timer);dialogs.disconnect();for(const controller of controllers)controller.abort('request_replaced');if(lease&&(!props.connection()||props.connection()?.epoch===lease.epoch)&&(sentViewing||sentTyping!=='none'))void write(false,'none',true);for(const event of ['pointerdown','keydown','focus'])window.removeEventListener(event,activity);window.removeEventListener('blur',visibility);document.removeEventListener('visibilitychange',visibility);document.removeEventListener('close',activity,true);};
  },[context,props.blocked,props.mode,props.leaseRevision]);
  return {items,hasMore,error,typing:(state:'reply'|'note',active:boolean)=>{typing.current=active?state:'none';typedAt.current=active?Date.now():0;if(active)activityAt.current=Date.now();signal.current();}};
}

export default function InboxPresence({lang,view}:{lang:'ru'|'en';view:ReturnType<typeof useInboxPresence>}) {
  const t=(ru:string,en:string)=>lang==='ru'?ru:en;
  return <section className="inbox-presence" aria-label={t('Присутствие коллег','Colleague presence')}><strong>{t('Коллеги в диалоге','Colleagues in this conversation')}</strong><p className="muted">{t('Подсказка может запаздывать. Право ответа и назначение проверяются сервером отдельно.','This advisory may be delayed. The server checks reply permission and assignment separately.')}</p>{view.items.length?<ul>{view.items.map(item=><li key={item.membership_id}><code>{item.membership_id}</code> · {item.typing==='reply'?t('печатает ответ','typing a reply'):item.typing==='note'?t('пишет внутреннюю заметку','writing an internal note'):t('смотрит диалог','viewing conversation')}</li>)}</ul>:<p>{t('Нет подтверждённых коллег в этом диалоге.','No confirmed colleagues in this conversation.')}</p>}{view.hasMore&&<p>{t('Показаны первые 20 коллег.','Showing the first 20 colleagues.')}</p>}{view.error&&<p role="status">{view.error}</p>}</section>;
}
