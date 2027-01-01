/* VideoDownload WebUI —— 原生 JS，无前端框架依赖 */

const app = document.getElementById('app');
let pollTimer = null;
let platformsCache = [];
let currentPlatform = '';
let loginState = { loggedIn: false, username: '', avatar: null };

/* ---------------- 工具 ---------------- */

async function api(path, options) {
  const res = await fetch(path, options);
  if (!res.ok) {
    let msg = `HTTP ${res.status}`;
    try {
      const body = await res.json();
      if (body && body.error) msg = body.error;
    } catch (_) { /* 忽略非 JSON 响应 */ }
    throw new Error(msg);
  }
  return res.json();
}

function esc(text) {
  return String(text == null ? '' : text).replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}

function fmtDuration(seconds) {
  if (typeof seconds !== 'number' || !isFinite(seconds)) return '';
  const s = Math.round(seconds);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  const pad = (n) => String(n).padStart(2, '0');
  return h > 0 ? `${h}:${pad(m)}:${pad(sec)}` : `${m}:${pad(sec)}`;
}

function fmtBytes(n) {
  if (!n) return '';
  const units = ['B', 'KB', 'MB', 'GB'];
  let i = 0;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

function upInitial(name) {
  return (name || '?').trim().slice(0, 1).toUpperCase();
}

/* 清晰度徽章：优先显示 1080P60 这类标签，完整信息放进 title */
function qualityBadge(v) {
  if (!v.quality && !v.resolution) return '';
  const tip = [v.resolution, v.codec, v.fps ? v.fps + 'fps' : '']
    .filter(Boolean).join(' · ');
  const label = v.quality || v.resolution;
  return `<span class="badge" title="${esc(tip)}">${esc(label)}</span>`;
}

/* 原视频状态徽章：仅当检测到原视频已失效时显示 */
function sourceBadge(v) {
  if (!v.sourceStatus || v.sourceStatus === '正常') return '';
  const label = v.sourceStatus === '需登录' ? '原视频需登录' : '原视频已删除';
  return `<span class="badge warn" title="B 站上的原视频已失效，本地文件仍可播放">${esc(label)}</span>`;
}

function clearPoll() {
  if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
}

/* ---------------- 右上角用户区 ---------------- */

async function refreshUserArea() {
  const area = document.getElementById('user-area');
  if (!area) return;
  try {
    loginState = await api('/api/login/status');
  } catch (_) {
    loginState = { loggedIn: false, username: '', avatar: null };
  }
  renderUserArea();
}

function renderUserArea() {
  const area = document.getElementById('user-area');
  if (!area) return;
  if (!loginState.loggedIn) {
    area.innerHTML = '<button class="ghost" id="login-btn" type="button">登录</button>';
    document.getElementById('login-btn')?.addEventListener('click', () => {
      history.pushState({}, '', '/login');
      route();
    });
    return;
  }

  const name = loginState.username || '已登录';
  const initial = esc(upInitial(name));
  area.innerHTML = `
    <div class="user-menu">
      <button class="user-trigger" type="button" id="user-trigger">
        ${loginState.avatar
          ? `<img class="user-avatar" src="/api/login/avatar" alt="">`
          : `<span class="user-avatar fallback">${initial}</span>`}
        <span class="user-name">${esc(name)}</span>
        <span class="user-caret">▾</span>
      </button>
      <div class="user-dropdown" id="user-dropdown">
        <a href="/settings">⚙ 设置</a>
        <button type="button" id="user-logout">↩ 退出登录</button>
      </div>
    </div>`;

  const trigger = document.getElementById('user-trigger');
  const dropdown = document.getElementById('user-dropdown');
  trigger?.addEventListener('click', (event) => {
    event.stopPropagation();
    dropdown?.classList.toggle('open');
  });
  document.addEventListener('click', () => dropdown?.classList.remove('open'), { once: true });
  document.getElementById('user-logout')?.addEventListener('click', async () => {
    try {
      await api('/api/login/logout', { method: 'POST' });
    } catch (_) { /* 忽略退出失败 */ }
    refreshUserArea();
  });
}

/* ---------------- 平台页签 ---------------- */

async function loadPlatforms() {
  if (platformsCache.length) return platformsCache;
  try {
    const data = await api('/api/platforms');
    platformsCache = data.platforms || [];
  } catch (_) {
    platformsCache = [];
  }
  return platformsCache;
}

function platformTabs(active) {
  if (!platformsCache.length) return '';
  return `
    <div class="platform-tabs">
      ${platformsCache.map((p) => {
        const cls = p.id === active ? 'active' : '';
        const dis = p.enabled === false ? ' disabled' : '';
        const tip = p.implemented ? '' : '（暂未接入）';
        const style = p.color ? ` style="--tab-color:${esc(p.color)}"` : '';
        return `<a class="platform-tab ${cls}${dis}" href="/p/${encodeURIComponent(p.id)}"${style}>${esc(p.name)}${tip}</a>`;
      }).join('')}
    </div>`;
}

/* ---------------- 视图：up主列表（一级页面） ---------------- */

function upAvatarHtml(uploader, platform) {
  const plat = uploader.platform || platform || '';
  const name = uploader.name || '';
  const initial = esc(upInitial(name));
  if (uploader.hasAvatar) {
    const url = `/media/avatar/up/${encodeURIComponent(plat)}/${encodeURIComponent(name)}`;
    return `<img class="up-avatar up-avatar-img" src="${url}" alt="" loading="lazy"
                   onerror="this.outerHTML='<div class=\'up-avatar\'>${initial}</div>'">`;
  }
  return `<div class="up-avatar">${initial}</div>`;
}

async function renderLibrary(platform) {
  const list = await loadPlatforms();
  const active = platform || (list.find((p) => p.enabled !== false) || list[0] || {}).id || '';
  currentPlatform = active;
  const tabs = platformTabs(active);

  app.innerHTML = '<div class="loading">加载中…</div>';
  let data;
  try {
    data = await api(`/api/library?platform=${encodeURIComponent(active)}`);
  } catch (err) {
    app.innerHTML = `${tabs}<div class="empty"><div class="big">⚠️</div>加载失败：${esc(err.message)}</div>`;
    return;
  }

  const uploaders = data.uploaders || [];
  if (!uploaders.length) {
    app.innerHTML = `
      ${tabs}
      <div class="empty">
        <div class="big">🎬</div>
        <p>该平台还没有视频。</p>
        <p><a class="btn-link" href="/download">去下载一个 →</a></p>
      </div>`;
    return;
  }

  const total = uploaders.reduce((sum, u) => sum + u.videoCount, 0);
  const title = (list.find((p) => p.id === active) || {}).name || '视频库';
  app.innerHTML = `
    ${tabs}
    <div class="page-head">
      <h1>${esc(title)}</h1>
      <span class="sub">${uploaders.length} 位 up 主 · ${total} 个视频</span>
    </div>
    <div class="grid">
      ${uploaders.map((u) => `
        <a class="card up-card" href="/p/${encodeURIComponent(u.platform || active)}/u/${encodeURIComponent(u.name)}">
          <div class="card-body">
            <div class="up-head">
              ${upAvatarHtml(u, active)}
              <div>
                <div class="up-name">${esc(u.name)}</div>
                <div class="up-count">${u.videoCount} 个视频</div>
              </div>
            </div>
          </div>
        </a>`).join('')}
    </div>`;
}

/* ---------------- 视图：up主详情（视频列表） ---------------- */

async function renderUploader(name, platform) {
  await loadPlatforms();
  const plat = platform || currentPlatform;
  app.innerHTML = '<div class="loading">加载中…</div>';
  let data;
  try {
    const qs = plat ? `?platform=${encodeURIComponent(plat)}` : '';
    data = await api(`/api/uploaders/${encodeURIComponent(name)}${qs}`);
  } catch (err) {
    app.innerHTML = `
      <div class="empty">
        <div class="big">🔍</div>
        <p>${esc(err.message)}</p>
        <p><a class="btn-link" href="/">← 返回视频库</a></p>
      </div>`;
    return;
  }

  const videos = data.videos || [];
  const backHref = data.platform ? `/p/${encodeURIComponent(data.platform)}` : '/';
  app.innerHTML = `
    <div class="page-head">
      <a class="back" href="${esc(backHref)}">← 视频库</a>
      ${upAvatarHtml(data, data.platform || plat)}
      <h1>${esc(data.name)}</h1>
      <span class="sub">${videos.length} 个视频${data.uid ? ' · uid ' + esc(data.uid) : ''}</span>
    </div>
    ${videos.length ? `<div class="grid">${videos.map(videoCard).join('')}</div>`
      : '<div class="empty"><div class="big">📭</div>该 up 主下还没有视频</div>'}`;
}

function videoCard(v) {
  const dur = fmtDuration(v.duration);
  const cover = v.hasCover
    ? `<img src="/media/cover/${encodeURIComponent(v.bvid)}" alt="${esc(v.title)}" loading="lazy">`
    : '<div class="ph">🎞️</div>';
  return `
    <div class="card">
      <a class="card-main" href="/v/${encodeURIComponent(v.bvid)}">
        <div class="thumb">
          ${cover}
          ${dur ? `<span class="dur">${dur}</span>` : ''}
        </div>
        <div class="card-body">
          <div class="card-title">${esc(v.title)}</div>
          ${v.description ? `<div class="card-desc">${esc(v.description)}</div>` : ''}
          <div class="card-meta">
            ${qualityBadge(v)}
            ${sourceBadge(v)}
            ${v.updatedAt ? `<span class="meta-time">${esc(v.updatedAt)}</span>` : ''}
            ${v.hasVideo ? '' : ' <span style="color:var(--err)">（无视频文件）</span>'}
          </div>
        </div>
      </a>
      <button class="icon-btn card-del" type="button" title="删除到回收站"
              data-delete-bvid="${esc(v.bvid)}" data-delete-title="${esc(v.title)}">🗑</button>
    </div>`;
}

/* ---------------- 视图：播放页 ---------------- */

async function renderVideo(bvid) {
  app.innerHTML = '<div class="loading">加载中…</div>';
  let data;
  try {
    data = await api(`/api/videos/${encodeURIComponent(bvid)}`);
  } catch (err) {
    app.innerHTML = `
      <div class="empty">
        <div class="big">🔍</div>
        <p>${esc(err.message)}</p>
        <p><a class="btn-link" href="/">← 返回视频库</a></p>
      </div>`;
    return;
  }

  const dur = fmtDuration(data.duration);
  app.innerHTML = `
    <div class="page-head">
      <a class="back" href="/p/${encodeURIComponent(data.uploader.platform || currentPlatform)}/u/${encodeURIComponent(data.uploader.name)}">← ${esc(data.uploader.name)}</a>
      <button class="ghost small danger" type="button" style="margin-left:auto"
              data-delete-bvid="${esc(data.bvid)}" data-delete-title="${esc(data.title)}">删除到回收站</button>
    </div>
    <div class="player-wrap">
      <video controls preload="metadata"
             poster="/media/cover/${encodeURIComponent(data.bvid)}"
             src="/media/video/${encodeURIComponent(data.bvid)}"></video>
    </div>
    <h2 class="video-title">${esc(data.title)}</h2>
    <div class="video-meta">
      ${qualityBadge(data)}
      ${sourceBadge(data)}
      ${esc(data.bvid)}${dur ? ' · ' + dur : ''}${data.updatedAt ? ' · ' + esc(data.updatedAt) : ''}
    </div>
    <div class="video-desc">
      <div class="desc-head">视频简介</div>
      ${data.description ? esc(data.description) : '<span style="color:var(--muted)">暂无简介</span>'}
    </div>`;
}

/* ---------------- 视图：下载页 ---------------- */

let pendingItems = [];
let libraryMeta = {};

function setDownloadStatus(text, isError) {
  const box = document.getElementById('download-status');
  if (!box) return;
  if (!text) { box.innerHTML = ''; return; }
  box.innerHTML = `<div class="notice${isError ? ' err' : ''}">${esc(text)}</div>`;
}

function renderDownload() {
  pendingItems = [];
  app.innerHTML = `
    <div class="page-head"><h1>下载视频</h1><span class="sub">支持 BV 号、视频链接、b23.tv 短链，可一次多个</span></div>
    <div class="panel wide">
      <div class="input-area">
        <textarea id="link-input" rows="4" spellcheck="false"
          placeholder="粘贴视频链接或 BV 号，可一次多个（空格/逗号/换行分隔）&#10;例如：https://www.bilibili.com/video/BV1dfJk6hEjX&#10;或：BV12YhW6dEXm BV1dfJk6hEjX"></textarea>
        <div class="input-actions">
          <button class="primary" type="button" id="parse-btn">解析并添加</button>
          <button class="ghost" type="button" id="submit-btn">开始下载</button>
        </div>
      </div>

      <div class="pick-row">
        <select id="pick-select">
          <option value="">— 从已有视频库中选择 —</option>
        </select>
        <button class="ghost" type="button" id="pick-btn">加入待下载</button>
      </div>

      <p class="hint">解析后可以逐个选择清晰度；可用清晰度取决于当前 B 站登录状态（大会员可下 1080P60 / 4K）。</p>
      <div id="download-status"></div>
    </div>

    <div class="page-head" style="margin-top:28px">
      <h1 style="font-size:18px">待下载</h1>
      <span class="sub" id="pending-summary"></span>
    </div>
    <div id="pending-list" class="pending-list"></div>

    <div class="page-head" style="margin-top:28px">
      <h1 style="font-size:18px">下载队列</h1>
      <span class="sub" id="queue-summary"></span>
    </div>
    <div id="task-list" class="task-list">
      <div class="loading">加载中…</div>
    </div>`;

  const input = document.getElementById('link-input');
  document.getElementById('parse-btn').addEventListener('click', handleParse);
  document.getElementById('submit-btn').addEventListener('click', handleSubmitDownloads);
  document.getElementById('pick-btn').addEventListener('click', () => {
    const select = document.getElementById('pick-select');
    if (select && select.value) addPending([select.value]);
  });

  const pendingList = document.getElementById('pending-list');
  pendingList.addEventListener('change', (event) => {
    const select = event.target.closest('select[data-bvid]');
    if (!select) return;
    const item = pendingItems.find((it) => it.bvid === select.dataset.bvid);
    if (!item) return;
    item.formatId = select.value;
    item.quality = select.selectedOptions[0]?.dataset.quality || '';
  });
  pendingList.addEventListener('click', (event) => {
    const retry = event.target.closest('[data-retry-bvid]');
    if (retry) {
      const item = pendingItems.find((it) => it.bvid === retry.dataset.retryBvid);
      if (item) loadFormats(item);
      return;
    }
    const remove = event.target.closest('[data-remove-bvid]');
    if (remove) {
      pendingItems = pendingItems.filter((it) => it.bvid !== remove.dataset.removeBvid);
      renderPending();
    }
  });
  input.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) handleParse();
  });

  renderPending();
  // 下拉框内容来自视频库，方便重新下载（例如换了 cookie 后想要更高画质）
  loadPickerOptions();
  refreshTasks();
  startTaskPolling();
}

async function handleParse() {
  const input = document.getElementById('link-input');
  if (!input) return;
  const text = input.value.trim();
  if (!text) { input.focus(); return; }
  setDownloadStatus('正在解析…', false);
  try {
    const result = await api('/api/parse', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text }),
    });
    const bvids = (result.items || []).map((it) => it.bvid);
    const unresolved = result.unresolved || [];
    addPending(bvids);
    if (unresolved.length) {
      setDownloadStatus(`已添加 ${bvids.length} 个；以下短链解析失败：${unresolved.map((u) => u.url).join(', ')}`, true);
    } else {
      setDownloadStatus(`已添加 ${bvids.length} 个视频，请选择清晰度后开始下载`, false);
    }
    input.value = '';
  } catch (err) {
    setDownloadStatus(`解析失败：${err.message}`, true);
  }
}

function addPending(bvids) {
  let added = false;
  for (const bvid of bvids || []) {
    if (!bvid || pendingItems.some((it) => it.bvid === bvid)) continue;
    const meta = libraryMeta[bvid];
    pendingItems.push({
      bvid, formatId: '', quality: '',
      title: meta?.title || '', uploader: meta?.uploader || '',
      formats: null, loading: false, error: '',
    });
    added = true;
  }
  if (!added) return;
  renderPending();
  for (const item of pendingItems) {
    if (item.formats === null && !item.loading && !item.error) loadFormats(item);
  }
}

async function loadFormats(item) {
  item.loading = true;
  item.error = '';
  item.sourceUnavailable = false;
  renderPending();
  try {
    const data = await api(`/api/formats/${encodeURIComponent(item.bvid)}`);
    if (data.sourceUnavailable) {
      item.sourceUnavailable = true;
      item.error = data.error || '原视频已在 B 站失效（可能已被删除）';
      item.formats = null;
      const meta = libraryMeta[item.bvid];
      if (!item.title && meta) item.title = meta.title || '';
      if (!item.uploader && meta) item.uploader = meta.uploader || '';
      item.loading = false;
      renderPending();
      return;
    }
    item.formats = data.formats || [];
    item.title = data.title || '';
    item.uploader = data.uploader || '';
  } catch (err) {
    item.error = err.message;
    item.formats = null;
    const meta = libraryMeta[item.bvid];
    if (!item.title && meta) item.title = meta.title || '';
    if (!item.uploader && meta) item.uploader = meta.uploader || '';
  }
  item.loading = false;
  renderPending();
}

function renderPending() {
  const list = document.getElementById('pending-list');
  const summary = document.getElementById('pending-summary');
  if (!list) return;
  if (summary) summary.textContent = pendingItems.length ? `${pendingItems.length} 个视频待下载` : '';
  if (!pendingItems.length) {
    list.innerHTML = '<div class="empty small">还没有待下载视频，先在上面粘贴链接或 BV 号并点击「解析并添加」</div>';
    return;
  }
  list.innerHTML = pendingItems.map(pendingRow).join('');
}

function pendingRow(it) {
  let ctrl;
  if (it.loading) {
    ctrl = '<span class="pending-hint">正在查询清晰度…</span>';
  } else if (it.error) {
    ctrl = `<span class="pending-hint err">${esc(it.error)}</span>`
      + `<button class="ghost small" type="button" data-retry-bvid="${esc(it.bvid)}">重试</button>`;
  } else {
    const options = ['<option value="">最高可用</option>'];
    for (const f of it.formats || []) {
      const label = `${f.label}${f.codec ? ' · ' + f.codec : ''}`;
      const selected = it.formatId === f.formatId ? ' selected' : '';
      options.push(`<option value="${esc(f.formatId)}" data-quality="${esc(f.label)}"${selected}>${esc(label)}</option>`);
    }
    const disabled = (it.formats || []).length ? '' : ' disabled';
    ctrl = `<select class="quality-select" data-bvid="${esc(it.bvid)}"${disabled}>${options.join('')}</select>`;
  }
  return `
    <div class="pending-item">
      <div class="pending-main">
        <div class="pending-title">${esc(it.title || it.bvid)}</div>
        <div class="pending-sub">${esc(it.bvid)}${it.uploader ? ' · ' + esc(it.uploader) : ''}</div>
      </div>
      <div class="pending-ctrl">
        ${ctrl}
        <button class="ghost small" type="button" data-remove-bvid="${esc(it.bvid)}">移除</button>
      </div>
    </div>`;
}

async function handleSubmitDownloads() {
  const button = document.getElementById('submit-btn');
  if (!pendingItems.length) {
    setDownloadStatus('请先解析并添加视频', true);
    return;
  }
  const unavailable = pendingItems.filter((it) => it.sourceUnavailable);
  const usable = pendingItems.filter((it) => !it.sourceUnavailable);
  if (!usable.length) {
    setDownloadStatus('待下载列表里的视频都已在 B 站失效，无法下载', true);
    return;
  }
  const items = usable.map((it) => ({
    bvid: it.bvid,
    formatId: it.formatId || '',
    quality: it.quality || '',
    title: it.title || '',
    uploader: it.uploader || '',
  }));
  if (button) button.disabled = true;
  setDownloadStatus(
    unavailable.length
      ? `正在提交 ${items.length} 个下载任务（已跳过 ${unavailable.length} 个失效视频）…`
      : `正在提交 ${items.length} 个下载任务…`,
    unavailable.length > 0,
  );
  try {
    const result = await api('/api/download', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ items }),
    });
    pendingItems = unavailable;
    renderPending();
    const invalid = result.invalid || [];
    setDownloadStatus(
      invalid.length
        ? `已提交 ${(result.tasks || []).length} 个任务；忽略无效项：${invalid.join(', ')}`
        : `已提交 ${(result.tasks || []).length} 个下载任务`,
      invalid.length > 0,
    );
    await refreshTasks();
  } catch (err) {
    setDownloadStatus(`提交失败：${err.message}`, true);
  } finally {
    if (button) button.disabled = false;
  }
}

async function loadPickerOptions() {
  const select = document.getElementById('pick-select');
  if (!select) return;
  try {
    const data = await api('/api/library');
    const groups = data.uploaders || [];
    libraryMeta = {};
    let html = '<option value="">— 从已有视频库中选择 —</option>';
    for (const u of groups) {
      const videos = u.videos || [];
      if (!videos.length) continue;
      html += `<optgroup label="${esc(u.name)}">`;
      for (const v of videos) {
        libraryMeta[v.bvid] = { title: v.title || '', uploader: u.name || '' };
        const tag = v.quality ? ` · ${v.quality}` : '';
        html += `<option value="${esc(v.bvid)}">${esc(v.title.slice(0, 40))}${esc(tag)}</option>`;
      }
      html += '</optgroup>';
    }
    select.innerHTML = html;
  } catch (err) {
    select.innerHTML = '<option value="">（视频库加载失败）</option>';
  }
}

async function refreshTasks() {
  const list = document.getElementById('task-list');
  if (!list) return;
  let tasks;
  try {
    const data = await api('/api/downloads');
    tasks = data.tasks || [];
  } catch (err) {
    list.innerHTML = `<div class="notice err">加载队列失败：${esc(err.message)}</div>`;
    return;
  }

  const summary = document.getElementById('queue-summary');
  if (summary) {
    const running = tasks.filter((t) => t.status === 'running' || t.status === 'pending').length;
    summary.textContent = tasks.length
      ? `${tasks.length} 个任务 · ${running} 个进行中`
      : '';
  }

  if (!tasks.length) {
    list.innerHTML = '<div class="empty small"><div class="big">📭</div>队列里还没有任务</div>';
    return;
  }
  list.innerHTML = tasks.map(taskRow).join('');
}

function taskRow(t) {
  const pct = Math.max(0, Math.min(100, t.percent || 0));
  const phase = t.phase || '';
  const parts = [];
  if (t.total) parts.push(`${fmtBytes(t.downloaded)} / ${fmtBytes(t.total)}`);
  if (t.speed) parts.push(`${fmtBytes(t.speed)}/s`);
  if (t.eta != null && t.eta >= 0) parts.push(`剩余 ${fmtEta(t.eta)}`);

  const link = t.status === 'success'
    ? `<a class="btn-link" href="/v/${encodeURIComponent(t.bvid)}">前往播放页 →</a>`
    : '';

  const err = t.error ? `<div class="task-err">${esc(t.error)}</div>` : '';

  return `
    <div class="task ${esc(t.status)}">
      <div class="task-head">
        <span class="dot ${esc(t.status)}"></span>
        <span class="task-title">${esc(t.title || t.bvid)}</span>
        <span class="task-bvid">${esc(t.bvid)}</span>
        ${t.quality ? `<span class="badge">${esc(t.quality)}</span>` : ''}
        ${t.uploader ? `<span class="task-up">${esc(t.uploader)}</span>` : ''}
        <span class="task-phase">${esc(phase)}</span>
      </div>
      <div class="bar"><div class="bar-fill" style="width:${pct}%"></div></div>
      <div class="task-foot">
        <span>${pct.toFixed(1)}%</span>
        <span class="task-detail">${esc(parts.join(' · '))}</span>
        ${link}
      </div>
      ${err}
    </div>`;
}

function fmtEta(seconds) {
  const s = Math.round(seconds);
  if (s < 60) return `${s} 秒`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m} 分 ${s % 60} 秒`;
  return `${Math.floor(m / 60)} 小时 ${m % 60} 分`;
}

function startTaskPolling() {
  clearPoll();
  pollTimer = setInterval(() => {
    if (!document.getElementById('task-list')) { clearPoll(); return; }
    refreshTasks();
  }, 1200);
}

/* ---------------- 视图：扫码登录 ---------------- */

function renderLogin() {
  app.innerHTML = `
    <div class="page-head"><h1>扫码登录</h1><span class="sub">登录后可下载大会员画质（1080P60 / 4K）</span></div>
    <div class="panel login-panel">
      <div id="login-status" class="login-status">正在检查登录状态…</div>
      <div id="qr-wrap" class="qr-wrap">
        <div id="qr-box" class="qr-box"></div>
        <div class="qr-tip" id="qr-tip">请使用 B 站客户端扫码</div>
        <button class="ghost" type="button" id="qr-refresh">刷新二维码</button>
      </div>
    </div>`;

  document.getElementById('qr-refresh')?.addEventListener('click', loadQrcode);
  checkLoginStatus();
}

async function checkLoginStatus() {
  const box = document.getElementById('login-status');
  if (!box) return;
  try {
    const status = await api('/api/login/status');
    if (status.loggedIn) {
      box.innerHTML = `
        <span class="dot success"></span> 已登录：<strong>${esc(status.username || '未知用户')}</strong>
        <button class="ghost small" id="logout-btn" type="button">退出登录</button>`;
      document.getElementById('logout-btn')?.addEventListener('click', async () => {
        await api('/api/login/logout', { method: 'POST' });
        renderLogin();
      });
      return;
    }
    box.innerHTML = '<span class="dot"></span> 未登录';
  } catch (err) {
    box.innerHTML = `<span class="dot failed"></span> 状态查询失败：${esc(err.message)}`;
  }
  loadQrcode();
}

async function loadQrcode() {
  const qrBox = document.getElementById('qr-box');
  const tip = document.getElementById('qr-tip');
  if (!qrBox) return;

  qrBox.innerHTML = '<div class="loading">正在获取二维码…</div>';
  tip.textContent = '请使用 B 站客户端扫码';
  tip.classList.remove('err');

  let data;
  try {
    data = await api('/api/login/qrcode');
  } catch (err) {
    qrBox.innerHTML = `<div class="notice err">${esc(err.message)}</div>`;
    return;
  }

  qrBox.innerHTML = data.svg;
  pollLogin(data.sessionId);
}

function pollLogin(sessionId) {
  clearPoll();
  const tip = document.getElementById('qr-tip');
  if (!tip) return;

  pollTimer = setInterval(async () => {
    let result;
    try {
      result = await api(`/api/login/poll?session=${encodeURIComponent(sessionId)}`);
    } catch (err) {
      clearPoll();
      tip.textContent = `查询失败：${err.message}`;
      tip.classList.add('err');
      return;
    }

    if (result.loggedIn) {
      clearPoll();
      tip.textContent = `✅ 登录成功：${result.username || '登录态已保存'}`;
      tip.classList.remove('err');
      checkLoginStatus();
      return;
    }
    if (result.code === 86038) {   // 二维码已过期
      clearPoll();
      tip.textContent = '二维码已过期，正在刷新…';
      setTimeout(loadQrcode, 800);
      return;
    }
    tip.textContent = result.message || '等待扫码…';
  }, 2000);
}

/* ---------------- 视图：回收站 ---------------- */

async function renderTrash() {
  app.innerHTML = '<div class="loading">加载中…</div>';
  let data;
  try {
    data = await api('/api/trash');
  } catch (err) {
    app.innerHTML = `<div class="empty"><div class="big">⚠️</div>加载失败：${esc(err.message)}</div>`;
    return;
  }

  const items = data.items || [];
  const retention = data.retentionDays || 0;
  const totalText = fmtBytes(data.totalSize) || '0 B';
  app.innerHTML = `
    <div class="page-head">
      <h1>回收站</h1>
      <span class="sub">${items.length} 个视频 · ${esc(totalText)}</span>
      ${items.length ? '<button class="ghost danger" type="button" style="margin-left:auto" data-empty-trash>清空回收站</button>' : ''}
    </div>
    <p class="hint" style="margin-top:-10px;margin-bottom:18px">${
      retention > 0
        ? `已开启自动清理：保留 ${retention} 天，到期自动永久删除`
        : '自动清理未开启（仅手动清理）'
    }</p>
    ${items.length
      ? `<div class="trash-list">${items.map(trashRow).join('')}</div>`
      : '<div class="empty"><div class="big">🗑️</div>回收站是空的</div>'}`;
}

function trashRow(it) {
  const cover = it.hasCover
    ? `<img src="/media/trash/${encodeURIComponent(it.id)}/cover" alt="" loading="lazy">`
    : '<div class="ph">🎞️</div>';
  return `
    <div class="trash-item">
      <div class="trash-cover">${cover}</div>
      <div class="trash-body">
        <div class="trash-title">${esc(it.title)}</div>
        <div class="trash-meta">
          ${qualityBadge(it)}
          <span>${esc(it.bvid)}</span>
          ${it.uploader ? `<span>up：${esc(it.uploader)}</span>` : ''}
          <span>删除于 ${esc(it.deletedAt)}</span>
          <span>${esc(fmtBytes(it.size) || '0 B')}</span>
        </div>
      </div>
      <div class="trash-actions">
        <button class="ghost small" type="button" data-restore-id="${esc(it.id)}">恢复</button>
        <button class="ghost small danger" type="button" data-purge-id="${esc(it.id)}">彻底删除</button>
      </div>
    </div>`;
}

/* ---------------- 视图：设置 ---------------- */

function platformRowHtml(pl) {
  return `
    <div class="platform-row platform-row-line">
      <input type="text" data-pf="id" placeholder="id" value="${esc(pl.id || '')}">
      <input type="text" data-pf="name" placeholder="显示名" value="${esc(pl.name || '')}">
      <input type="text" data-pf="color" placeholder="#颜色" value="${esc(pl.color || '')}">
      <label class="platform-row-enabled"><input type="checkbox" data-pf="enabled"${pl.enabled ? ' checked' : ''}> 启用</label>
    </div>`;
}

function platformRowsHtml() {
  const list = window.__platformsCache || [];
  if (!list.length) return '<p class="hint">当前没有平台配置。</p>';
  return list.map(platformRowHtml).join('');
}

async function renderSettings() {
  app.innerHTML = '<div class="loading">加载中…</div>';
  let data;
  try {
    data = await api('/api/config');
    window.__platformsCache = (data.config || {}).platforms?.list || [];
  } catch (err) {
    app.innerHTML = `<div class="empty"><div class="big">⚠️</div>加载失败：${esc(err.message)}</div>`;
    return;
  }

  const c = data.config || {};
  const val = (section, key, fallback = '') => {
    const s = c[section] || {};
    return s[key] ?? fallback;
  };

  app.innerHTML = `
    <div class="page-head"><h1>设置</h1><span class="sub">保存到项目根目录的 config.json</span></div>
    <form class="panel wide settings-form" id="settings-form">
      <fieldset>
        <legend>ffmpeg</legend>
        <label>可执行文件目录<input type="text" name="ffmpeg.dir" value="${esc(val('ffmpeg', 'dir'))}"></label>
        <label>直接指定 ffmpeg 路径（留空则用上面的目录）<input type="text" name="ffmpeg.path" value="${esc(val('ffmpeg', 'path'))}"></label>
      </fieldset>
      <fieldset>
        <legend>下载</legend>
        <label>视频保存目录<input type="text" name="download.dir" value="${esc(val('download', 'dir'))}"></label>
        <label>Cookie 文件<input type="text" name="cookie.file" value="${esc(val('cookie', 'file'))}"></label>
      </fieldset>
      <fieldset>
        <legend>回收站</legend>
        <label>回收站目录<input type="text" name="trash.dir" value="${esc(val('trash', 'dir'))}"></label>
        <label>自动清理保留天数（0 = 关闭，仅手动清理）<input type="number" name="trash.retention_days" min="0" step="1" value="${esc(val('trash', 'retention_days', 0))}"></label>
      </fieldset>
      <fieldset>
        <legend>平台分类</legend>
        <div id="platform-rows">${platformRowsHtml()}</div>
        <button class="ghost small" type="button" id="platform-add">+ 添加平台</button>
        <p class="hint">平台 id 用作目录名（downloads/&lt;平台&gt;/），只能是小写字母、数字、- 和 _；
          未接入下载的平台会标注「暂未接入」。</p>
      </fieldset>
      <fieldset>
        <legend>服务</legend>
        <label>监听地址<input type="text" name="server.host" value="${esc(val('server', 'host'))}"></label>
        <label>端口<input type="number" name="server.port" min="1" max="65535" value="${esc(val('server', 'port', 8000))}"></label>
      </fieldset>
      <p class="hint">路径均相对项目根目录解析；修改监听地址/端口后需重启服务才生效。</p>
      <div class="input-actions">
        <button class="primary" type="submit" id="settings-save">保存配置</button>
      </div>
      <div id="settings-status"></div>
    </form>`;

  const form = document.getElementById('settings-form');
  const statusBox = document.getElementById('settings-status');
  document.getElementById('platform-add')?.addEventListener('click', () => {
    const rows = document.getElementById('platform-rows');
    const holder = document.createElement('div');
    holder.innerHTML = platformRowHtml({ id: '', name: '', color: '', enabled: true });
    const row = holder.firstElementChild || holder;
    rows.appendChild(row);
  });

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const config = {};
    for (const el of form.querySelectorAll('input[name]')) {
      const [section, key] = el.name.split('.');
      if (!config[section]) config[section] = {};
      config[section][key] = el.value;
    }

    // 平台分类单独收集（每行：id / 显示名 / 颜色 / 是否启用）
    const platforms = [];
    for (const row of form.querySelectorAll('.platform-row')) {
      const pid = row.querySelector('[data-pf="id"]')?.value.trim() || '';
      if (!pid) continue;
      platforms.push({
        id: pid,
        name: row.querySelector('[data-pf="name"]')?.value.trim() || pid,
        color: row.querySelector('[data-pf="color"]')?.value.trim() || '',
        enabled: !!row.querySelector('[data-pf="enabled"]')?.checked,
      });
    }
    config.platforms = { list: platforms };
    const button = document.getElementById('settings-save');
    if (button) button.disabled = true;
    try {
      await api('/api/config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ config }),
      });
      statusBox.innerHTML = '<div class="notice">已保存</div>';
    } catch (err) {
      statusBox.innerHTML = `<div class="notice err">保存失败：${esc(err.message)}</div>`;
    } finally {
      if (button) button.disabled = false;
    }
  });
}

/* ---------------- 路由 ---------------- */

function route() {
  clearPoll();
  const path = location.pathname;

  const activeRoute = {
    '/': 'library', '/download': 'download', '/login': 'login',
    '/trash': 'trash', '/settings': 'settings',
  }[path] || ((path.startsWith('/u/') || path.startsWith('/v/') || path.startsWith('/p/')) ? 'library' : '');
  document.querySelectorAll('.nav a').forEach((el) => {
    el.classList.toggle('active', el.dataset.route === activeRoute);
  });

  if (path === '/download') { renderDownload(); return; }
  if (path === '/login') { renderLogin(); return; }
  if (path === '/trash') { renderTrash(); return; }
  if (path === '/settings') { renderSettings(); return; }

  // 平台视频库：/p/<platform>
  const pl = path.match(/^\/p\/([^/]+)\/?$/);
  if (pl) { renderLibrary(decodeURIComponent(pl[1])); return; }

  // 平台下的 up 主：/p/<platform>/u/<name>
  const pu = path.match(/^\/p\/([^/]+)\/u\/([^/]+)\/?$/);
  if (pu) {
    renderUploader(decodeURIComponent(pu[2]), decodeURIComponent(pu[1]));
    return;
  }

  const u = path.match(/^\/u\/([^/]+)\/?$/);
  if (u) { renderUploader(decodeURIComponent(u[1])); return; }

  const v = path.match(/^\/v\/([^/]+)\/?$/);
  if (v) { renderVideo(decodeURIComponent(v[1])); return; }

  renderLibrary();
}

document.addEventListener('click', async (event) => {
  const delBtn = event.target.closest('[data-delete-bvid]');
  if (delBtn) {
    event.preventDefault();
    event.stopPropagation();
    const bvid = delBtn.dataset.deleteBvid;
    const title = delBtn.dataset.deleteTitle || bvid;
    if (typeof confirm === 'function' && !confirm(`确定把「${title}」移到回收站吗？`)) return;
    delBtn.disabled = true;
    try {
      await api(`/api/videos/${encodeURIComponent(bvid)}`, { method: 'DELETE' });
      history.pushState({}, '', '/');
      route();
    } catch (err) {
      delBtn.disabled = false;
      alert(`删除失败：${err.message}`);
    }
    return;
  }

  const restoreBtn = event.target.closest('[data-restore-id]');
  if (restoreBtn) {
    restoreBtn.disabled = true;
    try {
      await api(`/api/trash/${encodeURIComponent(restoreBtn.dataset.restoreId)}/restore`, { method: 'POST' });
      renderTrash();
    } catch (err) {
      restoreBtn.disabled = false;
      alert(`恢复失败：${err.message}`);
    }
    return;
  }

  const purgeBtn = event.target.closest('[data-purge-id]');
  if (purgeBtn) {
    if (typeof confirm === 'function' && !confirm('彻底删除后无法恢复，确定继续吗？')) return;
    purgeBtn.disabled = true;
    try {
      await api(`/api/trash/${encodeURIComponent(purgeBtn.dataset.purgeId)}`, { method: 'DELETE' });
      renderTrash();
    } catch (err) {
      purgeBtn.disabled = false;
      alert(`删除失败：${err.message}`);
    }
    return;
  }

  const emptyBtn = event.target.closest('[data-empty-trash]');
  if (emptyBtn) {
    if (typeof confirm === 'function' && !confirm('确定清空回收站吗？其中所有视频将被永久删除。')) return;
    emptyBtn.disabled = true;
    try {
      await api('/api/trash', { method: 'DELETE' });
      renderTrash();
    } catch (err) {
      emptyBtn.disabled = false;
      alert(`清空失败：${err.message}`);
    }
    return;
  }

  const link = event.target.closest('a');
  if (!link) return;
  const href = link.getAttribute('href');
  if (!href || !href.startsWith('/')) return;
  if (event.metaKey || event.ctrlKey || event.shiftKey) return;
  event.preventDefault();
  history.pushState({}, '', href);
  route();
});

window.addEventListener('popstate', route);

document.getElementById('refresh-btn').addEventListener('click', () => route());

refreshUserArea();
route();
