let token = '';
let current = null;
let polling = false;
let renderVersion = 0;
const find = (id) => document.getElementById(id);
const names = { idle: 'Подключение ещё не начато', provisioning: 'Запускаем отдельный браузер', awaiting_qr: 'Отсканируйте QR в WhatsApp', verifying_identity: 'Проверяем аккаунт', identity_verified: 'Аккаунт подтверждён. Отправка сообщений отключена.', canceled: 'Подключение отменено', expired: 'Время проверки истекло', failed: 'Проверка не удалась', disconnected: 'Подключение закрыто', degraded: 'Не удалось подтвердить остановку. Новый запуск заблокирован.' };
async function request(path, options = {}) {
  const response = await fetch(path, { ...options, cache: 'no-store', headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json', ...options.headers } });
  const value = await response.json();
  if (!response.ok) throw new Error(value.error || 'request_failed');
  return value;
}
function hideQr() { find('qr').hidden = true; find('qr').removeAttribute('src'); }
async function refresh() {
  if (polling || !token) return;
  polling = true;
  const version = renderVersion;
  try {
    current = await request('/api/state');
    if (version !== renderVersion) return;
    find('status').textContent = names[current.state] || current.state;
    find('expiry').textContent = current.expires_at ? `Проверка завершится: ${new Date(current.expires_at).toLocaleTimeString()}` : '';
    if (current.state === 'awaiting_qr') {
      const value = await request('/api/qr', { headers: { 'X-Auth-Attempt-Id': current.auth_attempt_id, 'X-Connection-Generation': String(current.connection_generation) } });
      if (version !== renderVersion) return;
      find('qr').src = value.image; find('qr').hidden = false;
    } else hideQr();
  } catch (error) { hideQr(); find('error').textContent = error.message; }
  finally { polling = false; }
}
find('unlock').addEventListener('submit', async (event) => {
  event.preventDefault(); token = find('token').value; find('token').value = '';
  try { current = await request('/api/state'); find('unlock').hidden = true; find('screen').hidden = false; find('error').textContent = ''; await refresh(); }
  catch { token = ''; find('error').textContent = 'Ключ доступа не принят.'; }
});
find('start').addEventListener('click', async () => {
  try { find('error').textContent = ''; await request('/api/start', { method: 'POST', body: JSON.stringify({ confirmOwnedTestAccount: find('consent').checked, connection_generation: current.connection_generation }) }); await refresh(); }
  catch (error) { find('error').textContent = error.message; }
});
find('cancel').addEventListener('click', async () => {
  renderVersion += 1;
  hideQr();
  try { await request('/api/cancel', { method: 'POST', body: JSON.stringify({ auth_attempt_id: current.auth_attempt_id, connection_generation: current.connection_generation }) }); await refresh(); }
  catch (error) { find('error').textContent = error.message; }
});
setInterval(refresh, 1000);
