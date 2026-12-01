import { test,expect,type Page } from '@playwright/test';
import { ACCOUNT,SECOND,THREAD,TIME,WORKSPACE,MEMBER,USER,collaborationBackend,note,notePanel,openInbox,openNotes } from './inbox-collaboration-fixture';
import { installFeed,feedSnapshot,ready,emit,control,raw,location } from './inbox-realtime-fixture';

async function networkState(page:Page,initial=true) {
  await page.addInitScript(initial=>{let online=initial;Object.defineProperty(navigator,'onLine',{get:()=>online});Object.defineProperty(document,'hasFocus',{value:()=>true});(window as unknown as {setFeedOnline:(value:boolean)=>void}).setFeedOnline=value=>{online=value;window.dispatchEvent(new Event(value?'online':'offline'));};},initial);
}
async function online(page:Page,value:boolean) {await page.evaluate(value=>(window as unknown as {setFeedOnline:(value:boolean)=>void}).setFeedOnline(value),value);}

test('initial offline mount does not open a feed or private reads and duplicate online events join once behind ready',async({page})=>{
  await networkState(page,false);await installFeed(page);const {state}=await collaborationBackend(page);await page.clock.install({time:new Date(TIME)});await page.clock.pauseAt(new Date(Date.parse(TIME)+1000));await page.goto(location);
  await expect(page.getByRole('status',{name:'Обновление inbox',exact:true})).toContainText('приостановлены');expect(await page.evaluate(()=>navigator.onLine)).toBe(false);expect(await feedSnapshot(page)).toHaveLength(0);
  const reads=()=>state.requests.filter(item=>item.path==='/v1/conversations');await page.clock.fastForward(61_000);expect(reads()).toHaveLength(0);expect(await feedSnapshot(page)).toHaveLength(0);
  await online(page,true);await online(page,true);await online(page,true);await expect.poll(async()=>(await feedSnapshot(page)).length).toBe(1);await page.clock.fastForward(5100);expect(reads()).toHaveLength(0);expect(await feedSnapshot(page)).toHaveLength(1);
  await ready(page);await expect(page.locator('.inbox-conversation')).toHaveCount(1);expect(reads()).toHaveLength(1);
});

test('offline stops an active feed, queued refresh and presence while online preserves cursor and drafts behind a new ready',async({page})=>{
  await networkState(page);await installFeed(page);const {state,seedNote}=await collaborationBackend(page),item=seedNote(note('Before network gap'));await page.clock.install({time:new Date(TIME)});await page.clock.pauseAt(new Date(Date.parse(TIME)+1000));await page.goto(location);await ready(page);await page.locator('.inbox-conversation').first().click();await openNotes(page);
  await notePanel(page).getByLabel('Текст внутренней заметки',{exact:true}).fill('Private draft survives offline');await page.getByLabel('Ответ оператора',{exact:true}).fill('Customer draft survives offline');await page.clock.runFor(5500);await expect.poll(()=>state.requests.filter(request=>request.path.endsWith('/presence')&&request.method==='POST').length).toBeGreaterThan(0);
  // Leave a coalesced metadata read queued, then go offline before it flushes.
  await emit(page,['list','notes','presence']);await online(page,false);await expect(page.getByRole('status',{name:'Обновление inbox',exact:true})).toContainText('приостановлены');await expect.poll(async()=>(await feedSnapshot(page)).filter(connection=>!connection.aborted&&!connection.closed).length).toBe(0);
  const reads=()=>state.requests.filter(request=>request.method==='GET'&&(request.path.startsWith('/v1/conversations')||request.path.includes('inbox-'))),presence=()=>state.requests.filter(request=>request.path.endsWith('/presence'));const readCount=reads().length,presenceCount=presence().length,streamCount=(await feedSnapshot(page)).length;
  item.text='Fresh note after network gap';await page.clock.fastForward(61_000);expect(reads()).toHaveLength(readCount);expect(presence()).toHaveLength(presenceCount);expect(await feedSnapshot(page)).toHaveLength(streamCount);
  await expect(notePanel(page).getByLabel('Текст внутренней заметки',{exact:true})).toHaveValue('Private draft survives offline');await expect(page.getByLabel('Ответ оператора',{exact:true})).toHaveValue('Customer draft survives offline');
  await online(page,true);await online(page,true);await online(page,true);await expect.poll(async()=>(await feedSnapshot(page)).length).toBe(streamCount+1);expect((await feedSnapshot(page)).at(-1)?.hasCursor).toBe(true);await expect(page.getByRole('status',{name:'Обновление inbox',exact:true})).toContainText('Подключение обновлений');
  await page.clock.fastForward(5100);expect(reads()).toHaveLength(readCount);expect(presence()).toHaveLength(presenceCount);expect(await feedSnapshot(page)).toHaveLength(streamCount+1);
  await ready(page);await expect(notePanel(page)).toContainText('Fresh note after network gap');await expect(notePanel(page).getByLabel('Текст внутренней заметки',{exact:true})).toHaveValue('Private draft survives offline');await expect(page.getByLabel('Ответ оператора',{exact:true})).toHaveValue('Customer draft survives offline');
  await online(page,true);expect(await feedSnapshot(page)).toHaveLength(streamCount+1);expect(state.requests.filter(request=>request.path.endsWith('/messages')&&request.method==='POST')).toHaveLength(0);
});

test('a stranded stream remains online but the 45s watchdog reconnects with its cursor and a fresh ready bootstrap',async({page})=>{
  await installFeed(page);const {state,seedNote}=await collaborationBackend(page),item=seedNote(note('Before stranded stream'));await page.clock.install({time:new Date(TIME)});await page.clock.pauseAt(new Date(Date.parse(TIME)+1000));await page.goto(location);await ready(page);await page.locator('.inbox-conversation').first().click();await openNotes(page);
  await notePanel(page).getByLabel('Текст внутренней заметки',{exact:true}).fill('Draft survives stranded stream');await page.clock.runFor(500);await raw(page,': keepalive\n\n');const streams=(await feedSnapshot(page)).length;
  expect(await page.evaluate(()=>navigator.onLine)).toBe(true);await page.clock.fastForward(44_000);await expect(page.getByRole('status',{name:'Обновление inbox',exact:true})).toContainText('Обновления подключены');expect(await feedSnapshot(page)).toHaveLength(streams);
  await page.clock.fastForward(1100);await expect(page.getByRole('status',{name:'Обновление inbox',exact:true})).toContainText('резервное обновление');expect((await feedSnapshot(page)).at(-1)?.aborted).toBe(true);
  await page.clock.runFor(1300);await expect.poll(async()=>(await feedSnapshot(page)).length).toBe(streams+1);expect((await feedSnapshot(page)).at(-1)?.hasCursor).toBe(true);await expect(notePanel(page).getByRole('button',{name:'Обновить заметки',exact:true})).toBeEnabled();
  item.text='Fresh note after stranded stream';const reads=()=>state.requests.filter(request=>request.path===`/v1/conversations/${THREAD}/notes`&&request.method==='GET').length,baseline=reads();await ready(page);await expect.poll(reads).toBeGreaterThan(baseline);await expect(notePanel(page)).toContainText('Fresh note after stranded stream');await expect(notePanel(page).getByLabel('Текст внутренней заметки',{exact:true})).toHaveValue('Draft survives stranded stream');expect(await page.evaluate(()=>navigator.onLine)).toBe(true);
});

test('initial authorized reads wait for ready and a burst during a held read gets one fresh follow-up',async({page})=>{
  await installFeed(page);const {state}=await collaborationBackend(page);await page.goto(location);
  await expect(page.getByRole('heading',{name:'Диалоги команды',exact:true})).toBeVisible();await expect.poll(async()=>(await feedSnapshot(page)).filter(item=>!item.aborted).length).toBe(1);
  expect(state.requests.filter(item=>item.path==='/v1/conversations')).toHaveLength(0);state.hold='/v1/conversations';await ready(page);await expect.poll(()=>state.held.length).toBe(1);
  for(let i=0;i<12;i++)await emit(page,['list']);await expect.poll(()=>state.requests.filter(item=>item.path==='/v1/conversations').length).toBe(1);
  state.hold='';await state.held[0].fulfill({json:{items:[state.thread],next_cursor:null}});await expect.poll(()=>state.requests.filter(item=>item.path==='/v1/conversations').length).toBe(2);
  expect(state.requests.filter(item=>item.path==='/v1/conversations').every(item=>item.headers['x-mp-background']==='1')).toBe(true);
  const snapshot=await feedSnapshot(page);expect(snapshot.filter(item=>!item.aborted).every(item=>item.background==='1'&&item.bootstrap==='1'&&item.workspace===WORKSPACE)).toBe(true);
});

test('healthy stream replaces 5s private polling and TTL refresh removes expired note/history/search text without losing drafts',async({page})=>{
  await installFeed(page,true);const {state,seedNote}=await collaborationBackend(page), current=seedNote(note('PRIVATE retained body'));
  await page.clock.install({time:new Date(TIME)});await page.clock.pauseAt(new Date(Date.parse(TIME)+1000));await openInbox(page);await openNotes(page);
  await notePanel(page).getByRole('button',{name:'История заметки',exact:true}).click();const history=page.getByRole('region',{name:'История внутренней заметки',exact:true});await expect(history).toContainText('PRIVATE retained body');
  await notePanel(page).getByLabel('Текст внутренней заметки',{exact:true}).fill('Unsaved note survives');await page.getByLabel('Ответ оператора',{exact:true}).fill('Unsaved reply survives');
  await page.getByRole('button',{name:'Совместная работа',exact:true}).click();await page.getByLabel('Поисковый запрос',{exact:true}).fill('retained');await page.getByRole('button',{name:'Найти',exact:true}).click();await expect(page.getByRole('region',{name:'Поиск в аккаунте',exact:true})).toContainText('PRIVATE retained body');
  // Mount/reopen and the submitted search can still have coalesced activation
  // reads queued on the paused clock. Finish those before measuring polling.
  await page.clock.runFor(500);await expect(notePanel(page).getByRole('button',{name:'Обновить заметки',exact:true})).toBeEnabled();await expect(page.getByRole('button',{name:'Найти',exact:true})).toBeEnabled();
  const reads=()=>state.requests.filter(item=>item.method==='GET'&&['/v1/conversations',`/v1/conversations/${THREAD}/notes`,'/v1/inbox-search'].includes(item.path));const baseline=reads().length;
  await page.clock.fastForward(5100);expect(reads()).toHaveLength(baseline);
  await page.clock.fastForward(5100);expect(reads()).toHaveLength(baseline);
  current.text=null;current.content_expired=true;current.allowed_actions=[];for(const revision of state.histories.get(current.id)!){revision.text=null;revision.content_expired=true;}state.searchOverride={items:[],has_more:false,next_cursor:null};
  await page.clock.fastForward(20_000);await expect(notePanel(page)).not.toContainText('PRIVATE retained body');await expect(page.getByRole('region',{name:'Поиск в аккаунте',exact:true})).not.toContainText('PRIVATE retained body');
  await expect(history).not.toContainText('PRIVATE retained body');
  await expect(notePanel(page).getByLabel('Текст внутренней заметки',{exact:true})).toHaveValue('Unsaved note survives');await expect(page.getByLabel('Ответ оператора',{exact:true})).toHaveValue('Unsaved reply survives');
  expect(reads().slice(baseline).every(item=>item.headers['x-mp-background']==='1')).toBe(true);expect(state.requests.filter(item=>item.path.endsWith('/messages')&&item.method==='POST')).toHaveLength(0);
});

test('complete fragmented frames refresh only scoped resources and malformed private payload fields are never rendered',async({page})=>{
  await installFeed(page);const {state}=await collaborationBackend(page);await page.goto(location);
  await expect.poll(async()=>(await feedSnapshot(page)).some(item=>!item.aborted&&!item.closed)).toBe(true);
  const frame=`id: opaque-fragmented\r\nevent: ready\r\ndata: ${JSON.stringify({schema_version:'inbox-stream-v1',account_id:ACCOUNT,synthetic:true,connection_token:'synthetic-lease-ёж'})}\r\n\r\n`;
  await page.evaluate(frame=>{const bytes=new TextEncoder().encode(frame);const chunks=Array.from(bytes,byte=>[byte]);(window as unknown as {syntheticFeed:{chunks:(items:number[][])=>void}}).syntheticFeed.chunks(chunks);},frame);
  await expect(page.locator('.inbox-conversation')).toHaveCount(1);const count=state.requests.filter(item=>item.path==='/v1/conversations').length;
  await raw(page,`id: must-not-advance\nevent: inbox.refresh\ndata: ${JSON.stringify({schema_version:'inbox-refresh-v1',account_id:ACCOUNT,synthetic:true,reload:['list'],text:'FORBIDDEN FRAME BODY'})}\n\n`);
  await expect(page.getByRole('status',{name:'Обновление inbox',exact:true})).toContainText('резервное обновление');await expect(page.locator('body')).not.toContainText('FORBIDDEN FRAME BODY');expect(state.requests.filter(item=>item.path==='/v1/conversations').length).toBeGreaterThanOrEqual(count);
});

test('current auth_lost immediately clears private content, customer drafts and frozen note commands',async({page})=>{
  await installFeed(page,true);const {state,seedNote}=await collaborationBackend(page);seedNote(note('PRIVATE revoke marker'));await openInbox(page);await openNotes(page);await page.getByLabel('Ответ оператора',{exact:true}).fill('Reply revoke marker');
  state.lost.add(`/v1/conversations/${THREAD}/notes`);await notePanel(page).getByLabel('Текст внутренней заметки',{exact:true}).fill('Frozen revoke marker');await notePanel(page).getByRole('button',{name:'Добавить заметку',exact:true}).click();await expect(notePanel(page).getByRole('button',{name:'Повторить действие заметки',exact:true})).toBeVisible();
  await emit(page,['notes','mentions']);await expect(notePanel(page).locator('.inbox-note-list')).toContainText('Frozen revoke marker');await expect(notePanel(page).getByRole('button',{name:'Повторить действие заметки',exact:true})).toBeVisible();await expect(notePanel(page).getByLabel('Текст внутренней заметки',{exact:true})).toHaveValue('Frozen revoke marker');
  await control(page,'auth_lost');await expect(page.locator('body')).not.toContainText('PRIVATE revoke marker');await expect(page.getByLabel('Ответ оператора',{exact:true})).toHaveCount(0);await expect(page.getByRole('region',{name:'Внутренние заметки',exact:true})).toHaveCount(0);await expect(page.getByRole('status',{name:'Обновление inbox',exact:true})).toContainText('Доступ изменился');
  expect(state.requests.filter(item=>item.path===`/v1/conversations/${THREAD}/notes`&&item.method==='POST')).toHaveLength(1);
});

test('resync_required discards the cursor and waits for a fresh ready before a new bootstrap',async({page})=>{
  await installFeed(page);const {state}=await collaborationBackend(page);await page.goto(location);await ready(page);await expect(page.locator('.inbox-conversation')).toHaveCount(1);
  await page.clock.install();await page.clock.pauseAt(new Date(Date.now()+1000));const baseline=state.requests.filter(item=>item.path==='/v1/conversations').length;await control(page,'resync_required');await page.clock.fastForward(1100);
  await expect.poll(async()=>(await feedSnapshot(page)).filter(item=>!item.aborted&&!item.closed).length).toBe(1);expect((await feedSnapshot(page)).at(-1)?.hasCursor).toBe(false);expect(state.requests.filter(item=>item.path==='/v1/conversations')).toHaveLength(baseline);
  await ready(page);await expect.poll(()=>state.requests.filter(item=>item.path==='/v1/conversations').length).toBe(baseline+1);
});

test('account switches abort the old feed, discard its cursor and prevent old private content from returning',async({page})=>{
  await installFeed(page,true);const {seedNote}=await collaborationBackend(page);seedNote(note('OLD scope secret'));await openInbox(page);await openNotes(page);await notePanel(page).getByLabel('Текст внутренней заметки',{exact:true}).fill('Old draft');
  await page.getByLabel('Аккаунт inbox',{exact:true}).selectOption(SECOND);await page.locator('.inbox-conversation').first().click();await expect(page.getByRole('region',{name:'Переписка диалога',exact:true})).toContainText('Second account customer');
  const snapshots=await feedSnapshot(page);expect(snapshots.filter(item=>item.account===ACCOUNT).every(item=>item.aborted)).toBe(true);expect(snapshots.filter(item=>item.account===SECOND&&!item.aborted).every(item=>!item.hasCursor)).toBe(true);await expect(page.locator('body')).not.toContainText('OLD scope secret');await expect(page.getByLabel('Ответ оператора',{exact:true})).toHaveValue('');expect(await page.evaluate(()=>[localStorage.length,sessionStorage.length])).toEqual([0,0]);
});

test('temporary stream failure uses background fallback reads and hidden pages suspend the feed and reads',async({page})=>{
  await page.addInitScript(()=>{let visible=true;Object.defineProperty(document,'visibilityState',{get:()=>visible?'visible':'hidden'});(window as unknown as {setFeedVisibility:(value:boolean)=>void}).setFeedVisibility=value=>{visible=value;document.dispatchEvent(new Event('visibilitychange'));};});
  await installFeed(page,true);const {state}=await collaborationBackend(page);await page.clock.install({time:new Date(TIME)});await page.clock.pauseAt(new Date(Date.parse(TIME)+1000));await openInbox(page);
  await control(page,'stream_unavailable');await page.clock.fastForward(5100);const background=state.requests.filter(item=>item.path==='/v1/conversations');expect(background.length).toBeGreaterThan(1);expect(background.every(item=>item.headers['x-mp-background']==='1')).toBe(true);
  await page.evaluate(()=>(window as unknown as {setFeedVisibility:(value:boolean)=>void}).setFeedVisibility(false));const baseline=state.requests.filter(item=>item.method==='GET').length;await page.clock.fastForward(31_000);expect(state.requests.filter(item=>item.method==='GET')).toHaveLength(baseline);await expect(page.getByRole('status',{name:'Обновление inbox',exact:true})).toContainText('приостановлены');
});

test('protocol parser rejects over-limit CRLF frames, duplicate flags, foreign accounts and truncated cursor frames',async({page})=>{
  await collaborationBackend(page);await page.goto('/');const result=await page.evaluate(async({account,second})=>{
    const modulePath='/src/inboxRealtime.ts';const {SseParser,decodeFeed}=await import(modulePath);const encoder=new TextEncoder(), parse=(value:string)=>[...new SseParser().push(encoder.encode(value))];
    const rejected=(work:()=>unknown)=>{try{work();return false;}catch{return true;}};
    const oversized=':'.padEnd(65_535,'x')+'\r\n';const foreign={schema_version:'inbox-refresh-v1',account_id:second,synthetic:true,reload:['list']};
    return {oversized:rejected(()=>parse(oversized)),duplicate:rejected(()=>decodeFeed({event:'inbox.refresh',id:'opaque',data:JSON.stringify({...foreign,account_id:account,reload:['list','list']})},account)),foreign:rejected(()=>decodeFeed({event:'inbox.refresh',id:'opaque',data:JSON.stringify(foreign)},account)),truncated:parse('id: incomplete\nevent: ready\ndata: {}\n').length,invalidUtf8:rejected(()=>[...new SseParser().push(new Uint8Array([255]))])};
  },{account:ACCOUNT,second:SECOND});expect(result).toEqual({oversized:true,duplicate:true,foreign:true,truncated:0,invalidUtf8:true});
});

test('HTTP 410 clears only the encrypted cursor and reboots behind a new ready barrier',async({page})=>{
  await installFeed(page);const {state}=await collaborationBackend(page);await page.clock.install({time:new Date(TIME)});await page.clock.pauseAt(new Date(Date.parse(TIME)+1000));await page.goto(location);await ready(page);await expect(page.locator('.inbox-conversation')).toHaveCount(1);
  await page.evaluate(()=>{const feed=(window as unknown as {syntheticFeed:{failNext:(status:number)=>void;end:()=>void}}).syntheticFeed;feed.failNext(410);feed.end();});
  // EOF first permits degraded fallback. The strict fresh-ready barrier starts
  // once the reconnect actually receives410, rather than at the earlier EOF.
  await page.clock.runFor(1500);await expect.poll(async()=>(await feedSnapshot(page)).some(item=>item.responseStatus===410&&item.closed&&item.hasCursor)).toBe(true);await expect(page.getByRole('status',{name:'Обновление inbox',exact:true})).toContainText('Подключение обновлений');const baseline=state.requests.filter(item=>item.path==='/v1/conversations').length;await page.clock.fastForward(1100);
  const snapshots=await feedSnapshot(page);expect(snapshots.at(-1)?.responseStatus).toBe(200);expect(snapshots.at(-1)?.hasCursor).toBe(false);expect(state.requests.filter(item=>item.path==='/v1/conversations')).toHaveLength(baseline);await ready(page);await expect.poll(()=>state.requests.filter(item=>item.path==='/v1/conversations').length).toBe(baseline+1);
});

test('a healthy feed cannot keep an idle-expired cookie alive through automatic reads',async({page})=>{
  await installFeed(page,true);const {state,seedNote}=await collaborationBackend(page);seedNote(note('Idle private marker'));await page.clock.install({time:new Date(TIME)});await page.clock.pauseAt(new Date(Date.parse(TIME)+1000));await openInbox(page);await openNotes(page);await page.getByLabel('Ответ оператора',{exact:true}).fill('Idle customer draft');
  state.deny='/v1/conversations';state.denialStatus=401;await page.clock.fastForward(30_100);await expect(page.getByRole('region',{name:'Общий inbox',exact:true})).toHaveCount(0);await expect(page.locator('body')).not.toContainText('Idle private marker');expect(state.requests.filter(item=>item.path==='/v1/conversations').every(item=>item.headers['x-mp-background']==='1')).toBe(true);
});

test('new ready forces a post-barrier read when a pre-ready manual snapshot is still held',async({page})=>{
  await installFeed(page);const {state}=await collaborationBackend(page);await page.clock.install({time:new Date(TIME)});await page.clock.pauseAt(new Date(Date.parse(TIME)+1000));await page.goto(location);await ready(page);await expect(page.locator('.inbox-conversation')).toHaveCount(1);
  const old=structuredClone(state.thread);state.hold='/v1/conversations';await page.getByRole('button',{name:'Обновить inbox',exact:true}).click();await expect.poll(()=>state.held.length).toBe(1);const baseline=state.requests.filter(item=>item.path==='/v1/conversations').length;
  state.thread.last_message.content.text='Mutation across ready barrier';await control(page,'resync_required');await page.clock.fastForward(1100);await ready(page);state.hold='';await state.held[0].fulfill({json:{items:[old],next_cursor:null}});
  await expect.poll(()=>state.requests.filter(item=>item.path==='/v1/conversations').length).toBe(baseline+1);await expect(page.locator('.inbox-conversation')).toContainText('Mutation across ready barrier');
});

test('automatic visible panel and mention acknowledgements keep CSRF while leaving the idle deadline untouched',async({page})=>{
  await installFeed(page,true);const {state,seedNote}=await collaborationBackend(page),item=seedNote(note('Automatic acknowledgement marker'));item.mentions=[{membership_id:MEMBER,user_id:USER}];await page.clock.install({time:new Date(TIME)});await page.clock.pauseAt(new Date(Date.parse(TIME)+1000));await openInbox(page);await page.locator('.inbox-message').first().scrollIntoViewIfNeeded();
  await expect.poll(()=>state.requests.filter(request=>request.path===`/v1/conversations/${THREAD}/seen`&&request.method==='POST').length).toBe(1);await page.getByRole('button',{name:'Совместная работа',exact:true}).click();const queue=page.getByRole('region',{name:'Очередь упоминаний',exact:true});await queue.getByRole('button',{name:'Открыть упоминание',exact:true}).click();await notePanel(page).scrollIntoViewIfNeeded();
  await expect.poll(()=>state.requests.filter(request=>request.path.startsWith('/v1/inbox-mentions/')&&request.path.endsWith('/seen')).length).toBe(1);const automatic=state.requests.filter(request=>request.path.endsWith('/seen')&&request.method==='POST');expect(automatic.every(request=>request.headers['x-mp-background']==='1'&&Boolean(request.headers['x-csrf-token'])&&!request.key)).toBe(true);
  await notePanel(page).getByLabel('Текст внутренней заметки',{exact:true}).fill('Explicit interactive note');await notePanel(page).getByRole('button',{name:'Добавить заметку',exact:true}).click();await expect(notePanel(page).locator('.inbox-note-list')).toContainText('Explicit interactive note');expect(state.requests.find(request=>request.method==='POST'&&request.path===`/v1/conversations/${THREAD}/notes`)?.headers['x-mp-background']).toBeUndefined();
  state.deny='/v1/conversations';state.denialStatus=401;await page.clock.fastForward(30_100);await expect(page.getByRole('region',{name:'Общий inbox',exact:true})).toHaveCount(0);
});

test('Inbox notifications refresh while collapsed and acknowledge a mention only after the note is visible', async ({page}) => {
  await installFeed(page, true);
  const {state, seedNote} = await collaborationBackend(page);
  await openInbox(page, false);
  const toggle = page.getByRole('button', {name:'Уведомления', exact:true});
  await toggle.click();
  const notifications = page.getByRole('region', {name:'Уведомления', exact:true});
  await expect(notifications).toContainText('Новых упоминаний нет.');
  await toggle.click();

  const item = seedNote(note('Уведомление из внутренней заметки'));
  item.mentions = [{membership_id:MEMBER, user_id:USER}];
  await emit(page, ['mentions']);
  await expect(toggle).toContainText('1');
  expect(state.requests.some(request => request.path === '/v1/inbox-mentions'
    && request.headers['x-mp-background'] === '1')).toBe(true);
  await toggle.click();
  await expect(notifications).toContainText('Уведомление из внутренней заметки');
  expect(state.seenMentions.size).toBe(0);
  await notifications.getByRole('button', {name:'Открыть заметку', exact:true}).click();
  await notePanel(page).scrollIntoViewIfNeeded();
  await expect(notePanel(page)).toContainText('Уведомление из внутренней заметки');
  await expect.poll(() => state.seenMentions.size).toBe(1);
  await expect(toggle).toHaveText('Уведомления');
});
