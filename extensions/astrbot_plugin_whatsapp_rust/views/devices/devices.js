const bridge = window.AstrBotPluginView;
const button = document.querySelector('button');
const list = document.querySelector('#devices');
const hint = document.querySelector('#hint');
const labels = {
  qr: ['请扫码', 'Scan to link'], offline: ['离线', 'Offline'],
  connecting: ['正在连接', 'Connecting'], online: ['已连接', 'Connected'],
  logged_out: ['已退出', 'Logged out'], error: ['连接失败', 'Connection failed'],
  unavailable: ['客户端不可用', 'Client unavailable'],
};
let busy = false;
let timer;

function t(zh, en) {
  return bridge.getLocale().startsWith('zh') ? zh : en;
}

async function refresh(reconnectId) {
  if (busy || document.hidden) return;
  clearTimeout(timer);
  const focus = document.activeElement?.dataset?.id;
  busy = true;
  document.querySelectorAll('button').forEach(el => el.setAttribute('aria-disabled', 'true'));
  let delay = 15000;
  try {
    if (reconnectId) {
      hint.textContent = t('正在重新连接…', 'Reconnecting…');
      await bridge.apiPost('status', {id: reconnectId});
      delay = 1500;
    }
    const states = Object.entries(await bridge.apiGet('status'));
    const entries = [];
    let nextFocus;
    let scan = false;
    for (const [id, info] of states) {
      const row = document.createElement('section');
      const title = document.createElement('div');
      const name = document.createElement('b');
      name.textContent = id;
      const state = document.createElement('span');
      state.textContent = t(...(labels[info.state] || labels.unavailable));
      title.append(name, state);
      row.append(title);
      const ttl = info.expires_at * 1000 - Date.now();
      if (info.state === 'qr' && !(ttl > 0)) Object.assign(info, {state: 'error', reason: 'expired'});
      if (['offline', 'error', 'logged_out', 'unavailable'].includes(info.state)) {
        const retry = document.createElement('button');
        retry.type = 'button';
        retry.textContent = info.state === 'logged_out'
          ? t('重新关联原账号', 'Link original account again') : t('重新连接', 'Reconnect');
        if (info.reason === 'expired') state.textContent = t('二维码已过期', 'Code expired');
        retry.dataset.id = id;
        retry.onclick = () => refresh(id);
        if (focus === id) nextFocus = retry;
        row.append(retry);
      }
      if (info.state === 'connecting') delay = 3000;
      if (info.state === 'qr' && info.qr?.startsWith('data:image/png;base64,')) {
        const img = document.createElement('img');
        img.alt = t('关联设备二维码', 'Device pairing QR');
        img.src = info.qr;
        row.append(img);
        setTimeout(() => {
          if (!img.isConnected) return;
          img.remove();
          state.textContent = t('二维码已过期', 'Code expired');
        }, ttl);
        scan = true;
        delay = 3000;
      }
      entries.push(row);
    }
    hint.textContent = !states.length
      ? t('在「机器人」中添加并启用 WhatsApp，再刷新此页。', 'Add and enable WhatsApp under Platforms, then refresh this page.')
      : scan ? t('在手机 WhatsApp 中打开「已关联设备 → 关联设备」，扫描下方二维码。', 'Open WhatsApp on your phone, then Linked devices → Link a device. Scan the code below.')
        : t('在「机器人」中管理账号。每个实例只关联一个账号。', 'Manage accounts under Platforms. Use a separate instance for each account.');
    list.replaceChildren(...entries);
    if (focus && !document.hidden) (nextFocus || button).focus({preventScroll: true});
  } catch {
    list.replaceChildren();
    if (reconnectId) delay = 1500;
    hint.textContent = reconnectId ? t('未确认连接结果，正在刷新。', 'Refreshing to check the connection.')
      : t('无法读取设备。请确认已用管理员账号登录，再刷新。', 'Check the owner login, then refresh.');
  } finally {
    busy = false;
    document.querySelectorAll('button').forEach(el => el.removeAttribute('aria-disabled'));
    if (document.hidden) list.replaceChildren();
    else timer = setTimeout(refresh, delay);
  }
}

await bridge.ready();
button.disabled = false;
button.onclick = () => refresh();
document.addEventListener('visibilitychange', () => {
  if (document.hidden) {
    clearTimeout(timer);
    list.replaceChildren();
  } else refresh();
});
bridge.onContext(context => {
  document.documentElement.lang = context.locale;
  button.textContent = t('刷新', 'Refresh');
  refresh();
});
