'use strict';

const $ = id => document.getElementById(id);
const S = {
  cfg: {}, cur: 'root', items: [], tasks: [], tab: 'browse',
  stack: [{id: 'root', name: '我的云盘'}],
  filter: '', history: [], peak: 0, account: null, mode: 'authorization',
  lastAccount: null, version: null, lastStatus: {}, logTimer: null, logDebounce: null,
  syncs: [], editingSync: null, prefs: readUiPrefs(),
};

function readUiPrefs() {
  try {
    const v = JSON.parse(localStorage.getItem('uiPrefs') || '{}');
    return {
      theme: ['light', 'dark', 'auto'].includes(v.theme) ? v.theme : 'light',
      defaultTab: ['browse', 'tasks', 'sync', 'speed', 'share'].includes(v.defaultTab) ? v.defaultTab : 'browse',
    };
  } catch (e) { return {theme: 'light', defaultTab: 'browse'}; }
}

function saveUiPrefs(patch) {
  S.prefs = Object.assign({}, S.prefs, patch);
  try { localStorage.setItem('uiPrefs', JSON.stringify(S.prefs)); } catch (e) { /* 隐私模式忽略 */ }
}

function isDarkTheme(theme) {
  return theme === 'dark' || (theme === 'auto' &&
    !!(window.matchMedia && matchMedia('(prefers-color-scheme: dark)').matches));
}

function applyTheme(theme) {
  const dark = isDarkTheme(theme);
  document.documentElement.dataset.theme = dark ? 'dark' : 'light';
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute('content', dark ? '#0b1220' : '#ffffff');
  document.querySelectorAll('[data-theme-set]').forEach(b =>
    b.classList.toggle('active', b.dataset.themeSet === theme));
}

function setTheme(theme) {
  saveUiPrefs({theme});
  applyTheme(theme);
}

function panelKey() { return localStorage.getItem('panelKey') || ''; }

let authGate = null;
function askPanelKey() {
  if (authGate) return authGate;
  authGate = new Promise(resolve => {
    const k = prompt('访问令牌（设置里的访问令牌验证）');
    if (k) localStorage.setItem('panelKey', k);
    resolve(k || '');
  }).finally(() => { authGate = null; });
  return authGate;
}

async function api(path, opts = {}) {
  const headers = Object.assign({'Content-Type': 'application/json'}, opts.headers || {});
  const key = panelKey();
  if (key) headers['X-Panel-Key'] = key;
  let r;
  try {
    r = await fetch('/api' + path, Object.assign({}, opts, {headers}));
  } catch (e) {
    throw new Error('网络请求失败，面板服务是否在运行？');
  }
  if (r.status === 401 && !opts._retry) {
    const k = await askPanelKey();
    if (k) return api(path, Object.assign({}, opts, {_retry: true}));
  }
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(body.detail || body.message || ('HTTP ' + r.status));
  return body;
}

function fmtSize(n) {
  n = Number(n || 0);
  if (n <= 0) return '—';
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return (i === 0 ? n : n.toFixed(n < 10 ? 2 : 1)) + u[i];
}
function fmtSpeed(n) { return n > 0 ? fmtSize(n) + '/s' : '—'; }
function fmtEta(s) {
  if (!s || s <= 0) return '';
  if (s < 60) return s + ' 秒';
  if (s < 3600) return Math.round(s / 60) + ' 分';
  return (s / 3600).toFixed(1) + ' 小时';
}
function fmtTime(t) {
  if (!t) return '—';
  const d = new Date(t);
  if (isNaN(d.getTime())) return String(t).slice(0, 16).replace('T', ' ');
  const p = n => String(n).padStart(2, '0');
  return `${d.getFullYear()}/${d.getMonth() + 1}/${d.getDate()} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}
function fmtDate(ms) {
  if (!ms) return '—';
  const d = new Date(ms);
  if (isNaN(d.getTime())) return '—';
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}
function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g,
    c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
}

let toastTimer = null;
function toast(msg, isErr) {
  const el = $('toast');
  el.textContent = msg;
  el.className = 'toast show' + (isErr ? ' err' : '');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.className = 'toast'; }, isErr ? 5000 : 2400);
}

const ICON = {
  folder: '<svg viewBox="0 0 24 24" fill="none" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7.5A1.5 1.5 0 0 1 4.5 6h4l2 2.5h9A1.5 1.5 0 0 1 21 10v8A1.5 1.5 0 0 1 19.5 19h-15A1.5 1.5 0 0 1 3 17.5z"/></svg>',
  file: '<svg viewBox="0 0 24 24" fill="none" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M6 3h7l5 5v13H6z"/><path d="M13 3v5h5"/></svg>',
  dl: '<svg viewBox="0 0 24 24" fill="none" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4v10"/><path d="m7.5 10 4.5 4.5 4.5-4.5"/><path d="M5 19h14"/></svg>',
};

// ---------------- tabs ----------------
function switchTab(tab, updateUrl = true) {
  S.tab = tab;
  document.querySelectorAll('.tab').forEach(t => t.classList.toggle('active', t.dataset.tab === tab));
  for (const name of ['browse', 'tasks', 'sync', 'speed', 'share']) {
    const sec = $('tab-' + name);
    if (sec) sec.hidden = name !== tab;
  }
  if (updateUrl) {
    const url = new URL(location.href);
    url.searchParams.set('tab', tab);
    history.replaceState(null, '', url);
  }
  if (tab === 'tasks') loadTasks();
  if (tab === 'speed') { loadTasks(); drawChart(); }
  if (tab === 'sync') loadSyncs();
  if (tab === 'share') loadShares();
}

// ---------------- config / settings ----------------
async function loadConfig() {
  S.cfg = await api('/config');
  $('cfgDownload').value = S.cfg.download_root || '';
  $('cfgMaxTasks').value = S.cfg.max_tasks || 2;
  $('cfgThreads').value = S.cfg.threads || 8;
  $('cfgConflict').value = S.cfg.name_conflict || 'rename';
  $('cfgReserve').value = S.cfg.reserve_gb ?? 1;
  $('cfgSpeedLimit').value = S.cfg.speed_limit_mbps ?? 0;
  $('cfgRetry').value = S.cfg.retry_count ?? 3;
  $('cfgRetryInterval').value = S.cfg.retry_interval ?? 30;
  $('cfgMaxHistory').value = S.cfg.max_history ?? 200;
  $('cfgSyncInterval').value = S.cfg.sync_interval_min ?? 60;
  $('cfgSyncMax').value = S.cfg.sync_max_per_run ?? 50;
  $('cfgSyncLocal').value = S.cfg.sync_local_dir || '139同步';
  $('cfgNotify').checked = !!S.cfg.notify_browser;
  $('cfgAuto').checked = S.cfg.auto_start !== false;
  $('cfgAuth').placeholder = S.cfg.authorization_set
    ? '已保存授权串，留空表示不修改' : '粘贴 Basic 后面那段 base64';
  $('cfgCookies').placeholder = S.cfg.mail_cookies_set
    ? '已保存 Cookie，留空表示不修改' : 'mail.10086.cn 的完整 Cookie';
  $('cfgUser').value = S.cfg.username || '';
  if (S.cfg.authorization_set) selectMode('authorization');
  else if (S.cfg.mail_cookies_set) selectMode('cookies');
  const warn = $('warnBanner');
  if (warn && S.cfg.access_token_enabled === false && !sessionStorage.getItem('warnDismissed')) warn.hidden = false;
  $('destPath').textContent = S.cfg.download_root || '/downloads';
  $('tokenPath').textContent = S.cfg.access_token_path || '/data/access_token_settings.json';
}

async function loadVersion() {
  try {
    const v = await api('/version');
    S.version = v;
    $('verBadge').textContent = 'v' + v.version;
    $('verBadge').title = 'Python ' + v.python;
    const fv = $('footVer'); if (fv) fv.textContent = 'v' + v.version;
    const mv = $('menuVer'); if (mv) mv.textContent = 'v' + v.version;
  } catch (e) { /* 旧后端没有 /api/version 时忽略 */ }
}

function openSettings() { $('settingsModal').classList.add('show'); loadConfig().catch(e => toast(e.message, true)); }
function closeSettings() { $('settingsModal').classList.remove('show'); }


// ---------------- 设置菜单 ----------------
function toggleSettingsMenu(force) {
  const menu = $('settingsMenu');
  const wrap = menu.closest('.menu-wrap');
  const show = force === undefined ? !menu.classList.contains('show') : !!force;
  menu.classList.toggle('show', show);
  wrap.classList.toggle('open', show);
  $('settingsBtn').setAttribute('aria-expanded', show ? 'true' : 'false');
  if (show) loadVersion().catch(() => {});
}

function closeSettingsMenu() {
  const menu = $('settingsMenu');
  if (!menu) return;
  menu.classList.remove('show');
  menu.closest('.menu-wrap').classList.remove('open');
  $('settingsBtn').setAttribute('aria-expanded', 'false');
}

function openAppearance() {
  $('prefDefaultTab').value = S.prefs.defaultTab;
  applyTheme(S.prefs.theme);
  $('appearanceModal').classList.add('show');
}

async function openSyncDefaults() {
  try { await loadConfig(); } catch (e) { toast(e.message, true); }
  $('syncDefaultsModal').classList.add('show');
}

async function saveSyncDefaults() {
  const payload = {
    sync_interval_min: Number($('cfgSyncInterval').value || 60),
    sync_max_per_run: Number($('cfgSyncMax').value || 50),
    sync_local_dir: $('cfgSyncLocal').value.trim() || '139同步',
  };
  try {
    await api('/config', {method: 'POST', body: JSON.stringify(payload)});
    toast('同步默认已保存');
    $('syncDefaultsModal').classList.remove('show');
    await loadConfig();
  } catch (e) { toast(e.message, true); }
}

const INFO = {
  support: {
    title: '支持作者',
    body: `<p>这个项目没有订阅、付费版本或推广返利，维护成本主要是时间和测试设备。</p>
      <ul class="info-list">
        <li>给 <a href="https://github.com/CFM-tx/yun139-downloader" target="_blank" rel="noopener">项目主页</a> 点一个 Star。</li>
        <li>遇到问题时提交 Issue，附上诊断包，比一句“不能用”更容易定位。</li>
        <li>把它转给需要把 139 文件落到 NAS 的人。</li>
      </ul>
      <p class="muted">不提需求也可以，先用着；能复现的 Bug 优先修。</p>`,
  },
  thanks: {
    title: '鸣谢',
    body: `<p>这个面板能跑起来，靠的是一堆成熟的开源项目和平台能力：</p>
      <ul class="info-list">
        <li>FastAPI / Starlette / uvicorn：HTTP 服务与生命周期。</li>
        <li>httpx / aiofiles：异步请求与分段落盘。</li>
        <li>fnOS 开发者平台：应用包规范、桌面入口与开放 API。</li>
        <li>中国移动云盘：个人云与分享链路的接口能力。</li>
      </ul>
      <p class="muted">本项目与运营商、飞牛官方均无隶属关系；接口变化导致的问题以实际环境为准。</p>`,
  },
};

function openInfo(kind) {
  const item = INFO[kind];
  if (!item) return;
  $('infoTitle').textContent = item.title;
  $('infoBody').innerHTML = item.body;
  $('infoModal').classList.add('show');
}

function menuAction(kind) {
  closeSettingsMenu();
  if (kind === 'appearance') { openAppearance(); return; }
  if (kind === 'download') { openSettings(); return; }
  if (kind === 'sync') { openSyncDefaults(); return; }
  if (kind === 'token') { openToken(); return; }
  if (kind === 'logs') { openLogs(); return; }
  if (kind === 'support' || kind === 'thanks') { openInfo(kind); return; }
  if (kind === 'project') {
    window.open('https://github.com/CFM-tx/yun139-downloader', '_blank', 'noopener');
  }
}

async function saveSettings() {
  const payload = {
    download_root: $('cfgDownload').value.trim() || '/downloads',
    max_tasks: Number($('cfgMaxTasks').value || 2),
    threads: Number($('cfgThreads').value || 8),
    name_conflict: $('cfgConflict').value,
    reserve_gb: Number($('cfgReserve').value || 0),
    speed_limit_mbps: Number($('cfgSpeedLimit').value || 0),
    retry_count: Number($('cfgRetry').value || 0),
    retry_interval: Number($('cfgRetryInterval').value || 30),
    max_history: Number($('cfgMaxHistory').value || 0),
    notify_browser: $('cfgNotify').checked,
    auto_start: $('cfgAuto').checked,
  };
  if (payload.notify_browser && 'Notification' in window && Notification.permission === 'default') {
    try { await Notification.requestPermission(); } catch (e) { /* 忽略 */ }
  }
  try {
    await api('/config', {method: 'POST', body: JSON.stringify(payload)});
    toast('下载设置已保存');
    closeSettings();
    await loadConfig();
  } catch (e) { toast(e.message, true); }
}

// ---------------- 访问令牌 ----------------
function syncTokenUI() {
  const on = $('tokenEnabled').checked;
  const was = !!S.cfg.access_token_enabled;
  $('tokenCurrentField').hidden = !was;
  $('tokenLabel').textContent = on ? '新访问令牌（可选）' : '访问令牌（停用后保留）';
  $('tokenValue').placeholder = on ? '留空表示沿用当前令牌' : '至少 8 位';
  $('tokenStateHint').textContent = on
    ? '验证已启用。修改令牌或关闭验证时需要填写当前令牌。'
    : '关闭后，页面访问者均可操作下载器。仅限可信局域网使用；重新启用会沿用已有令牌。';
  $('tokenHint').textContent = on
    ? '只有填写新令牌并验证当前令牌后才会替换。'
    : '启用后浏览器会保存令牌，之后每次请求自动携带。';
}

async function openToken() {
  closeSettings();
  $('tokenModal').classList.add('show');
  try { await loadConfig(); } catch (e) { toast(e.message, true); }
  $('tokenEnabled').checked = !!S.cfg.access_token_enabled;
  syncTokenUI();
  $('tokenCurrent').value = '';
  $('tokenValue').value = '';
}
function closeToken() { $('tokenModal').classList.remove('show'); }

async function saveToken() {
  const enabled = $('tokenEnabled').checked;
  const current = $('tokenCurrent').value;
  const token = $('tokenValue').value.trim();
  if (enabled && !token && !S.cfg.access_token_enabled) { toast('启用验证需要设置访问令牌', true); return; }
  if (token && token.length < 8) { toast('访问令牌至少 8 位', true); return; }
  try {
    const r = await api('/access-token', {method: 'POST', body: JSON.stringify({
      enabled, token, current_token: current,
    })});
    if (enabled && token) localStorage.setItem('panelKey', token);
    if (!enabled) toast('访问令牌验证已关闭');
    else toast('访问令牌设置已更新');
    closeToken();
    await loadConfig();
  } catch (e) { toast(e.message, true); }
}

// ---------------- account ----------------
function selectMode(mode) {
  S.mode = mode;
  $('modeAuthBtn').classList.toggle('active', mode === 'authorization');
  $('modeCookiesBtn').classList.toggle('active', mode === 'cookies');
  $('paneAuth').classList.toggle('show', mode === 'authorization');
  $('paneCookies').classList.toggle('show', mode === 'cookies');
}

async function loadAccount() {
  try {
    const a = await api('/account');
    S.account = a;
    renderAccount();
  } catch (e) {
    S.account = null;
    renderAccount(e.message);
  }
}

function renderAccount(err) {
  const a = S.account || {};
  const ready = !!a.ready;
  $('acctState').textContent = ready ? '已登录' : (S.cfg.authorization_set ? '凭据已保存，验证失败' : '未登录');
  $('acctName').textContent = a.account || (ready ? '已登录' : '未登录');
  $('acctVip').textContent = ready ? '已授权' : '未授权';
  $('acctAvatar').textContent = (a.account || '139').replace(/[^0-9]/g, '').slice(-4) || '139';
  if (ready && a.expiry_ms) {
    const days = a.days_left;
    $('acctExpiry').textContent = `授权有效期至 ${fmtDate(a.expiry_ms)}` + (days != null ? `（剩余 ${days} 天）` : '');
  } else {
    $('acctExpiry').textContent = err ? ('状态：' + err) : '授权有效期 —';
  }
  if (a.disk && a.disk.total) {
    const used = Math.max(0, a.disk.total - a.disk.free);
    $('acctSpaceText').textContent = `${fmtSize(used)} / ${fmtSize(a.disk.total)}`;
    $('acctSpaceBar').style.width = Math.min(100, used / a.disk.total * 100).toFixed(1) + '%';
  } else {
    $('acctSpaceText').textContent = '—';
    $('acctSpaceBar').style.width = '0';
  }
  $('pwWarn').hidden = S.cfg.access_token_enabled !== false;
}

function openAccount() {
  $('accountModal').classList.add('show');
  loadAccount();
  loadConfig().catch(() => {});
}
function closeAccount() { $('accountModal').classList.remove('show'); }

async function loginAndSave() {
  const payload = {
    mode: S.mode,
    authorization: $('cfgAuth').value.trim(),
    mail_cookies: $('cfgLoginUrl').value.trim() || $('cfgCookies').value.trim(),
    username: $('cfgUser').value.trim(),
  };
  const st = $('loginState');
  st.textContent = '正在验证…';
  try {
    const r = await api('/setup', {method: 'POST', body: JSON.stringify(payload)});
    if (!r.ok) {
      st.textContent = '失败：' + (r.message || '');
      toast('登录失败：' + (r.message || ''), true);
      return;
    }
    st.textContent = '';
    toast('登录成功，读到 ' + r.root_items + ' 个根目录项目');
    $('cfgAuth').value = '';
    $('cfgCookies').value = '';
    $('cfgLoginUrl').value = '';
    closeAccount();
    await loadConfig();
    await refreshStatus();
    await loadAccount();
    S.stack = [{id: 'root', name: '我的云盘'}];
    await browse('root');
    switchTab('browse');
  } catch (e) {
    st.textContent = '失败：' + e.message;
    toast(e.message, true);
  }
}

// ---------------- status ----------------
async function refreshStatus() {
  try {
    const o = await api('/status');
    const disk = o.disk ? `磁盘剩余 ${fmtSize(o.disk.free)}` : '磁盘剩余 —';
    $('diskHint').textContent = disk;
    if (o.account && !S.account) $('acctName').textContent = o.account;
    if (!o.ready) {
      // 未登录时文件区给出可操作提示，而不是空白
      if (S.items.length === 0 && S.tab === 'browse') {
        $('fileBody').innerHTML = '<tr><td colspan="4" class="empty">' +
          '未登录移动云盘，点右上角「账号管理」粘贴授权串后即可浏览文件。</td></tr>';
      }
    }
  } catch (e) {
    $('diskHint').textContent = '服务异常';
  }
}

// ---------------- browse ----------------
async function browse(id) {
  const tbody = $('fileBody');
  tbody.innerHTML = '<tr><td colspan="4" class="empty">读取中…</td></tr>';
  try {
    const r = await api('/browse?id=' + encodeURIComponent(id || 'root'));
    S.cur = r.id;
    S.items = r.items || [];
    S.filter = '';
    $('searchInput').value = '';
    renderCrumb();
    renderFiles();
  } catch (e) {
    tbody.innerHTML = '<tr><td colspan="4" class="empty">' + esc(e.message) + '</td></tr>';
  }
}

function renderCrumb() {
  const el = $('crumb');
  el.innerHTML = S.stack.map((s, i) => {
    const last = i === S.stack.length - 1;
    return `<b class="${last ? 'cur' : ''}" data-crumb="${i}">${esc(s.name)}</b>` +
      (last ? '' : '<span>/</span>');
  }).join('');
}

function gotoCrumb(i) {
  i = Number(i);
  if (i >= 0 && i < S.stack.length - 1) {
    S.stack = S.stack.slice(0, i + 1);
    browse(S.stack[i].id);
  }
}

function renderFiles() {
  const tbody = $('fileBody');
  const q = S.filter.trim().toLowerCase();
  const list = S.items.map((it, i) => ({it, i}))
    .filter(({it}) => !q || String(it.name).toLowerCase().includes(q));
  if (!list.length) {
    tbody.innerHTML = '<tr><td colspan="4" class="empty">' +
      (S.items.length ? '没有匹配的文件' : '这个目录是空的') + '</td></tr>';
    return;
  }
  tbody.innerHTML = list.map(({it, i}) => {
    const dir = it.is_dir;
    const size = dir ? '—' : fmtSize(it.size);
    const act = dir
      ? '<button class="btn-view" type="button" data-enter="' + i + '">进入</button>'
      : '<button class="btn-dl" type="button" data-dl="' + i + '">下载</button>';
    return '<tr>' +
      '<td><div class="fname">' +
        '<span class="fico ' + (dir ? 'dir' : 'file') + '">' + (dir ? ICON.folder : ICON.file) + '</span>' +
        '<span class="nm ' + (dir ? 'dir' : '') + '" data-enter="' + i + '" title="' + esc(it.name) + '">' + esc(it.name) + '</span>' +
      '</div></td>' +
      '<td class="cell-muted">' + size + '</td>' +
      '<td class="cell-muted">' + fmtTime(it.modified) + '</td>' +
      '<td><div class="row-actions">' + act + '</div></td></tr>';
  }).join('');
}

function enterDir(i) {
  const it = S.items[Number(i)];
  if (!it || !it.is_dir) return;
  S.stack.push({id: it.id, name: it.name});
  browse(it.id);
}

async function downloadFile(i) {
  const it = S.items[Number(i)];
  if (!it || it.is_dir) return;
  try {
    const r = await api('/tasks', {method: 'POST', body: JSON.stringify({
      files: [{file_id: it.id, name: it.name, size: it.size}],
    })});
    toast('已加入任务：' + it.name);
    switchTab('tasks');
  } catch (e) { toast(e.message, true); }
}

// ---------------- tasks ----------------
async function loadTasks() {
  let rows;
  try { rows = await api('/tasks'); } catch (e) { return; }
  S.tasks = rows || [];
  notifyTransitions(S.tasks);
  renderTasks();
  if (S.tab === 'speed') { updateSpeed(); }
  if (S.tab === 'tasks') { updateTaskSpeed(); }
}

function activeStatus(t) {
  return ['queued', 'running', 'pausing', 'paused'].includes(t.status);
}

function renderTasks() {
  const body = $('taskBody');
  const active = S.tasks.filter(activeStatus).length;
  const count = $('taskCount');
  if (count) { count.hidden = !active; count.textContent = active; }
  $('taskSummary').textContent = S.tasks.length
    ? `共 ${S.tasks.length} 个任务，${active} 个未完成` : '暂无任务';
  if (!S.tasks.length) {
    body.innerHTML = '<div class="empty">还没有任务，去网盘文件里挑一个下载。</div>';
    return;
  }
  body.innerHTML = S.tasks.map(t => {
    const pct = t.status === 'completed' ? 100 : Math.max(0, Math.min(100, t.percent || 0));
    const barCls = t.status === 'completed' ? 'done'
      : (['failed', 'skipped'].includes(t.status) ? 'fail' : (t.status === 'paused' ? 'pause' : ''));
    const eta = t.status === 'running' && t.eta ? '剩 ' + fmtEta(t.eta) : '';
    const acts = taskActions(t);
    const err = t.error ? `<span class="sp">·</span><span class="err">${esc(t.error)}</span>` : '';
    return `<div class="task" data-task="${esc(t.id)}">
      <div class="task-top">
        <span class="fico file">${ICON.file}</span>
        <span class="task-name" title="${esc(t.name)}">${esc(t.name)}</span>
        <span class="chip ${t.status}">${stLabel(t.status)}</span>
      </div>
      <div class="task-path">${ICON.dl}<span title="${esc(t.dest)}">${esc(t.dest)}</span></div>
      <div class="progress">
        <div class="track"><i class="${barCls}" style="width:${pct}%"></i></div>
        <div class="task-meta">
          <span>${fmtSize(t.loaded)} / ${fmtSize(t.size)}</span>
          <span class="sp">·</span><span>${pct.toFixed(1)}%</span>
          ${t.status === 'running' ? `<span class="sp">·</span><span>${fmtSpeed(t.speed)}</span>` : ''}
          ${eta ? `<span class="sp">·</span><span>${eta}</span>` : ''}
          ${err}
        </div>
      </div>
      <div class="task-acts">${acts}</div>
    </div>`;
  }).join('');
}

function stLabel(s) {
  return {queued: '排队中', running: '下载中', pausing: '暂停中', paused: '已暂停',
    completed: '已完成', failed: '失败', canceled: '已取消',
    skipped: '已跳过'}[s] || s;
}

function taskActions(t) {
  const id = esc(t.id);
  let out = '';
  if (['running', 'queued'].includes(t.status)) {
    out += `<button class="sm ghost" data-act="pause" data-id="${id}">暂停</button>`;
  }
  if (['paused', 'failed', 'pausing'].includes(t.status)) {
    out += `<button class="sm ghost" data-act="resume" data-id="${id}">${t.status === 'failed' ? '重试' : '继续'}</button>`;
  }
  if (['running', 'queued', 'paused', 'pausing', 'failed'].includes(t.status)) {
    out += `<button class="sm danger" data-act="cancel" data-id="${id}">取消</button>`;
  }
  if (['completed', 'canceled', 'skipped'].includes(t.status)) {
    out += `<button class="sm danger" data-act="delete" data-id="${id}">删除记录</button>`;
  }
  return out;
}

async function taskOp(id, action) {
  try {
    await api('/tasks/' + encodeURIComponent(id) + '/' + action, {method: 'POST'});
    await loadTasks();
  } catch (e) { toast(e.message, true); }
}

async function clearFinished() {
  if (!S.tasks.some(t => ['completed', 'canceled', 'skipped'].includes(t.status))) return;
  try { await api('/tasks/clear-finished', {method: 'POST'}); await loadTasks(); }
  catch (e) { toast(e.message, true); }
}

// ---------------- sync ----------------
async function loadSyncs() {
  const body = $('syncBody');
  try {
    S.syncs = await api('/syncs');
  } catch (e) {
    if (body) body.innerHTML = '<div class="empty">' + esc(e.message) + '</div>';
    return;
  }
  renderSyncs();
}

function syncChip(row) {
  if (row.status === 'disabled') return ['已停用', 'queued'];
  if (row.status === 'syncing') return ['同步中', 'running'];
  if (row.status === 'ok') return ['上次成功', 'completed'];
  if (row.status === 'error') return ['上次失败', 'failed'];
  return ['待运行', 'queued'];
}

function syncTime(ts) {
  return ts ? fmtTime(ts) : '—';
}

function renderSyncs() {
  const body = $('syncBody');
  const count = $('syncCount');
  const active = S.syncs.filter(x => x.status === 'syncing').length;
  if (count) { count.hidden = !active; count.textContent = active; }
  if (!S.syncs.length) {
    body.innerHTML = '<div class="empty">还没有同步任务。新建一个，把网盘目录按计划镜像到本地。</div>';
    return;
  }
  body.innerHTML = S.syncs.map(row => {
    const [label, chip] = syncChip(row);
    const id = esc(row.id);
    const running = row.status === 'syncing';
    const next = row.enabled ? `下次 ${syncTime(row.next_run)}` : '定时同步已关闭';
    const last = row.last_run
      ? `上次 ${syncTime(row.last_run)} · 新建 ${row.last_new} · 已存在 ${row.last_exists}` +
        (row.last_changed ? ` · 大小不一致 ${row.last_changed}` : '')
      : '尚未运行';
    const err = row.last_error ? `<div class="sync-err">${esc(row.last_error)}</div>` : '';
    return `<div class="task sync-task" data-sync="${id}">
      <div class="task-top">
        <span class="fico file">${ICON.folder}</span>
        <span class="task-name" title="${esc(row.name)}">${esc(row.name)}</span>
        <span class="chip ${chip}">${label}</span>
      </div>
      <div class="task-path">${ICON.dl}<span>${esc(row.remote_path)} → 本地 ${esc(row.local_dir)}</span></div>
      <div class="sync-meta"><span>每 ${row.interval_min} 分钟</span><span class="sp">·</span><span>单次最多 ${row.max_per_run} 个</span><span class="sp">·</span><span>${next}</span></div>
      <div class="sync-meta">${last}</div>
      ${err}
      <div class="task-acts">
        <button class="sm ghost" data-sync-run="${id}" ${running ? 'disabled' : ''}>${running ? '同步中…' : '立即同步'}</button>
        <button class="sm ghost" data-sync-edit="${id}">编辑</button>
        <button class="sm ghost" data-sync-toggle="${id}">${row.enabled ? '停用' : '启用'}</button>
        <button class="sm danger" data-sync-drop="${id}">删除</button>
      </div>
    </div>`;
  }).join('');
}

function openSyncModal(row) {
  S.editingSync = row || null;
  $('syncModalTitle').textContent = row ? '编辑同步任务' : '新建同步任务';
  $('syncName').value = row ? row.name : '';
  $('syncRemote').value = row ? row.remote_path : '/';
  $('syncLocal').value = row ? row.local_dir : (S.cfg.sync_local_dir || '139同步');
  $('syncInterval').value = row ? row.interval_min : (S.cfg.sync_interval_min || 60);
  $('syncMax').value = row ? row.max_per_run : (S.cfg.sync_max_per_run || 50);
  $('syncEnabled').checked = row ? !!row.enabled : true;
  $('syncModal').classList.add('show');
  setTimeout(() => $('syncName').focus(), 50);
}

async function saveSync() {
  const payload = {
    name: $('syncName').value.trim(),
    remote_path: $('syncRemote').value.trim() || '/',
    local_dir: $('syncLocal').value.trim() || '139同步',
    interval_min: Number($('syncInterval').value || 60),
    max_per_run: Number($('syncMax').value || 50),
    enabled: $('syncEnabled').checked,
  };
  try {
    if (S.editingSync) {
      await api('/syncs/' + encodeURIComponent(S.editingSync.id), {method: 'PATCH', body: JSON.stringify(payload)});
    } else {
      await api('/syncs', {method: 'POST', body: JSON.stringify(payload)});
    }
    $('syncModal').classList.remove('show');
    toast(S.editingSync ? '同步任务已保存' : '同步任务已创建');
    S.editingSync = null;
    await loadSyncs();
  } catch (e) { toast(e.message, true); }
}

async function syncOp(id, action) {
  try {
    if (action === 'run') {
      await api('/syncs/' + encodeURIComponent(id) + '/run', {method: 'POST'});
      toast('已开始同步');
    } else if (action === 'toggle') {
      const row = S.syncs.find(x => x.id === id);
      await api('/syncs/' + encodeURIComponent(id), {
        method: 'PATCH', body: JSON.stringify({enabled: !row.enabled})});
      toast(row.enabled ? '已停用定时同步' : '已启用定时同步');
    } else if (action === 'drop') {
      if (!confirm('删除这个同步任务？已下载的文件和下载队列不受影响。')) return;
      await api('/syncs/' + encodeURIComponent(id), {method: 'DELETE'});
      toast('同步任务已删除');
    }
    await loadSyncs();
  } catch (e) { toast(e.message, true); }
}

// ---------------- speed ----------------
function totalSpeed() {
  return S.tasks.filter(t => t.status === 'running').reduce((a, t) => a + (t.speed || 0), 0);
}

function updateTaskSpeed() {
  const total = totalSpeed();
  $('taskSpeed').textContent = total > 0 ? fmtSpeed(total) : '—';
}

function updateSpeed() {
  const total = totalSpeed();
  $('speedNow').innerHTML = fmtSpeed(total) + '<small>当前总速度</small>';
  $('speedPeak').textContent = '峰值 ' + (S.peak ? fmtSpeed(S.peak) : '—');
  const running = S.tasks.filter(t => t.status === 'running');
  $('speedSub').textContent = running.length ? `${running.length} 个任务正在下载` : '暂无活动的下载任务';
  if (!running.length) {
    $('speedRows').innerHTML = '<div class="empty">开始下载后，这里会显示每个任务的速度。</div>';
    return;
  }
  const max = Math.max(...running.map(t => t.speed || 0), 1);
  $('speedRows').innerHTML = running.map(t => {
    const pct = Math.max(3, (t.speed || 0) / max * 100);
    return `<div class="speed-row">
      <span class="fico file">${ICON.file}</span>
      <span class="nm" title="${esc(t.name)}">${esc(t.name)}</span>
      <span class="bar"><i style="width:${pct}%"></i></span>
      <span class="val">${fmtSpeed(t.speed)}</span>
    </div>`;
  }).join('');
}

function pushHistory() {
  const total = totalSpeed();
  S.peak = Math.max(S.peak, total);
  S.history.push({t: Date.now(), v: total});
  const cut = Date.now() - 120000;
  S.history = S.history.filter(p => p.t >= cut);
}

function drawChart() {
  const cv = $('speedChart');
  if (!cv) return;
  const dpr = window.devicePixelRatio || 1;
  const rect = cv.getBoundingClientRect();
  if (!rect.width) return;
  cv.width = Math.round(rect.width * dpr);
  cv.height = Math.round(rect.height * dpr);
  const ctx = cv.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const w = rect.width, h = rect.height;
  ctx.clearRect(0, 0, w, h);
  const padL = 42, padR = 8, padT = 8, padB = 18;
  const plotW = w - padL - padR, plotH = h - padT - padB;
  const max = Math.max(1, ...S.history.map(p => p.v));
  ctx.strokeStyle = '#e9edf4'; ctx.lineWidth = 1;
  for (let i = 0; i <= 3; i++) {
    const y = padT + plotH * i / 3;
    ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(w - padR, y); ctx.stroke();
  }
  ctx.fillStyle = '#98a2b3'; ctx.font = '10px -apple-system,sans-serif';
  ctx.textAlign = 'right'; ctx.textBaseline = 'middle';
  for (let i = 0; i <= 2; i++) {
    const y = padT + plotH * i / 2;
    const v = max * (1 - i / 2); ctx.fillText(v ? fmtSize(v) : '0', padL - 6, y);
  }
  if (S.history.length < 2) {
    ctx.fillStyle = '#98a2b3'; ctx.textAlign = 'center'; ctx.font = '12px -apple-system,sans-serif';
    ctx.fillText('开始下载后显示速度曲线', padL + plotW / 2, padT + plotH / 2);
    return;
  }
  const t0 = Date.now() - 120000;
  const x = ts => padL + Math.max(0, Math.min(1, (ts - t0) / 120000)) * plotW;
  const y = v => padT + plotH - (v / max) * plotH;
  const pts = S.history.map(p => [x(p.t), y(p.v)]);
  const grad = ctx.createLinearGradient(0, padT, 0, padT + plotH);
  grad.addColorStop(0, 'rgba(47,107,255,.18)');
  grad.addColorStop(1, 'rgba(47,107,255,0)');
  ctx.beginPath();
  ctx.moveTo(pts[0][0], padT + plotH);
  pts.forEach(([px, py]) => ctx.lineTo(px, py));
  ctx.lineTo(pts[pts.length - 1][0], padT + plotH);
  ctx.closePath(); ctx.fillStyle = grad; ctx.fill();
  ctx.beginPath();
  pts.forEach(([px, py], i) => i ? ctx.lineTo(px, py) : ctx.moveTo(px, py));
  ctx.strokeStyle = '#2f6bff'; ctx.lineWidth = 2; ctx.lineJoin = 'round'; ctx.stroke();
  const [lx, ly] = pts[pts.length - 1];
  ctx.beginPath(); ctx.arc(lx, ly, 3, 0, Math.PI * 2); ctx.fillStyle = '#2f6bff'; ctx.fill();
}

function notifyTransitions(rows) {
  if (!S.cfg.notify_browser || !('Notification' in window) || Notification.permission !== 'granted') {
    S.lastStatus = Object.fromEntries(rows.map(t => [t.id, t.status]));
    return;
  }
  for (const t of rows) {
    const old = S.lastStatus[t.id];
    if (old && old !== t.status && ['completed', 'failed'].includes(t.status)) {
      try {
        new Notification(t.status === 'completed' ? '下载完成' : '下载失败', {
          body: t.name + (t.error ? '：' + t.error : ''),
          tag: 'yun139-' + t.id,
        });
      } catch (e) { /* 通知失败不影响主流程 */ }
    }
  }
  S.lastStatus = Object.fromEntries(rows.map(t => [t.id, t.status]));
}

// ---------------- 日志与诊断 ----------------
async function openLogs() {
  closeSettings();
  $('logsModal').classList.add('show');
  await Promise.all([refreshDiag().catch(() => {}), loadLogs()]);
  clearInterval(S.logTimer);
  S.logTimer = setInterval(() => {
    if (!$('logsModal').classList.contains('show') || document.hidden) return;
    loadLogs();
        }, 3000);
}
function closeLogs() {
  $('logsModal').classList.remove('show');
  clearInterval(S.logTimer);
  S.logTimer = null;
}

async function refreshDiag() {
  const v = S.version || {};
  $('diagEnv').textContent = (v.platform || 'linux') + (v.uid ? ' · ' + v.uid : '');
  $('diagVer').textContent = 'v' + (v.version || '—') + (v.python ? ' · Python ' + v.python : '');
  try {
    const st = await api('/status');
    if (st.disk) {
      const used = Math.max(0, st.disk.total - st.disk.free);
      $('diagDisk').textContent = fmtSize(used) + ' / ' + fmtSize(st.disk.total);
    } else {
      $('diagDisk').textContent = '—';
    }
    $('diagAuth').textContent = st.ready ? '正常（已登录）'
      : (S.cfg.authorization_set ? '凭据已保存，验证失败' : '未登录');
  } catch (e) {
    $('diagDisk').textContent = '—';
    $('diagAuth').textContent = '异常：' + e.message;
  }
}

async function loadLogs() {
  const box = $('logList');
  const q = $('logSearch').value.trim();
  const level = $('logLevel').value;
  try {
    const r = await api('/logs?limit=500&q=' + encodeURIComponent(q) + '&level=' + encodeURIComponent(level));
    $('logCount').textContent = `${r.total} / 500 条 · 自动刷新`;
    if (!r.items.length) {
      box.innerHTML = '<div class="empty">' + (q || level ? '没有匹配的日志' : '暂无日志') + '</div>';
      return;
    }
    box.innerHTML = r.items.map(it => `<div class="log-item">
      <div class="log-top"><span>${esc(it.time)}</span><span class="lv ${esc(it.level)}">${logLevelLabel(it.level)}</span></div>
      <div class="log-title">${esc(it.title)}</div>
      ${it.detail ? `<div class="log-detail">${esc(it.detail)}</div>` : ''}
    </div>`).join('');
  } catch (e) {
    box.innerHTML = '<div class="empty">' + esc(e.message) + '</div>';
  }
}
function logLevelLabel(l) {
  return {success: '成功', warn: '警告', error: '错误', info: '信息'}[l] || l;
}

async function clearLogs() {
  if (!confirm('清空当前面板日志？诊断包也会随之变空。')) return;
  try { await api('/logs', {method: 'DELETE'}); await loadLogs(); toast('日志已清空'); }
  catch (e) { toast(e.message, true); }
}

async function downloadDiagnostics() {
  try {
    let r = await fetch('/api/diagnostics.zip', {headers: {'X-Panel-Key': panelKey()}});
    if (r.status === 401) {
      const k = await askPanelKey();
      if (k) r = await fetch('/api/diagnostics.zip', {headers: {'X-Panel-Key': panelKey()}});
    }
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const blob = await r.blob();
    const cd = r.headers.get('Content-Disposition') || '';
    const m = cd.match(/filename="?([^";]+)"?/);
    const name = m ? m[1] : 'yun139-diagnostics.zip';
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = name;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 3000);
  } catch (e) { toast('诊断包下载失败：' + e.message, true); }
}

// ---------------- shares ----------------
async function addShare() {
  const link = $('shareLink').value.trim();
  if (!link) { toast('先填分享链接', true); return; }
  const password = $('sharePwd').value.trim();
  try {
    const r = await api('/share', {method: 'POST', body: JSON.stringify({link, password})});
    S.cur = r.id;
    S.items = r.items || [];
    S.stack = [{id: 'root', name: '我的云盘'}, {id: r.id, name: '分享'}];
    S.filter = ''; $('searchInput').value = '';
    renderCrumb(); renderFiles();
    switchTab('browse');
    toast('解析成功，共 ' + S.items.length + ' 项');
    await loadShares();
  } catch (e) { toast(e.message, true); }
}

async function loadShares() {
  const box = $('shareList');
  try {
    const rows = await api('/shares');
    if (!rows.length) { box.innerHTML = '<div class="empty">暂无记录</div>'; return; }
    box.innerHTML = rows.map((s, i) =>
      `<div class="share-item">
        <span class="fico file">${ICON.file}</span>
        <span class="sl"><b>分享 ${i + 1}</b>${esc(s.link)}${s.has_password ? ' · 含提取码' : ''}</span>
        <button class="sm ghost" data-share-open="${i}">浏览</button>
        <button class="sm danger" data-share-drop="${i}">删除</button>
      </div>`).join('');
  } catch (e) { box.innerHTML = '<div class="empty">' + esc(e.message) + '</div>'; }
}

async function openShare(i) {
  try {
    const r = await api('/shares/' + i + '/open', {method: 'POST'});
    S.cur = r.id; S.items = r.items || [];
    S.stack = [{id: 'root', name: '我的云盘'}, {id: r.id, name: '分享'}];
    S.filter = ''; $('searchInput').value = '';
    renderCrumb(); renderFiles(); switchTab('browse');
  } catch (e) { toast(e.message, true); }
}

async function dropShare(i) {
  try { await api('/shares?index=' + i, {method: 'DELETE'}); await loadShares(); }
  catch (e) { toast(e.message, true); }
}

// ---------------- wiring ----------------
document.addEventListener('click', e => {
  if (!e.target.closest('.menu-wrap')) closeSettingsMenu();
  if (e.target.classList.contains('modal')) {
    if (e.target.id === 'accountModal') closeAccount();
    if (e.target.id === 'settingsModal') closeSettings();
    if (e.target.id === 'tokenModal') closeToken();
    if (e.target.id === 'logsModal') closeLogs();
    if (e.target.id === 'syncModal') { $('syncModal').classList.remove('show'); S.editingSync = null; }
    if (e.target.id === 'appearanceModal') $('appearanceModal').classList.remove('show');
    if (e.target.id === 'syncDefaultsModal') $('syncDefaultsModal').classList.remove('show');
    if (e.target.id === 'infoModal') $('infoModal').classList.remove('show');
    return;
  }
  const t = e.target.closest('button, .nm, b');
  if (!t) return;
  if (t.dataset.tab) { switchTab(t.dataset.tab); return; }
  if (t.dataset.dismiss) {
    $(t.dataset.dismiss).hidden = true;
    sessionStorage.setItem('warnDismissed', '1');
    return;
  }
  if (t.dataset.close) { $(t.dataset.close).classList.remove('show'); return; }
  if (t.id === 'settingsBtn') { toggleSettingsMenu(); return; }
  if (t.dataset.menu) { menuAction(t.dataset.menu); return; }
  if (t.dataset.themeSet) { setTheme(t.dataset.themeSet); return; }
  if (t.id === 'syncDefaultsSave') { saveSyncDefaults(); return; }
  if (t.id === 'manageSyncBtn') { $('syncDefaultsModal').classList.remove('show'); switchTab('sync'); return; }
  if (t.id === 'settingsSave') { saveSettings(); return; }
  if (t.id === 'openTokenBtn') { openToken(); return; }
  if (t.id === 'openLogsBtn' || t.id === 'logsBtn') { openLogs(); return; }
  if (t.id === 'tokenSave') { saveToken(); return; }
  if (t.id === 'refreshLogs') { loadLogs().then(() => toast('日志已刷新')); return; }
  if (t.id === 'clearLogs') { clearLogs(); return; }
  if (t.id === 'downloadDiag') { downloadDiagnostics(); return; }
  if (t.id === 'accountBtn') { openAccount(); return; }
  if (t.id === 'refreshAcct') { loadAccount().then(() => toast('账号信息已刷新')); return; }
  if (t.id === 'loginBtn') { loginAndSave(); return; }
  if (t.dataset.mode) { selectMode(t.dataset.mode); return; }
  if (t.id === 'refreshFiles') { browse(S.cur); return; }
  if (t.id === 'refreshTasks') { loadTasks().then(() => toast('任务已刷新')); return; }
  if (t.id === 'refreshSpeed') { loadTasks().then(drawChart); return; }
  if (t.id === 'clearFinished') { clearFinished(); return; }
  if (t.id === 'newSyncBtn') { openSyncModal(null); return; }
  if (t.id === 'refreshSyncs') { loadSyncs().then(() => toast('同步任务已刷新')); return; }
  if (t.id === 'syncSave') { saveSync(); return; }
  if (t.dataset.syncRun) { syncOp(t.dataset.syncRun, 'run'); return; }
  if (t.dataset.syncEdit) { openSyncModal(S.syncs.find(x => x.id === t.dataset.syncEdit)); return; }
  if (t.dataset.syncToggle) { syncOp(t.dataset.syncToggle, 'toggle'); return; }
  if (t.dataset.syncDrop) { syncOp(t.dataset.syncDrop, 'drop'); return; }
  if (t.id === 'openShareBtn') { addShare(); return; }
  if (t.dataset.enter != null) { enterDir(t.dataset.enter); return; }
  if (t.dataset.dl != null) { downloadFile(t.dataset.dl); return; }
  if (t.dataset.crumb != null) { gotoCrumb(t.dataset.crumb); return; }
  if (t.dataset.act) { taskOp(t.dataset.id, t.dataset.act); return; }
  if (t.dataset.shareOpen != null) { openShare(Number(t.dataset.shareOpen)); return; }
  if (t.dataset.shareDrop != null) { dropShare(Number(t.dataset.shareDrop)); return; }
});

document.addEventListener('input', e => {
  if (e.target.id === 'searchInput') {
    S.filter = e.target.value;
    renderFiles();
  }
  if (e.target.id === 'logSearch') {
    clearTimeout(S.logDebounce);
    S.logDebounce = setTimeout(loadLogs, 250);
  }
});
document.addEventListener('change', e => {
  if (e.target.id === 'logLevel') loadLogs();
  if (e.target.id === 'tokenEnabled') syncTokenUI();
  if (e.target.id === 'prefDefaultTab') saveUiPrefs({defaultTab: e.target.value});
});

document.addEventListener('keydown', e => {
  if (e.key === 'Escape') { closeSettingsMenu(); closeSettings(); closeToken(); closeLogs(); closeAccount();
    ['syncModal', 'appearanceModal', 'syncDefaultsModal', 'infoModal'].forEach(id => $(id).classList.remove('show')); }
  if (e.key === 'Enter' && (e.target.id === 'shareLink' || e.target.id === 'sharePwd')) addShare();
});

(async function init() {
  applyTheme(S.prefs.theme);
  if (window.matchMedia) {
    matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => {
      if (S.prefs.theme === 'auto') applyTheme('auto');
    });
  }
  await loadVersion();
  try { await loadConfig(); } catch (e) { toast(e.message, true); }
  await refreshStatus();
  await loadAccount();
  try { await browse('root'); } catch (e) { /* 未登录时由 status 提示 */ }
  await loadTasks();
  const urlTab = new URLSearchParams(location.search).get('tab');
  const tab = urlTab || S.prefs.defaultTab;
  if (tab && ['browse', 'tasks', 'sync', 'speed', 'share'].includes(tab)) switchTab(tab, false);
  setInterval(() => {
    if (document.hidden) return;
    refreshStatus();
    loadAccount();
  }, 20000);
  setInterval(() => {
    if (document.hidden) return;
    loadTasks();
  }, 2500);
  setInterval(() => {
    if (document.hidden || S.tab !== 'speed') return;
    pushHistory();
    updateSpeed();
    drawChart();
  }, 2000);
  setInterval(() => {
    if (!document.hidden && S.tab === 'sync') loadSyncs();
  }, 8000);
  setInterval(() => {
    if (!document.hidden && S.tab === 'share') loadShares();
  }, 15000);
})();
