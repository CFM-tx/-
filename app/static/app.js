'use strict';

const S = {
  cfg: {}, cur: 'root', items: [], sel: new Set(), tasks: [], tab: 'browse',
  stack: [{id: 'root', name: '我的云盘'}],
};

function panelKey() { return localStorage.getItem('panelKey') || ''; }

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
    const k = prompt('面板密码（部署时设置的 PANEL_PASSWORD）');
    if (k) { localStorage.setItem('panelKey', k); return api(path, Object.assign({}, opts, {_retry: true})); }
  }
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(body.detail || body.message || ('HTTP ' + r.status));
  return body;
}

function fmtSize(n) {
  n = Number(n || 0);
  if (n <= 0) return '—';
  const u = ['B','KB','MB','GB','TB'];
  let i = 0; while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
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
  return isNaN(d) ? String(t).slice(0, 16).replace('T', ' ') : d.toLocaleString('zh-CN', {hour12: false});
}
function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }

let toastTimer = null;
function toast(msg, isErr) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.className = 'toast show' + (isErr ? ' err' : '');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.className = 'toast', isErr ? 5000 : 2500);
}

// ---------- 设置 ----------
function switchMode() {
  const mode = document.querySelector('input[name=mode]:checked').value;
  document.getElementById('modeAuth').hidden = mode !== 'authorization';
  document.getElementById('modeCookies').hidden = mode !== 'cookies';
}

async function loadConfig() {
  S.cfg = await api('/config');
  document.getElementById('cfgDownload').value = S.cfg.download_root || '';
  document.getElementById('cfgMaxTasks').value = S.cfg.max_tasks || 2;
  document.getElementById('cfgThreads').value = S.cfg.threads || 8;
  document.getElementById('cfgAuto').checked = S.cfg.auto_start !== false;
  document.getElementById('cfgAuth').placeholder = S.cfg.authorization_set
    ? '已保存授权串，留空表示不修改' : '粘贴 Basic 后面那段 base64';
  document.getElementById('cfgCookies').placeholder = S.cfg.mail_cookies_set
    ? '已保存 Cookie，留空表示不修改' : 'mail.10086.cn 的完整 Cookie';
  document.getElementById('cfgUser').value = S.cfg.username || '';
  if (S.cfg.authorization_set) document.querySelector('input[value=authorization]').checked = true;
  else if (S.cfg.mail_cookies_set) document.querySelector('input[value=cookies]').checked = true;
  const warn = document.getElementById('secWarn');
  if (warn) warn.hidden = S.cfg.panel_password_set !== false;
  switchMode();
}

async function loadVersion() {
  try {
    const v = await api('/version');
    const el = document.getElementById('verPill');
    if (el) { el.hidden = false; el.textContent = 'v' + v.version; el.title = 'Python ' + v.python; }
  } catch (e) { /* 老后端没有 /api/version 时忽略 */ }
}

function openSettings() { document.getElementById('settingsModal').classList.add('show'); loadConfig().catch(e => toast(e.message, true)); }
function closeSettings() { document.getElementById('settingsModal').classList.remove('show'); }

function downloadSettings() {
  return {
    download_root: document.getElementById('cfgDownload').value.trim() || '/downloads',
    max_tasks: Number(document.getElementById('cfgMaxTasks').value || 2),
    threads: Number(document.getElementById('cfgThreads').value || 8),
    auto_start: document.getElementById('cfgAuto').checked,
  };
}

async function saveOnly() {
  try {
    await api('/config', {method: 'POST', body: JSON.stringify(downloadSettings())});
    toast('下载设置已保存');
  } catch (e) { toast(e.message, true); }
}

async function loginAndSave() {
  const mode = document.querySelector('input[name=mode]:checked').value;
  const payload = Object.assign(downloadSettings(), {
    mode,
    authorization: document.getElementById('cfgAuth').value.trim(),
    mail_cookies: document.getElementById('cfgCookies').value.trim(),
    username: document.getElementById('cfgUser').value.trim(),
  });
  const st = document.getElementById('loginState');
  st.textContent = '正在验证…';
  try {
    await api('/config', {method: 'POST', body: JSON.stringify(downloadSettings())});
    const r = await api('/setup', {method: 'POST', body: JSON.stringify(payload)});
    if (!r.ok) { st.textContent = '失败：' + (r.message || ''); toast('登录失败：' + (r.message || ''), true); return; }
    st.textContent = '成功，账号 ' + r.account;
    toast('登录成功，读到 ' + r.root_items + ' 个根目录项目');
    document.getElementById('cfgAuth').value = '';
    document.getElementById('cfgCookies').value = '';
    closeSettings();
    await loadConfig();
    await refreshStatus();
    S.stack = [{id: 'root', name: '我的云盘'}];
    await browse('root');
  } catch (e) {
    st.textContent = '失败：' + e.message;
    toast(e.message, true);
  }
}

// ---------- 状态 ----------
async function refreshStatus() {
  try {
    const o = await api('/status');
    const dot = document.getElementById('olDot');
    dot.className = 'dot ' + (o.ready ? 'ok' : 'bad');
    document.getElementById('olState').textContent = o.ready ? '已登录' : '未登录';
    const pill = document.getElementById('acctPill');
    if (o.account) { pill.hidden = false; document.getElementById('acct').textContent = o.account; }
    else pill.hidden = true;
    document.getElementById('diskFree').textContent = o.disk ? fmtSize(o.disk.free) : '—';
  } catch (e) {
    document.getElementById('olDot').className = 'dot bad';
    document.getElementById('olState').textContent = '服务异常';
  }
}

// ---------- 浏览 ----------
async function browse(id) {
  const tbody = document.getElementById('fileBody');
  tbody.innerHTML = '<tr><td colspan="5" class="empty">读取中…</td></tr>';
  try {
    const r = await api('/browse?id=' + encodeURIComponent(id || 'root'));
    S.cur = r.id; S.items = r.items || []; S.sel.clear();
    document.getElementById('selCount').textContent = '已选 0 项';
    document.getElementById('selAll').checked = false;
    renderCrumb();
    renderFiles();
  } catch (e) {
    tbody.innerHTML = '<tr><td colspan="5" class="empty">' + esc(e.message) + '</td></tr>';
    toast(e.message, true);
  }
}

function renderCrumb() {
  const el = document.getElementById('crumb');
  el.innerHTML = S.stack.map((s, i) =>
    '<b data-i="' + i + '" onclick="gotoCrumb(' + i + ')">' + esc(s.name) + '</b>' +
    (i < S.stack.length - 1 ? '<span>/</span>' : '')
  ).join('');
}
function gotoCrumb(i) { if (i >= 0 && i < S.stack.length - 1) { S.stack = S.stack.slice(0, i + 1); browse(S.stack[i].id); } }
function reloadDir() { browse(S.cur); }
function navUp() {
  if (S.stack.length > 1) { S.stack.pop(); browse(S.stack[S.stack.length - 1].id); }
}

function renderFiles() {
  const tbody = document.getElementById('fileBody');
  if (!S.items.length) { tbody.innerHTML = '<tr><td colspan="5" class="empty">这个目录是空的</td></tr>'; return; }
  tbody.innerHTML = S.items.map((it, i) => {
    const dirTag = it.is_dir ? '<span class="tag">目录</span>' : '';
    return '<tr>' +
      '<td><input type="checkbox" data-i="' + i + '" ' + (it.is_dir ? 'disabled' : '') + ' onchange="toggleItem(' + i + ',this.checked)"></td>' +
      '<td><div class="fname"><span class="nm" title="' + esc(it.name) + '">' + esc(it.name) + '</span>' + dirTag + '</div></td>' +
      '<td class="muted">' + (it.is_dir ? '—' : fmtSize(it.size)) + '</td>' +
      '<td class="muted">' + fmtTime(it.modified) + '</td>' +
      '<td>' + (it.is_dir ? '<button class="sm" onclick="enterDir(' + i + ')">进入</button>' : '') + '</td></tr>';
  }).join('');
}

function enterDir(i) {
  const it = S.items[i];
  if (!it || !it.is_dir) return;
  S.stack.push({id: it.id, name: it.name});
  browse(it.id);
}
function toggleItem(i, on) { if (on) S.sel.add(i); else S.sel.delete(i); updateSelCount(); }
function toggleAll(on) {
  S.sel.clear();
  if (on) S.items.forEach((it, i) => { if (!it.is_dir) S.sel.add(i); });
  document.querySelectorAll('#fileBody input[type=checkbox]').forEach(cb => { if (!cb.disabled) cb.checked = on; });
  updateSelCount();
}
function updateSelCount() { document.getElementById('selCount').textContent = '已选 ' + S.sel.size + ' 项'; }

async function downloadSelected() {
  if (!S.sel.size) { toast('先勾选要下载的文件', true); return; }
  const files = Array.from(S.sel).map(i => ({
    file_id: S.items[i].id, name: S.items[i].name, size: S.items[i].size,
  }));
  try {
    const r = await api('/tasks', {method: 'POST', body: JSON.stringify({files})});
    toast('已加入 ' + r.tasks.length + ' 个任务');
    switchTab('tasks');
  } catch (e) { toast(e.message, true); }
}

// ---------- 任务 ----------
async function loadTasks() {
  try { S.tasks = await api('/tasks'); renderTasks(); } catch (e) { /* 静默 */ }
}

function renderTasks() {
  const tbody = document.getElementById('taskBody');
  const active = S.tasks.filter(t => ['queued','running','pausing','paused'].includes(t.status)).length;
  document.getElementById('activeCount').textContent = active ? '(' + active + ')' : '';
  document.getElementById('taskSummary').textContent = S.tasks.length
    ? '共 ' + S.tasks.length + ' 个任务，' + active + ' 个未完成' : '暂无任务';
  if (!S.tasks.length) { tbody.innerHTML = '<tr><td colspan="5" class="empty">还没有任务</td></tr>'; return; }
  tbody.innerHTML = S.tasks.map(t => {
    const pct = t.status === 'completed' ? 100 : (t.percent || 0);
    const eta = t.eta ? '剩 ' + fmtEta(t.eta) : '';
    return '<tr>' +
      '<td><div class="fname"><span class="nm" title="' + esc(t.name) + '">' + esc(t.name) + '</span></div>' +
        '<div class="muted" style="font-size:12px">' + fmtSize(t.loaded) + ' / ' + fmtSize(t.size) + (t.error ? ' · ' + esc(t.error) : '') + '</div></td>' +
      '<td><div class="bar"><i style="width:' + pct + '%"></i></div><div class="muted" style="font-size:12px">' + pct + '% ' + eta + '</div></td>' +
      '<td>' + fmtSpeed(t.speed) + '</td>' +
      '<td><span class="st ' + t.status + '">' + stLabel(t.status) + '</span></td>' +
      '<td><div class="acts">' + actions(t) + '</div></td></tr>';
  }).join('');
}

function stLabel(s) {
  return {queued:'排队中', running:'下载中', pausing:'暂停中', paused:'已暂停',
          completed:'已完成', failed:'失败', canceled:'已取消'}[s] || s;
}
function actions(t) {
  const id = t.id;
  let out = '';
  if (['running','queued'].includes(t.status)) out += '<button class="sm" onclick="taskOp(\'' + id + '\',\'pause\')">暂停</button>';
  if (['paused','failed','pausing'].includes(t.status)) out += '<button class="sm" onclick="taskOp(\'' + id + '\',\'resume\')">' + (t.status === 'failed' ? '重试' : '继续') + '</button>';
  if (['running','queued','paused','pausing','failed'].includes(t.status)) out += '<button class="sm danger" onclick="taskOp(\'' + id + '\',\'cancel\')">取消</button>';
  if (['completed','canceled'].includes(t.status)) out += '<button class="sm danger" onclick="taskOp(\'' + id + '\',\'delete\')">删除记录</button>';
  return out;
}
async function taskOp(id, action) {
  try { await api('/tasks/' + id + '/' + action, {method: 'POST'}); await loadTasks(); }
  catch (e) { toast(e.message, true); }
}
async function clearFinished() {
  try { await api('/tasks/clear-finished', {method: 'POST'}); await loadTasks(); }
  catch (e) { toast(e.message, true); }
}

// ---------- 分享 ----------
async function addShare() {
  const link = document.getElementById('shareLink').value.trim();
  if (!link) { toast('填个分享链接', true); return; }
  const password = document.getElementById('sharePwd').value.trim();
  toast('正在解析分享…');
  try {
    const r = await api('/share', {method: 'POST', body: JSON.stringify({link, password})});
    S.cur = r.id; S.items = r.items || []; S.sel.clear();
    S.stack = [{id: 'root', name: '我的云盘'}, {id: r.id, name: '分享'}];
    renderCrumb(); renderFiles();
    switchTab('browse');
    await loadShares();
    toast('解析成功，共 ' + r.items.length + ' 项');
  } catch (e) { toast(e.message, true); }
}

async function loadShares() {
  const tbody = document.getElementById('shareBody');
  try {
    const rows = await api('/shares');
    if (!rows.length) { tbody.innerHTML = '<tr><td colspan="2" class="empty">暂无记录</td></tr>'; return; }
    tbody.innerHTML = rows.map((s, i) =>
      '<tr><td class="muted" style="word-break:break-all">' + esc(s.link) + (s.has_password ? '　含提取码' : '') + '</td>' +
      '<td><button class="sm" onclick="openShare(' + i + ')">浏览</button> ' +
      '<button class="sm danger" onclick="dropShare(' + i + ')">删除</button></td></tr>').join('');
  } catch (e) { tbody.innerHTML = '<tr><td colspan="2" class="empty">' + esc(e.message) + '</td></tr>'; }
}
async function openShare(i) {
  try {
    const r = await api('/shares/' + i + '/open', {method: 'POST'});
    S.cur = r.id; S.items = r.items || [];
    S.stack = [{id: 'root', name: '我的云盘'}, {id: r.id, name: '分享'}];
    renderCrumb(); renderFiles(); switchTab('browse');
  } catch (e) { toast(e.message, true); }
}
async function dropShare(i) {
  try { await api('/shares?index=' + i, {method: 'DELETE'}); await loadShares(); }
  catch (e) { toast(e.message, true); }
}

// ---------- 框架 ----------
async function switchTab(tab) {
  S.tab = tab;
  document.querySelectorAll('.tab').forEach(t => t.classList.toggle('active', t.dataset.tab === tab));
  document.getElementById('tab-browse').hidden = tab !== 'browse';
  document.getElementById('tab-tasks').hidden = tab !== 'tasks';
  document.getElementById('tab-share').hidden = tab !== 'share';
  if (tab === 'tasks') await loadTasks();
  if (tab === 'share') await loadShares();
}

(async function init() {
  await loadVersion();
  try { await loadConfig(); } catch (e) { toast(e.message, true); }
  await refreshStatus();
  try { await browse('root'); } catch (e) { /* 未登录时由 status 提示 */ }
  await loadTasks();
  // 页面在后台时降频，低功耗 NAS 上少打接口
  setInterval(() => { if (!document.hidden) refreshStatus(); }, 20000);
  setInterval(() => { if (!document.hidden) loadTasks(); }, 2000);
  setInterval(() => { if (!document.hidden && S.tab === 'share') loadShares(); }, 15000);
})();
