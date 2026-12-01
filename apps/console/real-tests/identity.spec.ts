import { test, expect } from '@playwright/test';
import { createHmac, randomUUID } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { readdir, readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

// Independent RFC6238 test client; the application verifies codes with PyOTP.
function currentOtp(secret:string) {
  const alphabet='ABCDEFGHIJKLMNOPQRSTUVWXYZ234567';let bits='';
  for(const c of secret.replace(/=+$/,''))bits+=alphabet.indexOf(c).toString(2).padStart(5,'0');
  const key=Buffer.from(Array.from({length:Math.floor(bits.length/8)},(_,i)=>parseInt(bits.slice(i*8,i*8+8),2)));
  const counter=Buffer.alloc(8);counter.writeBigUInt64BE(BigInt(Math.floor(Date.now()/30000)));
  const hash=createHmac('sha1',key).update(counter).digest();const offset=hash[19]&15;
  return ((hash.readUInt32BE(offset)&0x7fffffff)%1000000).toString().padStart(6,'0');
}

test('real local identity, cookie send, recovery replacement and durable Inbox takeover',async({page})=>{
  const id=randomUUID();const email=`browser-${id}@example.com`;
  const password=`Synthetic-test-${randomUUID()}!`;
  await page.goto('/');
  await page.getByRole('button',{name:'Вход и регистрация',exact:true}).click();
  await page.getByRole('button',{name:'Регистрация',exact:true}).click();
  await page.getByLabel('Email',{exact:true}).fill(email);
  await page.getByLabel('Пароль',{exact:true}).fill(password);
  await page.getByRole('button',{name:'Создать пользователя',exact:false}).click();
  await expect(page.getByText('Запрос принят. Проверочное письмо', {exact:false})).toBeVisible();
  const directory=resolve('../../work/mail');
  let token='';
  for(const name of await readdir(directory)){
    const mail=JSON.parse(await readFile(resolve(directory,name),'utf8'));
    if(mail.recipient===email&&mail.purpose==='verify_email')token=mail.token;
  }
  expect(Boolean(token)).toBeTruthy();
  await page.getByLabel('Код из проверочного письма').fill(token);
  await page.getByRole('button',{name:'Подтвердить email',exact:false}).click();
  await page.getByLabel('Пароль',{exact:true}).fill(password);
  await page.getByRole('button',{name:'Войти',exact:false}).click();
  const enrolled=page.waitForResponse(r=>r.url().endsWith('/v1/auth/mfa/enroll'));
  await page.getByRole('button',{name:'Настроить MFA',exact:true}).click();
  const provision=(await (await enrolled).json()).provisioning_uri as string;
  const secret=new URL(provision).searchParams.get('secret')!;
  await page.getByLabel('Код аутентификатора').fill(currentOtp(secret));
  await page.getByRole('button',{name:'Подтвердить MFA',exact:true}).click();
  await expect(page.getByText('MFA включена. Сессия обновлена.',{exact:true})).toBeVisible();
  const recoveryField=page.getByRole('textbox',{name:'Резервные коды: сохраните сейчас',exact:true});
  await expect(recoveryField).toBeVisible();
  const recoveryCodes=(await recoveryField.inputValue()).split('\n');
  await page.getByRole('button',{name:'Скрыть резервные коды',exact:true}).click();
  await expect(recoveryField).toHaveCount(0);
  // Hide before assertions so a failure snapshot cannot contain issued codes.
  expect(recoveryCodes.length).toBe(10);
  expect(recoveryCodes.every(code=>/^mrc1-(?:[a-f0-9]{8}-){3}[a-f0-9]{8}$/i.test(code))).toBeTruthy();
  await page.getByLabel('Новое пространство',{exact:true}).fill(`Browser ${id.slice(0,8)}`);
  await page.getByRole('button',{name:'Создать в локальном регионе',exact:true}).click();
  await page.getByLabel('Новый симулятор',{exact:true}).fill('Browser synthetic account');
  await page.getByRole('button',{name:'Добавить симулятор',exact:true}).click();
  await page.getByRole('button',{name:'Открыть кабинет',exact:false}).click();
  await expect(page.getByRole('combobox',{name:'Аккаунт',exact:true})).not.toHaveValue('');
  const selectedAccount=await page.getByRole('combobox',{name:'Аккаунт',exact:true}).inputValue();
  const workspaceFromUrl=new URL(page.url()).searchParams.get('workspace');
  expect(workspaceFromUrl).toBeTruthy();
  expect(new URL(page.url()).searchParams.get('account')).toBe(selectedAccount);
  const originalCookie=(await page.context().cookies()).find(cookie=>cookie.name==='mp_dev_session')!;
  expect(originalCookie.httpOnly).toBeTruthy();
  const recovered=page.waitForResponse(response=>response.url().endsWith('/v1/auth/session')&&response.status()===200);
  await page.reload();
  const recoveredResponse=await recovered;
  expect(recoveredResponse.headers()['cache-control']).toBe('no-store');
  const restored=await recoveredResponse.json();
  expect(restored.email).toBe(email);expect(restored.mfa_enrolled).toBeTruthy();expect(restored.mfa_verified).toBeTruthy();
  expect(restored.mfa_enrollment_expires_at).toBeNull();
  expect(restored.provisioning_uri).toBeUndefined();
  await expect(page.getByRole('combobox',{name:'Аккаунт',exact:true})).toHaveValue(selectedAccount);
  expect(new URL(page.url()).searchParams.get('workspace')).toBe(workspaceFromUrl);
  expect((await page.context().cookies()).find(cookie=>cookie.name==='mp_dev_session')!.value===originalCookie.value).toBeTruthy();
  expect(await page.evaluate(()=>[localStorage.length,sessionStorage.length])).toEqual([0,0]);
  await page.getByLabel('Текст сообщения').fill(`Synthetic browser flow ${id.slice(0,8)}`);
  const submitted=page.waitForRequest(request=>request.url().endsWith('/v1/messages')&&request.method()==='POST');
  await page.getByRole('button',{name:'Отправить в симулятор',exact:false}).click();
  const submittedRequest=await submitted;
  expect(submittedRequest.headers()['x-csrf-token']===restored.csrf_token).toBeTruthy();
  expect(submittedRequest.headers()['x-workspace-id']).toBe(workspaceFromUrl);
  expect(submittedRequest.headers().authorization).toBeUndefined();
  await expect(page.locator('table').getByText('provider_accepted',{exact:true})).toBeVisible({timeout:15000});
  await expect(page.getByRole('alert')).toHaveCount(0);
  await page.screenshot({path:'../../work/identity-real-e2e.png',fullPage:true});
  const loggedOut=page.waitForResponse(r=>r.url().endsWith('/v1/auth/logout'));
  await page.getByRole('button',{name:'Выйти',exact:true}).click();
  expect((await loggedOut).status()).toBe(204);
  const me=await page.request.get('/v1/auth/me');
  expect(me.status()).toBe(401);

  // Use the actual one-time code through the UI, then replace the lost factor.
  // Secrets remain test-local; traces/screenshots are disabled in this config.
  await page.getByRole('button',{name:'Вход и регистрация',exact:true}).click();
  await page.getByLabel('Email',{exact:true}).fill(email);
  await page.getByLabel('Пароль',{exact:true}).fill(password);
  await page.getByRole('combobox',{name:'Способ подтверждения MFA',exact:true}).selectOption('recovery');
  await page.getByLabel('Одноразовый резервный код',{exact:true}).fill(recoveryCodes[0]);
  const recoveryLogin=page.waitForResponse(response=>response.url().endsWith('/v1/auth/login'));
  await page.getByRole('button',{name:'Войти →',exact:true}).click();
  const recoveryResponse=await recoveryLogin;
  expect(recoveryResponse.status()).toBe(200);
  expect((await recoveryResponse.json()).authentication_method).toBe('recovery_code');
  await expect(page.getByRole('region',{name:'Восстановление MFA',exact:true})).toContainText('Осталось резервных кодов: 9');
  await page.getByRole('button',{name:'Заменить аутентификатор',exact:true}).click();
  await page.getByLabel('Текущий пароль для изменения MFA',{exact:true}).fill(password);
  await expect(page.getByRole('combobox',{name:'Подтверждение изменения MFA',exact:true})).toHaveValue('recovery_session');
  const replacementStart=page.waitForResponse(response=>response.url().endsWith('/v1/auth/mfa/replacement/start'));
  await page.getByRole('button',{name:'Получить QR нового аутентификатора',exact:true}).click();
  const started=await replacementStart;
  expect(started.status()).toBe(200);
  const replacementSecret=new URL((await started.json()).provisioning_uri).searchParams.get('secret')!;
  expect(replacementSecret!==secret).toBeTruthy();
  await page.getByLabel('Код нового аутентификатора',{exact:true}).fill(currentOtp(replacementSecret));
  const replaced=page.waitForResponse(response=>response.url().endsWith('/v1/auth/mfa/replacement/confirm'));
  await page.getByRole('button',{name:'Подтвердить новый аутентификатор',exact:true}).click();
  expect((await replaced).status()).toBe(200);
  await expect(recoveryField).toBeVisible();
  const replacementCodes=(await recoveryField.inputValue()).split('\n');
  await page.getByRole('button',{name:'Скрыть резервные коды',exact:true}).click();
  await expect(recoveryField).toHaveCount(0);
  expect(replacementCodes.length===10&&replacementCodes.every(code=>!recoveryCodes.includes(code))).toBeTruthy();

  const afterReplacement=await page.request.get('/v1/auth/session',{headers:{'X-MP-Bootstrap':'1','Origin':'http://127.0.0.1:5173'}});
  expect(afterReplacement.status()).toBe(200);
  const replacementSession=await afterReplacement.json();
  expect(replacementSession.authentication_method).toBe('totp');
  expect(replacementSession.recovery_codes_remaining).toBe(10);
  expect(replacementSession.mfa_replacement).toBeNull();
  await page.getByRole('combobox',{name:'Выбрать пространство',exact:true}).selectOption(workspaceFromUrl!);
  await page.getByRole('button',{name:'Открыть кабинет',exact:false}).click();
  const text=`Synthetic after MFA replacement ${id.slice(0,8)}`;
  await page.getByLabel('Текст сообщения').fill(text);
  const afterSend=page.waitForRequest(request=>request.url().endsWith('/v1/messages')&&request.method()==='POST');
  await page.getByRole('button',{name:'Отправить в симулятор',exact:false}).click();
  expect((await afterSend).headers()['x-csrf-token']===replacementSession.csrf_token).toBeTruthy();
  await expect(page.getByRole('row').filter({hasText:text}).getByText('provider_accepted',{exact:true})).toBeVisible({timeout:15000});
  await expect(page.getByRole('alert')).toHaveCount(0);
  await page.screenshot({path:'../../work/identity-real-e2e.png',fullPage:true});
  const inboxEvent=randomUUID();
  const repository=fileURLToPath(new URL('../../../',import.meta.url));
  // The helper uses only this new development database and synthetic ingress.
  // All inputs are public fixture UUIDs; no key is moved through the browser.
  execFileSync(resolve(repository,'.venv/Scripts/python.exe'),[
    resolve(repository,'scripts/seed_inbox_event.py'),'--tenant',workspaceFromUrl!,
    '--account',selectedAccount,'--event-id',inboxEvent,
  ],{cwd:repository,stdio:'pipe'});
  await page.getByRole('button',{name:'Общий inbox',exact:true}).click();
  await expect(page.getByRole('heading',{name:'Диалоги команды',exact:true})).toBeVisible();
  const incomingText=`Synthetic inbox incoming ${inboxEvent}`;
  const conversation=page.locator('.inbox-conversation').filter({hasText:incomingText});
  await expect(conversation).toBeVisible();
  const loadedThread=page.waitForResponse(response=>/\/v1\/conversations\/[^/?]+$/.test(new URL(response.url()).pathname));
  await conversation.click();
  const conversationData=await (await loadedThread).json();
  expect(conversationData.destination).toEqual({kind:'chat',id:`synthetic-inbox-${inboxEvent}`});
  const threadId=conversationData.id as string;
  const inboxThread=page.getByRole('region',{name:'Переписка диалога',exact:true});
  await expect(inboxThread).toContainText(incomingText);
  await expect(inboxThread).toContainText('synthetic');
  await page.getByRole('button',{name:'Взять диалог',exact:true}).click();
  await expect(page.getByRole('button',{name:'Перейти к ручному ответу',exact:true})).toBeVisible();
  await page.getByRole('button',{name:'Перейти к ручному ответу',exact:true}).click();
  await expect(inboxThread).toContainText('Автоматика приостановлена только в этом диалоге');
  const operatorReply=`Synthetic Inbox operator reply ${inboxEvent}`;
  await page.getByRole('textbox',{name:'Ответ оператора',exact:true}).fill(operatorReply);
  const queuedReply=page.waitForRequest(request=>new URL(request.url()).pathname===`/v1/conversations/${threadId}/messages`&&request.method()==='POST');
  await page.getByRole('button',{name:'Отправить ответ',exact:true}).click();
  const replyRequest=await queuedReply;
  expect(replyRequest.postDataJSON()).toEqual({text:operatorReply,expected_control_version:3});
  expect(replyRequest.headers()['x-csrf-token']===replacementSession.csrf_token).toBeTruthy();
  expect(replyRequest.headers()['idempotency-key']).toBeTruthy();
  const replyMessage=page.locator('.inbox-message').filter({hasText:operatorReply});
  await expect(replyMessage.getByText('provider_accepted',{exact:true})).toBeVisible({timeout:15000});
  await expect(replyMessage).toContainText('Исходящее · operator');
  await expect(replyMessage).not.toContainText('delivered');
  await expect(page.getByRole('alert')).toHaveCount(0);
  await page.reload();
  await expect(page.getByRole('heading',{name:'Диалоги команды',exact:true})).toBeVisible();
  expect(new URL(page.url()).searchParams.get('view')).toBe('inbox');
  await page.getByRole('combobox',{name:'Очередь',exact:true}).selectOption('mine');
  await page.locator('.inbox-conversation').filter({hasText:operatorReply}).click();
  await expect(inboxThread).toContainText(threadId);
  await expect(inboxThread).toContainText('Версия 3');
  await expect(inboxThread).toContainText('Автоматика приостановлена только в этом диалоге');
  await expect(page.locator('.inbox-message').filter({hasText:operatorReply}).getByText('provider_accepted',{exact:true})).toBeVisible();
  expect(await page.evaluate(()=>[localStorage.length,sessionStorage.length])).toEqual([0,0]);
  // This view contains synthetic conversation evidence only; secret forms are closed.
  await page.screenshot({path:resolve(repository,'work/inbox-real-e2e.png'),fullPage:true});
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();
  await page.screenshot({path:resolve(repository,'work/inbox-real-e2e-narrow.png'),fullPage:true});
  const finalLogout=page.waitForResponse(response=>response.url().endsWith('/v1/auth/logout'));
  await page.getByRole('button',{name:'Выйти',exact:true}).click();
  expect((await finalLogout).status()).toBe(204);
  expect((await page.request.get('/v1/auth/me')).status()).toBe(401);
});
