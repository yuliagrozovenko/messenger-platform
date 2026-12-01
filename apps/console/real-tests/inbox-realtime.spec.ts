import { test,expect,type BrowserContext,type Page } from '@playwright/test';
import { randomUUID } from 'node:crypto';
import { isAbsolute,relative,resolve } from 'node:path';
import { readFile,stat,writeFile } from 'node:fs/promises';
import { register } from './localIdentity';
import { api,ORIGIN,repository,type Actor,createAccount,inviteOperator,seedIncoming,openThread,openNotes,notes,tools,requestKey } from './inboxCollaborationFixture';

const updates=(page:Page)=>page.getByRole('status',{name:'Обновление inbox',exact:true});
async function restartOwnedApi2() {
  const directory=process.env.MP_REALTIME_BARRIER_DIR,allowed=resolve(repository,'work/realtime-browser-barriers');
  if(!directory||!isAbsolute(directory))throw new Error('Realtime browser requires a root-owned barrier directory');
  const suffix=relative(allowed,resolve(directory));if(!/^[0-9a-f-]{36}$/i.test(suffix)||!(await stat(directory)).isDirectory())throw new Error('Realtime browser barrier directory is outside the owned scope');
  const nonce=randomUUID();await writeFile(resolve(directory,'request.json'),JSON.stringify({nonce,action:'restart_api2'}),{encoding:'utf8',flag:'wx'});
  const deadline=Date.now()+60_000;
  while(Date.now()<deadline){try{const source=await readFile(resolve(directory,'done.json'),'utf8');if(source.length>1024)throw new Error('Unexpected controller receipt');const value=JSON.parse(source);if(value.nonce===nonce&&value.ok===true)return;}catch{/* Root may not have completed the exact owned receipt yet. */}await new Promise(done=>setTimeout(done,200));}
  throw new Error('Owned API2 restart did not complete within the bounded barrier');
}

test('two API processes deliver durable scoped updates, advisory typing and cold cursor replay to two real operators',async({browser})=>{
  test.setTimeout(300_000);const run=randomUUID(),contexts:BrowserContext[]=[],actors:Actor[]=[];let owner:Actor|null=null;
  try{
    for(let i=0;i<3;i++)contexts.push(await browser.newContext({baseURL:ORIGIN,viewport:{width:1440,height:1000},locale:'ru-RU'}));
    owner=await register(contexts[0],`realtime-owner-${run}@example.com`,true);actors.push(owner);const first=await register(contexts[1],`realtime-first-${run}@example.com`),second=await register(contexts[2],`realtime-second-${run}@example.com`);actors.push(first,second);
    const workspace=(await api(owner,'/v1/workspaces','POST',{name:`Synthetic Realtime ${run.slice(0,8)}`,region:'local'},undefined,201)).id as string,otherWorkspace=(await api(owner,'/v1/workspaces','POST',{name:`Synthetic Realtime Other ${run.slice(0,8)}`,region:'local'},undefined,201)).id as string;
    const account=await createAccount(owner,workspace,'Realtime shared'),secondAccount=await createAccount(owner,workspace,'Realtime foreign account'),otherAccount=await createAccount(owner,otherWorkspace,'Realtime foreign tenant');
    await inviteOperator(owner,first,workspace,[account,secondAccount]);await inviteOperator(owner,second,workspace,[account]);const memberships=(await api(owner,'/v1/memberships','GET',undefined,workspace)).items as {id:string;user_id:string}[];
    const firstMember=memberships.find(item=>item.user_id===first.userId)!.id,secondMember=memberships.find(item=>item.user_id===second.userId)!.id;
    for(const [tenant,id] of [[workspace,account],[workspace,secondAccount],[otherWorkspace,otherAccount]])seedIncoming(tenant,id,randomUUID());
    const thread=(await api(first,`/v1/conversations?account_id=${account}&queue=all`,'GET',undefined,workspace)).items[0],foreign=(await api(owner,`/v1/conversations?account_id=${otherAccount}&queue=all`,'GET',undefined,otherWorkspace)).items[0];
    const page1=await contexts[1].newPage(),page2=await contexts[2].newPage();const streams:{page:number;hasCursor:boolean;background:boolean;bootstrap:boolean}[]=[];
    for(const [index,page] of [page1,page2].entries())page.on('request',request=>{const url=new URL(request.url());if(url.pathname.endsWith('/inbox-stream'))streams.push({page:index,hasCursor:url.searchParams.has('cursor'),background:request.headers()['x-mp-background']==='1',bootstrap:request.headers()['x-mp-bootstrap']==='1'});});
    await openThread(page1,workspace,account,thread.id);await openThread(page2,workspace,account,thread.id);await expect(updates(page1)).toContainText('Обновления подключены');await expect(updates(page2)).toContainText('Обновления подключены');expect(streams.every(item=>item.background&&item.bootstrap)).toBe(true);
    await openNotes(page1);await openNotes(page2);await tools(page2,'Поиск и упоминания');
    const marker=`Synthetic realtime private ${run}`,created=await api(first,`/v1/conversations/${thread.id}/notes`,'POST',{text:marker,mention_membership_ids:[secondMember]},workspace,201,requestKey());
    // Writer REST goes through API1; stream goes through the root-configured
    // exact Vite proxy to API2. No stream response is mocked or buffered.
    await expect(notes(page2)).toContainText(marker,{timeout:15_000});await expect(page2.getByRole('region',{name:'Очередь упоминаний',exact:true})).toContainText(marker,{timeout:15_000});
    const messagesBefore=(await api(first,`/v1/conversations/${thread.id}/messages`,'GET',undefined,workspace)).items;expect(messagesBefore).toHaveLength(1);
    const attempts=await Promise.all([first,second].map(actor=>actor.context.request.post(`/v1/conversations/${thread.id}/claim`,{data:{expected_control_version:thread.control_version},headers:{Origin:ORIGIN,'X-CSRF-Token':actor.csrf,'X-Workspace-ID':workspace,...requestKey()}})));expect(attempts.map(response=>response.status()).sort()).toEqual([200,409]);
    const firstWon=attempts[0].status()===200,winner=firstWon?first:second,winnerPage=firstWon?page1:page2,observer=firstWon?second:first,observerPage=firstWon?page2:page1;
    await expect(winnerPage.getByRole('button',{name:'Отправить ответ',exact:true})).toBeDisabled();await expect(observerPage.getByRole('textbox',{name:'Ответ оператора',exact:true})).toBeDisabled({timeout:15_000});
    await winnerPage.bringToFront();const typingBox=notes(winnerPage).getByRole('textbox',{name:'Текст внутренней заметки',exact:true});await typingBox.fill('Unsubmitted advisory note');
    // Continue actual UI input while waiting through two independent 5s
    // heartbeats; a single completed fill can expire before the other feed poll.
    let continueTyping=true;const typingInput=(async()=>{for(let i=0;i<8&&continueTyping;i++){await new Promise(done=>setTimeout(done,2000));if(continueTyping)await typingBox.press('Space');}})();
    try{await expect.poll(async()=>{const value=await api(observer,`/v1/conversations/${thread.id}/presence`,'GET',undefined,workspace,200,{'X-MP-Bootstrap':'1','X-MP-Background':'1'});return value.items.some((item:{membership_id:string;typing:string})=>item.membership_id===(winner===first?firstMember:secondMember)&&item.typing==='note');},{timeout:15_000}).toBe(true);await expect(observerPage.getByRole('region',{name:'Присутствие коллег',exact:true})).toContainText('пишет внутреннюю заметку',{timeout:15_000});}
    finally{continueTyping=false;await typingInput;}
    expect((await api(first,`/v1/conversations/${thread.id}/messages`,'GET',undefined,workspace)).items).toEqual(messagesBefore);
    await notes(page2).getByRole('textbox',{name:'Текст внутренней заметки',exact:true}).fill('Draft survives network and process restart');const streamBaseline=streams.filter(item=>item.page===1).length;
    await contexts[2].setOffline(true);expect(await page2.evaluate(()=>navigator.onLine)).toBe(false);await expect(updates(page2)).not.toContainText('Обновления подключены');const disconnected=`Synthetic gap note ${run}`;await api(first,`/v1/conversations/${thread.id}/notes`,'POST',{text:disconnected,mention_membership_ids:[]},workspace,201,requestKey());await contexts[2].setOffline(false);expect(await page2.evaluate(()=>navigator.onLine)).toBe(true);
    await expect(updates(page2)).toContainText('Обновления подключены',{timeout:35_000});await expect(notes(page2)).toContainText(disconnected,{timeout:15_000});expect(streams.filter(item=>item.page===1).slice(streamBaseline).some(item=>item.hasCursor)).toBe(true);await expect(notes(page2).getByRole('textbox',{name:'Текст внутренней заметки',exact:true})).toHaveValue('Draft survives network and process restart');
    const coldBaseline=streams.filter(item=>item.page===1).length;
    // Arm before the process kill: its old connected indicator can otherwise
    // satisfy an assertion while a half-open proxy stream awaits the45s watchdog.
    // A disconnected transition followed by a new request and connected proves
    // that the replacement stream parsed ready. The note deadline below stays15s.
    const coldReady=(async()=>{const deadline=Date.now()+65_000,remaining=()=>Math.max(1,deadline-Date.now());await expect(updates(page2)).not.toContainText('Обновления подключены',{timeout:remaining()});await expect.poll(()=>streams.filter(item=>item.page===1).slice(coldBaseline).some(item=>item.hasCursor),{timeout:remaining()}).toBe(true);await expect(updates(page2)).toContainText('Обновления подключены',{timeout:remaining()});})();
    await Promise.all([coldReady,restartOwnedApi2()]);
    const afterCold=`Synthetic after cold restart ${run}`;await api(first,`/v1/conversations/${thread.id}/notes`,'POST',{text:afterCold,mention_membership_ids:[]},workspace,201,requestKey());await expect(notes(page2)).toContainText(afterCold,{timeout:15_000});expect(streams.filter(item=>item.page===1).slice(coldBaseline).some(item=>item.hasCursor)).toBe(true);await expect(notes(page2).getByRole('textbox',{name:'Текст внутренней заметки',exact:true})).toHaveValue('Draft survives network and process restart');
    const foreignNote=await api(owner,`/v1/conversations/${foreign.id}/notes`,'POST',{text:`FOREIGN realtime ${run}`,mention_membership_ids:[]},otherWorkspace,201,requestKey());expect((await second.context.request.get(`/v1/inbox-notes/${foreignNote.id}`,{headers:{'X-Workspace-ID':workspace}})).status()).toBe(404);await expect(page2.locator('body')).not.toContainText(`FOREIGN realtime ${run}`);
    await page2.getByRole('button',{name:'EN',exact:true}).click();await page2.setViewportSize({width:390,height:844});await expect(page2.getByRole('status',{name:'Inbox updates',exact:true})).toContainText('Updates connected');expect(await page2.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);await page2.screenshot({path:resolve(repository,'work/inbox-realtime-real-e2e-narrow.png'),fullPage:true});await page2.setViewportSize({width:1440,height:1000});await page2.screenshot({path:resolve(repository,'work/inbox-realtime-real-e2e.png'),fullPage:true});
    await page2.getByRole('button',{name:'RU',exact:true}).click();await api(owner,`/v1/memberships/${secondMember}`,'PATCH',{role:'operator',all_accounts:false,account_ids:[],revoked:false},workspace);await expect(page2.getByRole('textbox',{name:'Ответ оператора',exact:true})).toHaveCount(0,{timeout:15_000});await expect(notes(page2)).toHaveCount(0);await expect(page2.getByText(marker,{exact:true})).toHaveCount(0);
    expect(await page2.evaluate(()=>[localStorage.length,sessionStorage.length])).toEqual([0,0]);expect((await first.context.request.get(`/v1/inbox-notes/${created.id}`,{headers:{'X-Workspace-ID':workspace}})).status()).toBe(200);
  }finally{for(const actor of actors)await actor.context.request.post('/v1/auth/logout',{headers:{Origin:ORIGIN,'X-CSRF-Token':actor.csrf}}).catch(()=>undefined);for(const context of contexts)await context.close();}
});
