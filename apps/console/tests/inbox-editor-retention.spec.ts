import { test,expect } from '@playwright/test';
import { THREAD,NOTE,REPLY,TIME,collaborationBackend,note,notePanel,openInbox,openNotes } from './inbox-collaboration-fixture';
import { installFeed,emit } from './inbox-realtime-fixture';

for(const mode of ['redacted','expired'] as const)test(`a held refresh clears an open source editor when its authoritative note becomes ${mode}`,async({page})=>{
  await installFeed(page,true);const {state,seedNote}=await collaborationBackend(page),item=seedNote(note(`SOURCE ${mode} editor body`));await openInbox(page);await openNotes(page);
  await notePanel(page).getByLabel('Текст внутренней заметки',{exact:true}).fill('Independent new-note draft');await notePanel(page).getByRole('button',{name:'Редактировать заметку',exact:true}).click();await expect(notePanel(page).getByLabel('Текст редактируемой заметки',{exact:true})).toHaveValue(`SOURCE ${mode} editor body`);
  state.hold=`/v1/inbox-notes/${NOTE}`;await notePanel(page).getByRole('button',{name:'Обновить заметки',exact:true}).click();await expect.poll(()=>state.held.length).toBe(1);
  item.text=null;item.redacted=mode==='redacted';item.content_expired=mode==='expired';item.allowed_actions=[];state.hold='';await state.held[0].fulfill({json:item});
  await expect(notePanel(page).getByLabel('Текст редактируемой заметки',{exact:true})).toHaveCount(0);await expect(notePanel(page).getByLabel('Текст внутренней заметки',{exact:true})).toHaveValue('Independent new-note draft');await expect(notePanel(page)).not.toContainText(`SOURCE ${mode} editor body`);
  expect(state.requests.filter(request=>request.method!=='GET'&&request.path.includes('/inbox-notes/'))).toHaveLength(0);
});

test('redaction hides the source editor while the exact unknown edit command remains private for explicit replay',async({page})=>{
  await installFeed(page,true);const {state,seedNote}=await collaborationBackend(page),item=seedNote(note('SOURCE frozen editor'));await openInbox(page);await openNotes(page);await notePanel(page).getByLabel('Текст внутренней заметки',{exact:true}).fill('Independent draft');await notePanel(page).getByRole('button',{name:'Редактировать заметку',exact:true}).click();await notePanel(page).getByLabel('Текст редактируемой заметки',{exact:true}).fill('Frozen source edit request');
  state.lost.add(`/v1/inbox-notes/${NOTE}`);await notePanel(page).getByRole('button',{name:'Сохранить заметку',exact:true}).click();await expect(notePanel(page).getByRole('button',{name:'Повторить действие заметки',exact:true})).toBeVisible();const original=state.requests.find(request=>request.method==='PATCH'&&request.path===`/v1/inbox-notes/${NOTE}`)!;
  item.text=null;item.redacted=true;item.version+=1;item.mentions=[];item.allowed_actions=[];await emit(page,['notes']);await expect(notePanel(page).getByLabel('Текст редактируемой заметки',{exact:true})).toHaveCount(0);await expect(notePanel(page).getByLabel('Текст внутренней заметки',{exact:true})).toHaveValue('Independent draft');await expect(notePanel(page)).not.toContainText('Frozen source edit request');await expect(notePanel(page).getByRole('button',{name:'Повторить действие заметки',exact:true})).toBeVisible();
  await notePanel(page).getByRole('button',{name:'Повторить действие заметки',exact:true}).click();await expect(notePanel(page).getByRole('button',{name:'Повторить действие заметки',exact:true})).toHaveCount(0);const attempts=state.requests.filter(request=>request.method==='PATCH'&&request.path===`/v1/inbox-notes/${NOTE}`);expect(attempts).toHaveLength(2);expect(attempts[1].key).toBe(original.key);expect(attempts[1].body).toEqual(original.body);expect(item.text).toBeNull();
});

test('a saved reply archived outside the loaded catalog clears its held source editor and retains the independent customer draft',async({page})=>{
  await installFeed(page,true);const {state}=await collaborationBackend(page);await openInbox(page);await page.getByLabel('Ответ оператора',{exact:true}).fill('Independent customer draft');await page.getByRole('button',{name:'Выбрать сохранённый ответ',exact:true}).click();const catalog=page.getByRole('region',{name:'Сохранённые ответы',exact:true});await catalog.getByRole('button',{name:'Редактировать запись',exact:true}).click();await expect(catalog.getByLabel('Текст шаблона',{exact:true})).toHaveValue('Saved plaintext reply');
  state.hold=`/v1/saved-replies/${REPLY}`;await catalog.getByRole('button',{name:'Обновить каталог',exact:true}).click();await expect.poll(()=>state.held.length).toBe(1);state.replies[0].archived_at=TIME;state.replies[0].title=null;state.replies[0].body=null;state.replies[0].allowed_actions=[];state.hold='';await state.held[0].fulfill({json:state.replies[0]});
  await expect(catalog.getByLabel('Текст шаблона',{exact:true})).toHaveCount(0);await expect(catalog).not.toContainText('Saved plaintext reply');await expect(page.getByLabel('Ответ оператора',{exact:true})).toHaveValue('Independent customer draft');
  expect(state.requests.filter(request=>request.method==='POST'&&request.path===`/v1/conversations/${THREAD}/messages`)).toHaveLength(0);
});

test('an authoritative history parent tombstone hides the open editor before its revision read completes',async({page})=>{
  await installFeed(page,true);const {state,seedNote}=await collaborationBackend(page),item=seedNote(note('SOURCE historical editor'));await openInbox(page);await openNotes(page);await notePanel(page).getByRole('button',{name:'Редактировать заметку',exact:true}).click();item.text=null;item.redacted=true;item.allowed_actions=[];for(const revision of state.histories.get(item.id)!){revision.text=null;revision.redacted=true;revision.mentions=[];}
  state.hold=`/v1/inbox-notes/${NOTE}/revisions`;await notePanel(page).getByRole('button',{name:'История заметки',exact:true}).click();await expect.poll(()=>state.held.length).toBe(1);await expect(notePanel(page).getByLabel('Текст редактируемой заметки',{exact:true})).toHaveCount(0);await expect(notePanel(page)).not.toContainText('SOURCE historical editor');
  state.hold='';await state.held[0].fulfill({json:{items:state.histories.get(item.id),next_before_version:null}});await expect(page.getByRole('region',{name:'История внутренней заметки',exact:true})).toContainText('Текст скрыт.');
});
