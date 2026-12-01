import { test,expect, type Page } from '@playwright/test';
import { THREAD,ACCOUNT,COLLEAGUE,TIME,collaborationBackend,openInbox,openNotes,notePanel } from './inbox-collaboration-fixture';
import { installFeed,emit } from './inbox-realtime-fixture';
// Close the document before Playwright removes its network routes. Otherwise a
// queued background panel read can escape the synthetic fixture during teardown.
test.afterEach(async({page})=>{await page.close();});

async function setup(page:Page) {
  await page.addInitScript(()=>{let focused=true,visible=true;Object.defineProperty(document,'hasFocus',{value:()=>focused});Object.defineProperty(document,'visibilityState',{get:()=>visible?'visible':'hidden'});(window as unknown as {presenceFocus:(value:boolean)=>void;presenceVisible:(value:boolean)=>void}).presenceFocus=value=>{focused=value;window.dispatchEvent(new Event(value?'focus':'blur'));};(window as unknown as {presenceVisible:(value:boolean)=>void}).presenceVisible=value=>{visible=value;document.dispatchEvent(new Event('visibilitychange'));};});
  await installFeed(page,true);const backend=await collaborationBackend(page);await page.clock.install({time:new Date(TIME)});await page.clock.pauseAt(new Date(Date.parse(TIME)+1000));
  const state={colleagues:true,malformed:false,held:false,late:[] as {fulfill:(options:unknown)=>Promise<void>}[]};
  await page.route('**/v1/conversations/*/presence',async route=>{
    const request=route.request(),body=request.postDataJSON()??{},id=new URL(request.url()).pathname.split('/')[3];
    backend.state.requests.push({path:new URL(request.url()).pathname,query:new URLSearchParams(),method:request.method(),body,key:undefined,headers:request.headers()});
    if(state.held&&request.method()==='POST'){state.late.push(route as never);return;}
    if(state.malformed)return route.fulfill({json:{conversation_id:id,server_time:TIME,items:[{membership_id:COLLEAGUE,viewing:true,typing:'reply',view_expires_at:'2099-01-01T00:00:00Z',typing_expires_at:'2099-01-01T00:00:00Z'}],has_more:false}});
    if(request.method()==='GET')return route.fulfill({json:{conversation_id:id,server_time:TIME,items:state.colleagues?[{membership_id:COLLEAGUE,viewing:true,typing:'reply',view_expires_at:'2026-10-13T01:00:30Z',typing_expires_at:'2026-10-13T01:00:08Z'}]:[],has_more:false}});
    return route.fulfill({json:{conversation_id:id,sequence:body.sequence,view_expires_at:body.viewing?'2026-10-13T01:00:30Z':TIME,typing_expires_at:body.typing==='none'?null:'2026-10-13T01:00:08Z'}});
  });
  await openInbox(page);await expect(page.getByRole('region',{name:'Присутствие коллег',exact:true})).toContainText(COLLEAGUE);
  return {...backend,presence:state,writes:()=>backend.state.requests.filter(item=>item.path.endsWith('/presence')&&item.method==='POST')};
}

test('typing is finite advisory metadata, keeps a per-lease sequence and never sends the customer draft',async({page})=>{
  const {state,writes}=await setup(page);const baseline=writes().length;await page.getByLabel('Ответ оператора',{exact:true}).fill('PRIVATE draft stays in this textarea');await page.clock.fastForward(5100);
  await expect.poll(()=>writes().slice(baseline).some(item=>item.body.typing==='reply')).toBe(true);
  expect(writes().every(item=>Object.keys(item.body).sort().join(',')==='connection_token,sequence,typing,viewing')).toBe(true);
  const previous=new Map<string,number>();for(const item of writes()){const lease=String(item.body.connection_token),sequence=Number(item.body.sequence);expect(sequence).toBeGreaterThan(previous.get(lease)??0);previous.set(lease,sequence);expect(JSON.stringify(item.body)).not.toContain('PRIVATE draft');expect(item.key).toBeUndefined();}
  expect(state.requests.filter(item=>item.path.endsWith('/messages')&&item.method==='POST')).toHaveLength(0);await expect(page.getByLabel('Ответ оператора',{exact:true})).toHaveValue('PRIVATE draft stays in this textarea');
  await page.clock.fastForward(1100);await expect.poll(()=>writes().at(-1)?.body.typing).toBe('none');
});

test('switching reply to note clears the previous typing state before a bounded active heartbeat',async({page})=>{
  const {writes}=await setup(page);await page.getByLabel('Ответ оператора',{exact:true}).fill('Reply draft');await page.clock.fastForward(5100);await expect.poll(()=>writes().at(-1)?.body.typing).toBe('reply');
  await openNotes(page);await notePanel(page).getByLabel('Текст внутренней заметки',{exact:true}).fill('Note draft');await expect.poll(()=>writes().at(-1)?.body.typing).toBe('none');await page.clock.fastForward(5100);await expect.poll(()=>writes().at(-1)?.body.typing).toBe('note');
  await expect(page.getByLabel('Ответ оператора',{exact:true})).toHaveValue('Reply draft');await expect(notePanel(page).getByLabel('Текст внутренней заметки',{exact:true})).toHaveValue('Note draft');
});

test('blur, dialogs, inactivity and hidden pages stop viewing rather than renew it indefinitely',async({page})=>{
  const {writes}=await setup(page);await expect.poll(()=>writes().some(item=>item.body.viewing===true)).toBe(true);
  await page.evaluate(()=>(window as unknown as {presenceFocus:(value:boolean)=>void}).presenceFocus(false));await expect.poll(()=>writes().at(-1)?.body.viewing).toBe(false);
  await page.evaluate(()=>(window as unknown as {presenceFocus:(value:boolean)=>void}).presenceFocus(true));await page.clock.fastForward(5100);await expect.poll(()=>writes().at(-1)?.body.viewing).toBe(true);
  await page.evaluate(()=>{const dialog=document.createElement('dialog');dialog.id='synthetic-presence-dialog';document.body.append(dialog);dialog.showModal();});await expect.poll(()=>writes().at(-1)?.body.viewing).toBe(false);
  await page.evaluate(()=>document.querySelector<HTMLDialogElement>('#synthetic-presence-dialog')!.close());await page.clock.fastForward(5100);await expect.poll(()=>writes().at(-1)?.body.viewing).toBe(true);
  await page.clock.fastForward(61_000);await expect.poll(()=>writes().at(-1)?.body.viewing).toBe(false);const baseline=writes().length;await page.clock.fastForward(10_000);expect(writes()).toHaveLength(baseline);
  await page.evaluate(()=>(window as unknown as {presenceVisible:(value:boolean)=>void}).presenceVisible(false));await page.clock.fastForward(10_000);expect(writes()).toHaveLength(baseline);
});

test('colleague typing expires locally without a repeated GET and malformed long leases cannot remain visible',async({page})=>{
  const {state,presence}=await setup(page),region=page.getByRole('region',{name:'Присутствие коллег',exact:true});await expect(region).toContainText('печатает ответ');
  const reads=()=>state.requests.filter(item=>item.path.endsWith('/presence')&&item.method==='GET').length;const baseline=reads();await page.clock.fastForward(8100);await expect(region).not.toContainText('печатает ответ');await expect(region).toContainText('смотрит диалог');expect(reads()).toBe(baseline);
  presence.malformed=true;await emit(page,['presence']);await page.clock.fastForward(300);await expect(region).toContainText('Статус коллег не подтверждён');await expect(region).not.toContainText(COLLEAGUE);
});

test('an out-of-order old-thread acknowledgement cannot restore presence or purge a replacement thread',async({page})=>{
  const {state,presence,writes}=await setup(page);presence.held=true;await page.getByLabel('Ответ оператора',{exact:true}).fill('Old reply draft');await page.clock.fastForward(5100);await expect.poll(()=>presence.late.length).toBeGreaterThan(0);
  const old=presence.late[0];presence.held=false;await page.getByLabel('Аккаунт inbox',{exact:true}).selectOption('bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb');await page.locator('.inbox-conversation').first().click();await expect(page.getByRole('region',{name:'Переписка диалога',exact:true})).toContainText('Second account customer');
  await old.fulfill({status:403,body:'old scope denied'}).catch(()=>undefined);await expect(page.getByRole('region',{name:'Переписка диалога',exact:true})).toContainText('Second account customer');await expect(page.getByLabel('Ответ оператора',{exact:true})).toHaveValue('');
  expect(state.requests.filter(item=>item.path.endsWith('/messages')&&item.method==='POST')).toHaveLength(0);expect(writes().every(item=>Number.isSafeInteger(item.body.sequence))).toBe(true);
});
