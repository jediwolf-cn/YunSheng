/* 云笙 YunSheng · 前端逻辑 */
const $ = (s) => document.querySelector(s);
const audio = $('#audio');

const state = {
  albums: [],
  login: null,
  settings: { quality: '320' },
  queue: [],
  qi: -1,
  mode: 0, // 0 列表循环 1 单曲循环 2 随机
  lyricLines: [],
  lyricIdx: -1,
  jobStatus: {},
  currentAlbum: null,
  query: '',
  artists: [],      // 已选歌手（多选）
  artistsAll: [],   // 后端给的 [{name, count, initial}]
  sort: 'time',
};

/* ---------------- 基础工具 ---------------- */
async function api(path, body) {
  return call(path, body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {});
}

/** 强制 POST：服务端只挂了 POST 的接口（如一键登录）必须用这个，否则会 404 */
async function apiPost(path, body) {
  return call(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body || {}),
  });
}

async function call(path, opt) {
  const r = await fetch(path, opt);
  let d;
  try { d = await r.json(); } catch (e) { throw new Error('服务无响应'); }
  if (d.error) throw new Error(d.error);
  return d;
}

let toastTimer = null;
function toast(msg, isErr) {
  const el = $('#toast');
  el.textContent = msg;
  el.className = 'toast show' + (isErr ? ' err' : '');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.className = 'toast'; }, isErr ? 4200 : 2400);
}

function fmtTime(sec) {
  if (!isFinite(sec) || sec < 0) sec = 0;
  const m = Math.floor(sec / 60), s = Math.floor(sec % 60);
  return String(m).padStart(2, '0') + ':' + String(s).padStart(2, '0');
}
function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, (c) =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

/* ---------------- 初始化 ---------------- */
async function loadState() {
  const d = await api('/api/state');
  state.albums = d.albums || [];
  state.artistsAll = d.artists || [];
  state.login = d.login || { logged: false };
  state.settings = d.settings || { quality: '320' };
  $('#quality').value = state.settings.quality || '320';
  $('#libPathHint').textContent = d.libraryPath || '';
  renderLibrary();
  renderLogin();
  restoreFromHash();
}

function restoreFromHash() {
  const m = (location.hash || '').match(/^#a=(.+)$/);
  if (!m) return;
  const dir = decodeURIComponent(m[1]);
  const a = state.albums.find((x) => x.dir === dir);
  if (a) openAlbum(a, true);
}

function renderLogin() {
  const btn = $('#loginBtn');
  if (state.login && state.login.logged && state.login.user) {
    const u = state.login.user;
    btn.classList.add('logged');
    btn.innerHTML = (u.avatar ? `<img src="${esc(u.avatar)}" alt="">` : '') +
      `<span>${esc(u.nickname || '已登录')}</span>`;
    btn.title = '点击可退出登录';
  } else {
    btn.classList.remove('logged');
    btn.textContent = '登录';
    btn.title = '扫码登录后可下载会员音质';
  }
}

/* ---------------- 音乐库 ---------------- */
const cardNodes = new Map();   // album.dir -> 已渲染卡片，复用节点避免封面重载闪烁

function renderLibrary() {
  const grid = $('#albumGrid');
  const all = state.albums || [];
  // 库里已经没有的歌手（改名/删专辑）自动从筛选里剔掉
  const valid = new Set((state.artistsAll || []).map((a) => a.name));
  if (state.artists.some((n) => !valid.has(n))) {
    state.artists = state.artists.filter((n) => valid.has(n));
  }
  updateArtistBtn();
  const albums = filteredAlbums();
  $('#albumCount').textContent = albums.length;

  const filtering = !!(state.query || state.artists.length);
  const empty = $('#emptyState');
  empty.style.display = albums.length ? 'none' : 'block';
  if (!albums.length) {
    empty.querySelector('h3').textContent = filtering ? '没有匹配的专辑' : '还没有专辑';
    empty.querySelector('p').textContent = filtering
      ? '换个关键词，或者点「全部歌手」清空歌手筛选。'
      : '把网易云专辑链接粘到上方输入框，点「解析」就能下载到本地。';
  }
  const hint = $('#libFilterHint');
  if (hint) hint.textContent = filtering ? `筛出 ${albums.length} / 共 ${all.length} 张` : '';
  const path = $('#libPathHint');
  if (path) path.style.display = filtering ? 'none' : '';

  const keep = new Set();
  albums.forEach((a, i) => {
    const key = a.dir || String(a.id);
    keep.add(key);
    let rec = cardNodes.get(key);
    if (!rec) {
      rec = createCard();
      cardNodes.set(key, rec);
    }
    patchCard(rec, a);
    const want = grid.children[i] || null;
    if (want !== rec.root) grid.insertBefore(rec.root, want);
  });

  for (const [k, rec] of cardNodes) {
    if (!keep.has(k)) { rec.root.remove(); cardNodes.delete(k); }
  }
  renderTrackHits(state.query);
}

/* 搜索命中的曲目：可直接播放 */
function renderTrackHits(q) {
  const box = $('#trackHits');
  if (!box) return;
  const query = String(q || '').trim().toLowerCase();
  if (!query) { box.hidden = true; box.innerHTML = ''; return; }

  const hits = [];
  (state.albums || []).forEach((a) => {
    (a.tracks || []).forEach((t) => {
      if ((t.title || '').toLowerCase().includes(query)) hits.push({ t, a });
    });
  });
  if (!hits.length) { box.hidden = true; box.innerHTML = ''; return; }

  const shown = hits.slice(0, 80);
  box.hidden = false;
  box.innerHTML = `<div class="hits-head">曲目匹配 <b>${hits.length}</b> 首${hits.length > shown.length ? ` · 只显示前 ${shown.length} 首` : ''}</div>
    <div class="hits-list">${shown.map((h, i) => `
      <button class="hit" data-i="${i}">
        <span class="t">${esc(h.t.title)}</span>
        <span class="a">${esc(h.a.name)}${h.t.artist ? ' · ' + esc(h.t.artist) : ''}</span>
        <span class="d">${h.t.duration ? fmtTime(h.t.duration / 1000) : ''}</span>
      </button>`).join('')}</div>`;

  box.querySelectorAll('.hit').forEach((b) => {
    b.onclick = () => {
      const list = shown.map((h) => ({ ...h.t, cover: h.a.cover }));
      const i = +b.dataset.i;
      playFrom(list, i, { cover: shown[i].a.cover, artist: shown[i].a.artist });
    };
  });
}

/* 搜索 / 歌手筛选 / 排序 */
function albumMatches(a, q) {
  if (!q) return true;
  if ((a.name || '').toLowerCase().includes(q)) return true;
  if ((a.artist || '').toLowerCase().includes(q)) return true;
  return (a.tracks || []).some((t) => (t.title || '').toLowerCase().includes(q));
}

function filteredAlbums() {
  const q = (state.query || '').trim().toLowerCase();
  let list = (state.albums || []).filter((a) => albumMatches(a, q));
  const picked = state.artists || [];
  if (picked.length) {
    list = list.filter((a) => {
      const names = artistList(a);
      return picked.some((n) => names.includes(n));
    });
  }
  const mode = state.sort || 'time';
  const cmp = {
    time: (x, y) => String(y.downloadedAt || '').localeCompare(String(x.downloadedAt || '')),
    name: (x, y) => String(x.name || '').localeCompare(String(y.name || ''), 'zh'),
    artist: (x, y) => String(x.artist || '').localeCompare(String(y.artist || ''), 'zh'),
    count: (x, y) => (y.count || 0) - (x.count || 0),
  }[mode] || (() => 0);
  return list.slice().sort(cmp);
}

function artistList(a) {
  const names = (a.artists && a.artists.length) ? a.artists : String(a.artist || '').split(' / ');
  return names.map((x) => String(x || '').trim()).filter(Boolean);
}

function updateArtistBtn() {
  const btn = $('#artistBtn');
  const txt = $('#artistBtnText');
  if (!btn || !txt) return;
  const sel = state.artists || [];
  let label = '全部歌手';
  if (sel.length === 1) label = sel[0];
  else if (sel.length > 1) label = `已选 ${sel.length} 位歌手`;
  if (txt.textContent !== label) txt.textContent = label;
  const title = sel.length
    ? `${sel.length} 位：${sel.join('、')}`
    : '按歌手筛选（可多选）';
  if (btn.title !== title) btn.title = title;
  btn.classList.toggle('on', sel.length > 0);
}

/* ---------------- 歌手多选（整页列表 + 首字母分组） ---------------- */
function openArtistPicker() {
  const all = state.artistsAll || [];
  if (!all.length) {
    toast('音乐库还是空的，先下载几张专辑');
    return;
  }
  const root = $('#modalRoot');

  const picked = new Set(state.artists || []);
  const valid = new Set(all.map((a) => a.name));
  [...picked].forEach((n) => { if (!valid.has(n)) picked.delete(n); });

  const groups = new Map();
  all.forEach((a) => {
    if (!groups.has(a.initial)) groups.set(a.initial, []);
    groups.get(a.initial).push(a);
  });
  const letters = [...groups.keys()];

  root.hidden = false;
  root.innerHTML = `
    <div class="modal art-modal">
      <div class="modal-head">
        <h3>选择歌手</h3>
        <button class="close-x" data-close>×</button>
      </div>
      <div class="modal-body">
        <div class="art-bar">
          <input class="art-search" id="artSearch" type="search"
                 placeholder="搜索歌手，或输入首字母（如 z）">
          <button class="btn mini" id="artAll">全选</button>
          <button class="btn mini" id="artNone">清空</button>
          <span class="art-count" id="artCount"></span>
        </div>
        <div class="art-letters" id="artLetters">
          ${letters.map((L) => `<button class="art-letter" data-letter="${L}">${L}</button>`).join('')}
        </div>
        <div class="art-list" id="artList">
          ${letters.map((L) => `
            <section class="art-group" data-letter="${L}">
              <h5>${L}</h5>
              <div class="art-rows">
                ${groups.get(L).map((a) => `
                  <label class="art-row" data-name="${esc(a.name)}" data-initial="${a.initial}">
                    <input type="checkbox" value="${esc(a.name)}"${picked.has(a.name) ? ' checked' : ''}>
                    <span class="nm">${esc(a.name)}</span>
                    <em>${a.count} 张</em>
                  </label>`).join('')}
              </div>
            </section>`).join('')}
        </div>
      </div>
      <div class="modal-foot">
        <button class="btn" data-close>取消</button>
        <button class="btn primary" id="artApply">应用</button>
      </div>
    </div>`;

  const list = $('#artList');
  const boxes = () => [...root.querySelectorAll('.art-row input')];
  const rows = () => [...root.querySelectorAll('.art-row')];

  const syncCount = () => {
    const n = boxes().filter((b) => b.checked).length;
    $('#artCount').textContent = n ? `已选 ${n} / 共 ${all.length} 位` : `共 ${all.length} 位`;
    $('#artApply').textContent = n ? `应用（${n} 位）` : '应用';
  };

  root.querySelectorAll('[data-close]').forEach((b) => (b.onclick = closeModal));
  root.onclick = (e) => { if (e.target === root) closeModal(); };

  // 搜索：单个字母只按首字母分组匹配，其余按名字片段
  const search = $('#artSearch');
  const applyFilter = () => {
    const q = search.value.trim().toLowerCase();
    const single = /^[a-z#]$/.test(q);
    rows().forEach((row) => {
      const name = row.dataset.name.toLowerCase();
      const ini = row.dataset.initial.toLowerCase();
      const hit = !q || (single ? ini === q : (name.includes(q) || ini === q));
      row.style.display = hit ? '' : 'none';
    });
    root.querySelectorAll('.art-group').forEach((sec) => {
      const has = [...sec.querySelectorAll('.art-row')].some((r) => r.style.display !== 'none');
      sec.style.display = has ? '' : 'none';
      const chip = root.querySelector(`.art-letter[data-letter="${sec.dataset.letter}"]`);
      if (chip) chip.classList.toggle('dim', !has);
    });
    if (!rows().some((r) => r.style.display !== 'none')) {
      // 完全没命中时给个提示，避免看起来像空白
      $('#artCount').textContent = '没有匹配的歌手';
    } else {
      syncCount();
    }
  };
  search.oninput = applyFilter;

  // 字母跳转
  root.querySelectorAll('.art-letter').forEach((chip) => {
    chip.onclick = () => {
      const sec = root.querySelector(`.art-group[data-letter="${chip.dataset.letter}"]`);
      if (!sec || sec.style.display === 'none') return;
      list.scrollTop = sec.offsetTop - 6;  // .art-list 是 offsetParent，直接用
    };
  });

  boxes().forEach((b) => (b.onchange = syncCount));

  $('#artAll').onclick = () => {
    rows().forEach((r) => {
      if (r.style.display !== 'none') r.querySelector('input').checked = true;
    });
    syncCount();
  };
  $('#artNone').onclick = () => {
    boxes().forEach((b) => (b.checked = false));
    syncCount();
  };

  $('#artApply').onclick = () => {
    state.artists = boxes().filter((b) => b.checked).map((b) => b.value);
    closeModal();
    renderLibrary();
    const n = state.artists.length;
    toast(n ? `筛选 ${n} 位歌手` : '已显示全部歌手');
  };

  syncCount();
  applyFilter();
  search.focus();
  // 重开时把视图带到第一个已勾选的歌手，省得从头翻
  const firstChecked = rows().find((r) => r.querySelector('input').checked);
  if (firstChecked) list.scrollTop = Math.max(0, firstChecked.offsetTop - 36);
}

function createCard() {
  const root = document.createElement('div');
  root.className = 'card';

  const cover = document.createElement('div');
  cover.className = 'cover';
  const img = document.createElement('img');
  img.alt = '';
  img.loading = 'lazy';
  const ph = document.createElement('div');
  ph.className = 'ph';
  ph.textContent = '♪';
  const badge = document.createElement('div');
  badge.className = 'badge';
  const play = document.createElement('div');
  play.className = 'play';
  play.textContent = '▶';
  cover.append(img, ph, badge, play);

  const h3 = document.createElement('h3');
  const p = document.createElement('p');
  root.append(cover, h3, p);

  const rec = { root, img, ph, badge, h3, p, album: null };
  root.onclick = () => { if (rec.album) openAlbum(rec.album); };
  p.onclick = (e) => {
    e.stopPropagation();
    const name = artistList(rec.album || {})[0];
    if (name) filterByArtist(name);
  };
  p.style.cursor = 'pointer';
  return rec;
}

function patchCard(rec, a) {
  rec.album = a;
  const src = a.cover || '';
  if (src) {
    if (rec.img.getAttribute('src') !== src) rec.img.setAttribute('src', src);
    rec.img.style.display = '';
    rec.ph.style.display = 'none';
  } else {
    rec.img.style.display = 'none';
    rec.ph.style.display = '';
  }
  const badge = a.count + ' 首';
  if (rec.badge.textContent !== badge) rec.badge.textContent = badge;
  if (rec.h3.textContent !== a.name) {
    rec.h3.textContent = a.name;
    rec.h3.title = a.name;
  }
  if (rec.p.textContent !== a.artist) {
    rec.p.textContent = a.artist;
    rec.p.title = a.artist + '（点击按此歌手筛选）';
  }
}

function filterByArtist(name) {
  state.artists = name ? [name] : [];
  state.query = '';
  const box = $('#libSearch');
  if (box) box.value = '';
  renderLibrary();
}

async function rescan(silent) {
  const d = await api('/api/library');
  state.albums = d.albums || [];
  if (d.artists) state.artistsAll = d.artists;
  renderLibrary();
  if (silent !== true) toast('已刷新，共 ' + state.albums.length + ' 张专辑');
}

/* ---------------- 专辑详情 ---------------- */
function openAlbum(a, fromHash) {
  if (!a) return;
  if (!fromHash) history.replaceState(null, '', '#a=' + encodeURIComponent(a.dir));
  state.currentAlbum = a;
  $('#libraryView').hidden = true;
  $('#albumView').hidden = false;
  $('#avCover').src = a.cover || '';
  $('#avName').textContent = a.name;
  $('#avArtist').textContent = a.artist;
  const meta = [a.year, a.company, a.count + ' 首', a.sizeText,
    a.quality === 'lossless' ? '无损' : (a.quality ? a.quality + 'K' : ''),
    a.downloadedAt].filter(Boolean).join(' · ');
  $('#avMeta').textContent = meta;
  $('#avDesc').textContent = a.description || '（无简介）';
  $('#avDescWrap').open = false;

  $('#trackList').innerHTML = a.tracks.map((t, i) => `
    <div class="tr" data-i="${i}">
      <div class="idx">${String(i + 1).padStart(2, '0')}</div>
      <div class="t-title">
        ${esc(t.title)}
        ${t.artist && t.artist !== a.artist ? `<div class="t-sub">${esc(t.artist)}</div>` : ''}
      </div>
      <div class="t-dur">${t.duration ? fmtTime(t.duration / 1000) : ''}</div>
      <div class="t-tag">${t.size ? (t.size / 1048576).toFixed(1) + ' MB' : ''}</div>
      <div class="t-act"><button class="icon-btn" title="播放">▶</button></div>
    </div>`).join('');

  $('#trackList').querySelectorAll('.tr').forEach((el) => {
    el.onclick = () => playFrom(a.tracks, +el.dataset.i, a);
    el.ondblclick = () => playFrom(a.tracks, +el.dataset.i, a);
  });
  $('#playAllBtn').onclick = () => playFrom(a.tracks, 0, a);
  $('#dlAllBtn').onclick = () => downloadAlbum(a.id, null, false, a.name);
  $('#zipBtn').onclick = () => { location.href = '/api/album/zip?dir=' + encodeURIComponent(a.dir); };
  $('#revealBtn').onclick = () => revealDir(a.dir);
  markPlayingRow();
  window.scrollTo({ top: 0, behavior: 'smooth' });
}

function backToLibrary() {
  history.replaceState(null, '', location.pathname);
  $('#albumView').hidden = true;
  $('#libraryView').hidden = false;
  state.currentAlbum = null;
}

async function revealDir(dir) {
  try {
    const d = await api('/api/album/reveal', { dir });
    if (!d.opened) toast('无法打开文件夹，路径：' + dir, true);
  } catch (e) { toast(e.message, true); }
}

/* ---------------- 播放器 ---------------- */
function playFrom(list, idx, album) {
  state.queue = list.slice();
  state.playAlbum = album || null;
  playAt(idx);
}

function playAt(idx) {
  if (!state.queue.length) return;
  if (idx < 0) idx = state.queue.length - 1;
  if (idx >= state.queue.length) idx = 0;
  state.qi = idx;
  const t = state.queue[idx];
  audio.src = t.url;
  audio.play().catch(() => {});
  $('#npImg').src = (state.playAlbum && state.playAlbum.cover) || t.cover || '';
  $('#npImg').classList.toggle('show', !!$('#npImg').getAttribute('src'));
  $('#npTitle').textContent = t.title;
  $('#npArtist').textContent = t.artist || (state.playAlbum ? state.playAlbum.artist : '');
  document.title = t.title + ' - 云笙';
  markPlayingRow();
  loadLyric(t);
}

function markPlayingRow() {
  const t = state.queue[state.qi];
  document.querySelectorAll('.tr').forEach((el) => {
    const i = +el.dataset.i;
    const cur = state.currentAlbum && t && state.currentAlbum.tracks[i] &&
      state.currentAlbum.tracks[i].url === t.url;
    el.classList.toggle('playing', !!cur);
    if (cur) el.querySelector('.idx').textContent = '♪';
    else el.querySelector('.idx').textContent = String(i + 1).padStart(2, '0');
  });
}

function setPlayingUI(on) {
  $('#player').classList.toggle('playing', on);
  $('#playBtn').textContent = on ? '❚❚' : '▶';
}

audio.addEventListener('play', () => setPlayingUI(true));
audio.addEventListener('pause', () => setPlayingUI(false));
audio.addEventListener('timeupdate', () => {
  const d = audio.duration || 0;
  const c = audio.currentTime || 0;
  $('#curTime').textContent = fmtTime(c);
  $('#durTime').textContent = fmtTime(d);
  if (!seeking) $('#seek').value = d ? Math.round((c / d) * 1000) : 0;
  syncLyric(c);
});
audio.addEventListener('loadedmetadata', () => {
  $('#durTime').textContent = fmtTime(audio.duration);
});
audio.addEventListener('ended', () => {
  if (state.mode === 1) { audio.currentTime = 0; audio.play(); return; }
  if (state.mode === 2) {
    let n = state.qi;
    while (state.queue.length > 1 && n === state.qi) n = Math.floor(Math.random() * state.queue.length);
    playAt(n); return;
  }
  if (state.qi + 1 < state.queue.length) playAt(state.qi + 1);
  else playAt(0);
});
audio.addEventListener('error', () => {
  if (audio.src) toast('这个文件播放失败，可能已被移动', true);
});

$('#playBtn').onclick = () => {
  if (!state.queue.length) { toast('先选一张专辑播放'); return; }
  if (audio.paused) audio.play().catch(() => {}); else audio.pause();
};
$('#prevBtn').onclick = () => playAt(state.qi - 1);
$('#nextBtn').onclick = () => playAt(state.qi + 1);

let seeking = false;
$('#seek').addEventListener('input', () => {
  seeking = true;
  const d = audio.duration || 0;
  $('#curTime').textContent = fmtTime((($('#seek').value / 1000) * d));
});
$('#seek').addEventListener('change', () => {
  const d = audio.duration || 0;
  audio.currentTime = (($('#seek').value / 1000) * d);
  seeking = false;
});

const MODES = [
  { icon: '🔁', title: '列表循环' },
  { icon: '🔂', title: '单曲循环' },
  { icon: '🔀', title: '随机播放' },
];
$('#modeBtn').onclick = () => {
  state.mode = (state.mode + 1) % 3;
  const m = MODES[state.mode];
  $('#modeBtn').textContent = m.icon;
  $('#modeBtn').title = m.title;
  toast(m.title);
};

// 音量
const savedVol = parseInt(localStorage.getItem('ncm_vol') || '100', 10);
$('#vol').value = savedVol;
audio.volume = savedVol / 100;
$('#vol').addEventListener('input', () => {
  const v = +$('#vol').value;
  audio.volume = v / 100;
  audio.muted = v === 0;
  localStorage.setItem('ncm_vol', v);
  $('#volBtn').textContent = v === 0 ? '🔇' : (v < 50 ? '🔉' : '🔊');
});
$('#volBtn').onclick = () => {
  audio.muted = !audio.muted;
  $('#volBtn').textContent = audio.muted ? '🔇' : '🔊';
};

// 键盘
document.addEventListener('keydown', (e) => {
  if (/^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName)) return;
  if (e.code === 'Space') { e.preventDefault(); $('#playBtn').click(); }
  if (e.code === 'ArrowRight' && e.altKey) $('#nextBtn').click();
  if (e.code === 'ArrowLeft' && e.altKey) $('#prevBtn').click();
});

/* ---------------- 歌词 ---------------- */
$('#lyricBtn').onclick = () => {
  const p = $('#lyricPanel');
  p.classList.toggle('open');
  $('#lyricBtn').classList.toggle('on', p.classList.contains('open'));
};

async function loadLyric(t) {
  const box = $('#lyricInner');
  state.lyricLines = []; state.lyricIdx = -1;
  box.innerHTML = '<p class="lyric-empty">暂无歌词</p>';
  if (!t || !t.lrcUrl) return;
  try {
    const d = await api(t.lrcUrl);
    if (!d.lrc) return;
    const lines = [];
    d.lrc.split(/\r?\n/).forEach((raw) => {
      const m = raw.match(/^((?:\[\d{1,2}:\d{1,2}(?:[.:]\d{1,3})?\])+)(.*)$/);
      if (!m) return;
      const text = m[2].trim();
      if (!text) return;
      m[1].replace(/\[(\d{1,2}):(\d{1,2})(?:[.:](\d{1,3}))?\]/g, (_, mm, ss, ms) => {
        const msf = ms ? parseInt(ms.padEnd(3, '0'), 10) / 1000 : 0;
        lines.push({ t: parseInt(mm) * 60 + parseInt(ss) + msf, text });
        return '';
      });
    });
    if (!lines.length) return;
    lines.sort((a, b) => a.t - b.t);
    state.lyricLines = lines;
    box.innerHTML = lines.map((l, i) => `<p data-i="${i}">${esc(l.text)}</p>`).join('');
  } catch (e) { /* 忽略 */ }
}

function syncLyric(cur) {
  const lines = state.lyricLines;
  if (!lines.length) return;
  let idx = -1;
  for (let i = 0; i < lines.length; i++) {
    if (lines[i].t <= cur + 0.15) idx = i; else break;
  }
  if (idx === state.lyricIdx) return;
  state.lyricIdx = idx;
  const box = $('#lyricInner');
  box.querySelectorAll('p').forEach((p) => p.classList.remove('cur'));
  const el = box.querySelector(`p[data-i="${idx}"]`);
  if (el) {
    el.classList.add('cur');
    const top = el.offsetTop - box.clientHeight / 2 + el.clientHeight / 2;
    box.scrollTo({ top: Math.max(0, top), behavior: 'smooth' });
  }
}

/* ---------------- 解析 / 下载 ---------------- */
$('#addForm').onsubmit = (e) => {
  e.preventDefault();
  const v = $('#albumUrl').value.trim();
  if (!v) { toast('先粘贴专辑链接'); return; }
  previewAlbum(v);
};
$('#quality').onchange = async () => {
  try { await api('/api/settings', { quality: $('#quality').value }); state.settings.quality = $('#quality').value; }
  catch (e) { }
};

async function previewAlbum(url) {
  const btn = $('#parseBtn');
  btn.disabled = true; btn.textContent = '解析中…';
  const isPlaylist = /playlist/i.test(url);
  const isArtist = !isPlaylist && /artist/i.test(url);
  const endpoint = isPlaylist ? '/api/playlist/preview'
    : isArtist ? '/api/artist/preview' : '/api/album/preview';
  try {
    const d = await api(endpoint, { id: url });
    if (isPlaylist) showPlaylist(d);
    else if (isArtist) showArtist(d);
    else showPreview(d);
  } catch (e) {
    toast(e.message, true);
  } finally {
    btn.disabled = false; btn.textContent = '解析';
  }
}

function showArtist(d) {
  const ar = d.artist;
  const albums = d.albums || [];
  const doneCount = albums.filter((a) => a.complete).length;
  const root = $('#modalRoot');
  root.hidden = false;
  root.innerHTML = `
    <div class="modal wide">
      <div class="modal-head">
        <h3>歌手批量下载</h3>
        <button class="close-x" data-close>×</button>
      </div>
      <div class="modal-body">
        <div class="ar-head">
          ${ar.avatar ? `<img src="${esc(ar.avatar)}" alt="">` : '<img alt="">'}
          <div>
            <h4>${esc(ar.name)}</h4>
            <p>共 ${albums.length} 张 · 本地已有 ${doneCount} 张 · 默认选中未下载的</p>
          </div>
        </div>
        <div class="ar-tools">
          <button class="btn mini" data-pick="all">全选</button>
          <button class="btn mini" data-pick="none">全不选</button>
          <button class="btn mini" data-pick="missing">只选未下载</button>
          <button class="btn mini" data-pick="album">只要「专辑」</button>
          <span class="sum" id="arSum"></span>
        </div>
        <div class="ar-list" id="arList">
          ${albums.map((a, i) => `
            <label class="ar-item">
              <input type="checkbox" data-i="${i}" ${a.complete ? '' : 'checked'}>
              ${a.cover ? `<img src="${esc(a.cover)}" alt="" loading="lazy">` : '<img alt="">'}
              <div class="ar-t">
                <b>${esc(a.name)}</b>
                <span>${[a.year, a.type, (a.count || '?') + ' 首'].filter(Boolean).join(' · ')}</span>
              </div>
              ${a.complete ? '<em>已下载</em>' : (a.downloaded ? `<em class="part">${a.downloaded}/${a.count}</em>` : '')}
            </label>`).join('')}
        </div>
        <p class="ar-note">按顺序逐张下载，已存在的曲目自动跳过；可随时在右下角任务卡点「停止」。体积按 7 MB/首 估算。</p>
      </div>
      <div class="modal-foot">
        <button class="btn" data-close>取消</button>
        <button class="btn primary" id="arGo">开始下载</button>
      </div>
    </div>`;

  root.querySelectorAll('[data-close]').forEach((b) => b.onclick = closeModal);
  root.onclick = (e) => { if (e.target === root) closeModal(); };

  const boxes = () => [...root.querySelectorAll('#arList input')];
  const updateSum = () => {
    const sel = boxes().filter((b) => b.checked).map((b) => albums[+b.dataset.i]);
    const tracks = sel.reduce((n, a) => n + (a.count || 0), 0);
    const gb = (tracks * 7) / 1024;
    const size = gb >= 1 ? `≈ ${gb.toFixed(1)} GB` : `≈ ${Math.round(tracks * 7)} MB`;
    $('#arSum').textContent = `已选 ${sel.length} 张 · ${tracks} 首 ${tracks ? size : ''}`;
    $('#arGo').disabled = sel.length === 0;
    $('#arGo').textContent = sel.length ? `开始下载 ${sel.length} 张` : '开始下载';
  };
  root.querySelectorAll('[data-pick]').forEach((b) => {
    b.onclick = () => {
      const mode = b.dataset.pick;
      boxes().forEach((x) => {
        const a = albums[+x.dataset.i];
        if (mode === 'all') x.checked = true;
        else if (mode === 'none') x.checked = false;
        else if (mode === 'missing') x.checked = !a.complete;
        else if (mode === 'album') x.checked = a.type === '专辑' && !a.complete;
      });
      updateSum();
    };
  });
  boxes().forEach((b) => b.onchange = updateSum);
  updateSum();

  $('#arGo').onclick = async () => {
    const ids = boxes().filter((b) => b.checked).map((b) => albums[+b.dataset.i].id);
    if (!ids.length) { toast('没有选中专辑'); return; }
    closeModal();
    try {
      const r = await api('/api/artist/download', {
        id: ar.id, albums: ids, quality: $('#quality').value,
      });
      toast(`已加入队列：${r.job.total} 张专辑`);
      pollJobs();
    } catch (e) { toast(e.message, true); }
  };
}

function showPlaylist(d) {
  const p = d.playlist;
  const tracks = d.tracks || [];
  const root = $('#modalRoot');
  root.hidden = false;
  root.innerHTML = `
    <div class="modal wide">
      <div class="modal-head">
        <h3>歌单下载</h3>
        <button class="close-x" data-close>×</button>
      </div>
      <div class="modal-body">
        <div class="ar-head pl-head">
          ${p.cover ? `<img src="${esc(p.cover)}" alt="">` : '<img alt="">'}
          <div>
            <h4>${esc(p.name)}</h4>
            <p>${esc(p.creator || '网易云音乐')} · ${p.count} 首 · 分布在 ${p.albumCount} 张专辑</p>
            <p style="color:${d.stats.have ? '#3ecf8e' : 'var(--muted)'};margin-top:3px">本地已有 ${d.stats.have} 首</p>
          </div>
        </div>
        <div class="ar-tools">
          <button class="btn mini" data-pick="all">全选</button>
          <button class="btn mini" data-pick="none">全不选</button>
          <button class="btn mini" data-pick="missing">只选未下载</button>
          <input class="pl-search" id="plSearch" type="search" placeholder="在歌单里搜歌名 / 歌手">
          <span class="sum" id="plSum"></span>
        </div>
        <div class="ar-list pl-list" id="plList">
          ${tracks.map((t, i) => `
            <label class="pl-item" data-i="${i}">
              <input type="checkbox" ${t.exists ? '' : 'checked'}>
              <span class="pl-t">
                <b>${esc(t.title)}</b>
                <span>${esc(t.artist)} · ${esc(t.album)}</span>
              </span>
              ${t.exists ? '<em>已下载</em>' : (t.fee === 1 ? '<em class="part">VIP</em>' : '')}
              <span class="dur">${t.duration ? fmtTime(t.duration / 1000) : ''}</span>
            </label>`).join('')}
        </div>
        <p class="ar-note">曲目会按所属专辑归位到 library/歌手/专辑/，已存在的自动跳过；可随时在任务卡点「停止」。</p>
      </div>
      <div class="modal-foot">
        <button class="btn" data-close>取消</button>
        <button class="btn primary" id="plGo">开始下载</button>
      </div>
    </div>`;

  root.querySelectorAll('[data-close]').forEach((b) => b.onclick = closeModal);
  root.onclick = (e) => { if (e.target === root) closeModal(); };

  const boxes = () => [...root.querySelectorAll('#plList input')];
  const rows = [...root.querySelectorAll('.pl-item')];

  const updateSum = () => {
    const sel = boxes().filter((b) => b.checked);
    const gb = (sel.length * 7) / 1024;
    const size = sel.length ? (gb >= 1 ? `≈ ${gb.toFixed(1)} GB` : `≈ ${Math.round(sel.length * 7)} MB`) : '';
    const shown = rows.filter((r) => r.style.display !== 'none').length;
    const hint = shown !== rows.length ? `（匹配 ${shown} 首）` : '';
    $('#plSum').textContent = `已选 ${sel.length} 首 ${size}${hint}`;
    $('#plGo').disabled = sel.length === 0;
    $('#plGo').textContent = sel.length ? `开始下载 ${sel.length} 首` : '开始下载';
  };

  root.querySelectorAll('[data-pick]').forEach((b) => {
    b.onclick = () => {
      const mode = b.dataset.pick;
      boxes().forEach((x) => {
        const t = tracks[+x.closest('.pl-item').dataset.i];
        if (mode === 'all') x.checked = true;
        else if (mode === 'none') x.checked = false;
        else if (mode === 'missing') x.checked = !t.exists;
      });
      updateSum();
    };
  });
  boxes().forEach((b) => b.onchange = updateSum);

  $('#plSearch').oninput = (e) => {
    const q = e.target.value.trim().toLowerCase();
    rows.forEach((r) => {
      const t = tracks[+r.dataset.i];
      const hit = !q || (t.title + ' ' + t.artist + ' ' + t.album).toLowerCase().includes(q);
      r.style.display = hit ? '' : 'none';
    });
    updateSum();
  };

  updateSum();

  $('#plGo').onclick = async () => {
    const ids = boxes().filter((b) => b.checked)
      .map((b) => tracks[+b.closest('.pl-item').dataset.i].id);
    if (!ids.length) { toast('没有勾选曲目'); return; }
    closeModal();
    try {
      const r = await api('/api/playlist/download', {
        id: p.id, tracks: ids, quality: $('#quality').value,
      });
      toast(`已加入队列：${ids.length} 首 · ${r.job.total} 张专辑`);
      pollJobs(true);
    } catch (e) { toast(e.message, true); }
  };
}

function showPreview(d) {
  const a = d.album;
  const tracks = d.tracks;
  const local = a.downloaded || 0;
  const html = `
    <div class="modal">
      <div class="modal-head">
        <h3>确认下载</h3>
        <button class="close-x" data-close>×</button>
      </div>
      <div class="modal-body">
        <div class="prev-head">
          ${a.cover ? `<img src="${esc(a.cover)}" alt="">` : '<img alt="">'}
          <div>
            <h4>${esc(a.name)}</h4>
            <p>${esc(a.artist)}</p>
            <p>${[a.year, a.company, a.count + ' 首'].filter(Boolean).join(' · ')}</p>
            ${local ? `<p style="color:#3ecf8e;margin-top:6px">本地已有 ${local} 首</p>` : ''}
          </div>
        </div>
        <div class="prev-tracks" id="prevTracks">
          ${tracks.map((t, i) => `
            <label class="prev-track">
              <input type="checkbox" data-i="${i}" ${t.exists ? '' : 'checked'}>
              <span>${esc(t.title)}</span>
              ${t.exists ? '<span class="badge">已下载</span>' : (t.fee === 1 ? '<span class="badge vip">VIP</span>' : '')}
              <span class="dur">${t.duration ? fmtTime(t.duration / 1000) : ''}</span>
            </label>`).join('')}
        </div>
        <p style="font-size:12px;color:#8d8d97;margin:12px 0 0;line-height:1.8">
          音质：<b>${$('#quality').selectedOptions[0].textContent}</b>　
          下载后会保存到本地音乐库，自动整理封面、歌词与播放列表。
        </p>
      </div>
      <div class="modal-foot">
        <button class="btn" data-close>取消</button>
        <button class="btn ghost" id="pickMissing">只勾未下载</button>
        <button class="btn primary" id="doDownload">开始下载</button>
      </div>
    </div>`;

  const root = $('#modalRoot');
  root.hidden = false;
  root.innerHTML = html;
  root.querySelectorAll('[data-close]').forEach((b) => b.onclick = closeModal);
  root.onclick = (e) => { if (e.target === root) closeModal(); };

  const boxes = () => [...root.querySelectorAll('#prevTracks input')];
  root.querySelector('#pickMissing').onclick = () => {
    boxes().forEach((b) => { b.checked = !tracks[+b.dataset.i].exists; });
  };
  root.querySelector('#doDownload').onclick = async () => {
    const sel = boxes().filter((b) => b.checked).map((b) => tracks[+b.dataset.i].id);
    if (!sel.length) { toast('没有勾选曲目'); return; }
    closeModal();
    await startDownload(a.id, sel, false);
  };
}

function closeModal() {
  const root = $('#modalRoot');
  root.hidden = true;
  root.innerHTML = '';
}

async function startDownload(id, trackIds, force, label) {
  try {
    const d = await api('/api/album/download', {
      id, tracks: trackIds || null, force: !!force, quality: $('#quality').value,
    });
    toast('已开始下载：' + (label || d.job.albumName));
    pollJobs(true);
  } catch (e) {
    toast(e.message, true);
  }
}

function downloadAlbum(id, trackIds, force, name) {
  if (!id) { toast('这张专辑没有来源 ID，无法重新下载', true); return; }
  startDownload(id, trackIds, force, name);
}

/* ---------------- 任务面板 ---------------- */
let pollTimer = null;
const jobNodes = new Map();    // job.id -> 已建好的 DOM，增量更新，避免整块重建闪烁
const dismissed = new Set();   // 手动关掉的任务不再出现

async function pollJobs() {
  clearTimeout(pollTimer);
  let jobs = [];
  try {
    const d = await api('/api/jobs');
    jobs = d.jobs || [];
  } catch (e) {
    pollTimer = setTimeout(pollJobs, 3000);
    return;
  }
  renderJobs(jobs);

  const prev = state.jobStatus || {};
  const now = {};
  let changed = null;
  jobs.forEach((j) => {
    now[j.id] = j.status;
    if (prev[j.id] === 'running' && j.status !== 'running') changed = j;
  });
  state.jobStatus = now;
  if (changed) {
    const okAll = changed.status === 'done';
    toast(okAll ? '「' + changed.albumName + '」下载完成' : '「' + changed.albumName + '」部分曲目失败', !okAll);
    rescan(true);
  }
  const prevDone = state.jobDone || {};
  const grew = jobs.some((j) => j.type === 'batch' && prevDone[j.id] !== undefined && j.done > prevDone[j.id]);
  state.jobDone = jobs.reduce((m, j) => (m[j.id] = j.done, m), {});
  if (grew) rescan(true);

  const live = jobs.some((j) => j.status === 'running');
  if (live || grew) pollTimer = setTimeout(pollJobs, 1200);
}

const ST_ICON = { wait: '·', downloading: '↓', ok: '✓', skip: '✓', fail: '✕', running: '↓', done: '✓', partial: '!', cancel: '–' };

function mk(tag, cls) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  return n;
}

function renderJobs(jobs) {
  const box = $('#jobs');
  const show = jobs
    .filter((j) => !dismissed.has(String(j.id)) && Date.now() / 1000 - j.created < 60 * 60)
    .sort((a, b) => (a.created || 0) - (b.created || 0));

  const keep = new Set(show.map((j) => String(j.id)));
  for (const [k, rec] of jobNodes) {
    if (!keep.has(k)) { rec.root.remove(); jobNodes.delete(k); }
  }

  show.forEach((j, i) => {
    const k = String(j.id);
    let rec = jobNodes.get(k);
    if (!rec) { rec = createJobNode(j); jobNodes.set(k, rec); }
    updateJobNode(rec, j);
    const want = box.children[i] || null;
    if (want !== rec.root) box.insertBefore(rec.root, want);
  });
}

function createJobNode(j) {
  const root = mk('div', 'job');
  const head = mk('div', 'job-head');
  const img = mk('img');
  if (j.type === 'batch') img.style.borderRadius = '50%';
  const main = mk('div');
  main.style.cssText = 'min-width:0;flex:1';
  const name = mk('div', 'job-name');
  const sub = mk('div', 'job-sub');
  main.append(name, sub);
  const act = mk('div');
  act.style.cssText = 'flex:none;display:flex;align-items:center;min-height:18px';
  head.append(img, main, act);

  const bar = mk('div', 'job-bar');
  const fill = document.createElement('i');
  bar.append(fill);

  const list = mk('div', 'job-list');
  root.append(head, bar, list);

  return {
    id: String(j.id), type: j.type, root, img, name, sub, act, fill, list,
    btn: null, btnMode: '', items: new Map(),
  };
}

function updateJobNode(rec, j) {
  const batch = j.type === 'batch';
  const cover = j.cover || '';
  if (cover && rec.img.getAttribute('src') !== cover) rec.img.setAttribute('src', cover);

  const suffix = j.kind === 'playlist' ? ' · 歌单' : ' · 批量';
  const title = batch ? (j.albumName || '歌手') + suffix : (j.albumName || '');
  if (rec.name.textContent !== title) {
    rec.name.textContent = title;
    rec.name.title = title;
  }

  const pct = j.total ? Math.round((j.done / j.total) * 100) : 0;
  const sub = batch
    ? `${j.message || ''} · ${j.done}/${j.total} 张`
    : `${j.message || ''} · ${pct}%`;
  if (rec.sub.textContent !== sub) rec.sub.textContent = sub;

  const w = pct + '%';
  if (rec.fill.style.width !== w) rec.fill.style.width = w;

  updateAction(rec, j);
  syncItems(rec, j);
}

function updateAction(rec, j) {
  let mode = 'none';
  if (j.status === 'running') mode = j.type === 'batch' ? 'stop' : 'none';
  else mode = 'close';

  if (mode === 'none') {
    if (rec.btn) rec.btn.style.display = 'none';
    return;
  }
  if (!rec.btn) {
    rec.btn = mk('button');
    rec.act.append(rec.btn);
  }
  const btn = rec.btn;
  btn.style.display = '';
  if (rec.btnMode === mode) return;
  rec.btnMode = mode;
  const id = rec.id;

  if (mode === 'stop') {
    btn.className = 'btn mini';
    btn.textContent = '停止';
    btn.disabled = false;
    btn.onclick = async () => {
      btn.disabled = true;
      btn.textContent = '停止中';
      try {
        await api('/api/job/cancel', { id });
      } catch (e) {
        toast(e.message, true);
        btn.disabled = false;
        btn.textContent = '停止';
      }
    };
  } else {
    btn.className = 'close-x';
    btn.textContent = '×';
    btn.disabled = false;
    btn.onclick = () => {
      dismissed.add(id);
      jobNodes.delete(id);
      rec.root.remove();
    };
  }
}

function syncItems(rec, j) {
  const batch = j.type === 'batch';
  const rows = (batch ? j.albums : j.items) || [];
  const seen = new Set();

  rows.forEach((it, idx) => {
    const key = String(batch ? it.id : it.sid);
    seen.add(key);
    let node = rec.items.get(key);
    if (!node) {
      node = createItemNode();
      rec.items.set(key, node);
    }
    patchItem(node, it, batch, j);
    const want = rec.list.children[idx] || null;
    if (want !== node.root) rec.list.insertBefore(node.root, want);
  });

  for (const [k, n] of rec.items) {
    if (!seen.has(k)) { n.root.remove(); rec.items.delete(k); }
  }
}

function createItemNode() {
  const root = mk('div', 'job-item');
  const st = mk('span', 'st');
  const txt = mk('span', 'jt');
  txt.style.cssText = 'flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap';
  const err = mk('span', 'err');
  err.style.display = 'none';
  const br = mk('span', 'br');
  br.style.cssText = 'flex:none;font-size:10.5px;font-variant-numeric:tabular-nums;opacity:.7';
  br.style.display = 'none';
  const prog = mk('span', 'prog');
  prog.style.display = 'none';
  root.append(st, txt, err, br, prog);
  return { root, st, txt, err, br, prog };
}

function patchItem(node, it, batch, job) {
  const st = ST_ICON[it.state] || '·';
  if (node.st.textContent !== st) node.st.textContent = st;

  const label = (batch ? it.name : it.title) || '';
  if (node.txt.textContent !== label) {
    node.txt.textContent = label;
    node.txt.title = label;
  }

  const okState = it.state === 'ok' || it.state === 'skip' || (batch && it.state === 'done');
  const cls = 'job-item' + (okState ? ' ok' : '') + (it.state === 'fail' ? ' fail' : '');
  if (node.root.className !== cls) node.root.className = cls;

  const em = it.error || '';
  if (node.err.textContent !== em) {
    node.err.textContent = em;
    node.err.title = em;
  }
  node.err.style.display = em ? '' : 'none';

  // 实际拿到的码率：低于所选档位时标黄，避免误以为下到了 320K
  let brt = '';
  if (!batch && it.br && (it.state === 'ok' || it.state === 'skip')) {
    const got = it.br > 320000 ? 'FLAC' : Math.round(it.br / 1000) + 'K';
    const wantBr = parseInt(job && job.quality, 10) || 0;
    brt = got;
    node.br.style.color = wantBr && it.br + 1000 < wantBr * 1000 ? '#e0a84a' : '#4caf50';
  }
  if (node.br.textContent !== brt) node.br.textContent = brt;
  node.br.style.display = brt ? '' : 'none';

  const p = batch && it.state === 'running' && it.total ? `${it.done}/${it.total}` : '';
  if (node.prog.textContent !== p) node.prog.textContent = p;
  node.prog.style.display = p ? '' : 'none';
}

/* ---------------- 登录 ---------------- */
$('#loginBtn').onclick = () => {
  if (state.login && state.login.logged) {
    if (confirm('退出当前账号？')) {
      api('/api/logout', {}).then(() => { state.login = { logged: false }; renderLogin(); toast('已退出'); });
    }
    return;
  }
  openLogin();
};

let qrTimer = null;
let clickTimer = null;

/* ---------------- 一键登录：开浏览器 → CDP 取 MUSIC_U ---------------- */
function renderOneClickPane() {
  const pane = $('#loginPane');
  pane.innerHTML = `
    <div class="qr-wrap">
      <p class="qr-tip">
        点按钮会弹出一个浏览器窗口<br>
        <span style="font-size:11.5px;opacity:.75">在里面登录网易云（手机号、App 扫码都行），登录成功后这里自动完成</span>
      </p>
      <button class="btn primary" id="oneClickBtn">打开浏览器登录</button>
      <p class="qr-tip" id="oneClickState" style="color:#8d8d97;font-size:11.5px;min-height:18px"></p>
    </div>`;
  $('#oneClickBtn').onclick = startBrowserLogin;
}

async function startBrowserLogin() {
  const st = $('#oneClickState');
  const btn = $('#oneClickBtn');
  if (btn) { btn.disabled = true; btn.textContent = '正在打开…'; }
  try {
    await apiPost('/api/login/browser');
    if (btn) btn.textContent = '已打开，等待登录…';
    if (st) {
      st.style.color = '#8d8d97';
      st.textContent = '请在弹出的窗口里登录，登录完不用管这里';
    }
    pollBrowser();
  } catch (e) {
    if (btn) { btn.disabled = false; btn.textContent = '打开浏览器登录'; }
    if (st) { st.style.color = '#e06a6a'; st.textContent = e.message; }
  }
}

function pollBrowser() {
  clearTimeout(clickTimer);
  clickTimer = setTimeout(async () => {
    if ($('#modalRoot').hidden) return;
    let d;
    try {
      d = await apiPost('/api/login/browser/status');
    } catch (e) {
      pollBrowser();
      return;
    }
    const st = $('#oneClickState');
    if (d.state === 'ok') {
      state.login = d.login;
      renderLogin();
      toast('登录成功' + (d.login && d.login.user ? '：' + d.login.user.nickname : ''));
      closeModal();
      return;
    }
    if (d.state === 'running' || d.state === 'idle') {
      pollBrowser();
      return;
    }
    if (st) {
      st.style.color = '#e06a6a';
      st.textContent = d.msg || '登录未完成，请重试';
    }
    const btn = $('#oneClickBtn');
    if (btn) { btn.disabled = false; btn.textContent = '重新打开浏览器登录'; }
  }, 1200);
}
async function openLogin() {
  const root = $('#modalRoot');
  root.hidden = false;
  root.innerHTML = `
    <div class="modal" style="width:min(460px,100%)">
      <div class="modal-head">
        <h3>登录网易云音乐</h3>
        <button class="close-x" data-close>×</button>
      </div>
      <div class="modal-body">
        <div class="tabs">
          <button class="tab active" data-kind="oneclick">一键登录</button>
          <button class="tab" data-kind="netease">App 扫码</button>
          <button class="tab" data-kind="cookie">粘贴 Cookie</button>
        </div>
        <div id="loginPane"></div>
        <p class="login-note">
          网易对第三方程序的扫码登录做了风控（8821），扫码多半走不通。首选「一键登录」，其次「粘贴 Cookie」。
        </p>
      </div>
    </div>`;
  root.querySelectorAll('[data-close]').forEach((b) => b.onclick = () => { stopQr(); closeModal(); });
  root.onclick = (e) => { if (e.target === root) { stopQr(); closeModal(); } };
  root.querySelectorAll('.tab').forEach((t) => {
    t.onclick = () => {
      root.querySelectorAll('.tab').forEach((x) => x.classList.remove('active'));
      t.classList.add('active');
      stopQr();
      const k = t.dataset.kind;
      if (k === 'cookie') renderCookiePane();
      else if (k === 'oneclick') renderOneClickPane();
      else startQr(k);
    };
  });
  renderOneClickPane();
}

let qrKind = 'netease';
async function startQr(kind) {
  qrKind = kind;
  const pane = $('#loginPane');
  pane.innerHTML = '<div class="qr-wrap"><div class="qr-box" id="qrBox"><span style="color:#666;font-size:12px">加载中…</span></div><p class="qr-tip">正在获取二维码…</p></div>';
  try {
    const d = await api('/api/login/qr?kind=' + kind);
    if (!d.img) {
      pane.innerHTML = `
      <div class="qr-wrap">
        <p class="qr-tip" style="color:#e0a05a;font-weight:600">当前 Python 环境缺少 qrcode 模块，无法生成二维码</p>
        <p class="qr-tip">在启动本工具的窗口里执行这条命令，然后重启即可：<br>
          <code style="display:inline-block;margin-top:7px;padding:5px 10px;border-radius:6px;background:rgba(255,255,255,.09);font-size:12.5px;user-select:all">python -m pip install qrcode pillow</code>
        </p>
        <p class="qr-tip" style="font-size:11.5px;opacity:.8">不想装的话，直接切「粘贴 Cookie」也能登录。</p>
        <button class="btn ghost" id="goCookieBtn" style="margin-top:8px">改用 Cookie 登录</button>
      </div>`;
      const b = $('#goCookieBtn');
      if (b) b.onclick = () => {
        stopQr();
        const ct = document.querySelector('#modalRoot .tab[data-kind="cookie"]');
        if (ct) ct.click();
      };
      return;
    }
    pane.innerHTML = `
    <div class="qr-wrap">
      <div class="qr-box" id="qrBox"><img src="${d.img}" alt="二维码"></div>
      <p class="qr-tip">
        打开 <b>网易云音乐 App</b> → 右上角「扫一扫」<br>
        <span style="font-size:11.5px;opacity:.75">扫完要在手机上点「确认登录」；登录后可选 320K / 无损</span>
      </p>
      <p class="qr-tip" id="qrState" style="color:#8d8d97;font-size:11.5px">等待扫码…</p>
    </div>`;
    pollQr(d.key, kind);
  } catch (e) {
    pane.innerHTML = `<p class="qr-tip" style="color:#e06a6a">${esc(e.message)}</p>
      <p class="qr-tip">可以改用「粘贴 Cookie」登录：浏览器登录 music.163.com 后，
      按 F12 → Application → Cookies，复制 <b>MUSIC_U</b> 的值粘贴进去。</p>`;
  }
}

function stopQr() { clearTimeout(qrTimer); qrTimer = null; clearTimeout(clickTimer); clickTimer = null; }

function pollQr(key, kind) {
  stopQr();
  qrTimer = setTimeout(async () => {
    if ($('#modalRoot').hidden) return;
    try {
      const d = await api('/api/login/check?key=' + encodeURIComponent(key) + '&kind=' + kind);
      if (d.code === 803) {
        state.login = d.login || { logged: true };
        renderLogin();
        toast('登录成功' + (state.login.user ? '：' + state.login.user.nickname : ''));
        closeModal();
        return;
      }
      const st = $('#qrState');
      if (st) {
        if (d.code === 802) st.textContent = '已扫码，请在手机上确认…';
        else if (d.code === 800) {
          st.textContent = '二维码已过期';
          const box = $('#qrBox');
          if (box && !box.querySelector('.qr-expired')) {
            const div = document.createElement('div');
            div.className = 'qr-expired';
            div.innerHTML = '二维码已过期<br><button class="btn mini" id="renewQr">点击刷新</button>';
            box.appendChild(div);
            div.querySelector('#renewQr').onclick = () => startQr(kind);
          }
          return;
        } else st.textContent = '等待扫码…';
      }
      pollQr(key, kind);
    } catch (e) {
      qrTimer = setTimeout(() => pollQr(key, kind), 2500);
    }
  }, 1800);
}

function renderCookiePane() {
  const pane = $('#loginPane');
  pane.innerHTML = `
    <ol class="cookie-steps">
      <li>点下面按钮打开网易云网页版，用<b>手机号</b>或<b>App 扫码</b>登录（在你自己的浏览器里操作）</li>
      <li>登录后按 <b>F12</b> → <b>Application / 应用</b> → 左侧 <b>Cookies</b> → <b>https://music.163.com</b></li>
      <li>找到 <b>MUSIC_U</b> 一行，把它的值（或整行）粘到下面，点「导入登录」</li>
    </ol>
    <div style="margin:0 0 10px;display:flex;gap:8px;flex-wrap:wrap">
      <a class="btn mini" href="https://music.163.com/#/login" target="_blank" rel="noopener"
         style="display:inline-flex;align-items:center;text-decoration:none">打开网易云网页版登录</a>
      <button class="btn mini" id="pasteClip">从剪贴板粘贴</button>
    </div>
    <textarea class="cookie" id="cookieInput" placeholder="MUSIC_U=xxxxx; __csrf=xxxxx（也可以只粘 MUSIC_U 的值）"></textarea>
    <div style="display:flex;justify-content:flex-end;margin-top:14px">
      <button class="btn primary" id="cookieOk">导入登录</button>
    </div>`;
  const pb = $('#pasteClip');
  if (pb) pb.onclick = async () => {
    try {
      const t = await navigator.clipboard.readText();
      if (!t || !t.trim()) { toast('剪贴板是空的'); return; }
      $('#cookieInput').value = t.trim();
      toast('已填入，点「导入登录」');
    } catch (e) {
      toast('浏览器不允许读剪贴板，请点输入框按 Ctrl+V', true);
    }
  };
  $('#cookieOk').onclick = async () => {
    const v = $('#cookieInput').value.trim();
    if (!v) { toast('先粘贴 Cookie'); return; }
    try {
      const d = await api('/api/login/cookie', { cookie: v });
      state.login = d.login;
      renderLogin();
      toast('登录成功' + (d.login.user ? '：' + d.login.user.nickname : ''));
      closeModal();
    } catch (e) { toast(e.message, true); }
  };
}

/* ---------------- 顶栏按钮 ---------------- */
$('#backBtn').onclick = backToLibrary;
$('#rescanBtn').onclick = () => rescan(false);

/* ---------------- 搜索 / 筛选 / 排序 ---------------- */
let searchTimer = null;
$('#libSearch').oninput = (e) => {
  const v = e.target.value;
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => { state.query = v; renderLibrary(); }, 120);
};
$('#libSearch').onkeydown = (e) => {
  if (e.key === 'Escape') {
    e.target.value = '';
    state.query = '';
    renderLibrary();
  }
};
$('#artistBtn').onclick = openArtistPicker;
$('#sortBy').onchange = (e) => { state.sort = e.target.value; renderLibrary(); };
$('#sortBy').value = state.sort;
$('#openLibBtn').onclick = async () => {
  const album = state.currentAlbum;
  if (album) return revealDir(album.dir);
  // 打开音乐库根目录
  try { await api('/api/album/reveal', { dir: '' }); } catch (e) { toast(e.message, true); }
};

/* ---------------- 本地歌单 ---------------- */
let plState = { list: [], curId: null };

async function openPlaylists(selectId) {
  const root = $('#modalRoot');
  root.hidden = false;
  root.innerHTML = `
    <div class="modal pl-modal">
      <div class="modal-head">
        <h3>本地歌单</h3>
        <button class="close-x" data-close>×</button>
      </div>
      <div class="modal-body pl-body">
        <aside class="pl-side">
          <div class="pl-new">
            <input id="plNewName" placeholder="新歌单名称" maxlength="40">
            <button class="btn mini primary" id="plNewBtn">新建</button>
          </div>
          <div class="pl-list" id="plList"></div>
        </aside>
        <section class="pl-main" id="plMain"></section>
      </div>
    </div>`;
  root.querySelectorAll('[data-close]').forEach((b) => (b.onclick = closeModal));
  $('#plNewBtn').onclick = createPlaylist;
  $('#plNewName').onkeydown = (e) => { if (e.key === 'Enter') createPlaylist(); };
  plState.curId = selectId || plState.curId;
  await refreshPlaylists(selectId);
}

async function createPlaylist() {
  const name = ($('#plNewName').value || '').trim();
  if (!name) { toast('先写个歌单名', true); return; }
  try {
    const d = await api('/api/playlists/create', { name });
    $('#plNewName').value = '';
    await refreshPlaylists(d.id);
    toast('已创建：' + d.name);
  } catch (e) { toast(e.message, true); }
}

async function refreshPlaylists(selectId) {
  let d;
  try { d = await api('/api/playlists'); } catch (e) { toast(e.message, true); return; }
  plState.list = d.playlists || [];
  if (selectId) plState.curId = selectId;
  if (!plState.list.some((p) => p.id === plState.curId)) {
    plState.curId = plState.list[0] ? plState.list[0].id : null;
  }
  renderPlSide();
  renderPlMain();
}

function renderPlSide() {
  const box = $('#plList');
  if (!box) return;
  if (!plState.list.length) {
    box.innerHTML = '<p class="pl-empty sm">还没有歌单</p>';
    return;
  }
  box.innerHTML = plState.list.map((p) => `
    <button class="pl-item${p.id === plState.curId ? ' active' : ''}" data-id="${p.id}">
      <span class="pl-name">${esc(p.name)}</span>
      <span class="pl-count">${p.count}</span>
    </button>`).join('');
  box.querySelectorAll('.pl-item').forEach((el) => {
    el.onclick = () => { plState.curId = el.dataset.id; renderPlSide(); renderPlMain(); };
  });
}

function renderPlMain() {
  const box = $('#plMain');
  if (!box) return;
  const pl = plState.list.find((p) => p.id === plState.curId);
  if (!pl) {
    box.innerHTML = '<div class="pl-empty">左侧新建一个歌单，或在专辑页点「加入歌单」</div>';
    return;
  }
  const rows = pl.tracks.length
    ? pl.tracks.map((t, i) => `
      <div class="pl-tr" data-i="${i}">
        <span class="idx">${String(i + 1).padStart(2, '0')}</span>
        <span class="tt">${esc(t.title)}<em>${esc(t.artist || '')}</em></span>
        <span class="ta">${esc(t.album || '')}</span>
        <span class="td">${t.duration ? fmtTime(t.duration / 1000) : ''}</span>
        <button class="icon-btn rm" title="从歌单移除">✕</button>
      </div>`).join('')
    : '<div class="pl-empty">空歌单，去专辑页把歌加进来</div>';

  box.innerHTML = `
    <div class="pl-head">
      <div class="pl-title">
        <h4>${esc(pl.name)}</h4>
        <p>${pl.count} 首${pl.missing ? ` · ${pl.missing} 首文件缺失` : ''}${pl.createdAt ? ' · ' + esc(pl.createdAt) : ''}</p>
      </div>
      <div class="pl-acts">
        <button class="btn mini primary" id="plPlay" ${pl.count ? '' : 'disabled'}>▶ 播放</button>
        <button class="btn mini" id="plM3u" ${pl.count ? '' : 'disabled'}>导出 m3u</button>
        <button class="btn mini" id="plRename">重命名</button>
        <button class="btn mini" id="plDelete">删除</button>
      </div>
    </div>
    <div class="pl-tracks">${rows}</div>`;

  if (pl.count) {
    $('#plPlay').onclick = () => {
      closeModal();
      playFrom(pl.tracks, 0, { cover: pl.tracks[0].cover || '', artist: '' });
      toast('正在播放歌单：' + pl.name);
    };
    $('#plM3u').onclick = () => {
      location.href = '/api/playlists/m3u?id=' + encodeURIComponent(pl.id);
    };
  }
  $('#plRename').onclick = async () => {
    const name = (window.prompt('新的歌单名称', pl.name) || '').trim();
    if (!name || name === pl.name) return;
    try { await api('/api/playlists/rename', { id: pl.id, name }); await refreshPlaylists(pl.id); }
    catch (e) { toast(e.message, true); }
  };
  $('#plDelete').onclick = async () => {
    if (!window.confirm(`删除歌单「${pl.name}」？（只删歌单，不动音乐文件）`)) return;
    try {
      await api('/api/playlists/delete', { id: pl.id });
      plState.curId = null;
      await refreshPlaylists();
      toast('已删除');
    } catch (e) { toast(e.message, true); }
  };

  box.querySelectorAll('.pl-tr').forEach((el) => {
    const i = +el.dataset.i;
    el.onclick = () => {
      closeModal();
      playFrom(pl.tracks, i, { cover: pl.tracks[i].cover || '', artist: '' });
    };
    el.querySelector('.rm').onclick = async (ev) => {
      ev.stopPropagation();
      const t = pl.tracks[i];
      try {
        await api('/api/playlists/remove', { id: pl.id, dir: t.dir, file: t.file });
        await refreshPlaylists(pl.id);
        toast('已移出歌单');
      } catch (e) { toast(e.message, true); }
    };
  });
}

async function addAlbumToPlaylist(a) {
  if (!a) return;
  let pls = [];
  try { pls = (await api('/api/playlists')).playlists || []; } catch (e) { toast(e.message, true); return; }
  const root = $('#modalRoot');
  root.hidden = false;
  root.innerHTML = `
    <div class="modal" style="width:min(460px,100%)">
      <div class="modal-head">
        <h3>加入歌单</h3>
        <button class="close-x" data-close>×</button>
      </div>
      <div class="modal-body">
        <p class="qr-tip" style="text-align:left;margin:0 0 12px">把《${esc(a.name)}》的 ${a.count} 首加进：</p>
        <div class="pl-pick" id="plPick">
          ${pls.length
            ? pls.map((p) => `<button class="pl-item" data-id="${p.id}">
                <span class="pl-name">${esc(p.name)}</span>
                <span class="pl-count">${p.count}</span></button>`).join('')
            : '<p class="pl-empty sm">还没有歌单，下面新建一个</p>'}
        </div>
        <div class="pl-new" style="margin-top:12px">
          <input id="apNewName" placeholder="新建歌单并加入" maxlength="40">
          <button class="btn mini primary" id="apNewBtn">新建</button>
        </div>
      </div>
    </div>`;
  root.querySelectorAll('[data-close]').forEach((b) => (b.onclick = closeModal));

  const refs = a.tracks.map((t) => ({ dir: a.dir, file: t.file, title: t.title }));
  const doAdd = async (id) => {
    try {
      const d = await api('/api/playlists/add', { id, tracks: refs });
      toast(`已加入 ${d.added} 首` + (d.dup ? `，${d.dup} 首已存在` : ''));
      closeModal();
    } catch (e) { toast(e.message, true); }
  };
  $('#plPick').querySelectorAll('.pl-item').forEach((el) => {
    el.onclick = () => doAdd(el.dataset.id);
  });
  $('#apNewBtn').onclick = async () => {
    const name = ($('#apNewName').value || '').trim();
    if (!name) { toast('先写个歌单名', true); return; }
    try {
      const d = await api('/api/playlists/create', { name });
      await doAdd(d.id);
    } catch (e) { toast(e.message, true); }
  };
}

/* ---------------- 设置：音乐库位置 ---------------- */
async function openSettings() {
  let st = {};
  try { st = await api('/api/state'); } catch (e) { toast(e.message, true); return; }
  const root = $('#modalRoot');
  root.hidden = false;
  root.innerHTML = `
    <div class="modal" style="width:min(560px,100%)">
      <div class="modal-head">
        <h3>设置</h3>
        <button class="close-x" data-close>×</button>
      </div>
      <div class="modal-body">
        <label class="set-label" for="setLib">音乐库位置</label>
        <div class="set-row">
          <input id="setLib" value="${esc(st.libraryPath || '')}" spellcheck="false">
          <button class="btn mini" id="setPick">浏览…</button>
        </div>
        <p class="set-hint">
          切换后立即生效，<b>不会搬动已有文件</b>。当前已收录 ${(st.albums || []).length} 张专辑。<br>
          换到新目录后需要重新把专辑下进去（或手动把旧的 <code>library</code> 目录内容移过去）。
        </p>
        <div class="set-acts">
          <button class="btn" id="setReset">恢复默认</button>
          <button class="btn primary" id="setSave">保存</button>
        </div>
      </div>
    </div>`;
  root.querySelectorAll('[data-close]').forEach((b) => (b.onclick = closeModal));

  $('#setPick').onclick = async () => {
    const btn = $('#setPick');
    btn.disabled = true;
    try {
      const d = await api('/api/pick-dir', { start: $('#setLib').value || '' });
      if (d.path) $('#setLib').value = d.path;
    } catch (e) {
      toast('无法打开选择框，请直接粘贴路径', true);
    } finally { btn.disabled = false; }
  };
  $('#setReset').onclick = () => { $('#setLib').value = ''; $('#setSave').click(); };
  $('#setSave').onclick = async () => {
    try {
      const d = await api('/api/settings', { libraryDir: $('#setLib').value.trim() });
      $('#libPathHint').textContent = d.libraryPath || '';
      await rescan(true);
      closeModal();
      toast(`音乐库已切换到 ${d.libraryPath}（${d.albums} 张专辑）`);
    } catch (e) { toast(e.message, true); }
  };
}

$('#playlistsBtn').onclick = () => openPlaylists();
$('#settingsBtn').onclick = openSettings;
$('#addToPlBtn').onclick = () => addAlbumToPlaylist(state.currentAlbum);

/* ---------------- 音质检测：账号在服务端实际能拿到什么 ---------------- */
const LEVEL_LABEL = {
  standard: ['标准', '128K'],
  higher: ['较高', '192K'],
  exhigh: ['极高', '320K'],
  lossless: ['无损', 'FLAC'],
};

async function openProbe() {
  const root = $('#modalRoot');
  root.hidden = false;
  root.innerHTML = `
    <div class="modal" style="width:min(600px,100%)">
      <div class="modal-head">
        <h3>音质检测</h3>
        <button class="close-x" data-close>×</button>
      </div>
      <div class="modal-body">
        <p class="qr-tip" style="text-align:left;margin:0 0 12px">
          用多首样本实测当前账号能拿到什么码率。<br>
          <span style="font-size:11.5px;opacity:.75">
            免费曲目本来就给 320K，判断会员要看<b>VIP 专享曲目</b>那一行。
          </span>
        </p>
        <div id="probeBody"><p class="qr-tip">检测中，约 2 秒…</p></div>
        <div style="display:flex;gap:8px;margin-top:16px;padding-top:14px;border-top:1px solid var(--line)">
          <input id="probeSid" placeholder="粘贴歌曲 id 或歌曲链接，单独检测这一首"
            style="flex:1;min-width:0;background:rgba(255,255,255,.05);border:1px solid var(--line);
                   color:var(--text);border-radius:9px;padding:8px 11px;font-size:12.5px;outline:none">
          <button class="btn" id="probeGo">检测这首</button>
        </div>
      </div>
    </div>`;
  root.querySelectorAll('[data-close]').forEach((b) => (b.onclick = closeModal));
  $('#probeGo').onclick = () => {
    const raw = ($('#probeSid').value || '').trim();
    const m = raw.match(/(?:[?&#]id=|\/song\/|\/song\?id=)?(\d{4,})/);
    if (!m) return toast('没识别出歌曲 id', true);
    probeInto(m[1]);
  };
  $('#probeSid').onkeydown = (e) => { if (e.key === 'Enter') $('#probeGo').click(); };
  probeInto('');
}

async function probeInto(sid) {
  const box = $('#probeBody');
  box.innerHTML = `<p class="qr-tip">检测中，约 2 秒…</p>`;
  try {
    const d = await api('/api/quality/probe' + (sid ? '?id=' + encodeURIComponent(sid) : ''));
    renderProbe(d);
  } catch (e) {
    box.innerHTML = `<p class="qr-tip" style="color:#e06a6a">${esc(e.message)}</p>`;
  }
}

function probeBr(v) {
  if (!v) return '—';
  return (v / 1000).toFixed(0) + 'K';
}

function renderProbe(d) {
  const box = $('#probeBody');
  if (!box) return;
  const order = ['standard', 'higher', 'exhigh', 'lossless'];
  const single = !!d.song;

  // 四档汇总：best=该档最高实测码率，hits=真正达到标称的样本数
  const rows = order.map((lv) => {
    const r = (d.levels || {})[lv] || {};
    const [name, tag] = LEVEL_LABEL[lv];
    const hit = d.best === lv && r.hits;
    const usable = r.hits > 0;
    const color = hit ? '#4caf50' : (usable ? 'inherit' : '#8d8d97');
    const cnt = single ? (usable ? '可下' : '不可用') : `${r.hits || 0}/${r.total || 0} 首`;
    return `<div style="display:flex;align-items:center;gap:10px;padding:9px 12px;border-radius:8px;
        background:${hit ? 'rgba(236,65,65,.10)' : 'rgba(255,255,255,.04)'};margin-bottom:6px">
      <span style="flex:1;color:${usable ? 'inherit' : '#8d8d97'}">${name}
        <span style="opacity:.55;font-size:11.5px">${tag}</span></span>
      <span style="font-size:11px;color:#8d8d97;width:62px;text-align:right">${cnt}</span>
      <span style="font-variant-numeric:tabular-nums;width:56px;text-align:right;color:${color}">${usable ? probeBr(r.br) : '—'}</span>
    </div>`;
  }).join('');

  // 样本明细：能看出「有的歌就是只有 128K」，不被单曲误导
  const items = (d.samples || []).map((s) => {
    const vip = s.fee === 1 || s.fee === 4;
    const cap = s.maxBr ? probeBr(s.maxBr) : '不可用';
    const stored = s.storedBr ? probeBr(s.storedBr) : '';
    const same = s.storedBr && s.maxBr && Math.abs(s.storedBr - s.maxBr) < 1000;
    // 只有「本来就拿高码率且现在仍拿得到」才算好消息
    const good = same && s.storedBr >= 320000;
    const tail = stored
      ? `<span style="font-size:11px;color:${good ? '#4caf50' : '#8d8d97'}">
           已下载 ${stored}${same ? ' · 一致' : ' · 现在 ' + cap}</span>`
      : `<span style="font-size:11px;color:#8d8d97">现在 <b>${cap}</b></span>`;
    return `<div style="display:flex;align-items:center;gap:8px;padding:5px 2px;font-size:12px">
      <span style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">
        ${esc(s.name || s.id)}
        ${vip ? '<span style="font-size:10.5px;color:#e0a84a;border:1px solid rgba(224,168,74,.45);border-radius:4px;padding:0 4px;margin-left:5px">VIP</span>' : ''}
      </span>${tail}</div>`;
  }).join('');

  const u = d.login && d.login.user;
  const who = u ? `已登录：${esc(u.nickname || u.id)}` : '未登录';

  let vtext = '', vcolor = '#8d8d97', vipLine = '', note = '';

  if (single) {
    // 单曲模式：只说这一首，不下账号层面的结论
    vtext = d.maxBr ? `这首歌最高可得 ${probeBr(d.maxBr)}` : '这首歌拿不到播放地址';
    vcolor = d.flac ? '#4caf50' : (d.maxBr >= 320000 ? '#4caf50' : (d.maxBr ? '#e0a84a' : '#e06a6a'));
    vipLine = d.maxBr >= 320000
      ? '这首歌在当前账号下可正常下载到该档位。'
      : '单曲上限受版权授权限制，只有 128K 不代表账号没有会员——换一首 VIP 曲目再试更准。';
    note = d.flac ? '' : '无损 FLAC 只在曲目本身有无损母带时才会返回。';
  } else {
    const VT = {
      lossless: ['账号可下无损 FLAC', '#4caf50'],
      hq: [`账号最高可得 ${probeBr(d.maxBr)}（极高）`, '#4caf50'],
      standard: ['账号最高只有 128K', '#e0a84a'],
      none: ['所有档位都拿不到地址', '#e06a6a'],
    };
    [vtext, vcolor] = VT[d.verdict] || VT.none;

    if (d.vipState === 'ok') {
      vipLine = `<b style="color:#4caf50">会员权益已生效</b>　VIP 专享曲目已放开到 ${probeBr(d.vipMaxBr)}`;
    } else if (d.vipState === 'limited') {
      vipLine = `<b style="color:#e0a84a">VIP 专享曲目未放开</b>　仍被压到 ${probeBr(d.vipMaxBr)}`;
      note = '免费曲目给 320K 是普通账号本来就有的权限，不代表会员已到账。';
    } else if (d.vipState === 'none') {
      vipLine = `<b style="color:#e06a6a">VIP 专享曲目拿不到地址</b>　账号无该曲目版权或未登录`;
    } else {
      vipLine = `<span style="opacity:.75">未取到 VIP 专享样本，无法判断会员权益</span>`;
    }
  }

  box.innerHTML = `
    <div style="padding:12px 14px;border-radius:10px;background:rgba(255,255,255,.05);margin-bottom:12px">
      <div style="font-size:15px;font-weight:600;color:${vcolor}">${vtext}</div>
      <div style="font-size:12px;margin-top:6px;line-height:1.7">${vipLine}</div>
      ${note ? `<div style="font-size:11.5px;margin-top:6px;opacity:.72;line-height:1.65">${note}</div>` : ''}
    </div>
    ${rows}
    <div style="margin-top:14px;font-size:11.5px;color:#8d8d97;display:flex;justify-content:space-between">
      <span>样本明细${d.fromLibrary ? '（取自你的音乐库）' : (single ? '' : '（内置样本）')}</span>
      <span>${who}</span>
    </div>
    <div style="margin-top:4px">${items}</div>`;
}

$('#probeBtn').onclick = openProbe;

document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && !$('#modalRoot').hidden) { stopQr(); closeModal(); }
});

/* ---------------- 启动 ---------------- */
loadState().then(() => pollJobs()).catch((e) => toast('加载失败：' + e.message, true));
setInterval(() => { if ($('#jobs').children.length) pollJobs(); }, 5000);
