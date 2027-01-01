/* WOOF 介面：對話、串流、工具卡片、模型選單、插件、設定、任務與額度。 */
'use strict';
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
// 後端位址與 token 由 prefs.js 準備好（桌面版來自 preload，埠每次隨機；瀏覽器版同主機＋網址上的 token）
const CONN = window.WOOF_CONN || { base: '', token: new URLSearchParams(location.search).get('token') || '' };
const REMOTE_KEY = 'woof.remoteBase';
const LOGIN_KEY = 'woof.login';
let TOKEN = CONN.token;
let BASE = CONN.base;
const D = window.woofDesktop || null;
const ASKDONE_TTL = 8000;   // 已回答的卡片留在畫面上多久（毫秒）
const NL = String.fromCharCode(10);
const ico = (name, cls = '') => `<svg class="${cls}"><use href="#i-${name}"/></svg>`;

const EFFORT_LABEL = { none: '關', off: '關', on: '開', minimal: '最小', low: '低', medium: '中', high: '高', xhigh: '極高', max: '最高', ultra: '超高' };
const EFFORT_SCALE = ['minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra'];
const EFFORT_HINT = { on: '開啟思考，先推理再回答', off: '不思考，最快', none: '不思考，最快', minimal: '幾乎不思考', low: '快速回答', medium: '一般難度', high: '仔細推理', xhigh: '更深入推理', max: '想得更久', ultra: '想最久，慢但最完整' };
const TOOL_ICON = { delegate_task: '🤖', terminal: '⌨️', read_file: '📄', write_file: '✏️', patch: '🩹', search_files: '🔎', list_tree: '🗂️', skill_view: '📘',
  skills_list: '📚', web_search: '🌐', web_extract: '🌐', vision_analyze: '👁️', view_page: '🖼️', watch_video: '🎬', computer_use: '🖥️', Bash: '⌨️', Read: '📄', Write: '✏️',
  Edit: '🩹', Grep: '🔎', Glob: '🔎', WebSearch: '🌐', WebFetch: '🌐', Task: '🤖', TodoWrite: '📝' };
const BACKEND_LABEL = { openai_compat: 'OpenAI 相容 API', anthropic: 'Anthropic', claude_cli: 'Claude Code CLI' };
const TOOL_POOL_LABEL = { firecrawl: 'Firecrawl', tavily: 'Tavily' };
const TOOL_POOL_DESC = { firecrawl: '網頁搜尋與擷取', tavily: '網頁搜尋' };

localStorage.removeItem('woof.perm'); localStorage.removeItem('woof.effortWant'); localStorage.removeItem('woof.model');   // 舊版把權限、強度、模型記成全域，會帶到別的對話
const S = {
  draft: {}, follow: true, chatShow: {},
  models: [], vendors: [], backends: [], plugins: [], keys: {}, sessions: [], sid: null, msgs: [],
  running: new Set(), live: {}, wait: {}, prep: {}, stage: {}, tools: {}, errors: {}, usage: {}, attach: [], plugFilter: '全部', ws: null, approvals: {}, asks: {}, askDone: {}, todos: {}, planOn: {}, gate: {}, subOpen: new Set(), subShut: new Set(), act: {}, groups: [], drag: null,
  modelId: null, workdir: '', tasks: [], queue: {}, srvQ: {}, resumeHide: {}, interrupting: {}, askDraft: {}, askSel: {},
  pins: new Set(JSON.parse(localStorage.getItem('woof.pins') || '[]')),
  profile: null,
  cfg: null, dirty: false, setSec: localStorage.getItem('woof.setSec') || 'vendors', openVendors: new Set(),
  openPlugins: new Set(), chatgptStatus: null,
};

// ---- 分頁：一個視窗可以同時開幾個對話。每個分頁各自記住自己的訊息、捲動位置、草稿與附件；
//      S.sid／S.msgs／S.follow／S.attach／S.draft／S.liveThink 都指向「目前這個分頁」，
//      所以右側面板、TODO、額度、終端機一律跟著目前的分頁走，不會指錯對話。
const TAB_MAX = 4;
S.tabs = []; S.tab = 0;
// 輸入框草稿：每個對話各自記在本機，重新整理、重開 WOOF 都還在；還沒送出的新對話記在 '__new'
const DRAFTS_KEY = 'woof.drafts';
let DRAFTS = {};
try { const d = JSON.parse(localStorage.getItem(DRAFTS_KEY) || '{}'); if (d && typeof d === 'object') DRAFTS = d; } catch { DRAFTS = {}; }
const draftGet = (sid) => DRAFTS[sid || '__new'] || '';
function draftPut(sid, text) {
  const k = sid || '__new';
  if (text && text.trim()) DRAFTS[k] = text; else delete DRAFTS[k];
  try { localStorage.setItem(DRAFTS_KEY, JSON.stringify(DRAFTS)); } catch {}
}
// 把目前輸入框的字記到目前分頁的對話底下（打字、換對話、換分頁、關視窗前呼叫）
function draftFlush() {
  const t = S.tabs[S.tab];
  if (!t || t.page) return;
  t.text = input.value;
  draftPut(t.sid, input.value);
}
// 還沒送出的圖片、附件也跟著對話走：同一個分頁換對話時收起來，切回這個對話再放回去。
// 另外存一份在本機（IndexedDB，圖片可能很大放不進 localStorage），重開 WOOF 也還在；送出或刪掉就清掉
const ATTS = new Map();
const ATT_DB = new Promise((ok) => {
  try {
    const r = indexedDB.open('woof-attach', 1);
    r.onupgradeneeded = () => r.result.createObjectStore('att');
    r.onsuccess = () => ok(r.result); r.onerror = () => ok(null);
  } catch { ok(null); }
});
async function attDb(mode, fn) {
  const db = await ATT_DB; if (!db) return undefined;
  return new Promise((ok) => {
    try {
      const tx = db.transaction('att', mode); const req = fn(tx.objectStore('att'));
      tx.oncomplete = () => ok(req && req.result); tx.onerror = tx.onabort = () => ok(undefined);
    } catch { ok(undefined); }
  });
}
function attStore(k, attach, files) {
  const keep = (files || []).filter((f) => f.path && f.up !== 'busy' && f.up !== 'fail');
  if ((attach || []).length || keep.length) attDb('readwrite', (st) => st.put({ attach: attach || [], files: keep }, k));
  else attDb('readwrite', (st) => st.delete(k));
}
function attPark(t) {
  const k = t.sid || '__new';
  if ((t.attach || []).length || (t.files || []).length) ATTS.set(k, { attach: t.attach, files: t.files }); else ATTS.delete(k);
}
function attLoad(t) {
  const k = t.sid || '__new';
  const a = ATTS.get(k); ATTS.delete(k);
  t.attach = a ? a.attach : []; t.files = a ? a.files : [];
  if (!a) attRestore(t);
}
// 從本機放回來（重開 WOOF、或這次還沒在記憶體裡）：放回前分頁換了對話、或已經加了新的圖就不動
async function attRestore(t) {
  const k = t.sid || '__new';
  const a = await attDb('readonly', (st) => st.get(k));
  if (!a || (t.sid || '__new') !== k || (t.attach || []).length || (t.files || []).length) return;
  t.attach = a.attach || []; t.files = a.files || [];
  if (t === tab()) renderAttach();
}
// 對話已經刪掉的附件一起清掉
async function attPrune(ids) {
  const keys = await attDb('readonly', (st) => st.getAllKeys()) || [];
  for (const k of keys) if (k !== '__new' && !ids.has(k.replace(/^q:/, ''))) attDb('readwrite', (st) => st.delete(k));
}
// page：插件頁面的分頁（例如五子棋），這種分頁沒有對話
const tabNew = (sid, page) => ({ sid: sid || null, page: page || '', msgs: [], follow: true, attach: [], files: [], draft: {}, liveThink: null, top: 0, loaded: false, text: page ? '' : draftGet(sid) });
const tab = () => S.tabs[S.tab] || (S.tabs[S.tab] = tabNew(null));
const tabOf = (sid) => (sid ? S.tabs.find((t) => t.sid === sid) : null);
// 對話還沒開始就先調設定（工具、上下文、插件、工作目錄…）時預先建好的對話。
// 真的改了設定（或送出訊息）就留著；什麼都沒改就切走或關分頁，把這個空對話刪掉，側欄不會多出空對話
const PRE = new Set((() => { try { return JSON.parse(localStorage.getItem('woof.premade') || '[]'); } catch { return []; } })());
const savePre = () => { try { localStorage.setItem('woof.premade', JSON.stringify([...PRE])); } catch {} };
for (const k of ['sid', 'msgs', 'follow', 'attach', 'files', 'draft', 'liveThink']) {
  Object.defineProperty(S, k, { configurable: true, get: () => tab()[k], set: (v) => { tab()[k] = v; } });
}
function saveTabs() {
  localStorage.setItem('woof.tabs', JSON.stringify(S.tabs.map((t) => (t.page ? 'page:' + t.page : t.sid || null))));
  localStorage.setItem('woof.tab', String(S.tab));
}
// 重開程式：把上次開的分頁放回來（對話已經被刪掉的丟掉），作用中的分頁不一定是第一個
function restoreTabs() {
  let arr = [];
  try { const raw = JSON.parse(localStorage.getItem('woof.tabs') || '[]'); if (Array.isArray(raw)) arr = raw; } catch { arr = []; }
  const ids = new Set(S.sessions.map((s) => s.id));
  // 對話已經刪掉的草稿一起清掉
  const stale = Object.keys(DRAFTS).filter((k) => k !== '__new' && !ids.has(k));
  if (stale.length && S.sessions.length) { stale.forEach((k) => delete DRAFTS[k]); try { localStorage.setItem(DRAFTS_KEY, JSON.stringify(DRAFTS)); } catch {} }
  if (S.sessions.length) attPrune(ids);
  queueRestore();
  const pages = new Set(uiPlugins().map((p) => p.ui.page));
  const tabs = arr.slice(0, TAB_MAX)
    .filter((sid) => !(typeof sid === 'string' && sid.startsWith('page:') && !pages.has(sid.slice(5))))
    .map((sid) => (typeof sid === 'string' && sid.startsWith('page:') ? tabNew(null, sid.slice(5))
      : tabNew(typeof sid === 'string' && ids.has(sid) ? sid : null)));
  S.tabs = tabs.length ? tabs : [tabNew(null)];
  const i = Number(localStorage.getItem('woof.tab'));
  S.tab = Number.isInteger(i) && i >= 0 && i < S.tabs.length ? i : 0;
  if (!PANE2) S.tabs.forEach((t) => { if (!t.page) attRestore(t); });
}
// ── 並排兩個對話：右半邊是同一支畫面的 iframe（網址帶 ?pane=2&sid=…），
//    它只顯示對話區，後端位址與 token 由母視窗帶過去（iframe 拿不到桌面版 preload）。
const PANE2 = new URLSearchParams(location.search).get('pane') === '2';
if (PANE2) document.body.classList.add('pane2');

function ensurePanes() {
  let panes = $('#panes');
  if (panes) return panes;
  const chatEl = $('#chat'), compEl = $('.composer'), view = $('#chatView');
  panes = document.createElement('div'); panes.id = 'panes'; panes.className = 'panes';
  const a = document.createElement('div'); a.id = 'paneA'; a.className = 'pane';
  view.insertBefore(panes, chatEl);
  panes.appendChild(a);
  a.appendChild(chatEl);
  a.appendChild(compEl);
  return panes;
}

function closeSplit() {
  const b = $('#paneB');
  if (b) b.remove();
  S.split = null;
  renderTabbar();
}

function openSplit(sid) {
  if (!sid) return;
  const panes = ensurePanes();
  let b = $('#paneB');
  if (!b) { b = document.createElement('div'); b.id = 'paneB'; b.className = 'pane'; panes.appendChild(b); }
  const s = S.sessions.find((x) => x.id === sid);
  const conn = window.WOOF_CONN || {};
  const q = new URLSearchParams({ pane: '2', sid, token: conn.token || '', base: conn.base || '' });
  b.innerHTML = `<div class="phead">${ico('chat')}<span class="ptitle"></span>`
    + `<span class="pclose" data-splitclose title="關閉並排">${ico('x')}</span></div>`
    + `<iframe src="index.html?${esc(q.toString())}" title="並排對話"></iframe>`;
  $('.ptitle', b).textContent = (s && s.title) || '新對話';
  S.split = sid;
  renderTabbar();
}

function toggleSplit() {
  if (S.split) { closeSplit(); return; }
  // 用「不是目前這個」的分頁來並排；只有一個分頁就並排自己（例如邊看邊問）
  const other = S.tabs.filter((t) => t.sid && t.sid !== S.sid).pop();
  const sid = other ? other.sid : S.sid;
  if (!sid) { notify('info', '還沒有對話', '先開一個有訊息的對話，再按並排。'); return; }
  openSplit(sid);
}

function renderTabbar() {
  const bar = $('#tabbar'); if (!bar) return;
  bar.innerHTML = S.tabs.map((t, i) => {
    const s = t.sid ? S.sessions.find((x) => x.id === t.sid) : null;
    const title = t.page ? pageLabel(t.page) : (t.sid && s && s.title) || '新對話';
    const run = !!(t.sid && S.running.has(t.sid));
    const wait = !!(t.sid && (Object.values(S.asks).some((a) => a.session_id === t.sid) || Object.values(S.approvals).some((a) => a.session_id === t.sid)));
    return `<div class="tab${i === S.tab ? ' on' : ''}" data-tab="${i}" title="${esc(title)}">`
      + (run ? '<i class="run"></i>' : wait ? '<i class="wait"></i>' : '')
      + `<span class="tt">${esc(title)}</span><span class="tx" data-tabx="${i}" title="關閉分頁">${ico('x')}</span></div>`;
  }).join('') + '<span class="tabnew" data-tabnew title="開新分頁：新對話，或挑一個對話">＋</span>'
    + `<span class="tabsp${S.split ? ' on' : ''}" data-split title="並排另一個對話">${ico('split')}</span>`;
}
// 先顯示分頁，再載入紀錄；晚回來的歷史只更新自己的分頁。
async function showTab(i, fresh) {
  S.tab = i;
  const t = tab(), sid = t.sid;
  S.progTop = null; S.lastTop = null;
  if (fresh) { t.loaded = false; t.loadRequest = null; }
  t.loadError = '';
  const needsLoad = !!sid && !t.loaded;
  localStorage.setItem('woof.sid', sid || '');
  input.value = t.text || '';
  showView('chat');
  renderAll();
  if (!t.page) { renderAttach(); $('#input').focus(); }
  autosize();
  const visible = () => S.tabs[S.tab] === t && t.sid === sid && $('#chatView').style.display !== 'none';
  const scroll = () => requestAnimationFrame(() => {
    if (!visible()) return;
    const c = $('#chat');
    if (t.follow) stickBottom(); else if (t.top) c.scrollTop = t.top;
    updateToBottom();
  });
  if (!needsLoad) { scroll(); return; }
  try { await loadTab(t); }
  catch (e) {
    if (!visible()) return;
    t.loadError = e.message || String(e);
  }
  if (visible()) { renderChat(); renderTaskBar(); renderFiles(); scroll(); }
}
async function switchTab(i) {
  if (!S.tabs[i]) return;
  draftFlush();
  await showTab(i);
}
function closeTab(i) {
  if (!S.tabs[i]) return;
  const gone = S.tabs[i].page;
  S.tabs.splice(i, 1);
  if (gone) unmountPage(gone);
  if (!S.tabs.length) { S.tabs = [tabNew(null)]; S.tab = 0; }
  else if (S.tab > i) S.tab--;
  else if (S.tab >= S.tabs.length) S.tab = S.tabs.length - 1;
  S.progTop = null; S.lastTop = null;
  const t = tab();
  localStorage.setItem('woof.sid', t.sid || '');
  if (t.sid && !t.loaded) loadTab(t).then(renderAll); else renderAll();
}
// ＋：開一個新的空白分頁；分頁已滿就沿用目前這個分頁開新對話（舊對話留在側邊欄）
function newTab() {
  if (S.tabs.length < TAB_MAX) {
    const prev = tab();
    if (prev.sid) prev.top = $('#chat').scrollTop;
    S.tabs.push(tabNew(null));
    showTab(S.tabs.length - 1);
  } else {
    const i = S.tabs.length - 1;
    showTab(i);
    newSession();
  }
  $('#input').focus();
}
// 刪掉的對話如果開著，把它從分頁列移除
function dropTabsOf(gone) {
  const keep = S.tabs.filter((t) => !(t.sid && gone.has(t.sid)));
  if (keep.length === S.tabs.length) return;
  S.tabs = keep.length ? keep : [tabNew(null)];
  S.tab = Math.min(S.tab, S.tabs.length - 1);
  saveTabs();
}
// 側邊欄按 Ctrl／Cmd 點對話：開成一個新分頁
function openInTab(sid) {
  const open = tabOf(sid);
  if (open) { switchTab(S.tabs.indexOf(open)); return; }
  if (S.tabs.length >= TAB_MAX) { notify('warn', `最多只能開 ${TAB_MAX} 個分頁`, '先關掉一個分頁，再按一下這個對話。'); return; }
  S.tabs.push(tabNew(sid));
  showTab(S.tabs.length - 1, true);
}
async function loadTab(t) {
  const sid = t.sid;
  if (!sid) { t.msgs = []; t.loaded = true; return; }
  if (t.loadRequest?.sid === sid) return t.loadRequest.promise;
  const req = { sid, promise: null }, before = new Set(t.msgs.map((m) => m.id));
  const current = () => t.sid === sid && t.loadRequest === req;
  t.loadRequest = req;
  api('GET', '/api/sessions/' + sid + '/tasks')
    .then((x) => { S.todos[sid] = x.todos || []; S.planOn[sid] = !!x.plan; S.gate[sid] = x.gate || 'off'; if (tab() === t && t.sid === sid) renderTaskBar(); })
    .catch(() => {});
  req.promise = (async () => {
    const msgs = await api('GET', `/api/sessions/${sid}/messages`);
    if (!current()) return;
    const ids = new Set(msgs.map((m) => m.id));
    // 合併歷史快照與請求期間新到的串流訊息，同一則只留一份。
    t.msgs = msgs.concat(t.msgs.filter(m => {
      if (before.has(m.id) || ids.has(m.id)) return false;
      ids.add(m.id); return true;
    }));
    t.loaded = true;
  })();
  try { await req.promise; }
  finally { if (current()) t.loadRequest = null; }
}
function renderAll() {
  renderSessions(); renderTitle(); renderModelSelect(); renderChat(); renderComposer(); renderMeter(); renderFiles(); saveTabs();
  applyPage();
  if (PRE.size) dropPremade();
}
// 預先建好、沒改過設定、也沒有任何分頁開著的空對話：刪掉
async function dropPremade() {
  for (const sid of [...PRE]) {
    if (S.tabs.some((t) => t.sid === sid)) continue;
    PRE.delete(sid); savePre();
    const s = S.sessions.find((x) => x.id === sid);
    if (s && (s.locked || s.busy || S.running.has(sid))) continue;
    try { await api('DELETE', `/api/sessions/${sid}`); } catch { continue; }
    S.sessions = S.sessions.filter((x) => x.id !== sid);
    renderSessions();
  }
}
// 新對話：送出第一則訊息時建立；對話開始前就要調設定時也先建好（記在 PRE）
async function createSession(m) {
  const s = await api('POST', '/api/sessions', { model: m.id, effort: effortWant(), perm: currentPerm() });
  if (!S.sessions.some((x) => x.id === s.id)) S.sessions.unshift(s);
  S.draft = {};
  const gateDefault = localStorage.getItem('woof.gate') || 'off';
  if (gateDefault !== 'off') { await api('POST', `/api/sessions/${s.id}/gate`, { mode: gateDefault }); S.gate[s.id] = gateDefault; }
  S.sessions = [s, ...S.sessions.filter((x) => x.id !== s.id)]; S.sid = s.id; S.msgs = []; localStorage.setItem('woof.sid', s.id);
  attStore('__new', [], []); attStore(s.id, S.attach, S.files);   // 新對話建好：輸入框裡的圖改記在這個對話底下
  renderSessions(); renderTitle();
  return s;
}
async function ensureSession() {
  if (S.sid) return true;
  const m = selectedModel();
  if (!m) { notify('warn', '還沒有模型', '先到「設定 → 模型商」新增一個。'); return false; }
  const text = input.value;
  try { await createSession(m); } catch (e) { notify('error', '開對話失敗', e.message); return false; }
  PRE.add(S.sid); savePre();
  input.value = text; tab().text = text;
  return true;
}

// ------------------------------------------------------------------ 插件頁面
// 插件在 plugin.toml 的 [ui] 宣告頁面（page、label、script、style、pet_menu）；前端檔從 /api/plugins/<名>/web/ 載入，
// 載入後呼叫 window.WOOF.page({ id, label, mount(el), show(el), hide(el), unmount(el) }) 註冊，
// 就會出現在分頁列 ＋ 的選單、開成一個分頁。切到別的分頁時頁面只是藏起來，狀態都還在；關掉分頁才 unmount。
const PAGES = {};
const PLUG_UI = new Set();
function uiPlugins() { return (S.plugins || []).filter((p) => p.loaded && p.ui && p.ui.page); }
function pageLabel(id) {
  if (PAGES[id] && PAGES[id].label) return PAGES[id].label;
  const p = uiPlugins().find((x) => x.ui.page === id);
  return (p && p.ui.label) || id;
}
function loadPluginUI() {
  if (PANE2) return;
  for (const p of uiPlugins()) {
    const key = `${p.name}@${p.version || ''}`;
    if (PLUG_UI.has(key)) continue;
    PLUG_UI.add(key);
    const url = (f) => `${BASE}/api/plugins/${encodeURIComponent(p.name)}/web/${f}?token=${encodeURIComponent(TOKEN)}&v=${encodeURIComponent(p.version || '')}`;
    if (p.ui.style) { const l = document.createElement('link'); l.rel = 'stylesheet'; l.href = url(p.ui.style); document.head.appendChild(l); }
    if (p.ui.script) { const sc = document.createElement('script'); sc.src = url(p.ui.script); sc.dataset.plugin = p.name; document.body.appendChild(sc); }
  }
  // 插件被關掉：它開著的分頁收掉
  if (!S.tabs.length) return;
  const live = new Set(uiPlugins().map((p) => p.ui.page));
  const dead = S.tabs.map((t, i) => (t.page && !live.has(t.page) ? i : -1)).filter((i) => i >= 0);
  for (const i of dead.reverse()) closeTab(i);
}
function pageEl(id) {
  let el = $$('#chatView > .pageview').find((x) => x.dataset.page === id);
  if (!el) {
    el = document.createElement('div'); el.className = 'pageview'; el.dataset.page = id; el.hidden = true;
    $('#chatView').appendChild(el);
  }
  return el;
}
function applyPage() {
  const id = (S.tabs[S.tab] && S.tabs[S.tab].page) || '';
  $('#chatView').classList.toggle('onpage', !!id);
  if (id) {
    const el = pageEl(id), d = PAGES[id];
    if (d && !el._mounted) {
      el._mounted = true; el.textContent = '';
      try { d.mount(el); } catch (e) { el.textContent = `「${pageLabel(id)}」載入失敗：${e.message}`; }
    } else if (!d && !el._mounted) el.innerHTML = '<div class="pgload">載入中…</div>';
  }
  for (const el of $$('#chatView > .pageview')) {
    const on = el.dataset.page === id;
    if (el.hidden === !on) continue;
    el.hidden = !on;
    const d = PAGES[el.dataset.page];
    if (d && el._mounted) { try { if (on && d.show) d.show(el); if (!on && d.hide) d.hide(el); } catch {} }
  }
}
function unmountPage(id) {
  const el = $$('#chatView > .pageview').find((x) => x.dataset.page === id);
  if (!el) return;
  const d = PAGES[id];
  if (d && el._mounted && d.unmount) { try { d.unmount(el); } catch {} }
  el.remove();
}
function openPage(id) {
  const i = S.tabs.findIndex((t) => t.page === id);
  if (i >= 0) { switchTab(i); return; }
  if (S.tabs.length >= TAB_MAX) { notify('warn', `最多只能開 ${TAB_MAX} 個分頁`, '先關掉一個分頁再開。'); return; }
  draftFlush();
  const prev = tab(); if (prev.sid) prev.top = $('#chat').scrollTop;
  S.tabs.push(tabNew(null, id));
  showTab(S.tabs.length - 1);
}
// 目前這個分頁是插件頁面：對話改開在別的分頁（有空位就開新的，滿了就借最後一個對話分頁）
function leavePage() {
  if (!tab().page) return;
  const chats = S.tabs.map((t, k) => (t.page ? -1 : k)).filter((k) => k >= 0);
  if (S.tabs.length < TAB_MAX || !chats.length) { S.tabs.push(tabNew(null)); S.tab = S.tabs.length - 1; return; }
  S.tab = chats[chats.length - 1];
}
// 分頁列的 ＋：新對話，或挑一個還沒開的對話開成新分頁（最近的在上面）；
// 插件頁面沒有放在寵物選單（pet_menu）的，也列在這裡
function tabMenu(anchor) {
  const r = anchor.getBoundingClientRect();
  const items = [{ icon: 'new', label: '新對話', hint: 'Ctrl N', run: newTab }];
  const ids = new Set(S.sessions.map((s) => s.id));
  const open = new Set(S.tabs.map((t) => t.sid).filter(Boolean));
  const recent = S.sessions.filter((s) => !s.archived && !(s.parent && ids.has(s.parent)) && !open.has(s.id))
    .sort((a, b) => (b.pinned ? 1 : 0) - (a.pinned ? 1 : 0) || (b.updated || b.created || 0) - (a.updated || a.created || 0)).slice(0, 12);
  if (recent.length) items.push('-', ...recent.map((s) => ({ icon: s.pinned ? 'pin' : 'chat', label: (s.title || '新對話').slice(0, 30), run: () => openInTab(s.id) })));
  const pages = uiPlugins().filter((p) => !p.ui.pet_menu);
  if (pages.length) items.push('-', ...pages.map((p) => ({ icon: 'puzzle', label: pageLabel(p.ui.page), run: () => openPage(p.ui.page) })));
  ctxMenu(r.left, r.bottom + 4, items);
}
// 給插件前端用的介面
window.WOOF = {
  version: 1,
  api: (method, path, body) => api(method, path, body),
  act: (plugin, action, body) => api('POST', `/api/plugins/${encodeURIComponent(plugin)}/act/${encodeURIComponent(action)}`, body || {}),
  notify: (kind, title, body) => notify(kind, title, body),
  lang: () => uiLang(),
  pet: {
    name: () => (PET.st && PET.st.name) || '沃夫',
    face: (f) => petSprite(f),
    // 寵物目前的模型能選的思考檔位與目前的設定（插件要讓使用者選思考強度時用）
    thinking: () => {
      const c = PET.cfg || {}, m = (S.models || []).find((x) => x.id === c.model) || {};
      return { cur: String(c.effort || '').toLowerCase(), efforts: (m.efforts || []).map((e) => String(e).toLowerCase()), label: m.label || '' };
    },
  },
  effortLabel: (e) => EFFORT_LABEL[e] || e,
  page(def) {
    if (!def || !def.id || typeof def.mount !== 'function') return;
    PAGES[def.id] = def;
    if (!S.tabs.length) return;
    renderTabbar(); renderTitle();
    if (S.tabs[S.tab] && S.tabs[S.tab].page === def.id) applyPage();
  },
  openPage: (id) => openPage(id),
};
$('#tabbar').addEventListener('click', (e) => {
  const x = e.target.closest('[data-tabx]');
  if (x) { closeTab(Number(x.dataset.tabx)); return; }
  const tn = e.target.closest('[data-tabnew]');
  if (tn) { tabMenu(tn); return; }
  if (e.target.closest('[data-split]')) { toggleSplit(); return; }
  if (e.target.closest('[data-splitclose]')) { closeSplit(); return; }
  const t = e.target.closest('[data-tab]');
  if (t) switchTab(Number(t.dataset.tab));
});

// ------------------------------------------------------------------ 共用
async function api(method, path, body, retry = true) {
  if (PRE.size && method !== 'GET' && method !== 'DELETE') {
    const pm = /^\/api\/sessions\/([^/?]+)\//.exec(path);
    if (pm && PRE.delete(pm[1])) savePre();   // 預先建好的對話改了設定：留著
  }
  const r = await fetch(BASE + path, {
    method, headers: { 'x-woof-token': TOKEN, ...(body ? { 'content-type': 'application/json' } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (r.status === 401 && retry && path !== '/api/login') {
    const tok = await askLogin('這個主機要密碼，登入後會繼續。');
    if (tok) return api(method, path, body, false);
  }
  if (!r.ok) {
    const raw = await r.text();
    let msg = raw;
    try { const j = JSON.parse(raw); msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail || j); } catch {}
    throw new Error(`${msg.slice(0, 400)}（HTTP ${r.status}）`);
  }
  return r.json();
}
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

// ---- 後端連線：登入憑證、改連到別台電腦
// 憑證存在這台裝置（localStorage），換裝置或過期會再登入；後端只留雜湊。
function loginGet() {
  try { return JSON.parse(localStorage.getItem(LOGIN_KEY) || 'null'); } catch { return null; }
}
function loginSet(token, exp, base) {
  if (!token) { localStorage.removeItem(LOGIN_KEY); return; }
  localStorage.setItem(LOGIN_KEY, JSON.stringify({ token, exp: exp || 0, base: base || '' }));
}
function loginRestore() {
  const s = loginGet();
  if (!s || !s.token) return;
  if (s.base && s.base !== BASE) return;                      // 換了主機，憑證不能沿用
  if (s.exp && s.exp * 1000 <= Date.now()) { loginSet(''); return; }
  TOKEN = s.token;
}
async function askLogin(desc) {
  let token = '';
  const ok = await modal({
    title: '登入 WOOF',
    desc: desc || '這個主機要密碼才能使用。',
    body: '<label class="fld"><span>密碼</span><input type="password" data-lp autocomplete="current-password">'
      + '<small>登入後這台裝置會記住，直到憑證過期；很久沒用或換裝置會再問一次。</small></label>',
    ok: '登入', cancel: '',
    onOk: async (m) => {
      const pw = $('[data-lp]', m).value;
      if (!pw) { notify('warn', '請輸入密碼'); return false; }
      const btn = $('[data-m="ok"]', m);
      btn.classList.add('busy');
      try {
        const r = await fetch(BASE + '/api/login', {
          method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ password: pw }),
        });
        const j = await r.json().catch(() => ({}));
        if (!r.ok) {
          notify('error', '登入失敗', typeof j.detail === 'string' ? j.detail : `HTTP ${r.status}`);
          return false;
        }
        if (!j.token) { notify('warn', '這台主機沒有設密碼'); return false; }
        token = j.token;
        TOKEN = token;
        loginSet(token, j.expires, BASE);
        notify('ok', '已登入');
        return true;
      } catch (e) {
        notify('error', '連不上後端', e.message);
        return false;
      } finally {
        btn.classList.remove('busy');
      }
    },
  });
  return ok ? token : '';
}
function remoteBase() {
  if (window.WOOF_CONN && window.WOOF_CONN.remote) return window.WOOF_CONN.base || '';
  try { return (localStorage.getItem(REMOTE_KEY) || '').trim().replace(/\/+$/, ''); } catch { return ''; }
}
async function connectRemote() {
  const now = remoteBase();
  const v = await promptBox('連線到…', '後端位址', now || (BASE ? BASE : ''), {
    desc: '別台電腦上的 WOOF，例如 http://192.168.1.10:8000 或 https://woof.example.com。'
      + '留空＝用本機後端。改了會重新載入畫面。',
    placeholder: 'http://192.168.1.10:8000', mono: true,
  });
  if (v === null) return;
  const url = (v || '').trim().replace(/\/+$/, '');
  if (url && !/^https?:\/\/[^\s]+$/i.test(url)) { notify('warn', '位址格式不對，要像 http://192.168.1.10:8000'); return; }
  // 桌面版寫進 data/desktop-conn.json（主程序據此決定要不要啟動本機後端）；瀏覽器版存這台裝置
  if (D && D.remoteSet) { await D.remoteSet(url); }
  else if (url) localStorage.setItem(REMOTE_KEY, url); else localStorage.removeItem(REMOTE_KEY);
  loginSet('');
  location.reload();
}
// ---- 通知紀錄（右側「通知」分頁）：彈窗一閃就沒了，錯過就不知道剛才怎麼了，所以每則都留一份。
// 後端送來的提示（方案進度、插話、重試、錯誤）全部留；畫面自己的小提示（已複製、已儲存）只留錯誤與警告。
// 存在這台裝置（localStorage），重開程式還在，最多留 NLOG_MAX 則
const NLOG_KEY = 'woof.noteLog', NLOG_MAX = 400;
const NLOG = { items: [], filter: localStorage.getItem('woof.noteF') || 'all', open: new Set() };
localStorage.removeItem('woof.noteUnread');
try { const a = JSON.parse(localStorage.getItem(NLOG_KEY) || '[]'); if (Array.isArray(a)) NLOG.items = a; } catch {}
let nlogSaveT = 0;
// 通知放 7 天就刪（和工具長輸出、背景指令紀錄一樣）；開程式時、每次新增、每小時整理
const NLOG_DAYS = 7;
function nlogPrune() {
  const cut = Date.now() - NLOG_DAYS * 86400000;
  const n = NLOG.items.length;
  NLOG.items = NLOG.items.filter((x) => (x.at || 0) >= cut);
  if (NLOG.items.length === n) return false;
  try { NLOG.items.length ? localStorage.setItem(NLOG_KEY, JSON.stringify(NLOG.items)) : localStorage.removeItem(NLOG_KEY); } catch {}
  return true;
}
function nlogClearAll() {
  clearTimeout(nlogSaveT);
  NLOG.items = []; NLOG.open.clear();
  localStorage.removeItem(NLOG_KEY);
  if (typeof renderNotesLog === 'function') renderNotesLog();
}
nlogPrune();
setInterval(() => { if (nlogPrune()) renderNotesLog(); }, 3600000);
function nlogAdd(type, title, detail, sid) {
  const last = NLOG.items[NLOG.items.length - 1];
  const now = Date.now();
  if (last && last.title === title && last.detail === detail && last.sid === sid && now - last.at < 5000) { last.n = (last.n || 1) + 1; last.at = now; }
  else {
    const s = sid ? (S.sessions || []).find((x) => x.id === sid) : null;
    NLOG.items.push({ id: now.toString(36) + Math.random().toString(36).slice(2, 6), at: now, type, title, detail, sid: sid || '', st: s ? s.title || '' : '' });
    if (NLOG.items.length > NLOG_MAX) NLOG.items.splice(0, NLOG.items.length - NLOG_MAX);
    nlogPrune();
  }
  const pn = $('#paneNotes'), rt = $('#right');
  const seen = !!(pn && rt && pn.classList.contains('on') && !rt.classList.contains('hide') && !document.hidden);
  clearTimeout(nlogSaveT);
  nlogSaveT = setTimeout(() => { try { localStorage.setItem(NLOG_KEY, JSON.stringify(NLOG.items)); } catch {} }, 300);
  if (seen) renderNotesLog();
}
function nlogWhen(ts) {
  const d = new Date(ts), now = new Date();
  const hm = d.toLocaleTimeString('zh-TW', { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false });
  if (d.toDateString() === now.toDateString()) return hm;
  const y = new Date(now); y.setDate(now.getDate() - 1);
  if (d.toDateString() === y.toDateString()) return '昨天 ' + hm;
  return `${d.getMonth() + 1}/${d.getDate()} ${hm}`;
}
function renderNotesLog() {
  const pane = $('#paneNotes'); if (!pane) return;
  const f = NLOG.filter;
  const all = NLOG.items;
  const shown = all.filter((x) => f === 'all' || (f === 'cur' ? x.sid && x.sid === S.sid : x.type === 'error' || x.type === 'warn')).slice().reverse();
  const nErr = all.filter((x) => x.type === 'error' || x.type === 'warn').length;
  const head = `<div class="nlog-hd"><div class="seg nlog-seg">${[['all', '全部', all.length], ['cur', '此對話', all.filter((x) => x.sid && x.sid === S.sid).length], ['err', '錯誤與警告', nErr]]
    .map(([k, l, n]) => `<b class="${f === k ? 'on' : ''}" data-nf="${k}">${l}<i>${n}</i></b>`).join('')}</div>`
    + (all.length ? `<a class="nlog-clear" data-nlog="clear" title="清掉全部通知紀錄（通知放 7 天會自動刪）">清除通知</a>` : '') + `</div>`;
  if (!shown.length) {
    pane.innerHTML = head + `<div class="blank">${all.length ? '這個分類沒有通知' : '還沒有通知'}<small>跳出來的提示（方案進度、插話、重試、錯誤）都會留在這裡，錯過了可以回來看</small></div>`;
    return;
  }
  let day = '';
  const rows = shown.map((x) => {
    const d = new Date(x.at).toDateString();
    const sep = d !== day ? `<div class="nlog-day">${esc(d === new Date().toDateString() ? '今天' : new Date(x.at).toLocaleDateString('zh-TW', { month: 'numeric', day: 'numeric', weekday: 'short' }))}</div>` : '';
    day = d;
    const s = x.sid ? (S.sessions || []).find((y) => y.id === x.sid) : null;
    const st = s ? s.title || '未命名對話' : x.st;
    const icon = { error: 'alert', warn: 'alert', ok: 'check', info: 'info' }[x.type] || 'info';
    const long = (x.detail || '').length > 160 || (x.detail || '').split(NL).length > 4;
    return sep + `<div class="nlog-it ${esc(x.type)}${NLOG.open.has(x.id) ? ' open' : ''}" data-nid="${esc(x.id)}">`
      + `<span class="ni">${ico(icon)}</span><div class="nb">`
      + `<div class="nt">${esc(x.title)}${x.n > 1 ? `<span class="nn">×${x.n}</span>` : ''}</div>`
      + (x.detail ? `<div class="nd${long ? ' long' : ''}">${esc(x.detail)}</div>` : '')
      + `<div class="nm"><span>${esc(nlogWhen(x.at))}</span>`
      + (x.sid ? `<span class="dot">·</span>${s ? `<a data-nsid="${esc(x.sid)}" title="打開這個對話">${esc(st)}</a>` : `<span title="這個對話已刪除">${esc(st || '已刪除的對話')}</span>`}` : '')
      + (long ? `<span class="dot">·</span><a data-nlog="more">${NLOG.open.has(x.id) ? '收合' : '展開'}</a>` : '')
      + `<span class="dot">·</span><a data-nlog="copy">複製</a></div></div></div>`;
  }).join('');
  pane.innerHTML = head + `<div class="nlog-list">${rows}</div>`;
}
function notify(type, title, detail = '', ms, sid) {
  if (PANE2) return;   // 並排的第二個畫面不再跳通知，母視窗已經跳過一次
  if (sid !== undefined || type === 'error' || type === 'warn') nlogAdd(type, String(title || ''), String(detail || ''), sid || '');
  const box = $('#notes');
  const el = document.createElement('div');
  el.className = 'note ' + type;
  const icon = { error: 'alert', warn: 'alert', ok: 'check', info: 'info' }[type] || 'info';
  detail = String(detail || '');
  el.innerHTML = `<span class="ni">${ico(icon)}</span><b></b><span class="nx" title="關閉">${ico('x')}</span>`
    + (detail ? '<p></p>' : '')
    + (detail && type === 'error' ? '<div class="nacts"><a data-n="more">顯示詳細</a><a data-n="copy">複製</a></div>' : '');
  $('b', el).textContent = title;
  if (detail) $('p', el).textContent = detail;
  const close = () => { el.classList.add('out'); setTimeout(() => el.remove(), 200); };
  el.addEventListener('click', (e) => {
    if (e.target.closest('.nx')) return close();
    const a = e.target.closest('[data-n]'); if (!a) return;
    if (a.dataset.n === 'more') { el.classList.toggle('open'); a.textContent = el.classList.contains('open') ? '收合' : '顯示詳細'; }
    if (a.dataset.n === 'copy') { navigator.clipboard.writeText(title + NL + detail); a.textContent = '已複製'; }
  });
  box.appendChild(el);
  while (box.children.length > 5) box.firstElementChild.remove();
  const life = ms != null ? ms : type === 'error' ? 0 : type === 'warn' ? 6000 : 2600;
  if (life) {
    let t = setTimeout(close, life);
    el.onmouseenter = () => clearTimeout(t);
    el.onmouseleave = () => { t = setTimeout(close, 1800); };
  }
  return el;
}
// 舊呼叫點：依文字判斷類型，「標題：內容」拆成兩段
function toast(t, ms) {
  t = String(t || '');
  const type = /失敗|錯誤|無法|中斷|意外|讀不到|拒絕/.test(t) ? 'error' : /^(已|成功)|成功|完成/.test(t) ? 'ok' : /注意|需要|先/.test(t) ? 'warn' : 'info';
  const i = t.indexOf('：');
  if (type === 'error' && i > 0) return notify(type, t.slice(0, i), t.slice(i + 1), ms);
  return notify(type, t, '', ms);
}

// ---- 對話框：取代瀏覽器的 confirm／prompt
function modal({ title, desc = '', body = '', ok = '確定', cancel = '取消', danger = false, wide = false, onOpen, onOk, extra = '' }) {
  return new Promise((resolve) => {
    const bg = document.createElement('div');
    bg.className = 'modal-bg';
    bg.innerHTML = `<div class="modal${wide ? ' wide' : ''}"><div class="mhd"></div>${desc ? '<div class="mdesc"></div>' : ''}<div class="mbd">${body}</div>`
      + `<div class="mft">${extra}<span class="grow"></span>${cancel ? `<span class="btn" data-m="cancel">${esc(cancel)}</span>` : ''}<span class="btn ${danger ? 'danger-fill' : 'primary'}" data-m="ok">${esc(ok)}</span></div></div>`;
    $('.mhd', bg).textContent = title;
    if (desc) $('.mdesc', bg).textContent = desc;
    const m = $('.modal', bg);
    let done = false;
    const finish = (v) => { if (done) return; done = true; document.removeEventListener('keydown', key, true); bg.remove(); resolve(v); };
    const doOk = async () => {
      const okBtn = $('[data-m="ok"]', bg);
      if (done || okBtn.classList.contains('busy')) return;
      if (!onOk) return finish(true);
      okBtn.classList.add('busy');
      try { const v = await onOk(m); if (v !== false) finish(v === undefined ? true : v); }
      catch (e) { notify('error', '操作失敗', e.message); }
      finally { okBtn.classList.remove('busy'); }
    };
    const key = (e) => {
      if (e.key === 'Escape') { e.stopPropagation(); e.preventDefault(); finish(false); }
      if (e.key === 'Enter' && !e.isComposing && e.target.tagName !== 'TEXTAREA') { e.preventDefault(); e.stopPropagation(); doOk(); }
    };
    document.addEventListener('keydown', key, true);
    bg.addEventListener('mousedown', (e) => { if (e.target === bg) finish(false); });
    bg.addEventListener('click', (e) => {
      const b = e.target.closest('[data-m]'); if (!b) return;
      if (b.dataset.m === 'cancel') finish(false); else if (b.dataset.m === 'ok') doOk();
    });
    document.body.appendChild(bg);
    if (onOpen) onOpen(m, finish);
    const f = $('input:not([type=checkbox]),textarea', m); if (f) { f.focus(); if (f.select) f.select(); }
  });
}
const confirmBox = (title, desc, opts = {}) => modal({ title, desc, ok: opts.ok || '確定', cancel: opts.cancel === undefined ? '取消' : opts.cancel, danger: !!opts.danger });
async function promptBox(title, label, value = '', opts = {}) {
  let out = null;
  const ok = await modal({
    title, desc: opts.desc || '',
    body: `<label class="fld"><span>${esc(label)}</span><input data-p value="${esc(value)}" placeholder="${esc(opts.placeholder || '')}"${opts.mono ? ' class="mono"' : ''}></label>`,
    onOk: (m) => { out = $('[data-p]', m).value.trim(); if (!out) { notify('warn', '請先填寫' + label); return false; } },
  });
  return ok ? out : null;
}
const fileUrl = (p) => `${BASE}/api/file?path=${encodeURIComponent(p)}&token=${TOKEN}`;
const modelOf = (id) => S.models.find((m) => m.id === id);
const cur = () => S.sessions.find((s) => s.id === S.sid);
function fmtMs(ms) { ms = Math.round(ms); return ms < 1000 ? `${ms}ms` : ms < 60000 ? `${(ms / 1000).toFixed(1)}s` : `${Math.floor(ms / 60000)}分${Math.round(ms % 60000 / 1000)}秒`; }
function fmtCtx(n) { n = Number(n) || 0; if (!n) return ''; return n >= 1e6 ? `${+(n / 1e6).toFixed(1)}M` : `${Math.round(n / 1000)}K`; }
function hueOf(s) { let h = 0; for (const c of String(s)) h = (h * 31 + c.charCodeAt(0)) % 360; return h; }
function avatar(name, cls = 'av') {
  const ch = String(name || '?').replace(/^[^A-Za-z0-9\u4e00-\u9fa5]+/, '').slice(0, 1).toUpperCase() || '?';
  return `<span class="${cls}" style="--h:${hueOf(name)}">${esc(ch)}</span>`;
}

marked.setOptions({ gfm: true, breaks: true });
// 思考框展開狀態：renderChat 每次都會把整段對話重建，details 的 open 不記住就會「點開→模型下一步→自己收起來」。
// 用 message.id + 區塊序號當 key；toggle 不冒泡，所以用 capture 攔。
const THINK_OPEN = new Set();
document.addEventListener('toggle', (e) => {
  const d = e.target;
  if (!d || d.tagName !== 'DETAILS' || !d.dataset.tk) return;
  if (d.open) THINK_OPEN.add(d.dataset.tk); else THINK_OPEN.delete(d.dataset.tk);
  // 展開的當下才把文字塞進去（見 renderChat 的 _th）
  const tx = d.querySelector('.tx');
  if (tx && d._th != null && !tx.textContent && d.open) tx.textContent = d._th;
}, true);
const MEDIA_RE = /(?:(?<![\w:/.])MEDIA:|(?<![\w:/.]))(?:[A-Za-z]:[\\/]|\/)[^\s`"'<>|*?]+?\.(png|jpe?g|gif|webp|bmp|mp4|webm|mov|mp3|wav|m4a|ogg)(?![\w])/gi;
const IMG_EXT = /\.(png|jpe?g|gif|webp|bmp)$/i, VID_EXT = /\.(mp4|webm|mov)$/i;
// 訊息文字裡的本機圖片／影片／音訊路徑 → 直接預覽（檔案不存在或不在允許清單時自動隱藏）
// 寫了 MEDIA: 的是指定要給使用者看的，全部顯示；只是順便提到的路徑最多預覽 6 個（路徑本身照樣能點開）
function mediaPaths(text) {
  const found = new Set(); let loose = 0;
  for (const [s] of String(text || '').matchAll(MEDIA_RE)) {
    const p = s.replace(/^MEDIA:/i, '');
    if (found.has(p) || (p === s && loose >= 6)) continue;
    if (p === s) loose++;
    found.add(p);
  }
  return [...found];
}
function attachMedia(box, text) {
  const found = mediaPaths(text);
  if (!found.length) return;
  const wrap = document.createElement('div'); wrap.className = 'mprev';
  for (const p of found) {
    const item = document.createElement('div'); item.className = 'mitem';
    const src = fileUrl(p);
    let el;
    if (IMG_EXT.test(p)) { el = document.createElement('img'); el.src = src; el.loading = 'lazy'; el.alt = p.split(/[\\/]/).pop(); }
    else if (VID_EXT.test(p)) { el = document.createElement('video'); el.src = src; el.controls = true; el.preload = 'metadata'; }
    else { el = document.createElement('audio'); el.src = src; el.controls = true; el.preload = 'metadata'; }
    el.onerror = () => item.remove();
    item.appendChild(el);
    const cap = document.createElement('small'); cap.textContent = p.split(/[\\/]/).pop(); item.appendChild(cap);
    wrap.appendChild(item);
  }
  box.appendChild(wrap);
}
// 回覆裡提到的本機檔案路徑（C:\...、C:/...、/c/...）變成可點的連結：點了在 WOOF 裡預覽，右鍵可用預設程式開、開資料夾
const PATH_RE = /(?<![\w/\\])(?:[A-Za-z]:[\\/]|\/[a-z]\/)[^\s`"'<>|*?()（），。、；：「」]+/g;
const REL_FILE = /^(?:\.{0,2}[\\/])?(?:[^\s<>|*?"':`\\/]+[\\/])*[^\s<>|*?"':`\\/]+\.(?:html?|md|txt|json|csv|tsv|xlsx?|docx?|pptx?|pdf|png|jpe?g|gif|webp|svg|mp4|mp3|wav|py|js|ts|css|toml|ya?ml|log|zip)$/i;
function flinkPath(a) {
  if (a.dataset.path) return a.dataset.path;
  const base = (S.workdir || '').replace(/[\\/]+$/, '');
  const rel = (a.dataset.rel || '').replace(/^\.[\\/]/, '');
  return base ? `${base}${base.includes('/') ? '/' : '\\'}${rel}` : rel;
}
// 相對檔名畫出來就跟後端問實際位置（工作目錄、這個對話用過的資料夾、往下 3 層），
// 點連結、用預設程式開、開資料夾才會是真的路徑；找到的記著，找不到的 30 秒後再問（檔案可能剛寫出來）
const REL_CACHE = new Map();
async function resolveRels(box) {
  const sid = S.sid;
  const as = $$('a.flink[data-rel]', box).filter((a) => !a.dataset.path);
  if (!sid || !as.length) return;
  const key = (r) => sid + '|' + r;
  // 問過還沒回來的（w）一起等，不重問：畫面一直重畫時，同一個檔名會疊成好幾個請求
  const need = [], wait = new Set();
  for (const r of new Set(as.map((a) => a.dataset.rel))) {
    const c = REL_CACHE.get(key(r));
    if (c && c.w) wait.add(c.w);
    else if (!c || !(c.p || Date.now() - c.t < 30000)) need.push(r);
  }
  if (need.length) {
    const w = api('POST', `/api/sessions/${sid}/resolve`, { rels: need }).then(
      (d) => { for (const r of need) REL_CACHE.set(key(r), { p: (d.paths || {})[r] || '', t: Date.now() }); },
      () => { for (const r of need) REL_CACHE.delete(key(r)); });
    for (const r of need) REL_CACHE.set(key(r), { w });
    wait.add(w);
  }
  await Promise.all(wait);
  for (const a of as) {
    const c = REL_CACHE.get(key(a.dataset.rel));
    if (!c || c.w) continue;
    if (c.p) { a.dataset.path = c.p; a.title = c.p + '\n點一下預覽；右鍵有更多'; a.classList.remove('missing'); }
    else { a.classList.add('missing'); a.title = '找不到這個檔案（工作目錄和這個對話用過的資料夾裡都沒有）'; }
  }
}
function cleanPath(p) {
  p = p.replace(/[.,;:!?。，、；：！？)\]}」』]+$/, '');
  const m = /^\/([a-z])\//.exec(p);
  return m ? `${m[1].toUpperCase()}:/${p.slice(3)}` : p;
}
// 連結網址是本機路徑（C:/…、/c/…、file:///…、sandbox:/…）：消毒會把這種 href 整個拿掉，連結點不開。
// 消毒時換成 #woof-file:／#woof-rel:，linkPaths 再做成檔案連結；圖片的 src 換成後端的檔案網址
const MD_LOCAL = { on: false, hook: false };
function localHref(h) {
  let p = String(h || '').trim();
  try { p = decodeURI(p); } catch {}
  const sandbox = /^sandbox:/i.test(p);
  p = p.replace(/^sandbox:/i, '').replace(/^file:\/\//i, '');
  if (/^\/[A-Za-z]:[\\/]/.test(p)) p = p.slice(1);
  if (/^(?:[A-Za-z]:[\\/]|\/[a-z]\/)/.test(p)) return { path: cleanPath(p) };
  const name = p.split(/[\\/]/).pop();
  return sandbox && REL_FILE.test(name) ? { rel: name } : null;   // sandbox:/mnt/data/x.html：只認檔名，在工作目錄找
}
// ── 外部網址檢查 ──
// 模型如果被網頁、檔案裡藏的指令騙了，可能把資料塞進圖片或連結網址送出去；圖片一顯示就會向網址發請求。
// 一般網址照常顯示，只有看起來夾帶資料的先擋下，使用者看過標色的網址再決定要不要載入／開啟。
const URL_KEY_RE = /sk-ant-[A-Za-z0-9_-]{20,}|sk-(?:proj-|or-v1-)?[A-Za-z0-9_-]{20,}|nvapi-[A-Za-z0-9_-]{20,}|fc-[A-Za-z0-9]{20,}|tvly-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,}|hf_[A-Za-z0-9]{30,}|xai-[A-Za-z0-9]{30,}|glpat-[A-Za-z0-9_-]{20,}|xox[baprs]-[A-Za-z0-9-]{20,}/g;
const URL_SECRET_PARAM = /[?&#;](?:api[_-]?key|apikey|key|secret|token|access[_-]?token|access[_-]?key|password|passwd|auth)=([^&#]{12,})/gi;
const URL_BLOB = /[A-Za-z0-9+/_=-]{48,}/g;
const EXT_OK = new Set();   // 這次開著 WOOF 期間使用者看過、放行的網址
const isExtUrl = (u) => /^\s*(?:https?:)?\/\//i.test(u) && !/^\s*(?:https?:)?\/\/(?:127\.0\.0\.1|localhost|\[::1\])[:/]/i.test(u);
function urlRisk(u) {
  const hits = [];
  const add = (s, e, lvl, why) => hits.push({ s, e, lvl, why });
  const host = (u.match(/^\s*(?:https?:)?\/\/[^/?#]*/i) || [''])[0].length;
  for (const m of u.matchAll(URL_KEY_RE)) add(m.index, m.index + m[0].length, 'key', '金鑰格式（sk-、ghp_、AIza… 這類）');
  for (const m of u.matchAll(URL_SECRET_PARAM)) { const s = m.index + m[0].length - m[1].length; add(s, s + m[1].length, 'key', '參數名稱是金鑰、密碼、token'); }
  for (const m of u.slice(host).matchAll(URL_BLOB)) {   // 網域本身不算
    if (!/\d/.test(m[0]) || !/[A-Za-z]/.test(m[0])) continue;
    add(host + m.index, host + m.index + m[0].length, 'warn', '一長串編碼資料（可能只是圖片 ID、檔名，也可能是夾帶的資料）');
  }
  for (const m of u.matchAll(/[?&]([^=&#]*)=([^&#]*)/g)) {
    let v = m[2];
    try { v = decodeURIComponent(v.replace(/\+/g, ' ')); } catch {}
    if ((/[^\x00-\x7f]/.test(v) && v.length >= 12) || (/\s/.test(v) && v.length >= 40)) {
      const s = m.index + m[0].length - m[2].length; add(s, s + m[2].length, 'warn', '參數裡夾著一段文字');
    }
  }
  hits.sort((a, b) => a.s - b.s || (a.lvl === 'key' ? -1 : 1));
  return { hits, key: hits.some((h) => h.lvl === 'key'), whys: [...new Set(hits.map((h) => h.why))] };
}
function urlMarked(u, hits) {
  let out = '', at = 0;
  for (const h of hits) {
    if (h.s < at) continue;   // 重疊的段落只標一次（金鑰優先）
    out += esc(u.slice(at, h.s)) + `<mark class="u-${h.lvl}">${esc(u.slice(h.s, h.e))}</mark>`;
    at = h.e;
  }
  return out + esc(u.slice(at));
}
async function askExt(u, what) {
  const r = urlRisk(u);
  return modal({
    title: what === 'img' ? '已擋下外部圖片' : '這個連結的網址有可疑內容', wide: true, danger: r.key,
    body: `<div class="extask"><p>${what === 'img' ? '載入圖片＝向這個網址發一次請求' : '開啟連結＝把這個網址送給對方網站'}，網址裡的內容對方都收得到。`
      + '模型如果被網頁或檔案裡藏的指令騙了，可能把對話、檔案或金鑰塞進網址送出去。</p>'
      + `<ul>${r.whys.map((w) => `<li>${esc(w)}</li>`).join('')}</ul><div class="exturl mono">${urlMarked(u, r.hits)}</div>`
      + '<p class="foot"><mark class="u-key">紅色</mark>＝金鑰或密碼，很可能是外洩，不要放行。<mark class="u-warn">黃色</mark>＝也可能只是 ID、檔名，'
      + '認得這個網站、內容看起來正常再放行。放行的網址這次開著 WOOF 期間不再擋。</p></div>',
    ok: what === 'img' ? '載入圖片' : '開啟連結', cancel: '不要',
  });
}
// md() 畫完以後：被擋的圖片換成提示，點了看原因再決定
function guardExt(box) {
  $$('[data-ext-url]', box).forEach((el) => {
    const u = el.dataset.extUrl, attr = el.dataset.extAttr;
    const put = () => { el.setAttribute(attr, u); el.removeAttribute('data-ext-url'); el.removeAttribute('data-ext-attr'); el.hidden = false; };
    if (EXT_OK.has(u)) return put();
    el.hidden = true;
    const r = urlRisk(u);
    let host = '';
    try { host = new URL(u, location.href).host; } catch {}
    const tip = document.createElement('span');
    tip.className = 'extblk' + (r.key ? ' key' : '');
    tip.textContent = `已擋下外部圖片 · ${host} · ${r.key ? '網址裡疑似有金鑰' : '網址裡有可疑內容'}（點一下看原因）`;
    tip.onclick = async () => { if (await askExt(u, 'img')) { EXT_OK.add(u); tip.remove(); put(); } };
    el.before(tip);
  });
}
// 對話裡的外部連結：可疑的先跳說明，沒問題照常開
async function openExtChecked(href, ev) {
  if (!isExtUrl(href) || EXT_OK.has(href) || !urlRisk(href).hits.length) { if (!ev) window.open(href, '_blank'); return; }
  if (ev) ev.preventDefault();
  if (await askExt(href, 'link')) { EXT_OK.add(href); window.open(href, '_blank'); }
}
document.addEventListener('click', (e) => {
  const a = e.target.closest && e.target.closest('.md a[href]');
  if (a && !a.classList.contains('flink')) openExtChecked(a.getAttribute('href'), e);
}, true);
function mdLocalHook() {
  if (MD_LOCAL.hook) return;
  MD_LOCAL.hook = true;
  DOMPurify.addHook('uponSanitizeAttribute', (node, d) => {
    if (!MD_LOCAL.on) return;
    // 會自己發請求的屬性：srcset 裡的網址檢查不到，直接拿掉；style 裡的 url() 一樣
    if (d.attrName === 'srcset' || (d.attrName === 'style' && /url\s*\(|image-set|@import/i.test(d.attrValue))) { d.keepAttr = false; return; }
    const loads = d.attrName === 'src' || d.attrName === 'poster' || d.attrName === 'background'
      || ((d.attrName === 'href' || d.attrName === 'xlink:href') && node.nodeName !== 'A');
    if (loads && isExtUrl(d.attrValue) && !EXT_OK.has(d.attrValue.trim()) && urlRisk(d.attrValue.trim()).hits.length) {
      node.setAttribute('data-ext-url', d.attrValue.trim()); node.setAttribute('data-ext-attr', d.attrName);
      d.keepAttr = false; return;
    }
    if (d.attrName !== 'href' && d.attrName !== 'src') return;
    const l = localHref(d.attrValue);
    if (!l) return;
    if (d.attrName === 'src') { if (node.nodeName === 'IMG' && l.path) d.attrValue = fileUrl(l.path); return; }
    d.attrValue = l.path ? '#woof-file:' + encodeURIComponent(l.path) : '#woof-rel:' + encodeURIComponent(l.rel);
  });
}
function linkPaths(box) {
  $$('a[href]', box).forEach((a) => {
    const h = a.getAttribute('href');
    let v = '';
    try { v = decodeURIComponent(h.slice(h.indexOf(':') + 1)); } catch { return; }
    if (h.startsWith('#woof-file:')) a.dataset.path = v;
    else if (h.startsWith('#woof-rel:')) a.dataset.rel = v;
    else {
      // 相對路徑的連結（[成品](final/index.html)）：是工作目錄下的檔案，不是網址
      try { v = decodeURIComponent(h); } catch { return; }
      if (/^[a-z][a-z0-9+.-]*:|^[#/]/i.test(h) || !REL_FILE.test(v)) return;
      a.dataset.rel = v.replace(/^\.[\\/]/, '');
    }
    a.className = 'flink'; a.removeAttribute('href'); a.removeAttribute('target');
    a.title = a.dataset.path ? '點一下預覽；右鍵有更多' : '點一下預覽（相對於工作目錄）；右鍵有更多';
  });
  // 行內程式碼整段就是一個路徑：直接整段可點
  $$('code', box).forEach((c) => {
    if (c.closest('pre, a')) return;
    const t = c.textContent.trim();
    if (/^(?:[A-Za-z]:[\\/]|\/[a-z]\/)\S+$/.test(t) && !/[<>|*?"]/.test(t)) {
      const a = document.createElement('a'); a.className = 'flink'; a.dataset.path = cleanPath(t); a.title = '點一下預覽；右鍵有更多';
      c.replaceWith(a); a.appendChild(c);
    } else if (REL_FILE.test(t)) {
      // 相對路徑（`out\report.md`、`floor_engine.py`）：點的時候才對這個對話的工作目錄解開
      const a = document.createElement('a'); a.className = 'flink'; a.dataset.rel = t.replace(/^\.[\\/]/, ''); a.title = '點一下預覽（相對於工作目錄）；右鍵有更多';
      c.replaceWith(a); a.appendChild(c);
    }
  });
  const walk = document.createTreeWalker(box, NodeFilter.SHOW_TEXT, {
    acceptNode: (n) => (n.parentElement.closest('a, pre, code, .mprev') || !/[A-Za-z]:[\\/]|\/[a-z]\//.test(n.nodeValue)
      ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT),
  });
  const nodes = []; while (walk.nextNode()) nodes.push(walk.currentNode);
  for (const n of nodes) {
    const s = n.nodeValue; let last = 0; const frag = document.createDocumentFragment(); let hit = false;
    for (const m of s.matchAll(PATH_RE)) {
      const raw = m[0].replace(/[.,;:!?。，、；：！？)\]}」』]+$/, '');
      const p = cleanPath(raw);
      if (raw.length < 4) continue;
      hit = true;
      frag.append(s.slice(last, m.index));
      const a = document.createElement('a'); a.className = 'flink'; a.dataset.path = p; a.textContent = raw; a.title = '點一下預覽；右鍵有更多';
      frag.append(a);
      last = m.index + raw.length;
    }
    if (!hit) continue;
    frag.append(s.slice(last));
    n.replaceWith(frag);
  }
  resolveRels(box);
}
// 重畫整段對話時，同一段文字會一而再地被 marked 解析、消毒、上色；長對話這樣很吃主執行緒（打字、按鈕都跟著卡）。
// 用「原文 → 處理好的 HTML」快取，第二次以後直接貼回去；上色結果也另外記一份。
const MD_HTML = new Map();
const MD_HL = new Map();
function md(text, live) {
  // 單獨一行的 MEDIA:<路徑> 是「顯示這個檔」的指令：下面直接預覽，原文不顯示（行內提到的路徑照常保留）
  const shown = String(text || '').replace(/^[ \t]*MEDIA:\S+[ \t]*$/gm, '').replace(/\n{3,}/g, '\n\n').trim();
  let html = live ? null : MD_HTML.get(shown);
  if (html == null) {
    mdLocalHook();
    MD_LOCAL.on = true;
    try { html = DOMPurify.sanitize(marked.parse(shown), { ADD_ATTR: ['target'], FORBID_TAGS: ['style'] }); } finally { MD_LOCAL.on = false; }
    if (!live) { if (MD_HTML.size > 400) MD_HTML.clear(); MD_HTML.set(shown, html); }
  }
  const box = document.createElement('div');
  box.className = 'md';
  box.innerHTML = html;
  $$('a', box).forEach((a) => a.setAttribute('target', '_blank'));
  linkPaths(box);
  guardExt(box);
  attachMedia(box, text);
  // live＝串流中每一格都會重畫，程式碼上色很貴又看不出來，等定稿那次才做
  if (!live) $$('pre code', box).forEach((c) => {
    const src = c.textContent;
    const hit = MD_HL.get(src);
    if (hit != null) { c.innerHTML = hit; c.classList.add('hljs'); }
    else {
      try { hljs.highlightElement(c); } catch {}
      if (MD_HL.size > 300) MD_HL.clear();
      MD_HL.set(src, c.innerHTML);
    }
    const b = document.createElement('span');
    b.className = 'copy'; b.textContent = '複製';
    b.onclick = () => { navigator.clipboard.writeText(c.innerText); b.textContent = '已複製'; setTimeout(() => (b.textContent = '複製'), 1200); };
    c.parentElement.appendChild(b);
  });
  return box;
}

// ------------------------------------------------------------------ WebSocket
async function restoreConnection(ws, attempt = 0) {
  if (S.ws !== ws || ws.readyState !== 1) return;
  try {
    await Promise.all([loadSessions(true), refreshState()]);
    if (S.ws === ws && ws.readyState === 1) resumeQueuedSends();
  } catch (e) {
    if (attempt < 3) setTimeout(() => restoreConnection(ws, attempt + 1), 1000 * (attempt + 1));
    else notify('warn', '請重新整理連線', '排隊訊息仍在，等待同步對話狀態。');
  }
}
function connect() {
  const ws = new WebSocket(`${BASE ? BASE.replace(/^http/, 'ws') : 'ws://' + location.host}/ws?token=${TOKEN}`);
  S.ws = ws;
  ws.onopen = () => {
    connect.wait = 500;
    if (connect.lost) {
      connect.lost = false; notify('ok', '已重新連上後端');
      // 斷線期間每個分頁都可能有新訊息。先補目前分頁，其餘切回時補。
      for (const t of S.tabs) if (t.sid) { t.loaded = false; t.loadRequest = null; }
      restoreConnection(ws);
      const t = tab(), sid = t.sid;
      if (sid) loadTab(t).then(() => {
        if (tab() === t && t.sid === sid && $('#chatView').style.display !== 'none') { renderChat(); renderFiles(); }
      }).catch(e => {
        if (t.sid === sid) { t.loadError = e.message; if (tab() === t) renderChat(); }
      });
    } else refreshState();
    loadCron();
  };
  ws.onmessage = (e) => onEvent(JSON.parse(e.data));
  ws.onclose = () => {
    if (S.ws !== ws) return;
    S.ws = null;
    if (!connect.lost) { connect.lost = true; notify('warn', '和後端的連線中斷', '正在自動重連…'); }
    setTimeout(connect, connect.wait = Math.min((connect.wait || 500) * 2, 8000));
  };
}
function wsSend(obj) {
  if (!S.ws || S.ws.readyState !== 1) { notify('error', '和後端的連線中斷', '正在重連，請稍後再送一次。'); return false; }
  const s = JSON.stringify(obj);
  // 超過後端上限會被直接斷線、訊息也丟了：先擋下來，內容留在輸入框
  if (s.length > WS_MAX) { notify('error', '這則訊息太大，沒有送出', `圖片合計約 ${fmtBytes(s.length)}，一次最多約 ${fmtBytes(WS_MAX)}。少放幾張圖再送。`); return false; }
  try { S.ws.send(s); return true; }
  catch { notify('error', '和後端的連線中斷', '訊息沒送出，重新連上後再送一次。'); return false; }
}

// 每個對話最近一次有動靜的時間與內容：背景子代理、審核在跑但畫面沒在閃時，用它告訴使用者「還在動」
function actText(ev) {
  const a = ev.args || {};
  const brief = String(a.command || a.path || a.query || (Array.isArray(a.queries) && a.queries.join('、')) || a.url || a.goal || '').replace(/\s+/g, ' ').slice(0, 60);
  switch (ev.type) {
    case 'run_start': return '開始';
    case 'delta': return ev.kind === 'thinking' || ev.thinking ? '思考中' : '寫回覆中';
    case 'tool_start': return `${ev.name || '工具'} ${brief}`.trim();
    case 'step_data': return ev.writing ? `正在寫 ${writingName(ev.writing)}` : '';
    case 'tool_output': return '工具輸出中';
    case 'tool_end': return `${ev.name || '工具'} 完成`;
    case 'notice': return String(ev.text || '').slice(0, 60);
    case 'message': return '';
    default: return '';
  }
}
// 模型正在寫的工具和檔名
function writingName(w) {
  return `${toolSwitchLabel(w.name || '工具')} ${String(w.path || '').split(/[\\/]/).pop()}`.trim();
}
function noteAct(ev) {
  const sid = ev.session_id;
  if (!sid || ev.type === 'pet' || ev.type === 'usage' || ev.type === 'session_updated') return;
  const t = actText(ev);
  const now = Date.now();
  S.act[sid] = { at: now, text: t || (S.act[sid] || {}).text || '' };
  const s = S.sessions.find((x) => x.id === sid);
  if (s && s.parent) S.act[s.parent] = { at: now, text: t || (S.act[s.parent] || {}).text || '', child: sid };
  if (S.sid && (sid === S.sid || (s && s.parent === S.sid))) renderBgRun();
}
// 輸入框上方一行：主對話沒在串流、但它自己或底下的子代理還在跑時顯示（附「幾秒前有動靜」）
function bgRunInfo() {
  const s = cur(); if (!s) return null;
  const kids = S.sessions.filter((k) => k.parent === s.id && (S.running.has(k.id) || k.busy));
  const self = S.running.has(s.id) || s.busy;
  const a = S.act[s.id] || {};
  if (s.compacting) return { who: '', label: '正在壓縮', text: '把較早的訊息寫成摘要，做完前不會重複壓縮', at: a.at || 0, stop: true };
  if (!kids.length && !self) return null;
  const lv = S.live[s.id];
  // 主對話正在串流字的時候不用這行（畫面本來就在動）
  if (!kids.length && lv && (Date.now() - (a.at || 0) < 4000)) return null;
  const nm = (k) => (k.title || '子代理').replace(/^(子代理|審核模型|拓展模型)[:：]\s*/, (m0, k0) => (k0 === '子代理' ? '' : '審核：'));
  const who = kids.length ? kids.map(nm).slice(0, 2).join('、') + (kids.length > 2 ? ` 等 ${kids.length} 個` : '') : '';
  return { who, text: a.text || '', at: a.at || 0 };
}
function renderBgRun() {
  const el = $('#bgRun'); if (!el) return;
  const i = bgRunInfo();
  if (!i) { el.hidden = true; el._k = ''; return; }
  const k = `${i.label || ''}|${i.who}|${i.text}`;
  if (el._k !== k) {
    el._k = k;
    el.innerHTML = `<i class="run"></i><span class="bg-who">${esc(i.label || (i.who ? `還在跑：${i.who}` : '還在跑'))}</span>`
      + (i.text ? `<span class="bg-tx" title="${esc(i.text)}">${esc(i.text)}</span>` : '') + '<span class="bg-age"></span>'
      + (i.stop ? '<button class="bg-stop" title="這一則照原文送，下一則訊息再自動壓縮（用那時選的模型）">停止</button>' : '');
    const b = $('.bg-stop', el);
    if (b) b.onclick = () => stopCompact(S.sid, b);
  }
  el.hidden = false;
  const age = $('.bg-age', el);
  if (age) { const sec = i.at ? Math.floor((Date.now() - i.at) / 1000) : -1; age.textContent = sec < 0 ? '' : sec < 2 ? '剛剛有動靜' : `${sec} 秒前有動靜`; }
}
setInterval(renderBgRun, 1000);
function onEvent(ev) {
  // 插件頁面可以聽 window 的 woof:event 拿到同一份即時事件（例如寵物紀錄更新）
  try { window.dispatchEvent(new CustomEvent('woof:event', { detail: ev })); } catch {}
  const sid = ev.session_id;
  noteAct(ev);
  if (typeof ev.compacting === 'boolean' && sid) {
    const s = S.sessions.find((x) => x.id === sid);
    if (s && !!s.compacting !== ev.compacting) { s.compacting = ev.compacting; renderSessions(); renderBgRun(); }
  }
  if (typeof ev.busy === 'boolean' && sid) {
    const s = S.sessions.find((x) => x.id === sid);
    const was = s && (s.busy || s.flow);
    if (s) { s.busy = ev.busy; s.flow = !!ev.flow; }
    // 主對話整個做完（含方案流程）：視窗不在前景就閃工作列；子代理做完主對話還會接著跑，不閃
    if (s && was && !s.busy && !s.flow && !s.parent) attention();
    // 整個對話都停了（含方案流程）：串流時補記的「執行中」一起清掉
    if (ev.busy === false && S.running.has(sid) && ev.type !== 'run_end') {
      S.running.delete(sid); delete S.live[sid]; renderSessions();
      if (sid === S.sid) renderChat();
    }
    if (sid === S.sid) { renderTaskBar(); renderComposer(); }
  }
  switch (ev.type) {
    case 'pet':
      petEvent(ev.pet, ev.history);
      break;
    case 'run_start':
      QUEUE_PAUSED.delete(sid);
      S.running.add(sid); S.live[sid] = { thinking: '', text: '' }; delete S.errors[sid]; S.prep[sid] = Date.now();
      renderSessions(); if (sid === S.sid) { renderChat(); renderComposer(); renderTaskBar(); }
      break;
    case 'step_wait':   // 每一步送出模型前：記下等待上限，等待中的三個點旁顯示已等幾秒、第幾次重試
      S.wait[sid] = { t0: Date.now(), seen: Date.now(), first: ev.first_s || 0, idle: ev.idle_s || 0, n: ev.retry || 0, max: ev.retries || 0, retry: null,
        base: ev.first_base || 0, tok: ev.ctx_tok || 0, add: ev.retry_add || 0, got: false };
      if (sid === S.sid) scheduleLive();
      break;
    case 'flow_stage':  // 方案流程換段：模型沒在回應的空檔（審核、等子代理）顯示在等什麼，不沿用上一個請求的計時
      delete S.wait[sid];
      if (ev.text) S.stage[sid] = { text: ev.text, t0: Date.now() }; else delete S.stage[sid];
      if (ev.text && !S.running.has(sid)) {
        S.running.add(sid); renderSessions();
        if (sid === S.sid) { renderChat(); renderComposer(); }
      }
      if (sid === S.sid) scheduleLive();
      break;
    case 'flow_end':
      delete S.stage[sid];
      break;
    case 'step_data':   // 模型有送資料（例如在寫工具參數，畫面上沒有字）：等待計時歸零，上限改用「多久沒資料」
      {
        // 畫面中途重新載入會漏掉 step_wait：補一份，不然整段只剩三個點
        const w = Object.assign(S.wait[sid] || (S.wait[sid] = { seen: Date.now(), first: 0, idle: 0, n: 0, max: 0 }), { t0: Date.now(), got: true, retry: null, think: ev.think || 0 });
        if (ev.writing) w.writing = { ...ev.writing, t0: w.writing && w.writing.n === ev.writing.n ? w.writing.t0 : Date.now() };
      }
      break;
    case 'run_end':
      S.running.delete(sid); delete S.live[sid]; delete S.wait[sid]; delete S.prep[sid];
      if (ev.status === 'stopped') (S.errors[sid] = S.errors[sid] || []).push({ stopped: true });
      for (const t of Object.values(S.tools)) if (t.sid === sid && t.running) { t.running = false; t.stopped = ev.status === 'stopped'; }
      S.srvQ[sid] = (S.srvQ[sid] || []).filter((it) => it.qid);   // 停掉時還沒插進去的話留著，不會不見
      renderSessions(); if (sid === S.sid) { renderChat(); renderComposer(); renderTaskBar(); }
      if (ev.status === 'stopped' && !S.interrupting[sid]) QUEUE_PAUSED.add(sid);
      else { QUEUE_PAUSED.delete(sid); delete S.interrupting[sid]; drainQueue(sid); }
      refreshKeys(); refreshTasks(); refreshCtxPanel();
      break;
    case 'delta': {
      const l = S.live[sid] || (S.live[sid] = { thinking: '', text: '' });
      if (S.wait[sid]) Object.assign(S.wait[sid], { t0: Date.now(), got: true, retry: null, writing: null }, ev.text ? { seen: Date.now() } : {}, ev.kind === 'text' ? { think: 0 } : {});
      l[ev.kind] += ev.text;
      // 方案流程的每一步只送 flow_start、不送 run_start：沒記成執行中，畫面就沒有 #live，
      // 每一格都會退回整串重畫（一秒好幾次，點思考框、捲動都卡）。有字在串流就是在跑
      if (!S.running.has(sid)) {
        S.running.add(sid); renderSessions();
        if (sid === S.sid) { renderChat(); renderComposer(); }
      }
      if (sid === S.sid) scheduleLive();
      break;
    }
    case 'message': {
      S.prep[sid] = Date.now();
      const target = tabOf(sid);
      if (target && ev.message.id != null && target.msgs.some(m => m.id === ev.message.id)) {
        if (ev.message.role === 'assistant') { delete S.wait[sid]; delete S.live[sid]; if (sid === S.sid) renderChat(); }
        break;
      }
      if (ev.message.role === 'assistant') delete S.wait[sid];   // 這個請求回完了：計時停掉，下一個請求會再送 step_wait
      // 思考過程中是展開的，commit 成訊息後沿用：不然模型一動，剛才看到一半的思考就自己收起來
      if (sid === S.sid && ev.message.role === 'assistant' && typeof ev.message.id === 'number'
        && S.liveThink && S.liveThink.open !== false) S.thinkCarry = ev.message.id;
      // 「思考中…」定稿成這則訊息的思考框：選到一半的字跟著搬過去
      if (sid === S.sid && ev.message.role === 'assistant' && typeof ev.message.id === 'number') S.selCarry = ev.message.id;
      if (S.live[sid]) S.live[sid] = { thinking: '', text: '' };
      if (sid === S.sid) S.liveThink = null;
      if (sid === S.sid) {
        if (ev.message.role === 'user') {
          const text = (ev.message.content || []).filter((b) => b.type === 'text').map((b) => b.text).join('');
          S.msgs = S.msgs.filter((m) => !m.pending || (m.content || []).filter((b) => b.type === 'text').map((b) => b.text).join('') !== text);
        }
        S.msgs.push(ev.message); renderChat(); renderFiles();
      } else {
        // 背景分頁：訊息照樣存進它自己的清單，切回去就看得到，不必重新抓
        const t = tabOf(sid);
        if (t) {
          if (ev.message.role === 'user') {
            const text = (ev.message.content || []).filter((b) => b.type === 'text').map((b) => b.text).join('');
            t.msgs = t.msgs.filter((m) => !m.pending || (m.content || []).filter((b) => b.type === 'text').map((b) => b.text).join('') !== text);
          }
          t.msgs.push(ev.message);
        }
      }
      renderTabbar();
      break;
    }
    case 'tool_start':
      S.tools[ev.id] = { sid, name: ev.name, args: ev.args, out: '', running: true, t0: Date.now() };
      if (sid === S.sid) renderChat();
      break;
    case 'tool_output': {
      const t = S.tools[ev.id]; if (!t) break;
      t.out += ev.chunk;
      if (sid === S.sid) { const pre = $(`.tool[data-id="${CSS.escape(ev.id)}"] pre`); if (pre) { const atEnd = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 8; pre.textContent = t.out.slice(-20000); if (atEnd) pre.scrollTop = pre.scrollHeight; } }
      break;
    }
    case 'tool_end': {
      const t = S.tools[ev.id] || (S.tools[ev.id] = { sid, name: ev.name });
      Object.assign(t, { running: false, ms: ev.ms, is_error: ev.is_error, skipped: ev.skipped, output: ev.output, images: ev.images });
      // 工具跑完到下一步送出之間：從現在起算，不把剛才模型輸出、工具執行的時間算成「沒回應」
      S.prep[sid] = Date.now();
      if (S.wait[sid]) Object.assign(S.wait[sid], { t0: Date.now(), seen: Date.now(), got: false, first: 0 });
      if (sid === S.sid) renderChat();
      refreshTasks();
      break;
    }
    case 'usage':
      S.usage[sid] = ev;
      if (sid === S.sid) {
        renderMeter();
        const panel = $('#cpCache');
        if (panel && CP.sid === sid) panel.innerHTML = cachePanel(ev);
      }
      break;
    case 'error': {
      (S.errors[sid] = S.errors[sid] || []).push(ev.text);
      if (sid === S.sid) renderChat();
      const s = S.sessions.find((x) => x.id === sid);
      notify('error', sid === S.sid ? '模型回覆失敗' : `「${s ? s.title : '背景對話'}」出錯`, ev.text, undefined, sid || '');
      break;
    }
    case 'notice':
      if (ev.retry) {
        // 自動重試：顯示在這個對話等待中的三個點旁（原因＋倒數）；失敗那次已經吐出的思考清掉，重送會重來
        const w = S.wait[sid] || (S.wait[sid] = { t0: Date.now(), first: 0, idle: 0, n: 0, max: ev.retry.max });
        w.retry = { ...ev.retry, until: Date.now() + (ev.retry.wait || 0) * 1000 };
        if (S.live[sid]) S.live[sid] = { thinking: '', text: '' };
        if (sid === S.sid) { scheduleLive(); nlogAdd('info', ev.text || '', '', sid || ''); } else notify('info', ev.text || '', '', undefined, sid || '');
        break;
      }
      notify('info', ev.text || '', '', undefined, sid || '');
      break;
    case 'truncated':
      if (sid === S.sid) { S.msgs = S.msgs.filter((m) => !(typeof m.id === 'number' && m.id >= ev.from_id)); delete S.errors[sid]; renderChat(); }
      else { const t = tabOf(sid); if (t) t.msgs = t.msgs.filter((m) => !(typeof m.id === 'number' && m.id >= ev.from_id)); }
      break;
    case 'approval':
      S.approvals[ev.id] = ev;
      if (sid === S.sid) renderChat();
      attention();
      if (document.hidden && D && D.notify) D.notify('WOOF 需要你確認', `${ev.name}：${toolArgSummary(ev.name, ev.args)}`);
      {
        // 每次跳確認都留紀錄：哪個指令、為什麼要問（誤判時回來查得到）
        const full = ev.name === 'terminal' || ev.name === 'Bash' ? String((ev.args || {}).command || '') : toolArgSummary(ev.name, ev.args);
        const title = `等你確認：${ev.name}${ev.reason ? `（${ev.reason}）` : ''}`;
        if (sid !== S.sid) notify('warn', title, full, undefined, sid);
        else nlogAdd('warn', title, full, sid || '');
      }
      break;
    case 'ask':
      S.asks[ev.id] = ev;
      attention();
      if (sid === S.sid) { S.follow = true; renderChat(); }   // 卡片在對話串尾端，捲到底才看得到
      renderTaskBar();
      if (sid !== S.sid) notify('warn', '有問題等你回答', (S.sessions.find((x) => x.id === sid) || {}).title || '');
      break;
    case 'ask_done': {
      const a = S.asks[ev.id];
      if (ev.record || ev.tool) {
        const s = S.sessions.find((x) => x.id === sid);
        if (ev.record && s) {
          const es = s.engine_state = { ...(s.engine_state || {}) };
          es.asks = [...(es.asks || []).filter((x) => x.id !== ev.id), {
            id: ev.id, question: ev.question || (a && a.question) || '', options: ev.options || [], answer: ev.answer || '',
            skipped: !!ev.skipped, timed_out: !!ev.timed_out, waited: ev.waited || 0, at: ev.at, after: ev.after || 0,
          }].slice(-50);
        }
        delete S.asks[ev.id];
        if (sid === S.sid) renderChat();
        renderTaskBar();
        break;
      }
      if (!a && !ev.answer) { delete S.asks[ev.id]; renderTaskBar(); break; }
      (S.askDone[sid] = S.askDone[sid] || []).push({
        question: (a && a.question) || ev.question || '',
        answer: ev.answer || '',
        skipped: !!ev.skipped || /略過/.test(ev.answer || ''),
        timedOut: !!ev.timed_out, waited: ev.waited || 0,
        at: Date.now(),
      });
      if (S.askDone[sid].length > 20) S.askDone[sid].shift();
      delete S.asks[ev.id];
      // 已回答的卡片只留一下下（看一下自己回了什麼），之後就讓它消失，不要一直黏在對話尾巴
      setTimeout(() => { if (S.sid === sid) renderChat(); }, ASKDONE_TTL + 100);
      if (sid === S.sid) renderChat();
      renderTaskBar();
      break;
    }
    case 'todos':
      S.todos[sid] = ev.items || []; if (sid === S.sid) renderTaskBar();
      break;
    case 'queue':
      // 後端排隊的內部通知（例如背景指令結束）和等這一步做完再插的話
      S.srvQ[sid] = ev.items || [];
      if (sid === S.sid) renderQueue();
      break;
    case 'approval_done':
      delete S.approvals[ev.id];
      if (sid === S.sid) renderChat();
      break;
    case 'steer':
      if (ev.session_id === S.sid) {
        S.msgs.push({ id: 'pending-' + Date.now(), role: 'user', content: ev.content || [], pending: true });
        renderChat();
      } else {
        const t = tabOf(ev.session_id);
        if (t) t.msgs.push({ id: 'pending-' + Date.now(), role: 'user', content: ev.content || [], pending: true });
      }
      break;
    case 'session_updated': {
      const i = S.sessions.findIndex((s) => s.id === ev.session.id);
      const prevSum = i >= 0 ? JSON.stringify(((S.sessions[i].engine_state || {}).summary) || null) : '';
      const prevWd = i >= 0 ? ((S.sessions[i].engine_state || {}).workdir || '') : '';
      if (ev.session.id === S.sid && prevWd !== ((ev.session.engine_state || {}).workdir || '')) loadWorkdir();
      if (i >= 0) S.sessions[i] = ev.session; else S.sessions.unshift(ev.session);
      if (ev.session.id === S.sid && prevSum !== JSON.stringify(((ev.session.engine_state || {}).summary) || null)) {
        renderChat();
        const box = $('#cpSummary');
        if (box && CP.sid === S.sid) box.innerHTML = summaryPanel(ev.session.engine_state?.summary);
      }
      if (ev.session.parent && !S.sessions.some((x) => x.id === ev.session.parent)) refreshState();
      renderSessions(); if (ev.session.id === S.sid) { renderTitle(); renderTaskBar(); renderMeter(); }
      break;
    }
    case 'state_changed':
      refreshState();
      break;
    case 'snapshots_changed':
      if (sid === S.sid) loadSnapshots();
      break;
    case 'chatgpt_login':
      if ($('#chatgptBox')) renderChatGPT();
      if ($('#paneKeys.on')) loadPlan(true);
      break;
    case 'cron_changed':
      if ($('#cronView').classList.contains('on') && !document.querySelector('.modal-bg')) renderCronView(); else loadCron();
      break;
    case 'task_end': {
      // 被停掉（你按停止、或模型測完把自己開的伺服器關掉）不算失敗；只有自己跑完又回非 0 才是紅框
      const ok = ev.exit_code === 0, stopped = !!ev.killed;
      const title = ok ? '背景任務完成' : stopped ? '背景任務已停止' : `背景任務失敗（結束碼 ${ev.exit_code}）`;
      const body = `${ev.command.slice(0, 100)} · ${(ev.ms / 1000).toFixed(1)} 秒`;
      notify(ok ? 'ok' : stopped ? 'info' : 'error', title, body);
      if (document.hidden || !document.hasFocus()) sysNotify(title, body);
      refreshTasks();
      break;
    }
  }
}

// ------------------------------------------------------------------ 資料載入
async function refreshState() {
  const st = await api('GET', '/api/state');
  S.models = st.models; S.vendors = st.vendors || []; S.backends = st.backends || [];
  S.plugins = st.plugins; S.keys = st.keys;
  loadPluginUI();
  S.running = new Set(st.running); S.srvQ = st.queues || {};
  S.approvals = {}; for (const a of st.approvals || []) S.approvals[a.id] = a;
  if (st.profile) { S.profile = st.profile; if (!S.profList || !S.profList.length) refreshProf(); else renderProf(); }
  renderModelSelect(); renderPlugins(); renderKeys(); renderSessions(); renderComposer();
}
async function refreshKeys() { try { S.keys = (await api('GET', '/api/state')).keys; renderKeys(); } catch {} }
async function loadSessions(reconnect = false) {
  const before = reconnect ? { ...S.usage } : null;
  S.sessions = await api('GET', '/api/sessions');
  // 重連時補上斷線期間的用量，保留等待清單時剛收到的即時回報。
  if (before) for (const s of S.sessions) {
    if (s.engine_state?.usage && before[s.id] && S.usage[s.id] === before[s.id]) delete S.usage[s.id];
  }
  renderMeter();
  // 分頁開著的對話已經不在（在別處被刪掉）：關掉那個分頁，不然標題、上下文面板會一直讀到 404
  const ids = new Set(S.sessions.map((x) => x.id));
  const gone = new Set((S.tabs || []).map((t) => t.sid).filter((id) => id && !ids.has(id)));
  if (gone.size) { dropTabsOf(gone); renderAll(); }
  await loadGroups();
}
async function loadGroups() {
  try { S.groups = await api('GET', '/api/groups'); } catch { S.groups = S.groups || []; }
  renderSessions();
}
async function loadWorkdir() {
  const sid = S.sid || '';
  try { S.wd = await api('GET', `/api/workspace?session_id=${encodeURIComponent(sid)}`); S.workdir = S.wd.workdir || ''; } catch {}
  if ((S.sid || '') !== sid) return;
  $('#sbDirTxt').textContent = S.workdir ? S.workdir.split(/[\\/]/).filter(Boolean).pop() : '未設定工作目錄';
  $('#sbDir').classList.toggle('own', !!(S.wd && S.wd.own));
  $('#sbDir').title = '這個對話的工作目錄：' + (S.workdir || '未設定') + (S.wd && S.wd.own ? '' : '（預設）') + '\n按一下可以換資料夾、開啟或在終端開啟';
  if (FT.root !== S.workdir) { FT.root = S.workdir; FT.open = new Set(); FT.cache.clear(); if (paneOn('paneFiles')) loadTree(); }
}

async function openSession(sid, refresh = false) {
  // 回到已開啟的對話，沿用畫面上的串流、歷史和捲動位置。
  const open = tabOf(sid);
  if (open) {
    draftFlush();
    return showTab(S.tabs.indexOf(open), refresh);
  }
  draftFlush();
  leavePage();
  const t = tab();
  attPark(t);
  t.sid = sid; t.msgs = []; t.loaded = !sid; t.loadRequest = null; t.top = 0; t.follow = true;
  attLoad(t); renderAttach();
  t.text = draftGet(sid);
  const ready = showTab(S.tab);
  if (sid && !cur()) loadSessions().catch(() => {});
  await ready;
}

function newSession() {
  // 分頁已滿：新對話直接取代目前分頁（原本那個對話仍然存在側邊欄，不會被刪掉）
  draftFlush();
  leavePage();
  const t = tab();
  attPark(t);
  t.sid = null; t.msgs = []; t.loaded = true; t.top = 0; t.follow = true; t.draft = {}; t.liveThink = null;
  attLoad(t); renderAttach();
  t.text = draftGet(null); input.value = t.text; autosize();
  localStorage.setItem('woof.sid', '');
  showView('chat');
  renderAll();
  renderChat(true);
  $('#input').focus();
}

// ------------------------------------------------------------------ 側邊欄
function dayGroup(ts) {
  const d = new Date(ts * 1000), now = new Date();
  const start = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  if (d >= start) return '今天';
  if (d >= start - 864e5) return '昨天';
  if (d >= start - 6 * 864e5) return '本週';
  if (d >= start - 29 * 864e5) return '本月';
  return '更早';
}
// 底下所有子代理對話（含更深一層）的 id
function descIds(sid) {
  const out = [], todo = [sid];
  while (todo.length) {
    const cur = todo.pop();
    for (const s of S.sessions) if (s.parent === cur && !out.includes(s.id)) { out.push(s.id); todo.push(s.id); }
  }
  return out;
}
function grpById(gid) { return (S.groups || []).find((g) => g.id === gid); }
// 子代理的種類：審核／拓展模型歸一疊，其他是一般子代理（舊資料沒有標記，看標題）
function subKind(s) {
  const k = ((s.engine_state || {}).sub || {}).kind;
  if (k) return k;
  return /^(審核模型|拓展模型|對抗檢查|方案審核)/.test(s.title || '') ? 'review' : 'task';
}
// 同一次 delegate_task 派出的算一批（審核疊：同一輪方案流程算一批）；舊資料沒有批次 id，就把 gap 秒內接連建立的算同一批
function subBatches(list, gap = 20) {
  const arr = list.slice().sort((a, b) => (a.created || 0) - (b.created || 0));
  const out = [];
  for (const s of arr) {
    const b = ((s.engine_state || {}).sub || {}).batch || '';
    const last = out[out.length - 1];
    if (last && (b ? last.key === b : (!last.tagged && (s.created || 0) - last.end < gap))) {
      last.items.push(s); last.end = s.created || last.end;
    } else out.push({ key: b || 't' + Math.round(s.created || 0), tagged: !!b, items: [s], at: s.created || 0, end: s.created || 0 });
  }
  return out;
}

function renderSessions() {
  renderTabbar();
  const q = $('#search').value.trim().toLowerCase();
  const ids = new Set(S.sessions.map((s) => s.id));
  const kids = {};
  for (const s of S.sessions) if (!s.archived && s.parent && ids.has(s.parent)) (kids[s.parent] = kids[s.parent] || []).push(s);
  const match = (s) => !q || (s.title || '').toLowerCase().includes(q);
  const cur = S.sessions.find((x) => x.id === S.sid);
  const groups = S.groups || [];

  // 一則對話連同它的子代理，可能長出好幾列：
  // 子代理分兩疊——一般子代理（依「同一次派出」分批）、審核／拓展模型；兩疊各自收合、可整疊刪
  const nodesOf = (s) => {
    const out = [];
    const all = kids[s.id] || [];
    const ks = all.filter(match);
    if (!(match(s) || ks.length)) return out;
    out.push(s);
    if (!all.length) return out;
    const viewing = cur && cur.parent === s.id ? cur : null;
    const tasks = all.filter((k) => subKind(k) !== 'review');
    const revs = all.filter((k) => subKind(k) === 'review');
    // 分批列出：只有一批就直接列；多批時最新那批預設展開
    const pushBatches = (list, gap, what) => {
      const batches = subBatches(list, gap);
      if (batches.length === 1) { for (const k of batches[0].items.filter(match)) out.push(k); return; }
      batches.forEach((b, i) => {
        const bk = `${s.id}|${b.key}`;
        const bopen = !!q || S.subOpen.has(bk) || (!S.subShut.has(bk) && i === batches.length - 1)
          || (viewing && b.items.includes(viewing));
        out.push({ _batch: true, key: bk, no: i + 1, n: b.items.length, at: b.at, open: bopen, what, ids: b.items.map((k) => k.id) });
        if (bopen) for (const k of b.items.filter(match)) out.push(Object.assign(k, { _deep: true }));
      });
    };
    if (tasks.length) {
      const key = s.id;
      const open = !!q || S.subOpen.has(key) || (viewing && subKind(viewing) !== 'review');
      out.push({ _tog: true, key, parent: s.id, kind: 'task', label: '子代理', n: tasks.length, open, ids: tasks.map((k) => k.id) });
      if (open) pushBatches(tasks, 20, '子代理');
    }
    if (revs.length) {
      const key = 'rev:' + s.id;
      const open = !!q || S.subOpen.has(key) || (viewing && subKind(viewing) === 'review');
      out.push({ _tog: true, key, parent: s.id, kind: 'review', label: '審核', n: revs.length, open, ids: revs.map((k) => k.id) });
      // 一輪方案流程（拓展、方案審核、驗收）一批；舊資料沒有批次 id 的收成一批
      if (open) pushBatches(revs, Infinity, '審核');
    }
    return out;
  };
  const row = (s) => {
    const child = s.parent && ids.has(s.parent);
    const m = modelOf(s.model);
    const wait = Object.values(S.approvals).some((a) => a.session_id === s.id);
    const deep = child && s._deep;
    delete s._deep;
    return `<div class="item${s.id === S.sid ? ' on' : ''}${child ? ' child' : ''}${deep ? ' deep' : ''}" data-sid="${s.id}" draggable="true"${child ? ' title="拖到群組或日期標題上＝拆出來變成獨立對話"' : ''}>`
      + `<span class="t"${child ? ` title="${esc(s.title || '')}"` : ''}>${S.running.has(s.id) || s.busy || s.compacting || (kids[s.id] || []).some((k) => S.running.has(k.id) || k.busy) ? '<i class="run"></i>' : ''}${s.pinned ? `<span class="pin">${ico('pin')}</span>` : ''}${esc(child ? (s.title || '子代理').replace(/^(子代理|審核模型|拓展模型)[:：]\s*/, '') : (s.title || '新對話'))}</span>`
      + `<small>${wait ? '等你確認 · ' : ''}${(s.engine_state || {}).forked_from ? '分支 · ' : ''}${esc(m ? m.label : s.model || '')}</small>${s.locked ? `<button class="chatlock" title="解鎖對話" aria-label="解鎖對話">${ico('lock')}</button>` : `<span class="del" title="刪除">${ico('x')}</span>`}</div>`;
  };
  const live = (idList) => idList.filter((id) => S.running.has(id) || (S.sessions.find((x) => x.id === id) || {}).busy).length;
  const flat = (arr) => arr.flatMap(nodesOf).map((s) => {
    if (s._tog) {
      const run = live(s.ids);
      return `<div class="subtog${s.kind === 'review' ? ' rev' : ''}" data-subtog="${esc(s.key)}"><span class="car">${s.open ? '▾' : '▸'}</span>`
        + `<span class="lab">${s.label} ${s.n} 個</span>${run ? `<span class="srun"><i class="run"></i>${run} 個在跑</span>` : ''}`
        + `<span class="sdel" data-delsubs="${esc(s.ids.join(','))}" data-dlab="${esc(s.label)}" title="整疊刪除">${ico('x')}</span></div>`;
    }
    if (s._batch) {
      const run = live(s.ids);
      return `<div class="subbatch" data-subbatch="${esc(s.key)}"><span class="car">${s.open ? '▾' : '▸'}</span>`
        + `<span class="lab">第 ${s.no} 批 · ${s.n} 個</span><span class="when">${esc(fmtTime(s.at))}</span>${run ? '<i class="run"></i>' : ''}`
        + `<span class="sdel" data-delsubs="${esc(s.ids.join(','))}" data-dlab="第 ${s.no} 批${esc(s.what || '子代理')}" title="刪除這一批">${ico('x')}</span></div>`;
    }
    return row(s);
  }).join('');

  const roots = S.sessions.filter((s) => !(s.parent && ids.has(s.parent)));
  const pinned = roots.filter((s) => !s.archived && s.pinned);
  const gids = new Set(groups.map((g) => g.id));
  const inGrp = (s) => !s.archived && !s.pinned && s.grp && gids.has(s.grp);
  const loose = roots.filter((s) => !s.archived && !s.pinned && !inGrp(s));

  let html = '';
  if (pinned.length) html += '<div class="grp">已釘選</div>' + flat(pinned);
  for (const g of groups) {
    const items = roots.filter((s) => inGrp(s) && s.grp === g.id);
    const body = flat(items);
    if (q && !body && !g.name.toLowerCase().includes(q)) continue;
    const n = S.sessions.filter((s) => s.grp === g.id && !s.archived).length;
    html += `<div class="ghead${g.collapsed ? ' closed' : ''}" data-gid="${esc(g.id)}" data-drop="${esc(g.id)}">`
      + `<span class="gcar">${ico('down')}</span><span class="gname">${esc(g.name)}</span><span class="gnum">${n}</span>`
      + `<span class="gmenu" data-gmenu="${esc(g.id)}" title="群組選項">${ico('more')}</span></div>`;
    if (!g.collapsed || q) html += `<div class="gbody">${body}</div>`;
  }
  if (groups.length) {
    // 有群組時，剩下的對話集中成「未分組」；拖到這裡就是移出群組
    if (loose.length) html += `<div class="ghead plain" data-drop=""><span class="gcar">${ico('down')}</span><span class="gname">未分組</span><span class="gnum">${loose.length}</span></div><div class="gbody">${flat(loose)}</div>`;
  } else {
    let last = '';
    for (const s of loose) {
      const g = dayGroup(s.updated || s.created);
      if (g !== last) { html += `<div class="grp" data-drop="">${g}</div>`; last = g; }
      html += flat([s]);
    }
  }
  if (q) html += `<div class="grp">對話內容</div><div id="ftsBox">${S.fts && S.fts.q === q ? ftsHtml(S.fts) : '<div class="sempty">搜尋中…</div>'}</div>`;
  $('#sessionList').innerHTML = html || '<div class="sempty">還沒有對話</div>';
  if ($('#grpMenu') && $('#grpMenu').classList.contains('on')) syncGrpMenu();
  if (q && (!S.fts || S.fts.q !== q)) ftsQueue(q);
}
// 側邊欄搜尋：標題直接比對；對話內容走後端全文檢索（/api/search），停手 250ms 再查
function ftsQueue(q) {
  clearTimeout(S.ftsT);
  S.ftsT = setTimeout(async () => {
    try {
      const hits = await api('GET', '/api/search?q=' + encodeURIComponent(q) + '&limit=40');
      if ($('#search').value.trim().toLowerCase() !== q) return;
      S.fts = { q, hits }; const b = $('#ftsBox'); if (b) b.innerHTML = ftsHtml(S.fts);
    } catch (e) { const b = $('#ftsBox'); if (b) b.innerHTML = `<div class="sempty">${esc(e.message)}</div>`; }
  }, 250);
}
function ftsHtml(f) {
  if (!f.hits.length) return '<div class="sempty">沒有對話提到這個</div>';
  const terms = f.q.split(/\s+/).filter(Boolean);
  const mark = (s) => { let h = esc(s); for (const t of terms) h = h.replace(new RegExp(esc(t).replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'gi'), (x) => `<mark>${x}</mark>`); return h; };
  return f.hits.map((h) => `<div class="fts" data-fsid="${h.session_id}" data-fmid="${h.mid}"><b>${esc(h.title)}</b><span>${mark(h.snippet)}</span>`
    + `<small>${h.role === 'user' ? '你' : h.role === 'tool' ? '工具結果' : '助理'} · ${fmtTime(h.created)}${h.archived ? ' · 已封存' : ''}</small></div>`).join('');
}
async function gotoHit(sid, mid, q) {
  await openSession(sid);
  if (S.sid !== sid) return;
  const chat = $('#chat');
  const first = S.msgs.find((m) => typeof m.id === 'number' && !chat.querySelector(`[data-mid="${m.id}"]`) && m.id <= mid);
  if (first && chatFrom() > 0) { S.chatShow[S.sid] = S.msgs.length; S.follow = false; renderChat(); }
  const users = [...chat.querySelectorAll('.msg.user[data-mid], details.internal[data-mid]')];
  let el = users.find((x) => +x.dataset.mid === mid);
  if (!el) { const before = users.filter((x) => +x.dataset.mid < mid).pop(); el = before ? (before.nextElementSibling || before) : chat.querySelector('.msg.bot'); }
  if (!el) return;
  el.scrollIntoView({ block: 'center' }); el.classList.add('hit'); setTimeout(() => el.classList.remove('hit'), 1600);
  const t = (q || '').split(/\s+/).filter(Boolean)[0];
  if (t && window.find) { getSelection().removeAllRanges(); const r = document.createRange(); r.setStart(el, 0); r.collapse(true); getSelection().addRange(r); window.find(t, false, false, false); }
}
$('#sessionList').addEventListener('click', async (e) => {
  const fh = e.target.closest('.fts');
  if (fh) { gotoHit(fh.dataset.fsid, +fh.dataset.fmid, $('#search').value.trim()); return; }
  const ds = e.target.closest('[data-delsubs]');
  if (ds) { e.stopPropagation(); deleteSubs(ds.dataset.delsubs.split(',').filter(Boolean), ds.dataset.dlab || '子代理'); return; }
  const tg = e.target.closest('.subtog');
  if (tg) { const id = tg.dataset.subtog; S.subOpen.has(id) ? S.subOpen.delete(id) : S.subOpen.add(id); renderSessions(); return; }
  const sb = e.target.closest('.subbatch');
  if (sb) {
    const id = sb.dataset.subbatch;
    const open = sb.querySelector('.car').textContent === '▾';
    if (open) { S.subOpen.delete(id); S.subShut.add(id); } else { S.subOpen.add(id); S.subShut.delete(id); }
    renderSessions(); return;
  }
  const it = e.target.closest('.item'); if (!it) return;
  const sid = it.dataset.sid;
  if (e.target.closest('.chatlock')) return setChatLock(sid, false);
  if (e.target.closest('.del')) return deleteSession(sid);
  if (e.ctrlKey || e.metaKey) return openInTab(sid);
  openSession(sid);
});
// 只送確認時選中的子代理，後端會再檢查目前的從屬與上鎖狀態。
async function deleteSubs(idList, label) {
  const sessions = new Map(S.sessions.map((s) => [s.id, s]));
  const parent = sessions.get(idList[0])?.parent;
  if (!parent || !idList.every((id) => sessions.get(id)?.parent === parent)) return;
  const ids = idList.filter((id) => !sessions.get(id).locked);
  if (!ids.length) { notify('ok', '這批子代理都已上鎖，全部保留。'); return; }
  if (!await confirmBox('刪除子代理', `${label}：永久刪除 ${ids.length} 個未上鎖的對話。已上鎖的對話和主對話都會保留。`, { ok: '刪除', danger: true })) return;
  try {
    const r = await api('POST', `/api/sessions/${parent}/delete-children`, { ids });
    clearDeleted(new Set(r.deleted));
    notify('ok', '子代理整理完成', `已刪除 ${r.deleted.length} 個，保留 ${r.kept.length + idList.length - ids.length} 個。`);
  } catch (e) {
    notify('error', '刪除失敗', e.message);
    await loadSessions().catch(() => {}); renderAll();
  }
}
async function setChatLock(sid, locked) {
  const s = S.sessions.find((x) => x.id === sid);
  if (!s || !!s.locked === locked) return;
  try {
    const r = await api('PATCH', `/api/sessions/${sid}`, { locked });
    if (r.locked !== locked) throw new Error('請重啟 WOOF 後再試。');
    Object.assign(s, r);
    if (locked && PRE.delete(sid)) savePre();
    renderSessions();
    notify('ok', locked ? '對話已上鎖' : '對話已解鎖');
  } catch (e) { notify('error', '無法變更對話鎖', e.message); }
}
function lockedIn(ids) {
  const all = new Set(ids.flatMap((id) => [id, ...descIds(id)]));
  const s = S.sessions.find((x) => x.locked && all.has(x.id));
  if (s) notify('warn', '對話已上鎖', `請先解鎖「${s.title || s.id}」再刪除。`);
  return !!s;
}
async function deleteSession(sid) {
  if (lockedIn([sid])) return;
  const s = S.sessions.find((x) => x.id === sid);
  const kids = descIds(sid);
  const extra = kids.length ? `\n連同 ${kids.length} 個子代理對話一起刪除。` : '';
  if (!await confirmBox('刪除對話', `「${s ? s.title : sid}」會永久刪除，無法復原。${extra}`, { ok: '刪除', danger: true })) return;
  try { await api('DELETE', `/api/sessions/${sid}`); } catch (e) { notify('error', '刪除失敗', e.message); return; }
  clearDeleted(new Set([sid, ...kids]));
}
function clearDeleted(gone) {
  S.sessions = S.sessions.filter((x) => !gone.has(x.id));
  for (const id of gone) S.subOpen.delete(id);
  for (const id of gone) { delete S.todos[id]; delete S.planOn[id]; delete S.gate[id]; delete S.live[id]; delete S.usage[id]; delete S.errors[id]; delete S.queue[id]; S.running.delete(id); }
  for (const [k, a] of Object.entries(S.asks)) if (gone.has(a.session_id)) delete S.asks[k];
  for (const [k, a] of Object.entries(S.approvals)) if (gone.has(a.session_id)) delete S.approvals[k];
  dropTabsOf(gone);
  refreshTasks();
  // 一律整組重畫：以前只在「目前這個分頁也被刪掉」時才重畫，刪掉的剛好是開著的分頁時
  // 分頁變成新的空白頁、但對話區與標題還是舊的（看起來像沒刪掉）
  const t = tab();
  if (t.sid && !t.loaded) loadTab(t).then(renderAll); else renderAll();
}
async function exportSession(sid) {
  try {
    const s = S.sessions.find((x) => x.id === sid);
    const r = await api('GET', `/api/sessions/${sid}/export`);
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([r.markdown], { type: 'text/markdown' }));
    a.download = ((s && s.title) || 'woof').replace(/[\\/:*?"<>|]/g, '_') + '.md';
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  } catch (e) { notify('error', '匯出失敗', e.message); }
}
async function togglePin(sid) {
  const s = S.sessions.find((x) => x.id === sid); if (!s) return;
  try { Object.assign(s, await api('PATCH', `/api/sessions/${sid}`, { pinned: !s.pinned })); await loadSessions(); }
  catch (e) { notify('error', '釘選失敗', e.message); }
}
async function copyText(text, msg) {
  try { await navigator.clipboard.writeText(text); notify('ok', msg || '已複製', text.length > 60 ? '' : text); }
  catch (e) { notify('error', '複製失敗', e.message); }
}
async function forkSession(sid, upto) {
  try {
    const s = await api('POST', `/api/sessions/${sid}/fork`, { upto });
    S.sessions = [s, ...S.sessions.filter((x) => x.id !== s.id)]; await openSession(s.id); notify('ok', '已分支成新對話', '原對話不受影響');
  } catch (e) { notify('error', '分支失敗', e.message); }
}
async function toggleArchive(sid) {
  const s = S.sessions.find((x) => x.id === sid); if (!s) return;
  try {
    Object.assign(s, await api('PATCH', `/api/sessions/${sid}`, { archived: !s.archived }));
    if (s.archived) { notify('ok', '已封存', '在「設定 → 封存的對話」可以還原'); if (sid === S.sid) newSession(); }
    renderSessions();
  } catch (e) { notify('error', '封存失敗', e.message); }
}
// 右鍵選單
function ctxMenu(x, y, items) {
  $$('.pop.ctx').forEach((p) => p.remove());
  const m = document.createElement('div');
  m.className = 'pop ctx on';
  m.innerHTML = items.map((it, i) => it === '-' ? '<div class="sep"></div>' : `<div class="mi${it.danger ? ' danger' : ''}${it.disabled ? ' dis' : ''}" data-ci="${i}">${it.icon ? ico(it.icon) : ''}${esc(it.label)}${it.hint ? `<small>${esc(it.hint)}</small>` : ''}</div>`).join('');
  document.body.appendChild(m);
  const r = m.getBoundingClientRect();
  m.style.left = Math.min(x, innerWidth - r.width - 8) + 'px';
  m.style.top = Math.min(y, innerHeight - r.height - 8) + 'px';
  m.onclick = (e) => { const d = e.target.closest('[data-ci]'); if (!d || d.classList.contains('dis')) return; m.remove(); items[+d.dataset.ci].run(); };
}
document.addEventListener('mousedown', (e) => { if (!e.target.closest('.pop.ctx')) $$('.pop.ctx').forEach((p) => p.remove()); });
$('#sessionList').addEventListener('contextmenu', (e) => {
  const it = e.target.closest('.item'); if (!it) return;
  e.preventDefault();
  const sid = it.dataset.sid, s = S.sessions.find((x) => x.id === sid);
  ctxMenu(e.clientX, e.clientY, [
    { icon: 'edit', label: '重新命名', run: () => startRename(it) },
    { icon: 'pin', label: s && s.pinned ? '取消釘選' : '釘選到最上面', run: () => togglePin(sid) },
    { icon: 'copy', label: '複製 ID', hint: sid, run: () => copyText(sid, '已複製對話 ID') },
    '-',
    { icon: 'branch', label: '分支成新對話', run: () => forkSession(sid, 0) },
    { icon: 'download', label: '匯出 Markdown', run: () => exportSession(sid) },
    '-',
    { icon: 'archive', label: s && s.archived ? '取消封存' : '封存', run: () => toggleArchive(sid) },
    { icon: s?.locked ? 'unlock' : 'lock', label: s?.locked ? '解鎖對話' : '鎖定對話', run: () => setChatLock(sid, !s?.locked) },
    { icon: 'trash', label: '刪除', disabled: !!s?.locked, danger: true, run: () => deleteSession(sid) },
  ]);
});
$('#search').addEventListener('input', renderSessions);
document.addEventListener('keydown', (e) => {
  if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === 'k') { e.preventDefault(); $('#search').focus(); $('#search').select(); }
});
$('#sessionList').addEventListener('dblclick', (e) => {
  const it = e.target.closest('.item');
  if (!it || e.target.closest('.del')) return;
  startRename(it);
});
function startRename(it) {
  const sid = it.dataset.sid;
  const s = S.sessions.find((x) => x.id === sid);
  if (!s) return;
  const box = document.createElement('input');
  box.className = 'rename';
  box.value = s.title || '';
  it.replaceChildren(box);
  box.focus();
  box.select();
  let done = false;
  const save = async () => {
    if (done) return;
    done = true;
    const title = box.value.trim();
    if (title && title !== s.title) {
      try { Object.assign(s, await api('PATCH', '/api/sessions/' + sid, { title })); }
      catch (err) { toast('改名失敗：' + err.message); }
    }
    renderSessions();
    if (sid === S.sid) renderTitle();
  };
  box.addEventListener('keydown', (ev) => {
    ev.stopPropagation();
    if (ev.key === 'Enter') { ev.preventDefault(); save(); }
    if (ev.key === 'Escape') { done = true; renderSessions(); }
  });
  box.addEventListener('blur', save);
}

$('#newBtn').onclick = newSession;

function renderTitle() {
  if (tab().page) { $('#tbTitle').textContent = pageLabel(tab().page); document.title = `${pageLabel(tab().page)} · WOOF`; return; }
  const s = cur();
  $('#tbTitle').textContent = s ? s.title || '新對話' : '新對話';
  document.title = s ? `${s.title} · WOOF` : 'WOOF';
}

// ------------------------------------------------------------------ 浮動選單
function closePops() { $$('.pop.on').forEach((p) => p.classList.remove('on')); $$('.pill.on,.ic.on').forEach((b) => b.classList.remove('on')); closeSpick(); }
function openPop(menu, anchor) {
  const was = menu.classList.contains('on');
  closePops();
  if (was) return false;
  menu.classList.add('on');
  anchor.classList.add('on');
  const wrap = $('.cwrap').getBoundingClientRect();
  const a = anchor.getBoundingClientRect();
  const w = menu.offsetWidth;
  let left = a.left - wrap.left;
  if (left + w > wrap.width) left = Math.max(0, a.right - wrap.left - w);
  menu.style.left = left + 'px';
  popAbove(menu, anchor);
  return true;
}
// 選單貼在按鈕正上方（不要被上面的待辦面板推得老遠）
function popAbove(menu, anchor) {
  const wrap = $('.cwrap').getBoundingClientRect(), a = anchor.getBoundingClientRect();
  menu.style.bottom = Math.round(wrap.bottom - a.top + 8) + 'px';
}
document.addEventListener('mousedown', (e) => { if (!e.target.closest('.pop,.pill,#plusBtn,[data-spick]')) closePops(); });

// ------------------------------------------------------------------ 模型 / 思考強度
function selectedModel() { return modelOf(S.modelId); }
function renderModelSelect() {
  const s = cur();
  const firstOk = (S.models.find((m) => m.available) || S.models[0] || {}).id;
  const dflt = (S.models.find((m) => m.is_default && m.available) || {}).id;
  // 有對話 → 用對話自己的模型；新對話 → 這個新對話自己選的 → 設定裡的主要模型 → 第一個可用（不沿用上一個對話的模型）
  let want = (s && s.model) || (s ? null : S.draft.model) || dflt || firstOk;
  // 對話的模型被刪或改名：不偷換成別的，明白告訴使用者要重選
  const gone = !!(s && s.model && S.models.length && !modelOf(s.model));
  if (!gone && !modelOf(want)) want = firstOk;
  S.modelId = gone ? null : (want || null);
  const m = selectedModel();
  $('#modelPillTxt').textContent = m ? m.label : (gone ? '原模型已移除，請重選' : '選擇模型');
  $('#modelPill').classList.toggle('gone', gone);
  $('#modelPill').title = m ? `${m.vendor_label} · ${m.label}` : (gone ? `這個對話原本用「${s.model}」，它已經不在模型清單裡` : '切換模型');
  renderEffort();
  // 生成型模型：提示這則訊息會當成生成的描述
  const gk = m && (m.kind === 'image' || m.kind === 'video') ? m.kind : '';
  $('#input').placeholder = gk === 'image' ? '描述要生成的圖片（可附參考圖），Enter 送出' : gk === 'video' ? '描述要生成的影片（畫面、動作、鏡頭），Enter 送出' : I18N[uiLang()].ph;
  if ($('#modelMenu').classList.contains('on')) renderModelMenu();
}
// 思考強度：記的是「想要的強度」（每個對話各自的 effort；還沒送出的新對話記在 S.draft），送出時依模型檔位向下兼容（後端 woof/effort.py 同規則）
function effortIsToggle(m) { return !!m && m.efforts.length > 0 && m.efforts.map(effNorm).every((x) => x === 'off' || x === 'on'); }
// 檔位一律用小寫比對（送 API 的值就是這組小寫）；介面顯示才用 EFFORT_LABEL 的中文標籤
const effNorm = (v) => (typeof v === 'string' ? v.trim().toLowerCase() : v);
function effortWant() {
  const s = cur();
  return effNorm(s ? (s.effort || 'high') : (S.draft.effort || 'high'));   // 每個對話各自記；新對話預設高
}
function resolveEffort(m, want) {
  const es = ((m && m.efforts) || []).map(effNorm);
  if (!es.length) return null;
  want = effNorm(want);
  const dflt = es.includes(effNorm(m.default_effort)) ? effNorm(m.default_effort) : es[es.length - 1];
  if (!want) return dflt;
  if (es.includes(want)) return want;
  if (effortIsToggle(m)) return (want === 'off' || want === 'none') ? (es.includes('off') ? 'off' : 'on') : (es.includes('on') ? 'on' : 'off');
  const graded = es.filter((e) => EFFORT_SCALE.includes(e)).sort((a, b) => EFFORT_SCALE.indexOf(a) - EFFORT_SCALE.indexOf(b));
  if (want === 'off' || want === 'none') return es.includes('off') ? 'off' : (graded[0] || es[0]);
  if (!EFFORT_SCALE.includes(want)) return dflt;
  const below = graded.filter((e) => EFFORT_SCALE.indexOf(e) <= EFFORT_SCALE.indexOf(want));
  return below.length ? below[below.length - 1] : (graded[0] || dflt);
}
function currentEffort() { return resolveEffort(selectedModel(), effortWant()); }
// 標籤：沒被降級 →「高」；被降級 →「極高→高」；開關型 →「開／關」
function effortTag(m, want) {
  const got = resolveEffort(m, want);
  if (!got) return null;
  if (effortIsToggle(m)) return { text: EFFORT_LABEL[got], down: false, got };
  const w = want === 'none' ? 'off' : want;
  if (!w || w === got || !(EFFORT_SCALE.includes(w) || w === 'off')) return { text: EFFORT_LABEL[got] || got, down: false, got };
  return { text: `${EFFORT_LABEL[w]}→${EFFORT_LABEL[got]}`, down: true, got, want: w };
}
function renderEffort() {
  const m = selectedModel(), pill = $('#effortPill');
  if (!m || !m.efforts.length || m.kind === 'image' || m.kind === 'video') { pill.hidden = true; return; }
  pill.hidden = false;
  const t = effortTag(m, effortWant());
  $('#effortPillTxt').textContent = t.text;
  pill.classList.toggle('down', t.down);
  pill.title = t.down
    ? `思考：選了「${EFFORT_LABEL[t.want]}」，${m.label} 沒有這一檔，下兼容到「${EFFORT_LABEL[t.got]}」`
    : effortIsToggle(m) ? `思考：${EFFORT_LABEL[t.got]}（${m.label} 只能開／關）` : `思考強度：${EFFORT_LABEL[t.got]}`;
}
function modelMeta(m, withVendor) {
  const bits = [];
  if (withVendor) bits.push(m.vendor_label);
  if (fmtCtx(m.context_window)) bits.push(fmtCtx(m.context_window) + ' 上下文');
  if (m.kind === 'image' || m.kind === 'video') bits.push(m.kind === 'image' ? '生成圖片（訊息當提示詞，可附參考圖）' : '生成影片（訊息當提示詞，約 1–3 分鐘）');
  else { if (m.vision) bits.push('看圖'); bits.push(m.efforts.length ? '可調思考' : '不支援思考'); }
  if (!m.available) bits.push('插件未載入');
  else if (m.no_key) bits.push('還沒設 API key');
  else if (m.down) bits.push('服務商暫停中：' + m.down);
  return bits.join(' · ');
}
const STAR_SVG = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"><path d="M12 3.6l2.6 5.5 6 .8-4.4 4.1 1.1 5.9L12 17.1l-5.3 2.8 1.1-5.9-4.4-4.1 6-.8z"/></svg>';
const STAR_ON = STAR_SVG.replace('fill="none"', 'fill="currentColor"');
// 生成型模型（生圖、影片）不放進聊天的模型選單：在「設定 → 模型用途 → 生圖・生影片」選，給工具與子代理用
function isGenModel(m) { return m.kind === 'image' || m.kind === 'video'; }
function visibleModels() { return S.models.filter((m) => m.enabled !== false && !isGenModel(m)); }
function vendorName(id) { const v = S.vendors.find((x) => x.id === id); return v ? v.label || v.id : (id || '其他'); }
function mgrpOpenSet() {
  try { const v = JSON.parse(localStorage.getItem('woof.mgrpOpen') || 'null'); if (Array.isArray(v)) return new Set(v); } catch (e) { /* 壞值當沒設 */ }
  const m = selectedModel(); return new Set(m ? [m.vendor || ''] : []);
}
function modelRowHtml(m) {
  const pinned = S.pins.has(m.id), on = m.id === S.modelId;
  const gen = m.kind === 'image' ? '生圖' : m.kind === 'video' ? '影片' : '';
  const t = m.efforts.length && !gen ? effortTag(m, effortWant()) : null;
  const warn = !m.available ? '插件未載入' : m.no_key ? '未設 key' : m.down ? '服務商暫停' : '';
  return `<div class="mrow${on ? ' on' : ''}${m.available && !m.no_key ? '' : ' na'}" data-id="${esc(m.id)}" title="${esc(modelMeta(m, true))}">`
    + `<span class="mstar${pinned ? ' on' : ''}" data-pin="${esc(m.id)}" title="${pinned ? '取消我的最愛' : '加入我的最愛'}">${pinned ? STAR_ON : STAR_SVG}</span>`
    + `<span class="mn">${esc(m.label)}</span>`
    + (warn ? `<span class="mwarn">${warn}</span>` : '')
    + (gen ? `<span class="echip" title="生成型模型：訊息內容當提示詞，回覆是生成的${gen === '生圖' ? '圖片' : '影片'}">${gen}</span>` : '')
    + (t ? `<span class="echip${t.down ? ' down' : ''}" title="${t.down ? `選「${EFFORT_LABEL[t.want]}」，這個模型下兼容到「${EFFORT_LABEL[t.got]}」` : '這個模型目前的思考強度，點右邊箭頭可以改'}">思考 ${esc(t.text)}</span>` : '')
    + `<span class="mck">${on ? ico('check') : ''}</span>`
    + (m.efforts.length && !gen ? `<span class="mmore" data-eff="${esc(m.id)}" title="思考選項">${ico('right')}</span>` : '<span class="mmore none"></span>')
    + '</div>';
}
function renderModelMenu() {
  const q = $('#modelSearch').value.trim().toLowerCase();
  const match = (m) => !q || `${m.label} ${m.vendor_label} ${m.id}`.toLowerCase().includes(q);
  const open = mgrpOpenSet();
  let html = '';
  const favs = visibleModels().filter((m) => S.pins.has(m.id) && match(m));
  const favSet = new Set(favs.map((m) => m.id));
  if (favs.length) {
    html += '<div class="mgrp fav">我的最愛</div>';
    // 同一家放在一起，家的順序跟下面服務商清單一樣
    const vo = S.vendors.map((v) => v.id), rank = (k) => vo.indexOf(k || '') + 1 || 999;
    const byV = new Map();
    for (const m of favs) { const k = m.vendor || ''; if (!byV.has(k)) byV.set(k, []); byV.get(k).push(m); }
    for (const k of [...byV.keys()].sort((a, b) => rank(a) - rank(b))) {
      html += `<div class="mfv">${esc(vendorName(k))}</div>` + byV.get(k).map(modelRowHtml).join('');
    }
  }
  const groups = new Map();
  for (const m of visibleModels()) {
    if (!match(m) || favSet.has(m.id)) continue;   // 已經在「我的最愛」的不再重複列
    const k = m.vendor || '';
    if (!groups.has(k)) groups.set(k, []);
    groups.get(k).push(m);
  }
  const order = S.vendors.map((v) => v.id);
  const keys = [...groups.keys()].sort((a, b) => (order.indexOf(a) + 1 || 999) - (order.indexOf(b) + 1 || 999));
  for (const k of keys) {
    const isOpen = !!q || open.has(k);
    const ms = groups.get(k);
    html += `<div class="mgrp vg${isOpen ? ' open' : ''}" data-vg="${esc(k)}"><span>${esc(vendorName(k))}</span>${ico('down')}<small>${ms.length}</small></div>`;
    if (isOpen) html += ms.map(modelRowHtml).join('');
  }
  $('#modelList').innerHTML = html || '<div class="mempty">找不到模型。到「編輯模型」可以勾選顯示。</div>';
}
async function reloadModels(quiet) {
  const st = await api('GET', '/api/state');
  S.models = st.models; S.vendors = st.vendors || []; S.backends = st.backends || [];
  renderModelSelect();
  if (!quiet) notify('ok', '已重新整理模型');
}
function openModelEdit() {
  closePops();
  let ov = $('#mEdit');
  if (!ov) {
    ov = document.createElement('div'); ov.id = 'mEdit'; ov.className = 'medit';
    ov.innerHTML = `<div class="medit-box"><div class="medit-hd"><span>模型</span><span class="cp-x" data-medit="close" title="關閉">${ico('x')}</span></div>`
      + '<label class="msearch"><svg><use href="#i-search"/></svg><input id="mEditQ" placeholder="搜尋模型"></label>'
      + '<div class="medit-list" id="mEditList"></div>'
      + '<div class="medit-ft"><span data-medit="add">新增提供方…</span><span data-medit="reset">恢復預設</span></div></div>';
    document.body.appendChild(ov);
    ov.addEventListener('click', onModelEditClick);
    ov.addEventListener('mousedown', (e) => { if (e.target === ov) ov.classList.remove('on'); });
    $('#mEditQ', ov).addEventListener('input', renderModelEdit);
    ov.addEventListener('keydown', (e) => { if (e.key === 'Escape') ov.classList.remove('on'); });
  }
  S.meditOpen = S.meditOpen || new Set();
  ov.classList.add('on');
  $('#mEditQ', ov).value = '';
  renderModelEdit();
  $('#mEditQ', ov).focus();
}
function renderModelEdit() {
  const ov = $('#mEdit'); if (!ov) return;
  const q = $('#mEditQ', ov).value.trim().toLowerCase();
  const match = (m) => !q || `${m.label} ${m.vendor_label} ${m.id}`.toLowerCase().includes(q);
  const groups = new Map();
  for (const m of S.models) {
    if (!match(m) || isGenModel(m)) continue;
    const k = m.vendor || '';
    if (!groups.has(k)) groups.set(k, []);
    groups.get(k).push(m);
  }
  const order = S.vendors.map((v) => v.id);
  const keys = [...groups.keys()].sort((a, b) => (order.indexOf(a) + 1 || 999) - (order.indexOf(b) + 1 || 999));
  let html = '';
  for (const k of keys) {
    const ms = groups.get(k);
    const on = ms.filter((m) => m.enabled !== false).length;
    const st = on === 0 ? 'none' : on === ms.length ? 'all' : 'some';
    const isOpen = !!q || S.meditOpen.has(k);
    html += `<div class="mv${isOpen ? ' open' : ''}"><span class="mvn" data-vexp="${esc(k)}">${esc(vendorName(k))}${ico('right')}<small>${on}/${ms.length}</small></span>`
      + `<span class="tri ${st === 'all' ? 'on' : st === 'some' ? 'some' : ''}" data-vtog="${esc(k)}" data-st="${st}" title="${st === 'all' ? '全部隱藏' : '全部顯示'}"></span></div>`;
    if (isOpen) html += ms.map((m) => `<div class="mm"><span class="mt">${esc(m.label)}</span>`
      + `<span class="sw sm${m.enabled !== false ? ' on' : ''}" data-mtog="${esc(m.id)}" title="${m.enabled !== false ? '在選單裡隱藏' : '在選單裡顯示'}"></span></div>`).join('');
  }
  $('#mEditList', ov).innerHTML = html || '<div class="mempty">找不到模型</div>';
}
async function saveModelsEnabled(map) {
  try {
    const c = await api('GET', '/api/settings');
    const models = c.models.map((m) => {
      const x = { ...m };
      if (m.id in map) { if (map[m.id]) delete x.enabled; else x.enabled = false; }
      return x;
    });
    await api('POST', '/api/settings', { models });
    await reloadModels(true);
    renderModelEdit();
  } catch (err) { notify('error', '儲存失敗', err.message); }
}
async function onModelEditClick(e) {
  const ov = $('#mEdit');
  if (e.target.closest('[data-medit="close"]')) { ov.classList.remove('on'); return; }
  if (e.target.closest('[data-medit="add"]')) { ov.classList.remove('on'); openSettings('vendors'); return; }
  if (e.target.closest('[data-medit="reset"]')) { await saveModelsEnabled(Object.fromEntries(S.models.map((m) => [m.id, true]))); return; }
  const ex = e.target.closest('[data-vexp]');
  if (ex) { const k = ex.dataset.vexp; S.meditOpen.has(k) ? S.meditOpen.delete(k) : S.meditOpen.add(k); renderModelEdit(); return; }
  const vt = e.target.closest('[data-vtog]');
  if (vt) {
    const turnOn = vt.dataset.st !== 'all', k = vt.dataset.vtog;
    await saveModelsEnabled(Object.fromEntries(S.models.filter((m) => (m.vendor || '') === k && !isGenModel(m)).map((m) => [m.id, turnOn])));
    return;
  }
  const mt = e.target.closest('[data-mtog]');
  if (mt) {
    const id = mt.dataset.mtog, m = S.models.find((x) => x.id === id);
    await saveModelsEnabled({ [id]: m.enabled === false });
  }
}
async function chooseModel(id) {
  const m = modelOf(id); if (!m) return;
  if (!m.available) { notify('error', `「${m.label}」不能用`, '它需要的插件沒有載入。'); return; }
  S.modelId = m.id;
  const s = cur();
  if (!s) S.draft.model = m.id;   // 只記在這個還沒送出的新對話
  if (s) {
    Object.assign(s, await api('PATCH', `/api/sessions/${s.id}`, { model: m.id, effort: effortWant() }));
    renderSessions();
  }
  closePops(); renderModelSelect(); renderMeter();
  if (!S.msgs.length) renderChat();
}
$('#modelPill').onclick = () => {
  if (openPop($('#modelMenu'), $('#modelPill'))) {
    $('#modelSearch').value = ''; renderModelMenu(); $('#modelSearch').focus();
    $('#modelList').scrollTop = 0;  // 從最上面開始：我的最愛在最上面
  }
};
$('#modelSearch').addEventListener('input', renderModelMenu);
$('#modelSearch').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') { const r = $('#modelList .mrow:not(.na)'); if (r) chooseModel(r.dataset.id); }
  if (e.key === 'Escape') { e.stopPropagation(); closePops(); }
});
$('#modelList').addEventListener('click', (e) => {
  const pin = e.target.closest('[data-pin]');
  if (pin) {
    const id = pin.dataset.pin;
    S.pins.has(id) ? S.pins.delete(id) : S.pins.add(id);
    localStorage.setItem('woof.pins', JSON.stringify([...S.pins]));
    renderModelMenu();
    return;
  }
  const vg = e.target.closest('[data-vg]');
  if (vg) {
    const set = mgrpOpenSet(), k = vg.dataset.vg;
    set.has(k) ? set.delete(k) : set.add(k);
    localStorage.setItem('woof.mgrpOpen', JSON.stringify([...set]));
    renderModelMenu();
    return;
  }
  const more = e.target.closest('[data-eff]');
  if (more) { openEffortMenu(modelOf(more.dataset.eff), more.closest('.mrow')); return; }
  const r = e.target.closest('.mrow'); if (r) chooseModel(r.dataset.id);
});
$('#modelReload').onclick = async () => { closePops(); await reloadModels(false); };
$('#modelAdd').onclick = () => { closePops(); openSettings('vendors'); };
$('#modelEdit').onclick = () => openModelEdit();
// 思考選單：上面「思考」開關，下面「推理強度」整條檔位；模型沒有的檔位標「下兼容到 X」
function effortMenuHtml(m) {
  const want = effortWant(), got = resolveEffort(m, want);
  const effs = (m.efforts || []).map(effNorm);
  const thinkOn = want !== 'off' && want !== 'none';
  const canOff = effs.includes('off');
  let h = `<div class="phd">${esc(m.label)}</div>`
    + `<div class="mi etog" data-etog="${thinkOn ? 'off' : 'on'}">思考<small>${!thinkOn && !canOff ? `不能關，下兼容到 ${EFFORT_LABEL[got]}` : ''}</small><span class="sw sm${thinkOn ? ' on' : ''}"></span></div>`;
  if (effortIsToggle(m)) return h + '<div class="ehint">這個模型只有開／關，不分強度。</div>';
  h += '<div class="sep"></div><div class="phd">推理強度</div>';
  for (const lv of EFFORT_SCALE) {
    const r = resolveEffort(m, lv), sel = thinkOn && lv === want;
    h += `<div class="mi${sel ? ' on' : ''}${r !== lv ? ' down' : ''}" data-e="${lv}"><span class="mck">${sel ? ico('check') : ''}</span>${EFFORT_LABEL[lv]}`
      + `<small>${r !== lv ? `下兼容到 ${EFFORT_LABEL[r]}` : ''}</small></div>`;
  }
  return h;
}
function openEffortMenu(m, anchorRow) {
  if (!m || !m.efforts.length) return;
  const menu = $('#effortMenu');
  if (!anchorRow) { if (!openPop(menu, $('#effortPill'))) return; }
  menu.dataset.mid = m.id;
  menu.innerHTML = effortMenuHtml(m);
  if (anchorRow) {
    // 從模型選單某一列的「›」打開：貼在模型選單旁邊
    menu.classList.add('on');
    const wrap = $('.cwrap').getBoundingClientRect(), mm = $('#modelMenu').getBoundingClientRect();
    let left = mm.right - wrap.left + 6;
    if (left + menu.offsetWidth > wrap.width) left = Math.max(0, mm.left - wrap.left - menu.offsetWidth - 6);
    menu.style.left = left + 'px';
  } else {
    const wrap = $('.cwrap').getBoundingClientRect(), a = $('#effortPill').getBoundingClientRect();
    let left = a.left - wrap.left;
    if (left + menu.offsetWidth > wrap.width) left = Math.max(0, a.right - wrap.left - menu.offsetWidth);
    menu.style.left = left + 'px';
    menu.style.bottom = $('#modelMenu').style.bottom;
  }
}
$('#effortPill').onclick = () => openEffortMenu(selectedModel(), null);
async function setEffort(val, mid) {
  if (val === 'on') val = localStorage.getItem('woof.effortLastOn') || 'high';
  if (val !== 'off') localStorage.setItem('woof.effortLastOn', val);
  const s = cur();
  if (s) { Object.assign(s, await api('PATCH', `/api/sessions/${s.id}`, { effort: val })); renderSessions(); }
  else S.draft.effort = val;   // 還沒送出的新對話：只記在這個草稿
  if (mid && mid !== S.modelId) return chooseModel(mid);
  closePops(); renderEffort();
}
$('#effortMenu').onclick = async (e) => {
  const b = e.target.closest('[data-e],[data-etog]'); if (!b) return;
  await setEffort(b.dataset.e ?? b.dataset.etog, $('#effortMenu').dataset.mid);
};

// 上下文用量：模型回報的輸入（已含快取）＋輸出；舊資料沒有 context_used 時自己算
// 底部用量圈和上下文面板都先看即時回報；重開分頁時直接讀對話存好的用量。
const currentUsage = () => S.usage[S.sid] ?? cur()?.engine_state?.usage;
const ctxUsed = (u) => !u ? 0 : u.context_used != null ? Number(u.context_used) || 0 : (u.input_tokens || 0) + (u.output_tokens || 0);
function renderMeter() {
  const u = currentUsage(), m = selectedModel();
  const comp = Number(((cur() || {}).engine_state || {}).compress_count || 0);
  const win = winOf(u, m);
  const ring = $('#meterFill').parentElement;
  const compTxt = comp ? ` · 壓縮 ${comp} 次` : '';
  if (!u) { ring.classList.remove('hot'); ring.style.setProperty('--p', 0); $('#meterTxt').textContent = '上下文 —' + compTxt; $('#meterTip').textContent = '上下文用量：送出第一則訊息後才會有數字'; return; }
  if (!win) {
    // 模型沒填上下文窗口：只顯示用了多少
    const n = ctxUsed(u);
    ring.style.setProperty('--p', 0);
    $('#meterTxt').textContent = '上下文 ' + (n >= 1000 ? (n / 1000).toFixed(1) + 'k' : n) + compTxt;
    $('#meterTip').textContent = `上下文：${n.toLocaleString()} tokens（這個模型沒有設定上下文窗口，在「設定 → 模型商」的模型或「設定 → 壓縮 → 上下文大小」填上就會顯示百分比）`;
    return;
  }
  const used = ctxUsed(u);
  const pct = Math.min(100, used / win * 100);
  const est = u.estimated ? '約 ' : '';
  ring.style.setProperty('--p', pct.toFixed(1));
  ring.classList.toggle('hot', pct >= 70);
  $('#meterTxt').textContent = '上下文 ' + est + (pct < 1 ? '<1%' : Math.round(pct) + '%') + compTxt;
  const cache = u.cache_read != null ? `，其中 ${Number(u.cache_read).toLocaleString()} 走快取` : '';
  $('#meterTip').textContent = `上下文：${est}${used.toLocaleString()} / ${win.toLocaleString()} tokens（${pct.toFixed(1)}%）${cache}${u.estimated ? '。壓縮或回溯後的估計值，下一次回覆後換成模型回報的數字' : ''}${sessWin() ? '。上下文大小用這個對話自己設的' : S.ctxCap ? `。上下文大小用壓縮設定的 ${Number(S.ctxCap).toLocaleString()}` : ''}`;
}

// ------------------------------------------------------------------ 對話內容
// `cd <工作目錄> && 指令` 是每一條都一樣的樣板，卡片上不顯示；
// 真的換到別的目錄才在前面標一個 [資料夾] 提醒
function splitCd(cmd) {
  const raw = String(cmd || '');
  const m = raw.match(/^\s*cd\s+(?:"([^"]+)"|'([^']+)'|(\S+))\s*(?:&&|;|\n)\s*([\s\S]*)$/);
  if (!m) return { body: raw, dir: '' };
  const dir = m[1] || m[2] || m[3] || '';
  return { body: m[4], dir };
}
function normPath(p) {
  return String(p || '').replace(/\\/g, '/').replace(/^\/([A-Za-z])\//, '$1:/').replace(/^\/?([A-Za-z]):\//, (x, d) => d.toLowerCase() + ':/')
    .replace(/\/+$/, '').toLowerCase();
}
function toolArgSummary(name, a) {
  if (!a) return '';
  // 工具延遲載入的橋接：直接顯示真正要用的工具
  if (name === 'tool_call' && Array.isArray(a.calls)) return '→ ' + a.calls.map((c) => (c && c.name) || '?').join('、');
  if ((name === 'tool_search' || name === 'web_search') && Array.isArray(a.queries)) return a.queries.join('、').slice(0, 160);
  if (name === 'tool_describe' && Array.isArray(a.names)) return a.names.join('、').slice(0, 160);
  if (name === 'vision_analyze' && Array.isArray(a.images)) {
    const ps = a.images.map((x) => x && (x.path || x.url) ? String(x.path || x.url).split(/[\\/]/).pop() + (x.region ? '[' + x.region + ']' : '') : '?');
    return `${ps.length} 張：` + ps.join('、').slice(0, 160);
  }
  if (name === 'view_page') {
    const n = Array.isArray(a.shots) ? a.shots.length : 1;
    return String(a.path || a.url || '').slice(0, 140) + (n > 1 ? `（${n} 張）` : '');
  }
  if (name === 'watch_video') {
    const at = Array.isArray(a.times) ? a.times.join('、') + ' 秒' : (a.start != null || a.end != null) ? `${a.start ?? 0}–${a.end ?? ''} 秒` : '';
    return [String(a.url || a.path || '').slice(0, 140), at].filter(Boolean).join(' ');
  }
  if (name === 'process') {
    const { body, dir } = splitCd(a.command || '');
    const same = !dir || !S.workdir || normPath(dir) === normPath(S.workdir);
    const bits = [a.action, a.task_id, a.timeout ? `最多 ${a.timeout} 秒` : ''].filter(Boolean);
    if (a.command) bits.push((same ? '' : `[${dir.split(/[\\/]/).filter(Boolean).pop() || dir}] `) + body.split(NL)[0].slice(0, 140));
    return bits.join(' ');
  }
  if (name === 'terminal' && a.command) {
    const { body, dir } = splitCd(a.command);
    const same = !dir || !S.workdir || normPath(dir) === normPath(S.workdir);
    const tag = same ? '' : `[${dir.split(/[\\/]/).filter(Boolean).pop() || dir}] `;
    return tag + body.trim().split(NL).join(' ').slice(0, 300);
  }
  const v = a.command || a.path || a.file_path || a.pattern || a.query || a.prompt || a.goal || a.name || a.url || a.description || '';
  return typeof v === 'string' ? v.split(NL)[0].slice(0, 160) : JSON.stringify(a).slice(0, 160);
}
// 工具參數照人看的方式排：字串裡的換行真的換行（不顯示 \n），多行內容縮排在欄位名底下
function fmtArgs(a) {
  if (!a || typeof a !== 'object') return String(a ?? '');
  const lines = [];
  for (const [k, v] of Object.entries(a)) {
    if (typeof v === 'string') {
      if (v.includes(NL) || v.length > 120) lines.push(`${k}:`, ...v.split(NL).map((l) => '  ' + l));
      else lines.push(`${k}: ${v}`);
    } else if (Array.isArray(v) && v.length > 1 && v.every((x) => typeof x === 'string')) lines.push(`${k}:`, ...v.map((x) => '  ' + x));
    else lines.push(`${k}: ${JSON.stringify(v)}`);
  }
  return lines.join(NL);
}
// 失敗的工具要一眼看到原因，不然只有「失敗 · 7ms」，得點開才知道為什麼
function errPreview(name, out) {
  const t = String(out || '').trim();
  if (!t) return '（沒有錯誤訊息）';
  const lines = t.split(NL).map((s) => s.trim()).filter(Boolean);
  // terminal／process 的錯誤在結尾（traceback 最後一行、curl 的失敗原因），前面都是命令回顯
  // 先挑看起來像錯誤的那幾行（KeyError、curl: (6)、Permission denied…），沒有就取結尾
  const ERR_RE = /error|exception|traceback|refused|denied|not found|no such|cannot|failed|fatal|exit [1-9]|退出碼 [1-9]/i;
  const bad = lines.filter((l) => ERR_RE.test(l));
  const pick = bad.length ? bad.slice(-2) : ((name === 'terminal' || name === 'process') ? lines.slice(-2) : lines.slice(0, 3));
  return pick.join(' · ').slice(0, 300);
}

function toolCard(call, result) {
  if (call.name === 'ask_user' && result && !result.is_error && askArgsMulti(call.args)) {
    const el = askDoneMulti(call.args, String(result.output || ''));
    el.dataset.id = call.id;
    return el;
  }
  if (call.name === 'ask_user' && result && !result.is_error) {
    const out = String(result.output || '');
    const q0 = ((call.args || {}).questions || [])[0];
    const d = { id: call.id, question: (call.args || {}).question || (q0 && (q0.question || q0)) || '' };
    const w = out.match(/等了 (?:(\d+) 分(?: (\d+) 秒)?(?:鐘)?|(\d+) 秒)都沒回/);
    if (out.startsWith(NO_REPLY_TAG)) { d.timedOut = true; d.waited = w ? (Number(w[1] || 0) * 60 + Number(w[2] || 0) + Number(w[3] || 0)) : 0; }
    else { d.answer = out.replace(/^使用者回答：/, ''); d.skipped = d.answer === ASK_SKIP || /^（?略過/.test(d.answer); }
    const el = askDoneCard(d, '問你');
    el.dataset.id = call.id;
    return el;
  }
  const live = S.tools[call.id] || {};
  const running = !result && live.running;
  const out = result ? result.output : live.output != null ? live.output : live.out || '';
  const isErr = result ? result.is_error && !result.skipped : live.is_error && !live.skipped;
  let st;
  if (!result && S.approvals[call.id]) st = '<span class="st-run">等你確認</span>';
  else if (running) st = `<span class="st-run"><span class="spin"></span>執行中<span class="el" data-t0="${live.t0 || Date.now()}"></span></span>`;
  else if (!result && !live.output && live.stopped) st = '<span class="st-dim">已停止</span>';
  else if (result ? result.skipped : live.skipped) st = '<span class="st-dim">先不跑，看你的插話</span>';
  else if (isErr) st = `<span class="st-bad">失敗${live.ms != null ? ' · ' + fmtMs(live.ms) : ''}</span>`;
  else if (result || live.output != null) st = `<span class="st-ok">${ico('check')}${live.ms != null ? fmtMs(live.ms) : ''}</span>`;
  else st = `<span class="st-dim">${S.running.has(S.sid) ? '還沒開始，等前面的做完' : '中斷，沒有結果'}</span>`;
  const el = document.createElement('div');
  el.className = `tool${running ? ' open' : ''}${isErr ? ' err' : ''}`;
  el.dataset.id = call.id;
  const args = fmtArgs(call.args);
  el.innerHTML = `<div class="th"><span class="ti">${TOOL_ICON[call.name] || '🔧'}</span><code>${esc(toolSwitchLabel(call.name))}</code><span class="arg" title="${esc(toolArgSummary(call.name, call.args))}">${esc(toolArgSummary(call.name, call.args))}</span><span class="st">${st}</span>${ico('right', 'chev')}</div><pre></pre>`;
  if (isErr && !running) {
    const eb = document.createElement('div');
    eb.className = 'terr';
    eb.textContent = errPreview(call.name, out);
    eb.title = '點開看完整輸出';
    eb.onclick = (ev) => { ev.stopPropagation(); el.classList.toggle('open'); };
    el.insertBefore(eb, $('pre', el));
  }
  // 執行中還沒有輸出：先顯示參數，不要一片空白
  const raw = running ? (out || args + NL + '────────' + NL + '（等待輸出…）') : args + NL + '────────' + NL + (out || '');
  const parts = raw.split(NL);
  const clip = parts.length > 14 && !(S.fullTools && S.fullTools.has(call.id));
  $('pre', el).textContent = (clip ? parts.slice(-8).join(NL) : raw).slice(-30000);
  if (clip) {
    const more = document.createElement('div');
    more.className = 'more';
    more.textContent = '顯示全部（還有 ' + (parts.length - 8) + ' 行）';
    more.onclick = (ev) => {
      ev.stopPropagation();
      S.fullTools = S.fullTools || new Set();
      S.fullTools.add(call.id);
      el.classList.add('open');
      $('pre', el).textContent = raw.slice(-30000);
      more.remove();
    };
    el.appendChild(more);
  }
  if (S.openTools && S.openTools.has(call.id)) el.classList.add('open');
  // 工具交給模型自己看的圖（vision_analyze）：卡片上直接顯示，點一下用看圖器開
  const imgs = (result && result.images) || live.images || [];
  if (imgs.length) {
    const box = document.createElement('div');
    box.className = 'timgs';
    for (const p of imgs) {
      const im = document.createElement('img');
      im.src = fileUrl(p.snap || p.path); im.loading = 'lazy'; im.title = p.path;
      im.onerror = () => {
        const gone = document.createElement('span');
        gone.className = 'tgone'; gone.textContent = '圖片已清理'; gone.title = p.path;
        im.replaceWith(gone);
      };
      im.onclick = (ev) => { ev.stopPropagation(); openViewer(im, [...box.querySelectorAll('img')].map((x) => x.src)); };
      box.appendChild(im);
    }
    el.insertBefore(box, $('pre', el));
  }
  if (call.name === 'delegate_task') {
    const sids = [...String(out || '').matchAll(/對話 ([0-9a-f]{12})）/g)].map((x) => x[1]);
    // 執行中還沒有輸出：只列「這次派出的」一般子代理（審核另外一疊，不混進來）
    const t0 = Number(call.started || 0) || 0;
    const kids = S.sessions.filter((s) => s.parent === S.sid && subKind(s) !== 'review'
      && (sids.includes(s.id) || (running && (!t0 || (s.created || 0) >= t0 - 2))));
    const list = sids.length ? sids.map((id) => S.sessions.find((s) => s.id === id) || { id, title: '子代理' }) : kids;
    if (list.length) {
      const bar = document.createElement('details');
      bar.className = 'subfold';
      bar.dataset.tk = 'subfold-' + (call.id || S.sid || '');
      bar.open = THINK_OPEN.has(bar.dataset.tk);
      const rows = list.map((s) => {
        const live = S.running.has(s.id) || s.busy;
        return `<div class="subrow"><span class="sl" data-opensub="${esc(s.id)}">${ico('agent')}${esc(s.title || '子代理')}</span>`
          + (live ? `<span class="sb stop" data-stopsub="${esc(s.id)}">停止</span>` : '')
          + `<span class="sb" data-closesub="${esc(s.id)}">關閉</span></div>`;
      }).join('');
      bar.innerHTML = `<summary>${ico('agent')}子代理 ${list.length} 個（點開看）</summary><div class="sublinks">${rows}</div>`;
      el.appendChild(bar);
    }
  }
  const ap = !result && S.approvals[call.id];   // 已經有結果的卡不掛確認列（舊卡跟新的呼叫撞 id 時不會掛錯）
  if (ap) {
    el.classList.add('ask', 'open');
    const bar = document.createElement('div');
    bar.className = 'approve';
    bar.innerHTML = `<span class="q"><b>需要你確認</b> · 允許執行 <code>${esc(toolSwitchLabel(call.name))}</code>？${ap.reason ? `<small class="ap-why${/^危險/.test(ap.reason) ? ' bad' : ''}">${esc(ap.reason)}</small>` : ''}</span>`
      + `<span class="btn sm" data-approve="deny" data-id="${esc(call.id)}">拒絕</span>`
      + `<span class="btn sm" data-approve="always" data-id="${esc(call.id)}" title="這個對話之後的工具都直接執行（含危險指令；絕對禁止和黑名單照擋）。換權限模式就取消">這個對話都允許</span>`
      + `<span class="btn sm primary" data-approve="allow" data-id="${esc(call.id)}">允許</span>`;
    el.appendChild(bar);
  }
  return el;
}
$('#chat').addEventListener('click', (e) => {
  const os = e.target.closest('[data-opensub]');
  if (os) { e.stopPropagation(); openSession(os.dataset.opensub); return; }
  const ss = e.target.closest('[data-stopsub]');
  if (ss) { e.stopPropagation(); stopSub(ss.dataset.stopsub); return; }
  const cs = e.target.closest('[data-closesub]');
  if (cs) { e.stopPropagation(); closeSub(cs.dataset.closesub); return; }
  if (e.target.closest('[data-backparent]')) { const s = cur(); if (s && s.parent) openSession(s.parent); return; }
  const ap = e.target.closest('[data-approve]');
  if (ap) {
    if (wsSend({ type: 'approve', id: ap.dataset.id, decision: ap.dataset.approve })) { delete S.approvals[ap.dataset.id]; renderChat(); }
    return;
  }
  const act = e.target.closest('[data-act]');
  if (act && act.closest('.acts')) return msgAction(act.dataset.act, act.closest('.msg'));
  const th = e.target.closest('.tool .th');
  if (th) {
    const t = th.parentElement; t.classList.toggle('open');
    S.openTools = S.openTools || new Set();
    t.classList.contains('open') ? S.openTools.add(t.dataset.id) : S.openTools.delete(t.dataset.id);
  }
  const img = e.target.closest('.thumbs img, .md img, .bubble img');
  if (img) { e.preventDefault(); e.stopPropagation(); openViewer(img); return; }
  // 回覆裡指向圖片的連結（本機檔或網路圖片）也在 WOOF 裡看，不開瀏覽器
  const fl = e.target.closest('a.flink');
  if (fl) { e.preventDefault(); e.stopPropagation(); openFlink(fl); return; }
  const lk = e.target.closest('.md a[href]');
  if (lk && IMG_EXT.test((lk.getAttribute('href') || '').split(/[?#]/)[0])) { e.preventDefault(); openViewer({ src: lk.href }); return; }
  const sug = e.target.closest('[data-suggest]');
  if (sug) { input.value = sug.dataset.suggest; autosize(); input.focus(); }
});
// ── 看圖（在 WOOF 裡開，不丟瀏覽器）────────────────────────────
const V = { list: [], i: 0, s: 1, x: 0, y: 0, rot: 0, fit: 1, moved: false };
const vImg = $('#viewerImg'), vStage = $('#vStage');
function openViewer(img, list) {
  // 寵物欄的圖：左右切換只在寵物送過的圖之間，不混進主對話的圖
  const pet = img && img.closest && img.closest('#panePet');
  // 主對話：只在這一則（這次回覆，或自己送的那句）的圖之間切換，不翻到別則。點路徑開的圖，用最後貼出它的那一則
  const SEL = '.thumbs img, .md img, .bubble img';
  const at = img.closest ? img : [...$('#chat').querySelectorAll(SEL)].reverse().find((x) => x.src === img.src);
  const msg = at && at.closest('.msg');
  const all = (pet ? [...$('#petHist').querySelectorAll('.patt img')] : msg ? [...msg.querySelectorAll(SEL)] : []).filter((x) => x.src);
  if (list && list.length) { V.list = [...new Set(list)]; V.i = V.list.indexOf(img.src); }
  else {
    // 照畫面的排列一張接一張：同一張圖貼了兩次也各留在原位，從點的那一張開始算；緊鄰的重複才併成一張
    V.list = []; V.i = -1;
    for (const x of all) {
      if (V.list[V.list.length - 1] !== x.src) V.list.push(x.src);
      if (x === img) V.i = V.list.length - 1;
    }
    if (V.i < 0) V.i = V.list.indexOf(img.src);
  }
  if (V.i < 0) { V.list = [img.src]; V.i = 0; }   // 不在對話裡的圖（檔案、產物）只看那一張，不會跳成別張
  $('#viewer').classList.add('on');
  $('#viewer').classList.toggle('multi', V.list.length > 1);
  showViewerImg();
}
function closeViewer() { $('#viewer').classList.remove('on'); vImg.removeAttribute('src'); }
function viewerPath(src) { try { return new URL(src).searchParams.get('path') || ''; } catch { return ''; } }
function showViewerImg() {
  const src = V.list[V.i]; const p = viewerPath(src);
  $('#vName').textContent = (p ? p.split(/[\\/]/).pop() : '圖片') + (V.list.length > 1 ? `　${V.i + 1} / ${V.list.length}` : '');
  $('#vFolder').hidden = !(p && D && D.showItem);
  $('#viewer').classList.toggle('first', V.i === 0);
  $('#viewer').classList.toggle('last', V.i === V.list.length - 1);
  V.rot = 0;
  vImg.onload = () => { viewerFit(false); };
  vImg.src = src;
  if (vImg.complete && vImg.naturalWidth) viewerFit(false);
}
function viewerFitScale() {
  const r = vStage.getBoundingClientRect(); const side = V.rot % 180 !== 0;
  const w = side ? vImg.naturalHeight : vImg.naturalWidth, h = side ? vImg.naturalWidth : vImg.naturalHeight;
  if (!w || !h) return 1;
  return Math.min((r.width - 120) / w, (r.height - 150) / h, 1);   // 下方留給工具列
}
function viewerApply(anim) {
  vImg.classList.toggle('anim', !!anim);
  vImg.style.transform = `translate(-50%,-50%) translate(${V.x}px,${V.y}px) rotate(${V.rot}deg) scale(${V.s})`;
  $('#vPct').textContent = Math.round(V.s * 100) + '%';
}
function viewerFit(anim = true) { V.fit = viewerFitScale(); V.s = V.fit; V.x = 0; V.y = -26; viewerApply(anim); }
// 以畫面上某一點為中心縮放（滾輪、雙擊用游標位置；按鈕用畫面中心）
function viewerZoom(to, cx, cy, anim) {
  const r = vStage.getBoundingClientRect();
  const s2 = Math.min(16, Math.max(0.05, to));
  const ox = (cx ?? r.left + r.width / 2) - (r.left + r.width / 2), oy = (cy ?? r.top + r.height / 2) - (r.top + r.height / 2);
  V.x = ox - (ox - V.x) * (s2 / V.s); V.y = oy - (oy - V.y) * (s2 / V.s); V.s = s2;
  viewerApply(anim);
}
function viewerStep(d) { if (!V.list[V.i + d]) return; V.i += d; showViewerImg(); }   // 到頭、到尾就停，不繞回去
function viewerAct(a) {
  if (a === 'in') viewerZoom(V.s * 1.25, null, null, true);
  else if (a === 'out') viewerZoom(V.s / 1.25, null, null, true);
  else if (a === 'fit') viewerFit();
  else if (a === 'one') { V.x = 0; V.y = 0; V.s = 1; viewerApply(true); }
  else if (a === 'rot') { V.rot = (V.rot + 90) % 360; viewerFit(); }
  else if (a === 'prev') viewerStep(-1);
  else if (a === 'next') viewerStep(1);
  else if (a === 'close') closeViewer();
  else if (a === 'folder') { const p = viewerPath(V.list[V.i]); if (p && D && D.showItem) D.showItem(p); }
}
$('#viewer').addEventListener('click', (e) => {
  const b = e.target.closest('[data-v]');
  if (b) { viewerAct(b.dataset.v); return; }
  if (V.moved) { V.moved = false; return; }
  if (e.target === vStage) closeViewer();   // 點圖片外的空白處關閉
});
vStage.addEventListener('wheel', (e) => {
  e.preventDefault();
  const k = Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : 0.0018));
  viewerZoom(V.s * k, e.clientX, e.clientY, false);
}, { passive: false });
vStage.addEventListener('dblclick', (e) => {
  if (Math.abs(V.s - V.fit) < 0.01 && V.fit < 1) viewerZoom(1, e.clientX, e.clientY, true);
  else if (Math.abs(V.s - V.fit) < 0.01) viewerZoom(V.s * 2, e.clientX, e.clientY, true);
  else viewerFit();
});
vStage.addEventListener('pointerdown', (e) => {
  if (e.button !== 0) return;
  const sx = e.clientX, sy = e.clientY, bx = V.x, by = V.y;
  V.moved = false; vStage.setPointerCapture(e.pointerId); vStage.classList.add('drag');
  const mv = (ev) => {
    if (!V.moved && Math.hypot(ev.clientX - sx, ev.clientY - sy) < 4) return;
    V.moved = true; V.x = bx + ev.clientX - sx; V.y = by + ev.clientY - sy; viewerApply(false);
  };
  const up = () => { vStage.classList.remove('drag'); vStage.removeEventListener('pointermove', mv); vStage.removeEventListener('pointerup', up); vStage.removeEventListener('pointercancel', up); };
  vStage.addEventListener('pointermove', mv); vStage.addEventListener('pointerup', up); vStage.addEventListener('pointercancel', up);
});
window.addEventListener('resize', () => { if ($('#viewer').classList.contains('on') && Math.abs(V.s - V.fit) < 0.01) viewerFit(false); });
document.addEventListener('keydown', (e) => {
  if (!$('#viewer').classList.contains('on')) return;
  const k = e.key;
  const map = { '+': 'in', '=': 'in', '-': 'out', '_': 'out', '0': 'fit', '1': 'one', r: 'rot', R: 'rot', ArrowLeft: 'prev', ArrowRight: 'next' };
  if (map[k]) { e.preventDefault(); e.stopPropagation(); viewerAct(map[k]); }
}, true);

function whoLine(meta) {
  const m = modelOf(meta && meta.model);
  return m ? m.label : (meta && meta.model) || 'WOOF';
}

function emptyState() {
  const m = selectedModel();
  const tips = ['整理這個資料夾裡最近修改的檔案', '幫我查今天的科技新聞重點', '看一下這張截圖哪裡有問題'];
  return '<div class="empty"><div class="big">WOOF</div>'
    + `<div class="sub">${m ? `目前使用 <b>${esc(m.label)}</b> · ${esc(m.vendor_label)}` : '先到設定加一個模型商'}</div>`
    + `<div class="sugs">${tips.map((t) => `<span data-suggest="${esc(t)}">${esc(t)}</span>`).join('')}</div></div>`;
}

// 上一回合沒做完：後端記的 interrupted（出錯、停止、步數上限），或最後一則是工具結果／使用者訊息卻沒有回覆（程式被關掉）
function resumeInfo() {
  // 回合、方案／目標、對抗審核子代理、待答提問都算「還在跑」：那時顯示「沒做完」會讓人以為卡死
  if (!S.sid || S.running.has(S.sid) || (cur() || {}).busy) return null;
  const es = ((cur() || {}).engine_state) || {};
  let r = null;
  if (es.interrupted) r = { reason: es.interrupted.reason || '中途停下', kind: es.interrupted.kind || '', key: 'i' + es.interrupted.at };
  else {
    const last = [...S.msgs].reverse().find((m) => typeof m.id === 'number');
    const lastCalls = last && last.role === 'assistant' ? last.content.filter((b) => b.type === 'tool_call') : [];
    if (last && last.role === 'tool') r = { reason: '工具做完後模型沒有接著回覆（程式關閉或連線中斷）', kind: 'lost', key: 'm' + last.id };
    else if (lastCalls.length && !(last.meta || {}).stopped) r = { reason: '工具執行到一半程式被關閉，沒有拿到結果', kind: 'lost', key: 'm' + last.id };
    else if (last && last.role === 'user' && Date.now() / 1000 - (last.created || 0) > 20) r = { reason: '送出後沒有收到回覆（程式關閉或連線中斷）', kind: 'lost', key: 'm' + last.id };
  }
  if (!r || S.resumeHide[S.sid] === r.key) return null;
  return r;
}
function continueRun() {
  if (!S.sid) { notify('warn', '先開一個對話'); return; }
  if (S.running.has(S.sid)) { notify('warn', '還在執行中'); return; }
  if (flowBusy(S.sid)) { notify('info', '方案還在跑，不用按繼續'); renderTaskBar(); return; }
  const r = resumeInfo();
  wsSend({ type: 'continue', session_id: S.sid, reason: r ? r.reason : '' });
}
function renderTaskBar() {
  const bar = $('#taskBar'); if (!bar) return;
  renderModePill();
  const rs = resumeInfo();
  const ICON = { pending: '○', doing: '◐', done: '●', skipped: '–', failed: '✕', cancelled: '⊘' };
  const todos = S.todos[S.sid] || [];
  // ask_user 的卡片不放這裡：它是「對話的一部分」，放在對話串尾端跟著捲（見 renderChat），
  // 放輸入區上方會固定佔版面，把對話區壓到看不見上下文。
  let h = '';
  if (todos.length) {
    const done = todos.filter((t) => t.status === 'done').length;
    const live = todos.filter((t) => t.status !== 'cancelled').length;
    // 收合狀態每個對話各自記住，進度更新重畫時照舊，不會自己彈開
    // 沒做完的項目右邊有「取消」；取消的可以「恢復」。只有使用者能取消，模型不能改回
    const act = (t, i) => ['pending', 'doing', 'failed'].includes(t.status)
      ? `<span class="todo-x" data-todo-x="${i}" title="取消這項：模型不再做${t.status === 'doing' ? '（正在做的會停手）' : ''}">取消</span>`
      : t.status === 'cancelled' ? `<span class="todo-x" data-todo-back="${i}" title="恢復這項">恢復</span>` : '';
    h += `<details class="todos"${todoFolded(S.sid) ? '' : ' open'}><summary>TODO ${done}/${live}${live < todos.length ? `（取消 ${todos.length - live}）` : ''}</summary>`
      + todos.map((t, i) => `<div class="todo ${esc(t.status)}"><span class="ti">${ICON[t.status] || '○'}</span><span class="tt">${esc(t.text)}</span>${act(t, i)}</div>`).join('')
      + '</details>';
  }
  if (rs) {
    h += `<div class="resumecard ${rs.kind === 'stopped' ? 'soft' : ''}"><div class="rc-tx"><b>${rs.kind === 'stopped' ? '已停止，還沒做完' : '上一回合沒做完'}</b>`
      + `<span title="${esc(rs.reason)}">${esc(rs.reason)}</span></div>`
      + `<button class="btn" data-resume-x>略過</button><button class="btn primary" data-resume>繼續</button></div>`;
  }
  if (bar._h === h) return;   // 內容沒變就不要重建：重建會讓使用者選好的字被清掉、也一直在閃
  bar._h = h; bar.innerHTML = h; bar.hidden = !h;
}
function todoOpenSet() { try { return new Set(JSON.parse(localStorage.getItem('woof.todoOpen') || '[]')); } catch { return new Set(); } }
// 預設收合：TODO 一大串會把輸入區整個往下推，看不到對話。使用者自己點開才展開，狀態照對話記住
function todoFolded(sid) { return !todoOpenSet().has(sid); }
$('#taskBar').addEventListener('toggle', (e) => {
  if (!e.target.matches('details.todos') || !S.sid) return;
  const s = todoOpenSet();
  if (e.target.open) s.add(S.sid); else s.delete(S.sid);
  localStorage.setItem('woof.todoOpen', JSON.stringify([...s].slice(-200)));
}, true);
$('#taskBar').addEventListener('click', async (e) => {
  const tx = e.target.closest('[data-todo-x],[data-todo-back]');
  if (tx && S.sid) {
    e.preventDefault();
    const sid = S.sid, cancel = tx.hasAttribute('data-todo-x');
    const i = Number(cancel ? tx.dataset.todoX : tx.dataset.todoBack), t = (S.todos[sid] || [])[i];
    if (!t) return;
    try {
      const r = await api('POST', `/api/sessions/${sid}/todos/cancel`, { index: i, text: t.text, cancel });
      S.todos[sid] = r.items || []; if (sid === S.sid) renderTaskBar();
    } catch (err) { notify('error', cancel ? '取消失敗' : '恢復失敗', err.message); }
    return;
  }
  if (e.target.closest('[data-resume]')) continueRun();
  else if (e.target.closest('[data-resume-x]')) { const r = resumeInfo(); if (r) S.resumeHide[S.sid] = r.key; renderTaskBar(); }
});
const ASK_SKIP = '（略過這題，你自己判斷決定）';
const NO_REPLY_TAG = '（使用者沒有回應';   // 後端 no_reply_text 的開頭：提問逾時自動略過
// 問題卡片的倒數：時間到後端會自動略過；點了卡片的輸入框就停止倒數
// 生成速度：每一步的 out_tok／gen_s（woof/agent/loop.py _speed）。一次整段吐出來的（gen_s 太短）不算速度
function stepRate(s) { return s.gen_s >= 0.3 ? s.out_tok / s.gen_s : null; }
const kTok = (n) => (n >= 1000 ? `${(n / 1000).toFixed(n >= 100000 ? 0 : 1)}k` : String(Math.round(n)));
const secTxt = (s) => (s < 10 ? s.toFixed(1) : String(Math.round(s))) + 's';
function spdText(steps) {
  steps = steps || []; if (!steps.length) return '';
  const ok = steps.filter((s) => stepRate(s) != null);
  const tok = ok.reduce((a, s) => a + s.out_tok, 0), sec = ok.reduce((a, s) => a + s.gen_s, 0);
  // 填充：送出到第一個字（模型讀完上下文、開始吐字前）。寫上下文多少 token（最後一步）＋每步等待加總的秒數；
  // 舊訊息沒記上下文 token，只寫秒數
  const fill = steps.reduce((a, s) => a + (s.ttft_s || 0), 0);
  const lastIn = steps[steps.length - 1].in_tok;
  const fillTxt = `填充 ${lastIn ? kTok(lastIn) + ' tok，' : ''}${secTxt(fill)}`;
  const rt = steps.reduce((a, s) => a + (s.retries || []).length, 0);
  return [ok.length ? `生成 ${Math.round(tok / sec)} tok/s` : '', fillTxt, rt ? `重試 ${rt} 次` : ''].filter(Boolean).join(' · ');
}
function spdTitle(steps) {
  if (!(steps || []).length) return '';
  const rows = steps.map((s, i) => `第 ${i + 1} 步：生成 ${stepRate(s) != null ? Math.round(stepRate(s)) + ' tok/s' : '一次回完'}，${s.tok_est ? '約 ' : ''}${s.out_tok} tokens，${s.gen_s} 秒；`
    + (s.in_tok ? `填充上下文 ${s.in_tok} tokens${s.cache_tok != null ? `（快取 ${s.cache_tok}）` : ''}，` : '填充 ')
    + (s.cache_reuse?.previous ? `舊輸入約重用 ${cachePct(s.cache_reuse.reused, s.cache_reuse.previous)}，新增約 ${s.cache_reuse.added}，舊輸入約 ${s.cache_reuse.missed} 未重用；` : '')
    + `等第一個字 ${s.ttft_s} 秒`
    + ((s.retries || []).length ? `；先重試 ${s.retries.length} 次（${s.retries.map((r) => r.reason).join('；')}）` : ''));
  const head = '生成＝吐字速度（只算生成時間）；填充＝上下文多少 token、送出到第一個字花了幾秒（含網路與排隊）'
    + (steps.length > 1 ? '。多步時生成速度是整則平均，填充的 token 數是最後一步的上下文、秒數是每步加總' : '');
  return ` title="${esc(head + '\n' + rows.join('\n'))}"`;
}
function askSpan(sec) { const s = Math.max(0, Math.round(sec)); return s >= 60 ? `${Math.floor(s / 60)} 分${s % 60 ? ` ${s % 60} 秒` : '鐘'}` : `${s} 秒`; }
function askLeft(a) {
  const s = Math.max(0, Math.ceil(a.deadline - Date.now() / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')} 內沒回就自動略過，讓模型自己判斷（點下面的輸入框就停止倒數）`;
}
setInterval(() => {
  for (const el of document.querySelectorAll('[data-askcd]')) {
    const a = S.asks[el.dataset.askcd]; if (!a || !a.deadline) continue;
    el.textContent = askLeft(a);
    el.classList.toggle('soon', a.deadline - Date.now() / 1000 < 30);
  }
}, 1000);
const ASK_TOUCHED = {};
function askTouch(id) {
  id = String(id).split('|')[0];   // 多題卡片的輸入框是「卡片 id|題號」
  const a = S.asks[id]; if (!a || !a.deadline || Date.now() - (ASK_TOUCHED[id] || 0) < 5000) return;
  ASK_TOUCHED[id] = Date.now();
  a.deadline = Date.now() / 1000 + (a.timeout || 0);   // 先在畫面上重設，後端回來再對齊
  api('POST', `/api/asks/${id}/touch`).then((r) => { if (r && r.deadline && S.asks[id]) S.asks[id].deadline = r.deadline; }).catch(() => {});
}
// 點了輸入框＝要自己回答：這一題不再倒數（後端也不會自動略過），慢慢想、慢慢打
function askHold(id) {
  id = String(id).split('|')[0];
  const a = S.asks[id]; if (!a || !a.deadline) return;
  a.deadline = 0; a.held = true;
  const el = document.querySelector(`[data-askcd="${CSS.escape(id)}"]`);
  if (el) { el.textContent = '已停止倒數，慢慢想，回答或按略過才會繼續'; el.classList.remove('soon'); }
  api('POST', `/api/asks/${id}/hold`).catch(() => {});
}
// 已結束的提問：留在對話紀錄裡（方案流程的提問存在 engine_state.asks；ask_user 從工具結果還原）
function askDoneText(d) {
  const ans = String(d.answer || '');
  if (d.timedOut || d.timed_out) return `你 ${esc(askSpan(d.waited || 0))}沒回應，已自動略過，讓模型自己判斷繼續`;
  if (/直接回話，跳過這個問題/.test(ans)) return '你直接回話，跳過這題';
  if (d.skipped) return '已略過';
  return ans ? '已回答：' + esc(ans) : '已停止';
}
function askDoneCard(d, tag) {
  const el = document.createElement('div');
  el.className = 'askcard askdone kept';
  const q = String(d.question || '');
  const long = q.length > 240 || q.split(NL).length > 6;
  const tk = 'ask-' + (d.id || '');
  el.innerHTML = `<div class="ktag">${ico('help')}${esc(tag)}</div>`
    + (long ? `<details class="qd" data-tk="${esc(tk)}"${THINK_OPEN.has(tk) ? ' open' : ''}><summary class="q">${esc(q.split(NL)[0].slice(0, 90))}</summary><div class="q qfull">${esc(q)}</div></details>`
      : `<div class="q">${esc(q)}</div>`)
    + `<div class="a">${askDoneText(d)}</div>`;
  return el;
}
// ---- 多題提問卡片（ask_user 的 questions）：一張卡片列出每一題，選完或打完一次送出
// 單選點一下選中、再點取消；複選可以點多個；每題都能自己打字（單選時打的字優先，複選時一起送）
function askIsMulti(a) { return !!(a && Array.isArray(a.questions) && (a.questions.length > 1 || (a.questions[0] && a.questions[0].multi))); }
function askArgsMulti(args) {
  const qs = (args || {}).questions;
  return Array.isArray(qs) && (qs.length > 1 || !!(qs[0] && qs[0].multi_select && (qs[0].options || qs[0].choices || []).length));
}
function askMultiHtml(a) {
  const sel = S.askSel[a.id] || (S.askSel[a.id] = {});
  const qs = a.questions.map((q, i) => {
    const cur = sel[q.qid];
    const on = (o) => (q.multi ? (Array.isArray(cur) && cur.includes(o)) : cur === o);
    const opts = (q.options || []).map((o, j) => `<button class="btn${on(o) ? ' on' : ''}" data-askpick="${esc(a.id)}" data-qid="${esc(q.qid)}" data-val="${esc(o)}">`
      + (q.multi ? `<span class="mck">${on(o) ? ico('check') : ''}</span>` : '')
      + `<span class="ol">${esc(o)}</span>${j === 0 && q.options.length > 1 ? '<span class="rec">推薦</span>' : ''}</button>`).join('');
    return `<div class="askq" data-askq="${esc(q.qid)}"><div class="q"><span class="qn">${i + 1}</span><span class="qt">${esc(q.question)}</span>`
      + (q.multi ? '<span class="qm">可複選</span>' : '') + `</div>`
      + (opts ? `<div class="opts">${opts}</div>` : '')
      + `<input class="askq-in" data-askin="${esc(a.id)}|${esc(q.qid)}" placeholder="${q.options && q.options.length ? (q.multi ? '另外補充…' : '或自己輸入…') : '輸入回答…'}"></div>`;
  }).join('');
  return `<div class="askcard askmulti"><div class="ask-head">${ico('help')}${a.questions.length > 1 ? `${a.questions.length} 個問題，答完一次送出；不想答的題目留空就好` : '可以選多個，選完送出'}</div>${qs}`
    + `<div class="ansrow askm-foot"><span class="askm-n" data-askn="${esc(a.id)}"></span>`
    + `<button class="btn primary" data-askmsend="${esc(a.id)}">送出</button>`
    + `<button class="btn ghost ask-skip" data-askskip="${esc(a.id)}" title="都不回答，讓模型自己判斷">全部略過</button></div>`
    + (a.deadline ? `<div class="ask-cd" data-askcd="${esc(a.id)}">${esc(askLeft(a))}</div>`
      : a.held ? `<div class="ask-cd" data-askcd="${esc(a.id)}">已停止倒數，慢慢想，回答或按略過才會繼續</div>` : '') + `</div>`;
}
function askMultiAnswers(id) {
  const a = S.asks[id]; if (!a) return {};
  const sel = S.askSel[id] || {}, out = {};
  for (const q of a.questions) {
    const el = document.querySelector(`[data-askin="${CSS.escape(id + '|' + q.qid)}"]`);
    const typed = el ? el.value.trim() : (S.askDraft[id + '|' + q.qid] || '').trim();
    const pick = sel[q.qid];
    if (q.multi) { const v = [...(Array.isArray(pick) ? pick : []), ...(typed ? [typed] : [])]; out[q.qid] = v.length ? v : null; }
    else out[q.qid] = typed || pick || null;
  }
  return out;
}
function askMultiCount(id) {
  const a = S.asks[id], el = document.querySelector(`[data-askn="${CSS.escape(id)}"]`); if (!a || !el) return;
  const ans = askMultiAnswers(id), n = a.questions.filter((q) => ans[q.qid]).length;
  el.textContent = `已答 ${n}／${a.questions.length}`;
  el.classList.toggle('full', n === a.questions.length);
}
function askMultiPick(btn) {
  const id = btn.dataset.askpick, qid = btn.dataset.qid, v = btn.dataset.val, a = S.asks[id]; if (!a) return;
  const q = a.questions.find((x) => x.qid === qid); if (!q) return;
  const sel = S.askSel[id] || (S.askSel[id] = {});
  if (q.multi) {
    const cur = Array.isArray(sel[qid]) ? sel[qid] : [];
    sel[qid] = cur.includes(v) ? cur.filter((x) => x !== v) : [...cur, v];
  } else {
    sel[qid] = sel[qid] === v ? null : v;
    const inp = document.querySelector(`[data-askin="${CSS.escape(id + '|' + qid)}"]`);
    if (inp && sel[qid]) { inp.value = ''; delete S.askDraft[id + '|' + qid]; }   // 單選點了選項就以選項為準
  }
  for (const b of btn.parentElement.querySelectorAll('[data-askpick]')) {
    const on = q.multi ? sel[qid].includes(b.dataset.val) : sel[qid] === b.dataset.val;
    b.classList.toggle('on', on);
    const ck = b.querySelector('.mck'); if (ck) ck.innerHTML = on ? ico('check') : '';
  }
  askTouch(id);
  askMultiCount(id);
}
function askMultiSend(id) { answerAsk(id, askMultiAnswers(id)); }
// 對話紀錄裡的多題提問：題目從工具參數來，回答從工具結果（【n】題目 → 回答）解析
function askDoneMulti(args, out) {
  const qs = ((args || {}).questions || []).map((q) => String((q && q.question) || q || ''));
  const ans = {};
  for (const m of out.matchAll(/【(\d+)】[\s\S]*?\n→ (.*)/g)) ans[Number(m[1]) - 1] = m[2];
  const el = document.createElement('div');
  el.className = 'askcard askdone kept askmulti-done';
  let body;
  if (out.startsWith(NO_REPLY_TAG)) {
    const w = out.match(/等了 (?:(\d+) 分(?: (\d+) 秒)?(?:鐘)?|(\d+) 秒)都沒回/);
    const sec = w ? (Number(w[1] || 0) * 60 + Number(w[2] || 0) + Number(w[3] || 0)) : 0;
    body = qs.map((q, i) => `<div class="askd"><div class="q">${i + 1}. ${esc(q)}</div></div>`).join('')
      + `<div class="a">你 ${esc(askSpan(sec))}沒回應，已自動略過，讓模型自己判斷繼續</div>`;
  } else if (/^使用者沒有填提問卡片，直接回話：/.test(out)) {
    body = qs.map((q, i) => `<div class="askd"><div class="q">${i + 1}. ${esc(q)}</div></div>`).join('')
      + `<div class="a">你直接回話：${esc(out.split(NL)[0].replace(/^使用者沒有填提問卡片，直接回話：/, ''))}</div>`;
  } else {
    body = qs.map((q, i) => {
      const v = ans[i] || '';
      const skip = !v || /^（略過/.test(v);
      return `<div class="askd"><div class="q">${i + 1}. ${esc(q)}</div><div class="a">${skip ? '已略過' : '已回答：' + esc(v)}</div></div>`;
    }).join('');
  }
  el.innerHTML = `<div class="ktag">${ico('help')}問你 ${qs.length} 題</div>${body}`;
  return el;
}
async function answerAsk(id, text) {
  const body = text && typeof text === 'object' ? { answers: text } : { answer: text };   // 多題卡片送 {qid: 回答}
  try { await api('POST', `/api/asks/${id}`, body); } catch (e) { notify('error', '回答送出失敗', e.message); return; }
  // 先標記已送出、讓卡片收起來，但不要刪掉那個 ask：後端回的 ask_done 要靠它才知道題目是什麼
  const a = S.asks[id];
  if (a) a._sent = text;
  renderChat(); renderTaskBar();
}
function goalPrompt() {
  if (!S.sid) { notify('warn', '先開一個對話'); return; }
  promptBox('設定目標', '要達成什麼？', '', { desc: '會先拆成 1～5 步，照做完之後由審核模型驗一次。輸入 stop 可以停止目前的目標。' }).then(async (raw) => {
    const obj = (raw || '').trim(); if (!obj) return;
    if (obj.toLowerCase() === 'stop') {
      const r = await api('POST', `/api/sessions/${S.sid}/goal/stop`);
      notify(r.ok ? 'ok' : 'info', r.ok ? '已停止目標' : '目前沒有執行中的目標'); return;
    }
    try { await api('POST', `/api/sessions/${S.sid}/goal`, { objective: obj }); notify('ok', '目標開始執行', '步驟會出現在聊天區上方的 TODO。'); }
    catch (e) { notify('error', '無法開始目標', e.message); }
  });
}
const INTERNAL_LABEL = {
  goal_step: '目標・執行步驟', review_feedback: '審核回饋', review_request: '審核請求', expand_request: '思維拓展',
  plan_request: '方案請求', plan_feedback: '方案回饋', subagent_task: '子代理任務',
  steps_low: '步數快用完', nudge: '空回覆補問', truncated: '截斷接續', stall: '停下補推', draft: '寫到一半的內容', cut_think: '想到一半的思考', todo_left: '待辦未完成',
  resume: '中斷後接續', bg_done: '背景指令結束',
};
const GATE_LABEL = { off: '一般', human: '方案・人工核准', model: '方案・對抗審核', expand: '方案・思維拓展' };
const GATE_HINT = {
  off: '照常對話，工具直接執行。',
  human: '先給你一份短方案（1～5 步），你按「照做」才動手；做完由審核模型（子代理）驗一次，它的意見會貼在對話裡。',
  model: '先提短方案，審核模型（子代理）判斷照這份方案做出來的成品夠不夠好（不只是有沒有做），不行就打回重提；做完再由它實際檢查成品，功能、外觀、細節不合格就照它的意見改。打回和補做都有次數上限（設定 → 方案模式）。',
  expand: '先由拓展模型（子代理）拓展思路：做完整、做得好還可能包括哪些（A→A/B/C/D），功能、外觀、細節有哪些方向，該先查什麼。這些只當參考：照做時第一步先上網查證，有更好的做法就用更好的；做完由審核模型驗收。',
};
function gateNow() { return S.sid ? (S.gate[S.sid] || 'off') : (localStorage.getItem('woof.gate') || 'off'); }
function renderModePill() {
  const g = gateNow(), pill = $('#modePill');
  if (!pill) return;
  $('#modePillTxt').textContent = { off: '一般', human: '方案・人工', model: '方案・對抗', expand: '方案・拓展' }[g] || '一般';
  pill.classList.toggle('hot', g !== 'off');
  pill.title = '對話模式：' + (GATE_LABEL[g] || '一般');
}
async function setGate(mode) {
  if (!S.sid) {
    localStorage.setItem('woof.gate', mode); renderModePill();
    notify('ok', '對話模式：' + GATE_LABEL[mode], mode === 'off' ? '' : '送出第一則訊息時，新對話會套用這個模式。');
    return;
  }
  try {
    await api('POST', `/api/sessions/${S.sid}/gate`, { mode });
    S.gate[S.sid] = mode; renderTaskBar(); renderModePill();
    notify('ok', '對話模式：' + GATE_LABEL[mode], mode === 'off' ? '' : GATE_HINT[mode]);
  } catch (e) { notify('error', '切換失敗', e.message); }
}
const MODE_ITEMS = [
  { v: 'off', label: GATE_LABEL.off, sub: GATE_HINT.off },
  { v: 'human', label: GATE_LABEL.human, sub: GATE_HINT.human },
  { v: 'model', label: GATE_LABEL.model, sub: GATE_HINT.model },
  { v: 'expand', label: GATE_LABEL.expand, sub: GATE_HINT.expand },
];
$('#modePill').onclick = () => openSpick($('#modePill'), MODE_ITEMS, gateNow(), (v) => setGate(v));
async function togglePlan() {
  if (!await ensureSession()) return;
  const on = !S.planOn[S.sid];
  await api('POST', `/api/sessions/${S.sid}/plan`, { on });
  S.planOn[S.sid] = on;
  notify('ok', on ? '預案模式已開' : '預案模式已關', on ? '模型只會出預案，不改檔、不跑指令。要照預案執行時，再按一次 /plan 關掉。' : '');
}
async function reviewNow(scope = 'last') {
  if (!S.sid) { notify('warn', '先開一個對話'); return; }
  const n = notify('info', scope === 'changes' ? '審核本對話改過的檔案…' : '子代理審核中…', '', 0);
  try { const r = await api('POST', `/api/sessions/${S.sid}/review`, { scope }); n.remove(); notify(r.ok ? 'ok' : 'warn', r.ok ? '審核通過' : '審核未通過', r.reason || ''); }
  catch (e) { n.remove(); notify('error', '審核失敗', e.message); }
}
const CHAT_WIN = 160;
// 這次從第幾則開始畫：預設最近 CHAT_WIN 則，往前對齊到使用者訊息（不要從一組回覆的中間切）
function chatFrom() {
  const n = S.msgs.length, show = S.chatShow[S.sid] || CHAT_WIN;
  if (n <= show) return 0;
  let i = n - show;
  while (i > 0 && S.msgs[i].role !== 'user') i--;
  return i;
}
function chatMore() {
  if (chatFrom() <= 0 || S.chatMoreBusy) return;
  S.chatMoreBusy = true;
  S.follow = false;   // 重畫時用錨點留在原位
  S.chatShow[S.sid] = (S.chatShow[S.sid] || CHAT_WIN) + CHAT_WIN;
  renderChat();
  setTimeout(() => { S.chatMoreBusy = false; }, 150);
}
// 對話在跑時每一步都會整段重畫：拖曳選字的途中先不畫（放開再補），選好的字記下位置、重畫完選回去
let CHAT_DRAG = false, CHAT_LATE = null;
document.addEventListener('mousedown', (e) => { if (e.button === 0 && e.target.closest && e.target.closest('#chat')) CHAT_DRAG = true; }, true);
function chatDragEnd() {
  if (!CHAT_DRAG) return;
  CHAT_DRAG = false;
  if (!CHAT_LATE) return;
  const b = CHAT_LATE.bottom; CHAT_LATE = null;
  setTimeout(() => renderChat(b), 0);   // 等這次點擊送完再畫，不然按到的按鈕已經被換掉
}
window.addEventListener('mouseup', chatDragEnd, true);
window.addEventListener('blur', chatDragEnd);
document.addEventListener('mousemove', (e) => { if (CHAT_DRAG && !(e.buttons & 1)) chatDragEnd(); }, true);
const SEL_OWN = '[data-tk], [data-sk], .tool[data-id], [data-mid]';
function selKey(el) {
  return el.dataset.tk ? `[data-tk="${CSS.escape(el.dataset.tk)}"]` : el.dataset.sk ? `[data-sk="${CSS.escape(el.dataset.sk)}"]`
    : el.matches('.tool[data-id]') ? `.tool[data-id="${CSS.escape(el.dataset.id)}"]` : `[data-mid="${CSS.escape(el.dataset.mid)}"]`;
}
function saveChatSel(chat) {
  const s = window.getSelection();
  if (!s || !s.rangeCount || s.isCollapsed) return null;
  const pt = (node, off) => {
    const el = node && (node.nodeType === 1 ? node : node.parentElement);
    const own = el && chat.contains(el) && el.closest(SEL_OWN);
    if (!own) return null;
    // 思考框從「思考中…」變成「思考過程」時標題字數不同：位置從內文算起
    const tx = el.closest('.tx'), base = tx && own.contains(tx) ? tx : own;
    const r = document.createRange(); r.selectNodeContents(base); r.setEnd(node, off);
    return { sel: selKey(own), tx: base !== own, off: r.toString().length };
  };
  const a = pt(s.anchorNode, s.anchorOffset), f = pt(s.focusNode, s.focusOffset);
  return a && f ? { a, f } : null;
}
function restoreChatSel(chat, x, carry) {
  if (!x) return;
  const pt = (p) => {
    let own = chat.querySelector(p.sel);
    if (!own && p.sel === '[data-sk="live-think"]' && carry != null) own = chat.querySelector(`details.think[data-tk^="m${carry}:"]`);
    if (!own) return null;
    const base = p.tx ? $('.tx', own) : own;
    if (!base) return null;
    if (p.tx && !base.firstChild && own._th != null) { own.open = true; base.textContent = own._th; }
    const w = document.createTreeWalker(base, NodeFilter.SHOW_TEXT);
    let left = p.off, n, last = null;
    while ((n = w.nextNode())) { if (left <= n.length) return [n, left]; left -= n.length; last = n; }
    return last ? [last, last.length] : null;
  };
  const a = pt(x.a), f = pt(x.f);
  if (a && f) try { window.getSelection().setBaseAndExtent(a[0], a[1], f[0], f[1]); } catch { /* 選回不去就算了 */ }
}
function renderChat(scrollBottom) {
  if ($('#chatView').style.display === 'none') return;
  if (CHAT_DRAG) { CHAT_LATE = { bottom: !!(scrollBottom || (CHAT_LATE && CHAT_LATE.bottom)) }; return; }
  renderTaskBar();
  const chat = $('#chat');
  if (S.sid && !tab().loaded && !S.msgs.length) {
    const error = tab().loadError;
    chat.innerHTML = error ? `<div class="blank">對話載入失敗：${esc(error)}<br>點一下側邊欄的對話重試。</div>`
      : '<div class="blank" role="status">正在載入對話…</div>';
    return;
  }
  if (scrollBottom) S.follow = true;
  // ask 卡片在對話串裡，重畫時把還沒送出的答案跟焦點留著，不要打一半被清掉
  const askFocus = document.activeElement && document.activeElement.closest && document.activeElement.closest('[data-askin]');
  const askFocusId = askFocus ? askFocus.dataset.askin : null;
  const askCaret = askFocus ? askFocus.selectionStart : null;
  for (const el of chat.querySelectorAll('[data-askin]')) if (el.value) S.askDraft[el.dataset.askin] = el.value;
  const keep = chat.scrollTop;
  const anchor = S.follow === false ? chatAnchor(chat) : null;
  const inner = innerScrolls(chat);
  const selAt = saveChatSel(chat), selCarry = S.selCarry;
  S.selCarry = null;
  chat.innerHTML = '';
  const results = {};
  for (const m of S.msgs) if (m.role === 'tool') for (const b of m.content) if (b.type === 'tool_result') results[b.id] = b;
  const running = S.running.has(S.sid);
  const asksHere = Object.values(S.asks).filter((a) => a.session_id === S.sid);
  const doneHere = (S.askDone[S.sid] || []).filter((x) => Date.now() - (x.at || 0) < ASKDONE_TTL);
  if (!S.msgs.length && !running && !(S.errors[S.sid] || []).length && !asksHere.length && !doneHere.length) {
    chat.innerHTML = emptyState();
    renderTerm();
    return;
  }
  const curS = cur();
  if (curS && curS.parent) {
    const par = S.sessions.find((x) => x.id === curS.parent);
    chat.insertAdjacentHTML('beforeend', `<div class="subbar"><div>${ico('agent')}<span>這是子代理的對話${par ? `，由「${esc(par.title)}」派出` : ''}。子代理做完會把最後一則回覆交回主對話。</span>${par ? '<a data-backparent>回到主對話</a>' : ''}</div></div>`);
  }
  let group = null, lastUser = null;
  // 長對話只畫最近一段：每次有動靜（工具開始／結束、新訊息）整串會重畫，幾百則加上百張圖時往上捲會卡。
  // 從使用者訊息切開，捲到頂再往前多畫一段
  const from = chatFrom();
  if (from > 0) chat.insertAdjacentHTML('beforeend', `<div class="chatmore" data-chatmore>往上捲載入更早的訊息（還有 ${from} 則沒顯示）</div>`);
  // 剛從「思考中」變成正式訊息的那一則：沿用使用者原本的展開狀態，不要一 commit 就收起來
  const carry = S.thinkCarry; S.thinkCarry = null;
  const groups = [];
  // 方案流程問過的問題：放在當時最後一則訊息後面
  const kept = ((curS && curS.engine_state) || {}).asks || [];
  const keptAt = {}, keptShown = new Set();
  for (const d of kept) (keptAt[d.after || 0] = keptAt[d.after || 0] || []).push(d);
  const putKept = (list) => {
    for (const d of list || []) {
      if (keptShown.has(d.id)) continue;
      keptShown.add(d.id); group = null;
      const div = document.createElement('div'); div.className = 'msg bot askmsg';
      div.appendChild(askDoneCard(d, '方案流程問你'));
      chat.appendChild(div);
    }
  };
  let lastShown = 0;
  // 壓縮分隔線：畫在「被摘要的最後一則」之後；點開看摘要內容（原始訊息照樣顯示，只是送模型時改用摘要）
  const sum = ((curS && curS.engine_state) || {}).summary;
  const sumThrough = sum && sum.text ? Number(sum.through) || 0 : 0;
  let sumDone = !sumThrough;
  const putSummary = () => {
    sumDone = true; group = null;
    const det = document.createElement('details'); det.className = 'cmpmark';
    det.dataset.tk = 'cmp-' + (S.sid || '');
    const n = ((curS.engine_state || {}).compress_count) || 1;
    det.open = THINK_OPEN.has(det.dataset.tk);
    det.innerHTML = `<summary><span class="cm-line"></span><span class="cm-lab">已壓縮上面的對話${n > 1 ? `（第 ${n} 次）` : ''} · 摘要 ${sum.text.length} 字 · ${fmtTime(Number(sum.at) || 0)}</span><span class="cm-line"></span></summary>`
      + `<div class="cm-body"><div class="cm-note">模型之後看到的是這段摘要＋分隔線以下的訊息；上面的原文仍保留在這裡和資料庫。</div></div>`;
    $('.cm-body', det).appendChild(md(sum.text));
    chat.appendChild(det);
  };
  const newGroup = (meta) => {
    group = document.createElement('div'); group.className = 'msg bot';
    group.innerHTML = `<div class="who">${esc(whoLine(meta))}</div>`;
    group._info = { userId: lastUser, lastId: null, texts: [], created: null, model: meta && meta.model };
    groups.push(group);
    chat.appendChild(group);
  };
  for (const m of (from ? S.msgs.slice(from) : S.msgs)) {
    if (!sumDone && typeof m.id === 'number' && m.id > sumThrough) putSummary();
    if (m.role === 'tool' && group && typeof m.id === 'number') group._info.lastId = m.id;
    if (m.role === 'user' && m.meta && m.meta.internal) {
      group = null;
      const det = document.createElement('details'); det.className = 'internal msg';
      det.dataset.mid = m.id;
      // 手動打開的內部指令不要在重畫時被收起來（跟思考框同一套 open 記錄）
      const itk = 'internal-' + m.id;
      det.dataset.tk = itk;
      det.open = THINK_OPEN.has(itk);
      const text = m.content.filter((b) => b.type === 'text').map((b) => b.text).join(NL);
      const first = (text.split(NL).find((l) => l.trim()) || '').replace(/^【[^】]*】/, '').slice(0, 60);
      det.innerHTML = `<summary><span class="itag">內部指令</span><span class="ilabel">${esc(INTERNAL_LABEL[m.meta.internal] || m.meta.internal)}</span>`
        + ` <span class="ifirst">${esc(first)}</span></summary><pre class="ibody">${esc(text)}</pre>`;
      chat.appendChild(det);
    } else if (m.role === 'user') {
      group = null;
      if (!m.pending && typeof m.id === 'number') lastUser = m.id;
      const div = document.createElement('div'); div.className = 'msg user' + (m.pending ? ' pending' : '');
      div.dataset.mid = m.id;
      const imgs = m.content.filter((b) => b.type === 'image');
      if (imgs.length) div.innerHTML = `<div class="thumbs">${imgs.map((b) => `<img data-img="${esc(b.path)}" src="${fileUrl(b.path)}">`).join('')}</div>`;
      const atts = m.content.filter((b) => b.type === 'file');
      if (atts.length) {
        const box = document.createElement('div'); box.className = 'thumbs files';
        box.innerHTML = atts.map((b) => `<span class="fchip" title="${esc(b.path)}" data-path="${esc(b.path)}">${ico('folder')}${esc(b.name)} <small>${fmtBytes(b.bytes || 0)}</small></span>`).join('');
        div.appendChild(box);
      }
      const text = m.content.filter((b) => b.type === 'text').map((b) => b.text).join(NL);
      if (text) { const bb = document.createElement('div'); bb.className = 'bubble'; bb.textContent = text; div.appendChild(bb); }
      const unote = userNote(m.meta && m.meta.note);
      if (unote) div.insertAdjacentHTML('beforeend', `<div class="unote" title="${esc(unote)}">已附上設定變更${esc((unote.match(/#\d+/) || [''])[0])}給模型：${esc(unote.replace(/^[^\n]*\n/, '').replace(/(^|\n)-\s*/g, ' ').trim().slice(0, 90))}</div>`);
      if (!m.pending && typeof m.id === 'number') {
        div.insertAdjacentHTML('beforeend', `<div class="acts"><span class="meta">${fmtTime(m.created)}</span>`
          + `<span class="ib" data-act="copy" title="複製">${ico('copy')}</span><span class="ib" data-act="edit" title="編輯後重送">${ico('edit')}</span><span class="ib" data-act="rewind" title="回溯到送出前（刪掉這則和後面所有訊息）">${ico('refresh')}</span></div>`);
      }
      chat.appendChild(div);
    } else if (m.role === 'assistant') {
      if (!group) newGroup(m.meta);
      const gi = group._info;
      if (typeof m.id === 'number') gi.lastId = m.id;
      gi.created = m.created || gi.created;
      if (m.meta && m.meta.model) gi.model = m.meta.model;
      if (m.meta && m.meta.out_tok && m.meta.gen_s != null) (gi.steps = gi.steps || []).push(m.meta);
      for (const b of m.content) if (b.type === 'text' && b.text) gi.texts.push(b.text);
      // 整則（思考、回覆、工具呼叫和結果）照畫面順序留一份文字：只有思考和工具的訊息也複製得到東西
      gi.parts = gi.parts || [];
      for (const b of m.content) {
        if (b.type === 'thinking' && b.text) gi.parts.push(`【思考過程】${NL}${b.text}`);
        else if (b.type === 'text' && b.text) gi.parts.push(b.text);
        else if (b.type === 'tool_call') {
          const a = b.args || {}, r = results[b.id];
          const arg = typeof a.command === 'string' ? a.command : JSON.stringify(a, null, 2);
          gi.parts.push(`【${b.name}】${NL}${arg}` + (r ? `${NL}→ ${String(r.output ?? '')}` : ''));
        }
      }
      if (m.meta && m.meta.hidden_reasoning) group.insertAdjacentHTML('beforeend', `<div class="think hidden" title="服務商有算思考 token，但沒有把思考內容傳回來，所以看不到過程">思考了 ${m.meta.hidden_reasoning.toLocaleString()} tokens <small>服務商沒回傳內容</small></div>`);
      for (let bi = 0; bi < m.content.length; bi++) {
        const b = m.content[bi];
        if (b.type === 'thinking' && b.text) {
          const tk = 'm' + m.id + ':' + bi;
          const d = document.createElement('details'); d.className = 'think';
          d.dataset.tk = tk;
          // 使用者自己點開過的思考框，重畫後要維持展開（不然模型下一步就自己收起來）；
          // 剛從「思考中」commit 過來的那一個也要記進展開名單，否則下一次重畫又縮回去
          if (m.id === carry && bi === 0) THINK_OPEN.add(tk);
          d.open = THINK_OPEN.has(tk);
          d.innerHTML = `<summary>思考過程 <small>${b.text.length} 字</small></summary><div class="tx"></div>`;
          // 收起來的思考框不建文字節點：一則一萬多字的思考 × 十幾個，光塞 DOM 就會讓整段對話卡住
          d._th = b.text;
          if (d.open) $('.tx', d).textContent = b.text;
          group.appendChild(d);
        } else if (b.type === 'text' && b.text) { const x = md(b.text); x.dataset.sk = 'm' + m.id + ':' + bi; group.appendChild(x); }
        else if (b.type === 'tool_call') group.appendChild(toolCard(b, results[b.id]));
        else if (b.type === 'image') { const p = document.createElement('div'); p.className = 'thumbs'; p.style.justifyContent = 'flex-start'; p.innerHTML = `<img data-img="${esc(b.path)}" src="${fileUrl(b.path)}">`; group.appendChild(p); }
      }
      if (m.meta && m.meta.stopped) group.insertAdjacentHTML('beforeend', '<div class="stopped">已停止</div>');
    }
    if (typeof m.id === 'number') { lastShown = m.id; putKept(keptAt[m.id]); }
  }
  if (!sumDone) putSummary();
  // 還沒有下一則訊息（剛答完）或當時那一則已經不在了：接在最後面
  putKept(kept.filter((d) => (d.after || 0) >= lastShown));
  if (running || (S.errors[S.sid] || []).length) {
    if (!group) newGroup({ model: (cur() || {}).model });
    if (running) {
      const lv = document.createElement('div'); lv.id = 'live'; group.appendChild(lv);
      fillLive(lv);
    }
    for (const e of S.errors[S.sid] || []) {
      const d = document.createElement('div');
      if (e && e.stopped) { d.className = 'stopped'; d.textContent = '已停止'; } else {
        // 紅框要能自己關掉：不然出一次錯就留在對話裡，還擋住下面的內容
        d.className = 'errbox closable';
        d.innerHTML = `<span class="ebtx"></span><span class="ebx" title="關掉這個提示">✕</span>`;
        $('.ebtx', d).textContent = e;
        $('.ebx', d).addEventListener('click', (ev) => {
          ev.stopPropagation();
          S.errors[S.sid] = (S.errors[S.sid] || []).filter((x) => x !== e);
          renderChat();
        });
      }
      group.appendChild(d);
    }
    // 子代理的工具確認：卡片不在這個對話裡，單獨列出
    for (const a of Object.values(S.approvals)) {
      if (a.session_id !== S.sid || chat.querySelector(`.tool[data-id="${CSS.escape(a.id)}"] .approve`)) continue;
      const card = toolCard({ id: a.id, name: a.name, args: a.args }, null);
      $('.approve .q', card).innerHTML = `<b>子代理需要你確認</b> · 允許執行 <code>${esc(a.name)}</code>？`;
      group.appendChild(card);
    }
  }
  // ask_user 的卡片：接在對話串最後，跟著內容一起捲；不固定在輸入區上方
  for (const a of Object.values(S.asks)) {
    if (a.session_id !== S.sid || a._sent) continue;
    const div = document.createElement('div');
    div.className = 'msg bot askmsg';
    if (askIsMulti(a)) {
      div.innerHTML = `<div class="who">${esc(whoLine({ model: (cur() || {}).model }))}</div>` + askMultiHtml(a);
      chat.appendChild(div);
      for (const inp of div.querySelectorAll('[data-askin]')) {
        const k = inp.dataset.askin;
        if (S.askDraft[k]) inp.value = S.askDraft[k];
        if (k === askFocusId) { inp.focus(); const p = Math.min(askCaret == null ? inp.value.length : askCaret, inp.value.length); inp.setSelectionRange(p, p); }
      }
      askMultiCount(a.id);
      continue;
    }
    div.innerHTML = `<div class="who">${esc(whoLine({ model: (cur() || {}).model }))}</div>`
      + `<div class="askcard"><div class="q">${esc(a.question)}</div>`
      + `<div class="opts">${(a.options || []).map((o) => `<button class="btn" data-ask="${esc(a.id)}" data-val="${esc(o)}">${esc(o)}</button>`).join('')}</div>`
      + `<div class="ansrow"><input data-askin="${esc(a.id)}" placeholder="或自己輸入…">`
      + `<button class="btn primary" data-asksend="${esc(a.id)}">送出</button>`
      + `<button class="btn ghost ask-skip" data-askskip="${esc(a.id)}" title="不回答這題，讓模型自己判斷">略過</button></div>`
      + (a.deadline ? `<div class="ask-cd" data-askcd="${esc(a.id)}">${esc(askLeft(a))}</div>`
        : a.held ? `<div class="ask-cd" data-askcd="${esc(a.id)}">已停止倒數，慢慢想，回答或按略過才會繼續</div>` : '') + `</div>`;
    chat.appendChild(div);
    const inp = $('[data-askin]', div);
    if (inp && S.askDraft[a.id]) inp.value = S.askDraft[a.id];
    if (inp && a.id === askFocusId) {
      inp.focus();
      const p = Math.min(askCaret == null ? inp.value.length : askCaret, inp.value.length);
      inp.setSelectionRange(p, p);
    }
  }
  // 已經回答過的提問：留在原處，顯示「已回答：…」或「已略過」，不要一答完就消失
  for (const d of doneHere) {
    const div = document.createElement('div');
    div.className = 'msg bot askmsg';
    div.innerHTML = `<div class="who">${esc(whoLine({ model: (cur() || {}).model }))}</div>`
      + `<div class="askcard askdone"><div class="q">${esc(d.question)}</div>`
      + `<div class="a">${d.timedOut ? `你 ${esc(askSpan(d.waited))}沒回應，已自動略過，讓模型自己判斷繼續` : d.skipped ? '已略過' : d.answer ? '已回答：' + esc(d.answer) : '已停止'}</div></div>`;
    chat.appendChild(div);
  }
  for (const id of Object.keys(S.askDraft)) if (!S.asks[id.split('|')[0]]) delete S.askDraft[id];
  for (const id of Object.keys(S.askSel)) if (!S.asks[id]) delete S.askSel[id];
  groups.forEach((g, i) => {
    const gi = g._info;
    g._text = gi.texts.join(NL + NL);
    g._all = (gi.parts || []).join(NL + NL);
    if (!gi.lastId || (running && i === groups.length - 1)) return;
    g.dataset.uid = gi.userId || '';
    g.dataset.last = gi.lastId;
    g._text = gi.texts.join(NL + NL);
    const m = modelOf(gi.model);
    g.insertAdjacentHTML('beforeend', `<div class="acts">`
      + `<span class="ib" data-act="copy" title="複製回覆">${ico('copy')}</span>`
      + (gi.userId ? `<span class="ib" data-act="retry" title="重新生成">${ico('refresh')}</span>` : '')
      + `<span class="ib" data-act="fork" title="從這裡分支成新對話">${ico('branch')}</span>`
      + `<span class="meta"${spdTitle(gi.steps)}>${esc([m ? m.label : gi.model, spdText(gi.steps), fmtTime(gi.created)].filter(Boolean).join(' · '))}</span></div>`);
    if (i === groups.length - 1 && !running) g.classList.add('last');
  });
  for (const g of chat.querySelectorAll('.msg.bot')) foldTools(g);
  restoreInnerScrolls(chat, inner);
  restoreChatSel(chat, selAt, selCarry);
  if (S.follow !== false) stickBottom(); else chatRestore(chat, anchor, keep);
  updateToBottom();
  renderTerm();
}

// 連續同一種工具（≥3 個、都跑完了）收成一列：十幾條 terminal 各占 34px 會把對話擠掉。
// 點開才看每一條；展開狀態記在 S.openGrp（以第一個工具 id 當 key），重畫不會自己收起來。
function foldTools(root) {
  // 已收好的一列也算分隔：每次重畫都會再跑一遍，不能跨過它把前後兩段併成一列（會把後面的卡搬到前面、看起來像同一回合）
  let kids = [...root.children].filter((k) => k.classList && (k.classList.contains('tool') || k.classList.contains('toolfold')));
  // 等你允許的卡（含子代理的）不收：當分隔，前後跑完的照收，它自己留在外面看得到
  const waiting = (k) => !!(k.querySelector('.approve') || (k.dataset.id && S.approvals && S.approvals[k.dataset.id]));
  const nameOf = (k) => (k.classList.contains('toolfold') || waiting(k) ? '' : ((k.querySelector('.th code') || {}).textContent || ''));
  let guard = 0;
  for (let i = 0; i < kids.length && guard++ < 200;) {
    const name = nameOf(kids[i]);
    let j = i;
    while (name && j + 1 < kids.length && nameOf(kids[j + 1]) === name) j++;
    const run = kids.slice(i, j + 1);
    const busy = run.some((k) => k.querySelector('.th .st .spin'));
    if (!name || run.length < 3 || busy) { i = j + 1; continue; }
    const key = run[0].dataset.id || name;
    const open = !!(S.openGrp && S.openGrp.has(key));
    const errs = run.filter((k) => k.classList.contains('err')).length;
    const cmd = (run[0].querySelector('.th .arg') || {}).textContent || '';
    const d = document.createElement('details');
    d.className = 'toolfold';
    d.dataset.grp = key;
    d.innerHTML = `<summary><span class="ti">${TOOL_ICON[name] || '🔧'}</span><b>${esc(name)}</b>`
      + `<span class="n">×${run.length}</span><span class="arg">${esc(cmd)}</span>`
      + `<span class="st">${errs ? `<span class="st-bad">${errs} 個失敗</span>` : `<span class="st-ok">${ico('check')}${run.length}</span>`}</span>`
      + `${ico('right', 'chev')}</summary><div class="tbody"></div>`;
    d.open = open;
    root.insertBefore(d, run[0]);
    const body = d.querySelector('.tbody');
    for (const k of run) body.appendChild(k);
    d.addEventListener('toggle', () => {
      S.openGrp = S.openGrp || new Set();
      if (d.open) S.openGrp.add(key); else S.openGrp.delete(key);
    });
    kids = [...root.children].filter((k) => k.classList && (k.classList.contains('tool') || k.classList.contains('toolfold')));
    i = 0;
  }
}
function fmtTime(ts) {
  if (!ts) return '';
  const d = new Date(ts * 1000), now = new Date();
  const hm = d.toLocaleTimeString('zh-TW', { hour12: false, hour: '2-digit', minute: '2-digit' });
  return d.toDateString() === now.toDateString() ? hm : `${d.getMonth() + 1}/${d.getDate()} ${hm}`;
}
// 複製一則訊息：有文字回覆就複製回覆；只有思考和工具的就複製整則
function msgCopyText(el) {
  if (el.classList.contains('user')) return ($('.bubble', el) || {}).textContent || '';
  return el._text || el._all || '';
}
async function msgAction(act, el) {
  if (act === 'copy') {
    const text = msgCopyText(el);
    if (!text.trim()) { notify('error', '這則沒有可複製的內容'); return; }
    copyText(text); return;
  }
  if (S.running.has(S.sid) && act !== 'fork' && act !== 'rewind') { notify('warn', '還在執行中', '先按停止，再重送或重新生成。'); return; }
  if (act === 'retry') { wsSend({ type: 'rerun', session_id: S.sid, from_id: +el.dataset.uid }); return; }
  if (act === 'fork') {
    await forkSession(S.sid, +el.dataset.last);
    return;
  }
  if (act === 'rewind') {
    if (S.running.has(S.sid)) { notify('warn', '還在執行中', '先按停止，再回溯。'); return; }
    const sid = S.sid, mid = +el.dataset.mid;
    const ok = await confirmBox('回溯到這則送出前？', '這則訊息和後面所有訊息都會刪掉，無法復原。只回溯對話，不會還原檔案。', { ok: '回溯', danger: true });
    if (!ok || S.sid !== sid) return;
    try {
      const r = await api('POST', `/api/sessions/${sid}/rewind`, { message_id: mid });
      notify('ok', '已回溯', `共刪掉 ${r.removed} 則訊息`);
      if (S.sid === sid) await openSession(sid, true);
    } catch (e) { notify('error', '回溯失敗', e.message); }
    return;
  }
  if (act === 'edit') {
    const bubble = $('.bubble', el), old = bubble ? bubble.textContent : '';
    const box = document.createElement('div');
    box.className = 'editbox';
    box.innerHTML = '<textarea></textarea><div><span class="btn" data-e="cancel">取消</span><span class="btn primary" data-e="send">重送</span></div>';
    const ta = $('textarea', box); ta.value = old;
    if (bubble) bubble.replaceWith(box); else el.appendChild(box);
    const acts = $('.acts', el); if (acts) acts.style.display = 'none';
    ta.focus(); ta.setSelectionRange(old.length, old.length);
    const go = () => {
      const text = ta.value;
      if (!text.trim()) return;
      wsSend({ type: 'rerun', session_id: S.sid, from_id: +el.dataset.mid, text });
    };
    box.onclick = (e) => { const b = e.target.closest('[data-e]'); if (!b) return; b.dataset.e === 'send' ? go() : renderChat(); };
    ta.onkeydown = (e) => {
      e.stopPropagation();
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); go(); }
      if (e.key === 'Escape') renderChat();
    };
  }
}
// 訊息下方只提示使用者改過的設定；附給模型的 MCP 目錄不顯示
function userNote(note) {
  const s = String(note || '').replace(/\n*(?:- |【)?MCP 目錄[\s\S]*$/, '').trim();
  return s.includes('\n') ? s : '';
}
// 使用者往上看東西時，重畫後把「畫面最上面那一塊」放回原本的位置：
// 只記 scrollTop 不夠，上面的內容高度一變（展開狀態、補上的內容），畫面就會跳到別處
function chatAnchor(chat) {
  const top = chat.getBoundingClientRect().top;
  for (const el of chat.querySelectorAll('[data-mid], .tool[data-id], [data-tk]')) {
    const r = el.getBoundingClientRect();
    if (r.bottom > top + 4) {
      const sel = el.dataset.mid ? `[data-mid="${CSS.escape(el.dataset.mid)}"]`
        : el.dataset.tk ? `[data-tk="${CSS.escape(el.dataset.tk)}"]` : `.tool[data-id="${CSS.escape(el.dataset.id)}"]`;
      return { sel, off: r.top - top };
    }
  }
  return null;
}
// 內層自己會捲的框（內部指令全文、思考、工具輸出）：重畫前記下捲到哪，重畫後放回去，不然一回話就跳回框頂
function innerScrolls(chat) {
  const out = [];
  for (const el of chat.querySelectorAll('pre, .tx, .ibody, .out')) {
    if (el.scrollTop < 1 && el.scrollLeft < 1) continue;
    const own = el.closest('[data-tk], .tool[data-id], [data-mid]');
    if (!own) continue;
    const sel = own.dataset.tk ? `[data-tk="${CSS.escape(own.dataset.tk)}"]`
      : own.matches('.tool[data-id]') ? `.tool[data-id="${CSS.escape(own.dataset.id)}"]` : `[data-mid="${CSS.escape(own.dataset.mid)}"]`;
    const idx = [...own.querySelectorAll('pre, .tx, .ibody, .out')].indexOf(el);
    out.push({ sel, idx, top: el.scrollTop, left: el.scrollLeft });
  }
  return out;
}
function restoreInnerScrolls(chat, list) {
  for (const x of list) {
    const own = chat.querySelector(x.sel); if (!own) continue;
    const el = own.querySelectorAll('pre, .tx, .ibody, .out')[x.idx]; if (!el) continue;
    el.scrollTop = x.top; el.scrollLeft = x.left;
  }
}
function chatRestore(chat, anchor, keep) {
  const put = () => {
    const el = anchor && chat.querySelector(anchor.sel);
    if (!el) { if (chat.scrollTop !== keep) chat.scrollTop = keep; S.lastTop = chat.scrollTop; return; }
    const d = (el.getBoundingClientRect().top - chat.getBoundingClientRect().top) - anchor.off;
    if (Math.abs(d) > 1) { chat.scrollTop += d; S.progTop = chat.scrollTop; }
    S.lastTop = chat.scrollTop;
  };
  put();
  // 展開中的思考框是點開時才補內容（toggle 事件），補完高度會變，再對一次
  requestAnimationFrame(() => { if (S.follow === false) put(); });
  setTimeout(() => { if (S.follow === false) put(); }, 60);
}
// 自動跟到最底：只有使用者人在底部時才跟；往上滑（滾輪、拖捲軸、鍵盤）就停，自己滑回底部或按「到最底」再恢復
function stickBottom() {
  const c = $('#chat'), want = c.scrollHeight - c.clientHeight;
  if (Math.abs(c.scrollTop - want) > 1) { c.scrollTop = want; S.progTop = c.scrollTop; }
  S.lastTop = c.scrollTop;
}
function updateToBottom() {
  const c = $('#chat');
  $('#toBottom').classList.toggle('on', S.follow === false || c.scrollHeight - c.scrollTop - c.clientHeight > 400);
}
$('#chat').addEventListener('scroll', () => {
  const c = $('#chat'), gap = c.scrollHeight - c.scrollTop - c.clientHeight;
  if (S.progTop != null && Math.abs(c.scrollTop - S.progTop) <= 2) S.progTop = null;   // 程式自己捲的：不改跟隨狀態
  else {
    if (c.scrollTop < (S.lastTop ?? c.scrollTop) - 2) S.follow = false;            // 使用者往上
    if (gap < 8) { S.follow = true; delete S.chatShow[S.sid]; }                  // 使用者自己捲回底部：下次重畫縮回最近一段
    if (c.scrollTop < 300 && S.follow === false) chatMore();
  }
  S.lastTop = c.scrollTop;
  updateToBottom();
}, { passive: true });
// 在思考框、工具輸出這種內層捲動區裡往上捲，是在看那一框，不算離開底部
$('#chat').addEventListener('wheel', (e) => {
  if (e.deltaY >= 0) return;
  const inner = e.target.closest && e.target.closest('.tx, pre');
  if (inner && inner.scrollTop > 0 && inner.scrollHeight > inner.clientHeight) return;
  S.follow = false;
}, { passive: true });
$('#chat').addEventListener('keydown', (e) => { if (['PageUp', 'ArrowUp', 'Home'].includes(e.key)) S.follow = false; });
// 點開內部指令、思考、工具輸出、壓縮摘要＝正在看那一塊：不再自動跟到底，免得模型一回話就被捲走
$('#chat').addEventListener('click', (e) => {
  if (e.target.closest('summary, .tool .th, .toolfold > summary')) S.follow = false;
}, true);
$('#toBottom').onclick = () => { S.follow = true; const c = $('#chat'); c.scrollTo({ top: c.scrollHeight, behavior: 'smooth' }); };
// 直播區只更新有變的部分：整塊清掉重建時，中途量高度會讓瀏覽器把聊天區的捲動位置往上夾，看起來像卡住滑不下去
// 思考框：使用者自己往上捲就不再強制捲到底，捲回底部才恢復；使用者自己展開／收合過就照他的
// 等待中的三個點旁的字：現在在做什麼、多久了。滿 2 秒就顯示，不讓畫面只剩三個點
function waitText(sid) {
  const w = S.wait[sid];
  const now = Date.now();
  if (!w) {
    const st = S.stage[sid];
    if (st) return [`${st.text} · ${Math.floor((now - st.t0) / 1000)} 秒`, false];
    // 兩次請求之間（存結果、準備上下文）；在等使用者確認時不算
    if (!S.running.has(sid) || Object.values(S.approvals).some((a) => a.session_id === sid)) return ['', false];
    const s = Math.floor((now - (S.prep[sid] || (S.prep[sid] = now))) / 1000);
    return [s < 2 ? '' : `處理中 · ${s} 秒`, false];
  }
  if (w.retry && now < w.retry.until) {
    return [`暫時失敗：${w.retry.reason} · ${Math.ceil((w.retry.until - now) / 1000)} 秒後重試（${w.retry.n}/${w.retry.max}）`, true];
  }
  if (w.retry) return [`重試中（${w.retry.n}/${w.retry.max}）…`, true];
  const sec = Math.floor((now - w.t0) / 1000);
  if (w.writing) {   // 在寫工具參數（多半是整份檔案）：寫完才會出現工具卡，先顯示寫到哪
    const s = Math.floor((now - w.writing.t0) / 1000);
    if (s < 2) return ['', false];
    return [`正在寫 ${writingName(w.writing)}${w.writing.chars ? ` · 約 ${w.writing.chars.toLocaleString('en-US')} 字` : ''} · ${s} 秒${sec >= 20 ? `（${sec} 秒沒有新資料）` : ''}`, false];
  }
  // 重送後模型已經有回應：就是接上了，不再寫「第幾次重試」，免得看起來像又失敗
  const pre = !w.n ? '' : w.got || w.think ? '重試成功 · ' : `第 ${w.n}/${w.max} 次重試 · `;
  // 模型在想但還沒送出文字時，服務商只送「還活著」的訊號，sec 一直歸零：改看畫面上多久沒有新字
  const l = S.live[sid] || {};
  const quiet = Math.floor((now - (w.seen || w.t0)) / 1000);
  if (w.got && sec < 20) {
    if (!pre && quiet < (l.thinking || l.text ? 5 : 2)) return ['', false];
    return [`${pre}${l.text ? '模型在回應' : '模型在想'}，文字還沒送來 · ${quiet} 秒`, false];
  }
  if (!pre && sec < 2) return ['', false];
  if (w.think) return [`${pre}模型在想，內容還沒送來 · ${quiet} 秒${w.think > 0 ? `（最多等 ${Math.round(w.think / 60)} 分鐘）` : ''}`, false];
  const act = w.n < w.max ? '重試' : '報錯';
  if (w.got) {   // 模型已經在回（畫面上可能沒字，例如在寫工具參數）：顯示多久沒收到新資料
    return [`${pre}模型在回應，${sec} 秒沒有新資料${w.idle ? `（連續 ${w.idle} 秒沒資料就${act}）` : ''}`, false];
  }
  const why = w.first && w.base && w.first > w.base
    ? `：基本 ${w.base}${w.tok >= 1000 ? `＋上下文約 ${Math.round(w.tok / 1000)}k token 每千多等 1 秒` : ''}${w.add ? `＋第 ${w.n} 次重試多等 ${w.add}` : ''}` : '';
  const lim = w.first && sec >= 5 ? `（${w.first} 秒沒回應就${act}${why}）` : '';
  return [`${pre}等待回應 ${sec} 秒${lim}`, !!w.n];
}
function updateWaitText() {
  const el = $('#live .waiting .wtx'); if (!el) return;
  const [t, warn] = waitText(S.sid);
  if (el.textContent !== t) el.textContent = t;
  el.classList.toggle('warn', warn);
}
setInterval(() => {
  updateWaitText();
  // 思考、回覆的下面也要能冒出這一行，不然字停了看起來像卡住
  const l = S.live[S.sid];
  if (l && (l.thinking || l.text) && S.wait[S.sid] && !!waitText(S.sid)[0] !== !!$('#live > .waiting')) scheduleLive();
}, 1000);
function fillLive(lv) {
  const l = S.live[S.sid] || { thinking: '', text: '' };
  const LT = S.liveThink || (S.liveThink = { sid: S.sid, open: null, pinned: true, top: 0 });
  if (LT.sid !== S.sid) Object.assign(LT, { sid: S.sid, open: null, pinned: true, top: 0 });
  const hasRunningTool = Object.values(S.tools).some((t) => t.sid === S.sid && t.running);
  const wait = $(':scope > .waiting', lv);
  if (!l.thinking && !l.text && !hasRunningTool) {
    if (!wait || lv.children.length > 1) lv.innerHTML = '<div class="waiting"><i></i><i></i><i></i><span class="wtx"></span></div>';
    updateWaitText();
    return;
  }
  const busy = S.wait[S.sid] && waitText(S.sid)[0];
  if (wait && !busy) wait.remove();
  let d = $(':scope > details.think', lv);
  if (l.thinking) {
    if (!d) {
      d = document.createElement('details'); d.className = 'think'; d.dataset.sk = 'live-think';
      d.innerHTML = '<summary>思考中… <small></small></summary><div class="tx"></div>';
      d.open = LT.open ?? true;   // 預設展開：下面開始輸出文字時不要把思考收起來，會看不到
      $('summary', d).addEventListener('click', () => { LT.open = !d.open; });
      const tx0 = $('.tx', d);
      // 程式捲的位置記在 _progTop；捲動事件的位置不是那裡＝使用者自己捲的（事件會合併，不能用旗標判斷）
      tx0.addEventListener('scroll', () => {
        if (tx0._progTop != null && Math.abs(tx0.scrollTop - tx0._progTop) <= 2) return;
        tx0._progTop = null;
        LT.pinned = tx0.scrollHeight - tx0.scrollTop - tx0.clientHeight < 8; LT.top = tx0.scrollTop;
      }, { passive: true });
      tx0.addEventListener('wheel', (e) => { if (e.deltaY < 0) { LT.pinned = false; tx0._progTop = null; } }, { passive: true });
      lv.prepend(d);
    }
    $('summary small', d).textContent = `${l.thinking.length} 字`;
    const tx = $('.tx', d);
    // 思考文字一次可能是上萬字，每格都整段重設會把主執行緒吃光（打字、按鈕都會卡）
    if (tx._len !== l.thinking.length) {
      const now = performance.now();
      if (!tx._len || now - (tx._at || 0) > 100 || l.thinking.length - tx._len > 600) {
        // 只把新字接在後面：整段換掉會把正在選的字弄掉
        const t0 = tx.firstChild;
        if (t0 && t0.nodeType === 3 && !t0.nextSibling && tx._len && t0.length === tx._len && l.thinking.length > tx._len
          && l.thinking.startsWith(t0.data)) t0.appendData(l.thinking.slice(tx._len));
        else tx.textContent = l.thinking;
        tx._len = l.thinking.length; tx._at = now;
      }
    }
    if (d.open) {
      const want = LT.pinned ? tx.scrollHeight : LT.top;
      if (Math.abs(tx.scrollTop - want) > 1) { tx.scrollTop = want; tx._progTop = tx.scrollTop; }
    }
  } else if (d) d.remove();
  const old = $(':scope > .live-md', lv);
  if (l.text) {
    const now = performance.now();
    // 串流時每一格都整段重新 parse markdown，字一多就會把主執行緒吃滿（打字、按送出都會卡）。
    // 有變才重畫，而且最多每 120ms 一次；定稿那次由 renderChat 重畫，不會漏字。
    const sel = window.getSelection();
    const picking = old && sel && !sel.isCollapsed && sel.anchorNode && old.contains(sel.anchorNode);   // 正在選這段字：先不換，取消選取後接著更新
    if (!old || (!picking && old._len !== l.text.length
      && (now - (old._at || 0) > 120 || l.text.length - old._len > 500))) {
      const box = md(l.text, true); box.classList.add('live-md');
      box._len = l.text.length; box._at = now;
      box.insertAdjacentHTML('beforeend', '<span class="cursor"></span>');
      if (old) { box._len = l.text.length; box._at = now; old.replaceWith(box); } else lv.appendChild(box);
    }
  } else if (old) old.remove();
  if (busy) {
    let row = $(':scope > .waiting', lv);
    if (!row) {
      row = document.createElement('div'); row.className = 'waiting';
      row.innerHTML = '<i></i><i></i><i></i><span class="wtx"></span>';
    }
    if (lv.lastElementChild !== row) lv.appendChild(row);
    updateWaitText();
  }
}
let liveRaf = 0;
// 執行中的工具每秒更新經過時間（只改那個小字，不重畫）
setInterval(() => { for (const e of document.querySelectorAll('.tool .st-run .el[data-t0]')) { const s = Math.floor((Date.now() - Number(e.dataset.t0)) / 1000); if (s >= 2) e.textContent = ` ${s} 秒`; } }, 1000);
function scheduleLive() {
  if ($('#chatView').style.display === 'none' || liveRaf) return;
  liveRaf = requestAnimationFrame(() => {
    liveRaf = 0;
    if ($('#chatView').style.display === 'none') return;
    const lv = $('#live');
    if (!lv) {   // 保險：找不到即時區塊時最多每秒整串重畫一次
      const now = performance.now();
      if (now - (S.liveFallbackAt || 0) > 1000) { S.liveFallbackAt = now; renderChat(); }
      return;
    }
    const c = $('#chat'), top = c.scrollTop;
    fillLive(lv);
    if (S.follow !== false) stickBottom(); else if (c.scrollTop !== top) c.scrollTop = top;
  });
}

// ------------------------------------------------------------------ 輸入區
const input = $('#input');
// 每敲一個字就量 scrollHeight 會逼整頁重排（對話越長越慢）；合併成每格最多量一次
let autoRaf = 0;
function autosize() {
  if (autoRaf) return;
  autoRaf = requestAnimationFrame(() => {
    autoRaf = 0;
    renderSendState();
    // 輸入框還沒顯示（啟動中、在設定頁、視窗還沒出來）量不到高度：先不算，顯示出來、寬度變了再算
    if (!input.offsetParent || !input.clientWidth) return;
    input.style.height = 'auto';
    input.style.height = Math.min(input.scrollHeight, 120) + 'px';
  });
}
{
  let lastW = 0;
  new ResizeObserver(() => { if (input.clientWidth !== lastW) { lastW = input.clientWidth; autosize(); } }).observe(input);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) autosize(); });
}
input.addEventListener('input', autosize);
input.addEventListener('input', draftFlush);   // 每打一個字就存（視窗在背景時計時器會被拖慢，不用延遲存）
window.addEventListener('beforeunload', draftFlush);
// 每敲一個字都重設 innerHTML 會讓整顆按鈕重建（含 SVG），打字就會頓。狀態沒變就不碰 DOM。
let sendSig = '';
function renderSendState() {
  const run = isBusy(S.sid);
  const b = $('#sendBtn');
  const has = !!(input.value.trim() || S.attach.length || (S.files || []).length);
  const act = run && has ? busyAction() : null;
  const cls = 'send' + (run && !has ? ' stop' : has ? ' go' : '');
  const icon = run && !has ? 'stop' : 'up';
  const title = run && !has ? '停止（Esc）' : act ? BUSY_SEND[act] + '（Enter）' : '送出（Enter）';
  const sig = cls + '|' + icon + '|' + title;
  if (sig !== sendSig) {
    sendSig = sig;
    b.className = cls;
    if (b.dataset.icon !== icon) { b.dataset.icon = icon; b.innerHTML = ico(icon); }
    b.title = title;
  }
  const steerOn = !!(act && act !== 'steer');
  const queueOn = !!(act && act !== 'queue');
  if ($('#steerBtn').hidden !== !steerOn) $('#steerBtn').hidden = !steerOn;
  if ($('#queueBtn').hidden !== !queueOn) $('#queueBtn').hidden = !queueOn;
}
// 這個對話還有事在跑：回合中，或方案／目標流程（拓展、各步驟、審核；流程裡的步驟不發 run_start，不在 S.running）
const flowBusy = (sid) => !S.running.has(sid) && !!((S.sessions.find((x) => x.id === sid) || {}).flow);
const isBusy = (sid) => !!sid && (S.running.has(sid) || flowBusy(sid));
function renderComposer() {
  renderQueue(); applyLang(); renderScopePill();
  const hint = $('#runHint');
  hint.classList.toggle('on', isBusy(S.sid));
  const gap = flowBusy(S.sid);
  if (hint.dataset.gap !== String(gap)) {
    hint.dataset.gap = String(gap);
    hint.innerHTML = `<span class="spin"></span>${gap ? (uiLang() === 'en' ? 'Plan in progress · expand, steps and review take turns (quiet gaps are normal) · Esc to stop'
      : '方案進行中 · 拓展、執行、審核輪流跑（步驟之間沒有輸出也不是卡住）· Esc 停止') : busyText(uiLang())}`;
  }
  renderModePill();
  renderPerm();
  renderSendState();
}
function renderAttach() {
  const pics = S.attach.map((a, i) => `<div class="a"><img src="data:${a.media_type};base64,${a.data}" title="點一下放大看"><span data-i="${i}">${ico('x')}</span></div>`).join('');
  const docs = (S.files || []).map((f, i) => {
    const label = f.paste ? `貼上內容 (${fmtBytes(f.bytes)})` : `附件：${f.name} (${fmtBytes(f.bytes)})`;
    const sub = f.paste ? f.path : f.up === 'busy' ? '上傳中…' : f.up === 'fail' ? `上傳失敗：${f.err || ''}` : '已存成檔案，模型需要時自己讀';
    return `<div class="a f"><b>${esc(label)}</b><small>${esc(sub)}</small><span data-f="${i}">${ico('x')}</span></div>`;
  }).join('');
  $('#attach').innerHTML = pics + docs;
  const t = tab();
  if (t && !t.page && !PANE2) attStore(t.sid || '__new', S.attach, S.files);
  renderSendState();
}
$('#attach').onclick = (e) => {
  const x = e.target.closest('[data-i]'); if (x) { S.attach.splice(+x.dataset.i, 1); renderAttach(); return; }
  const f = e.target.closest('[data-f]'); if (f) { S.files.splice(+f.dataset.f, 1); renderAttach(); return; }
  const im = e.target.closest('img'); if (im) openViewer(im, [...$('#attach').querySelectorAll('img')].map((y) => y.src));
};
const FILE_MAX = 25 * 1024 * 1024;    // 圖片單檔上限；圖片是 base64 跟訊息一起走 WebSocket
const DOC_MAX = 200 * 1024 * 1024;    // 其他檔案單檔上限；直接用 HTTP 存檔，不經 WebSocket
const WS_MAX = 128 * 1024 * 1024;     // WebSocket 單則上限，跟後端 server.WS_MAX 一樣
// 其他檔案：選好就用 HTTP 把原檔存進 data/files，送出時只帶位置（之前 base64 塞進 WebSocket，超過上限連線就斷）
async function uploadDoc(it, f) {
  try {
    const r = await fetch(`${BASE}/api/files?name=${encodeURIComponent(f.name)}`, {
      method: 'POST', headers: { 'x-woof-token': TOKEN, 'content-type': f.type || 'application/octet-stream' }, body: f,
    });
    if (!r.ok) { let m = `HTTP ${r.status}`; try { m = (await r.json()).detail || m; } catch {} throw new Error(m); }
    const j = await r.json();
    Object.assign(it, { path: j.path, bytes: j.bytes, up: 'ok' });
  } catch (e) {
    Object.assign(it, { up: 'fail', err: String(e.message || e) });
    toast(`${f.name} 上傳失敗：${it.err}`);
  }
  if ((S.files || []).includes(it)) { renderAttach(); return; }
  for (const [k, p] of ATTS) if ((p.files || []).includes(it)) attStore(k, p.attach, p.files);   // 上傳途中換了對話
}
// 還在上傳或上傳失敗的附件：不能送
function filesNotReady() {
  const fs = S.files || [];
  if (fs.some((f) => f.up === 'busy')) { toast('附件還在上傳，等它好了再送'); return true; }
  if (fs.some((f) => f.up === 'fail')) { toast('有附件上傳失敗，先按 × 拿掉再送'); return true; }
  return false;
}
// 送出用的附件清單：只帶位置
const upFilesOf = (files) => (files || []).filter((f) => !f.paste && f.path).map((f) => ({ name: f.name, path: f.path }));
function addFiles(files) {
  for (const f of files) {
    const isImg = f.type.startsWith('image/');
    const max = isImg ? FILE_MAX : DOC_MAX;
    if (f.size > max) { toast(`${f.name} 太大（${fmtBytes(f.size)}），單檔上限 ${fmtBytes(max)}`); continue; }
    if (isImg) {
      const r = new FileReader();
      const into = S.attach, k0 = S.sid || '__new';   // 讀完前換了對話：圖跟著原本那個對話
      r.onload = () => { into.push({ media_type: f.type, data: String(r.result).split(',')[1] }); if (into === S.attach) renderAttach(); else { const p = ATTS.get(k0); if (p) attStore(k0, p.attach, p.files); } };
      r.readAsDataURL(f);
      continue;
    }
    // 其他檔案（xlsx、pdf、docx、程式碼…）：存進 data/files，訊息裡留位置，模型要讀再讀
    const it = { name: f.name, bytes: f.size, up: 'busy' };
    S.files.push(it);
    renderAttach();
    uploadDoc(it, f);
  }
}
$('#fileIn').onchange = (e) => { addFiles(e.target.files); e.target.value = ''; };
$('#plusBtn').onclick = () => openPop($('#plusMenu'), $('#plusBtn'));
$('#plusMenu').onclick = (e) => {
  const it = e.target.closest('[data-act]'); if (!it) return;
  closePops();
  if (it.dataset.act === 'image') $('#fileIn').click();
  if (it.dataset.act === 'compact') compactNow();
};
const PASTE_TO_FILE = 4000;   // 超過這個字數就存成檔案，不塞進對話
input.addEventListener('paste', async (e) => {
  const files = [...(e.clipboardData || {}).items || []].filter((i) => i.kind === 'file').map((i) => i.getAsFile()).filter(Boolean);
  if (files.length) { e.preventDefault(); addFiles(files); return; }
  const txt = (e.clipboardData || {}).getData ? e.clipboardData.getData('text/plain') : '';
  if (txt.length < PASTE_TO_FILE) return;
  e.preventDefault();
  const into = S.files, k0 = S.sid || '__new';   // 存檔途中換了對話：跟著原本那個對話
  try {
    const r = await api('POST', '/api/paste', { text: txt });
    into.push({ path: r.path, name: r.name, bytes: r.bytes, paste: true });
    if (into === S.files) renderAttach(); else { const p = ATTS.get(k0); if (p) attStore(k0, p.attach, p.files); }
    notify('ok', `貼上內容存成檔案（${fmtBytes(r.bytes)}）`, '送出後模型需要時會用 read_file 讀');
  } catch (err) { input.value += txt; toast('存檔失敗，改成直接貼進輸入框：' + err.message); }
});
const cbox = $('#cbox');
['dragenter', 'dragover'].forEach((t) => document.addEventListener(t, (e) => { e.preventDefault(); cbox.classList.add('drag'); }));
['dragleave', 'drop'].forEach((t) => document.addEventListener(t, (e) => { e.preventDefault(); if (t === 'drop' || !e.relatedTarget) cbox.classList.remove('drag'); }));
document.addEventListener('drop', (e) => { if (e.dataTransfer && e.dataTransfer.files.length) addFiles(e.dataTransfer.files); });
input.addEventListener('focus', () => cbox.classList.add('focus'));
input.addEventListener('blur', () => cbox.classList.remove('focus'));

// 貼上的長文已經存成檔案：訊息裡只帶位置，模型需要完整內容時自己 read_file
function withFileRefs(text) {
  const refs = (S.files || []).filter((f) => f.paste && f.path)
    .map((f) => `（貼上內容 ${fmtBytes(f.bytes)}：${f.path}，用 read_file 讀）`).join(NL);
  return [text, refs].filter((x) => x && x.trim()).join(NL + NL);
}
async function send(soft = false) {
  const text = input.value;
  if (!text.trim() && !S.attach.length && !(S.files || []).length) return;
  if (filesNotReady()) return;
  const m = selectedModel();
  if (!m) {
    const s0 = cur();
    if (s0 && s0.model && S.models.length) { notify('warn', '這個對話的模型已移除', `原本的「${s0.model}」不在模型清單裡，請在右下角重選一個再送。`); setTimeout(() => $('#modelPill').click(), 0); return; }
    notify('warn', '還沒有模型', '先到「設定 → 模型商」新增一個。'); return;
  }
  if (!m.available) { notify('error', `「${m.label}」不能用`, '它需要的插件沒有載入，到插件頁看看是不是停用或載入失敗。'); return; }
  const wasNew = !S.sid || PRE.has(S.sid);
  if (S.attach.length && !m.vision) notify('warn', `${m.label} 不能直接看圖`, '圖片會先交給「輔助模型 → 看圖」轉成文字再送。判斷錯了可以到「設定 → 模型商」把這個模型的看圖改成「能看」。');
  if (!S.sid) await createSession(m);
  S.follow = true;
  const body = withFileRefs(text);
  if (!wsSend({ type: 'send', session_id: S.sid, text: body, images: S.attach, files: upFilesOf(S.files), soft })) return;
  if (soft) S.softAt = { sid: S.sid, t: Date.now() };
  if (PRE.delete(S.sid)) savePre();
  input.value = ''; S.attach = []; S.files = []; renderAttach(); autosize();
  draftFlush(); if (wasNew) draftPut(null, '');
}
function stop() { if (isBusy(S.sid) && wsSend({ type: 'stop', session_id: S.sid })) QUEUE_PAUSED.add(S.sid); }
// 子代理：只停那一條，不影響主對話
function stopSub(sid) {
  wsSend({ type: 'stop', session_id: sid });
  notify('info', '已叫停那條子代理', '它這一步跑完就停；主對話不受影響');
}
async function closeSub(sid) {
  const s = S.sessions.find((x) => x.id === sid);
  const running = s && (S.running.has(sid) || s.busy);
  if (!await confirmBox('關閉子代理',
    `「${(s && s.title) || '子代理'}」會從側欄消失（對話紀錄一起刪${running ? '，還在跑會先叫停' : ''}）。`,
    { ok: '關閉', danger: true })) return;
  if (running) wsSend({ type: 'stop', session_id: sid });
  const i = S.tabs.findIndex((t) => t.sid === sid);
  if (i >= 0) closeTab(i);
  await deleteSession(sid);
}
$('#sendBtn').onclick = () => ((isBusy(S.sid) && !input.value.trim() && !S.attach.length && !(S.files || []).length) ? stop() : busySubmit(false));
input.addEventListener('keydown', (e) => {
  if ($('#slashMenu').classList.contains('on') && !e.isComposing) {
    const items = $$('#slashMenu .mi');
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      S.slashSel = (S.slashSel + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
      items.forEach((x, i) => x.classList.toggle('sel', i === S.slashSel));
      return;
    }
    if ((e.key === 'Enter' && !e.shiftKey) || e.key === 'Tab') { e.preventDefault(); runSlash(items[S.slashSel] && items[S.slashSel].dataset.cmd); return; }
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); $('#slashMenu').classList.remove('on'); return; }
  }
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    if (!e.repeat) busySubmit(e.ctrlKey || e.metaKey);   // 按著不放不算連按兩下
  }
});

// ---- 斜線指令
const SLASH = [
  ['/help', '指令與快捷鍵說明', () => showHelp()],
  ['/goal', '設定目標：拆步驟照做，做完審核驗收；對話選了方案模式就照那個模式走（stop 停止）', () => goalPrompt()],
  ['/plan', '預案模式開關：先出預案、不動手', () => togglePlan()],
  ['/plan-off', '先提方案模式：關閉', () => setGate('off')],
  ['/plan-human', '先提方案：模型提方案，你核准後才執行', () => setGate('human')],
  ['/plan-model', '先提方案：模型提方案，子代理審核通過才執行', () => setGate('model')],
  ['/scope', '這個對話能用哪些插件（模板）', () => openScopeModal()],
  ['/prompt', '上下文：用量、統計、這個對話的總提示詞、壓縮', () => openCtxPanel('prompt')],
  ['/review', '子代理審核最後一則回覆', () => reviewNow('last')],
  ['/review-changes', '審核本對話改過的檔案目前內容', () => reviewNow('changes')],
  ['/new', '開新對話', () => newSession()],
  ['/compact', '手動壓縮較早的訊息', () => compactNow()],
  ['/agent', '派子代理處理一件事', () => { input.value = '請用子代理（delegate_task）處理：'; autosize(); input.focus(); }],
  ['/tools', '開關工具（在插件頁，每個插件底下列它的工具）', () => showView('plug')],
  ['/model', '切換模型', () => $('#modelPill').click()],
  ['/aux', '輔助模型：備用、看圖、壓縮、子代理', () => openSettings('aux')],
  ['/perm', '切換工具執行權限', () => $('#permPill').click()],
  ['/retry', '重新生成最後一則回覆', () => retryLast()],
  ['/continue', '接著做：上一回合中途停下（出錯、停止、步數上限、程式關閉）時從中斷處繼續', () => continueRun()],
  ['/stop', '停止目前的回覆', () => stop()],
  ['/rename', '重新命名這個對話', () => renameCurrent()],
  ['/export', '匯出這個對話成 Markdown', () => (S.sid ? exportSession(S.sid) : notify('warn', '還沒有對話可以匯出'))],
  ['/cost', '看這個對話的用量與耗時', () => costNow()],
  ['/usage', '看額度與用量', () => { setRight(true); openTab('paneKeys'); }],
  ['/plugins', '開啟插件頁', () => { showView('plug'); refreshState(); }],
  ['/settings', '開啟設定', () => openSettings()],
];
function retryLast() {
  if (S.running.has(S.sid)) { notify('warn', '還在執行中', '先按停止。'); return; }
  const g = $$('#chat .msg.bot[data-uid]').filter((x) => x.dataset.uid).pop();
  if (!g) { notify('warn', '沒有可以重新生成的回覆'); return; }
  wsSend({ type: 'rerun', session_id: S.sid, from_id: +g.dataset.uid });
}
async function renameCurrent() {
  const s = cur(); if (!s) { notify('warn', '還沒有對話'); return; }
  const t = await promptBox('重新命名', '對話名稱', s.title || '');
  if (!t) return;
  try { Object.assign(s, await api('PATCH', `/api/sessions/${s.id}`, { title: t })); renderSessions(); renderTitle(); }
  catch (e) { notify('error', '改名失敗', e.message); }
}
function showHelp() {
  const keys = [['Enter', '送出；執行中＝這一步做完就插'], ['Enter Enter', '執行中連按兩下＝立刻插'], ['Ctrl Enter', '執行中排隊，整個任務做完才送'], ['Shift Enter', '換行'], ['Ctrl N', '新對話'], ['Ctrl K', '搜尋對話'], ['Esc', '關閉選單；執行中按兩下停止'], ['/', '叫出指令選單，↑↓ 選、Enter 執行']];
  modal({
    title: '指令與快捷鍵', wide: true, cancel: '', ok: '知道了',
    body: `<div class="helpgrid"><h5>斜線指令</h5>${SLASH.map(([c, d]) => `<code>${c}</code><span>${esc(slashDesc(c, d))}</span>`).join('')}
      <h5>快捷鍵</h5>${keys.map(([k, d]) => `<kbd>${k}</kbd><span>${d}</span>`).join('')}
      <h5>其他</h5><code>右鍵</code><span>對話清單上按右鍵：改名、釘選、匯出、刪除</span>
      <code>拖拉</code><span>側欄與右欄的邊線可以左右拖拉，雙擊還原</span>
      <code>子代理</code><span>模型會自己判斷要不要派子代理；子對話會縮排在主對話底下</span></div>`,
  });
}
// ---- 工具開關
S.slashSel = 0;
function renderSlash() {
  const v = input.value, menu = $('#slashMenu');
  if (!/^\/[a-z-]*$/i.test(v)) { menu.classList.remove('on'); return; }
  const list = SLASH.filter(([c]) => c.startsWith(v.toLowerCase()));
  if (!list.length) { menu.classList.remove('on'); return; }
  S.slashSel = Math.min(S.slashSel, list.length - 1);
  menu.innerHTML = '<div class="phd">' + (uiLang() === 'en' ? 'Commands' : '指令') + '</div>' + list.map(([c, d], i) => `<div class="mi${i === S.slashSel ? ' sel' : ''}" data-cmd="${c}"><code>${c}</code>${esc(slashDesc(c, d))}</div>`).join('');
  menu.style.left = '0px';
  menu.classList.add('on');
  popAbove(menu, $('#cbox'));
}
function runSlash(cmd) {
  const c = SLASH.find((x) => x[0] === cmd); if (!c) return;
  $('#slashMenu').classList.remove('on');
  input.value = ''; autosize(); draftFlush();
  c[2]();
}
// ---- 語言（目前涵蓋指令說明與輸入區提示）
const SLASH_EN = {
  '/help': 'Commands and shortcuts', '/goal': 'Set a goal: split into steps, then a reviewer checks the result; follows the chat\'s plan mode if one is set (stop to end)',
  '/plan': 'Plan mode: propose a plan, do not act', '/plan-off': 'Plan-first mode: off',
  '/plan-human': 'Plan first: model proposes, you approve before it runs', '/plan-model': 'Plan first: model proposes, a subagent reviews before it runs',
  '/scope': 'Plugins for this conversation (templates)', '/prompt': 'View and edit this conversation\'s system prompt', '/review': 'Review the last reply with a subagent', '/new': 'New conversation',
  '/compact': 'Compact older messages', '/agent': 'Delegate a task to a subagent', '/tools': 'Enable or disable tools',
  '/model': 'Switch model', '/aux': 'Auxiliary models', '/perm': 'Tool permission', '/retry': 'Regenerate the last reply', '/continue': 'Continue an interrupted turn from where it stopped',
  '/stop': 'Stop the current reply', '/rename': 'Rename this conversation', '/export': 'Export this conversation to Markdown',
  '/usage': 'Usage and quota', '/plugins': 'Plugins page', '/settings': 'Settings',
};
const I18N = {
  zh: { ph: '輸入訊息，Enter 送出，Shift+Enter 換行', busy: '執行中 · Enter 重新導向 · Ctrl+Enter 排隊 · Esc 停止' },
  en: { ph: 'Message… Enter to send, Shift+Enter for newline', busy: 'Running · Enter redirects · Ctrl+Enter queues · Esc stops' },
};
// 執行中送出：設定頁選 Enter 的預設動作；另外兩個動作在輸入框右下角以圖示鍵出現
//   steer＝插話（等模型寫完、手上的工具做完就插）、now＝立刻插（馬上停下這一步）、queue＝排隊（整個任務做完才送）、interrupt＝重新導向（停掉再送）
// 插話還在等的時候再按一次 Enter（輸入框空的）＝立刻插；Ctrl+Enter 一律排隊。
const BUSY_KEYS = ['steer', 'now', 'queue', 'interrupt'];
const BUSY_LABEL = { steer: '插話', now: '立刻插', queue: '排隊', interrupt: '重新導向' };
const BUSY_SEND = { steer: '插話：這一步做完就插', now: '立刻插：打斷這一步', queue: '排隊訊息', interrupt: '重新導向目前的執行' };
const BUSY_HINT = { steer: '模型還沒開始就直接插。已經在思考、寫回覆或跑工具時，等手上的工作做完再插。想立刻打斷，請在輸入框空白時再按一次 Enter。', now: '模型馬上停下這一步，帶著這則接著想；想到一半、寫到一半的都會交還給它', queue: '整個任務做完才送出', interrupt: '停掉目前的回合，改送這一則' };
function busyMode() { const v = localStorage.getItem('woof.busy'); return BUSY_KEYS.includes(v) ? v : 'steer'; }
const busyAction = busyMode;
// 立刻插：還在等這一步的話，不等了。剛送出、排隊列還沒回來的那一瞬間也算
function steerNow() {
  const sid = S.sid, just = S.softAt && S.softAt.sid === sid && Date.now() - S.softAt.t < 1500;
  if (!just && !(S.srvQ[sid] || []).some((it) => it.qid && !it.now)) return false;
  return wsSend({ type: 'steer_now', session_id: sid });
}
function redirectMsg() { S.interrupting[S.sid] = true; wsSend({ type: 'stop', session_id: S.sid }); queueMsg(); }
function pendingAsk() { return Object.values(S.asks).find((a) => a.session_id === S.sid) || null; }
function busySubmit(ctrl) {
  // 有待答的提問也算忙碌：方案／目標流程在等回答時不會進 S.running
  const ask = pendingAsk();
  const busy = !!(S.sid && (S.running.has(S.sid) || ask));
  if (!busy) return send(busyAction() !== 'now');   // 畫面以為沒在跑、其實還在跑時，照樣先排著，不會打斷；真的沒在跑就直接開始
  // 有 ask_user 在等：這一則就是那一題的回答。不用先點選項、也不會卡在排隊等一個永遠不會結束的回合
  const typed = input.value.trim();
  if (ask && typed) {
    input.value = ''; autosize(); draftFlush();
    answerAsk(ask.id, typed);
    return;
  }
  if (!typed && !S.attach.length && !(S.files || []).length) { if (!ctrl) steerNow(); return; }
  if (ctrl) return queueMsg();
  const a = busyAction();
  if (a === 'steer') return send(true);
  if (a === 'now') return send();
  if (a === 'interrupt') return redirectMsg();
  return queueMsg();
}
$('#steerBtn').onclick = () => send(true);
$('#queueBtn').onclick = () => queueMsg();
function busyText(l) {
  const m = busyMode();
  if (l === 'en') return ({ queue: 'Running · Enter queues · Esc stops', steer: 'Running · Enter adds after this step · Enter twice interrupts · Ctrl+Enter queues · Esc stops', now: 'Running · Enter interrupts this step · Ctrl+Enter queues · Esc stops', interrupt: 'Running · Enter redirects · Ctrl+Enter queues · Esc stops' })[m];
  return ({ queue: '執行中 · Enter 排隊 · Esc 停止', steer: '執行中 · Enter 這一步做完就插 · 再按一次立刻插 · Ctrl+Enter 排隊 · Esc 停止', now: '執行中 · Enter 立刻插 · Ctrl+Enter 排隊 · Esc 停止', interrupt: '執行中 · Enter 重新導向 · Ctrl+Enter 排隊 · Esc 停止' })[m];
}
function uiLang() { return localStorage.getItem('woof.lang') === 'en' ? 'en' : 'zh'; }
function slashDesc(c, d) { return uiLang() === 'en' ? (SLASH_EN[c] || d) : d; }
function applyLang(force) {
  const l = uiLang(), hint = $('#runHint');
  if (!force && input.dataset.lang === l) return;
  input.dataset.lang = l; input.placeholder = I18N[l].ph;
  if (hint) { hint.innerHTML = `<span class="spin"></span>${busyText(l)}`; delete hint.dataset.gap; }
}
document.addEventListener('click', (e) => {
  const bu = e.target.closest('[data-busy]');
  if (bu) { localStorage.setItem('woof.busy', bu.dataset.busy); $$('[data-busy]').forEach((x) => x.classList.toggle('on', x === bu)); applyLang(true); renderSendState(); return; }
  const b = e.target.closest('[data-lang]'); if (!b) return;
  localStorage.setItem('woof.lang', b.dataset.lang);
  $$('[data-lang]').forEach((x) => x.classList.toggle('on', x.dataset.lang === b.dataset.lang));
  applyLang(true); renderSlash(); i18nApply();
});

// ── 介面語言：選 English 時，把畫面上的介面中文換成 i18n_en.js 的對照；切回中文就還原。
// 對話內容、思考、使用者訊息、對話標題、程式碼、輸入框裡的字不翻。
// 工具說明也是介面上看得到的字，一樣要翻（.noi18n 是模型名稱這類不該翻的）
const I18N_SKIP = '.md, .bubble, .tx, pre, code, textarea, [contenteditable], #sessionList .t, .th .arg, .noi18n';
const I18N_ATTRS = ['title', 'placeholder', 'aria-label'];
const I18N_HAN = /[\u4e00-\u9fff]/;
const I18N_EN = window.WOOF_EN || {};
const I18N_PAT = Object.keys(I18N_EN).filter((k) => /\{\d+\}/.test(k))
  .sort((a, b) => b.replace(/\{\d+\}/g, '').length - a.replace(/\{\d+\}/g, '').length)
  .map((k) => {
    const ids = []; const src = k.split(/(\{\d+\})/).map((p) => { const m = /^\{(\d+)\}$/.exec(p); if (m) { ids.push(+m[1]); return '(.*?)'; } return p.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); }).join('');
    // 固定字太短的樣板（例如「{0} 次」），變動部分不能吃進中文，免得整句被誤套
    return { re: new RegExp('^' + src + '$', 's'), ids, en: I18N_EN[k], strict: k.replace(/\{\d+\}|\s/g, '').length < 5 };
  });
function i18nOne(t, depth) {
  let en = I18N_EN[t];
  if (en != null) return en;
  for (const p of I18N_PAT) {
    const m = p.re.exec(t); if (!m) continue;
    if (p.strict && m.slice(1).some((g) => I18N_HAN.test(g))) continue;
    const val = {}; let ok = true;
    p.ids.forEach((id, i) => {
      let g = m[i + 1];
      if (I18N_HAN.test(g)) {   // 變動部分本身也是介面字（例如「圖片」），一起翻；翻不了就換下一個樣板
        const sub = depth < 2 ? i18nOne(g.trim(), depth + 1) : null;
        if (sub == null) ok = false; else g = /^[A-Z][a-z]/.test(sub) && i + p.ids.length > 0 && !p.en.startsWith('{' + id + '}') ? sub[0].toLowerCase() + sub.slice(1) : sub;
      }
      val[id] = g;
    });
    if (!ok) continue;
    return p.en.replace(/\{(\d+)\}/g, (_, d) => val[d] ?? '');
  }
  // 「A · B · C」這種組起來的標籤：逐段翻，每段都翻得了（或本來就沒中文）才算
  for (const sep of [' · ', '・', ' / ', '/']) {
    if (!t.includes(sep)) continue;
    const parts = t.split(sep); let hit = false;
    const outp = parts.map((x) => { const y = x.trim(); if (!I18N_HAN.test(y)) return x; const r = depth < 2 ? i18nOne(y, depth + 1) : null; if (r == null) return null; hit = true; return x.replace(y, r); });
    if (hit && outp.every((x) => x != null)) return outp.join(sep);
  }
  return null;
}
function i18nText(s) {
  const t = s.replace(/\s+/g, ' ').trim();
  if (!t || !I18N_HAN.test(t)) return null;
  const en = i18nOne(t, 0);
  if (en == null) return null;
  const lead = /^\s*/.exec(s)[0], tail = /\s*$/.exec(s)[0];
  return lead + en + tail;
}
function i18nSkip(el) { return !el || (el.closest && el.closest(I18N_SKIP)); }
function i18nNode(n, en) {
  if (n.nodeType === 3) {
    const p = n.parentElement;
    if (!p || i18nSkip(p) || p.tagName === 'SCRIPT' || p.tagName === 'STYLE') return;
    if (en) {
      if (n.__en === n.data) return;
      const out = i18nText(n.data); if (out == null) return;
      if (p.tagName === 'OPTION' && !p.hasAttribute('value')) p.setAttribute('value', p.textContent);   // 選項的值保持原文，只換顯示的字
      n.__zh = n.data; n.__en = out; n.data = out;
    } else if (n.__zh != null && n.data === n.__en) { n.data = n.__zh; n.__zh = n.__en = null; }
    return;
  }
  if (n.nodeType !== 1 || i18nSkip(n)) return;
  for (const a of I18N_ATTRS) {
    if (!n.hasAttribute(a)) continue;
    const v = n.getAttribute(a), keep = 'data-zh-' + a;
    if (en) {
      if (n.getAttribute('data-en-' + a) === v) continue;
      const out = i18nText(v); if (out == null) continue;
      n.setAttribute(keep, v); n.setAttribute('data-en-' + a, out); n.setAttribute(a, out);
    } else if (n.hasAttribute(keep)) {
      if (n.getAttribute('data-en-' + a) === v) n.setAttribute(a, n.getAttribute(keep));
      n.removeAttribute(keep); n.removeAttribute('data-en-' + a);
    }
  }
}
function i18nTree(root, en) {
  if (!root) return;
  if (root.nodeType === 3) { i18nNode(root, en); return; }
  if (root.nodeType !== 1 || i18nSkip(root)) return;
  i18nNode(root, en);
  const w = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, {
    acceptNode: (x) => (x.nodeType === 1 && x.matches(I18N_SKIP)) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT,
  });
  for (let x = w.nextNode(); x; x = w.nextNode()) i18nNode(x, en);
}
const i18nObs = new MutationObserver((list) => {
  for (const m of list) {
    if (m.type === 'childList') m.addedNodes.forEach((x) => i18nTree(x, true));
    else if (m.type === 'characterData') i18nNode(m.target, true);
    else if (m.type === 'attributes') i18nNode(m.target, true);
  }
});
// 英文介面時，沒指定語系的日期時間改用英文格式（不然會出現「下午」）
for (const fn of ['toLocaleString', 'toLocaleDateString', 'toLocaleTimeString']) {
  const orig = Date.prototype[fn];
  Date.prototype[fn] = function (loc, opt) { return orig.call(this, loc === undefined && uiLang() === 'en' ? 'en-US' : loc, opt); };
}
function i18nApply() {
  const en = uiLang() === 'en';
  document.documentElement.lang = en ? 'en' : 'zh-Hant';
  i18nObs.disconnect();
  i18nTree(document.body, en);
  if (en) i18nObs.observe(document.body, { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: I18N_ATTRS });
}

// ---- 排隊訊息：整個任務做完依序送出。存一份在本機（IndexedDB，跟附件同一個），重新載入、重開 WOOF 都還在
function queueSave(sid) {
  const q = (S.queue[sid] || []).slice();
  if (q.length) attDb('readwrite', (st) => st.put(q, `q:${sid}`)); else attDb('readwrite', (st) => st.delete(`q:${sid}`));
}
async function queueRestore() {
  if (PANE2) return;
  for (const k of await attDb('readonly', (st) => st.getAllKeys()) || []) {
    if (!String(k).startsWith('q:')) continue;
    const sid = k.slice(2), s = S.sessions.find((x) => x.id === sid);
    const old = s && await attDb('readonly', (st) => st.get(k));
    if (!old || !old.length) continue;
    S.queue[sid] = [...old, ...(S.queue[sid] || [])];
    if ((s.engine_state || {}).interrupted) QUEUE_PAUSED.add(sid);   // 上次是中途斷掉的：不自己送，等你按送出或接著做完
  }
  renderQueue();
  while (!S.ws || S.ws.readyState !== 1) await new Promise((ok) => setTimeout(ok, 300));
  await refreshState().catch(() => {});
  resumeQueuedSends();
}
function queueMsg() {
  if (!S.sid) return;
  const text = input.value.trim();
  if (!text && !S.attach.length && !(S.files || []).length) return;
  if (filesNotReady()) return;
  (S.queue[S.sid] = S.queue[S.sid] || []).push({
    text: withFileRefs(text), draft: input.value, images: S.attach.slice(),
    files: upFilesOf(S.files), draftFiles: (S.files || []).slice(),
  });
  input.value = ''; S.attach = []; S.files = []; renderAttach(); autosize(); renderQueue(); draftFlush(); queueSave(S.sid);
}
function renderQueue() {
  const box = $('#queueBox'); if (!box) return;
  const q = (S.sid && S.queue[S.sid]) || [];
  const sq = (S.sid && S.srvQ[S.sid]) || [];
  box.hidden = !q.length && !sq.length;
  const run = isBusy(S.sid);
  const n = q.length + sq.length;
  // 內部通知（系統產生，不是你打的字）：標「內部」，只看不改；這一步結束後送進對話
  // 等這一步做完再插的話：右邊可以立刻插、放回輸入框改、刪掉
  const sqh = sq.map((it) => {
    if (it.qid) {
      return `<div class="qitem"><span class="qt" title="${esc(it.text || '')}">${esc(it.text || '（圖片）')}</span>`
        + `<span class="qhint">${it.now ? '馬上插進去' : run ? '這一步做完就插' : '還沒送出'}</span>`
        + (it.now ? '' : `<span class="btn" data-qnow title="${run ? '不等了，馬上插進去；正在跑的指令會轉到背景繼續跑（輸入框空的時候按 Enter 也可以）' : '現在送出'}">${run ? '立刻插' : '送出'}</span>`
          + (it.plain ? `<span class="ib" data-sedit="${it.qid}" title="編輯（放回輸入框）">${ico('edit')}</span>` : '')
          + `<span class="ib" data-sdel="${it.qid}" title="刪除">${ico('trash')}</span>`) + '</div>';
    }
    const first = (String(it.text || '').split(NL).find((l) => l.trim()) || '');
    return `<div class="qitem internal" title="${esc(it.text || '')}"><span class="itag">內部</span><span class="ilabel">${esc(INTERNAL_LABEL[it.internal] || it.internal)}</span><span class="qt">${esc(first)}</span><span class="qhint">這一步結束後送進對話</span></div>`;
  }).join('');
  box.innerHTML = n ? `<div class="qhd">${n} 個排隊中</div>` + sqh + q.map((it, i) => `<div class="qitem"><span class="qt" title="${esc(it.text || '')}">${esc(it.text || '（圖片）')}</span>`
    + `<span class="qhint">${run ? '整個任務做完才送' : QUEUE_PAUSED.has(S.sid) ? '還沒送出' : '馬上送出'}</span>`
    + `<span class="btn" data-qins="${i}" title="${run ? '改成這一步做完就插進去' : '現在送出'}">${run ? '改成插話' : '送出'}</span>`
    + `<span class="ib" data-qedit="${i}" title="編輯（放回輸入框）">${ico('edit')}</span>`
    + `<span class="ib" data-qdel="${i}" title="刪除">${ico('trash')}</span></div>`).join('') : '';
}
// 還沒插進去的話拿掉；要改就放回輸入框。剛好已經送進去就不動
async function softDrop(sid, qid, edit) {
  const it = (S.srvQ[sid] || []).find((x) => x.qid === qid); if (!it) return;
  const r = await api('POST', `/api/sessions/${sid}/steer_drop`, { qid });
  if (!r.ok) { notify('info', '這句已經送進去了'); return; }
  if (edit && S.sid === sid) { input.value = [input.value, it.text].filter(Boolean).join(NL + NL); autosize(); draftFlush(); input.focus(); }
}
$('#queueBox').addEventListener('click', (e) => {
  const sd = e.target.closest('[data-sdel]'), se = e.target.closest('[data-sedit]');
  if (e.target.closest('[data-qnow]')) { steerNow(); return; }
  if (sd || se) { softDrop(S.sid, sd ? sd.dataset.sdel : se.dataset.sedit, !!se).catch((err) => notify('error', '沒有改到', err.message)); return; }
  const sid = S.sid, q = (sid && S.queue[sid]) || [];
  const ins = e.target.closest('[data-qins]'), del = e.target.closest('[data-qdel]'), ed = e.target.closest('[data-qedit]');
  if (ed) {
    const it = q.splice(Number(ed.dataset.qedit), 1)[0];
    if (it) {
      input.value = [input.value, it.draft ?? it.text].filter(Boolean).join(NL + NL);
      S.attach = [...S.attach, ...(it.images || [])];
      S.files = [...(S.files || []), ...(it.draftFiles || it.files || [])];
      renderAttach(); autosize(); draftFlush(); input.focus();
    }
    renderQueue(); queueSave(sid);
    return;
  }
  if (ins) { sendQueued(sid, q[Number(ins.dataset.qins)]); return; }
  if (del) { q.splice(Number(del.dataset.qdel), 1); renderQueue(); queueSave(sid); }
});
const QUEUE_TIMERS = new Map(), QUEUE_PAUSED = new Set();
function sendQueued(sid, it) {
  const q = S.queue[sid];
  if (!it || !q || !q.includes(it)) return false;
  if (!wsSend({ type: 'send', session_id: sid, text: it.text, images: it.images || [], files: it.files || [], soft: true })) return false;
  q.splice(q.indexOf(it), 1); queueSave(sid);
  if (sid === S.sid) renderQueue();
  return true;
}
function drainQueue(sid) {
  if (!S.queue[sid]?.length || QUEUE_TIMERS.has(sid)) return;
  QUEUE_TIMERS.set(sid, setTimeout(() => {
    QUEUE_TIMERS.delete(sid);
    const it = S.queue[sid]?.[0];
    if (!it || isBusy(sid) || QUEUE_PAUSED.has(sid) || S.ws?.readyState !== 1) return;
    sendQueued(sid, it);
  }, 300));
}
function resumeQueuedSends() {
  // 重連時可能已錯過 run_end。只接續仍在本機排隊、對話已空閒的項目。
  for (const [sid, q] of Object.entries(S.queue)) {
    const session = S.sessions.find(s => s.id === sid);
    if (q?.length && session && !session.busy && !isBusy(sid) && !QUEUE_PAUSED.has(sid)) drainQueue(sid);
  }
}

// ---- 用量（今天／7 天／30 天／此對話）
S.usageRange = S.usageRange || 'today';
function usageCardHtml() {
  const r = S.usageRange;
  return `<div class="qcard usage-card"><div class="qtop"><div class="qhd"><b>用量</b><small>本機紀錄，依模型回報的用量統計</small></div></div>`
    + `<div class="qbody"><div class="seg useg">${[['today', '今天'], ['7d', '7 天'], ['30d', '30 天'], ['session', '此對話']].map(([k, l]) => `<b class="${r === k ? 'on' : ''}" data-urange="${k}">${l}</b>`).join('')}</div>`
    + `<div id="usageBox">讀取中…</div></div></div><div id="budgetBox"></div>`;
}
const BUDGET_ACT = { warn: '只提醒', pause: '暫停送出', fallback: '改用備用' };
const BUDGET_TIP = { warn: '超過時跳提醒，照常送出', pause: '超過時不送出，等隔天或下個月', fallback: '超過時改用「模型用途 → 備用模型」' };
const money = (v) => (v == null ? '' : v >= 100 ? '$' + Math.round(v).toLocaleString('en-US') : '$' + Number(v).toFixed(2));
let BUDGET = null;
function renderBudget(b) {
  const box = $('#budgetBox'); if (!box || !b) return;
  BUDGET = b;
  if (!b.enabled) { box.innerHTML = ''; return; }   // 在「設定 → 一般 → 花費與預算」開啟
  const head = '<div class="qtop"><div class="qhd"><b>花費與預算</b><small>依模型單價計算，沒填單價的不算</small></div></div>';
  const row = (name, spent, cap) => {
    const p = cap ? Math.min(100, Math.round(spent / cap * 100)) : 0;
    const cls = !cap ? '' : spent >= cap ? ' over' : spent >= cap * 0.8 ? ' near' : '';
    return `<div class="bgstat${cls}"><span class="bgn">${name}</span><b>${money(spent)}</b>`
      + `<small>${cap ? '／ ' + money(cap) : '不限'}</small><i class="bgbar"><i style="width:${p}%"></i></i></div>`;
  };
  const cap = (k, name) => `<label class="bgcap"><span>${name}</span><span class="bgin"><em>$</em><input data-bg="${k}" value="${b[k] || ''}" placeholder="不限" inputmode="decimal"></span></label>`;
  box.innerHTML = `<div class="qcard bgcard">${head}<div class="qbody">`
    + row('今天', b.today, b.daily) + row('本月', b.month, b.monthly)
    + `<div class="bgcaps">${cap('daily', '每日上限')}${cap('monthly', '每月上限')}</div>`
    + `<div class="bgact"><span>超過時</span><div class="seg">${Object.entries(BUDGET_ACT).map(([k, l]) => `<b class="${b.action === k ? 'on' : ''}" data-bgact="${k}" title="${BUDGET_TIP[k]}">${l}</b>`).join('')}</div></div>`
    + (b.over && b.over.length ? `<div class="bgover">${b.over.map(esc).join('<br>')}</div>` : '')
    + (b.action === 'fallback' && !b.fallback ? '<div class="bgnote">還沒設備用模型，超過時只會提醒</div>' : '')
    + '</div></div>';
}
async function saveBudget(patch) {
  const box = $('#budgetBox'); if (!box || !BUDGET) return;
  const body = { ...(patch || {}) };
  box.querySelectorAll('input[data-bg]').forEach((el) => { if (!(el.dataset.bg in (patch || {}))) body[el.dataset.bg] = el.value.trim(); });
  try {
    renderBudget(await api('POST', '/api/budget', body));
  } catch (e) { toast('預算沒存：' + e.message); }
}
document.addEventListener('change', (e) => { if (e.target.closest && e.target.closest('#budgetBox input[data-bg]')) saveBudget(); });
document.addEventListener('click', (e) => {
  if (!e.target.closest) return;
  const act = e.target.closest('#budgetBox [data-bgact]');
  if (act) saveBudget({ action: act.dataset.bgact });
});
function fmtCount(n) {
  const v = Number(n || 0);
  if (v < 1000) return String(Math.round(v));
  if (v < 1e6) return (v / 1000).toFixed(v < 1e4 ? 2 : 1).replace(/\.?0+$/, '') + 'K';
  if (v < 1e9) return (v / 1e6).toFixed(v < 1e7 ? 2 : 1).replace(/\.?0+$/, '') + 'M';
  return (v / 1e9).toFixed(2).replace(/\.?0+$/, '') + 'B';
}
async function loadUsage() {
  const box = $('#usageBox'); if (!box) return;
  const r = S.usageRange;
  if (r === 'session' && !S.sid) { box.innerHTML = '<div class="qempty">先開一個對話</div>'; return; }
  const q = r === 'session' ? `range=all&sid=${encodeURIComponent(S.sid)}` : `range=${r}`;
  let u;
  try { u = await api('GET', `/api/usage?${q}`); } catch (e) { box.innerHTML = `<div class="qempty">讀取失敗：${esc(e.message)}</div>`; return; }
  const f = (n) => Number(n || 0).toLocaleString('en-US');
  const k = (n) => fmtCount(n);
  const maxd = Math.max(1, ...u.daily.map((d) => d.input_tokens + d.output_tokens));
  const pct = (a, b) => (b > 0 ? Math.round(a / b * 100) : 0);
  const hit = u.input_tokens ? pct(u.cache_read, u.input_tokens) + '%' : '—';
  const thinking = (v) => !v.reasoning_calls ? '思考明細未提供' : `其中思考 ${f(v.reasoning_tokens)} tokens（${v.reasoning_calls}/${v.calls} 次有明細）`;
  renderBudget(u.budget);
  const costTip = (u.unpriced || []).length ? `沒填單價、沒算進去：${u.unpriced.map((x) => (modelOf(x) || {}).label || x).join('、')}` : '依模型單價計算';
  box.innerHTML = `<div class="uhead"><div class="uhero" title="${f(u.input_tokens + u.output_tokens)} tokens"><b>${k(u.input_tokens + u.output_tokens)}</b><small>tokens・${f(u.calls)} 次呼叫${u.cost ? `・<span title="${esc(costTip)}">約 ${money(u.cost)}</span>` : ''}</small></div>
      <div class="usplit"><span title="${f(u.input_tokens)}">輸入 <b>${k(u.input_tokens)}</b></span><span title="${f(u.output_tokens)}">輸出 <b>${k(u.output_tokens)}</b></span>`
    + `<span title="輸入裡有 ${f(u.cache_read)} tokens 是讀快取（便宜很多）">快取命中 <b>${hit}</b></span></div><div class="uthink" title="思考是輸出的子項，不另加總">${thinking(u)}</div></div>`
    + (u.daily.length > 1 ? `<div class="udays">${u.daily.map((d) => `<div class="uday" title="${esc(d.day)}：${f(d.input_tokens + d.output_tokens)} tokens・${f(d.calls)} 次"><span><i style="height:${Math.max(6, Math.round((d.input_tokens + d.output_tokens) / maxd * 100))}%"></i></span><small>${esc(d.day.slice(5).replace('-', '/'))}</small></div>`).join('')}</div>` : '')
    + (u.by_model.length ? `<div class="umodels">${u.by_model.map((m) => {
      const tot = m.input_tokens + m.output_tokens; const top = u.by_model[0].input_tokens + u.by_model[0].output_tokens;
      return `<div class="umrow" title="${esc((modelOf(m.model) || {}).label || m.model)} · 輸入 ${f(m.input_tokens)}（快取 ${pct(m.cache_read, m.input_tokens)}%）・輸出 ${f(m.output_tokens)} · ${thinking(m)}">
        <span class="uml">${esc((modelOf(m.model) || {}).label || m.model)}</span><span class="umn">${k(tot)}</span><span class="umc">${m.cost != null ? money(m.cost) : f(m.calls) + ' 次'}</span>
        <i class="umbar"><i style="width:${Math.max(2, Math.round(tot / Math.max(1, top) * 100))}%"></i></i></div>`;
    }).join('')}</div>`
      : '<div class="qempty">這個範圍還沒有用量紀錄</div>');
}

// ---- 插件範圍：單一對話關插件、套用模板
function scopeLabel(s) {
  const es = (s && s.engine_state) || {};
  if (es.template) { const t = (S.templates || []).find((x) => x.id === es.template); return t ? t.label : '模板'; }
  const off = (es.plugins_off || []).length;
  return off ? `插件 −${off}` : '插件';
}
function renderScopePill() {
  const t = $('#scopePillTxt'); if (!t) return;
  const s = cur(); t.textContent = s ? scopeLabel(s) : '插件';
  const p = $('#scopePill'); if (p) p.title = '這個對話能用哪些插件（' + (s ? scopeLabel(s) : '全部') + '）';
}
// ---- 設定：工具分區（依插件分組，每個工具一個開關；全域同一份停用清單）
const GPT_IMAGE_TOOL = 'image_generate_gpt';
const toolSwitchLabel = (name) => name === GPT_IMAGE_TOOL ? 'image_generate2-GPT' : name;
// 同一份工具目錄用在設定、外部 MCP 和上下文；分組只改顯示。
function mcpCatalogPanel(s) {
  if (!s || !s.enabled) return '';
  const c = s.catalog || {};
  const opts = visibleModels().filter(m => m.provider !== 'claude_cli' && !m.hidden && m.available !== false)
    .map(m => `<option value="${esc(m.id)}">${esc(m.vendor_label || m.vendor || '')} · ${esc(m.label || m.id)}</option>`).join('');
  const state = c.at ? `${c.changed ? '工具已變更，請重新整理' : '上次整理'} · ${esc(c.model)} · ${new Date(c.at*1000).toLocaleString()} · ${c.count} 個工具` : '尚未整理';
  const groups = Object.entries(c.groups || {}).map(([g,n]) => `<span class="tag">${esc(g)} ${esc(n)}</span>`).join('');
  return `<div class="mcp-catalog"><b>手動整理工具目錄</b><small>${state}</small>
    <div class="mcp-groups">${groups}</div><div class="mcp-pick"><select aria-label="選擇整理模型" ${c.busy?'disabled':''}><option value="">選擇整理模型</option>${opts}</select>
    <button class="btn sm" data-catalog="${esc(s.name)}" disabled>${c.busy?'整理中…':c.at?'重新整理目錄':'開始整理'}</button></div>
    <small>按下才會讀取這個服務的工具，分批把名稱、說明與參數名稱交給所選模型。只在本機儲存目錄，更新後也由你手動整理。</small></div>`;
}
function mcpDirectory(tools, row, servers) {
  const groups = new Map((servers || []).map(s => [s.name, { server:s, items:[] }]));
  for (const t of tools) {
    const key = t.mcp_server || 'MCP';
    if (!groups.has(key)) {
      if (servers) continue;
      groups.set(key, { items:[] });
    }
    if (groups.get(key).server?.enabled !== false) groups.get(key).items.push(t);
  }
  if (!groups.size) return '';
  const parts = [...groups].map(([key, {server:s, items}]) => {
    const status = !s ? '' : !s.enabled ? '已停用' : s.connected ? '已連線' : s.error || (s.mode === 'always' ? '下次對話連線' : '待命');
    const summary = `<summary><strong>${esc(key)}</strong>${s ? `<small>${esc(s.transport || '')}</small>` : ''}`
      + `<small class="mcp-count">${items.length ? `${items.filter(t => t.enabled).length} / ${items.length} 已啟用` : ''}</small>`
      + (s ? `<span class="tag${s.enabled && s.connected ? ' t-ok' : s.enabled && s.error ? ' t-ex' : ''}">${esc(status)}</span>` : '') + '</summary>';
    const mode = !s?.enabled ? 'off' : s.mode || 'lazy';
    const controls = s ? `<div class="mcp-actions"><select aria-label="${esc(key)} 連線模式" data-mcp-mode="${esc(key)}">
      ${[['lazy','按需連線'],['always','持續連線'],['off','停用']].map(([v,label])=>`<option value="${v}" ${mode===v?'selected':''}>${label}</option>`).join('')}
      </select><button class="btn sm" data-mcp-rm="${esc(key)}">移除</button></div>` : '';
    const sync = s?.enabled ? `<div class="mcp-sync"><button class="btn sm" data-mcp-sync="${esc(key)}">讀取工具清單</button><small>只連線更新本機清單，不使用模型。</small></div>` : '';
    const app = s?.enabled ? `<div class="mcp-app"><b>要先開的程式</b><small>有些服務要等另一個程式開著才能用。填好後，模型呼叫時發現沒開，WOOF 會自動開啟、等它就緒再執行；閒置 5 分鐘或關掉 WOOF 時，Blender 會先自動存檔再關閉，其他程式有沒存的檔案會先問你。你自己開的不會被關。留白就不自動開。</small>
      <div><input class="mono" data-app-cmd aria-label="${esc(key)} 要先開的程式" placeholder="完整路徑和參數，有空格用雙引號包起來" value="${esc(s.launch?.command || '')}"><input class="mono" data-app-port inputmode="numeric" maxlength="5" aria-label="${esc(key)} 連接埠" placeholder="連接埠" value="${esc(String(s.launch?.port || ''))}"><button class="btn sm" data-mcp-app="${esc(key)}">儲存</button></div></div>` : '';
    const body = items.map(t => {
      const card = s?.catalog?.cards?.[t.name];
      const info = card ? `<div class="mcp-cardline"><b>${esc(card.group)}</b> · ${esc(card.summary)}<small>${esc(card.keywords)}</small></div>` : '';
      return `<div class="mcp-item">${row(t)}${info}</div>`;
    }).join('');
    return `<div class="mcp-group" data-source="${esc(key)}"><details>${summary}${sync}${app}${mcpCatalogPanel(s)}${body || (s?.enabled === false ? '' : '<div class="mcp-hint">讀取清單後就能離線查詢。</div>')}</details>${controls}</div>`;
  });
  return `<div class="mcp-dir${servers ? ' mcp-manage' : ''}"><div class="mcp-find"><input type="search" aria-label="搜尋 MCP 伺服器或工具" placeholder="搜尋伺服器、工具或功能"><small>${parts.length} 個伺服器</small></div>${parts.join('')}<div class="mcp-hint" hidden>找不到相符的伺服器或工具</div></div>`;
}
function filterMcp(input) {
  const dir = input.closest('.mcp-dir');
  const q = input.value.trim().toLowerCase();
  let matched = 0;
  for (const group of dir.querySelectorAll('.mcp-group')) {
    const details = group.querySelector('details');
    const all = group.dataset.source.toLowerCase().includes(q);
    let hits = 0;
    for (const item of group.querySelectorAll('.mcp-item')) {
      item.hidden = !all && !item.textContent.toLowerCase().includes(q) && !(item.firstElementChild.dataset.desc || '').toLowerCase().includes(q);
      if (!item.hidden) hits++;
    }
    group.hidden = !all && !hits;
    if (!group.hidden) matched++;
    if (q) {
      if (!details.hasAttribute('data-was-open')) details.dataset.wasOpen = String(details.open);
      details.open = !!hits;
    } else if (details.hasAttribute('data-was-open')) {
      details.open = details.dataset.wasOpen === 'true';
      delete details.dataset.wasOpen;
    }
  }
  dir.lastElementChild.hidden = matched !== 0;
}
document.addEventListener('input', e => { if (e.target.matches('.mcp-find input')) filterMcp(e.target); });
function mcpView(box) {
  const q = box.querySelector('.mcp-find input')?.value || '';
  const open = new Set([...box.querySelectorAll('.mcp-group')].filter(g => {
    const d = g.querySelector('details');
    return d.dataset.wasOpen != null ? d.dataset.wasOpen === 'true' : d.open;
  }).map(g => g.dataset.source));
  return () => {
    for (const group of box.querySelectorAll('.mcp-group')) group.querySelector('details').open = open.has(group.dataset.source);
    const input = box.querySelector('.mcp-find input');
    if (q && input) { input.value = q; filterMcp(input); }
  };
}

function toolSettingRow(t) { return `<div class="trow${t.enabled ? '' : ' off'}"><button type="button" role="switch" aria-label="${esc(toolSwitchLabel(t.name))}" aria-checked="${!!t.enabled}" class="sw sm${t.enabled ? ' on' : ''}" data-tsw="${esc(t.name)}"></button><span class="tn"><code title="${esc(toolSwitchLabel(t.name))}">${esc(toolSwitchLabel(t.name))}</code><span class="ctx-tok" title="名稱＋說明＋參數結構的字元數；tok 為粗估">${(t.chars || 0).toLocaleString()} 字 ≈ ${(t.tokens_est || 0).toLocaleString()} tok</span></span><span class="d" title="${esc(t.description || '')}">${esc(t.description || '')}</span></div>`; }
async function renderToolsSet(box) {
  const restore = mcpView(box);
  if (!S.toolsAll) await loadToolsAll();
  const tools = S.toolsAll || [];
  if (!tools.length) { box.innerHTML = '<div class="blank">沒有工具（插件沒載入，或工具清單讀取失敗）</div>'; return; }
  const byP = {};
  for (const t of tools) (byP[t.plugin] = byP[t.plugin] || []).push(t);
  const onCount = tools.filter((t) => t.enabled).length;
  const onTok = tools.filter((t) => t.sent ?? t.enabled).reduce((a, t) => a + (t.tokens_est || 0), 0);
  box.innerHTML = `<div class="sk-top" data-f="tAll"><span>共 ${tools.length} 個工具，已啟用 ${onCount} 個，啟用中約 ${onTok.toLocaleString()} tokens</span>`
    + `<span class="grow"></span><button class="btn sm" data-tools="allon" title="只開啟一般工具">啟用一般工具</button><button class="btn sm" data-tools="alloff">全部停用</button></div>`
    + `<div class="pf-meta"><small>關掉一個工具只是模型不能呼叫它；系統提示裡的內容（記憶檔、使用者偏好等）照樣在，不會因此消失。</small></div>`
    + Object.keys(byP).sort().map((pl) => {
      const list = byP[pl];
      const n = list.filter((t) => t.enabled).length;
      if (pl === 'mcp_client') return `<div class="tgrp"><h4>外部 MCP<small>${n}/${list.length} 已啟用</small></h4>${mcpDirectory(list,toolSettingRow)}</div>`;
      return `<div class="tgrp"><h4>${esc(pl)}<small>${n}/${list.length} 已啟用</small></h4><div class="list">`
        + list.map(toolSettingRow).join('')
        + `</div></div>`;
    }).join('');
  restore();
  box.onclick = async (e) => {
    const bulk = e.target.closest('[data-tools]');
    if (bulk) {
      const on = bulk.dataset.tools === 'allon';
      try {
        S.toolsAll = await api('POST', '/api/tools', {
          disabled: on ? [] : (S.toolsAll || []).map((t) => t.name),
          ...(on ? {} : { gpt_image_enabled: false, computer_use_enabled: false }),
        });
        notify('ok', on ? '已啟用一般工具' : '已全部停用工具'); renderToolsSet(box);
      } catch (err) { notify('error', '切換失敗', err.message); }
      return;
    }
    const sw = e.target.closest('[data-tsw]');
    if (sw) await toggleToolGlobal(sw.dataset.tsw).then(() => renderToolsSet(box));
  };
}

// ---- 設定：Skills 分區（讀寫權限與資料夾在上，個別 skill 依分類勾選，預設全部關）
async function renderSkillsSet(box) {
  box.innerHTML = '<div class="blank">讀取中…</div>';
  let info;
  try { info = await api('GET', '/api/skills'); } catch (e) { box.innerHTML = `<div class="blank">讀取失敗：${esc(e.message)}</div>`; return; }
  if (!info.plugin_loaded) { box.innerHTML = '<div class="blank">Skills 插件沒有載入。請到「插件」啟用 skills。</div>'; return; }
  const ps = (S.plugins || []).find((x) => x.name === 'skills');
  const sv = (ps && ps.settings) || {};
  const on = new Set(info.enabled || []);
  const byCat = {};
  for (const s of info.skills) (byCat[s.category] = byCat[s.category] || []).push(s);
  const cats = Object.keys(byCat).sort();
  box.innerHTML = `<div class="sk-perm" data-f="skPerm">`
    + `<div class="trow"><span class="sk-l"><b>讀、寫</b><small>就是 skill_view、skill_write 兩個工具：在<span class="genp-doc" data-goset="tools">「設定 → 工具」</span>開關，單一對話用「上下文 → 本回合工具」。skill_view 關掉時，skill 清單也不放進提示詞。</small></span></div>`
    + `<div class="trow"><span class="sk-l"><b>讀取的外部資料夾</b><small>多個用 ; 分隔。留空＝只用 WOOF 自己的 data/skills，不讀任何外部技能庫。</small></span><input class="sk-dirs" value="${esc(sv.dirs || '')}" placeholder="留空＝不讀外部"><button class="btn sm" data-skdirs>套用資料夾</button></div>`    + `<div class="trow"><span class="sk-l"><b>寫入位置</b><small>skill_write 只能寫到這裡（相對 WOOF 資料夾），不碰別的技能庫；覆寫前先備份。</small></span><input class="sk-wdir" value="${esc(sv.write_dir || 'data/skills')}"><button class="btn sm" data-skwdir>套用</button></div>`

    + `</div>`
    + `<div class="sk-top" data-f="skList"><span>共 ${info.skills.length} 個 skill，已勾選 <b id="skCount">${on.size}</b> 個（預設全部關閉）</span><span class="grow"></span>`
    + `<button class="btn sm" data-skall="on">全部勾選</button><button class="btn sm" data-skall="off">全部取消</button></div>`
    + (info.skills.length ? '' : '<div class="blank">找不到任何 skill。外部技能庫要在上面填資料夾，或在 data/skills 建立。</div>')
    + cats.map((c) => {
      const list = byCat[c];
      const n = list.filter((s) => on.has(s.name)).length;
      return `<div class="tgrp" data-cat="${esc(c)}"><h4>${esc(c)}<small>${n}/${list.length} 已勾選</small>`
        + `<span class="grow"></span><button class="btn sm" data-skcat="${esc(c)}" data-skcatv="on">全選</button><button class="btn sm" data-skcat="${esc(c)}" data-skcatv="off">全取消</button></h4><div class="list">`
        + list.map((s) => `<div class="trow${on.has(s.name) ? '' : ' off'}"><span class="sw sm${on.has(s.name) ? ' on' : ''}" data-skname="${esc(s.name)}"></span><code>${esc(s.name)}</code><span class="d" title="${esc(s.path)}">${esc(s.description || '')}</span><small class="sk-src">${esc(s.source)}</small></div>`).join('')
        + `</div></div>`;
    }).join('');
  const save = async (names) => {
    try {
      const r = await api('PUT', '/api/skills/enabled', { enabled: names });
      notify('ok', `已勾選 ${r.enabled.length} 個 skill`);
    } catch (err) { notify('error', '儲存失敗', err.message); }
  };
  const current = () => [...box.querySelectorAll('[data-skname].on')].map((x) => x.dataset.skname);
  // 資料夾兩欄：改了就存（Enter 或離開欄位；按鈕也行）；後端整份覆寫，存完更新手上的設定，另一欄才不會被改回舊值
  const setDir = async (k) => {
    const el = box.querySelector(k === 'dirs' ? '.sk-dirs' : '.sk-wdir');
    const v = k === 'dirs' ? el.value : (el.value.trim() || 'data/skills');
    if ((sv[k] || (k === 'dirs' ? '' : 'data/skills')) === v) return;
    try { const r = await api('POST', '/api/plugins/skills', { settings: { [k]: v } }); Object.assign(sv, (r && r.settings) || { [k]: v }); }
    catch (err) { notify('error', '套用失敗', err.message); return; }
    if (ps) ps.settings = sv;
    notify('ok', k === 'dirs' ? '已套用資料夾' : '已套用寫入位置');
    if (k === 'dirs') renderSkillsSet(box);
  };
  box.onchange = (e) => { if (e.target.matches('.sk-dirs')) setDir('dirs'); else if (e.target.matches('.sk-wdir')) setDir('write_dir'); };
  box.onclick = async (e) => {
    const go = e.target.closest('[data-goset]');
    if (go) { openSettings(go.dataset.goset); return; }
    if (e.target.closest('[data-skwdir]')) { await setDir('write_dir'); return; }
    if (e.target.closest('[data-skdirs]')) { await setDir('dirs'); return; }
    const all = e.target.closest('[data-skall]');
    if (all) {
      const names = all.dataset.skall === 'on' ? info.skills.map((s) => s.name) : [];
      await save(names); return renderSkillsSet(box);
    }
    const cat = e.target.closest('[data-skcat]');
    if (cat) {
      const c = cat.dataset.skcat; const want = cat.dataset.skcatv === 'on';
      const inCat = info.skills.filter((s) => s.category === c).map((s) => s.name);
      const set = new Set(current());
      inCat.forEach((n) => (want ? set.add(n) : set.delete(n)));
      await save([...set]); return renderSkillsSet(box);
    }
    const sw = e.target.closest('[data-skname]');
    if (sw) {
      const name = sw.dataset.skname;
      const set = new Set(current());
      set.has(name) ? set.delete(name) : set.add(name);
      await save([...set]); return renderSkillsSet(box);
    }
  };
}

// ---- 系統提示詞：檢視、手動編輯、還原預設
function fmtDur(ms) { if (ms == null) return '—'; return ms >= 1000 ? (ms / 1000).toFixed(1) + ' 秒' : Math.round(ms) + ' 毫秒'; }
function costNow() {
  if (!S.sid) { notify('warn', '先開一個對話'); return; }
  S.usageRange = 'session'; setRight(true); openTab('paneKeys');
  $$('[data-urange]').forEach((x) => x.classList.toggle('on', x.dataset.urange === 'session'));
  loadUsage();
}

function sysNotify(title, body) {
  if (!('Notification' in window)) return;
  const show = () => { try { new Notification(`WOOF · ${title}`, { body }); } catch {} };
  if (Notification.permission === 'granted') show();
  else if (Notification.permission !== 'denied') Notification.requestPermission().then((p) => p === 'granted' && show()).catch(() => {});
}

// ------------------------------------------------------------------ 上下文面板：用量、統計、這個對話的總提示詞、壓縮
const CP = { sid: null, d: null, stats: null, draft: null };
// 本回合工具每一列的開關：只改這個對話。權限、插件、計畫模式擋掉的不能開（灰色、不能按）
function contextToolRow(t) { return `<div class="cp-tool" ${t.mcp_server ? `data-desc="${esc(t.description || '')}"` : ''} style="${t.enabled && !t.deferred ? '' : 'opacity:.55'}"><span title="${esc(toolSwitchLabel(t.name))}">${esc(toolSwitchLabel(t.name))}</span><b>${esc(t.plugin)}${t.drop_pending ? ' · 壓縮時關' : t.add_pending ? ' · 下次壓縮時打開' : t.session_on ? ' · 這個對話開著' : t.reason ? ' · ' + esc(t.reason) : ''}<em class="ctx-tok">${(t.chars || 0).toLocaleString()} 字 ≈ ${(t.tokens_est || 0).toLocaleString()} tok</em>${cpToolSw(t)}</b></div>`; }
function cpToolSw(t) {
  if (t.bridge) return '';
  const on = t.enabled && !t.drop_pending;
  const can = t.enabled || t.reason === '設定中停用' || t.session_off;
  const pend = t.drop_pending || t.add_pending;
  const tip = t.drop_pending ? '下次壓縮時關；按一下取消' : t.add_pending ? '下次壓縮時打開；按一下取消'
    : !can ? `${t.reason}，要到對應的設定改` : on ? '這個對話關掉' : '這個對話打開';
  const act = !can ? 'noop' : t.drop_pending ? 'toolKeep' : t.add_pending ? 'toolUnadd' : on ? 'toolOff' : 'toolOn';
  return `<span class="sw sm cp-sw${on || t.add_pending ? ' on' : ''}${pend ? ' pend' : ''}${can ? '' : ' dis'}" data-cp="${act}" data-tn="${esc(t.name)}" title="${esc(tip)}"></span>`;
}
async function loadCtxData() {
  const [d, st] = await Promise.all([api('GET', `/api/sessions/${S.sid}/prompt`), api('GET', `/api/sessions/${S.sid}/stats`)]);
  CP.d = d; CP.stats = st; CP.sid = S.sid;
}
async function openCtxPanel(focus) {
  if (!await ensureSession()) return;
  const p = $('#ctxPanel');
  if (!focus && p.classList.contains('on')) { closeCtxPanel(); return; }
  CP.draft = null;
  p.classList.add('on');
  p.innerHTML = '<div class="qempty">讀取中…</div>';
  try { await loadCtxData(); } catch (e) { p.innerHTML = `<div class="errbox">讀取失敗：${esc(e.message)}</div>`; return; }
  renderCtxPanel();
  if (focus === 'prompt') $('#cpPrompt', p)?.focus();
}
function closeCtxPanel() { $('#ctxPanel').classList.remove('on'); }
async function refreshCtxPanel() {
  if (!$('#ctxPanel').classList.contains('on') || !S.sid) return;
  try { await loadCtxData(); renderCtxPanel(); } catch (e) { notify('error', '上下文面板更新失敗', e.message); }
}
function cachePct(part, total) {
  const pct = part * 100 / total;
  if (pct < 100 && pct >= 99.95) return '>99.9%';
  if (pct > 0 && pct < 0.05) return '<0.1%';
  return `${+pct.toFixed(1)}%`;
}
function cachePanel(u) {
  if (!u?.input_tokens || u.estimated || u.cache_read == null || u.cache_read < 0 || u.cache_read > u.input_tokens) return '';
  const r = u.cache_reuse || {};
  const cells = [['本步輸入', u.input_tokens], ['快取讀取', u.cache_read], ['本步命中', cachePct(u.cache_read, u.input_tokens)]];
  if (r.previous) cells.push(['舊輸入重用', cachePct(r.reused, r.previous)], ['新增輸入', r.added], ['舊輸入未重用', r.missed]);
  const why = { model_changed: '模型變更', prompt_cache_key_changed: '快取鍵變更', tools_changed: '工具變更',
    text_format_changed: '輸出格式變更', reasoning_effort_changed: '思考強度變更', verbosity_changed: '回答詳略變更',
    context_compacted: '上下文已壓縮', input_changed: '輸入內容變更', service_tier_changed: '服務等級變更' }[r.official_reason];
  const official = { cache_hit: 'OpenAI：可重用的部分已命中', cache_miss: 'OpenAI 比對可重用部分：有未命中',
    unavailable: 'OpenAI：暫時無法判定', comparison_response_not_found: 'OpenAI：找不到上一步的比對紀錄' }[r.official];
  return `<div class="cp-sec"><div class="cp-sh"><b>最近一步的快取</b><span class="muted">tokens</span></div>`
    + `<div class="cp-stats">${cells.map(([k, v]) => `<div><span>${k}</span><b>${esc(v.toLocaleString())}</b></div>`).join('')}</div>`
    + `<small class="cp-note">${r.previous ? '下排由 WOOF 依上一步的全部輸入估算。新增內容會拉低本步命中率，但不算舊輸入失效。' : '等有兩步可比較的用量，再估算舊輸入重用。'}</small>`
    + (official ? `<small class="cp-note">${esc(official)}${why ? ' · ' + esc(why) : ''}${r.official_missed != null ? ` · 約 ${esc(r.official_missed.toLocaleString())} tokens 未命中` : ''}</small>` : '') + '</div>';
}
function summaryPanel(sm) {
  const sumTxt = sm && sm.text
    ? `已摘要 ${sm.text.length.toLocaleString()} 字，涵蓋到訊息 #${sm.through}（${new Date(sm.at * 1000).toLocaleString()}）。原始訊息都還在，只是送給模型時改用摘要。`
    : '還沒壓縮。內容變長時會自動壓縮，也可以按下面的「立即壓縮」。';
  const cpSum = sm && sm.text ? sm.text : '';
  return `<div class="cp-sh"><b>壓縮</b>${cpSum ? '<button class="btn sm" data-cp="editSummary">編輯摘要</button>' : ''}</div>
    <small class="cp-note">${esc(sumTxt)}</small>
    ${cpSum ? `<details class="cp-sum"><summary>看摘要內容</summary>${md(cpSum).outerHTML}</details>` : ''}
    ${sm?.pending_text ? `<details class="cp-sum"><summary>下次壓縮套用的版本</summary>${md(sm.pending_text).outerHTML}</details>
      <small class="cp-note">修改已儲存，壓縮完成前仍使用目前的摘要。</small>` : ''}
    <div class="cp-btns">${sm?.pending_text ? '<button class="btn" data-cp="cancelSummary">取消待套用修改</button>' : ''}
      <button class="btn" data-cp="compact">立即壓縮</button></div>`;
}
async function editSummary(cancelPending = false) {
  const sid = S.sid, sm = cur()?.engine_state?.summary;
  if (!sm?.text || CP.sid !== sid) return;
  const version = [sm.at ?? null, sm.through ?? null, sm.revision ?? null];
  const save = (when, text) => api('PUT', `/api/sessions/${sid}/summary`, { version, when, text });
  let action;
  if (cancelPending) {
    if (!await confirmBox('取消待套用修改', '捨棄等待壓縮的版本，繼續使用目前的摘要？', { ok: '捨棄修改', danger: true })) return;
    try { await save('cancel'); action = 'cancel'; }
    catch (err) { notify('error', '取消失敗', err.message); return; }
  } else {
    action = await modal({
      title: '編輯摘要', wide: true, ok: '儲存',
      desc: sm.pending_text ? '正在編輯等待壓縮的版本。原始對話保留。' : '只改這個對話的摘要，原始訊息和附上的原話都保留。',
      body: `<textarea id="summaryEdit" class="pr-ta" spellcheck="false" aria-label="摘要正文"></textarea>
        <div class="summary-choices">
          <label><input type="radio" name="summaryWhen" value="compress" checked><span><b>下次壓縮再套用</b><small>沿用目前快取。壓縮時把手改稿接在對話最後，讓模型以它為準整理。</small></span></label>
          <label><input type="radio" name="summaryWhen" value="compact"><span><b>現在壓縮並套用</b><small>現在就用手改稿壓縮，沿用原本的快取。若這次沒有壓縮，修改會留到下次。</small></span></label>
          <label><input type="radio" name="summaryWhen" value="now"><span><b>立即套用，不壓縮</b><small>直接換成你寫的內容。下一次送出時，從摘要開始的快取要重算。</small></span></label>
        </div><div class="errbox" role="alert" hidden></div>`,
      onOpen(m) {
        const ta = $('#summaryEdit', m);
        ta.value = sm.pending_text ?? sm.text;
        requestAnimationFrame(() => { ta.setSelectionRange(0, 0); ta.scrollTop = 0; });
      },
      async onOk(m) {
        const text = $('#summaryEdit', m).value, mode = $('input[name="summaryWhen"]:checked', m).value;
        const error = $('.errbox', m);
        try {
          if (!text.trim()) throw Error('請填寫摘要正文');
          if (text === sm.text) throw Error('摘要內容和目前使用的相同');
          await save(mode === 'compact' ? 'compress' : mode, text);
          return mode;
        } catch (err) { error.textContent = err.message; error.hidden = false; error.scrollIntoView({ block: 'nearest' }); return false; }
      },
    });
    if (!action) return;
  }
  notify('ok', action === 'now' ? '已套用手改摘要，下一次送出時重算快取' : action === 'cancel' ? '已取消待套用修改' : '修改已儲存，壓縮時套用');
  if (action === 'compact') await compactNow(sid);
  await loadSessions().catch(() => {});
  if (S.sid === sid) { renderChat(); renderMeter(); await refreshCtxPanel(); }
}
function renderCtxPanel() {
  const p = $('#ctxPanel');
  if (!p.classList.contains('on') || !CP.d || CP.sid !== S.sid) return;
  const restoreMcp = p.dataset.mcpSid === S.sid ? mcpView(p) : null;
  p.dataset.mcpSid = S.sid;
  const d = CP.d, st = CP.stats || {}, u = st.usage || {};
  const usage = currentUsage(), m = selectedModel();
  const win = winOf(usage, m);
  const used = ctxUsed(usage);
  const pct = win ? Math.min(100, used / win * 100) : 0;
  const isOv = d.override !== null && d.override !== undefined;
  const partsAll = d.parts || [];
  const base = partsAll.length ? partsAll[0].text : (d.effective || '');
  const partsList = partsAll.slice(1);
  // 字數估的 token 照這個對話的模型實際算法校正（壓縮時量到的比例；Claude 約是估計的 1.6 倍）
  const tokK = Number(((cur() || {}).engine_state || {}).tok_k) || 1;
  const tools = (d.tools || []).map((t) => ({ ...t, tokens_est: Math.round((t.tokens_est || 0) * tokK) }));
  const onTools = tools.filter((t) => t.sent ?? (t.enabled && !t.deferred)).length;
  const nDefer = tools.filter((t) => t.deferred).length;
  const fz = d.frozen;
  const auxRows = d.aux || [];
  const gi = d.gpt_image || { limit: 0, used: 0, remaining: 0, refs: 2 };
  const AUX_NAMES = { fallback: '備用模型', vision: '看圖（VIS）', compact: '壓縮', subagent: '子代理', review: '自動審核' };
  const draft = CP.draft ?? base;
  const sm = ((cur() || {}).engine_state || {}).summary;
  const tm = st.timing || {};
  const cells = [
    ['回合', st.turns ?? '—'],
    ['模型呼叫', st.model_calls ?? '—'],
    ['工具呼叫', `${st.tool_calls ?? '—'}${st.tool_errors ? `（失敗 ${st.tool_errors}）` : ''}`],
    ['輸入 tokens', (u.input_tokens || 0).toLocaleString()],
    ['輸出 tokens', (u.output_tokens || 0).toLocaleString()],
    ['快取讀取', (u.cache_read || 0).toLocaleString()],
    ['累計快取命中', u.input_tokens ? Math.round((u.cache_read || 0) / u.input_tokens * 100) + '%' : '—'],
  ];
  p.innerHTML = `<div class="cp-head"><b>上下文</b><span class="cp-x" data-cp="close" title="關閉">${ico('x')}</span></div>
    <div class="cp-use"><div class="cp-bar"><i style="width:${pct.toFixed(1)}%"></i></div>
      <small>${used.toLocaleString()} / ${win ? win.toLocaleString() : '—'} tokens${win ? `（${pct.toFixed(1)}%）` : ''}</small></div>
    <div class="cp-stats">${cells.map(([k, v]) => `<div><span>${k}</span><b>${esc(String(v))}</b></div>`).join('')}</div>
    <div id="cpCache">${cachePanel(usage)}</div>
    <div class="cp-sec">
      <div class="cp-sh"><b>上下文上限（這個對話）</b><span class="pr-badge${sessWin() ? ' ov' : ''}">${sessWin() ? '這個對話自訂' : '照設定'}</span></div>
      <small class="cp-note">只改這個對話：壓縮門檻和用量圈都照這個數字算。留空或 0＝照「設定 → 上下文壓縮」（目前 ${S.ctxCap ? Number(S.ctxCap).toLocaleString() + ' token' : '照模型'}）。比模型本身的上下文（${Number(m && m.context_window) ? Number(m.context_window).toLocaleString() : '—'}）大時以模型為準。調小後，下一次送出前超過門檻就先壓縮。${S.ctxOn === false ? '<b>壓縮插件目前關閉，這個設定不會生效。</b>' : ''}</small>
      <div class="cp-win"><input id="cpWin" type="number" min="0" step="1000" placeholder="0＝照設定" value="${sessWin() || ''}"><span>token</span>
        <span class="btn" data-cp="winReset">照設定</span><span class="btn primary" data-cp="winSave">套用</span></div>
    </div>
    <div class="cp-sec">
      <div class="cp-sh"><b>每張圖最多幾 token（這個對話）</b><span class="pr-badge${sessImgTok() ? ' ov' : ''}">${sessImgTok() ? '這個對話自訂' : '照設定'}</span></div>
      <small class="cp-note">只改這個對話：你貼的圖、工具附的圖送出前都縮到這個量以內（200 到 4784）。留空或 0＝照「設定 → 上下文壓縮 → 圖片」（目前 ${globalImgTok().toLocaleString()}）。從下一次送出起生效；你貼過的圖會改用新大小，快取重算一次。</small>
      <div class="cp-win"><input id="cpImgTok" type="number" min="0" max="4784" step="100" placeholder="0＝照設定" value="${sessImgTok() || ''}"><span>token</span>
        <span class="btn" data-cp="imgReset">照設定</span><span class="btn primary" data-cp="imgSave">套用</span></div>
    </div>
    <div class="cp-sec">
      <div class="cp-sh"><b>基礎提示詞</b><span class="pr-badge ${isOv ? 'ov' : ''}">${isOv ? '已手動覆寫' : '使用預設'}</span></div>
      <small class="cp-note">只取代這個對話的「基礎提示詞」，插件片段（記憶、專案指示、技能、MCP）照常加入。存了從下一則訊息起生效，但系統提示詞在最前面，<b>改它會讓這個對話的快取整段重算一次</b>（之後照常命中）。只是想補一句要求，直接在對話裡講比較省。</small>
      <textarea id="cpPrompt" class="pr-ta" spellcheck="false">${esc(draft)}</textarea>
      <div class="cp-btns"><span class="btn" data-cp="reset">還原預設</span><span class="btn primary" data-cp="save">儲存覆寫</span></div>
    </div>
    <div class="cp-sec">
      <div class="cp-sh"><b>其他系統片段</b><span class="pr-badge">${partsList.length} 段，唯讀</span></div>
      <small class="cp-note">這些是送給模型的系統提示詞其餘部分，依插件組成，每段標明來源。</small>
      ${fz ? `<small class="cp-note">這個對話的系統提示詞在 ${new Date(fz.at * 1000).toLocaleString()} 固定下來，之後每回合送同一份，模型的前綴快取才會一直有效。${fz.stale ? '<b>系統提示詞的內容有更新（記憶、Skills、專案指示），還沒放進這個對話的固定版本</b>：會在下次壓縮或開新對話時套用，也可以現在套用（下一則訊息要重新計算一次全部內容）。' : '改基礎提示詞、計畫模式會重組（快取重算一次）；中途改權限不重組，只在下一則訊息最後附一段說明，快取不受影響；記憶、Skills、專案指示的變動等下次壓縮或新對話才套用。'}</small>
      ${fz.stale ? '<div class="cp-btns"><span class="btn" data-cp="refreshPrompt">立即套用新的提示詞</span></div>' : ''}` : ''}
      ${partsList.map((x) => `<details class="cp-def"><summary>${esc(x.source)}<small>　${x.text.length.toLocaleString()} 字</small></summary><pre class="pr-pre">${esc(x.text)}</pre></details>`).join('')}
    </div>
    <div class="cp-sec">
      <div class="cp-sh"><b>重點便條</b><span class="pr-badge">${d.focus ? '最近一次：第 ' + d.focus.step + ' 步' : '還沒附過'}</span></div>
      <small class="cp-note">預設關閉（插件「focus」）。打開後只在上下文剛壓縮完的下一次請求，於最後面補一次待辦進度、權限、最近出錯、改過的檔；不存進對話。有些模型看到它會把同一件事重想一遍，長任務原地打轉時請保持關閉。</small>
      ${d.focus ? `<pre class="pr-pre">${esc(d.focus.text)}</pre>` : ''}
      ${d.told && d.told.seq ? `<small class="cp-note">這個對話已附過 ${d.told.seq} 次設定變更，最近一次在 ${new Date(d.told.at * 1000).toLocaleString()}。</small>` : ''}
    </div>
    <div class="cp-sec">
      <div class="cp-sh"><b>本回合工具</b><span class="pr-badge">${onTools} / ${tools.length} 個會送出${nDefer ? `・${nDefer} 個延遲載入` : ''}・約 ${tools.filter((t) => t.sent ?? t.enabled).reduce((a, t) => a + (t.tokens_est || 0), 0).toLocaleString()} tokens</span></div>
      <small class="cp-note">模型這一回合真正看得到的工具。灰色的是被排除，後面寫原因。每個工具的「字元」是名稱、說明與參數結構的 JSON 長度；tok 是粗估（英文約 4 字元 1 token，中文約 1.5 字元 1 token），實際計費以模型回報為準。</small>
      <small class="cp-note">右邊的開關只改這個對話，新對話照「設定 → 工具」。工具清單在快取最前面，選「現在」會在下一則重算整段對話；選「下次壓縮」會先保留目前的清單。權限、插件、計畫模式擋掉的不能在這裡開。</small>
      ${tools.filter(t => !t.mcp_server).map(contextToolRow).join('') + mcpDirectory(tools.filter(t => t.mcp_server),contextToolRow) || '<small class="cp-note">沒有任何工具。</small>'}
    </div>
    <div class="cp-sec">
      <div class="cp-sh"><b>GPT 生圖上限（這個對話）</b><span class="pr-badge${gi.limit ? ' ov' : ''}">${gi.limit ? `${gi.used} / ${gi.limit} 張（剩 ${gi.remaining}）` : `已生 ${gi.used} 張`}</span></div>
      <small class="cp-note">只算這個對話成功生出的 GPT 圖（image_generate2-GPT）。留空或 0＝不限制；改數字只改總上限，已生的張數照算：例如上限 30 已生完，改成 35 只能再生 5 張。</small>
      <div class="cp-win"><input id="cpGptImgLimit" type="number" min="0" step="1" placeholder="0＝不限制" value="${gi.limit || ''}"><span>張</span>
        <span class="btn" data-cp="gptImgReset">不限制</span><span class="btn primary" data-cp="gptImgSave">套用</span></div>
      <small class="cp-note" style="display:block;margin-top:14px">每張圖最多附幾張參考圖。附越多越花額度，預設 2 張，0＝不附，最多 16 張。馬上生效，不影響快取。</small>
      <div class="cp-win"><input id="cpGptImgRefs" type="number" min="0" max="16" step="1" placeholder="預設 2" value="${gi.refs ?? 2}"><span>張</span>
        <span class="btn" data-cp="gptRefReset">恢復預設</span><span class="btn primary" data-cp="gptRefSave">套用</span></div>
    </div>
    <div class="cp-sec">
      <div class="cp-sh"><b>輔助模型與搜尋</b></div>
      <small class="cp-note">看圖（VIS）、壓縮、子代理、備用模型用哪個模型。在設定頁的「輔助模型」改。</small>
      ${auxRows.map((a) => `<div class="cp-tool"><span>${esc(AUX_NAMES[a.task] || a.task)}</span><b>${esc(a.label)}</b></div>`).join('')}
      <div class="cp-tool"><span>網路搜尋（WEB）順序</span><b>${esc(d.web_order || '預設：Firecrawl 免 key → Tavily 免 key → Firecrawl → Tavily')}</b></div>
      <div class="cp-btns"><span class="btn" data-cp="aux">改輔助模型</span><span class="btn" data-cp="webset">改搜尋順序</span></div>
    </div>
    <div class="cp-sec">
      <div class="cp-sh"><b>耗時</b></div>
      <div class="cp-stats">
        <div><span>首字延遲（平均）</span><b>${fmtDur(tm.avg_ttft_ms)}</b></div>
        <div><span>模型耗時（平均）</span><b>${fmtDur(tm.avg_model_ms)}</b></div>
        <div><span>工具耗時（總）</span><b>${fmtDur(tm.tool_ms_total)}</b></div>
      </div>
      ${(tm.tools || []).length ? (tm.tools || []).slice(0, 8).map((t) => `<div class="cp-tool"><span>${esc(toolSwitchLabel(t.name))}</span><b>${t.calls} 次 · 平均 ${fmtDur(t.avg_ms)}${t.errors ? ` · 失敗 ${t.errors}` : ''}</b></div>`).join('') : '<small class="cp-note">還沒有工具呼叫。</small>'}
    </div>
    <div class="cp-sec" id="cpSummary">${summaryPanel(sm)}</div>`;
  restoreMcp?.();
}
$('#ctxPanel').addEventListener('input', (e) => { if (e.target.id === 'cpPrompt') CP.draft = e.target.value; });
$('#ctxPanel').addEventListener('click', async (e) => {
  const b = e.target.closest('[data-cp]'); if (!b || !S.sid) return;
  const k = b.dataset.cp;
  if (k === 'close') { closeCtxPanel(); return; }
  if (k === 'aux') { closeCtxPanel(); openSettings('aux'); return; }
  if (k === 'webset') { closeCtxPanel(); showView('plug'); return; }
  if (k === 'editSummary' || k === 'cancelSummary') { await editSummary(k === 'cancelSummary'); return; }
  if (k === 'compact') { await compactNow(); await refreshCtxPanel(); return; }
  if (k === 'winSave' || k === 'winReset') {
    const sid = S.sid, v = k === 'winReset' ? 0 : Math.max(0, Math.round(Number($('#cpWin').value) || 0));
    try {
      const r = await api('POST', `/api/sessions/${sid}/ctx_window`, { window: v });
      const s = S.sessions.find((x) => x.id === sid);
      if (s) { s.engine_state = { ...(s.engine_state || {}) }; if (r.window) s.engine_state.ctx_window = r.window; else delete s.engine_state.ctx_window; }
      notify('ok', r.window ? `這個對話的上下文上限：${Number(r.effective || r.window).toLocaleString()} token` : '這個對話改回照設定');
      renderMeter(); renderCtxPanel();
    } catch (err) { notify('error', '設定失敗', err.message); }
    return;
  }
  if (k === 'imgSave' || k === 'imgReset') {
    const sid = S.sid, v = k === 'imgReset' ? 0 : Math.max(0, Math.round(Number($('#cpImgTok').value) || 0));
    try {
      const r = await api('POST', `/api/sessions/${sid}/img_tok`, { tok: v });
      const s = S.sessions.find((x) => x.id === sid);
      if (s) { s.engine_state = { ...(s.engine_state || {}) }; if (r.tok) s.engine_state.img_tok = r.tok; else delete s.engine_state.img_tok; }
      notify('ok', r.tok ? `這個對話每張圖最多 ${r.tok.toLocaleString()} token` : '這個對話的圖片改回照設定');
      renderCtxPanel();
    } catch (err) { notify('error', '設定失敗', err.message); }
    return;
  }
  if (k === 'gptImgSave' || k === 'gptImgReset') {
    const sid = S.sid, v = k === 'gptImgReset' ? 0 : Math.max(0, Math.round(Number($('#cpGptImgLimit').value) || 0));
    try {
      const r = await api('POST', `/api/sessions/${sid}/gpt_image_limit`, { limit: v });
      if (CP.d && CP.sid === sid) CP.d.gpt_image = { ...CP.d.gpt_image, limit: r.limit, used: r.used, remaining: r.remaining };
      const s = S.sessions.find((x) => x.id === sid);
      if (s) { s.engine_state = { ...(s.engine_state || {}) }; if (r.limit) s.engine_state.gpt_image_limit = r.limit; else delete s.engine_state.gpt_image_limit; }
      notify('ok', r.limit ? `這個對話的 GPT 生圖上限：${r.limit} 張（已生 ${r.used} 張，剩 ${r.remaining} 張）` : `這個對話的 GPT 生圖不限制（已生 ${r.used} 張）`);
      renderCtxPanel();
    } catch (err) { notify('error', '設定失敗', err.message); }
    return;
  }
  if (k === 'gptRefSave' || k === 'gptRefReset') {
    const sid = S.sid, raw = $('#cpGptImgRefs').value.trim();
    try {
      const r = await api('POST', `/api/sessions/${sid}/gpt_image_refs`, { limit: k === 'gptRefReset' || raw === '' ? null : Number(raw) });
      if (CP.d && CP.sid === sid) CP.d.gpt_image = { ...CP.d.gpt_image, refs: r.refs };
      notify('ok', r.refs ? `這個對話每張圖最多附 ${r.refs} 張參考圖` : '這個對話的 GPT 生圖不附參考圖');
      renderCtxPanel();
    } catch (err) { notify('error', '設定失敗', err.message); }
    return;
  }
  if (k === 'noop') { notify('info', b.title || '這個工具不能在這裡開'); return; }
  if (['toolOff', 'toolOn', 'toolKeep', 'toolUnadd'].includes(k)) {
    const name = b.dataset.tn, sid = S.sid;
    const on = k === 'toolOn' || k === 'toolKeep';
    const verb = on ? '打開' : '關閉';
    let when = k === 'toolUnadd' ? 'unadd' : 'keep';
    if (k === 'toolOff' || k === 'toolOn') {
      const n = ctxUsed(currentUsage()) || 0;
      const cost = n ? `約 ${n.toLocaleString()} tokens` : '整段對話';
      const bridge = on && CP.d?.tools?.some(t => t.name === 'tool_call' && t.bridge && t.sent !== false);
      const choice = await modal({
        title: `${verb} ${name}`,
        desc: `現在${verb}會換掉工具清單，下一則要重算${cost}。等下次壓縮再${verb}，就能沿用目前的快取。`
          + (bridge ? '等待期間可透過 tool_call 使用。' : ''),
        ok: `下次壓縮時${verb}`,
        extra: `<span class="btn" data-x="now">現在${verb}（重算）</span>`,
        onOpen: (m, finish) => m.addEventListener('click', (e) => { if (e.target.closest('[data-x="now"]')) finish('now'); }),
      });
      if (!choice || S.sid !== sid) return;
      when = choice === 'now' ? 'now' : 'compress';
    }
    try {
      await api('POST', `/api/sessions/${sid}/tools`, { name, on, when });
      const msg = when === 'now' ? `已${verb} ${name}` : when === 'compress' ? `下次壓縮時${verb} ${name}` : `已取消變更 ${name}`;
      notify('ok', msg);
      if (S.sid === sid) await refreshCtxPanel();
    } catch (err) { notify('error', '改不了', err.message); }
    return;
  }
  if (k === 'refreshPrompt') {
    try { await api('DELETE', `/api/sessions/${S.sid}/prompt-snapshot`); notify('ok', '下一則訊息起套用新的系統提示詞'); await refreshCtxPanel(); }
    catch (err) { notify('error', '套用失敗', err.message); }
    return;
  }
  if (k === 'reset') {
    try { await api('PUT', `/api/sessions/${S.sid}/prompt`, { text: '' }); CP.draft = null; notify('ok', '已還原為預設組合'); await refreshCtxPanel(); }
    catch (err) { notify('error', '還原失敗', err.message); }
    return;
  }
  if (k === 'save') {
    const t = $('#cpPrompt').value;
    try {
      if (t.trim() === (CP.d.default || '').trim()) { await api('PUT', `/api/sessions/${S.sid}/prompt`, { text: '' }); notify('ok', '與預設相同，已清除覆寫'); }
      else { await api('PUT', `/api/sessions/${S.sid}/prompt`, { text: t }); notify('ok', '已儲存提示詞覆寫', '下一則訊息起生效；這個對話的快取會重算一次'); }
      CP.draft = null; await refreshCtxPanel();
    } catch (err) { notify('error', '儲存失敗', err.message); }
  }
});
document.addEventListener('mousedown', (e) => {
  const p = $('#ctxPanel');
  if (p.classList.contains('on') && !e.target.closest('#ctxPanel,#meter')) closeCtxPanel();
});
document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && $('#ctxPanel').classList.contains('on')) closeCtxPanel(); });
$('#meter').onclick = () => openCtxPanel();

async function openScopeModal() {
  if (!await ensureSession()) return;
  let tv, tools, ps;
  try { [tv, tools, ps] = await Promise.all([api('GET', '/api/templates'), api('GET', '/api/tools'), api('GET', '/api/presets')]); }
  catch (e) { notify('error', '讀不到插件資料', e.message); return; }
  S.templates = tv.templates || [];
  const presets = ps.presets || [];
  const es = (cur() || {}).engine_state || {};
  const off = new Set(es.plugins_off || []);
  const byP = {};
  for (const t of tools) (byP[t.plugin] = byP[t.plugin] || []).push(t);
  const plugins = Object.keys(byP).sort();
  const permName = (k) => (PERM[k] || PERM.ask)[0];
  const body = `<div class="scope-top"><label>模式</label><select id="presetSel"><option value="">不指定（自己挑下面的插件）</option>`
    + presets.map((p) => `<option value="${esc(p.id)}"${es.preset === p.id ? ' selected' : ''}>${esc(p.name)}（${p.plugins.length} 個插件・${esc(permName(p.perm))}）</option>`).join('')
    + `</select><span class="btn" data-gopreset>管理模式</span></div>`
    + `<p class="scope-note">套用模式會一次換掉這個對話的插件和權限：權限下一則訊息就生效；插件開關排到下次壓縮或開新對話才換，這個對話的快取不會因此重算。</p>`
    + `<div class="scope-top"><label>模板</label><select id="tplSel"><option value="">全部插件（預設）</option>`
    + S.templates.map((t) => `<option value="${esc(t.id)}"${es.template === t.id ? ' selected' : ''}>${esc(t.label)}（${t.plugins.length} 個插件）</option>`).join('')
    + `</select><button class="btn" data-savetpl>存成模板</button></div>`
    + `<p class="scope-note">這裡是整個插件（連同它的工具和掛鉤）在這個對話開不開。只要關單一工具，用「上下文 → 本回合工具」的開關。</p>`
    + plugins.map((p) => `<div class="tgrp"><h4>${esc(p)}<small>${byP[p].length} 個工具</small></h4><div class="list">`
      + `<div class="trow${off.has(p) ? ' off' : ''}"><span class="sw sm${off.has(p) ? '' : ' on'}" data-plug="${esc(p)}"></span><code>${esc(p)}</code>`
      + `<span class="d">${esc(byP[p].map((t) => t.name).join('、'))}</span></div></div></div>`).join('');
  modal({
    title: '這個對話能用的插件', wide: true, ok: '套用到這個對話', body,
    onOpen: (m, close) => { m.addEventListener('click', async (e) => {
      if (e.target.closest('[data-gopreset]')) { close(false); openSettings('presets'); return; }
      const sw = e.target.closest('[data-plug]');
      if (sw) { sw.classList.toggle('on'); sw.closest('.trow').classList.toggle('off', !sw.classList.contains('on')); const ts = m.querySelector('#tplSel'); if (ts) ts.value = ''; const ps2 = m.querySelector('#presetSel'); if (ps2) ps2.value = ''; return; }
      if (e.target.closest('[data-savetpl]')) {
        const name = await promptBox('存成模板', '模板名稱', '', { desc: '模板會記住目前勾選的插件，之後任何對話都能套用。' });
        if (!name || !name.trim()) return;
        const on = [...m.querySelectorAll('[data-plug]')].filter((x) => x.classList.contains('on')).map((x) => x.dataset.plug);
        try {
          const r = await api('POST', '/api/templates', { templates: [...S.templates, { id: 'tpl-' + Date.now().toString(36), label: name.trim(), plugins: on }] });
          S.templates = r.templates; notify('ok', '已存成模板', name.trim());
        } catch (err) { notify('error', '存模板失敗', err.message); }
      }
    }); },
    onOk: async (m) => {
      const ps2 = m.querySelector('#presetSel'); const pid = ps2 ? ps2.value : '';
      const ts = m.querySelector('#tplSel'); const tid = ts ? ts.value : '';
      try {
        let r, preset = null;
        if (pid) {
          r = await api('POST', `/api/sessions/${S.sid}/preset`, { id: pid });
          preset = pid;
        } else if (tid) r = await api('POST', `/api/sessions/${S.sid}/template`, { id: tid });
        else {
          const on = [...m.querySelectorAll('[data-plug]')].filter((x) => x.classList.contains('on')).map((x) => x.dataset.plug);
          r = await api('POST', `/api/sessions/${S.sid}/plugins`, { off: plugins.filter((p) => !on.includes(p)) });
        }
        const s = cur();
        if (s) {
          const es = { ...(s.engine_state || {}), preset: preset || null, template: r.template || null };
          if (r.pending) { es.pending_off = r.off; es.pending_gen = es.compress_count || 0; }
          else { es.plugins_off = r.off; delete es.pending_off; delete es.pending_gen; }
          s.engine_state = es;
          if (preset) s.perm = r.perm;
        }
        renderScopePill(); renderPerm();
        notify('ok', '已套用到這個對話', r.pending ? '權限下一則訊息生效；插件開關等下次壓縮或開新對話才換，這個對話的快取不會斷。' : '');
      } catch (err) { notify('error', '套用失敗', err.message); return false; }
    },
  });
}
$('#scopePill').onclick = () => openScopeModal();
input.addEventListener('input', renderSlash);
$('#slashMenu').onclick = (e) => { const d = e.target.closest('[data-cmd]'); if (d) runSlash(d.dataset.cmd); };

// ---- 工具執行權限
const PERM = {
  auto: ['全自動', '全部直接執行，危險指令也不問'],
  auto_ask: ['自動', '全部直接執行；危險指令先問'],
  edits: ['改檔自動', '讀、寫檔直接做；跑指令、連網先問'],
  ask: ['先問我', '讀檔、搜尋直接做，其餘先問'],
  readonly: ['唯讀', '只能讀和搜尋，寫檔、跑指令擋下'],
  custom: ['自訂', '照設定頁「權限」的表'],
};
// 權限每個對話各自記；新對話用預設權限，不沿用別的對話
function currentPerm() { const s = cur(); const p = s ? s.perm : (S.draft.perm || S.defaultPerm); return PERM[p] ? p : 'ask'; }
async function loadDefaultPerm() { try { S.defaultPerm = (await api('GET', '/api/permissions')).settings.default_mode; } catch { /* 讀不到就用 ask */ } renderPerm(); }
function renderPerm() {
  const p = currentPerm();
  $('#permPillTxt').textContent = PERM[p][0];
  $('#permPill').classList.toggle('ask', p !== 'auto' && p !== 'auto_ask');
  $('#permPill').title = '工具執行權限：' + PERM[p][0] + '。' + PERM[p][1];
}
$('#permPill').onclick = () => {
  const p = currentPerm(), m = selectedModel();
  $('#permMenu').innerHTML = '<div class="phd">工具執行權限</div>' + Object.entries(PERM).map(([k, [n, d]]) =>
    `<div class="mi${k === p ? ' on' : ''}" data-perm="${k}"><span class="mck">${k === p ? ico('check') : ''}</span>${n}<small>${d}</small></div>`).join('')
    + (m && m.provider === 'claude_cli' ? '<div class="phd">Claude Code CLI 模型由 CLI 自己管權限</div>' : '')
    + '<div class="sep"></div><div class="mi" data-perm-set><span class="mck"></span>權限設定…<small>各類別、危險指令、白名單</small></div>';
  openPop($('#permMenu'), $('#permPill'));
};
$('#permMenu').onclick = async (e) => {
  if (e.target.closest('[data-perm-set]')) { closePops(); openSettings('perms'); return; }
  const d = e.target.closest('[data-perm]'); if (!d) return;
  const s = cur();
  if (s) { try { Object.assign(s, await api('PATCH', `/api/sessions/${s.id}`, { perm: d.dataset.perm })); } catch (err) { notify('error', '切換失敗', err.message); } }
  else S.draft.perm = d.dataset.perm;
  closePops(); renderPerm();
  notify('info', '這個對話的工具權限：' + PERM[d.dataset.perm][0], s ? '下一則訊息會附上權限說明，模型就不會再去叫被擋的工具' : '');
};
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') {
    if ($('.modal-bg')) return;
    if ($('#viewer').classList.contains('on')) closeViewer();
    else if ($('.pop.on')) { closePops(); $$('.pop.ctx').forEach((p) => p.remove()); }
    else stop();
  }
  if (e.ctrlKey && e.key.toLowerCase() === 'k') { e.preventDefault(); $('#search').focus(); $('#search').select(); }
  if (e.ctrlKey && e.key.toLowerCase() === 'n') { e.preventDefault(); newTab(); }
  if (e.ctrlKey && e.key === ',') { e.preventDefault(); openSettings(); }
  if (e.ctrlKey && !e.shiftKey && e.key.toLowerCase() === 'b') { e.preventDefault(); setSide(document.body.classList.contains('side-off')); }
});

async function stopCompact(sid, btn) {
  if (!sid) return;
  if (btn) btn.disabled = true;
  try {
    const r = await api('POST', '/api/sessions/' + sid + '/compact/stop');
    if (!r.ok) notify('info', '沒有在壓縮', '這個對話目前沒有正在寫的摘要');
  } catch (e) { notify('error', '停止壓縮失敗', e.message); if (btn) btn.disabled = false; }
}
const COMPACT_REQ = new Set();   // 這個畫面送出、還沒回來的手動壓縮（擋連按；後端另有鎖）
async function compactNow(sid = S.sid) {
  if (!sid) { notify('warn', '還沒有對話可以壓縮'); return; }
  const s = S.sessions.find((x) => x.id === sid);
  if (COMPACT_REQ.has(sid) || (s && s.compacting)) { notify('info', '正在壓縮', '這個對話已經在壓縮，做完前不會重複壓縮'); return; }
  COMPACT_REQ.add(sid);
  if (s) { s.compacting = true; renderSessions(); renderBgRun(); }
  const n = notify('info', '壓縮中…', '', 0);
  try {
    const r = await api('POST', '/api/sessions/' + sid + '/compact');
    if (r.ok) { notify('ok', `已壓縮較早的 ${r.count} 則訊息`, '原始訊息還在，只是送給模型時改用摘要。'); await loadSessions(); renderMeter(); }
    else if (/^壓縮失敗/.test(r.reason || '')) notify('error', '壓縮失敗', `${r.reason.replace(/^壓縮失敗：/, '')}\n可以再按一次壓縮重試。`);
    else if (r.reason === '已停止壓縮') notify('info', '已停止壓縮', '原文照送；之後可以再按壓縮，或等下一則訊息自動壓縮');
    else notify('info', '這次沒有壓縮', r.reason || '內容還不夠長，不需要壓縮');
  } catch (e) { notify('error', '壓縮失敗', `${e.message}\n可以再按一次壓縮重試。`); }
  finally {
    // 不管成功失敗都放開，不會卡在「正在壓縮」；後端還在壓的話，它的事件會再亮起來
    COMPACT_REQ.delete(sid);
    const s2 = S.sessions.find((x) => x.id === sid);
    if (s2) { s2.compacting = false; renderSessions(); renderBgRun(); }
    n.remove();
  }
}
$('#compactBtn').onclick = () => compactNow();

// ------------------------------------------------------------------ 右側面板
// ---- 拖拉欄寬：側欄 200–480、右欄 260–640，雙擊還原
const PANE_W = { side: ['--side-w', 260, 200, 480], right: ['--right-w', 320, 260, 640] };
function applyPaneW(k, w) {
  const [v, def, min, max] = PANE_W[k];
  w = Math.round(Math.min(max, Math.max(min, w || def)));
  document.documentElement.style.setProperty(v, w + 'px');
  return w;
}
for (const k of Object.keys(PANE_W)) applyPaneW(k, +localStorage.getItem('woof.w.' + k));
$$('.resizer').forEach((rs) => {
  const k = rs.dataset.rs;
  rs.addEventListener('pointerdown', (e) => {
    e.preventDefault();
    rs.setPointerCapture(e.pointerId);
    const pane = k === 'side' ? $('.side') : $('#right');
    const x0 = e.clientX, w0 = pane.getBoundingClientRect().width;
    rs.classList.add('drag'); document.body.classList.add('resizing');
    const move = (ev) => {
      const zoom = (window.WoofTheme && WoofTheme.read().scale / 100) || 1;
      const dx = (ev.clientX - x0) / (D && D.zoom ? 1 : zoom);
      localStorage.setItem('woof.w.' + k, applyPaneW(k, k === 'side' ? w0 + dx : w0 - dx));
    };
    const up = () => { rs.classList.remove('drag'); document.body.classList.remove('resizing'); rs.removeEventListener('pointermove', move); rs.removeEventListener('pointerup', up); };
    rs.addEventListener('pointermove', move);
    rs.addEventListener('pointerup', up);
  });
  rs.addEventListener('dblclick', () => { localStorage.removeItem('woof.w.' + k); applyPaneW(k, 0); });
});
function setRight(show) {
  $('#right').classList.toggle('hide', !show);
  $('#rightRs').hidden = !show;
  $('#togRight').classList.toggle('on', show);
  localStorage.setItem('woof.right', show ? '1' : '0');
}
function openTab(id) {
  $$('.tabs div').forEach((x) => x.classList.toggle('on', x.dataset.p === id));
  $$('.pane').forEach((p) => p.classList.toggle('on', p.id === id));
  $('.right .tabs .on')?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  if (id === 'paneKeys') renderKeys(true);
  if (id === 'paneTasks') refreshTasks();
  if (id === 'paneFiles') loadTree();
  if (id === 'paneTerm') syncTerms();
  if (id === 'paneArts') renderArts();
  if (id === 'panePet') petLoad();
  if (id === 'paneNotes') renderNotesLog();
  localStorage.setItem('woof.rtab', id);
}
$('#togRight').onclick = () => setRight($('#right').classList.contains('hide'));
setRight(localStorage.getItem('woof.right') !== '0');
$$('.tabs div').forEach((t) => (t.onclick = () => openTab(t.dataset.p)));
$('#paneNotes').addEventListener('click', (e) => {
  const f = e.target.closest('[data-nf]');
  if (f) { NLOG.filter = f.dataset.nf; localStorage.setItem('woof.noteF', NLOG.filter); renderNotesLog(); return; }
  const o = e.target.closest('[data-nsid]');
  if (o) { showView('chat'); openSession(o.dataset.nsid); return; }
  const a = e.target.closest('[data-nlog]'); if (!a) return;
  if (a.dataset.nlog === 'clear') {
    modal({ title: '清除通知紀錄？', desc: `${NLOG.items.length} 則通知會全部刪掉`, ok: '清除', danger: true }).then((ok) => {
      if (!ok) return;
      nlogClearAll();
    });
    return;
  }
  const it = e.target.closest('[data-nid]'); if (!it) return;
  const x = NLOG.items.find((y) => y.id === it.dataset.nid); if (!x) return;
  if (a.dataset.nlog === 'more') { NLOG.open.has(x.id) ? NLOG.open.delete(x.id) : NLOG.open.add(x.id); renderNotesLog(); }
  if (a.dataset.nlog === 'copy') {
    navigator.clipboard.writeText(`[${new Date(x.at).toLocaleString('zh-TW', { hour12: false })}] ${x.title}${x.detail ? NL + x.detail : ''}`);
    a.textContent = '已複製'; setTimeout(() => { a.textContent = '複製'; }, 1200);
  }
});
setTimeout(() => { const t = localStorage.getItem('woof.rtab'); if (t && $('#' + t) && t !== 'paneTasks') openTab(t); }, 0);
$('#sbTasks').onclick = () => { showView('chat'); setRight(true); openTab('paneTasks'); };
$('#sbDir').onclick = (e) => {
  const r = $('#sbDir').getBoundingClientRect();
  dirMenu(r.left, r.top - 8, true);
};
function dirMenu(x, y, above) {
  const own = S.wd && S.wd.own;
  ctxMenu(x, y, [
    { label: '換這個對話的工作目錄…', run: pickWorkdir },
    ...(own ? [{ label: '改回預設工作目錄', hint: S.wd.default, run: () => setWorkdir('') }] : []),
    '-',
    { label: '在檔案總管開啟', disabled: !(D && S.workdir), run: () => D.openPath(S.workdir) },
    { label: '在終端開啟', run: () => newTerm(S.workdir) },
    { label: '顯示檔案樹', run: () => { setRight(true); openTab('paneFiles'); } },
    { label: '複製路徑', run: () => copyText(S.workdir) },
  ]);
  if (above) { const m = $('.pop.ctx'); if (m) m.style.top = Math.max(8, y - m.getBoundingClientRect().height) + 'px'; }
}
async function pickWorkdir() {
  if (!await ensureSession()) return;
  let p = '';
  if (D && D.pickFolder) p = await D.pickFolder(S.workdir);
  else p = await promptBox('換工作目錄', '資料夾路徑', S.workdir, { mono: true });
  if (p) setWorkdir(p);
}
async function setWorkdir(p) {
  try {
    await api('PUT', `/api/sessions/${S.sid}/workdir`, { path: p });
    await loadWorkdir();
    notify('ok', p ? '這個對話的工作目錄已換成' : '已改回預設工作目錄', S.workdir);
  } catch (e) { notify('error', '換不了工作目錄', e.message); }
}
async function copyText(t) {
  try { await navigator.clipboard.writeText(String(t)); toast('已複製'); }
  catch { const ta = document.createElement('textarea'); ta.value = String(t); document.body.appendChild(ta); ta.select(); document.execCommand('copy'); ta.remove(); toast('已複製'); }
}
// 把文字插到輸入框游標處（檔案樹、預覽、產物的「插入輸入框」）
function insertToInput(text) {
  const ta = $('#input'); if (!ta) return;
  const s = ta.selectionStart ?? ta.value.length, e = ta.selectionEnd ?? ta.value.length;
  const pre = ta.value.slice(0, s), post = ta.value.slice(e);
  const ins = (pre && !/\s$/.test(pre) ? ' ' : '') + text + (post && !/^\s/.test(post) ? ' ' : ' ');
  ta.value = pre + ins + post;
  ta.focus(); ta.selectionStart = ta.selectionEnd = (pre + ins).length;
  ta.dispatchEvent(new Event('input', { bubbles: true }));
}
const quotePath = (p) => /\s/.test(p) ? `"${p}"` : p;
const paneOn = (id) => !$('#right').classList.contains('hide') && $('#' + id) && $('#' + id).classList.contains('on');

const seenDone = new Set();
// 閃工作列按鈕提醒你回來看（桌面版才有；視窗在前景時主程序不會閃）
function attention() { try { if (D && D.attention) D.attention(); } catch {} }
let tasksPrimed = false;
function noteDone(tasks) {
  for (const task of tasks) {
    if (!task.background) continue;
    if (!tasksPrimed || task.running) { if (!task.running) seenDone.add(task.id); continue; }
    if (seenDone.has(task.id)) continue;
    seenDone.add(task.id);
    const body = (task.command || '').slice(0, 80) + (task.exit_code === 0 ? ' 已完成' : ' 已結束');
    if (D && D.notify) D.notify('WOOF 背景任務', body);
    toast('背景任務' + (task.exit_code === 0 ? '完成' : '結束') + '：' + (task.command || '').slice(0, 40));
  }
  tasksPrimed = true;
}
async function refreshTasks() {
  let tasks = [];
  try { tasks = await api('GET', '/api/tasks'); } catch { return; }
  noteDone(tasks);
  S.tasks = tasks;
  const bg = tasks.filter((t) => t.running && t.background).length;
  const fg = tasks.filter((t) => t.running && !t.background).length;
  $('#sbTasksTxt').textContent = bg ? `${bg} 個背景任務` : fg ? `${fg} 個指令執行中` : '沒有背景任務';
  $('#sbTasks').classList.toggle('live', !!(bg || fg));
  tasks.sort((a, b) => (b.running - a.running) || b.started - a.started);
  const now = Date.now() / 1000;
  const card = (t) => {
    const dur = fmtMs(((t.ended || now) - t.started) * 1000);
    const state = t.running ? '<span class="spin"></span>' : t.killed ? '<span class="dot off"></span>' : t.exit_code === 0 ? '<span class="dot ok"></span>' : '<span class="dot bad"></span>';
    const tail = (t.tail || '').trim().split(NL).slice(-6).join(NL);
    return `<div class="task${t.running ? '' : ' done'}"><div class="t1">${state}<b title="${esc(t.command)}">${esc(t.command)}</b>`
      + `${t.running ? `<span class="btn sm danger" data-stop="${t.id}">結束</span>` : `<span class="tag ${t.exit_code === 0 ? 't-ok' : 't-off'}">${t.killed ? '已結束' : 'exit ' + t.exit_code}</span>`}</div>`
      + `<div class="t2">PID ${t.pid} · ${t.background ? '背景' : '前景'} · ${dur}</div>`
      + `<div class="log">${esc(tail || '（沒有輸出）')}</div></div>`;
  };
  const running = tasks.filter((t) => t.running), done = tasks.filter((t) => !t.running).slice(0, 30);
  $('#paneTasks').innerHTML = tasks.length
    ? (running.length ? `<div class="sec">執行中 <small>${running.length}</small></div>` + running.map(card).join('') : '')
      + (done.length ? `<div class="sec">已結束 <small>${done.length}</small></div>` + done.map(card).join('') : '')
    : '<div class="blank">目前沒有任務<small>agent 用 terminal 跑的指令會出現在這裡，背景任務完成時會跳通知，也可以隨時整串結束。</small></div>';
}
$('#paneTasks').onclick = async (e) => {
  const id = e.target.dataset.stop; if (!id) return;
  await api('POST', `/api/tasks/${id}/stop`); toast('已結束'); refreshTasks();
};
setInterval(refreshTasks, 3000);

// ---- 終端：上面是自己開的終端機（真的 shell，Git Bash／PowerShell），切到「模型的指令」看模型跑過的指令
// xterm 只在第一次打開終端時載入；切換對話時只留目前對話的終端在畫面上，其餘的輸出存在後端，接回來會補上
const TM = { list: [], shells: null, active: {}, views: new Map(), mode: localStorage.getItem('woof.tmMode') || 'mine', loading: null };
function loadXterm() {
  if (window.Terminal && window.FitAddon) return Promise.resolve();
  if (TM.loading) return TM.loading;
  const add = (tag, attrs) => new Promise((ok, bad) => { const el = document.createElement(tag); Object.assign(el, attrs); el.onload = ok; el.onerror = () => bad(new Error('載入失敗：' + (attrs.src || attrs.href))); document.head.appendChild(el); });
  TM.loading = Promise.all([
    add('link', { rel: 'stylesheet', href: 'vendor/xterm.css' }),
    add('script', { src: 'vendor/xterm.js' }).then(() => Promise.all([add('script', { src: 'vendor/xterm-addon-fit.js' }), add('script', { src: 'vendor/xterm-addon-web-links.js' })])),
  ]);
  return TM.loading;
}
function termTheme() {
  const cs = getComputedStyle(document.body);
  const v = (n, d) => (cs.getPropertyValue(n) || '').trim() || d;
  const dark = document.documentElement.classList.contains('dark') || matchMedia('(prefers-color-scheme: dark)').matches && document.documentElement.dataset.mode !== 'light';
  return {
    background: v('--panel', dark ? '#1b1b1b' : '#fafafa'), foreground: v('--text', dark ? '#e6e6e6' : '#1d1d1d'),
    cursor: v('--text', '#333'), cursorAccent: v('--panel', '#fff'), selectionBackground: v('--sel', 'rgba(128,128,128,.3)'),
  };
}
function renderTerm() {
  const pane = $('#paneTerm'); if (!pane) return;
  if (!$('#tmBar', pane)) {
    pane.innerHTML = `<div class="tm-bar" id="tmBar"><div class="tm-tabs" id="tmTabs"></div><span class="tm-new" id="tmNew" title="新的終端機（右鍵選 shell）">＋</span><span class="grow"></span>
      <div class="seg sm" id="tmMode"><b data-tm="mine">終端機</b><b data-tm="agent">模型的指令</b></div></div>
      <div class="tm-body" id="tmBody"></div><div class="tm-agent" id="tmAgent"></div>`;
  }
  $$('#tmMode b').forEach((b) => b.classList.toggle('on', b.dataset.tm === TM.mode));
  $('#tmBody').hidden = TM.mode !== 'mine'; $('#tmAgent').hidden = TM.mode !== 'agent';
  $('#tmNew').hidden = TM.mode !== 'mine'; $('#tmTabs').hidden = TM.mode !== 'mine';
  renderAgentCmds();
}
function renderAgentCmds() {
  const box = $('#tmAgent'); if (!box || TM.mode !== 'agent') return;
  const results = {};
  for (const m of S.msgs) if (m.role === 'tool') for (const b of m.content || []) if (b.type === 'tool_result') results[b.id] = b;
  const calls = [];
  for (const m of S.msgs) for (const b of m.content || []) {
    if (b.type === 'tool_call' && (b.name === 'terminal' || b.name === 'Bash' || b.name === 'process')) calls.push(b);
  }
  box.innerHTML = calls.length ? calls.slice().reverse().map((c) => {
    const r = results[c.id];
    const cmd = (c.args && (c.args.command || c.args.cmd)) || c.name;
    const out = ((r && r.output) || '').trim().split(NL).slice(-8).join(NL);
    return '<div class="termline"><b>$ ' + esc(cmd) + '</b><div class="log">' + esc(out || '（沒有輸出）') + '</div></div>';
  }).join('') : '<div class="blank">這個對話還沒有跑過指令</div>';
}
async function syncTerms() {
  renderTerm();
  if (TM.mode !== 'mine') return;
  const sid = S.sid || '';
  let r; try { r = await api('GET', `/api/pty?session_id=${encodeURIComponent(sid)}`); } catch (e) { $('#tmBody').innerHTML = `<div class="blank">讀不到終端機：${esc(e.message)}</div>`; return; }
  if ((S.sid || '') !== sid) return;
  TM.list = r.terms; TM.shells = r.shells; S.ptyShells = r.shells;
  // 不屬於這個對話的終端，畫面先拆掉（程序還在後端跑）
  for (const [id, v] of TM.views) if (!TM.list.some((t) => t.id === id)) dropView(id);
  if (!TM.list.length) {
    renderTermTabs();
    $('#tmBody').innerHTML = `<div class="blank tm-empty">這個對話還沒有開終端機<span class="btn sm" data-tm-new>開一個（${esc(S.workdir ? S.workdir.split(/[\\/]/).pop() : '工作目錄')}）</span></div>`;
    return;
  }
  const act = TM.list.find((t) => t.id === TM.active[sid]) ? TM.active[sid] : TM.list[TM.list.length - 1].id;
  await showTerm(act);
}
function renderTermTabs() {
  const sid = S.sid || '';
  $('#tmTabs').innerHTML = TM.list.map((t) => `<span class="tm-tab${t.id === TM.active[sid] ? ' on' : ''}${t.alive ? '' : ' dead'}" data-tid="${t.id}" title="${esc(t.cwd)}">${esc(t.title)}<i data-tclose="${t.id}" title="關閉（結束這個 shell）">×</i></span>`).join('');
}
function dropView(id) {
  const v = TM.views.get(id); if (!v) return;
  try { v.ro.disconnect(); } catch {}
  try { v.ws.onclose = null; v.ws.close(); } catch {}
  try { v.term.dispose(); } catch {}
  v.el.remove(); TM.views.delete(id);
}
async function showTerm(id) {
  const sid = S.sid || '';
  TM.active[sid] = id;
  renderTermTabs();
  try { await loadXterm(); } catch (e) { $('#tmBody').innerHTML = `<div class="blank">${esc(e.message)}</div>`; return; }
  const body = $('#tmBody');
  $$('.tm-empty', body).forEach((x) => x.remove());
  let v = TM.views.get(id);
  if (!v) v = mountTerm(id);
  for (const [k, x] of TM.views) x.el.hidden = k !== id;
  requestAnimationFrame(() => { try { v.fit.fit(); } catch {} v.term.focus(); });
}
function mountTerm(id) {
  const el = document.createElement('div'); el.className = 'tm-view'; el.dataset.tid = id;
  $('#tmBody').appendChild(el);
  const mono = getComputedStyle(document.body).getPropertyValue('--mono').trim() || 'Consolas, monospace';
  const term = new window.Terminal({ fontFamily: mono, fontSize: 12.5, lineHeight: 1.15, cursorBlink: true, scrollback: 5000, allowProposedApi: true, theme: termTheme() });
  const fit = new window.FitAddon.FitAddon();
  term.loadAddon(fit);
  try { term.loadAddon(new window.WebLinksAddon.WebLinksAddon((ev, uri) => { if (D && D.openPath) D.openPath(uri); else window.open(uri); })); } catch {}
  term.open(el);
  const ws = new WebSocket(`${BASE.replace(/^http/, 'ws')}/ws/pty/${id}?token=${TOKEN}`);
  const sendSize = () => { if (ws.readyState === 1) ws.send('\u0000' + JSON.stringify({ resize: [term.cols, term.rows] })); };
  ws.onopen = () => { try { fit.fit(); } catch {} sendSize(); };
  let replay = false;
  ws.onmessage = (e) => {
    if (e.data.charCodeAt(0) === 1) { replay = true; term.write(e.data.slice(1), () => { replay = false; }); }
    else term.write(e.data);
  };
  ws.onclose = () => { const t = TM.list.find((x) => x.id === id); if (t) { t.alive = false; renderTermTabs(); } };
  term.onData((d) => { if (!replay && ws.readyState === 1) ws.send(d); });
  term.onResize(sendSize);
  // Ctrl+C 有選取就複製、Ctrl+V 貼上（跟 Windows Terminal 一樣）；其他照常送進 shell
  term.attachCustomKeyEventHandler((e) => {
    if (e.type !== 'keydown') return true;
    const k = e.key.toLowerCase();
    if (e.ctrlKey && k === 'c' && term.hasSelection()) { copyText(term.getSelection()); term.clearSelection(); return false; }
    if (e.ctrlKey && k === 'v') { navigator.clipboard.readText().then((t) => t && ws.readyState === 1 && ws.send(t)); e.preventDefault(); return false; }
    return true;
  });
  el.addEventListener('contextmenu', (e) => {
    e.preventDefault();
    if (term.hasSelection()) { copyText(term.getSelection()); term.clearSelection(); }
    else navigator.clipboard.readText().then((t) => t && ws.readyState === 1 && ws.send(t));
  });
  el.addEventListener('dragover', (e) => { if (e.dataTransfer.types.includes('application/x-woof-path') || e.dataTransfer.types.includes('Files')) e.preventDefault(); });
  el.addEventListener('drop', (e) => {
    e.preventDefault();
    let ps = [];
    const raw = e.dataTransfer.getData('application/x-woof-path');
    if (raw) ps = [raw]; else ps = [...e.dataTransfer.files].map((f) => (D && D.pathOf ? D.pathOf(f) : '')).filter(Boolean);
    if (ps.length && ws.readyState === 1) ws.send(ps.map(quotePath).join(' ') + ' ');
    term.focus();
  });
  const ro = new ResizeObserver(() => { if (!el.hidden && el.offsetWidth) { try { fit.fit(); } catch {} } });
  ro.observe(el);
  const v = { el, term, fit, ws, ro };
  TM.views.set(id, v);
  return v;
}
async function newTerm(cwd, shell) {
  if (!await ensureSession()) return;
  if (PRE.delete(S.sid)) savePre();   // 開了終端機：這個對話留著
  setRight(true);
  if (TM.mode !== 'mine') { TM.mode = 'mine'; localStorage.setItem('woof.tmMode', 'mine'); }
  openTab('paneTerm');
  try {
    const t = await api('POST', '/api/pty', { session_id: S.sid, cwd: cwd || '', shell: shell || '', cols: 100, rows: 28 });
    TM.active[S.sid] = t.id;
    await syncTerms();
  } catch (e) { notify('error', '開不了終端機', e.message); }
}
async function closeTerm(id) {
  dropView(id);
  try { await api('DELETE', `/api/pty/${id}`); } catch {}
  syncTerms();
}
$('#paneTerm').addEventListener('click', (e) => {
  const c = e.target.closest('[data-tclose]'); if (c) { e.stopPropagation(); closeTerm(c.dataset.tclose); return; }
  const t = e.target.closest('[data-tid]'); if (t && t.classList.contains('tm-tab')) { showTerm(t.dataset.tid); return; }
  if (e.target.closest('#tmNew') || e.target.closest('[data-tm-new]')) { newTerm(); return; }
  const m = e.target.closest('[data-tm]'); if (m) { TM.mode = m.dataset.tm; localStorage.setItem('woof.tmMode', TM.mode); syncTerms(); }
});
$('#paneTerm').addEventListener('contextmenu', (e) => {
  if (e.target.closest('#tmNew')) {
    e.preventDefault();
    const sh = TM.shells || { bash: 'Git Bash', powershell: 'PowerShell', cmd: '命令提示字元' };
    ctxMenu(e.clientX, e.clientY, Object.entries(sh).map(([k, n]) => ({ label: '新的 ' + n, run: () => newTerm('', k) })));
    return;
  }
  const t = e.target.closest('.tm-tab'); if (!t) return;
  e.preventDefault();
  const info = TM.list.find((x) => x.id === t.dataset.tid) || {};
  ctxMenu(e.clientX, e.clientY, [
    { label: '複製目錄路徑', run: () => copyText(info.cwd || '') },
    { label: '在檔案總管開啟目錄', disabled: !D, run: () => D.openPath(info.cwd) },
    '-',
    { label: '關閉這個終端機', danger: true, run: () => closeTerm(t.dataset.tid) },
  ]);
});
// 主題換了，終端顏色跟著換
new MutationObserver(() => { const th = termTheme(); for (const v of TM.views.values()) v.term.options.theme = th; })
  .observe(document.documentElement, { attributes: true, attributeFilter: ['class', 'style', 'data-mode'] });
document.addEventListener('keydown', (e) => {
  if (e.ctrlKey && !e.shiftKey && !e.altKey && e.key === '`') {
    e.preventDefault();
    const on = paneOn('paneTerm');
    if (on) { setRight(false); $('#input') && $('#input').focus(); } else { setRight(true); openTab('paneTerm'); }
  }
});

// ---- 額度：只列查得到額度的；金鑰狀態在「設定 → API 金鑰」看
const KEY_TAG = { ok: ['t-ok', '可用'], exhausted: ['t-ex', '額度用完'], rate_limited: ['t-rl', '限流中'], invalid: ['t-ex', '無效'], disabled: ['t-off', '停用'] };
// 額度分頁哪些卡片要隱藏（存本機，勾掉就不顯示也不查詢）
let QHIDE = new Set();
try { QHIDE = new Set(JSON.parse(localStorage.getItem('woof.quotaHide') || '[]')); } catch { QHIDE = new Set(); }
const qShown = (id) => !QHIDE.has(id);
function quotaCfgHtml() {
  const list = [['usage', '用量（本機紀錄）'], ...(S.quotaExtra || []),
    ...(S.quotaList || []).map((v) => [v.pool, v.label])];
  return '<div class="qcard qcfg"><div class="qbody">' + list.map(([id, label]) =>
    `<label class="qrow"><span class="ql">${esc(label)}</span><input type="checkbox" data-qshow="${esc(id)}"${qShown(id) ? ' checked' : ''}></label>`).join('') + '</div></div>';
}
// ChatGPT 方案時窗：只留數字，不保存貼上的網頁原文。
function parsePlanWindows(raw, now) {
  const text = raw.normalize('NFKC').replace(/\s+/g, ' ');
  const heads = [...text.matchAll(/5\s*(?:小時|小时|[- ]?hours?)\s*(?:用量)?(?:上限|限制|limit)|每[週周](?:用量)?(?:上限|限制)|weekly (?:usage )?limit/gi)];
  const rows = [];
  heads.forEach((h, i) => {
    const part = text.slice(h.index + h[0].length, Math.min(heads[i+1]?.index ?? text.length, h.index + 140));
    const pct = part.match(/(?:剩餘|剩余|還剩|remaining)\s*(\d+(?:\.\d+)?)\s*%/i)?.[1] ?? part.match(/(\d+(?:\.\d+)?)\s*%\s*(?:left|remaining)/i)?.[1];
    const minutes = h[0][0] === '5' ? 300 : 10080;
    if (pct == null || +pct > 100 || rows.some((w) => w.minutes === minutes)) return;
    const delta = (re) => Number(part.match(re)?.[1] || 0);
    const wait = delta(/(\d+)\s*(?:天|days?\b|d\b)/i)*1440 + delta(/(\d+)\s*(?:小時|小时|hours?\b|h\b)/i)*60 + delta(/(\d+)\s*(?:分鐘|分钟|分|minutes?\b|m\b)/i);
    rows.push({ minutes, remaining: +pct, reset: wait > 0 && wait <= minutes ? now + wait * 60 : null });
  });
  return rows;
}
function planTime(t) {
  return new Date(t*1000).toLocaleString('zh-TW', {month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false});
}
function planCountdown(s) {
  const m = Math.ceil(s/60), d = Math.floor(m/1440), h = Math.floor(m%1440/60);
  return (d ? `${d} 天 ` : '') + (h ? `${h} 小時 ` : '') + (m%60 ? `${m%60} 分鐘 ` : '') + '後重設';
}
function planWindow(w, now) {
  const title = w.minutes === 300 ? '5 小時用量上限' : w.minutes === 10080 ? '每週上限' : `${w.minutes} 分鐘上限`;
  const left = Number(w.remaining), stale = w.reset && w.reset <= now;
  if (!Number.isFinite(left) || left < 0 || left > 100) return '';
  return `<div class="cg-window"><span>${esc(title)}</span>` + (stale ? '<b>待更新</b>' : `<b>剩餘 ${left}%</b>
    <div class="ubar"><i style="width:${left}%"></i></div>${w.reset ? `<small class="qmuted" title="${esc(planTime(w.reset))}">${planCountdown(w.reset-now)}</small>` : ''}`) + '</div>';
}
let planSeq = 0, planFetchedAt = 0;
function planOwner(st) {
  const q = st?.quota;
  return q?.logged_in ? (q.owner ? 'quota:' + q.owner : '') : st?.active?.client_id || '';
}
function drawPlan() {
  const box = $('#cgptQuota'); if (!box) return;
  const st = S.chatgptStatus, a = st?.active, id = a?.client_id, q = st?.quota || {};
  const status = !st ? '讀取中…' : q.login_pending ? '等待額度授權' : !q.logged_in ? '額度授權未連接' : '額度授權已連接';
  const owner = planOwner(st);
  const live = owner && S.planOwner === owner ? S.planLive : null;
  let manual;
  try { if (owner) manual = JSON.parse(localStorage.getItem('woof.plan.' + owner)); } catch {}
  const data = live?.windows?.length ? live : manual;
  const canLive = q.logged_in || (st?.logged_in && st.plan_granted);
  const rows = canLive && Array.isArray(data?.windows) ? data.windows : [];
  const now = Math.floor(Date.now()/1000);
  const source = data !== live ? '手動快照' : live?.source === 'codex_oauth' ? 'Codex OAuth 自動更新' : 'Codex 工作區';
  const warn = live?.windows && live.stale ? ` · 目前更新失敗${live.error ? '：' + live.error : ''}` : '';
  const content = rows.length ? rows.map((w) => planWindow(w, now)).join('') + `<div class="cg-note">${esc(source)} · ${esc(planTime(data.at))} 更新${esc(warn)}</div>`
    : `<div class="cg-note">${esc(S.planError || (q.login_pending ? '請在瀏覽器完成 ChatGPT 授權' : canLive ? '正在讀取方案限制…' : '連接額度授權後自動查詢 5 小時與每週剩餘額度'))}</div>`;
  const name = q.logged_in ? (q.email || 'ChatGPT 額度') : st?.logged_in ? (a?.email || a?.name) : status;
  const action = (!q.logged_in ? `<span class="btn sm" data-cg-connect>${q.login_pending ? '繼續額度授權' : '連接額度授權'}</span>` : '')
    + (owner && canLive && S.planError && !live?.windows?.length ? '<span class="btn sm" data-cg-paste>手動快照</span>' : '');
  const sub = q.logged_in ? `方案 ${esc(q.plan_type || 'ChatGPT')} · ${q.in_use === false ? '不是目前使用的帳號，要看目前的請到設定重新連接額度授權' : '獨立額度授權'}` : (st?.logged_in && st.plan_granted ? `推理已登入 · ${status}` : status);
  box.innerHTML = `<div class="qtop">${avatar('ChatGPT')}<div class="qhd"><b>ChatGPT 訂閱</b><small title="${esc(name)}">${esc(name)}</small></div><span class="ib" data-cg-refresh title="重新查詢額度">${ico('refresh')}</span></div>
    <div class="qbody"><div class="cg-note">${sub}</div>${content}<div class="cg-actions"><a href="https://chatgpt.com/settings/usage" target="_blank" rel="noopener noreferrer">官方用量與上限 ↗</a>${action}</div></div>`;
}
async function loadPlan(force=false) {
  if (!$('#cgptQuota')) return;
  const seq = ++planSeq;
  try {
    const st = await api('GET', '/api/chatgpt/status');
    if (seq !== planSeq) return;
    const owner = planOwner(st);
    if (owner !== S.planOwner) S.planLive = null;
    S.chatgptStatus = st; S.planError = '';
    const q = st.quota || {};
    const canLive = q.logged_in || (st.logged_in && st.plan_granted);
    if (!canLive) { S.planLive = null; drawPlan(); return; }
    drawPlan();
    planFetchedAt = Date.now();
    const result = await api('GET', `/api/chatgpt/limits?force=${force ? 1 : 0}`);
    if (seq !== planSeq || planOwner(S.chatgptStatus) !== owner) return;
    const resultOwner = result.source === 'codex_oauth' ? (result.owner ? 'quota:' + result.owner : '') : result.client_id;
    if ((resultOwner || result.windows?.length) && resultOwner !== owner) {
      S.planLive = null; S.planError = '帳號已變更，請重新整理'; drawPlan(); return;
    }
    S.planOwner = owner;
    S.planLive = result; S.planError = result.error || '';
  } catch {
    if (seq !== planSeq) return;
    S.planLive = null; S.planError = '暫時讀不到方案限制，請重新整理';
  }
  drawPlan();
}
function pastePlan() {
  const id = planOwner(S.chatgptStatus);
  if (!id) return;
  modal({ title:'手動快照（備援）', desc:'從目前帳號的 ChatGPT 用量頁複製「5 小時用量上限」及「每週上限」兩段文字。只儲存百分比和時間，倒數從貼上時估算。',
    body:'<textarea rows="6" maxlength="2048" data-cg-text placeholder="5 小時用量上限　4 小時 44 分鐘 後重設　剩餘 89%"></textarea>', ok:'更新快照',
    onOk: (m) => {
      const at = Math.floor(Date.now()/1000), windows = parsePlanWindows($('[data-cg-text]',m).value, at);
      const nowId = planOwner(S.chatgptStatus);
      if (!windows.length || nowId !== id) { notify('warn','請確認帳號並貼上含上限名稱、剩餘百分比的文字'); return false; }
      localStorage.setItem('woof.plan.'+id, JSON.stringify({at, windows}));
      ++planSeq; S.planLive = null; drawPlan();
    } });
}
setInterval(() => {
  if (!($('#paneKeys.on #cgptQuota') && !document.hidden)) return;
  drawPlan();
  if (S.chatgptStatus?.quota?.logged_in && Date.now() - planFetchedAt > 300000) loadPlan();
}, 30000);
function renderKeys(fetchUsage) {
  const pane = $('#paneKeys');
  const chat = S.vendors.some((v) => v.auth === 'chatgpt_plan');
  S.quotaExtra = chat ? [['chatgpt_plan', 'ChatGPT 訂閱']] : [];
  // 重畫時先放回上一次的內容、捲回原位：之前先換成「讀取中…」，內容一下變短，捲動位置就被推走（看起來像跳到中段）
  const keep = Object.fromEntries(['usageBox', 'budgetBox', 'quotaBox'].map((id) => [id, ($('#' + id, pane) || {}).innerHTML]));
  const top = pane.scrollTop;
  pane.innerHTML = (qShown('usage') ? usageCardHtml() : '<div id="budgetBox"></div>')
    + '<div class="sec">剩餘額度 <span class="ib" data-quota-refresh title="重新查詢">' + ico('refresh') + '</span>'
    + '<span class="ib" data-quota-cfg title="選擇要顯示哪些卡片">' + ico('more') + '</span></div>'
    + (S.quotaCfgOpen ? quotaCfgHtml() : '') + (chat && qShown('chatgpt_plan') ? '<div id="cgptQuota" class="qcard"></div>' : '') + '<div id="quotaBox">讀取中…</div>';
  for (const [id, h] of Object.entries(keep)) { const el = $('#' + id, pane); if (el && h) el.innerHTML = h; }
  drawPlan();
  if (fetchUsage || (!S.chatgptStatus && pane.classList.contains('on'))) loadPlan();
  pane.scrollTop = top;
  loadUsage();
  loadQuota();
}
// 額度的一列。進度條跟訂閱卡一樣畫「剩下多少」，用完就是空的；pct＝已用百分比
function quotaRow(it) {
  const val = it.value === '' || it.value == null ? '' : it.value + (it.unit ? ' ' + it.unit : ''), now = Date.now();
  const t = it.reset_ms == null ? NaN : typeof it.reset_ms === 'number' ? (it.reset_ms < 1e12 ? it.reset_ms * 1000 : it.reset_ms) : Date.parse(it.reset_ms);
  const rs = t > now ? planCountdown((t - now) / 1000) : '', tip = t > now ? ` title="${esc(planTime(t / 1000))}"` : '';
  if (it.pct == null) {
    return `<div class="cg-window"><span>${esc(it.label)}</span><b${/^欠費/.test(val) ? ' class="bad"' : ''}>${esc(val)}</b>${rs ? `<small class="qmuted"${tip}>${rs}</small>` : ''}</div>`;
  }
  const left = Math.max(0, Math.min(100, 100 - it.pct)), sub = [esc(val), rs].filter(Boolean).join(' · ');
  return `<div class="cg-window"><span>${esc(it.label)}</span><b>剩餘 ${Math.round(left)}%</b>`
    + `<div class="ubar"><i style="width:${left.toFixed(1)}%" class="${left <= 10 ? 'bad' : left <= 30 ? 'warn' : ''}"></i></div>${sub ? `<small class="qmuted"${tip}>${sub}</small>` : ''}</div>`;
}
// 每次都重新抓 #quotaBox：分頁可能被重新渲染，舊節點已脫離 DOM，不能寫進舊的 box
async function loadQuota(force) {
  try {
    const r = await api('GET', `/api/quota${force ? '?force=1' : ''}`);
    const first = !S.quotaList;
    // 沒提供查詢、沒訂閱、過期又沒剩的都不列；自己填了帳單日的還是要看得到日期
    const list = (r.vendors || []).filter((v) => (v.supported && !v.gone) || v.next_billing);
    S.quotaList = list.map((v) => ({ pool: v.pool, label: v.label }));
    if (first && S.quotaCfgOpen) { const c = $('#paneKeys .qcfg'); if (c) c.outerHTML = quotaCfgHtml(); }
    const rows = list.filter((v) => qShown(v.pool)).map((v) => {
      const head = `<div class="qcard"><div class="qtop">${avatar(v.label)}<div class="qhd"><b>${esc(v.label)}</b>${v.plan ? `<small>方案 ${esc(v.plan)}</small>` : ''}</div></div>`;
      if (v.ok === false) return head + `<div class="qbody"><small class="qerr">查詢失敗：${esc(v.error || '未知')}</small></div></div>`;
      const items = (v.items || []).map(quotaRow).join('');
      let reset = '';
      if (v.reset_at) reset = `<small class="qmuted">重置：${esc(new Date(v.reset_at).toLocaleDateString('zh-TW'))}</small>`;
      else if (v.next_billing) reset = `<small class="qmuted">帳單日每月 ${v.billing_day} 日 · 下次 ${esc(v.next_billing)}</small>`;
      const warn = v.available === false ? '<small class="qerr">商家回報目前不可用（餘額不足？）</small>' : '';
      const note = v.note ? `<small class="qmuted">${esc(v.note)}</small>` : '';
      return head + `<div class="qbody">${items}${reset}${note}${warn}</div></div>`;
    }).join('');
    const bx = $('#quotaBox'); if (bx) bx.innerHTML = rows || (list.length || S.quotaExtra.length ? '' : '<div class="qempty">目前沒有查得到額度的服務</div>');
  } catch (e) { const bx = $('#quotaBox'); if (bx) bx.innerHTML = `<div class="qempty">讀取失敗：${esc(e.message)}</div>`; }
}
$('#paneKeys').addEventListener('click', (e) => {
  if (e.target.closest('[data-cg-paste]')) pastePlan();
  if (e.target.closest('[data-cg-connect]')) startCodexQuotaLogin();
  if (e.target.closest('[data-cg-refresh],[data-quota-refresh]')) loadPlan(true);
  if (e.target.closest('[data-quota-refresh]')) loadQuota(true);
  if (e.target.closest('[data-quota-cfg]')) { S.quotaCfgOpen = !S.quotaCfgOpen; renderKeys(); }
});
$('#paneKeys').addEventListener('change', (e) => {
  const cb = e.target.closest('[data-qshow]'); if (!cb) return;
  if (cb.checked) QHIDE.delete(cb.dataset.qshow); else QHIDE.add(cb.dataset.qshow);
  try { localStorage.setItem('woof.quotaHide', JSON.stringify([...QHIDE])); } catch {}
  renderKeys(true);
});
$('#paneKeys').addEventListener('click', (e) => {
  const ur = e.target.closest('[data-urange]');
  if (ur) { S.usageRange = ur.dataset.urange; $$('[data-urange]').forEach((x) => x.classList.toggle('on', x === ur)); loadUsage(); return; }
  const go = e.target.closest('[data-goset]'); if (go) openSettings(go.dataset.goset);
});

// 這個對話寫過／改過的檔（樹上標記、產物面板用）
function sessionWrites() {
  const seen = new Map();
  for (const m of S.msgs) for (const b of m.content || []) {
    if (b.type !== 'tool_call') continue;
    const a = b.args || {};
    const p = ['write_file', 'patch', 'Write', 'Edit'].includes(b.name) ? a.path || a.file_path : null;
    if (p) seen.set(p, { name: b.name, mid: m.id, at: m.created || 0 });
  }
  return seen;
}
const normP = (p) => String(p || '').replace(/\//g, '\\').replace(/\\+$/, '').toLowerCase();
const absP = (p) => /^[A-Za-z]:[\\/]|^[\\/]{2}/.test(p) ? p : (S.workdir ? S.workdir.replace(/[\\/]+$/, '') + '\\' + String(p).replace(/^\.[\\/]/, '') : p);
// renderFiles：每次訊息更新都會叫到；切對話時同步工作目錄、終端機
let filesTimer = 0;
function renderFiles() {
  if (S._shownSid !== S.sid) {
    S._shownSid = S.sid;
    loadWorkdir();
    if (paneOn('paneTerm')) syncTerms(); else for (const id of [...TM.views.keys()]) dropView(id);
  }
  renderSnapshots();
  clearTimeout(filesTimer);
  filesTimer = setTimeout(() => {
    if (paneOn('paneFiles')) refreshTree();
    if (paneOn('paneArts')) renderArts();
    if (paneOn('paneTerm')) renderAgentCmds();
  }, 400);
}

// ---- 檔案樹：只列工作目錄；node_modules、.git、.venv 這類一律不列，.gitignore 列到的預設藏起來
const FT = { root: '', open: new Set(), cache: new Map(), showIgnored: localStorage.getItem('woof.ftIgnored') === '1', sel: '' };
async function listDir(path) {
  const r = await api('GET', `/api/fs/list?path=${encodeURIComponent(path)}&top=${encodeURIComponent(FT.root)}&ignored=${FT.showIgnored ? 1 : 0}`);
  FT.cache.set(normP(path), r);
  return r;
}
async function loadTree() {
  const pane = $('#paneFiles'); if (!pane) return;
  if (!$('#ftTree', pane)) {
    pane.innerHTML = `<div class="ft-hd"><div class="ft-root" id="ftRoot"></div>
        <div class="ft-acts"><span class="btn sm" data-ft="pick" title="換這個對話的工作目錄">換資料夾</span><span class="btn sm" data-ft="more" title="更多">⋯</span></div></div>
      <div class="ft-tool"><input id="ftFilter" placeholder="篩選已展開的檔名"><span class="chip${FT.showIgnored ? ' on' : ''}" data-ft="ignored" title=".gitignore 列到的檔">顯示忽略的</span></div>
      <div class="ft-tree" id="ftTree"></div><div id="snapBox"></div>`;
    $('#ftFilter', pane).oninput = () => drawTree();
  }
  if (!S.workdir) await loadWorkdir();
  FT.root = S.workdir;
  const nm = FT.root.split(/[\\/]/).filter(Boolean).pop() || FT.root;
  $('#ftRoot').innerHTML = `<b>${esc(nm)}</b><small title="${esc(FT.root)}">${esc(FT.root)}${S.wd && S.wd.own ? '' : '・預設'}</small>`;
  if (!FT.root) { $('#ftTree').innerHTML = '<div class="blank">還沒有工作目錄</div>'; return; }
  try { await listDir(FT.root); } catch (e) { $('#ftTree').innerHTML = `<div class="blank">讀不到資料夾：${esc(e.message)}</div>`; return; }
  await Promise.all([...FT.open].map((p) => listDir(p).catch(() => FT.open.delete(p))));
  drawTree();
  renderSnapshots();
}
let treeBusy = false;
async function refreshTree() {
  if (treeBusy || !FT.root || !FT.cache.size) return loadTree();
  treeBusy = true;
  try { await Promise.all([FT.root, ...FT.open].map((p) => listDir(p).catch(() => { FT.open.delete(p); }))); drawTree(); }
  finally { treeBusy = false; }
}
function drawTree() {
  const box = $('#ftTree'); if (!box) return;
  const q = (($('#ftFilter') || {}).value || '').trim().toLowerCase();
  const writes = new Set([...sessionWrites().keys()].map((p) => normP(absP(p))));
  const out = [];
  const walk = (path, depth) => {
    const r = FT.cache.get(normP(path)); if (!r) return;
    for (const e of r.entries) {
      const isOpen = e.dir && FT.open.has(e.path);
      if (q && !e.dir && !e.name.toLowerCase().includes(q)) continue;
      const mod = !e.dir && writes.has(normP(e.path));
      out.push(`<div class="ft-row${e.dir ? ' dir' : ''}${isOpen ? ' open' : ''}${mod ? ' mod' : ''}${FT.sel === e.path ? ' sel' : ''}${e.hidden ? ' hid' : ''}" style="--d:${depth}" data-fp="${esc(e.path)}" data-dir="${e.dir ? 1 : 0}" draggable="true" title="${esc(e.path)}${mod ? '\n這個對話改過' : ''}">`
        + `<i class="ft-ch"></i><span class="ft-n">${esc(e.name)}</span>${e.dir ? '' : `<small>${fmtBytes(e.size)}</small>`}</div>`);
      if (isOpen) walk(e.path, depth + 1);
    }
    if (r.truncated) out.push(`<div class="ft-row note" style="--d:${depth}">只列前 ${r.entries.length} 項</div>`);
    if (r.ignored && !FT.showIgnored && depth === 0) out.push(`<div class="ft-row note" style="--d:${depth}" data-ft="ignored">另有 ${r.ignored} 項被 .gitignore 藏起來，按這裡顯示</div>`);
  };
  walk(FT.root, 0);
  box.innerHTML = out.join('') || `<div class="blank">${q ? '沒有符合的檔名（只篩已展開的資料夾）' : '資料夾是空的'}</div>`;
}
async function toggleDir(path) {
  if (FT.open.has(path)) { for (const p of [...FT.open]) if (normP(p).startsWith(normP(path))) FT.open.delete(p); drawTree(); return; }
  FT.open.add(path);
  try { await listDir(path); } catch (e) { FT.open.delete(path); notify('error', '打不開資料夾', e.message); }
  drawTree();
}
$('#paneFiles').addEventListener('click', (e) => {
  const a = e.target.closest('[data-ft]');
  if (a) {
    const k = a.dataset.ft;
    if (k === 'pick') pickWorkdir();
    if (k === 'ignored') { FT.showIgnored = !FT.showIgnored; localStorage.setItem('woof.ftIgnored', FT.showIgnored ? '1' : '0'); const c = $('.chip[data-ft="ignored"]'); if (c) c.classList.toggle('on', FT.showIgnored); FT.cache.clear(); loadTree(); }
    if (k === 'more') {
      const r = a.getBoundingClientRect();
      ctxMenu(r.left - 120, r.bottom + 4, [
        { label: '重新整理', run: () => { FT.cache.clear(); loadTree(); } },
        { label: '全部收合', run: () => { FT.open.clear(); drawTree(); } },
        '-',
        { label: '在檔案總管開啟', disabled: !D, run: () => D.openPath(FT.root) },
        { label: '在終端開啟', run: () => newTerm(FT.root) },
        { label: '複製路徑', run: () => copyText(FT.root) },
        ...(S.wd && S.wd.own ? ['-', { label: '改回預設工作目錄', hint: S.wd.default, run: () => setWorkdir('') }] : []),
      ]);
    }
    return;
  }
  const row = e.target.closest('.ft-row[data-fp]'); if (!row) return;
  FT.sel = row.dataset.fp;
  $$('.ft-row.sel').forEach((x) => x.classList.remove('sel')); row.classList.add('sel');
  if (row.dataset.dir === '1') toggleDir(row.dataset.fp); else openPreview(row.dataset.fp);
});
$('#paneFiles').addEventListener('dblclick', (e) => {
  const row = e.target.closest('.ft-row[data-fp]'); if (!row || row.dataset.dir === '1' || !D) return;
  D.openPath(row.dataset.fp);
});
$('#paneFiles').addEventListener('dragstart', (e) => {
  const row = e.target.closest('.ft-row[data-fp]'); if (!row) return;
  e.dataTransfer.setData('application/x-woof-path', row.dataset.fp);
  e.dataTransfer.setData('text/plain', row.dataset.fp);
  e.dataTransfer.effectAllowed = 'copy';
});
$('#paneFiles').addEventListener('contextmenu', (e) => {
  const row = e.target.closest('.ft-row[data-fp]'); if (!row) return;
  e.preventDefault();
  const p = row.dataset.fp, dir = row.dataset.dir === '1';
  const rel = FT.root && normP(p).startsWith(normP(FT.root) + '\\') ? p.slice(FT.root.replace(/[\\/]+$/, '').length + 1) : p;
  ctxMenu(e.clientX, e.clientY, [
    ...(dir ? [{ label: FT.open.has(p) ? '收合' : '展開', run: () => toggleDir(p) }, { label: '在終端開啟這裡', run: () => newTerm(p) }, { label: '設成這個對話的工作目錄', run: () => setWorkdir(p) }]
      : [{ label: '預覽', run: () => openPreview(p) }, { label: '用預設程式開啟', disabled: !D, run: () => D.openPath(p) }]),
    { label: '在檔案總管顯示', disabled: !D, run: () => D.showItem(p) },
    '-',
    { label: '插入到輸入框', run: () => insertToInput(quotePath(p)) },
    { label: '複製完整路徑', run: () => copyText(p) },
    { label: '複製相對路徑', hint: rel, run: () => copyText(rel) },
  ]);
});
// 從檔案樹拖到輸入框：插入路徑
document.addEventListener('drop', (e) => {
  const p = e.dataTransfer && e.dataTransfer.getData('application/x-woof-path');
  if (!p || !e.target.closest('.composer')) return;
  e.preventDefault(); e.stopImmediatePropagation();
  insertToInput(quotePath(p));
}, true);

// ---- 預覽：圖片、影音、Markdown、HTML、程式碼與文字；其他檔用預設程式開
const PV_LANG = { js: 'javascript', mjs: 'javascript', cjs: 'javascript', ts: 'typescript', tsx: 'typescript', jsx: 'javascript', py: 'python', json: 'json', toml: 'ini', ini: 'ini', yml: 'yaml', yaml: 'yaml', md: 'markdown', html: 'xml', htm: 'xml', xml: 'xml', svg: 'xml', css: 'css', sh: 'bash', bash: 'bash', ps1: 'powershell', bat: 'dos', cmd: 'dos', c: 'c', h: 'c', cpp: 'cpp', cs: 'csharp', java: 'java', go: 'go', rs: 'rust', rb: 'ruby', php: 'php', sql: 'sql', lua: 'lua', kt: 'kotlin', swift: 'swift' };
const AUD_EXT = /\.(mp3|wav|m4a|ogg|flac)$/i;
// 同一區的其他圖片（產物分頁、檔案樹裡看得到的），看圖器左右切換用；找不到就只看這一張
function imgSiblings(path) {
  const pick = (sel, attr) => [...document.querySelectorAll(sel)].map((x) => x.getAttribute(attr) || '').filter((p) => IMG_EXT.test(p));
  for (const ps of [pick('.art-grid [data-ap]', 'data-ap'), pick('.ft-row[data-fp]', 'data-fp')]) {
    if (ps.includes(path)) return ps.map(fileUrl);
  }
  return [];
}
async function openPreview(path) {
  // 圖片一律用看圖器開（可以縮放、拖曳、旋轉），PNG、JPG、GIF、WebP、BMP 都一樣
  if (IMG_EXT.test(path)) { openViewer({ src: fileUrl(path) }, imgSiblings(path)); return; }
  $$('.pv-bg').forEach((x) => x.remove());
  const name = path.split(/[\\/]/).pop(), ext = (name.split('.').pop() || '').toLowerCase();
  const bg = document.createElement('div'); bg.className = 'pv-bg';
  bg.innerHTML = `<div class="pv"><div class="pv-hd"><div class="pv-t"><b>${esc(name)}</b><small>${esc(path)}</small></div><div class="pv-tg" hidden></div>
    <span class="btn sm" data-pv="insert">插入輸入框</span><span class="btn sm" data-pv="copy">複製路徑</span>${D ? '<span class="btn sm" data-pv="show">在資料夾顯示</span><span class="btn sm" data-pv="open">用預設程式開</span>' : ''}<span class="btn sm" data-pv="close">關閉</span></div>
    <div class="pv-bd"><div class="blank">讀取中…</div></div></div>`;
  document.body.appendChild(bg);
  const bd = $('.pv-bd', bg);
  const close = () => { bg.remove(); document.removeEventListener('keydown', key, true); };
  const key = (e) => { if (e.key === 'Escape') { e.stopPropagation(); close(); } };
  document.addEventListener('keydown', key, true);
  bg.addEventListener('mousedown', (e) => { if (e.target === bg) close(); });
  bg.addEventListener('click', (e) => {
    const b = e.target.closest('[data-pv]'); if (!b) return;
    const k = b.dataset.pv;
    if (k === 'close') close();
    if (k === 'copy') copyText(path);
    if (k === 'insert') { insertToInput(quotePath(path)); close(); }
    if (k === 'show') D.showItem(path);
    if (k === 'open') D.openPath(path);
  });
  const url = fileUrl(path);
  if (IMG_EXT.test(name) || ext === 'svg') { bd.innerHTML = `<div class="pv-img"><img data-img="${esc(path)}" src="${url}" title="點一下放大看" style="cursor:zoom-in"></div>`; $('img', bd).onclick = () => openViewer({ src: url }); $('img', bd).onerror = () => { bd.innerHTML = '<div class="blank">讀不到這張圖（檔案不存在或不在允許的資料夾）</div>'; }; return; }
  if (VID_EXT.test(name)) { bd.innerHTML = `<div class="pv-img"><video src="${url}" controls></video></div>`; return; }
  if (AUD_EXT.test(name)) { bd.innerHTML = `<div class="pv-aud"><audio src="${url}" controls></audio></div>`; return; }
  if (ext === 'pdf') { bd.innerHTML = `<div class="blank">PDF 用預設程式開比較完整<span class="btn sm" data-pv="open">用預設程式開</span></div>`; return; }
  let r;
  try { r = await api('GET', `/api/fs/read?path=${encodeURIComponent(path)}`); }
  catch (e) { bd.innerHTML = `<div class="blank">讀不到：${esc(e.message)}</div>`; return; }
  if (r.binary) { bd.innerHTML = `<div class="blank">這是二進位檔（${fmtBytes(r.size)}），沒辦法直接預覽${D ? '<span class="btn sm" data-pv="open">用預設程式開</span>' : ''}</div>`; return; }
  const note = r.truncated ? `<div class="pv-note">檔案 ${fmtBytes(r.size)}，只顯示前 1 MB</div>` : '';
  const code = () => {
    const lang = PV_LANG[ext];
    let html;
    try { html = lang && hljs.getLanguage(lang) && r.text.length < 400000 ? hljs.highlight(r.text, { language: lang }).value : esc(r.text); } catch { html = esc(r.text); }
    const n = r.text.split('\n').length;
    return note + `<div class="pv-code"><pre class="pv-ln">${Array.from({ length: Math.min(n, 30000) }, (_, i) => i + 1).join('\n')}</pre><pre class="hljs"><code>${html}</code></pre></div>`;
  };
  // HTML 用真正的網址載入：相對路徑的圖片、js、css 才找得到，大檔也是整份
  let page = null;
  if (ext === 'html' || ext === 'htm') { try { page = BASE + (await api('GET', `/api/fs/page?path=${encodeURIComponent(path)}`)).url; } catch {} }
  const views = ext === 'md' || ext === 'markdown' ? { render: () => note + `<div class="pv-md">${md(r.text).outerHTML}</div>`, code }
    : ext === 'html' || ext === 'htm' ? { render: () => (page ? '' : note) + '<iframe class="pv-html" sandbox="allow-scripts"></iframe>', code } : null;
  const draw = (k) => {
    bd.innerHTML = views ? views[k]() : code();
    const fr = $('iframe.pv-html', bd); if (fr) { if (page) fr.src = page; else fr.srcdoc = r.text; }
    const tg = $('.pv-tg', bg);
    if (views) { tg.hidden = false; tg.innerHTML = `<div class="seg sm"><b data-pvv="render" class="${k === 'render' ? 'on' : ''}">預覽</b><b data-pvv="code" class="${k === 'code' ? 'on' : ''}">原始碼</b></div>`; }
  };
  bg.addEventListener('click', (e) => { const v = e.target.closest('[data-pvv]'); if (v) draw(v.dataset.pvv); });
  draw('render');
}

// ---- 產物：這個對話裡模型寫出來的檔、回覆裡提到的圖片影音與文件
const DOC_RE = /(?:(?<![\w:/.])MEDIA:|(?<![\w:/.]))(?:[A-Za-z]:[\\/])[^\s`"'<>|*?]+?\.(pdf|docx?|xlsx?|pptx?|csv|html?|md|txt|zip|svg|json)(?![\w])/gi;
const ART = { filter: localStorage.getItem('woof.artF') || 'all' };
const artKind = (p) => IMG_EXT.test(p) || /\.svg$/i.test(p) ? 'img' : VID_EXT.test(p) || AUD_EXT.test(p) ? 'media' : /\.(pdf|docx?|xlsx?|pptx?|csv|md|txt|html?)$/i.test(p) ? 'doc' : 'code';
let artSeq = 0;
async function renderArts() {
  const pane = $('#paneArts'); if (!pane) return;
  const sid = S.sid, seq = ++artSeq;
  const items = new Map();
  for (const m of S.msgs) {
    for (const b of m.content || []) {
      if (b.type === 'tool_call') {
        const a = b.args || {};
        const p = ['write_file', 'patch', 'Write', 'Edit'].includes(b.name) ? a.path || a.file_path : null;
        if (p) items.set(normP(absP(p)), { req: p, how: b.name === 'patch' || b.name === 'Edit' ? '改過' : '寫出', mid: m.id });
      }
      if (m.role === 'assistant' && b.type === 'text') {
        for (const re of [MEDIA_RE, DOC_RE]) for (const x of String(b.text || '').matchAll(re)) {
          const p = x[0].replace(/^MEDIA:/, '');
          if (!items.has(normP(p))) items.set(normP(p), { req: p, how: '提到', mid: m.id });
        }
      }
    }
  }
  if (!items.size) { pane.innerHTML = '<div class="blank">這個對話還沒有產出檔案<small>模型寫出的檔、回覆裡的圖片影音與文件會集中在這裡</small></div>'; return; }
  let st = [];
  try { st = await api('POST', '/api/fs/stat', { session_id: sid, paths: [...items.values()].map((x) => x.req) }); } catch {}
  if (seq !== artSeq || sid !== S.sid) return;
  const list = [...items.values()].map((x, i) => ({ ...x, ...(st[i] || { path: x.req, exists: false }) })).reverse();
  const counts = { all: list.length, img: 0, media: 0, doc: 0, code: 0 };
  for (const x of list) counts[x.kind = artKind(x.path)] += 1;
  const shown = list.filter((x) => ART.filter === 'all' || x.kind === ART.filter);
  const tabs = [['all', '全部'], ['img', '圖片'], ['media', '影音'], ['doc', '文件'], ['code', '程式碼']].filter(([k]) => k === 'all' || counts[k]);
  const imgs = shown.filter((x) => x.kind === 'img' && x.exists && x.allowed);
  const rest = shown.filter((x) => !imgs.includes(x));
  pane.innerHTML = `<div class="art-f">${tabs.map(([k, n]) => `<span class="chip${ART.filter === k ? ' on' : ''}" data-artf="${k}">${n} ${counts[k]}</span>`).join('')}</div>`
    + (imgs.length ? `<div class="art-grid">${imgs.map((x) => `<div class="art-img" data-ap="${esc(x.path)}" title="${esc(x.path)}"><img loading="lazy" src="${fileUrl(x.path)}"><span>${esc(x.path.split(/[\\/]/).pop())}</span></div>`).join('')}</div>` : '')
    + rest.map((x) => {
      const ext = (x.path.split('.').pop() || '').slice(0, 4).toUpperCase();
      return `<div class="file art${x.exists ? '' : ' gone'}" data-ap="${esc(x.path)}" title="${esc(x.path)}"><div class="fi">${esc(ext)}</div><span>${esc(x.path.split(/[\\/]/).pop())}<small>${x.exists ? `${x.how}・${fmtBytes(x.size)}・${fmtTime(x.mtime)}` : '檔案已不存在'}</small></span></div>`;
    }).join('');
}
$('#paneArts').addEventListener('click', (e) => {
  const f = e.target.closest('[data-artf]'); if (f) { ART.filter = f.dataset.artf; localStorage.setItem('woof.artF', ART.filter); renderArts(); return; }
  const a = e.target.closest('[data-ap]'); if (a && !a.classList.contains('gone')) openPreview(a.dataset.ap);
});
$('#paneArts').addEventListener('contextmenu', (e) => {
  const a = e.target.closest('[data-ap]'); if (!a) return;
  e.preventDefault();
  const p = a.dataset.ap, gone = a.classList.contains('gone');
  ctxMenu(e.clientX, e.clientY, [
    { label: '預覽', disabled: gone, run: () => openPreview(p) },
    { label: '用預設程式開啟', disabled: gone || !D, run: () => D.openPath(p) },
    { label: '在檔案總管顯示', disabled: gone || !D, run: () => D.showItem(p) },
    '-',
    { label: '插入到輸入框', run: () => insertToInput(quotePath(p)) },
    { label: '複製路徑', run: () => copyText(p) },
    '-',
    { label: '複製圖片', disabled: gone || !D || !D.readImage, run: () => copyImageFile(p) },
    { label: '圖片另存為…', disabled: gone || !D, run: async () => { const f = await D.saveImage(p); if (f) notify('ok', '已另存', f); } },
  ]);
});
// 複製圖片到剪貼簿：主行程把圖轉成 PNG 位元組，這裡用 ClipboardItem 寫進去
async function copyImageFile(p, name) {
  try {
    const r = await D.readImage(p);
    if (!r || !r.ok) return notify('error', '複製失敗', '檔案不存在或讀不到這張圖');
    const bytes = r.bytes instanceof Uint8Array ? r.bytes : new Uint8Array(r.bytes);
    const blob = new Blob([bytes], { type: r.mime || 'image/png' });
    await navigator.clipboard.write([new ClipboardItem({ [blob.type]: blob })]);
    notify('ok', '已複製圖片', name || '');
  } catch (e) { notify('error', '複製失敗', e.message); }
}
// 圖片右鍵：複製圖片、複製位址、另存新檔（畫面在 woof:// 底下，複製圖片要交給主行程處理）
function imgMenuItems(p, src) {
  const name = (p || '').split(/[\\/]/).pop() || 'image.png';
  return [
    { label: '複製圖片', disabled: !D || !D.readImage, run: () => copyImageFile(p, name) },
    { label: '複製圖片位址', run: () => copyText(p) },
    '-',
    { label: '圖片另存為…', run: async () => {
        if (D && D.saveImage) { const f = await D.saveImage(p); if (f) notify('ok', '已另存', f); return; }
        const a = document.createElement('a'); a.href = src; a.download = name; a.click();
      } },
  ];
}
// 對話區以外（預覽視窗、寵物欄）的本機檔案連結也能點
document.addEventListener('click', (e) => {
  const fl = e.target.closest('a.flink');
  if (!fl || fl.closest('#chat')) return;
  e.preventDefault(); e.stopPropagation(); openFlink(fl);
}, true);
async function openFlink(fl) {
  if (!fl.dataset.path && fl.dataset.rel) await resolveRels(fl.parentElement || document.body);
  openFileLink(flinkPath(fl));
}
// 點本機檔案連結：圖片在看圖器開，其他在右側預覽開；預覽不了的（例如 exe）交給系統
async function openFileLink(p) {
  if (IMG_EXT.test(p)) { openViewer({ src: fileUrl(p) }); return; }
  // 資料夾：在檔案總管開（以前沒副檔名一律送預覽，資料夾讀不到內容就 404）
  let isDir = /[\\/]$/.test(p);
  if (!isDir && !/\.[a-z0-9]{1,5}$/i.test(p)) {
    try { const st = await api('POST', '/api/fs/stat', { session_id: S.sid, paths: [p] }); isDir = !!(st[0] && st[0].dir); } catch {}
  }
  if (isDir) { if (D && D.openPath) D.openPath(p); else notify('warn', '這是資料夾', p); return; }
  if (/\.(html?|md|txt|json|toml|ya?ml|csv|log|py|js|ts|css|svg|pdf|xml|ini|bat|sh|ps1)$/i.test(p) || !/\.[a-z0-9]{1,5}$/i.test(p)) {
    if (typeof openPreview === 'function') { openPreview(p); return; }
  }
  if (D && D.openPath) D.openPath(p); else window.open(fileUrl(p), '_blank');
}
// 圖片複製：桌面版新外殼走主行程；舊外殼或網路圖，就自己抓下來轉 PNG 放剪貼簿
async function copyImageSrc(src, name) {
  try {
    const r = await fetch(src);
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const bmp = await createImageBitmap(await r.blob());
    const cv = document.createElement('canvas'); cv.width = bmp.width; cv.height = bmp.height;
    cv.getContext('2d').drawImage(bmp, 0, 0);
    const blob = await new Promise((ok) => cv.toBlob(ok, 'image/png'));
    await navigator.clipboard.write([new ClipboardItem({ 'image/png': blob })]);
    notify('ok', '已複製圖片', name || '');
  } catch (e) { notify('error', '複製失敗', e.message); }
}
// 對話區右鍵：有選字＝複製選取；在連結上＝開啟／複製連結；在圖片上＝複製圖片；其他＝複製整則
// ---- 離線英翻中（Firefox 的 Bergamot 模型，只用 CPU）：第一次用才下載、載入；閒置自動卸載
const TR_KINDS = ['wasm', 'model', 'lex', 'srcvocab', 'trgvocab'];
const TR = { w: null, st: 'off', ready: null, idle: 0, seq: 0, wait: {}, ms: 0, err: '' };
const TR_DEF = { on: true, preload: false, idle: 5 };
function trPrefs() { try { return { ...TR_DEF, ...JSON.parse(localStorage.getItem('woof.translate') || '{}') }; } catch { return { ...TR_DEF }; } }
function trSavePrefs(p) { localStorage.setItem('woof.translate', JSON.stringify({ ...trPrefs(), ...p })); }
function trRender() { const box = $('#trSec'); if (box) renderTranslateSec(box.parentElement); }
async function trFiles() {
  let s = await api('GET', '/api/translate');
  if (!s.ready) {
    s = await api('POST', '/api/translate/download');
    TR.st = 'download'; trRender();
    while (!s.ready) {
      await new Promise((r) => setTimeout(r, 800));
      s = await api('GET', '/api/translate');
      if (s.job.state === 'error') throw new Error(s.job.error || '下載失敗');
      TR.dl = s.job.total ? s.job.done / s.job.total : 0; trRender();
    }
    TR.st = 'loading'; trRender();
  }
  const files = {};
  await Promise.all(TR_KINDS.map(async (k) => {
    const r = await fetch(`${BASE}/api/translate/file/${k}`, { headers: { 'x-woof-token': TOKEN } });
    if (!r.ok) throw new Error('讀不到模型檔');
    files[k] = await r.arrayBuffer();
  }));
  return files;
}
function trLoad() {
  if (TR.ready) return TR.ready;
  TR.st = 'loading'; TR.err = ''; trRender();
  TR.ready = (async () => {
    const [glue, wsrc, files] = await Promise.all([
      fetch('vendor/bergamot/bergamot-translator.js').then((r) => r.text()),
      fetch('translate-worker.js').then((r) => r.text()), trFiles()]);
    const url = URL.createObjectURL(new Blob([glue, '\n', wsrc], { type: 'text/javascript' }));
    const w = new Worker(url);
    URL.revokeObjectURL(url);
    await new Promise((resolve, reject) => {
      w.onmessage = (e) => {
        const d = e.data || {};
        if (d.type === 'ready') { TR.ms = d.ms; resolve(); }
        else if (d.type === 'error') reject(new Error(d.error));
        else if (d.id && TR.wait[d.id]) { const p = TR.wait[d.id]; delete TR.wait[d.id]; d.type === 'done' ? p.res(d.text) : p.rej(new Error(d.error)); }
      };
      w.onerror = (e) => reject(new Error(e.message || '翻譯引擎出錯'));
      w.postMessage({ type: 'init', files }, Object.values(files));
    });
    TR.w = w; TR.st = 'ready'; trTouch(); trRender();
  })().catch((e) => { trUnload(); TR.err = e.message; trRender(); throw e; });
  return TR.ready;
}
function trUnload() {
  if (TR.w) TR.w.terminate();
  for (const p of Object.values(TR.wait)) p.rej(new Error('翻譯已卸載'));
  Object.assign(TR, { w: null, ready: null, st: 'off', wait: {} });
  clearTimeout(TR.idle); trRender();
}
function trTouch() { clearTimeout(TR.idle); const m = Number(trPrefs().idle) || 0; if (m > 0 && TR.w) TR.idle = setTimeout(trUnload, m * 60000); }
async function trText(text) {
  await trLoad();
  const id = ++TR.seq;
  try { return await new Promise((res, rej) => { TR.wait[id] = { res, rej }; TR.w.postMessage({ type: 'tr', id, text }); }); }
  finally { trTouch(); }
}
function trShow(text, title = '翻譯') {
  let out = '';
  modal({
    title, wide: true, ok: '複製翻譯', cancel: '關閉',
    body: `<div class="tr-out md muted">${TR.w ? '翻譯中…' : '載入翻譯模型中…（第一次要下載約 55 MB）'}</div>`,
    onOpen: async (m) => {
      const box = $('.tr-out', m);
      try { out = await trText(text); box.classList.remove('muted'); box.replaceChildren(md(out)); }
      catch (e) { box.textContent = '翻譯失敗：' + e.message; }
    },
    onOk: () => { if (out) copyText(out); return !!out; },
  });
}
setTimeout(() => { const p = trPrefs(); if (p.on && p.preload) trLoad().catch(() => {}); }, 3000);
async function renderTranslateSec(box) {
  const p = trPrefs();
  let s = {};
  try { s = await api('GET', '/api/translate'); } catch (e) { s = { ready: false, bytes: 0, job: {} }; }
  const st = { off: '沒有載入', loading: '載入中…', download: `下載中… ${Math.round((TR.dl || 0) * 100)}%`, ready: `已載入（約 350 MB 記憶體）${TR.ms ? `，載入花 ${(TR.ms / 1000).toFixed(1)} 秒` : ''}` }[TR.st];
  const seg = (k, opts) => `<div class="seg" data-trseg="${k}">${opts.map(([v, n]) => `<b data-v="${v}" class="${p[k] === v ? 'on' : ''}">${n}</b>`).join('')}</div>`;
  const row = (t, h, ctl) => `<div class="frow"><div><b>${t}</b><small>${h}</small></div><div class="fctl">${ctl}</div></div>`;
  box.innerHTML = `<div class="card" id="trSec" data-f="trSec">
      ${row('右鍵翻譯', '在對話裡選取文字或在思考區塊上按右鍵，會出現「翻譯成中文」。關掉後選單不顯示，也不會載入模型。', seg('on', [[true, '開'], [false, '關']]))}
      ${row('目前狀態', `${esc(st)}${TR.err ? `<br><span class="t-rl">${esc(TR.err)}</span>` : ''}`, `<span class="btn" data-trload>${TR.st === 'ready' ? '已載入' : '現在載入'}</span><span class="btn" data-trunload>現在卸載</span>`)}
      ${row('WOOF 開啟時就載入', '開了之後每次開 WOOF 就先載入，第一次翻譯不用等；但會一直佔記憶體（除非閒置卸載）。', seg('preload', [[true, '開'], [false, '關']]))}
      ${row('閒置幾分鐘自動卸載', '這麼久沒翻譯就卸載，把記憶體還給系統；0＝不自動卸載。再翻譯時重新載入（約 1 秒）。', `<label class="cin"><input type="number" data-tridle min="0" max="1440" value="${Number(p.idle) || 0}"><span>分鐘</span></label>`)}
      ${row('模型檔', s.ready ? `已下載 ${fmtBytes(s.bytes)}（Mozilla Firefox 的英翻繁中模型 ${esc(s.version)} 版），放在 data/translate/` : '還沒下載。第一次載入時自動下載約 55 MB，逐一核對檔案。', s.ready ? '<span class="btn" data-trdel>刪除模型檔</span>' : '')}
      <div class="cmp-foot"><span class="muted">翻譯在這台電腦上跑，只用 CPU，不連網、不送給模型、不存進對話。品質夠看懂大意，專有名詞偶爾會翻錯。</span></div>
    </div>`;
  box.onclick = async (e) => {
    const sb = e.target.closest('[data-trseg] b');
    if (sb) {
      const k = sb.closest('[data-trseg]').dataset.trseg; trSavePrefs({ [k]: sb.dataset.v === 'true' });
      if (k === 'on' && sb.dataset.v !== 'true') trUnload();
      return renderTranslateSec(box);
    }
    if (e.target.closest('[data-trload]')) { trLoad().catch((err) => notify('error', '載入失敗', err.message)); return; }
    if (e.target.closest('[data-trunload]')) { trUnload(); return; }
    if (e.target.closest('[data-trdel]')) {
      if (!await confirmBox('刪除翻譯模型檔？', '會先卸載，之後要翻譯時重新下載約 55 MB。', { danger: true, ok: '刪除' })) return;
      trUnload(); await api('DELETE', '/api/translate'); renderTranslateSec(box);
    }
  };
  box.onchange = (e) => {
    const i = e.target.closest('[data-tridle]');
    if (i) { trSavePrefs({ idle: Math.max(0, Math.min(1440, Number(i.value) || 0)) }); trTouch(); }
  };
}
function chatCtxItems(e) {
  const items = [];
  const sel = String(window.getSelection() || '');
  const inBox = e.target.closest('#chat, #petHist, #petStage, .pv-body, #taskBar');
  if (sel.trim()) items.push({ icon: 'copy', label: '複製', hint: 'Ctrl+C', run: () => copyText(sel) });
  const fl = e.target.closest('a.flink');
  if (fl) {
    const p = flinkPath(fl);
    items.push({ label: '預覽', run: () => openFileLink(p) });
    if (D && D.openPath) items.push({ label: '用預設程式開啟', run: () => D.openPath(p) });
    if (D && D.showItem) items.push({ label: '在資料夾中顯示', run: () => D.showItem(p.replace(/\//g, '\\')) });
    items.push({ icon: 'copy', label: '複製路徑', run: () => copyText(p) });
  }
  const a = !fl && e.target.closest('a[href]');
  if (a) {
    items.push({ label: '開啟連結', run: () => openExtChecked(a.href) });
    items.push({ icon: 'copy', label: '複製連結', run: () => copyText(a.href) });
  }
  const im = e.target.closest('img');
  if (im && im.src && !im.closest('.charc')) {
    const p = im.dataset.img || viewerPath(im.src);
    const name = (p || im.alt || 'image.png').split(/[\\/]/).pop();
    if (items.length) items.push('-');
    items.push({ icon: 'copy', label: '複製圖片', run: () => (p && D && D.readImage ? copyImageFile(p, name) : copyImageSrc(im.src, name)) });
    items.push({ label: '看大圖', run: () => openViewer(im) });
    if (p) {
      items.push({ label: '圖片另存為…', run: async () => {
        if (D && D.saveImage) { const f = await D.saveImage(p); if (f) notify('ok', '已另存', f); return; }
        const x = document.createElement('a'); x.href = im.src; x.download = name; x.click();
      } });
      items.push({ label: '複製圖片路徑', run: () => copyText(p) });
    }
  }
  const th = e.target.closest('#chat details.think');
  if (th && !th.classList.contains('hidden')) {
    const t = th._th != null ? th._th : (th.dataset.sk === 'live-think' ? ((S.live[S.sid] || {}).thinking || '') : (($('.tx', th) || {}).textContent || ''));
    if (t.trim()) {
      if (items.length) items.push('-');
      items.push({ icon: 'copy', label: `複製思考過程（${t.length} 字）`, run: () => copyText(t) });
      if (trPrefs().on && !sel.trim()) items.push({ label: '翻譯思考過程成中文', run: () => trShow(t, '思考過程（翻譯）') });
    }
  }
  const msg = inBox && e.target.closest('#chat .msg');
  if (msg && !im) {
    const text = msg.classList.contains('user') ? (($('.bubble', msg) || {}).innerText || '') : msg.classList.contains('bot') ? msgCopyText(msg) : (msg.innerText || '');
    if (text.trim()) { if (items.length) items.push('-'); items.push({ icon: 'copy', label: '複製這則訊息', run: () => copyText(text) }); }
    if (msg._text && msg._all && msg._all !== msg._text) items.push({ icon: 'copy', label: '複製整則（含思考和工具）', run: () => copyText(msg._all) });
  }
  const pr = e.target.closest('pre');
  if (pr && !sel.trim()) items.push({ icon: 'copy', label: '複製程式碼', run: () => copyText((pr.querySelector('code') || pr).innerText) });
  if (sel.trim() && e.target.closest('#chat') && $('#input')) items.push({ label: '引用到輸入框', run: () => insertToInput(sel.split('\n').map((l) => '> ' + l).join('\n') + '\n') });
  if (sel.trim() && trPrefs().on) items.push({ label: '翻譯選取的文字成中文', run: () => trShow(sel) });
  return items;
}
document.addEventListener('contextmenu', (e) => {
  if (e.target.closest('input, textarea, [contenteditable]')) return;
  if (e.target.closest('#chat, #petHist, #petStage, .pv-body, #viewer') && !e.target.closest('.pop')) {
    const items = chatCtxItems(e);
    if (items.length) { e.preventDefault(); ctxMenu(e.clientX, e.clientY, items); }
    return;
  }
});
document.addEventListener('contextmenu', (e) => {
  if (e.defaultPrevented) return;
  const im = e.target.closest('img[data-img]');
  if (!im || e.target.closest('#paneArts')) return;
  e.preventDefault();
  ctxMenu(e.clientX, e.clientY, imgMenuItems(im.dataset.img, im.src));
});
$('#paneArts').addEventListener('dragstart', (e) => {
  const a = e.target.closest('[data-ap]'); if (!a) return;
  e.dataTransfer.setData('application/x-woof-path', a.dataset.ap); e.dataTransfer.setData('text/plain', a.dataset.ap);
});
// 工作區快照：模型用 write_file／patch 改檔前存的原檔；可以把檔案還原到某則訊息之前（只動檔案，不動對話）
const SNAP_ST = { changed: ['t-rl', '已修改'], created: ['t-ok', '新建'], deleted: ['t-ex', '已刪除'], same: ['t-off', '與快照相同'], unknown: ['t-off', '未比對'] };
let snapTimer = 0;
function renderSnapshots() { clearTimeout(snapTimer); snapTimer = setTimeout(loadSnapshots, 250); }
async function loadSnapshots() {
  const box = $('#snapBox'); if (!box) return;
  const sid = S.sid; if (!sid) { box.innerHTML = ''; return; }
  let r; try { r = await api('GET', `/api/sessions/${sid}/snapshots`); } catch { return; }
  if (sid !== S.sid) return;
  const cps = r.checkpoints.filter((c) => c.mid !== '_undo' && c.files.length).reverse();
  const undo = r.checkpoints.find((c) => c.mid === '_undo');
  const base = (p) => p.split(/[\\/]/).pop();
  let h = '';
  if (undo && undo.files.length) h += `<div class="snap-undo"><span>剛才還原了 ${undo.files.length} 個檔</span><a data-snap-undo>撤銷還原</a></div>`;
  if (cps.length) {
    h += '<div class="sec">檔案快照<small>模型改檔前自動存的原檔。只還原檔案，不動對話。</small></div>';
    h += cps.map((c, i) => `<div class="snap" data-mid="${c.mid}">
      <div class="snap-hd"><span class="snap-n">${cps.length - i}</span><span class="snap-t" title="${esc(c.text)}">${esc(c.text || (c.gone ? '（訊息已回溯）' : '訊息'))}</span><span class="snap-time">${fmtTime(c.created)}</span></div>
      ${c.files.map((f) => { const st = SNAP_ST[f.state] || SNAP_ST.unknown; return `<div class="snap-f" title="${esc(f.path)}"><span class="snap-fn">${esc(base(f.path))}</span><span class="tag ${st[0]}">${f.existed ? st[1] : (f.state === 'same' ? '已不存在' : '新建')}</span>${f.state === 'same' || f.skipped ? '' : `<a data-snap-file="${esc(f.path)}" title="只還原這個檔">還原</a>`}</div>`; }).join('')}
      <div class="snap-acts"><span class="btn sm" data-snap-all title="把這些檔還原成這則訊息送出前的樣子；之後的快照一併用掉">還原到這則之前</span></div></div>`).join('');
  }
  box.innerHTML = h;
}
$('#paneFiles').addEventListener('click', async (e) => {
  const u = e.target.closest('[data-snap-undo]'), all = e.target.closest('[data-snap-all]'), one = e.target.closest('[data-snap-file]');
  if (!u && !all && !one) return;
  e.stopPropagation();
  const sid = S.sid;
  try {
    let r;
    if (u) r = await api('POST', `/api/sessions/${sid}/snapshots/undo`);
    else {
      const mid = +e.target.closest('[data-mid]').dataset.mid;
      const path = one ? one.dataset.snapFile : '';
      const ok = await modal({ title: path ? '還原這個檔？' : '還原檔案？', danger: true, ok: '還原',
        desc: path ? `${path}\n會變回這則訊息送出前的內容。` : '這則訊息之後模型改過的檔，都會變回送出前的樣子；原本不存在的會刪掉。對話不會變。還原後可以撤銷一次。' });
      if (!ok) return;
      r = await api('POST', `/api/sessions/${sid}/snapshots/restore`, { message_id: mid, path });
    }
    notify(r.notes.length && !r.restored.length ? 'warn' : 'ok', u ? `已撤銷，${r.restored.length} 個檔回到還原前` : `已還原 ${r.restored.length} 個檔`, r.notes.join('\n'));
    loadSnapshots();
  } catch (err) { notify('error', '還原失敗', err.message); }
}, true);


// ------------------------------------------------------------------ 插件頁（清單）
const KIND_LABEL = { provider: '模型連線', engine: '引擎', tool: '工具', hook: '掛鉤', search: '搜尋', connector: '連接器', ui: '介面' };
const HOOK_LABEL = { build_prompt: '系統提示', before_request: '送出前', before_tool: '工具前', after_tool: '工具後', on_message: '收到訊息', on_session: '對話事件', prepare_turn: '回合開始', force_compact: '壓縮', mcp_status: 'MCP 狀態', plugin_unload: '卸載' };
// 有專屬設定頁的欄位（plugin.toml 標 in_settings）不在插件頁重複，改成一行連到那一頁
function pluginForm(p) {
  const owned = {};
  for (const [key, f] of Object.entries(p.settings_schema || {})) if (f.in_settings) (owned[f.in_settings] = owned[f.in_settings] || []).push(f.label ? String(f.label).split(/[（：(:]/)[0] : key);
  const links = Object.entries(owned).map(([sec, names]) => {
    const t = (SECTIONS.find((x) => x[0] === sec) || [, sec])[1];
    const what = names.length > 2 ? `${names.length} 項設定` : names.join('、');
    return `<label>設定</label><div class="pf-owned" title="${esc(names.join('、'))}">${esc(what)}在<span class="genp-doc" data-goset="${esc(sec)}">「設定 → ${esc(t)}」</span>調</div>`;
  }).join('');
  return links + Object.entries(p.settings_schema || {}).filter(([, f]) => !f.in_settings).map(([key, f]) => {
    const v = p.settings[key] ?? f.default ?? '';
    let ctl;
    if (f.type === 'select') ctl = `<select data-set="${key}">${(f.options || []).map((o) => `<option${String(o) === String(v) ? ' selected' : ''}>${esc(o)}</option>`).join('')}</select>`;
    else if (f.type === 'bool' || f.type === 'boolean') ctl = `<span class="sw sm${v ? ' on' : ''}" data-setsw="${key}"></span>`;
    else if (f.type === 'model') ctl = modelSelectHtml(key, v, p.name, f.filter);
    else if (f.type === 'order') ctl = orderHtml(key, v, f.options || []);
    else if (f.type === 'models') ctl = modelsMultiHtml(key, v, p.name, f.filter);
    else if (String(v).includes(NL) || f.type === 'textarea') ctl = `<textarea data-set="${key}" rows="4">${esc(v)}</textarea>`;
    else ctl = `<input data-set="${key}" data-type="${f.type || 'text'}" value="${esc(v)}"${f.type === 'secret' ? ' type="password"' : ''}>`;
    return `<label>${esc(f.label || key)}${f.help ? `<small>${esc(f.help)}</small>` : ''}</label><div>${ctl}</div>`;
  }).join('');
}
function renderPlugins() {
  const sig = (S.plugins || []).map((p) => `${p.name}${p.enabled}${p.loaded}`).join('|');
  if (sig !== S.toolsSig) { S.toolsSig = sig; loadToolsAll(); }
  const q = ($('#plugSearch').value || '').trim().toLowerCase();
  const kinds = {};
  for (const p of S.plugins) for (const k of p.kinds.length ? p.kinds : ['其他']) kinds[KIND_LABEL[k] || k] = (kinds[KIND_LABEL[k] || k] || 0) + 1;
  const bad = S.plugins.filter((p) => p.error).length;
  const tabs = [['全部', S.plugins.length], ...Object.entries(kinds)];
  if (bad) tabs.push(['有問題', bad]);
  $('#plugFilters').innerHTML = tabs.map(([k, n]) => `<span class="${S.plugFilter === k ? 'on' : ''}" data-k="${esc(k)}">${esc(k)}<small>${n}</small></span>`).join('');
  const list = S.plugins.filter((p) => (S.plugFilter === '全部' || (S.plugFilter === '有問題' ? p.error : p.kinds.some((k) => (KIND_LABEL[k] || k) === S.plugFilter)))
    && (!q || `${p.name} ${p.description}`.toLowerCase().includes(q)));
  $('#plugGrid').innerHTML = list.map((p) => {
    const st = p.error ? '<span class="tag t-ex">載入失敗</span>' : !p.enabled ? '<span class="tag t-off">已停用</span>' : p.loaded ? '<span class="tag t-ok">運作中</span>' : '<span class="tag t-rl">未載入</span>';
    const open = S.openPlugins.has(p.name);
    const pv = p.provides || {};
    const codes = (arr, map = {}) => arr && arr.length ? arr.map((x) => `<code>${esc(map[x] || x)}</code>`).join('') : '<span>—</span>';
    const detail = `<div class="pdetail">`
      + (pv.backends && pv.backends.length ? `<div><span>模型連線</span><div>${codes(pv.backends, BACKEND_LABEL)}</div></div>` : '')
      + (pv.hooks && pv.hooks.length ? `<div><span>掛鉤</span><div>${codes(pv.hooks, HOOK_LABEL)}</div></div>` : '')
      + `<div><span>位置</span><div class="mono">${esc(p.path || '')}</div></div></div>`;
    return `<div class="prow${p.error ? ' err' : ''}${p.enabled ? '' : ' off'}${open ? ' open' : ''}" data-name="${esc(p.name)}">`
      + `<div class="pmain">`
      + `<span class="sw${p.enabled ? ' on' : ''}" title="${p.enabled ? '停用' : '啟用'}"></span>`
      + `<span class="pname"><b>${esc(p.name)}</b><span class="kinds">${p.kinds.map((k) => `<i>${esc(KIND_LABEL[k] || k)}</i>`).join('')}</span></span>`
      + `<span class="pdesc" title="${esc(p.description)}">${esc(p.description)}</span>`
      + `<span class="pst">${st}</span><span class="pver">v${esc(p.version)}</span>`
      + `<span class="pchev">${ico('right')}</span></div>`
      + (p.error ? `<div class="perr">${esc(p.error)}</div>` : '')
      + `<div class="pform">${detail}${pluginForm(p)}<div class="pacts">`
      + `<span class="btn sm" data-pact="folder">${ico('folder')}開啟資料夾</span>`
      + `<span class="grow"></span><span class="btn sm danger" data-pact="remove">${ico('trash')}移除</span></div></div></div>`;
  }).join('') || `<div class="blank">${q ? '找不到符合的插件' : '沒有插件'}</div>`;
}
$('#plugFilters').onclick = (e) => { const k = e.target.closest('[data-k]'); if (k) { S.plugFilter = k.dataset.k; renderPlugins(); } };
$('#plugSearch').addEventListener('input', renderPlugins);
$('#plugGrid').addEventListener('click', async (e) => {
  const row = e.target.closest('.prow'); if (!row) return;
  const name = row.dataset.name;
  const p = S.plugins.find((x) => x.name === name);
  if (e.target.closest('.pmain > .sw')) {
    const on = !e.target.closest('.sw').classList.contains('on');
    try {
      const r = await api('POST', `/api/plugins/${name}`, { enabled: on });
      if (r.error) notify('error', `${name} 載入失敗`, r.error); else notify('ok', `${name} 已${on ? '啟用' : '停用'}`);
    } catch (err) { notify('error', `${name} 切換失敗`, err.message); }
    return;
  }
  const go = e.target.closest('[data-goset]');
  if (go) { openSettings(go.dataset.goset); return; }
  const sw = e.target.closest('[data-setsw]');
  if (sw) { sw.classList.toggle('on'); savePluginSetting(name, sw.dataset.setsw, sw.classList.contains('on')); return; }
  const act = e.target.closest('[data-pact]');
  if (act) {
    if (act.dataset.pact === 'folder' && D && p) D.openPath(p.path);
    if (act.dataset.pact === 'remove') {
      if (!await confirmBox(`移除插件 ${name}`, '資料夾會移到 data/trash，需要時可以搬回 plugins 再重新載入。', { ok: '移除', danger: true })) return;
      try { await api('DELETE', `/api/plugins/${name}`); S.openPlugins.delete(name); notify('ok', `已移除 ${name}`); }
      catch (err) { notify('error', '移除失敗', err.message); }
    }
    return;
  }
  if (e.target.closest('.pmain')) {
    row.classList.toggle('open');
    row.classList.contains('open') ? S.openPlugins.add(name) : S.openPlugins.delete(name);
  }
});
// ---- 工具開關：併入插件頁，每個插件底下列它的工具（全域同一份停用清單）
async function loadToolsAll() {
  if (S.toolsLoading) return;
  S.toolsLoading = true;
  try { S.toolsAll = await api('GET', '/api/tools'); } catch (e) { S.toolsAll = []; notify('error', '讀不到工具清單', e.message); }
  S.toolsLoading = false;
  renderPlugins();
}
function toolRows(p) {
  if (!S.toolsAll) return '<span>讀取中…</span>';
  const ts = S.toolsAll.filter((t) => t.plugin === p.name);
  if (!ts.length) return p.loaded ? '<span>這個插件沒有提供工具</span>' : '<span>啟用後才會列出</span>';
  return p.name === 'mcp_client' ? mcpDirectory(ts,toolSettingRow) : ts.map(toolSettingRow).join('');
}
async function toggleToolGlobal(name) {
  const next = (S.toolsAll || []).map((t) => (t.name === name ? { ...t, enabled: !t.enabled } : t));
  const hit = next.find((t) => t.name === name);
  if (!hit) return;
  const gpt = name === GPT_IMAGE_TOOL;
  if (gpt && hit.enabled && !await confirmBox('啟用image_generate2-GPT？',
    '使用已連接的 ChatGPT／Codex 授權生圖，可能消耗訂閱額度。', { ok: '啟用' })) return;
  try {
    const patch = gpt ? { gpt_image_enabled: hit.enabled } : { disabled: next.filter((t) => !t.enabled).map((t) => t.name) };
    if (name === 'computer_use') patch.computer_use_enabled = hit.enabled;
    S.toolsAll = await api('POST', '/api/tools', patch);
    notify('ok', `${toolSwitchLabel(name)} 已${hit.enabled ? '啟用' : '停用'}`, '進行中的對話下一則會告訴模型，工具清單壓縮時才換（快取不斷）');
  } catch (e) { notify('error', '切換失敗', e.message); }
  renderPlugins();
}
// ---- 插件設定的兩種新控制項：模型選單、有順序的清單
function modelSelectHtml(key, v, name, filt) {
  const filter = filt === 'vision' ? (m) => !!m.vision : (filt === 'image' || filt === 'video') ? (m) => m.kind === filt : (m) => m.kind !== 'image' && m.kind !== 'video';
  const blank = filt === 'image' ? '自動：第一個有 key 的生圖模型' : filt === 'video' ? '自動：第一個有 key 的影片模型' : '跟著對話目前的模型';
  return mpPairHtml(`plug:${name}:${key}`, v, { filter, blank, set: (mid) => savePluginSetting(name, key, mid) });
}
function orderHtml(key, v, options, names = {}) {
  const on = String(v || '').split(',').map((x) => x.trim()).filter(Boolean);
  const all = [...on, ...options.filter((o) => !on.includes(o))];
  return `<div class="ordlist" data-order="${key}"><input type="hidden" data-set="${key}" value="${esc(on.join(','))}">`
    + all.map((o) => `<div class="ordi"><span class="sw sm${on.includes(o) ? ' on' : ''}" data-ordon="${esc(o)}"></span>${names[o] ? `<span class="ordn">${esc(names[o])}</span>` : `<code>${esc(o)}</code>`}<span class="ordmv"><b data-ordmv="-1" title="往前">↑</b><b data-ordmv="1" title="往後">↓</b></span></div>`).join('')
    + '</div>';
}
// 多選模型（例如子代理可指派的模型）：只列聊天模型，顯示名稱＋模型商
function modelsMultiHtml(key, v, name, filter) {
  const f = filter === 'api' ? (m) => m.provider !== 'claude_cli' : null;
  return mchkHtml(`plug:${name}:${key}`, v, { filter: f, set: (list) => savePluginSetting(name, key, list.join(',')) });
}
function orderEdit(b) {
  const box = b.closest('[data-order]');
  const row = b.closest('.ordi');
  if (b.dataset.ordon !== undefined) b.classList.toggle('on');
  if (b.dataset.ordmv) {
    const d = Number(b.dataset.ordmv);
    const sib = d < 0 ? row.previousElementSibling : row.nextElementSibling;
    if (sib) { if (d < 0) sib.before(row); else sib.after(row); }
  }
  const hid = box.querySelector('input[data-set]');
  hid.value = [...box.querySelectorAll('.ordi')].filter((x) => x.querySelector('[data-ordon]').classList.contains('on')).map((x) => x.querySelector('[data-ordon]').dataset.ordon).join(',');
  hid.dispatchEvent(new Event('change', { bubbles: true }));
}
// capture：工具開關與排序不要觸發整列展開／收合
$('#plugGrid').addEventListener('click', (e) => {
  const tsw = e.target.closest('[data-tsw]');
  if (tsw) { e.stopPropagation(); toggleToolGlobal(tsw.dataset.tsw); return; }
  const ob = e.target.closest('[data-ordon],[data-ordmv]');
  if (ob) { e.stopPropagation(); orderEdit(ob); }
}, true);
async function savePluginSetting(name, key, v, quiet) {
  const p = S.plugins.find((x) => x.name === name);
  try {
    const r = await api('POST', `/api/plugins/${name}`, { settings: { [key]: v } });
    if (p && r.settings) p.settings = r.settings;
    if (r.error) notify('error', `${name} 套用設定後載入失敗`, r.error); else if (!quiet) notify('ok', '已儲存');
  } catch (err) { notify('error', '儲存失敗', err.message); }
}
$('#plugGrid').addEventListener('change', (e) => {
  const el = e.target; const key = el.dataset.set; if (!key) return;
  let v = el.value;
  if (el.dataset.type === 'number') v = Number(v);
  savePluginSetting(el.closest('.prow').dataset.name, key, v);
});
$('#plugReload').onclick = async () => {
  try {
    const rows = await api('POST', '/api/plugins/reload');
    const bad = rows.filter((r) => r.error);
    if (bad.length) notify('error', `${bad.length} 個插件載入失敗`, bad.map((r) => `${r.name}：${r.error}`).join(NL));
    else notify('ok', `已重新載入 ${rows.length} 個插件`);
  } catch (e) { notify('error', '重新載入失敗', e.message); }
};
$('#plugNew').onclick = () => modal({
  title: '新增插件',
  desc: '會從範本建立 plugins/<名稱> 資料夾，裡面已經有可執行的範例工具，建好後打開資料夾改程式即可。',
  body: `<label class="fld"><span>名稱</span><input data-f="name" placeholder="my_tool" class="mono"><small>英文小寫、數字、底線，以英文開頭</small></label>
    <label class="fld"><span>一句話說明</span><input data-f="desc" placeholder="這個插件做什麼"></label>
    <div class="fld"><span>類型</span><div class="kinds-pick">${[['tool', '工具：給 agent 呼叫'], ['provider', '模型連線'], ['engine', '引擎'], ['hook', '掛鉤：改提示或攔截']].map(([k, n], i) => `<label><input type="checkbox" data-kind="${k}"${i === 0 ? ' checked' : ''}>${n}</label>`).join('')}</div></div>`,
  ok: '建立',
  onOk: async (m) => {
    const name = $('[data-f="name"]', m).value.trim();
    const kinds = $$('[data-kind]', m).filter((c) => c.checked).map((c) => c.dataset.kind);
    const r = await api('POST', '/api/plugins/create', { name, kinds, description: $('[data-f="desc"]', m).value.trim() });
    notify('ok', `已建立 ${r.name}`, r.path);
    S.openPlugins.add(r.name);
    if (D) D.openPath(r.path);
  },
});
async function installPlugin(path) {
  try {
    const r = await api('POST', '/api/plugins/install', { path });
    if (r.error) notify('error', `${r.name} 已安裝但載入失敗`, r.error); else notify('ok', `已安裝 ${r.name}`);
    S.openPlugins.add(r.name);
    return true;
  } catch (e) { notify('error', '安裝失敗', e.message); return false; }
}
$('#plugInstall').onclick = () => modal({
  title: '安裝插件',
  desc: '插件是一個含 plugin.toml 和 __init__.py 的資料夾，也可以是打包好的 .zip。安裝時會複製進 plugins。',
  body: `<div class="dropzone" id="plugDrop">${ico('download')}<b>把資料夾或 .zip 拖到這裡</b><small>或在下面貼上路徑</small></div>
    <label class="fld"><span>路徑</span><input data-f="path" placeholder="D:/plugins/my_plugin 或 D:/plugins/my_plugin.zip" class="mono"></label>`,
  ok: '安裝',
  onOpen: (m, finish) => {
    const dz = $('#plugDrop', m);
    dz.addEventListener('dragover', (e) => { e.preventDefault(); e.stopPropagation(); dz.classList.add('drag'); });
    dz.addEventListener('dragleave', () => dz.classList.remove('drag'));
    dz.addEventListener('drop', async (e) => {
      e.preventDefault(); e.stopPropagation(); dz.classList.remove('drag');
      const f = e.dataTransfer.files[0]; const path = f && D && D.pathOf ? D.pathOf(f) : '';
      if (!path) { notify('error', '讀不到拖進來的路徑', '請改用貼上路徑'); return; }
      if (await installPlugin(path)) finish(true);
    });
  },
  onOk: async (m) => {
    const path = $('[data-f="path"]', m).value.trim();
    if (!path) { notify('warn', '請先填路徑或拖進來'); return false; }
    return (await installPlugin(path)) ? true : false;
  },
});
// 插件頁直接拖放安裝
$('#plugView').addEventListener('dragover', (e) => { e.preventDefault(); e.stopPropagation(); $('#plugView').classList.add('drag'); });
$('#plugView').addEventListener('dragleave', (e) => { if (!e.relatedTarget || !$('#plugView').contains(e.relatedTarget)) $('#plugView').classList.remove('drag'); });
$('#plugView').addEventListener('drop', (e) => {
  e.preventDefault(); e.stopPropagation(); $('#plugView').classList.remove('drag');
  const f = e.dataTransfer.files[0]; const path = f && D && D.pathOf ? D.pathOf(f) : '';
  if (path) installPlugin(path); else notify('error', '讀不到拖進來的路徑');
});

// ------------------------------------------------------------------ 檢視切換
function showView(v) {
  if (v !== 'set' && S.dirty) flushSave();
  $('#chatView').style.display = v === 'chat' ? 'flex' : 'none';
  if (v === 'chat') autosize();
  $('#plugView').classList.toggle('on', v === 'plug');
  $('#cronView').classList.toggle('on', v === 'cron');
  $('#setView').classList.toggle('on', v === 'set');
  $('#right').style.display = v === 'chat' ? '' : 'none';
  $('#togRight').style.visibility = v === 'chat' ? '' : 'hidden';
  $('#navCron').classList.toggle('on', v === 'cron');
  $('#navPlug').classList.toggle('on', v === 'plug');
  $('#navSet').classList.toggle('on', v === 'set');
  $('.slist').classList.toggle('dimsel', v !== 'chat');
  if (v !== 'chat') $('#tbTitle').textContent = { plug: '插件', cron: '排程工作', set: '設定' }[v]; else renderTitle();
}
// 側邊欄收合（標題列左上角）
function setSide(open) { document.body.classList.toggle('side-off', !open); localStorage.setItem('woof.sideOff', open ? '' : '1'); }
setSide(!localStorage.getItem('woof.sideOff'));
$('#togSide').onclick = () => setSide(document.body.classList.contains('side-off'));
$('#navCron').onclick = () => openCron();
$('#navPlug').onclick = () => { showView('plug'); refreshState(); };
$('#navSet').onclick = () => { setFindClear(); openSettings(); };

// ------------------------------------------------------------------ 設定組（profile）
// 每組各自獨立的金鑰、模型、記憶、Skills、對話與排程。目前這組由後端啟動時的 WOOF_PROFILE 決定，
// 所以切換要重啟後端——桌面程式會接手（換環境變數、重啟 Python、重載畫面）；瀏覽器開啟時只會記下
// 「下次啟動用哪一組」，並老實告訴使用者要重開 WOOF。
function profList() { return S.profList || []; }
function profName(p) { return (p && p.name) || '預設'; }
function curProf() { return profList().find((p) => p.current) || null; }
function renderProf() {
  const p = curProf(), el = $('#navProf');
  if (!el) return;
  const n = profList().length;
  $('#navProfTxt').textContent = profName(p);
  el.title = `設定組：${profName(p)}（共 ${n} 組）\n每組有獨立的金鑰、模型、記憶、Skills、對話與排程`;
}
function profRowHtml(p) {
  const acts = p.is_default ? '<small>預設</small>'
    : `<span class="pact" data-pact="rename" data-pid="${esc(p.id)}" title="改名">${ico('edit')}</span>`
      + `<span class="pact" data-pact="del" data-pid="${esc(p.id)}" title="刪除">${ico('trash')}</span>`;
  return `<div class="mi${p.current ? ' on' : ''}" data-pid="${esc(p.id)}" title="${esc(p.is_default ? '預設那組：專案本來的 config.toml、keys.toml 與 data' : p.id)}">`
    + `<span class="pck">${p.current ? ico('check') : ''}</span><span class="pn">${esc(profName(p))}</span>${acts}</div>`;
}
function profMenuHtml(r) {
  const cur = r.current;
  const rows = r.profiles.map(profRowHtml).join('');
  const hint = r.can_switch ? '切換後 WOOF 會立刻重啟，大約幾秒鐘'
    : '瀏覽器開啟時無法自己重啟後端：這裡只會記下來，下次啟動 WOOF 就會用這一組';
  return '<div class="phd">設定組</div>' + rows
    + '<div class="sep"></div><div class="mi" data-pact="new"><span class="pck"></span><span class="pn">新增設定組…</span></div>'
    + `<div class="pnote">${hint}</div>`;
}
async function refreshProf() {
  try {
    const r = await api('GET', '/api/profiles');
    S.profList = r.profiles || [];
    S.profCanSwitch = !!r.can_switch;
    const c = curProf();
    S.profile = { id: r.current, name: profName(c), count: S.profList.length };
  } catch { if (!S.profList) S.profList = []; }
  renderProf();
  if ($('#profMenu').classList.contains('on')) $('#profMenu').innerHTML = profMenuHtml({ current: (S.profile || {}).id, can_switch: S.profCanSwitch, profiles: profList() });
}
function openProfMenu() {
  const menu = $('#profMenu'), anchor = $('#navProf');
  if (menu.classList.contains('on')) { closePops(); return; }
  closePops();
  menu.classList.add('on'); anchor.classList.add('on');
  const side = $('.side').getBoundingClientRect(), a = anchor.getBoundingClientRect();
  menu.style.left = Math.round(a.left - side.left) + 'px';
  menu.style.width = Math.max(200, Math.round(a.width)) + 'px';
  menu.style.bottom = Math.round(side.bottom - a.top + 6) + 'px';
  refreshProf();
}
async function switchProfile(pid) {
  const p = profList().find((x) => x.id === pid);
  if (!p || p.current) { closePops(); return; }
  const ok = await confirmBox(`切換到「${profName(p)}」？`,
    'WOOF 會換成這一組：它有自己的金鑰、模型、記憶、Skills、對話與排程。目前這組的東西不會不見，切回來就還在。'
    + (S.profCanSwitch ? '' : '\n\n（瀏覽器開啟時只能記下來，下次啟動 WOOF 才會生效。）'), { ok: '切換' });
  if (!ok) return;
  closePops();
  try {
    const r = await api('POST', `/api/profiles/${encodeURIComponent(pid)}/switch`);
    if (!r.restart) { notify('ok', '已切換設定組', `現在是「${profName(p)}」`); return refreshProf(); }
    if (D && D.switchProfile) {
      notify('info', '正在切換設定組', `重啟後端並載入「${profName(p)}」…`);
      const res = await D.switchProfile(pid);
      if (res && res.ok === false) notify('error', '切換失敗', res.error || '未知錯誤');
      else setTimeout(() => location.reload(), 1000);   // 後端換好了，畫面重新連一次（視窗通常已經被主程序重載）
    } else {
      notify('ok', '已記下設定組', `重新啟動 WOOF 就會用「${profName(p)}」`);
    }
  } catch (e) { notify('error', '切換失敗', e.message); }
}
async function createProfile() {
  const name = await promptBox('新增設定組', '名稱', '', {
    desc: '新增一組完全獨立的 WOOF：自己的金鑰、模型、記憶、Skills、對話與排程，跟其他組互不共用。',
    placeholder: '例如：工作',
  });
  if (!name) return;
  try {
    const p = await api('POST', '/api/profiles', { name });
    notify('ok', '已新增設定組', `「${p.name}」— 要開始用請點它切換`);
    await refreshProf();
  } catch (e) { notify('error', '新增失敗', e.message); }
}
async function renameProfile(pid) {
  const p = profList().find((x) => x.id === pid);
  if (!p || p.is_default) return;
  const name = await promptBox('設定組改名', '名稱', profName(p));
  if (!name) return;
  try { await api('PATCH', `/api/profiles/${encodeURIComponent(pid)}`, { name }); notify('ok', '已改名'); await refreshProf(); }
  catch (e) { notify('error', '改名失敗', e.message); }
}
async function deleteProfile(pid) {
  const p = profList().find((x) => x.id === pid);
  if (!p || p.is_default) return;
  const ok = await confirmBox(`刪除設定組「${profName(p)}」？`,
    '這一組的 config.toml、keys.toml 與 data 目錄（對話、記憶、Skills、排程紀錄）會整個刪掉，無法復原。', { ok: '刪除', danger: true });
  if (!ok) return;
  try { await api('DELETE', `/api/profiles/${encodeURIComponent(pid)}`); notify('ok', '已刪除設定組'); await refreshProf(); }
  catch (e) { notify('error', '刪除失敗', e.message); }
}
$('#navProf').onclick = openProfMenu;
$('#profMenu').onclick = (e) => {
  const act = e.target.closest('[data-pact]');
  if (act) {
    const a = act.dataset.pact;
    if (a === 'new') return createProfile();
    if (a === 'rename') return renameProfile(act.dataset.pid);
    if (a === 'del') return deleteProfile(act.dataset.pid);
  }
  const row = e.target.closest('[data-pid]');
  if (row) switchProfile(row.dataset.pid);
};

// ------------------------------------------------------------------ 設定
const SECTIONS = [
  ['vendors', '模型商', '服務商、連線方式與模型清單。對話框的模型選單照這裡分組。'],
  ['aux', '模型用途', '主要模型是新對話的預設；其餘每項可以各自指定服務商與模型，留空就跟這個對話正在用的模型。'],
  ['keys', 'API 金鑰', '同一個金鑰池可以放多把 key，一把用完自動換下一把。'],
  ['prompts', '提示詞與記憶', 'WOOF 寫給模型的內部提示詞，以及設定檔、人物檔、使用者檔、記憶檔。'],
  ['flow', '方案模式', '對話框左下「方案・人工／對抗／拓展」的次數上限、審核等多久，以及審核、拓展模型收到的提示詞。'],
  ['pet', '寵物', '陪你聊天的小角色。他有自己的對話、記憶和角色檔，跟主對話分開；對你的對話只看不改——不會插話、不會用工具、不會動任何檔案。'],
  ['archive', '封存的對話', '封存後仍保留上鎖狀態。可以在這裡上鎖、解鎖或還原，解鎖後才能刪除。'],
  ['compress', '上下文壓縮', '對話變長時把較早的內容摘要起來，全文仍留在資料庫。圖片送出前縮多小也在這裡。'],
  ['perms', '權限', '模型要用工具時，依類別決定直接執行、先問你、或不允許。'],
  ['tools', '工具', '每個工具的總開關（含 Skill、記憶的讀和寫），依插件分組。停用後模型看不到該工具；整個插件的啟停、安裝在「插件」頁，單一對話在「上下文 → 本回合工具」。'],
  ['skills', 'Skills', '有哪些 skill 文件、從哪些資料夾讀、勾選哪些（預設全部關閉）。讀寫的開關在「工具」。'],
  ['presets', '模式預設組', '把「哪些插件可用」和「工具權限」打包成一個模式，一鍵套用。'],
  ['general', '一般', '工作目錄、API 重試、指令逾時、終端機、可預覽的資料夾，以及執行中按 Enter 的行為。'],
  ['translate', '翻譯', '右鍵把英文的思考過程或選取的文字翻成中文。用 Firefox 的離線模型在這台電腦上跑，只用 CPU。'],
  ['appearance', '外觀', '顏色、縮放與字級。只存在這台電腦，拉了立即生效。'],
  ['mcp', 'MCP 伺服器', 'WOOF 對外提供 MCP 工具，也可以連外部的 MCP 伺服器。'],
  ['snapshots', '檔案還原', '模型改檔前先存一份原檔，之後可以在對話的「檔案」分頁還原。'],
  ['remote', '連線', '目前連到哪一台 WOOF。桌面版可以改連到別台電腦（家裡主機、雲端主機、WSL）；用瀏覽器開遠端網址時就是那台。'],
  ['about', '關於', ''],
];
// 側欄分組：同一類放一個框，項目長短不一也整齊
const SET_GROUPS = [
  ['模型', ['vendors', 'aux', 'keys']],
  ['對話', ['prompts', 'flow', 'compress', 'archive']],
  ['寵物', ['pet']],
  ['能力', ['perms', 'presets', 'tools', 'skills']],
  ['環境', ['general', 'translate', 'appearance', 'remote']],
  ['進階', ['mcp', 'snapshots', 'about']],
];
async function renderMcpSec(box) {
  box.innerHTML = '<div class="blank">讀取中…</div>';
  let info;
  try { info = await api('GET', '/api/mcp/info'); } catch (e) { box.innerHTML = `<div class="errbox">讀取失敗：${esc(e.message)}</div>`; return; }
  const st = info.running ? '<span class="tag t-ok">執行中</span>'
    : info.enabled ? `<span class="tag t-ex">${info.error ? '未啟動' : '啟動中…'}</span> ${esc(info.error || '')}` : '<span class="tag">已關閉</span>';
  const tools = ['list_sessions', 'get_session', 'list_models', 'list_vendors', 'get_config', 'get_prompts_mode', 'send_message', 'set_prompts_mode', 'set_compress'];
  box.innerHTML = `<div id="extMcp" data-f="mcpExt"></div>
    <details class="mcp-service" data-f="mcpInfo"><summary><strong>讓其他程式連入 WOOF</strong><small>本機 MCP 服務</small>${st}</summary><div class="mcpst">
      <div class="frow"><div><b>對外提供 MCP</b><small>讓其他程式（例如 Claude Code）用 MCP 操作 WOOF；不用就關著，開程式比較快</small></div><div><span class="sw${info.enabled ? ' on' : ''}" id="mcpOn"></span></div></div>
      <div class="frow"><div><b>網址</b></div><div><code>${esc(info.url)}</code></div></div>
      <div class="frow"><div><b>權杖</b><small>外部模型連線時放在 Authorization: Bearer 後面</small></div><div class="mcp-tok"><code id="mcpTok">••••••••••••</code><button class="btn sm" id="mcpReveal" aria-pressed="false">顯示</button><button class="btn sm" id="mcpCopy">複製</button></div></div>
      <div class="frow"><div><b>可用工具</b><small>send_message 會跑完整回合並計費，其餘只讀或只改設定；API 金鑰不會經過 MCP</small></div><div class="mcp-tools">${tools.map((t) => `<code>${t}</code>`).join('')}</div></div>

    </div></details>`;
  const tok = box.querySelector('#mcpTok'), reveal = box.querySelector('#mcpReveal');
  const service = box.querySelector('.mcp-service');
  let timer;
  const show = yes => {
    clearTimeout(timer);
    tok.textContent = yes ? info.token : '••••••••••••';
    reveal.textContent = yes ? '隱藏' : '顯示';
    reveal.setAttribute('aria-pressed',String(yes));
    if (yes) timer = setTimeout(() => show(false), 15000);
  };
  reveal.onclick = () => show(reveal.getAttribute('aria-pressed') !== 'true');
  service.ontoggle = () => { if (!service.open) show(false); };
  box.querySelector('#mcpCopy').onclick = async () => {
    try { await navigator.clipboard.writeText(info.token); show(false); notify('ok', '已複製權杖'); }
    catch { notify('error', '無法複製權杖'); }
  };
  $('#mcpOn').onclick = async (e) => {
    const sw = e.currentTarget;
    if (sw.classList.contains('dis')) return;
    sw.classList.add('dis');
    try {
      const r = await api('PUT', '/api/mcp/enabled', { enabled: !info.enabled });
      notify(r.error ? 'err' : 'ok', r.enabled ? (r.running ? 'MCP 伺服器已啟動' : r.error || 'MCP 伺服器啟動中') : 'MCP 伺服器已關閉');
    } catch (err) { notify('err', err.message); }
    renderMcpSec(box);
  };
  renderExternalMcpSec($('#extMcp'));
}
// ---- 排程工作（側欄「排程工作」→ 獨立頁）：左邊清單、右邊詳情與執行記錄
const CRON = { jobs: [], preview: null, sel: localStorage.getItem('woof.cronSel') || '', q: '', runs: {} };
const CRON_WD = ['日', '一', '二', '三', '四', '五', '六'];
function cronWhen(ts) {
  if (!ts) return '—';
  const d = new Date(ts * 1000), now = new Date();
  const hm = d.toLocaleTimeString('zh-TW', { hour12: false, hour: '2-digit', minute: '2-digit' });
  const days = Math.round((new Date(d.toDateString()) - new Date(now.toDateString())) / 864e5);
  if (days === 0) return `今天 ${hm}`;
  if (days === 1) return `明天 ${hm}`;
  if (days === -1) return `昨天 ${hm}`;
  return `${d.getMonth() + 1}/${d.getDate()}（${CRON_WD[d.getDay()]}）${hm}`;
}
function cronDur(a, b) { const s = Math.max(0, Math.round((b || a) - a)); return s < 60 ? `${s} 秒` : `${Math.floor(s / 60)} 分 ${s % 60} 秒`; }
const CRON_ST = { done: ['t-ok', '完成'], error: ['t-ex', '失敗'], stopped: ['t-off', '已停止'], skipped: ['t-off', '錯過略過'] };
// 狀態：執行中／已暫停／上次失敗／啟用
function cronState(j) { return j.running ? 'running' : !j.enabled ? 'paused' : j.last_status === 'error' ? 'error' : 'active'; }
const CRON_STATE = { running: ['t-rl', '執行中'], paused: ['t-off', '已暫停'], error: ['t-ex', '上次失敗'], active: ['t-ok', '啟用'] };
// 範本：點了帶進編輯視窗，改一改就能建立
const CRON_BP = [
  { name: '每日科技新聞', schedule: '30 8 * * *', prompt: '搜尋今天的科技新聞，挑 5 則最重要的，每則用一句話說重點並附上來源連結。' },
  { name: '工作日待辦整理', schedule: '0 9 * * 1-5', prompt: '看工作目錄最近一天修改過的檔案和 TODO.md，列出今天最該優先處理的 3 件事，每件說明原因。' },
  { name: '每週回顧', schedule: '0 18 * * 5', prompt: '整理這一週的對話：完成了哪些事、還有哪些待辦沒做，寫成一份簡短週報。' },
];
async function loadCron() {
  try { CRON.jobs = (await api('GET', '/api/cron')).jobs; } catch (e) { $('#cronBody').innerHTML = `<div class="errbox">讀取失敗：${esc(e.message)}</div>`; return false; }
  const run = CRON.jobs.filter((j) => j.running).length;
  $('#cronBadge').hidden = !run; $('#cronBadge').textContent = run || '';
  return true;
}
async function renderCronView() {
  if (!(await loadCron())) return;
  const n = CRON.jobs.length, on = CRON.jobs.filter((j) => j.enabled).length;
  $('#cronSub').textContent = n ? `共 ${n} 個，${on} 個啟用。到時間就開一個新對話，把提示詞交給模型執行。` : '到時間就開一個新對話，把提示詞交給模型執行。';
  const body = $('#cronBody');
  if (!n) {
    body.className = 'cron-split empty1';
    body.innerHTML = `<div class="cron-empty"><svg><use href="#i-clock"/></svg><b>暫無排程工作</b>
      <span>例如「每天早上 9 點整理今天的待辦」「工作日 18:00 總結今天的 git 提交」。也可以直接在對話裡請模型幫你建立。</span>
      <span class="btn primary" data-cron-new><svg><use href="#i-plus"/></svg>新排程工作</span></div>
      <div class="cron-bp-wrap"><div class="sec">從範本開始</div>${CRON_BP.map((b, i) => `<div class="cron-bp" data-bp="${i}"><b>${esc(b.name)}</b><span>${esc(b.prompt)}</span><code>${esc(b.schedule)}</code></div>`).join('')}</div>`;
    return;
  }
  body.className = 'cron-split';
  if (!CRON.jobs.some((j) => j.id === CRON.sel)) CRON.sel = CRON.jobs[0].id;
  const q = CRON.q.trim().toLowerCase();
  const vis = CRON.jobs.filter((j) => !q || (j.name + ' ' + j.prompt + ' ' + j.label).toLowerCase().includes(q));
  body.innerHTML = `<div class="cron-side">
      <label class="search"><svg><use href="#i-search"/></svg><input id="cronQ" placeholder="搜尋排程" value="${esc(CRON.q)}"></label>
      <div class="cron-items">${vis.map((j) => { const st = cronState(j); return `<div class="cron-item${j.id === CRON.sel ? ' on' : ''}${j.enabled ? '' : ' off'}" data-cid="${esc(j.id)}">
        <i class="dot d-${st}"></i><div><b>${esc(j.name)}</b><small>${esc(j.label)}${j.enabled && !j.running ? ` · 下次 ${cronWhen(j.next_run)}` : ''}</small></div></div>`; }).join('') || '<div class="blank">沒有相符的排程</div>'}
        <div class="cron-add" data-cron-new><svg><use href="#i-plus"/></svg>新排程工作</div>
        <div class="sec">範本</div>${CRON_BP.map((b, i) => `<div class="cron-item bp" data-bp="${i}" title="${esc(b.prompt)}"><svg><use href="#i-bolt"/></svg><div><b>${esc(b.name)}</b></div></div>`).join('')}
      </div></div>
    <div class="cron-detail" id="cronDetail"></div>`;
  renderCronDetail();
}
async function renderCronDetail() {
  const box = $('#cronDetail'); if (!box) return;
  const j = CRON.jobs.find((x) => x.id === CRON.sel); if (!j) { box.innerHTML = ''; return; }
  const m = (S.models || []).find((x) => x.id === j.model);
  const st = CRON_STATE[cronState(j)];
  const meta = [
    ['頻率', `${esc(j.label)} <code>${esc(j.schedule)}</code>`],
    ['下次', j.enabled ? esc(cronWhen(j.next_run)) : '<span class="dim">已暫停</span>'],
    ['上次', j.last_run ? `${esc(cronWhen(j.last_run))}${j.last_status ? ` <span class="tag ${(CRON_ST[j.last_status] || CRON_ST.error)[0]}">${(CRON_ST[j.last_status] || CRON_ST.error)[1]}</span>` : ''}` : '<span class="dim">還沒執行過</span>'],
    ['模型', esc(m ? `${m.label} · ${m.vendor_label}` : j.model || '主要模型')],
    ['錯過的執行', j.catch_up === 'run' ? '開啟後補跑一次' : '略過'],
    ['已執行', `${j.runs || 0} 次`],
  ];
  box.innerHTML = `<div class="cd-hd"><h3>${esc(j.name)}</h3><span class="tag ${st[0]}">${st[1]}</span><span class="grow"></span>
      ${j.running ? `<span class="btn sm" data-cron-open="${esc(j.running_session || '')}"${j.running_session ? '' : ' hidden'}>開啟對話</span><span class="btn sm danger" data-cron-stop><svg><use href="#i-stop"/></svg>停止</span>` : ''}
      <span class="btn sm" data-cron-tog><svg><use href="#i-${j.enabled ? 'pause' : 'play'}"/></svg>${j.enabled ? '暫停' : '繼續'}</span>
      <span class="btn sm primary${j.running ? ' busy' : ''}" data-cron-run><svg><use href="#i-bolt"/></svg>立即觸發</span>
      <span class="ic sm" data-cron-edit title="編輯"><svg><use href="#i-edit"/></svg></span>
      <span class="ic sm danger" data-cron-del title="刪除"><svg><use href="#i-trash"/></svg></span></div>
    <div class="cd-meta">${meta.map(([k, v]) => `<span>${k}</span><div>${v}</div>`).join('')}</div>
    ${j.last_status === 'error' && j.last_error ? `<div class="cd-err"><svg><use href="#i-alert"/></svg><span>上次執行失敗：${esc(j.last_error)}</span>${j.last_session ? `<a data-cron-open="${esc(j.last_session)}">看對話</a>` : ''}</div>` : ''}
    <div class="sec">提示詞</div><div class="cd-prompt">${esc(j.prompt)}</div>
    <div class="sec" id="cdRunsHd">執行記錄</div><div class="cd-runs" id="cdRuns"><div class="dim">讀取中…</div></div>`;
  let runs = [];
  try { runs = (await api('GET', `/api/cron/${j.id}/runs`)).runs; } catch {}
  if (CRON.sel !== j.id || !$('#cdRuns')) return;
  $('#cdRunsHd').textContent = runs.length ? `執行記錄 · ${runs.length}` : '執行記錄';
  const trig = { manual: '手動', schedule: '排程' };
  $('#cdRuns').innerHTML = (j.running ? `<div class="cd-run live"><span class="spin"></span><span>執行中</span><span class="grow"></span>${j.running_session ? `<a data-cron-open="${esc(j.running_session)}">開啟對話</a>` : ''}</div>` : '')
    + (runs.map((r) => { const s = CRON_ST[r.status] || CRON_ST.error; return `<div class="cd-run"><span class="tag ${s[0]}">${s[1]}</span><span class="cd-when">${esc(cronWhen(r.at))}</span>
      ${r.status === 'skipped' ? '<span class="dim">WOOF 沒開，依設定略過</span>' : `<span class="dim">${trig[r.trigger] || ''} · ${cronDur(r.at, r.end)}</span>`}<span class="grow"></span>
      ${r.session ? (r.gone ? '<span class="dim">對話已刪除</span>' : `<a data-cron-open="${esc(r.session)}" title="${esc(r.title || '')}">開啟對話</a>`) : ''}</div>`; }).join('')
    || (j.running ? '' : '<div class="dim">尚無執行</div>'));
}
$('#cronView').addEventListener('click', async (e) => {
  const t = e.target;
  if (t.closest('[data-cron-new]') || t.closest('#cronNew')) { cronEdit(null); return; }
  const bp = t.closest('[data-bp]'); if (bp) { cronEdit(null, CRON_BP[+bp.dataset.bp]); return; }
  const op = t.closest('[data-cron-open]'); if (op && op.dataset.cronOpen) { e.preventDefault(); await openSession(op.dataset.cronOpen); return; }
  const it = t.closest('.cron-item[data-cid]'); if (it) { CRON.sel = it.dataset.cid; localStorage.setItem('woof.cronSel', CRON.sel); $$('.cron-item', $('#cronView')).forEach((x) => x.classList.toggle('on', x === it)); renderCronDetail(); return; }
  const j = CRON.jobs.find((x) => x.id === CRON.sel); if (!j || !t.closest('#cronDetail')) return;
  try {
    if (t.closest('[data-cron-tog]')) { await api('PUT', '/api/cron/' + j.id, { enabled: !j.enabled }); notify('ok', j.enabled ? '排程工作已暫停' : '排程工作已繼續'); }
    else if (t.closest('[data-cron-run]')) { if (j.running) return; await api('POST', `/api/cron/${j.id}/run`); notify('ok', `已觸發「${j.name}」`, '結果會出現在左側 ⏱ 開頭的對話'); }
    else if (t.closest('[data-cron-stop]')) { await api('POST', `/api/cron/${j.id}/stop`); }
    else if (t.closest('[data-cron-edit]')) { cronEdit(j); return; }
    else if (t.closest('[data-cron-del]')) {
      if (!(await modal({ title: '刪除排程工作？', desc: `「${j.name}」會停止執行。已經產生的對話不會刪除。`, ok: '刪除', danger: true }))) return;
      await api('DELETE', '/api/cron/' + j.id); notify('ok', '排程工作已刪除');
    } else return;
    renderCronView();
  } catch (err) { notify('error', '操作失敗', err.message); }
});
$('#cronView').addEventListener('input', (e) => {
  if (e.target.id !== 'cronQ') return;
  CRON.q = e.target.value; const pos = e.target.selectionStart;
  renderCronView().then(() => { const q = $('#cronQ'); if (q) { q.focus(); q.setSelectionRange(pos, pos); } });
});
function openCron() { showView('cron'); renderCronView(); }
// 排程表單：預設集合（每 15 分鐘／每小時／每天／每週／每月／自訂）→ cron 表達式
function cronParseExpr(x) {
  const p = (x || '').split(/\s+/); const f = { kind: 'custom', expr: x || '', time: '09:00', min: 0, wd: 1, dom: 1 };
  if (p.length !== 5) return f;
  const [mi, h, d, mo, w] = p, hm = () => `${String(h).padStart(2, '0')}:${String(mi).padStart(2, '0')}`;
  if (x === '*/15 * * * *') f.kind = 'every15';
  else if (/^\d+$/.test(mi) && h === '*' && d === '*' && mo === '*' && w === '*') { f.kind = 'hourly'; f.min = +mi; }
  else if (/^\d+$/.test(mi) && /^\d+$/.test(h) && mo === '*') {
    if (d === '*' && w === '*') { f.kind = 'daily'; f.time = hm(); }
    else if (d === '*' && /^\d$/.test(w)) { f.kind = 'weekly'; f.time = hm(); f.wd = +w % 7; }
    else if (/^\d+$/.test(d) && w === '*') { f.kind = 'monthly'; f.time = hm(); f.dom = +d; }
  }
  return f;
}
function cronBuild(f) {
  const [h, m] = (f.time || '09:00').split(':').map((x) => +x || 0);
  return { every15: '*/15 * * * *', hourly: `${+f.min || 0} * * * *`, daily: `${m} ${h} * * *`, weekly: `${m} ${h} * * ${f.wd}`, monthly: `${m} ${h} ${f.dom} * *`, custom: f.expr }[f.kind];
}
async function cronEdit(job, preset) {
  const src = job || preset || null;
  const f = cronParseExpr(src ? src.schedule : '0 9 * * *');
  let model = job ? job.model : '', catchUp = job ? job.catch_up : 'skip';
  const kinds = [['every15', '每 15 分鐘'], ['hourly', '每小時'], ['daily', '每天'], ['weekly', '每週'], ['monthly', '每月'], ['custom', '自訂']];
  const body = `<div class="cron-form">
    <label><span>名稱</span><input id="cfName" maxlength="80" placeholder="例如：每日摘要" value="${esc(src ? src.name : '')}"></label>
    <label><span>提示詞</span><textarea id="cfPrompt" rows="5" placeholder="模型每次執行時要做什麼？寫成完整的指令。">${esc(src ? src.prompt : '')}</textarea></label>
    <div class="cf-row"><span>排程</span><div class="cf-sched">
      <div class="seg" id="cfKind">${kinds.map(([k, n]) => `<b data-k="${k}" class="${f.kind === k ? 'on' : ''}">${n}</b>`).join('')}</div>
      <div class="cf-detail" id="cfDetail"></div>
      <div class="cf-prev" id="cfPrev"></div></div></div>
    <div class="cf-row"><span>模型</span><div>${mpPairHtml('cron', model, { blank: '主要模型', set: (v) => { model = v; } })}</div></div>
    <div class="cf-row"><span>錯過的執行</span><div class="seg" id="cfCatch"><b data-c="skip" class="${catchUp !== 'run' ? 'on' : ''}">略過</b><b data-c="run" class="${catchUp === 'run' ? 'on' : ''}">開啟後補跑一次</b></div></div>
  </div>`;
  let timer = 0;
  const detail = (m) => {
    const d = $('#cfDetail', m), t = `<input type="time" id="cfTime" value="${esc(f.time)}">`;
    d.innerHTML = {
      every15: '<span class="dim">每個 :00、:15、:30、:45</span>',
      hourly: `<span>每小時的第</span><input type="number" id="cfMin" min="0" max="59" value="${f.min}"><span>分</span>`,
      daily: `<span>每天</span>${t}`,
      weekly: `<span>每週</span><select id="cfWd">${CRON_WD.map((w, i) => `<option value="${i}"${f.wd === i ? ' selected' : ''}>週${w}</option>`).join('')}</select>${t}`,
      monthly: `<span>每月</span><input type="number" id="cfDom" min="1" max="31" value="${f.dom}"><span>日</span>${t}`,
      custom: `<input id="cfExpr" class="mono" placeholder="分 時 日 月 週，例如 30 8 * * 1-5" value="${esc(f.expr)}">`,
    }[f.kind];
    preview(m);
  };
  const preview = (m) => {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      const expr = cronBuild(f), el = $('#cfPrev', m); if (!el) return;
      const r = await api('POST', '/api/cron/preview', { schedule: expr }).catch((e) => ({ ok: false, error: e.message }));
      CRON.preview = r;
      el.className = 'cf-prev' + (r.ok ? '' : ' bad');
      el.innerHTML = r.ok ? `<code>${esc(expr)}</code><span>${esc(r.label)}</span><span class="dim">接下來：${r.next.map(cronWhen).join('、')}</span>` : esc(r.error);
    }, 180);
  };
  await modal({
    title: job ? '編輯排程工作' : '新排程工作', wide: true, ok: job ? '儲存變更' : '建立排程工作', body,
    desc: job ? '變更從下次執行開始生效。' : '到時間就開一個新對話，把提示詞交給模型執行。',
    onOpen: (m) => {
      detail(m);
      m.addEventListener('click', (e) => {
        const k = e.target.closest('#cfKind [data-k]'); if (k) { f.kind = k.dataset.k; if (f.kind === 'custom' && !f.expr) f.expr = cronBuild({ ...f, kind: 'daily' }); $$('#cfKind b', m).forEach((b) => b.classList.toggle('on', b === k)); detail(m); }
        const c = e.target.closest('#cfCatch [data-c]'); if (c) { catchUp = c.dataset.c; $$('#cfCatch b', m).forEach((b) => b.classList.toggle('on', b === c)); }
      });
      m.addEventListener('input', (e) => {
        const id = e.target.id;
        if (id === 'cfTime') f.time = e.target.value || '09:00';
        else if (id === 'cfMin') f.min = Math.max(0, Math.min(59, +e.target.value || 0));
        else if (id === 'cfDom') f.dom = Math.max(1, Math.min(31, +e.target.value || 1));
        else if (id === 'cfWd') f.wd = +e.target.value;
        else if (id === 'cfExpr') f.expr = e.target.value.trim();
        else return;
        preview(m);
      });
      m.addEventListener('change', (e) => { if (e.target.id === 'cfWd') { f.wd = +e.target.value; preview(m); } });
    },
    onOk: async (m) => {
      const payload = { name: $('#cfName', m).value.trim(), prompt: $('#cfPrompt', m).value.trim(), schedule: cronBuild(f), model, catch_up: catchUp };
      if (!payload.prompt) { notify('warn', '提示詞是必填'); $('#cfPrompt', m).focus(); return false; }
      if (job) await api('PUT', '/api/cron/' + job.id, payload);
      else { const r = await api('POST', '/api/cron', { ...payload, enabled: true }); CRON.sel = r.id; localStorage.setItem('woof.cronSel', r.id); }
      notify('ok', job ? '排程工作已更新' : '排程工作已建立');
      return true;
    },
  });
  if ($('#cronView').classList.contains('on')) renderCronView();
}
// 搜尋用：每頁在 S.setQ 有值時顯示這裡的項目，點一下跳到對應分頁並捲到該項
const SET_Q = {
  vendors: [
    ['vlist', '模型商與模型清單', '服務商 廠商 供應商 位址 base_url 金鑰池 連線方式 驗證 思考參數 顯示名稱 上下文 單價 看圖 思考強度 預設'],
    ['vgal', '新增模型商', '範本 新增 加入 OpenRouter DeepSeek OpenAI 本機 Ollama GGUFRun'],
  ],
  aux: [
    ['primary', '主要模型', '新對話 預設模型'],
    ['aux:fallback', '備用模型', '自動切換 限流 額度用完 備援'],
    ['aux:vision', '看圖', '圖片 視覺 圖片分析 vision_analyze'],
    ['aux:compact', '壓縮', '上下文 摘要 摘要模型'],
    ['aux:subagent', '子代理', 'delegate_task 分公司'],
    ['aux:image', '生圖', '圖片生成 image 繪圖'],
    ['aux:video', '生影片', '影片生成 video 動畫'],
    ['aux:review', '自動審核', '審核 權限 放行 先問我'],
    ['auxFollow', '全部跟隨主模型', ''],
  ],
  prompts: [
    ['pmode', '內部提示詞模式', '簡短 完整 提示詞 系統'],
    ['ipBox', '內部提示詞', '審核 規劃 接續 壓縮 看圖 還原預設'],
    ['pfBox', '設定檔・人物檔・使用者檔・記憶檔', 'instructions SOUL USER MEMORY 記憶 人格'],
  ],
  translate: [['trSec', '翻譯', '翻譯 英翻中 思考 右鍵 載入 卸載 模型 記憶體']],
  compress: [
    ['c-window', '上下文大小', 'context window token 上限 多少'],
    ['c-trigger', '壓縮門檻', '門檻 百分比 觸發 何時壓縮 背景'],
    ['c-wait', '等待線', '等待 等 背景 爆掉 上限'],
    ['c-tail', '原樣保留多少', '保留 尾段 最近 token'],
    ['c-sum', '摘要上限', '摘要 上限 長度 token'],
    ['c-quote', '附幾則原話', '原話 使用者 引用 則數'],
    ['c-quotetok', '原話上限', '原話 上限 token'],
    ['c-quotehead', '附助手開頭幾字', '原話 助手 開頭 結論'],
    ['c-imgtok', '每張圖最多幾 token', '圖片 token 縮圖 上限 截圖'],
    ['c-imgpx', '圖最長邊', '圖片 像素 解析度 縮圖'],
    ['c-imgkeep', '工具圖保留上限', '圖片 保留 張數'],
    ['cSave', '儲存壓縮設定', '儲存 立即壓縮'],
  ],
  perms: [
    ['pmTable', '各模式的權限', '權限 模式 工具 類別 自動 先問 禁止 自訂'],
    ['pmDefault', '新對話的預設權限', '預設 新對話'],
    ['pmDanger', '危險指令', '危險 rm -rf 格式化 先問 全自動'],
    ['pmHard', '絕對禁止', '禁止 擋下 黑名單'],
    ['pmAllow', '指令白名單', '白名單 允許 直接執行'],
    ['pmPrivate', '私人資料夾', '私人 隱私 上傳 照片 影片 文件'],
    ['pmPrivateOk', '私人資料夾例外', '私人 例外'],
    ['pmDeny', '指令黑名單', '黑名單 禁止 擋下'],
    ['pmHeadless', '沒人在旁邊時', '排程 沒人 自動 定時'],
    ['pmTry', '試試看', '測試 檢查 指令'],
  ],
  tools: [['tAll', '工具', '工具 開關 停用 啟用 萬用 插件']],
  skills: [
    ['skPerm', 'Skills 權限', 'skills 讀取 寫入 資料夾 技能'],
    ['skList', 'Skills 清單', 'skills 技能 勾選 分類'],
  ],
  keys: [
    ['kSafe', '金鑰保護', '加密 遮罩 redact 保護 明文'],
    ['kList', 'API 金鑰', 'key 金鑰池 模型商 搜尋 工具 firecrawl tavily'],
    ['kAdd', '新增金鑰池', '新增 金鑰池'],
  ],
  snapshots: [
    ['snpUse', '檔案還原用量', '快照 還原 容量 備份'],
    ['snpSet', '還原設定', '保留 天數 上限 自動存 整理'],
  ],
  general: [
    ['gBusy', '執行中按 Enter', '打斷 插話 立刻插 排隊 interrupt steer queue'],
    ['gWorkdir', '預設工作目錄', '工作目錄 資料夾 路徑'],
    ['gTerm', '終端機', 'shell 終端機 Git Bash PowerShell 命令提示字元'],
    ['gPreview', '可預覽資料夾', '預覽 圖片 資料夾 allowed_dirs'],
    ['gCost', '花費與預算', '花費 預算 金額 上限 單價 計費'],
    ['gRetention', '暫存與紀錄', '一鍵清除 清除 刪除 暫存 紀錄 用量紀錄 通知 保留 7 天 30 天 隱私 spill logs'],
    ['gFiles', '設定檔與資料夾', 'config.toml keys.toml 資料夾 開發者工具 console'],
  ],
  appearance: [
    ['aLang', '介面語言', '語言 中文 English 英文'],
    ['aMode', '色彩模式', '淺色 深色 系統 主題'],
    ['aPreset', '配色', '配色 主題 色系 預設'],
    ['aBase', '整體底色', '色相 濃度 背景 顏色'],
    ['aArea', '各區域', '色相 濃度 主畫面 側欄 卡片 程式碼'],
    ['aAccent', '強調色', '強調色 顏色 按鈕 連結'],
    ['aSize', '介面縮放與字級', '縮放 字級 大小 字體'],
  ],
  mcp: [
    ['mcpInfo', 'WOOF 的 MCP 服務', 'MCP 網址 權杖 token 對外'],
    ['mcpExt', '外部 MCP 伺服器', 'MCP 外部 伺服器 stdio http 新增'],
  ],
  about: [['aboutAll', '版本與捷徑', '版本 關於 更新 捷徑 桌面']],
};
function setFind(q) {
  const s = String(q || '').trim().toLowerCase();
  const out = [];
  if (!s) return out;
  SECTIONS.forEach(([sec, name]) => {
    (SET_Q[sec] || []).forEach(([id, t, kw]) => {
      if ((t + ' ' + kw).toLowerCase().includes(s)) out.push({ sec, secName: name, id, t });
    });
  });
  return out;
}
function setFindClear() {
  S.setQ = '';
  const i = $('#setQ'); if (i) i.value = '';
}
// 搜尋結果：列出所有分頁裡符合的設定項，點一下跳過去
function renderSetSearch(q) {
  const hits = setFind(q);
  $('#setTitle').hidden = false;
  $('#setTitle').textContent = '搜尋設定';
  $('#setIntro').hidden = false;
  $('#setIntro').textContent = hits.length ? `「${q}」找到 ${hits.length} 項，點一下跳過去。` : `「${q}」沒有符合的設定。換個說法試試，例如「壓縮」「金鑰」「權限」。`;
  const box = $('#setList');
  box.className = 'sec-search';
  box.innerHTML = hits.length
    ? `<div class="card setq-list">${hits.map((h) => `<div class="setq-item" data-qsec="${esc(h.sec)}" data-qid="${esc(h.id)}"><div><b>${esc(h.t)}</b><small>${esc(h.secName)}</small></div><span class="setq-go">前往</span></div>`).join('')}</div>`
    : '<div class="blank">沒有符合的設定項。</div>';
  box.onclick = (e) => {
    const it = e.target.closest('[data-qid]'); if (!it) return;
    setFindClear();
    openSettings(it.dataset.qsec, it.dataset.qid);
  };
}
async function openSettings(sec, focus) {
  if (sec) S.setSec = sec;
  if (!SECTIONS.some((x) => x[0] === S.setSec)) S.setSec = SECTIONS[0][0];
  showView('set');
  if (S.dirty) await flushSave();
  if (!S.cfg || !S.dirty) await loadCfg();
  renderSettings();
  if (focus) setFocus(focus);
}
// 跳到某一項：等該分頁畫出來（有的分頁要先讀 API），再捲過去並閃一下
async function setFocus(id, tries) {
  for (let i = 0; i < (tries || 20); i++) {
    const el = document.querySelector(`#setList [data-f="${id}"]`);
    if (el) {
      el.scrollIntoView({ block: 'center', behavior: 'smooth' });
      el.classList.remove('setflash');
      void el.offsetWidth;
      el.classList.add('setflash');
      setTimeout(() => el.classList.remove('setflash'), 1400);
      const c = el.querySelector('input:not([type="range"]), select, textarea');
      if (c && window.innerWidth > 900) c.focus({ preventScroll: true });
      return true;
    }
    await new Promise((r) => setTimeout(r, 60));
  }
  return false;
}
async function loadCfg() {
  const rev = S.saveRev || 0;
  const c = await api('GET', '/api/settings');
  if (S.cfg && (S.savingP || S.dirty || (S.saveRev || 0) !== rev)) return;
  S.cfg = {
    workdir: c.workdir || '', allowed_dirs: c.allowed_dirs || [], terminal_shell: c.terminal_shell || 'auto', image_cap_gb: c.image_cap_gb,
    api_retries: c.api_retries, cmd_timeout: c.cmd_timeout, first_timeout: c.first_timeout, idle_timeout: c.idle_timeout, retry_extra: c.retry_extra,
    vendors: (c.vendors || []).map((v) => ({ ...v })), models: (c.models || []).map((m) => ({ ...m })),
    keys: (c.keys || []).map((k) => ({ ...k, key: '', orig: k.label })),
    keyVersions: new Map(Object.entries(c.key_versions || {})),
    aux: { ...(c.aux || {}) },
    default_model: c.default_model || '',
    discovery: c.discovery || {},
    prompts: { ...(c.prompts || { mode: 'normal' }) },
    flow: { ...(c.flow || {}) },
    redact_secrets: c.redact_secrets !== false, keys_encrypted: !!c.keys_encrypted,
    cost_on: !!c.cost_on,
    vision_route: c.vision_route === 'aux' ? 'aux' : 'native',
  };
  S.cfg.savedKeys = S.cfg.keys.slice();
  S.cfgBackends = c.backends || S.backends;
  setDirty(false);
}
// 設定改了就自動存（停手 0.7 秒後送出）；要用到已存設定的動作（測試、取得模型、檢索）先 flushSave()
function setDirty(v) {
  S.dirty = v;
  clearTimeout(S.saveTimer);
  if (v) {
    S.saveRev = (S.saveRev || 0) + 1;
    setSaveState('wait'); S.saveTimer = setTimeout(() => saveSettings({ auto: true }), 700);
  }
}
function setSaveState(st, msg) {
  const el = $('#setSaved'); if (!el) return;
  el.className = 'savest ' + st;
  el.textContent = st === 'wait' ? '尚未儲存…' : st === 'busy' ? '儲存中…' : st === 'err' ? `沒存到：${msg || ''}` : st === 'ok' ? '已自動儲存' : '';
  el.title = st === 'err' ? (msg || '') : '設定改了就會自動儲存';
}
async function flushSave() {
  clearTimeout(S.saveTimer);
  if (S.savingP) await S.savingP.catch(() => {});
  if (S.dirty) await saveSettings({ auto: true });
}
function renderSettings() {
  const byId = Object.fromEntries(SECTIONS.map((s) => [s[0], s]));
  $('#setNav').innerHTML = '<div class="snh">設定</div>' + SET_GROUPS.map(([g, ids]) => `<div class="sng"><div class="sng-h">${g}</div>${
    ids.filter((id) => byId[id]).map((id) => `<div class="${S.setSec === id ? 'on' : ''}" data-sec="${id}">${byId[id][1]}</div>`).join('')}</div>`).join('');
  const q = String(S.setQ || '').trim();
  if (q) { renderSetSearch(q); return; }
  const sec = SECTIONS.find((s) => s[0] === S.setSec) || SECTIONS[0];
  $('#setTitle').textContent = sec[1];
  $('#setIntro').textContent = sec[2];
  $('#setIntro').hidden = !sec[2];
  $('#setTitle').hidden = sec[0] === 'about';
  const box = $('#setList');
  box.onclick = box.oninput = box.onchange = null;   // 每頁自己掛，上一頁的不能留著
  box.className = 'sec-' + sec[0];
  ({ mcp: renderMcpSec, aux: renderAux, compress: renderCompressSec, prompts: renderPromptsSec, flow: renderFlowSec, vendors: renderVendors, keys: renderKeyEditor, appearance: renderAppearance, general: renderGeneral, translate: renderTranslateSec, perms: renderPermsSec, presets: renderPresetsSec, remote: renderRemoteSec, about: renderAbout, pet: renderPetSec, snapshots: renderSnapshotsSec, archive: renderArchiveSec, tools: renderToolsSet, skills: renderSkillsSet })[sec[0]](box);}
$('#setNav').onclick = (e) => { const d = e.target.closest('[data-sec]'); if (!d) return; setFindClear(); S.setSec = d.dataset.sec; localStorage.setItem('woof.setSec', S.setSec); renderSettings(); };
$('#setQ').oninput = (e) => { S.setQ = e.target.value; renderSettings(); };
$('#setQ').onkeydown = (e) => {
  if (e.key === 'Escape') { setFindClear(); renderSettings(); e.target.blur(); }
  if (e.key === 'Enter') { const f = $('.setq-item', $('#setList')); if (f) f.click(); }
};
window.addEventListener('beforeunload', () => { if (S.dirty) saveSettings({ auto: true }); });

// ---- 權限：各模式 × 類別的表、危險指令、黑白名單、排程、試試看
const DEC = { auto: ['t-ok', '自動'], ask: ['t-rl', '先問'], deny: ['t-ex', '禁止'] };
async function renderPermsSec(box) {
  box.innerHTML = '<div class="blank">讀取中…</div>';
  let P_; try { P_ = await api('GET', '/api/permissions'); } catch (e) { box.innerHTML = `<div class="errbox">讀取失敗：${esc(e.message)}</div>`; return; }
  const st = P_.settings, modes = Object.keys(P_.modes), now = currentPerm();
  const cell = (m, c) => {
    const d = m === 'custom' ? st.custom[c] : P_.table[m][c];
    const [cls, txt] = DEC[d] || DEC.ask;
    return m === 'custom' ? `<td class="pm-c"><span class="tag ${cls} pm-edit" data-pc="${c}" title="點一下切換：自動 → 先問 → 禁止">${txt}</span></td>` : `<td><span class="tag ${cls}">${txt}</span></td>`;
  };
  box.innerHTML = `<div class="card pm-card" data-f="pmTable"><div class="card-hd"><b>各模式的權限</b><small>欄是模式、列是工具類別。目前這個對話用的是「${esc(PERM[now][0])}」。自訂欄可以點標籤切換。</small></div>
    <div class="pm-wrap"><table class="pm-tb"><thead><tr><th></th>${modes.map((m) => `<th class="${m === now ? 'cur' : ''}">${esc(P_.modes[m][0])}</th>`).join('')}</tr></thead>
    <tbody>${Object.entries(P_.cats).map(([c, [n, d]]) => `<tr><th><b>${esc(n)}</b><small>${esc(d)}</small></th>${modes.map((m) => cell(m, c)).join('')}</tr>`).join('')}</tbody></table></div></div>
    <div class="card">
      <div class="frow" data-f="pmDefault"><div><b>新對話的預設權限</b><small>開新對話時權限鈕的起始值，之後每個對話可以各自切換。</small></div><div class="fctl"><div class="seg">${modes.filter((m) => m !== 'custom').map((m) => `<b data-pdm="${m}" class="${st.default_mode === m ? 'on' : ''}">${esc(P_.modes[m][0])}</b>`).join('')}</div></div></div>
      <div class="frow" data-f="pmDanger"><div><b>危險指令</b><small>「自動」「改檔自動」「自訂」裡會直接執行的指令，碰到下面這些改成先問你；「全自動」全部放行，不問。</small></div><div></div></div>
      <div class="pm-chips">${P_.danger.map((x) => `<span>${esc(x)}</span>`).join('')}</div>
      <div class="frow" data-f="pmHard"><div><b>絕對禁止</b><small>任何模式都擋，按「允許」也沒用。</small></div><div></div></div>
      <div class="pm-chips bad">${P_.hardline.map((x) => `<span>${esc(x)}</span>`).join('')}</div>
    </div>
    <div class="card">
      <div class="frow" data-f="pmAllow"><div><b>指令白名單</b><small>開頭符合就直接執行，不問（例如 <code>git status</code>、<code>ls</code>）。指令裡有 &amp;&amp;、;、| 串接時不適用。一行一個。</small></div><textarea class="mono" rows="4" data-pl="allow_cmds" placeholder="git status&#10;git diff&#10;ls">${esc(st.allow_cmds.join(NL))}</textarea></div>
      <div class="frow" data-f="pmDeny"><div><b>指令黑名單</b><small>指令裡出現這些字就擋下，任何模式都一樣。一行一個。</small></div><textarea class="mono" rows="3" data-pl="deny_cmds" placeholder="git push&#10;npm publish">${esc(st.deny_cmds.join(NL))}</textarea></div>
      <div class="frow" data-f="pmPrivate"><div><b>私人資料夾</b><small>裡面的檔案要上傳到外部網站時一律先問你，全自動、「這個對話都允許」也一樣；讀取、交給模型看照常。工作資料夾裡的檔案不算。整顆磁碟寫磁碟代號加反斜線（例如 <code>D:\\</code>）。一行一個。</small></div><textarea class="mono" rows="4" data-pl="private_dirs" placeholder="~/Pictures&#10;D:\\Photos">${esc(st.private_dirs.join(NL))}</textarea></div>
      <div class="frow" data-f="pmPrivateOk"><div><b>私人資料夾例外</b><small>這些資料夾不算私人，照一般規則。一行一個。</small></div><textarea class="mono" rows="2" data-pl="private_allow" placeholder="D:\\Photos\\shared">${esc(st.private_allow.join(NL))}</textarea></div>
      <div class="frow" data-f="pmAskWait"><div><b>問你問題時等多久</b><small>模型用提問卡片問你時，這段時間沒回就自動略過，並告訴模型你可能不在，讓它自己判斷繼續（收不回來的事會留到最後再問）。點一下卡片的輸入框就停止倒數，一直等到你回答或按略過。0＝一直等。</small></div><div class="fctl"><label class="cin"><input type="number" data-pat min="0" max="86400" step="30" value="${st.ask_timeout}"><span>秒</span></label></div></div>
      <div class="frow" data-f="pmHeadless"><div><b>沒人在旁邊時</b><small>排程跑的對話碰到要先問的工具，沒有人能按允許。</small></div><div class="fctl"><div class="seg"><b data-ph="deny" class="${st.headless === 'deny' ? 'on' : ''}">擋下</b><b data-ph="approve" class="${st.headless === 'approve' ? 'on' : ''}">直接放行</b></div></div></div>
    </div>
    <div class="card" data-f="pmTry"><div class="card-hd"><b>試試看</b><small>輸入一個指令，看在各模式下會怎樣。</small></div>
      <div class="pm-try"><input class="mono" id="pmCmd" placeholder="例如 rm -rf build" value="git push --force"><span class="btn sm" id="pmTry">檢查</span></div>
      <div class="pm-res" id="pmRes"></div></div>`;
  const save = async (patch, msg) => {
    try { await api('POST', '/api/permissions', patch); notify('ok', msg || '權限設定已儲存'); } catch (e) { notify('error', '儲存失敗', e.message); }
  };
  const tryIt = async () => {
    const cmd = $('#pmCmd', box).value.trim(); if (!cmd) return;
    const rs = await Promise.all(modes.map((m) => api('POST', '/api/permissions/check', { mode: m, tool: 'terminal', command: cmd })));
    $('#pmRes', box).innerHTML = rs.map((r, i) => { const [cls, txt] = DEC[r.decision]; return `<div class="pm-r"><b>${esc(P_.modes[modes[i]][0])}</b><span class="tag ${cls}">${txt}</span><small>${esc(r.reason)}</small></div>`; }).join('');
  };
  $('#pmTry', box).onclick = tryIt;
  $('#pmCmd', box).onkeydown = (e) => { if (e.key === 'Enter') tryIt(); };
  tryIt();
  box.onclick = async (e) => {
    const pc = e.target.closest('[data-pc]');
    if (pc) { const order = ['auto', 'ask', 'deny']; const c = pc.dataset.pc; st.custom[c] = order[(order.indexOf(st.custom[c]) + 1) % 3]; await save({ custom: st.custom }, '自訂權限：' + P_.cats[c][0] + ' → ' + DEC[st.custom[c]][1]); renderPermsSec(box); return; }
    const ph = e.target.closest('[data-ph]');
    if (ph) { $$('[data-ph]', box).forEach((x) => x.classList.toggle('on', x === ph)); await save({ headless: ph.dataset.ph }); }
    const pdm = e.target.closest('[data-pdm]');
    if (pdm) { $$('[data-pdm]', box).forEach((x) => x.classList.toggle('on', x === pdm)); await save({ default_mode: pdm.dataset.pdm }); S.defaultPerm = pdm.dataset.pdm; renderPerm(); }
  };
  const pat = $('[data-pat]', box);
  if (pat) pat.onchange = async () => { const v = Math.max(0, Math.min(86400, Math.round(+pat.value || 0))); pat.value = v; await save({ ask_timeout: v }, v ? `提問等 ${askSpan(v)}沒回就略過` : '提問會一直等你回答'); };
  $$('[data-pl]', box).forEach((ta) => { ta.onchange = async () => { await save({ [ta.dataset.pl]: ta.value.split(/\r?\n/).map((s) => s.trim()).filter(Boolean) }); tryIt(); }; });
}

// ---- 提示詞與記憶：內部提示詞模式＋設定檔、人物檔、使用者檔、記憶檔（直接在這裡編輯）
const PF = { key: 'instructions', files: null, drafts: {} };
async function pfLoad() { const r = await api('GET', '/api/prompt-files'); PF.files = r.files; }
function pfStash() { const ta = $('#pfText'); if (ta && PF.files) PF.drafts[PF.key] = ta.value; }
function memOn(key) {
  const p = (S.plugins || []).find((x) => x.name === 'memory') || {};
  const v = (p.settings || {})[key];
  return v === undefined || v === null ? true : !!v;
}
function renderPromptsSec(box) {
  IP.only = null;
  const mode = (S.cfg.prompts && S.cfg.prompts.mode) || 'normal';
  const seg = (v, n) => `<b data-pmode="${v}" class="${mode === v ? 'on' : ''}">${n}</b>`;
  const PM = { lean: ['簡短', '只留必要指令，不寫語氣與舉例。', '審核只看有沒有證據，明顯沒做才不通過。'],
    normal: ['完整', '判準說清楚，但不冗長。預設。', '允許措辭與排版小瑕疵，不因不完美就判不通過。'] };
  box.innerHTML = `<div class="card">
    <div class="frow" data-f="pmode"><div><b>內部提示詞模式</b><small>子代理、審核、規劃、預案、看圖給模型的指令。改了就自動儲存，下一則訊息起生效。</small></div>
      <div class="fctl"><div class="seg">${seg('lean', '簡短')}${seg('normal', '完整')}</div></div></div>
    <div class="pm-ex"><b>${PM[mode][0]}</b><span>${PM[mode][1]}</span><small>例：${PM[mode][2]}</small></div>
  </div>
  <div class="card ip-card" data-f="ipBox">
    <div class="card-hd"><b>內部提示詞</b><small>WOOF 自己寫給模型的每一段話：審核、規劃、接續、壓縮、看圖。點開可以看全文、直接改（自動儲存），改壞了按「還原預設」。主模型的系統提示詞在對話的「上下文 → 總提示詞」。</small></div>
    <div id="ipBox"><div class="blank">讀取中…</div></div>
  </div>
  <div class="card pf-card" data-f="pfBox">
    <div class="card-hd"><b>設定檔・人物檔・使用者檔・記憶檔</b><small>存在 data/prompts/，每個對話都會把它們放進系統提示。</small></div>
    <div class="frow pf-memsw"><div><b>記憶放進提示詞（讀）</b><small>記憶檔、使用者檔會放進系統提示。關掉只是模型看不到內容——檔案不會被刪，你在下面照樣改得動。</small></div><div class="fctl"><span class="sw${memOn('allow_read') ? ' on' : ''}" data-memsw="allow_read"></span></div></div>
    <div class="frow pf-memsw"><div><b>讓模型自己寫記憶</b><small>就是 memory_write 工具，在<span class="genp-doc" data-goset="tools">「設定 → 工具」</span>開關（單一對話用「上下文 → 本回合工具」）。</small></div><div class="fctl"></div></div>
    <div id="pfBox"><div class="blank">讀取中…</div></div>
  </div>`;
  box.oninput = (e) => {
    const ipt = e.target.closest('[data-ipedit]');
    if (ipt) { ipQueue(ipt.dataset.ipedit, ipt.value); return; }
    if (e.target.id !== 'pfText') return;
    PF.drafts[PF.key] = e.target.value;
    const d = $('#pfDirty'); if (d) d.textContent = '尚未儲存…';
    clearTimeout(PF.timer); PF.timer = setTimeout(() => pfSave(true), 900);
  };
  box.onclick = async (e) => {
    const go = e.target.closest('[data-goset]');
    if (go) { openSettings(go.dataset.goset); return; }
    const ms = e.target.closest('[data-memsw]');
    if (ms) {
      const key = ms.dataset.memsw, on = !ms.classList.contains('on');
      ms.classList.toggle('on', on);
      try {
        const row = await api('POST', '/api/plugins/memory', { settings: { [key]: on } });
        const p = (S.plugins || []).find((x) => x.name === 'memory');
        if (p && row) p.settings = row.settings || p.settings;
        notify('ok', on ? '已允許' : '已關掉');
      } catch (err) {
        ms.classList.toggle('on', !on);
        notify('error', '儲存失敗', err.message);
      }
      return;
    }
    const b = e.target.closest('[data-pmode]');
    if (b) { pfStash(); S.cfg.prompts = { mode: b.dataset.pmode }; setDirty(true); renderPromptsSec(box); return; }
    const t = e.target.closest('[data-pf]');
    if (t) { pfStash(); if (PF.timer) { clearTimeout(PF.timer); PF.timer = null; if (PF.drafts[PF.key] !== undefined) pfSave(true); } PF.key = t.dataset.pf; pfRender(); return; }
    const ipr = e.target.closest('[data-iprow]');
    if (ipr && !e.target.closest('.ip-body')) { const k = ipr.dataset.iprow; IP.open.has(k) ? IP.open.delete(k) : IP.open.add(k); ipRender(); return; }
    const rs = e.target.closest('[data-ipreset]');
    if (rs) { ipReset(rs.dataset.ipreset); return; }
  };
  box.onchange = async (e) => {
    const ipt = e.target.closest('[data-pflim]');
    if (!ipt) return;
    const v = Math.round(Number(ipt.value) || 0);
    const f = PF.files.find((x) => x.key === PF.key);
    try {
      const r = await api('PUT', `/api/prompt-files/${PF.key}/limit`, { limit: v });
      if (f && r) Object.assign(f, r);
      notify('ok', `${f ? f.label : '上限'}改成 ${v} 字`);
    } catch (err) {
      notify('error', '上限沒存到', err.message);
    }
    pfRender();
  };
  pfLoad().then(pfRender).catch((e) => { const x = $('#pfBox'); if (x) x.innerHTML = `<div class="errbox">${esc(e.message)}</div>`; });
  ipLoad();
}
// ---- 方案模式：次數上限、審核時間上限、/goal 要不要跟著模式走，以及審核／拓展的提示詞（跟「內部提示詞」同一份覆寫）
const FLOW_PROMPTS = ['plan_todo', 'plan_todo_fix', 'plan_review', 'review', 'expand', 'plan_goal', 'plan_redo', 'review_fail'];
function renderFlowSec(box) {
  IP.only = FLOW_PROMPTS;
  const f = S.cfg.flow = Object.assign({ plan_rounds: 3, fix_rounds: 1, review_timeout: 300, context_chars: 1500, goal_gate: true, expand_model: '', review_model: '', max_steps: 30 }, S.cfg.flow || {});
  const mrow = (k, n, tag, d) => {
    const m = (S.models || []).find((x) => x.id === f[k]);
    return `<div class="auxrow" data-f="fl:${k}"><div><b>${n}<i>${tag}</i></b><small>${d}</small><div class="now">${esc(m ? `目前：${m.label || m.id}` : '目前：跟這個對話的模型')}</div></div>`
      + mpPairHtml('flow:' + k, f[k], { filter: (x) => auxFits('subagent', x), blank: '跟這個對話的模型', set: (v) => {
        f[k] = v || ''; setDirty(true);
        const now = document.querySelector(`.auxrow[data-f="fl:${k}"] .now`), mm = (S.models || []).find((x) => x.id === v);
        if (now) now.textContent = mm ? `目前：${mm.label || mm.id}` : '目前：跟這個對話的模型';
      } }) + '</div>';
  };
  const num = (k, min, max, step, unit) => `<label class="cin"><input type="number" data-fl="${k}" min="${min}" max="${max}" step="${step}" value="${f[k]}"><span>${unit}</span></label>`;
  const row = (id, title, hint, ctl) => `<div class="frow" data-f="${id}"><div><b>${title}</b><small>${hint}</small></div><div class="fctl">${ctl}</div></div>`;
  box.innerHTML = `<div class="card">
    ${row('flSteps', 'TODO 最多幾項', '執行的模型盤點現況後自己列 TODO，照實際工作量：小事 1～2 項，做一整個遊戲、一套系統這種大型工作可以很多項。做的時候模型加項、改項也照新的走。', num('max_steps', 1, 100, 1, '項'))}
    ${row('flRounds', '人工審核最多換幾版', '人工審核模式下你按「換個做法」時，模型照你的意見重列 TODO。到上限照最後一版做，你最後的意見交給模型。對抗、拓展模式的審核只看一次，意見交給模型自己判斷、調一次就做，不會一版一版打回。', num('plan_rounds', 1, 10, 1, '版'))}
    ${row('flFix', '做完驗收後最多補幾輪', '審核模型驗收發現缺口時補做幾輪，每補一輪再驗一次；再驗時先核對上次列的缺口補好了沒，不會每次換一批新要求。0＝不補，只把缺口告訴你。', num('fix_rounds', 0, 5, 1, '輪'))}
    ${row('flWait', '審核／拓展卡住多久就不等', '子代理在思考、輸出或跑工具都算有動靜，會一直等它想完；連續這麼久完全沒動靜才當作卡住，照目前這版繼續。0＝一直等。', num('review_timeout', 0, 3600, 30, '秒'))}
    ${row('flCtx', '附前文最多幾字', '你在對話中接著說（例如「0分」「不夠好 多想」）時，拓展、審核會一起看到之前在做什麼：以你說的為主，這句放最前面，接著是你之前說的，助手的回覆只留結尾一小段。中文一個字大約一個 token。0＝不附，只看這一句。', num('context_chars', 0, 20000, 500, '字'))}
    ${row('flGoal', '/goal 也照對話選的模式走', '開著：對話選了方案模式時，/goal 一樣先列 TODO、審核或拓展再做；放著讓它自己跑，你沒回應就照目前這版做。關掉：/goal 直接拆步驟做，做完一樣驗收。', `<span class="sw${f.goal_gate ? ' on' : ''}" data-flgoal></span>`)}
    <div class="pm-ex"><span>依目前設定，一個方案 TODO 審核 1 次、驗收最多 ${1 + f.fix_rounds} 次；加上等待上限，不會無限來回。</span></div>
  </div>
  <div class="card">
    ${mrow('expand_model', '拓展', '方案・拓展', '先替你的要求想更完整的做法，再交給審核。留空＝跟這個對話的模型。')}
    ${mrow('review_model', '審核', '方案審核・驗收', '審方案、做完驗收，也包括「審核上一則回覆」。留空＝跟這個對話的模型；選別家的模型比較不會放過自己寫的毛病。')}
    <div class="auxnote">只列能跑工具的 API 型模型（Claude Code CLI 不行）。對話的模型不能當子代理時，改用「模型用途 → 子代理」。</div>
  </div>
  <div class="card ip-card">
    <div class="card-hd"><b>審核與拓展的提示詞</b><small>點開可以直接改（自動儲存），改壞了按「還原預設」。跟「提示詞與記憶 → 內部提示詞」是同一份。</small></div>
    <div id="ipBox"><div class="blank">讀取中…</div></div>
  </div>`;
  box.oninput = (e) => { const ipt = e.target.closest('[data-ipedit]'); if (ipt) ipQueue(ipt.dataset.ipedit, ipt.value); };
  box.onchange = (e) => {
    const el = e.target.closest('[data-fl]'); if (!el) return;
    const [lo, hi] = [+el.min, +el.max]; const v = Math.max(lo, Math.min(hi, Math.round(Number(el.value) || 0)));
    el.value = v; f[el.dataset.fl] = v; setDirty(true); renderFlowSec(box);
  };
  box.onclick = (e) => {
    const g = e.target.closest('[data-flgoal]');
    if (g) { f.goal_gate = !f.goal_gate; g.classList.toggle('on', f.goal_gate); setDirty(true); return; }
    const ipr = e.target.closest('[data-iprow]');
    if (ipr && !e.target.closest('.ip-body')) { const k = ipr.dataset.iprow; IP.open.has(k) ? IP.open.delete(k) : IP.open.add(k); ipRender(); return; }
    const rs = e.target.closest('[data-ipreset]');
    if (rs) ipReset(rs.dataset.ipreset);
  };
  if (IP.data) ipRender(); else ipLoad();
}
// ---- 內部提示詞：woof/prompts.py 的全部段落，逐段檢視、覆寫（data/prompt_overrides.json）
const IP = { data: null, open: new Set(), timers: {} };
async function ipLoad() {
  try { IP.data = await api('GET', '/api/internal_prompts'); ipRender(); }
  catch (e) { const x = $('#ipBox'); if (x) x.innerHTML = `<div class="errbox">${esc(e.message)}</div>`; }
}
function ipRender() {
  const box = $('#ipBox'); if (!box || !IP.data) return;
  const { groups } = IP.data, items = IP.only ? IP.only.map((k) => IP.data.items.find((x) => x.key === k)).filter(Boolean) : IP.data.items;
  const mode = IP.data.mode = (S.cfg.prompts && S.cfg.prompts.mode) || 'normal';
  for (const it of items) it.active = it.override || it[mode];
  const total = items.reduce((n, it) => n + it.active.length, 0);
  const nov = items.filter((it) => it.override).length;
  box.innerHTML = `<div class="ip-sum">${items.length} 段・目前用「${mode === 'lean' ? '簡短' : '完整'}」寫法・合計 ${total} 字${nov ? `・<b>${nov} 段已覆寫</b>` : ''}</div>`
    + (IP.only ? [''] : groups).map((g) => {
      const rows = IP.only ? items : items.filter((it) => it.group === g);
      if (!rows.length) return '';
      return (g ? `<div class="ip-g">${esc(g)}</div>` : '') + rows.map((it) => {
        const open = IP.open.has(it.key);
        return `<div class="ip-row${open ? ' open' : ''}${it.override ? ' ov' : ''}" data-iprow="${it.key}">
          <div class="ip-hd"><b>${esc(it.title)}</b><span class="ip-when">${esc(it.when)}</span>
            <span class="ip-n" data-ipn="${it.key}">${it.override ? '已覆寫・' : ''}${it.active.length} 字</span></div>
          ${open ? `<div class="ip-body">
            <textarea class="mono ip-ta" data-ipedit="${it.key}" spellcheck="false" rows="${Math.min(14, Math.max(2, it.active.split('\n').length + Math.floor(it.active.length / 60)))}">${esc(it.active)}</textarea>
            <div class="ip-bar"><small>${it.vars.length ? `送出時代入：${it.vars.map((v) => `<code>{${esc(v)}}</code>`).join(' ')}・` : ''}<span data-ipst="${it.key}">${it.override ? '已覆寫（兩種寫法都用這段）' : '預設'}</span></small>
              <span class="grow"></span>${it.override ? `<span class="btn sm" data-ipreset="${it.key}">還原預設</span>` : ''}</div>
          </div>` : ''}
        </div>`;
      }).join('');
    }).join('');
}
function ipQueue(key, text) {
  const st = document.querySelector(`[data-ipst="${key}"]`); if (st) st.textContent = '尚未儲存…';
  clearTimeout(IP.timers[key]);
  IP.timers[key] = setTimeout(async () => {
    try {
      await api('PUT', `/api/internal_prompts/${key}`, { text });
      const it = IP.data.items.find((x) => x.key === key);
      const isDef = !text.trim() || text === it.lean || text === it.normal;
      it.override = isDef ? null : text; it.active = isDef ? it[IP.data.mode] : text;
      if (st) st.textContent = isDef ? '預設' : '已自動儲存（兩種寫法都用這段）';
      const n = document.querySelector(`[data-ipn="${key}"]`); if (n) n.textContent = `${it.override ? '已覆寫・' : ''}${it.active.length} 字`;
      const row = document.querySelector(`[data-iprow="${key}"]`); if (row) row.classList.toggle('ov', !!it.override);
      if (row && it.override && !row.querySelector('[data-ipreset]')) $('.ip-bar', row).insertAdjacentHTML('beforeend', `<span class="btn sm" data-ipreset="${key}">還原預設</span>`);
    } catch (e) { if (st) st.innerHTML = `<span class="qerr">沒存到：${esc(e.message)}</span>`; }
  }, 800);
}
async function ipReset(key) {
  clearTimeout(IP.timers[key]);
  try { await api('DELETE', `/api/internal_prompts/${key}`); await ipLoad(); notify('ok', '已還原預設'); }
  catch (e) { notify('error', '還原失敗', e.message); }
}
function pfRender() {
  const box = $('#pfBox');
  if (!box || !PF.files) return;
  const f = PF.files.find((x) => x.key === PF.key) || PF.files[0];
  PF.key = f.key;
  const txt = PF.drafts[f.key] ?? f.text;
  const cnt = f.entries === null || f.entries === undefined ? '' : `共 ${f.entries} 條（條目之間用一行 § 分隔）・`;
  const over = f.limit && (f.chars || 0) > f.limit;
  const count = cnt + (f.limit ? `<span class="${over ? 'qerr' : ''}">${f.chars || 0} 字${over ? '（超過上限，模型可能讀不完整）' : ''}</span>・上限 <input class="pf-lim mono" type="number" min="200" max="200000" step="100" value="${f.limit}" data-pflim title="這個檔的字數上限；模型用工具寫入時超過會被拒絕，手動編輯只提示"> 字・` : '');
  box.innerHTML = `<div class="seg pf-tabs">${PF.files.map((x) => `<b data-pf="${x.key}" class="${x.key === f.key ? 'on' : ''}">${esc(x.label)}</b>`).join('')}</div>
    <div class="pf-meta"><small>${esc(f.hint)}</small><small class="mono">${esc(f.path)}</small></div>
    <textarea id="pfText" class="mono pf-ta" rows="16" spellcheck="false">${esc(txt)}</textarea>
    <div class="pf-bar">
      <span class="muted">${count}<b id="pfDirty">${txt !== f.text ? '尚未儲存…' : '改了就自動儲存'}</b></span>
      <span class="grow"></span>
    </div>`;
}
async function pfSave(auto) {
  pfStash();
  const f = PF.files.find((x) => x.key === PF.key);
  const sent = PF.drafts[f.key] ?? f.text;
  try {
    const r = await api('PUT', `/api/prompt-files/${f.key}`, { text: sent });
    Object.assign(f, r);
    if ((PF.drafts[f.key] ?? f.text) === sent) delete PF.drafts[f.key];
    const d = $('#pfDirty'); if (d) d.textContent = PF.drafts[f.key] === undefined ? '已自動儲存。新對話起生效；進行中的對話等下次壓縮才套用，快取不會斷' : '尚未儲存…';
    if (!auto) pfRender();
  } catch (e) { const d = $('#pfDirty'); if (d) d.innerHTML = `<span class="qerr">沒存到：${esc(e.message)}</span>`; }
}
// ---- 壓縮（設定存在 context 插件，儲存後插件會重新載入）
const CMP_KEYS = ['window', 'trigger', 'wait_at', 'tail_tokens', 'summary_tokens', 'quote_count', 'quote_tokens', 'quote_each_chars', 'quote_reply_chars'];
// 壓縮用的上下文大小（設定頁填的）；0＝照模型。用量圈、上下文面板都用它算百分比
async function loadCtxCap() {
  try { const p = (await api('GET', '/api/plugins')).find((r) => r.name === 'context'); S.ctxOn = !!(p && p.enabled); S.ctxCap = p && p.enabled ? Number((p.settings || {}).window) || 0 : 0; }
  catch { S.ctxCap = S.ctxCap || 0; }
  renderMeter();
}
// 這個對話在上下文面板設的上限；0＝照設定。壓縮插件關掉時不算
const sessImgTok = () => Number(((cur() || {}).engine_state || {}).img_tok) || 0;
const globalImgTok = () => { const v = (S.plugins || []).find((x) => x.name === 'vision'); return Number(((v && v.settings) || {}).max_tokens) || 1500; };
const sessWin = () => S.ctxOn === false ? 0 : Number(((cur() || {}).engine_state || {}).ctx_window) || 0;
function winOf(u, m) {
  const mw = Number(m && m.context_window) || 0, cap = sessWin() || Number(S.ctxCap) || 0;
  if (cap > 0) return mw ? Math.min(cap, mw) : cap;
  return mw || Number(u && u.context_window) || 0;
}
async function renderCompressSec(box) {
  box.innerHTML = '<div class="card"><div class="blank">讀取中…</div></div>';
  let rows = [];
  try { rows = await api('GET', '/api/plugins'); } catch (e) { box.innerHTML = `<div class="blank">${esc(e.message)}</div>`; return; }
  const p = rows.find((r) => r.name === 'context');
  if (!p) { box.innerHTML = '<div class="blank">找不到 context 插件，請到「插件」頁確認已載入</div>'; return; }
  const sc = p.settings_schema || {};
  const val = (k) => ((p.settings || {})[k] ?? (sc[k] || {}).default ?? '');
  const vp = rows.find((r) => r.name === 'vision');
  const vval = (k) => ((vp && vp.settings) || {})[k] ?? (((vp && vp.settings_schema) || {})[k] || {}).default ?? '';
  const vnum = (k, min, max, unit = '', cls = '') => `<label class="cin ${cls}"><input type="number" data-vnum="${k}" min="${min}" max="${max}" value="${esc(String(vval(k)))}"><span>${unit}</span></label>`;
  const num = (k, min, max, unit = '', cls = '') => `<label class="cin ${cls}"><input type="number" data-cnum="${k}" min="${min}" max="${max}" value="${esc(String(val(k)))}"><span>${unit}</span></label>`;
  const row = (id, title, hint, ctl) => `<div class="frow" data-f="${id}"><div><b>${title}</b><small>${hint}</small></div><div>${ctl}</div></div>`;
  const cm = selectedModel();
  const capNow = cm && cm.context_window ? `<br>目前的模型 ${esc(cm.label)}：${Number(cm.context_window).toLocaleString()} token。` : '';
  const sumHtml = () => `目前：上下文 <b>${Number(val('window')) ? Number(val('window')).toLocaleString() + ' token' : '照模型'}</b>・用到 <b>${esc(String(val('trigger')))}%</b> 背景壓縮、<b>${esc(String(val('wait_at')))}%</b> 才等・原樣保留 <b>${Number(val('tail_tokens')).toLocaleString()} token</b>・摘要上限 <b>${Number(val('summary_tokens')).toLocaleString()} token</b>・附原話 <b>${esc(String(val('quote_count')))} 則</b>`;
  box.innerHTML = `
    <div class="card cmp">
      <div class="cmp-sum">${sumHtml()}</div>
    </div>
    <div class="cmp-h">什麼時候壓縮</div>
    <div class="card cmp">
      ${row('c-window', '上下文大小', `0＝照模型本身的上下文窗口。填 100000 就當作只有 10 萬：壓縮門檻和對話框的用量圈都用它算。比模型本身大時以模型為準。${capNow}`, num('window', 0, 10000000, 'token', 'wide'))}
      ${row('c-trigger', '壓縮門檻', '用量達到上下文大小的這個百分比，就在背景把較早的對話寫成摘要。回合結束後、回合進行中都一樣：對話照常往下跑，不用等；寫好後下一次送出開始用「摘要＋最近幾則」。', num('trigger', 10, 95, '%'))}
      ${row('c-wait', '等待線', '用量到這個百分比時，背景的摘要還沒寫好，才停下來等它（沒在寫就當場壓縮），免得上下文爆掉。比壓縮門檻低或一樣＝每次都等。', num('wait_at', 10, 99, '%'))}
    </div>
    <div class="cmp-h">怎麼壓縮</div>
    <div class="card cmp">
      ${row('c-tail', '原樣保留多少', '壓縮後最近的訊息原樣保留多少 token（1000 到 200000），照模型實際算法校正過，最多上下文的 25%。至少留最後一步，不拆開工具呼叫和結果。', num('tail_tokens', 1000, 200000, 'token', 'wide'))}
      ${row('c-sum', '摘要上限', '摘要最多幾 token（1000 到 30000）。這是保險，不是目標：各段不設字數，事情簡單就短。再壓縮時模型只改有變的行，沒變的程式原樣保留；超過上限才縮做完很久的事。摘要加原樣保留超過上下文一半時，這次才自動壓低並通知。', num('summary_tokens', 1000, 30000, 'token', 'wide'))}
      ${row('c-quote', '附幾則原話', '摘要後面照抄你最近幾則原話（0 到 20，0＝不附）。更早的寫進摘要，原文用 session_search 查得到。', num('quote_count', 0, 20, '則'))}
      ${row('c-quotetok', '原話上限', '附的原話合計最多幾 token（0 到 20000）。', num('quote_tokens', 0, 20000, 'token', 'wide'))}
      ${row('c-quoteeach', '單則原話上限', '單則原話最多幾字（100 到 20000）。超過只附開頭和結尾（例如直接貼文件），中間註明用 session_search 查全文。', num('quote_each_chars', 100, 20000, '字', 'wide'))}
      ${row('c-quotehead', '附助手開頭幾字', '每則原話前面附它回應的助手那則開頭幾字（0 到 2000，0＝不附）。先講結論的回覆，開頭就看得出你回的是什麼。', num('quote_reply_chars', 0, 2000, '字'))}
    </div>
    <div class="cmp-h">圖片</div>
    <div class="card cmp">
      ${vp ? row('c-imgtok', '每張圖最多幾 token', '你貼的圖、工具附的圖、截圖都先縮到這個量以內再送（200 到 4784）。Claude 每 28×28 像素算 1 個 token：1500 約等於 16:9 的 1416×797、正方形 1062×1062。改了以後新的圖照新設定；工具附過的圖維持當時大小，你貼過的圖下一次送出起改用新大小（快取重算一次）。', vnum('max_tokens', 200, 4784, 'token', 'wide'))
      + row('c-imgpx', '圖最長邊', '另一個上限：最長邊不超過幾像素（256 到 2576）。', vnum('max_px', 256, 2576, 'px', 'wide')) : ''}
      ${row('c-imgkeep', '工具圖保留上限', '先按 Token 預算保留最近對話，再從這段裡最多留最新 8 張工具圖。有 3 張就留 3 張。上限可設 0 到 50 張，實際張數也受傳輸容量限制。', num('keep_images', 0, 50, '張'))}
      <div class="cmp-foot" data-f="cSave"><span class="btn primary" data-cmpsave>儲存壓縮設定</span><span class="btn" data-cmpnow${S.sid ? '' : ' style="opacity:.5"'}>立即壓縮目前對話</span></div>
    </div>`;
  // 數值夾在欄位的範圍內；空白＝預設值
  const numOf = (el, def) => {
    const lo = Number(el.min), hi = Number(el.max);
    let v = el.value.trim() === '' ? Number(def) : Number(el.value);
    if (!Number.isFinite(v)) v = Number(def) || 0;
    v = Math.round(Math.min(Number.isFinite(hi) && el.max !== '' ? hi : v, Math.max(Number.isFinite(lo) && el.min !== '' ? lo : v, v)));
    el.value = v;
    return v;
  };
  // 存設定：後端整份覆寫，所以帶上原本的值（只留插件現有的設定鍵，舊版留下的鍵順便清掉）
  // 改的值當下記住（切到別頁才存也不會漏）
  const vsc = (vp && vp.settings_schema) || {};
  const pend = {}, vpend = {};
  const note = (el) => {
    if (el.dataset.cnum) pend[el.dataset.cnum] = numOf(el, (sc[el.dataset.cnum] || {}).default);
    else if (el.dataset.vnum) vpend[el.dataset.vnum] = numOf(el, (vsc[el.dataset.vnum] || {}).default);
  };
  let timer = 0, saving = Promise.resolve();
  const save = () => {
    clearTimeout(timer);
    saving = saving.then(async () => {
      if (!Object.keys(pend).length && !Object.keys(vpend).length) return;
      const settings = { ...Object.fromEntries(Object.entries(p.settings || {}).filter(([k]) => k in sc)), ...pend };
      const vset = { ...Object.fromEntries(Object.entries((vp && vp.settings) || {}).filter(([k]) => k in vsc)), ...vpend };
      const sent = [{ ...pend }, { ...vpend }];
      setSaveState('busy');
      try {
        if (Object.keys(sent[0]).length) { const r = await api('POST', '/api/plugins/context', { settings }); p.settings = r.settings || settings; }
        if (vp && Object.keys(sent[1]).length) { const rv = await api('POST', '/api/plugins/vision', { settings: vset }); vp.settings = rv.settings || vset; }
      } catch (err) { setSaveState('err', err.message); notify('error', '壓縮設定沒存到', err.message); return; }
      // 存的期間又改了的留著下一次存
      for (const [k, v] of Object.entries(sent[0])) if (pend[k] === v) delete pend[k];
      for (const [k, v] of Object.entries(sent[1])) if (vpend[k] === v) delete vpend[k];
      setSaveState('ok');
      const sum = box.querySelector('.cmp-sum'); if (sum) sum.innerHTML = sumHtml();
      loadCtxCap();
    });
    return saving;
  };
  // 改了就自動存（停手 0.6 秒後）；離開欄位時立刻存
  box.oninput = (e) => {
    const el = e.target.closest('[data-cnum],[data-vnum]'); if (!el || el.value.trim() === '') return;
    if (el.dataset.cnum) pend[el.dataset.cnum] = Number(el.value); else vpend[el.dataset.vnum] = Number(el.value);
    setSaveState('wait'); clearTimeout(timer); timer = setTimeout(() => { box.querySelectorAll('[data-cnum],[data-vnum]').forEach((x) => { if (x.dataset.cnum in pend || x.dataset.vnum in vpend) note(x); }); save(); }, 600);
  };
  box.onchange = (e) => { const el = e.target.closest('[data-cnum],[data-vnum]'); if (el) { note(el); save(); } };
  box.onclick = async (e) => {
    if (e.target.closest('[data-cmpsave]')) {
      box.querySelectorAll('[data-cnum],[data-vnum]').forEach(note);
      await save();
      notify('ok', '壓縮設定已儲存', '下一次壓縮就用新設定');
      return;
    }
    if (e.target.closest('[data-cmpnow]')) {
      if (!S.sid) { notify('warn', '先開一個對話'); return; }
      await compactNow();
    }
  };
}
// ---- 輔助模型
const AUX = [
  ['fallback', '備用模型', '預設不用', '主要模型出錯（限流、額度用完、連不上，服務商自己的重試都用完）時，這一回合改用它接手。預設留空：直接停下來告訴你比換一個不熟的模型接著做安全。真的要設就挑一個你也信得過的。'],
  ['vision', '看圖', '圖片分析', '主模型不能看圖時，用這個模型把圖轉成文字（貼的圖、vision_analyze、view_page 截圖）。要選支援看圖的。'],
  ['compact', '壓縮', '上下文壓縮', '把較早的對話寫成摘要。留空＝跟這個對話的模型；建議選便宜、上下文大的模型。'],
  ['subagent', '子代理', 'delegate_task', '主模型派子代理時預設用的模型。留空＝跟這個對話的模型。方案模式的拓展、審核在「設定 → 方案模式」另外選；對話的模型不能當子代理時也用這裡的。需要 API 型連線（Claude Code CLI 不行）。'],
  ['image', '生圖', 'delegate_task image', '主模型派子代理生圖（model 填 image）時用的模型。只列生圖模型；留空＝第一個有 key 的生圖模型。'],
  ['video', '生影片', 'delegate_task video', '主模型派子代理生影片（model 填 video）時用的模型。只列影片模型；留空＝第一個有 key 的影片模型。'],
  ['review', '自動審核', '先問我', '權限要問你的動作，先交給這個模型判斷（只給工具名稱、參數、工作目錄，不給對話內容）。判定安全就直接放行並在對話裡留一行紀錄，判不出來或有疑慮才問你。危險指令一律問你。留空就不審核。建議選便宜、快的模型。'],
];
// ---- 統一下拉選單（取代原生 select，與對話框的浮動選單同風格）
let SPICK_ANCHOR = null;
function spickEl() {
  let el = document.querySelector('.spick');
  if (!el) {
    el = document.createElement('div'); el.className = 'spick'; document.body.appendChild(el);
    el.addEventListener('mousedown', (e) => e.stopPropagation());
    el.addEventListener('click', (e) => {
      const r = e.target.closest('.si'); if (!r || r.classList.contains('dis')) return;
      const fn = el._onPick; closeSpick(); if (fn) fn(r.dataset.v);
    });
  }
  return el;
}
function closeSpick() { const el = document.querySelector('.spick'); if (el) el.classList.remove('on'); SPICK_ANCHOR = null; }
function openSpick(anchor, items, current, onPick) {
  const el = spickEl();
  if (el.classList.contains('on') && SPICK_ANCHOR === anchor) { closeSpick(); return; }
  SPICK_ANCHOR = anchor; el._onPick = onPick;
  el.innerHTML = items.map((it) => `<div class="si${it.v === current ? ' on' : ''}${it.disabled ? ' dis' : ''}" data-v="${esc(it.v)}">`
    + `<span class="sck">${it.v === current ? ico('check') : ''}</span>`
    + `<span class="st"><b>${esc(it.label)}</b>${it.sub ? `<small>${esc(it.sub)}</small>` : ''}</span></div>`).join('')
    || '<div class="sh">沒有可選的項目</div>';
  el.classList.add('on');
  const b = anchor.getBoundingClientRect();
  const w = Math.max(240, b.width);
  el.style.minWidth = w + 'px';
  const h = Math.min(el.scrollHeight, 360);
  el.style.left = Math.max(8, Math.min(b.left, innerWidth - w - 8)) + 'px';
  el.style.top = (b.bottom + 6 + h > innerHeight ? Math.max(8, b.top - h - 6) : b.bottom + 6) + 'px';
}
// ---- 共用模型選擇：先選服務商，再選模型。設定頁選模型的地方都用這組。
const MPICK = {};        // id -> { o, cur }，每次渲染時登記
const MPICK_VENDOR = {}; // id -> 已選服務商（還沒選模型時）
// 設定頁選模型時列哪些：「編輯模型」有勾、插件有載入的；已經選著的照樣列，設定值不會看起來不見
function mpShown(m, cur) { return (m.enabled !== false && m.available !== false) || m.id === cur; }
function mpVendorList(filter, cur) {
  const seen = new Map();
  for (const m of S.models || []) if (filter(m) && mpShown(m, cur) && !seen.has(m.vendor)) seen.set(m.vendor, m.vendor_label || m.vendor || '其他');
  return [...seen].map(([id, label]) => ({ id, label }));
}
function mpVendorOf(id) {
  const p = MPICK[id]; if (!p) return '';
  const m = (S.models || []).find((x) => x.id === p.cur);
  return m ? m.vendor : (MPICK_VENDOR[id] || '');
}
function mpPairHtml(id, cur, o) {
  MPICK[id] = { o, cur: cur || '' };
  const filter = o.filter || (() => true);
  const m = (S.models || []).find((x) => x.id === (cur || ''));
  const vid = mpVendorOf(id);
  const vend = mpVendorList(filter, cur).find((v) => v.id === vid) || (m ? { label: m.vendor_label || m.vendor } : null);
  const vText = vend ? vend.label : (o.blank || '未設定');
  const mText = m ? m.label : (vid ? '請選模型' : '—');
  return `<div class="apair mpick" data-mpid="${esc(id)}">`
    + `<button class="pill2" data-mpv="${esc(id)}"><span class="pk">服務商</span><b>${esc(vText)}</b><svg><use href="#i-down"/></svg></button>`
    + `<button class="pill2" data-mpm="${esc(id)}"${vid ? '' : ' disabled'}><span class="pk">模型</span><b>${esc(mText)}</b><svg><use href="#i-down"/></svg></button>`
    + '</div>';
}
function mpRefresh(id) {
  const p = MPICK[id]; if (!p) return;
  const el = [...document.querySelectorAll('.mpick')].find((x) => x.dataset.mpid === id);
  if (el) el.outerHTML = mpPairHtml(id, p.cur, p.o);
}
function mpSet(id, v) {
  const p = MPICK[id]; if (!p) return;
  const nv = v || '';
  if (nv) delete MPICK_VENDOR[id];
  if (nv !== p.cur) { p.cur = nv; p.o.set(nv); }
  mpRefresh(id);
}
document.addEventListener('click', (e) => {
  const vb = e.target.closest('[data-mpv]');
  if (vb) {
    const id = vb.dataset.mpv, p = MPICK[id]; if (!p) return;
    const filter = p.o.filter || (() => true);
    const items = [{ v: '', label: p.o.blank || '未設定' }, ...mpVendorList(filter, p.cur).map((v) => ({
      v: v.id, label: v.label, sub: `${(S.models || []).filter((m) => m.vendor === v.id && filter(m) && mpShown(m, p.cur)).length} 個模型` }))];
    openSpick(vb, items, mpVendorOf(id), (vid) => {
      if (!vid) { delete MPICK_VENDOR[id]; mpSet(id, ''); return; }
      MPICK_VENDOR[id] = vid;
      const m = (S.models || []).find((x) => x.id === p.cur);
      if (m && m.vendor !== vid) mpSet(id, ''); else mpRefresh(id);
    });
    return;
  }
  const mb = e.target.closest('[data-mpm]');
  if (mb) {
    const id = mb.dataset.mpm, p = MPICK[id]; if (!p) return;
    const vid = mpVendorOf(id), filter = p.o.filter || (() => true);
    const items = (S.models || []).filter((m) => m.vendor === vid && filter(m) && mpShown(m, p.cur)).map((m) => {
      const subs = [m.no_key ? '還沒設 API key' : '', m.vision ? '看圖' : '', m.available === false ? '插件未載入' : ''].filter(Boolean);
      return { v: m.id, label: m.label || m.id, sub: subs.join(' · '), disabled: m.available === false };
    });
    openSpick(mb, items, p.cur, (mid) => mpSet(id, mid));
  }
});
// ---- 多選模型：跟模型商頁一樣依服務商分組、可收合，每個模型一個勾選框；可再指定一個「預設」
const MCHK = {};             // id -> { sel:Set, def, o }
const MCHK_OPEN = new Set(); // 展開中的「id|服務商」
function mchkHtml(id, selected, o) {
  const sel = new Set((Array.isArray(selected) ? selected : String(selected || '').split(',')).map((x) => x.trim()).filter(Boolean));
  MCHK[id] = { sel, def: o.def || '', o };
  const filter = o.filter || (() => true);
  const ms = (S.models || []).filter((m) => m.kind !== 'image' && m.kind !== 'video' && !m.hidden && filter(m) && (mpShown(m) || sel.has(m.id)));
  const groups = new Map();
  for (const m of ms) {
    const k = m.vendor || '';
    if (!groups.has(k)) groups.set(k, { label: m.vendor_label || m.vendor || '其他', list: [] });
    groups.get(k).list.push(m);
  }
  const hasDef = 'def' in o;
  const rows = [...groups].map(([vid, g]) => {
    const n = g.list.filter((m) => sel.has(m.id)).length;
    const open = MCHK_OPEN.has(id + '|' + vid);
    const all = n === g.list.length;
    const items = g.list.map((m) => {
      const on = sel.has(m.id), isDef = hasDef && MCHK[id].def === m.id;
      const subs = [m.model && m.model !== m.label ? m.model : '', m.no_key ? '還沒設 API key' : '', m.vision ? '看圖' : ''].filter(Boolean).join(' · ');
      return `<div class="mci${on ? ' on' : ''}" data-mcm="${esc(m.id)}"><span class="cbx${on ? ' on' : ''}">${on ? ico('check') : ''}</span>`
        + `<span class="mcn"><b>${esc(m.label || m.id)}</b>${subs ? `<small>${esc(subs)}</small>` : ''}</span>`
        + (hasDef ? `<span class="mcdef${isDef ? ' on' : ''}" data-mcdef="${esc(m.id)}" title="${isDef ? '目前的預設' : '設為預設'}">${isDef ? '預設' : '設為預設'}</span>` : '')
        + '</div>';
    }).join('');
    return `<div class="mcg${open ? ' open' : ''}" data-mcv="${esc(vid)}"><div class="mcgh">${avatar(g.label)}`
      + `<div class="vname"><b>${esc(g.label)}</b><small>${g.list.length} 個模型</small></div>`
      + `<span class="mccount${n ? ' on' : ''}">${n ? `已勾 ${n}` : '未勾'}</span>`
      + `<span class="ptlink" data-mcall="${all ? 0 : 1}">${all ? '全部取消' : '全選'}</span>${ico('right', 'chev')}</div>`
      + `<div class="mcgb">${items}</div></div>`;
  }).join('');
  return `<div class="mchk" data-mcid="${esc(id)}">${rows || '<div class="blank">沒有可選的模型</div>'}</div>`;
}
function mchkRefresh(id) {
  const p = MCHK[id]; if (!p) return;
  const el = [...document.querySelectorAll('.mchk')].find((x) => x.dataset.mcid === id);
  if (el) el.outerHTML = mchkHtml(id, [...p.sel], { ...p.o, ...('def' in p.o ? { def: p.def } : {}) });
}
function mchkCommit(id) {
  const p = MCHK[id];
  const order = (S.models || []).map((m) => m.id).filter((x) => p.sel.has(x));
  if ('def' in p.o) p.o.def = p.def;
  p.o.set(order, p.def);
  mchkRefresh(id);
}
document.addEventListener('click', (e) => {
  const box = e.target.closest && e.target.closest('.mchk'); if (!box) return;
  const id = box.dataset.mcid, p = MCHK[id]; if (!p) return;
  e.stopPropagation();
  const g = e.target.closest('.mcg'), vid = g ? g.dataset.mcv : '';
  const d = e.target.closest('[data-mcdef]');
  if (d) {
    const mid = d.dataset.mcdef;
    p.def = p.def === mid ? '' : mid;
    if (p.def) p.sel.add(mid);
    mchkCommit(id); return;
  }
  const all = e.target.closest('[data-mcall]');
  if (all) {
    const ids = [...g.querySelectorAll('[data-mcm]')].map((x) => x.dataset.mcm);
    for (const x of ids) { if (all.dataset.mcall === '1') p.sel.add(x); else { p.sel.delete(x); if (p.def === x) p.def = ''; } }
    MCHK_OPEN.add(id + '|' + vid);
    mchkCommit(id); return;
  }
  const it = e.target.closest('[data-mcm]');
  if (it) {
    const mid = it.dataset.mcm;
    if (p.sel.has(mid)) { p.sel.delete(mid); if (p.def === mid) p.def = ''; } else p.sel.add(mid);
    mchkCommit(id); return;
  }
  if (e.target.closest('.mcgh')) {
    const k = id + '|' + vid;
    MCHK_OPEN.has(k) ? MCHK_OPEN.delete(k) : MCHK_OPEN.add(k);
    g.classList.toggle('open');
  }
}, true);
// 輔助模型各用途：服務商 → 模型
function auxFits(task, m) {
  const v = S.cfg.vendors.find((x) => x.id === m.vendor) || {};
  const provider = m.provider || v.provider;
  if (task !== 'fallback' && provider === 'claude_cli') return false;
  if (task === 'vision' && !m.vision) return false;
  // 生圖／影片模型不會跑工具，不能當子代理、看圖、壓縮、審核；要生圖由主模型 delegate_task 填 model=image／video
  if (task === 'image' || task === 'video') return m.kind === task;
  if (task !== 'fallback' && (m.kind === 'image' || m.kind === 'video')) return false;
  return true;
}
// 一般子代理的思考強度（存在 subagent 插件的 effort）；拓展／審核固定跟隨主對話
const SUB_EFFORT = () => [
  { v: 'follow', label: '跟隨主對話', sub: '主對話選幾檔就用幾檔' },
  { v: 'default', label: '模型預設', sub: '用子代理模型自己的預設強度' },
  ...EFFORT_SCALE.map((e) => ({ v: e, label: EFFORT_LABEL[e], sub: (EFFORT_HINT[e] || '') + '（模型沒有這一檔就往下用最近的）' })),
];
function subEffortNow() {
  const pl = (S.plugins || []).find((x) => x.name === 'subagent');
  const v = String(((pl && pl.settings) || {}).effort || 'follow').toLowerCase();
  return (SUB_EFFORT().find((x) => x.v === v) || SUB_EFFORT()[0]);
}
function subagentRowHtml(n, tag) {
  const pl = (S.plugins || []).find((x) => x.name === 'subagent');
  if (!pl) return '';
  const list = String((pl.settings || {}).models || '').split(',').map((x) => x.trim()).filter(Boolean);
  const def = S.cfg.aux.subagent || '';
  const dm = S.cfg.models.find((x) => x.id === (def || S.cfg.default_model));
  const names = list.map((id) => (S.cfg.models.find((x) => x.id === id) || {}).label || id);
  const now = `<span>預設：</span>${esc(def ? (dm ? dm.label || dm.id : def) : '跟隨主模型')}${!def && dm ? `（${esc(dm.label || dm.id)}）` : ''}`
    + `<span>　可指派：</span>${esc(names.length ? names.join('、') : '只用預設')}`;
  return `<div class="auxrow auxwide" data-f="aux:subagent"><div><b>${n}<i>${tag}</i></b>`
    + '<small>勾選子代理可以用的模型（可多選），主代理派工時依任務從勾選的裡面挑；沒指定時用標「預設」的那個，沒設預設就跟隨主模型。需要 API 型連線（Claude Code CLI 不行）。建議只勾便宜或免費的。</small>'
    + `<div class="now">${now}</div>`
    + `<div class="subeff"><button class="pill2" data-subeff><span class="pk">思考強度</span><b>${esc(subEffortNow().label)}</b><svg><use href="#i-down"/></svg></button>`
    + '<small>拓展、審核一律跟隨主對話</small></div>'
    + `<div class="subnum"><label>同時最多<input type="number" min="1" max="64" step="1" data-subn="max_parallel" value="${esc(String((pl.settings || {}).max_parallel ?? 3))}" class="num">個</label>`
    + '<small>同時最多：同一個對話底下同時在跑的子代理，重開接回的、子代理再派的都算（拓展、審核不算）。滿了再派會退回給主模型，等前面的做完或停掉再派。</small></div></div>'
    + mchkHtml('aux:subagent', list, {
      filter: (x) => auxFits('subagent', x), def,
      set: (sel, d) => {
        if (d) S.cfg.aux.subagent = d; else delete S.cfg.aux.subagent;
        setDirty(true);
        pl.settings = { ...(pl.settings || {}), models: sel.join(',') };
        savePluginSetting('subagent', 'models', sel.join(','), true);   // 設定頁自己會顯示存檔狀態
        const row = document.querySelector('.auxrow.auxwide .now');
        if (row) { const t = subagentRowHtml(n, tag).match(/<div class="now">([\s\S]*?)<\/div>/); if (t) row.innerHTML = t[1]; }
      },
    })
    + '</div>';
}
function genRowHtml(k, n, tag, d) {
  // 存在 media 插件的 image_model／video_model：跟插件設定頁、image_generate／video_generate 工具是同一份
  const pl = (S.plugins || []).find((x) => x.name === 'media');
  const key = `${k}_model`, cur = String(((pl && pl.settings) || {})[key] || '');
  const m = S.cfg.models.find((x) => x.id === cur);
  const none = !(S.models || []).some((x) => x.kind === k);
  const now = m ? `目前：${m.label || m.id}` : none ? `目前：還沒有${n === '生圖' ? '生圖' : '影片'}模型，到「模型商」加一個` : '目前：自動（第一個有 key 的）';
  return `<div class="auxrow" data-f="aux:${k}"><div><b>${n}<i>${tag}</i></b><small>${d}</small><div class="now">${esc(now)}</div></div>`
    + mpPairHtml('aux:' + k, cur, {
      filter: (x) => auxFits(k, x),
      blank: '自動',
      set: (v) => {
        if (!pl) { notify('err', '沒有 media 插件，存不了'); return; }
        pl.settings = { ...(pl.settings || {}), [key]: v || '' };
        savePluginSetting('media', key, v || '', true);
        const row = document.querySelector(`.auxrow[data-f="aux:${k}"] .now`);
        const mm = S.cfg.models.find((x) => x.id === v);
        if (row) row.textContent = mm ? `目前：${mm.label || mm.id}` : '目前：自動（第一個有 key 的）';
        renderGenParams(k, v || '');
      },
    })
    + `</div><div class="genp" data-genp="${k}"></div>`;
}
// 生成參數：選了生圖／影片模型後，列出它能調的比例、解析度、秒數（依官方文件），存成這個模型的預設
async function renderGenParams(k, mid) {
  const box = document.querySelector(`.genp[data-genp="${k}"]`);
  if (!box) return;
  if (!mid) { box.innerHTML = '<small>選定模型後，這裡會列出它能調的參數（比例、解析度、秒數）。</small>'; return; }
  let s;
  try { s = await api('GET', `/api/media/spec?model=${encodeURIComponent(mid)}`); } catch { box.innerHTML = ''; return; }
  const cur = s.current || {};
  const sel = (key, label, opts) => (opts && opts.length
    ? `<label>${label}<select data-gp="${key}">${opts.map((o) => `<option${String(o) === String(cur[key]) ? ' selected' : ''}>${esc(String(o))}</option>`).join('')}</select></label>` : '');
  const secs = s.seconds
    ? `<label>秒數<input type="number" data-gp="seconds" min="${s.seconds[0]}" max="${s.seconds[1]}" value="${esc(String(cur.seconds || ''))}"><em>${s.seconds[0]}–${s.seconds[1]}</em></label>` : '';
  box.innerHTML = `<div class="genp-row">${sel('ratio', '比例', s.ratios)}${sel('size', '解析度', s.sizes)}${sel('resolution', '解析度', s.resolutions)}${secs}</div>
    <small>${esc(s.note || '')} 主模型沒指定就用這裡的值；指定了不支援的會換成最接近的，並回報改了什麼。${s.doc ? ` <a class="genp-doc" data-href="${esc(s.doc)}">官方文件</a>` : ''}</small>`;
  box.onclick = (e) => { const a = e.target.closest('.genp-doc'); if (a) window.open(a.dataset.href, '_blank'); };
  box.onchange = async () => {
    const body = {};
    box.querySelectorAll('[data-gp]').forEach((x) => { body[x.dataset.gp] = x.type === 'number' ? (Number(x.value) || '') : x.value; });
    try { await api('PUT', `/api/media/gen/${encodeURIComponent(mid)}`, body); notify('ok', '已存生成參數'); }
    catch (err) { notify('error', '存不了', err.message); }
  };
}
function auxRowHtml(k, n, tag, d) {
  if (k === 'image' || k === 'video') return genRowHtml(k, n, tag, d);
  if (k === 'subagent' && (S.plugins || []).some((x) => x.name === 'subagent')) return subagentRowHtml(n, tag);
  const cur = S.cfg.aux[k] || '';
  const m = S.cfg.models.find((x) => x.id === cur);
  const dm = S.cfg.models.find((x) => x.id === S.cfg.default_model);
  const off = k === 'fallback' || k === 'review';
  const follow = k === 'fallback' ? '不設備用（出錯就停下）' : k === 'review' ? '不使用（照權限問你）' : '跟隨主模型';
  const now = m ? `目前：${m.label || m.id}` : `目前：${follow}${dm && !off ? `（${dm.label || dm.id}）` : ''}`;
  // 看圖：主模型優先（主模型能看就自己看，這裡選的只在它不能看時用）或一律用這裡選的模型；沒選模型時兩種一樣，切換鍵變灰
  const vr = k !== 'vision' ? '' : `<div class="seg vroute${cur ? '' : ' dis'}" title="沒選看圖模型時兩種一樣：都是主模型自己看">${[
    ['native', '主模型優先', '主模型能看圖就自己看；不能看（或被服務商拒收）才交給這裡選的模型'],
    ['aux', '一律用看圖模型', '不管主模型能不能看，圖都先交給這裡選的模型轉成文字，主模型只收文字'],
  ].map(([v, t, h]) => `<b class="${(S.cfg.vision_route || 'native') === v ? 'on' : ''}" data-vroute="${v}" title="${h}">${t}</b>`).join('')}</div>`;
  return `<div class="auxrow" data-f="aux:${k}"><div><b>${n}<i>${tag}</i></b><small>${d}</small><div class="now">${now}</div>${vr}</div>`
    + mpPairHtml('aux:' + k, cur, {
      filter: (x) => auxFits(k, x),
      blank: follow,
      set: (v) => {
        if (v) S.cfg.aux[k] = v; else delete S.cfg.aux[k];
        if (k === 'vision') { const sg = document.querySelector('.vroute'); if (sg) sg.classList.toggle('dis', !v); }
        setDirty(true);
      },
    })
    + '</div>';
}
function renderAux(box) {
  const dm = (S.models || []).find((x) => x.id === S.cfg.default_model);
  const primary = `<div class="auxrow" data-f="primary"><div><b>主要模型<i>新對話預設</i></b><small>新對話與每次開啟 app 時使用的模型。已存在的對話仍用它自己的模型。</small><div class="now">${esc(dm ? `目前：${dm.label}` : '目前：未設定（清單第一個可用）')}</div></div>`
    + mpPairHtml('primary', S.cfg.default_model, { blank: '未設定', set: (v) => { S.cfg.default_model = v; setDirty(true); } }) + '</div>';
  const gen = ['image', 'video'];
  const roles = AUX.filter(([k]) => k !== 'fallback' && !gen.includes(k));
  const fb = AUX.find(([k]) => k === 'fallback');
  box.innerHTML = `<div class="card">${primary}${roles.map(([k, n, tag, d]) => auxRowHtml(k, n, tag, d)).join('')}</div>
  <div class="addbar" data-f="auxFollow"><span class="btn" id="auxFollow">全部跟隨主模型</span></div>
  <div class="cmp-h">生圖・生影片</div>
  <div class="card">${AUX.filter(([k]) => gen.includes(k)).map((a) => auxRowHtml(...a)).join('')}<div class="auxnote">不跟隨主模型。主模型派子代理時 model 填 image／video 就用這裡選的；image_generate／video_generate 工具開著的話也用同一個。</div></div>
  <div class="cmp-h">備用模型</div>
  <div class="card">${auxRowHtml(...fb)}<div class="auxnote">這一項不受上面的「全部」影響；預設不設，出錯就停下來告訴你。</div></div>`;
  const mpl = (S.plugins || []).find((x) => x.name === 'media');
  gen.forEach((k) => renderGenParams(k, String(((mpl && mpl.settings) || {})[`${k}_model`] || '')));
  box.querySelectorAll('[data-vroute]').forEach((b) => (b.onclick = () => {
    if (b.closest('.dis')) return;
    S.cfg.vision_route = b.dataset.vroute;
    box.querySelectorAll('[data-vroute]').forEach((x) => x.classList.toggle('on', x === b));
    setDirty(true);
  }));
  box.querySelectorAll('[data-subn]').forEach((inp) => {
    inp.onchange = () => {
      const pl = (S.plugins || []).find((x) => x.name === 'subagent'); if (!pl) return;
      const k = inp.dataset.subn, lo = k === 'max_parallel' ? 1 : 0, hi = k === 'max_parallel' ? 64 : 1000;
      const v = Math.max(lo, Math.min(hi, Math.round(Number(inp.value) || lo)));
      inp.value = v;
      pl.settings = { ...(pl.settings || {}), [k]: v };
      savePluginSetting('subagent', k, v);
    };
  });
  const eb = box.querySelector('[data-subeff]');
  if (eb) eb.onclick = () => openSpick(eb, SUB_EFFORT(), subEffortNow().v, (v) => {
    const pl = (S.plugins || []).find((x) => x.name === 'subagent'); if (!pl) return;
    pl.settings = { ...(pl.settings || {}), effort: v };
    eb.querySelector('b').textContent = subEffortNow().label;
    savePluginSetting('subagent', 'effort', v);
  });
}

// ---- 一般
function renderGeneral(box) {
  box.innerHTML = `<div class="card">
    <div class="frow" data-f="gBusy"><div><b>執行中按 Enter</b><small>模型還在跑時送出新訊息的預設動作。插話還在等的時候，再按一次 Enter 就立刻插；Ctrl+Enter 一律排隊</small></div>
      <div class="seg">${BUSY_KEYS.map((v) => `<b class="${busyMode() === v ? 'on' : ''}" data-busy="${v}" title="${BUSY_HINT[v]}">${BUSY_LABEL[v]}</b>`).join('')}</div></div>
    <div class="frow" data-f="gWorkdir"><div><b>預設工作目錄</b><small>新對話的工作目錄。每個對話可以在輸入框下方的資料夾或右側「檔案」另外換。</small></div><input data-g="workdir" value="${esc(S.cfg.workdir)}" class="mono"></div>
    <div class="frow" data-f="gRetry"><div><b>API 失敗自動重試</b><small>連線中斷、逾時、5xx、限流時等一下重送同一步（3、6、12…秒，最多 60 秒），用完才換備用模型或報錯。0＝不重試。</small></div><div class="fctl"><input data-g="api_retries" type="number" min="0" max="10" step="1" value="${esc(String(S.cfg.api_retries ?? 3))}" class="num"><span class="unit">次</span></div></div>
    <div class="frow" data-f="gFirstTimeout"><div><b>等待回應</b><small>送出後等模型第一筆資料最多幾秒，上下文每 1000 token 再多等 1 秒（200k 上下文＝再加 200 秒）。逾時照上面的次數重試。會先想很久又不傳思考過程的模型要調大；GPT、Claude 已經開始想的不受這個限制，最多等 15 分鐘，到了就停下來，不自動重送。0＝不限。</small></div><div class="fctl"><input data-g="first_timeout" type="number" min="0" max="3600" step="10" value="${esc(String(S.cfg.first_timeout ?? 60))}" class="num"><span class="unit">秒</span></div></div>
    <div class="frow" data-f="gRetryExtra"><div><b>重試時每次多等</b><small>等待回應逾時重試時，每重試一次多等幾秒（第 1 次多等 1 倍、第 2 次 2 倍…）。填充很慢的模型（本機、上下文很長）每次等一樣久只會一直逾時。0＝每次一樣。</small></div><div class="fctl"><input data-g="retry_extra" type="number" min="0" max="3600" step="10" value="${esc(String(S.cfg.retry_extra ?? 60))}" class="num"><span class="unit">秒</span></div></div>
    <div class="frow" data-f="gIdleTimeout"><div><b>回應中斷</b><small>模型開始回應後，連續幾秒完全沒有資料（思考、工具參數都算資料）就當卡住，照上面的次數重試。0＝不限。</small></div><div class="fctl"><input data-g="idle_timeout" type="number" min="0" max="3600" step="10" value="${esc(String(S.cfg.idle_timeout ?? 120))}" class="num"><span class="unit">秒</span></div></div>
    <div class="frow" data-f="gCmdTimeout"><div><b>指令逾時</b><small>模型跑指令時前景最多等幾秒，超過就轉背景繼續跑（子代理則停止）。不設上限。</small></div><div class="fctl"><input data-g="cmd_timeout" type="number" min="10" step="10" value="${esc(String(S.cfg.cmd_timeout ?? 180))}" class="num"><span class="unit">秒</span></div></div>
    <div class="frow" data-f="gTerm"><div><b>終端機</b><small>右側「終端」新開分頁用的 shell。</small></div><div class="fctl"><select data-g="terminal_shell">${[['auto', '自動（有 Git Bash 用 Git Bash）'], ...Object.entries(S.ptyShells || { bash: 'Git Bash', powershell: 'PowerShell', cmd: '命令提示字元' })].map(([v, n]) => `<option value="${v}"${(S.cfg.terminal_shell || 'auto') === v ? ' selected' : ''}>${esc(n)}</option>`).join('')}</select></div></div>
  </div>
  <div class="card">
    <div class="frow" data-f="gPreview"><div><b>可預覽資料夾</b><small>對話裡的圖片與檔案，只有這些資料夾底下的能直接顯示。一行一個。</small></div><textarea data-g="allowed_dirs" rows="3" class="mono">${esc(S.cfg.allowed_dirs.join(NL))}</textarea></div>
    <div class="frow" data-f="gCost"><div><b>花費與預算</b><small>依模型單價算金額，可設每日、每月上限。打開後模型商的模型表多一欄「單價」，右側「額度」多一張預算卡。用免費模型或訂閱就不用開。</small></div><div class="fctl"><span class="sw${S.cfg.cost_on ? ' on' : ''}" id="costOn"></span></div></div>
  </div>
  <div class="card">
    <div class="card-hd" data-f="gRetention"><b>暫存與紀錄</b><small>工具長輸出的全文、背景指令紀錄、通知放 7 天就自動刪；用量紀錄（模型、token 數、時間）放 30 天就刪。開程式時整理一次，之後每 6 小時一次。對話本身不受影響，刪對話時它的資料會一起刪。</small></div>
    <div class="frow" data-f="gImageCap"><div><b>看過的圖上限</b><small>每個對話裡，模型看過的圖和截圖最多留這麼多，超過就從最舊的開始刪。還在上下文裡的、你貼的、生成的圖都不會刪。0＝不限。</small></div><div class="fctl"><input data-g="image_cap_gb" type="number" min="0" max="1000" step="0.5" value="${esc(String(S.cfg.image_cap_gb ?? 2))}" class="num"><span class="unit">GB</span></div></div>
    <div class="frow"><div><b>現在留著的</b><small id="retInfo">讀取中…</small></div><div class="fctl"><span class="btn danger" id="retPurge">一鍵清除</span></div></div>
  </div>
  <div class="card">
    <div class="card-hd" data-f="gFiles"><b>設定檔與資料夾</b><small>想直接改檔案或看資料庫時從這裡打開。</small></div>
    <div class="frow"><div><b>設定檔</b><small>模型商、模型、工作目錄（config.toml）</small></div><div class="fctl"><span class="btn" data-open="config.toml">開啟</span></div></div>
    <div class="frow"><div><b>金鑰檔</b><small>所有 API 金鑰（keys.toml）。不要分享這個檔。</small></div><div class="fctl"><span class="btn" data-open="keys.toml">開啟</span></div></div>
    <div class="frow"><div><b>資料夾</b><small>data：對話資料庫、上傳的圖片、紀錄、快照。plugins：插件。</small></div><div class="fctl"><span class="btn" data-open="data">data</span><span class="btn" data-open="plugins">plugins</span></div></div>
    <div class="frow"><div><b>開發者工具</b><small>介面出問題時看 Console</small></div><div class="fctl"><span class="btn" id="devtools">開啟</span></div></div>
  </div>`;
  box.querySelectorAll('[data-open]').forEach((b) => (b.onclick = async () => { if (D) D.openPath((await D.root()) + '\\' + b.dataset.open); }));
  $('#devtools', box).onclick = () => D && D.win('devtools');
  const mb = (n) => `${(Number(n || 0) / 1048576).toFixed(1)} MB`;
  const showRet = async () => {
    const el = $('#retInfo', box); if (!el) return;
    try {
      const r = await api('GET', '/api/retention');
      const old = r.usage_oldest ? `，最早 ${new Date(r.usage_oldest * 1000).toLocaleDateString()}` : '';
      el.textContent = `暫存檔 ${r.files} 個（${mb(r.bytes)}）、用量紀錄 ${r.usage_rows} 筆${old}、通知 ${NLOG.items.length} 則。資料庫 ${mb(r.db_bytes)}`
        + (r.image_bytes === undefined ? '' : `。看過的圖 ${mb(r.image_bytes)}（最多的對話 ${mb(r.image_top)}）`);
    } catch (e) { el.textContent = '讀取失敗：' + e.message; }
  };
  showRet();
  $('#retPurge', box).onclick = async () => {
    if (!await confirmBox('一鍵清除暫存與紀錄', '會馬上刪掉：工具長輸出的全文、背景指令紀錄（還在跑的除外）、全部用量紀錄（用量統計會歸零）、全部通知，並重整資料庫，把已刪對話留在檔案裡的舊內容一起清掉。\n\n對話本身不會刪。', { ok: '下一步', danger: true })) return;
    if (!await confirmBox('再確認一次', '刪掉的資料無法復原，用量統計會從零開始算。確定要清除？', { ok: '清除', danger: true })) return;
    const b = $('#retPurge', box); b.classList.add('disabled'); b.textContent = '清除中…';
    try {
      const r = await api('POST', '/api/retention/purge');
      const nn = NLOG.items.length; nlogClearAll();
      notify('ok', '已清除', `暫存 ${r.files} 個（${mb(r.bytes)}）、用量紀錄 ${r.usage_rows} 筆、通知 ${nn} 則；資料庫 ${mb(r.db_before)} → ${mb(r.db_after)}`
        + (r.vacuum_error ? `。資料庫重整沒做成（${r.vacuum_error}），舊內容會在下次清除時再處理` : ''));
    } catch (e) { notify('error', '清除失敗', e.message); }
    b.classList.remove('disabled'); b.textContent = '一鍵清除';
    showRet();
  };
}

// ---- 連線
// 桌面版可以改連到別台電腦；瀏覽器版就是用開啟它的那個位址，這裡只顯示目前連到哪、順便登出。
function renderRemoteSec(box) {
  const rb = remoteBase();
  const here = rb || BASE || location.origin;
  const rows = [
    ['目前連線', `<span class="mono">${esc(here)}</span>${rb ? ' <span class="tag t-ok">遠端</span>' : ' <span class="tag t-off">本機</span>'}`],
  ];
  box.innerHTML = `<div class="card">
    <div class="frow"><div><b>連線到…</b><small>別台電腦上的 WOOF。填位址後會重新載入畫面，再用那台的密碼登入。</small></div>
      <div class="fctl"><span class="btn primary" id="rmConnect">連線到…</span>${rb ? '<span class="btn" id="rmLocal">改回本機</span>' : ''}</div></div>
    <div class="frow"><div><b>目前連到</b><small>${D ? '桌面版預設連自己啟動的後端。' : '瀏覽器版：直接開那台電腦的網址即可，例如 http://192.168.1.10:8000。'}</small></div>
      <div class="fctl">${rows.map(([k, v]) => `<span class="tag t-off">${k}</span> ${v}`).join(' ')}</div></div>
    <div class="frow"><div><b>這台裝置的登入</b><small>登入憑證存在這個瀏覽器的本機儲存，換裝置要重新登入。</small></div>
      <div class="fctl"><span class="btn" id="rmLogout">登出</span></div></div>
  </div>
  <div class="card">
    <div class="frow"><div><b>讓別台電腦連進來</b><small>後端預設只聽本機。要開放區網或外網，在後端電腦的 config.toml 設定 [server] bind、密碼與 HTTPS，再啟動 <span class="mono">python -m woof</span>。做法見 README 的「讓別台電腦連進來」。</small></div></div>
  </div>`;
  $('#rmConnect').onclick = connectRemote;
  const back = $('#rmLocal');
  if (back) back.onclick = async () => {
    if (!await confirmBox('改回本機後端', '會回到這台電腦自己啟動的後端，並重新載入畫面。')) return;
    localStorage.removeItem(REMOTE_KEY);
    loginSet('');
    location.reload();
  };
  $('#rmLogout').onclick = () => { loginSet(''); location.reload(); };
}

// ---- 外觀
// 外觀的各區域：key 對應 theme.js 的 AREAS
const THEME_AREAS = [
  ['main', '主畫面', '對話區與設定頁的背景'],
  ['side', '左側欄', '對話清單、新對話與設定入口'],
  ['setnav', '設定選單', '設定頁左邊的分類清單'],
  ['right', '右側面板', '檔案、終端機、工作等面板'],
  ['card', '卡片與輸入框', '設定卡片、輸入框、按鈕、選單'],
  ['bubble', '你的訊息', '對話裡你送出的那則的底色'],
  ['code', '程式碼', '程式碼區塊與工具輸出'],
];
function renderAppearance(box) {
  const t = WoofTheme.read();
  const slider = (key, label, min, max, unit, cls, hint) => `<div class="frow"><div><b>${label}</b><small>${hint}</small></div>`
    + `<div class="slide"><input type="range" class="${cls}" data-t="${key}" min="${min}" max="${max}" value="${t[key]}"><span class="sv" data-tv="${key}">${t[key]}${unit}</span></div></div>`;
  const areaRow = ([k, name, hint]) => {
    const c = WoofTheme.area(t, k), own = !!t.areas[k];
    return `<div class="frow" data-arow="${k}"><div><div class="ar-h"><i class="ar-sw" data-asw="${k}"></i><b>${name}</b><span class="ar-tag${own ? ' own' : ''}" data-atag="${k}">${own ? '自訂' : '跟著整體'}</span></div><small>${hint}</small></div>
      <div class="ar-ctl">
        <div class="slide"><em>色相</em><input type="range" class="hue" data-ta="${k}" data-tk="h" min="0" max="360" value="${c.h}"><span class="sv" data-atv="${k}-h">${c.h}°</span></div>
        <div class="slide"><em>濃度</em><input type="range" class="tint" data-ta="${k}" data-tk="s" min="0" max="100" value="${c.s}" style="--h:${c.h}"><span class="sv" data-atv="${k}-s">${c.s}</span></div>
        <div class="ar-foot"${own ? '' : ' hidden'} data-afoot="${k}"><span class="btn" data-tafollow="${k}">改回跟著整體</span></div>
      </div></div>`;
  };
  box.innerHTML = `<div class="card">
    <div class="frow" data-f="aLang"><div><b>介面語言</b><small>介面的按鈕、選單、設定與提示，以及模型回覆用的語言；已經寫好的對話內容不翻</small></div><div class="seg">${[['zh', '繁體中文'], ['en', 'English']].map(([v, n]) => `<b class="${uiLang() === v ? 'on' : ''}" data-lang="${v}">${n}</b>`).join('')}</div></div>
    <div class="frow" data-f="aMode"><div><b>色彩模式</b><small>淺色、深色或跟著 Windows</small></div>
      <div class="seg">${[['light', '淺色'], ['dark', '深色'], ['system', '跟隨系統']].map(([v, n]) => `<b class="${t.mode === v ? 'on' : ''}" data-mode="${v}">${n}</b>`).join('')}</div></div>
    <div class="frow" data-f="aPreset"><div><b>配色</b><small>一鍵套用整組顏色（各區域會改回跟著整體），之後可以再用下面拉桿微調</small></div>
      <div class="presets">${Object.entries(WoofTheme.presets).map(([n, p]) => `<span data-preset="${esc(n)}" style="--ph:${p.hue};--pt:${p.tint};--pa:${p.accent};--ps:${p.accentSat ?? 100}"><i></i>${esc(n)}</span>`).join('')}</div></div>
    </div>
    <div class="cmp-h" data-f="aBase">整體底色</div>
    <div class="card">
    ${slider('hue', '整體色相', 0, 360, '°', 'hue', '沒有單獨調整的區域都跟著它')}
    ${slider('tint', '整體濃度', 0, 100, '', 'tint', '0 是純白，越大顏色越明顯')}
    </div>
    <div class="cmp-h" data-f="aArea">各區域</div>
    <div class="card">${THEME_AREAS.map(areaRow).join('')}</div>
    <div class="cmp-h" data-f="aAccent">強調色</div>
    <div class="card">
    ${slider('accentSat', '強調色濃度', 0, 100, '', '', '0 是黑白（跟標誌一致），越大越接近彩色')}
    ${slider('accent', '強調色', 0, 360, '°', 'hue', '按鈕、選取、連結的顏色；濃度 0 時不作用')}
    </div>
    <div class="card" data-f="aSize">
    ${slider('scale', '介面縮放', 80, 130, '%', '', '整個視窗的大小')}
    ${slider('chatSize', '對話字級', 12, 18, 'px', '', '只影響訊息與輸入框')}
    <div class="frow"><div><b>預覽</b><small>即時反映目前設定</small></div><div class="tprev"><div class="tp-side"><i class="on"></i><i></i><i></i></div><div class="tp-main"><div class="tp-user">幫我看這段程式</div><div class="tp-bot">好，問題在第 12 行。</div><div class="tp-code"></div><div class="tp-box"><span></span><b></b></div></div><div class="tp-right"></div></div></div>
    <div class="frow"><div></div><div><span class="btn" id="themeReset">恢復預設</span></div></div></div>`;
  $('input[data-t="tint"]', box).style.setProperty('--h', t.hue);
  refreshAreas(box, t);
}
// 拉桿拖動時不重畫整頁（會中斷拖動），只更新色塊、數值、標籤
function refreshAreas(box, t) {
  t = t || WoofTheme.read();
  const dark = WoofTheme.isDark(t.mode);
  for (const [k] of THEME_AREAS) {
    const c = WoofTheme.area(t, k), own = !!t.areas[k];
    const sw = $(`[data-asw="${k}"]`, box); if (!sw) continue;
    sw.style.background = WoofTheme.areaColor(t, k, dark);
    const tag = $(`[data-atag="${k}"]`, box); tag.textContent = own ? '自訂' : '跟著整體'; tag.classList.toggle('own', own);
    $(`[data-afoot="${k}"]`, box).hidden = !own;
    const h = $(`input[data-ta="${k}"][data-tk="h"]`, box), s = $(`input[data-ta="${k}"][data-tk="s"]`, box);
    if (document.activeElement !== h) h.value = c.h;
    if (document.activeElement !== s) s.value = c.s;
    s.style.setProperty('--h', c.h);
    $(`[data-atv="${k}-h"]`, box).textContent = c.h + '°';
    $(`[data-atv="${k}-s"]`, box).textContent = c.s;
  }
}
function onAreaInput(el) {
  const t = WoofTheme.setArea(el.dataset.ta, { [el.dataset.tk]: Number(el.value) });
  refreshAreas(el.closest('.card').parentElement, t);
}

function onThemeInput(el) {
  const key = el.dataset.t;
  const t = WoofTheme.set({ [key]: Number(el.value) });
  const unit = { hue: '°', accent: '°', scale: '%', chatSize: 'px' }[key] || '';
  const sv = $(`[data-tv="${key}"]`); if (sv) sv.textContent = el.value + unit;
  const tint = $('input[data-t="tint"]'); if (tint) tint.style.setProperty('--h', t.hue);
  if (key === 'hue' || key === 'tint') refreshAreas(el.closest('.card').parentElement, t);
}

// ---- 模型商
const discOf = (v) => ((S.cfg && S.cfg.discovery) || {})[v.id];
// 固定模型商：不能刪模型商，只能刪 API key
const FIXED_VENDORS = new Set(['anthropic', 'xai', 'openrouter', 'deepseek', 'openai', 'nvidia', 'ollama', 'claude-cli']);
function discAgo(ts) {
  if (!ts) return '未檢索';
  const s = Date.now() / 1000 - ts;
  if (s < 60) return '剛剛';
  if (s < 3600) return Math.round(s / 60) + ' 分鐘前';
  if (s < 86400) return Math.round(s / 3600) + ' 小時前';
  return Math.round(s / 86400) + ' 天前';
}
// 沒有金鑰的商不顯示檢索標籤（不紅字）；有金鑰才顯示檢索結果
function discTag(v) {
  const d = discOf(v); if (!d || !d.has_key) return '';
  if (d.error) return `<span class="tag t-ex" title="${esc(d.error)}">檢索失敗</span>`;
  if (!d.at) return '<span class="tag t-off">未檢索</span>';
  return `<span class="tag t-off">已檢索 ${d.count} 個 · ${discAgo(d.at)}</span>`;
}
// 重新檢索：只更新清單，然後打開勾選視窗，勾了才加進設定
async function refreshDisc(v) {
  await flushSave();
  const n = notify('info', `${v.label || v.id}：檢索中…`, '', 0);
  let r;
  try { r = await api('POST', `/api/vendors/${encodeURIComponent(v.id)}/refresh`); }
  catch (e) { n.remove(); notify('error', `${v.label || v.id} 檢索失敗`, e.message); return; }
  n.remove();
  // 卡片上的檢索標籤跟著這次結果更新（之前要重開設定頁才會變）
  try { S.cfg.discovery = await api('GET', '/api/vendors/discovery'); renderSettings(); } catch {}
  if (!r.ok) { notify(r.skipped ? 'warn' : 'error', `${v.label || v.id} ${r.skipped ? '沒有檢索' : '檢索失敗'}`, r.error || ''); return; }
  await openDiscovered(v);
}
async function openDiscovered(v) {
  const d = await api('GET', `/api/vendors/${encodeURIComponent(v.id)}/discovered`);
  if (!d.items.length) { notify('warn', '檢索到 0 個模型', d.error || ''); return; }
  await modal({
    title: `從 ${v.label || v.id} 挑模型`, wide: true,
    desc: `共 ${d.items.length} 個。勾選的才會加進設定；已加入的不會重複加。生圖、影片模型加進來也不會出現在聊天的模型選單，在「設定 → 模型用途 → 生圖・生影片」選。`,
    body: pickerHtml(d.items.map((x) => ({ id: x.model, name: x.label || x.model, context: x.context_window, vision: x.vision, free: x.free, reasoning: x.reasoning })),
      new Set(d.items.filter((x) => x.added).map((x) => x.model))),
    ok: '加入勾選',
    onOpen: (m) => bindPicker(m),
    onOk: async (m) => {
      const picked = $$('.picker input:checked', m).map((c) => c.value);
      if (!picked.length) { notify('warn', '還沒有勾選模型'); return false; }
      const r = await api('POST', `/api/vendors/${encodeURIComponent(v.id)}/pick`, { models: picked });
      notify('ok', `已加入 ${r.added} 個模型`, r.skipped ? `${r.skipped} 個本來就在` : '');
      await loadCfg();
      renderSettings();
      refreshState();
    },
  });
}
function vendorStatus(v) {
  if (v.auth === 'chatgpt_plan') return S.chatgptStatus ? (S.chatgptStatus.logged_in ? '<span class="tag t-ok">已登入</span>' : '<span class="tag t-rl">未登入</span>') : '';
  if (v.provider === 'claude_cli') return '<span class="tag t-off">本機 CLI</span>';
  if (!v.key_pool) return '<span class="tag t-off">不用 key</span>';
  const n = S.cfg.keys.filter((k) => k.pool === v.key_pool).length;
  if (!n && /^https?:\/\/(127\.0\.0\.1|localhost|\[::1\])[:/]/i.test(v.base_url || '')) return '<span class="tag t-off">本機，不用 key</span>';
  // 沒 key 只顯示「未設定」中性標籤，不用紅字
  return n ? `<span class="tag t-ok">${n} 把 key</span>` : '<span class="tag t-off">未設定 key</span>';
}
function hostOf(u) { try { return new URL(u).host; } catch { return u || ''; } }
const VENDOR_TEMPLATES = {
  OpenRouter: { label: 'OpenRouter', provider: 'openai_compat', base_url: 'https://openrouter.ai/api/v1', key_pool: 'openrouter', effort_style: 'openrouter' },
  DeepSeek: { label: 'DeepSeek', provider: 'openai_compat', base_url: 'https://api.deepseek.com', key_pool: 'deepseek', effort_style: 'deepseek' },
  OpenAI: { label: 'OpenAI', provider: 'openai_compat', base_url: 'https://api.openai.com/v1', key_pool: 'openai', effort_style: 'openai' },
  'NVIDIA NIM': { label: 'NVIDIA NIM', provider: 'openai_compat', base_url: 'https://integrate.api.nvidia.com/v1', key_pool: 'nvidia' },
  'LM Studio（本機）': { label: 'LM Studio（本機）', provider: 'openai_compat', base_url: 'http://127.0.0.1:1234/v1' },
  'Actual': { label: 'Actual', provider: 'openai_compat', base_url: 'https://api.actual.inc/v1', key_pool: 'actual' },
  'AI Gateway（Vercel）': { label: 'AI Gateway（Vercel）', provider: 'openai_compat', base_url: 'https://ai-gateway.vercel.sh/v1', key_pool: 'ai-gateway' },
  'Alibaba（Qwen，DashScope 國際）': { label: 'Alibaba（Qwen，DashScope 國際）', provider: 'openai_compat', base_url: 'https://dashscope-intl.aliyuncs.com/compatible-mode/v1', key_pool: 'alibaba' },
  'Alibaba Coding Plan': { label: 'Alibaba Coding Plan', provider: 'openai_compat', base_url: 'https://coding-intl.dashscope.aliyuncs.com/v1', key_pool: 'alibaba-coding-plan' },
  'Arcee AI': { label: 'Arcee AI', provider: 'openai_compat', base_url: 'https://api.arcee.ai/api/v1', key_pool: 'arcee' },
  'CommandCode': { label: 'CommandCode', provider: 'openai_compat', base_url: 'https://api.commandcode.ai/provider/v1', key_pool: 'commandcode' },
  'OpenCode Zen': { label: 'OpenCode Zen', provider: 'openai_compat', base_url: 'https://opencode.ai/zen/v1', key_pool: 'opencode-zen' },
  'OpenCode Go': { label: 'OpenCode Go', provider: 'openai_compat', base_url: 'https://opencode.ai/zen/go/v1', key_pool: 'opencode-zen' },
  'DeepInfra': { label: 'DeepInfra', provider: 'openai_compat', base_url: 'https://api.deepinfra.com/v1/openai', key_pool: 'deepinfra' },
  'Fireworks AI': { label: 'Fireworks AI', provider: 'openai_compat', base_url: 'https://api.fireworks.ai/inference/v1', key_pool: 'fireworks' },
  'GMI Cloud': { label: 'GMI Cloud', provider: 'openai_compat', base_url: 'https://api.gmi-serving.com/v1', key_pool: 'gmi' },
  'Hugging Face': { label: 'Hugging Face', provider: 'openai_compat', base_url: 'https://router.huggingface.co/v1', key_pool: 'huggingface' },
  'Kilo Code': { label: 'Kilo Code', provider: 'openai_compat', base_url: 'https://api.kilo.ai/api/gateway', key_pool: 'kilocode' },
  'Kimi / Moonshot（國際）': { label: 'Kimi / Moonshot（國際）', provider: 'openai_compat', base_url: 'https://api.moonshot.ai/v1', key_pool: 'kimi-coding' },
  'MiniMax': { label: 'MiniMax', provider: 'openai_compat', base_url: 'https://api.minimax.io/v1', key_pool: 'minimax' },
  'Nebius Token Factory': { label: 'Nebius Token Factory', provider: 'openai_compat', base_url: 'https://api.tokenfactory.nebius.com/v1', key_pool: 'nebius-token-factory' },
  'NovitaAI': { label: 'NovitaAI', provider: 'openai_compat', base_url: 'https://api.novita.ai/openai/v1', key_pool: 'novita' },
  'Ollama Cloud': { label: 'Ollama Cloud', provider: 'openai_compat', base_url: 'https://ollama.com/v1', key_pool: 'ollama-cloud' },
  'Router': { label: 'Router', provider: 'openai_compat', base_url: 'https://api.router.com/v1', key_pool: 'router' },
  'StepFun': { label: 'StepFun', provider: 'openai_compat', base_url: 'https://api.stepfun.ai/step_plan/v1', key_pool: 'stepfun' },
  'Upstage': { label: 'Upstage', provider: 'openai_compat', base_url: 'https://api.upstage.ai/v1', key_pool: 'upstage' },
  'Xiaomi MiMo': { label: 'Xiaomi MiMo', provider: 'openai_compat', base_url: 'https://api.xiaomimimo.com/v1', key_pool: 'xiaomi' },
  'Z.AI / GLM': { label: 'Z.AI / GLM', provider: 'openai_compat', base_url: 'https://api.z.ai/api/paas/v4', key_pool: 'zai' },
  'Ollama 本機': { label: 'Ollama 本機', provider: 'openai_compat', base_url: 'http://127.0.0.1:11434/v1' },
  'GGUFRun': { label: 'GGUFRun', provider: 'openai_compat', base_url: 'http://127.0.0.1:18435/v1' },
  'Agnes AI': { label: 'Agnes AI', provider: 'openai_compat', base_url: 'https://apihub.agnes-ai.com/v1', key_pool: 'agnes' },
  'ChatGPT 方案': { label: 'ChatGPT 方案', provider: 'openai_compat', base_url: 'https://api.openai.com/v1', auth: 'chatgpt_plan', api_style: 'responses', effort_style: 'openai' },
};
// 範本和已加入的模型商用什麼來比對「已加入」：ChatGPT 方案登入用固定代號，其餘看網址主機
function vendorKey(v) { return v.auth === 'chatgpt_plan' ? 'chatgpt' : vendorHost(v.base_url); }
function dropModelRefs(ids) {
  if (!ids.size) return;
  if (ids.has(S.cfg.default_model)) S.cfg.default_model = '';
  for (const [task, model] of Object.entries(S.cfg.aux || {})) if (ids.has(model)) delete S.cfg.aux[task];
}
function renderVendors(box) {
  const pools = [...new Set(S.cfg.keys.map((k) => k.pool).concat(S.cfg.vendors.map((v) => v.key_pool).filter(Boolean)))];
  const backends = [...new Set((S.cfgBackends || []).concat(S.cfg.vendors.map((v) => v.provider).filter(Boolean)))];
  const opt = (list, v, labels = {}) => list.map((x) => `<option value="${esc(x)}"${x === v ? ' selected' : ''}>${esc(labels[x] || x)}</option>`).join('');
  const rows = S.cfg.vendors.map((v, vi) => {
    const models = S.cfg.models.map((m, mi) => [m, mi]).filter(([m]) => (m.vendor || '') === v.id);
    const open = S.openVendors.has(v.id);
    const sub = [BACKEND_LABEL[v.provider] || v.provider, v.auth === 'chatgpt_plan' ? 'ChatGPT 方案登入' : hostOf(v.base_url)].filter(Boolean).join(' · ');
    const isOA = v.provider === 'openai_compat';
    const mrows = models.map(([m, mi]) => {
      const effs = m.efforts || [];
      const st = S.models.find((x) => x.id === m.id) || {};
      const autoEff = st.efforts || [];
      // 看圖：沒寫＝自動（先直接送，被拒才記住）；寫 true／false＝手動，蓋過自動偵測
      const visMode = m.vision === true ? 'on' : m.vision === false ? 'off' : 'auto';
      const visLearn = !!(st.learned && st.learned.no_vision);
      const lrn = st.learned || {};
      const echo = ['all', 'turn', 'off'].includes(m.echo_reasoning) ? m.echo_reasoning : m.echo_reasoning === true ? 'all' : m.echo_reasoning === false ? 'off' : '';
      return `<div class="mtr" data-mi="${mi}">
        <input data-mf="label" value="${esc(m.label || '')}" placeholder="顯示名稱">
        <input data-mf="model" value="${esc(m.model || '')}" placeholder="API 模型名稱" class="mono">
        <input data-mf="context_window" value="${esc(m.context_window || '')}" placeholder="${lrn.srv_ctx ? lrn.srv_ctx : '200000'}" class="mono" title="${lrn.srv_ctx ? `本機伺服器目前開的上下文：${Number(lrn.srv_ctx).toLocaleString()} token。這裡填得比它大時，算用量和壓縮都照伺服器的` : '上下文大小（token）'}">
        <input data-mf="max_tokens" value="${esc(m.max_tokens || '')}" placeholder="${lrn.max_out === -1 ? '不限' : lrn.max_out ? lrn.max_out : '32000'}" class="mono" title="這個模型單次回覆最多輸出幾個 token（思考也算在內）。留空＝照服務商 API 回報的上限（${lrn.max_out === -1 ? '目前：伺服器沒有上限，不送' : lrn.max_out ? '目前：' + Number(lrn.max_out).toLocaleString() : '目前沒有回報'}）；沒有回報就用模型商插件設定的預設值（32000）。填超過模型上限會被拒收">
        ${S.cfg.cost_on ? `<input data-mf="price" value="${esc((m.price || []).join(' / '))}" placeholder="—" class="mono" title="美元／每百萬 token：輸入 / 輸出 / 快取讀取，例如 3 / 15 / 0.3。快取沒填就照輸入價；留空＝不算錢">` : ''}
        <input data-mf="efforts" value="${esc(effs.join(', '))}" placeholder="${autoEff.length ? '自動 ' + autoEff.map((e) => EFFORT_LABEL[e] || e).join('/') : '沒有思考'}" title="${autoEff.length ? '留空＝自動偵測，目前偵測到：' + esc(autoEff.join(', ')) + '。要固定就填，例如 low, medium, high' : '沒偵測到思考強度；這個模型支援的話照 API 填，例如 low, medium, high'}" class="mono">
        <select data-mf="default_effort" title="新對話用這個模型時的思考強度。自動＝有「高」就用高，沒有就用最高一檔；沒有思考的模型不送"><option value="">自動</option>${opt(effs.length ? effs : autoEff, m.default_effort, EFFORT_LABEL)}</select>
        <select data-mecho title="之前的思考要不要回傳給模型，只改這個模型。照模型商＝用上面模型商的「思考回傳」。每回合：前面的內容跟伺服器快取一致，新回合不用重新預填，但思考一直佔上下文。這一回合：只回傳你這則訊息之後的工具呼叫裡的思考。不回傳：一律不送">${[['', '照模型商'], ['all', '每回合'], ['turn', '這一回合'], ['off', '不回傳']].map(([v, t]) => `<option value="${v}"${v === echo ? ' selected' : ''}>${t}</option>`).join('')}</select>
        <select data-mvis class="${visMode === 'auto' && visLearn ? 'vis-learned' : ''}" title="${visMode === 'auto' ? (visLearn ? '自動：之前被服務商拒收過圖片' + (st.learned.no_vision_why ? `（${st.learned.no_vision_why}）` : '') + '，現在改走看圖模型。判斷錯了就改成「能看」' : '自動：先直接把圖送給模型，被拒才記住、改走看圖模型') : visMode === 'on' ? '手動：一律直接送圖給這個模型，自動偵測不會蓋掉' : '手動：圖片一律先交給看圖模型轉成文字'}">${[['auto', visLearn ? '自動·不能' : '自動'], ['on', '能看'], ['off', '不能看']].map(([v, t]) => `<option value="${v}"${v === visMode ? ' selected' : ''}>${t}</option>`).join('')}</select>
        <span class="ib" data-mdel title="刪除模型">${ico('trash')}</span></div>`;
    }).join('');
    return `<div class="vrow${open ? ' open' : ''}" data-vi="${vi}">
      <div class="vhead">${avatar(v.label || v.id)}<div class="vname"><b>${esc(v.label || v.id)}</b><small>${esc(sub)}</small></div>
        ${vendorStatus(v)}${discTag(v)}<span class="vcount">${models.length} 個模型</span>${ico('right', 'chev')}</div>
      <div class="vbody">
        <div class="fgrid">
          <label>名稱</label><input data-vf="label" value="${esc(v.label || '')}">
          <label>代號</label><input data-vf="id" value="${esc(v.id)}" class="mono"${v._new ? '' : ' readonly title="已建立的代號不能改，模型靠它對應"'}>
          <label>連線方式</label><select data-vf="provider">${opt(backends, v.provider, BACKEND_LABEL)}</select>
          ${isOA ? `<label>API 位址</label><input data-vf="base_url" value="${esc(v.base_url || '')}" placeholder="https://…/v1" class="mono">` : ''}
          ${isOA ? `<label>驗證</label><select data-vf="auth"><option value="">API key</option><option value="chatgpt_plan"${v.auth === 'chatgpt_plan' ? ' selected' : ''}>ChatGPT 方案登入</option></select>` : ''}
          ${v.provider !== 'claude_cli' && v.auth !== 'chatgpt_plan' ? `<label>金鑰池</label><select data-vf="key_pool"><option value="">（不用 key）</option>${opt(pools, v.key_pool)}<option value="__new">＋ 新的金鑰池…</option></select>` : ''}
          ${isOA ? `<label>思考參數</label><select data-vf="effort_style">${opt(['', 'openai', 'openrouter', 'deepseek', 'nim', 'none'], v.effort_style || '', { '': '自動（依位址判斷）', openai: 'OpenAI reasoning_effort', openrouter: 'OpenRouter reasoning', deepseek: 'DeepSeek thinking', nim: 'NVIDIA enable_thinking', none: '不送' })}</select>
            <label>思考回傳</label><select data-vf="echo_reasoning" title="模型上一步的思考要不要跟著送回去">${opt(['', 'all', 'turn', 'off'], v.echo_reasoning === true ? 'all' : v.echo_reasoning === false ? 'off' : (v.echo_reasoning || ''), { '': '自動：DeepSeek 和支援跨回合推理的官方 GPT 每回合回傳，其他只回傳這一回合', all: '每回合都回傳（新回合不用重新預填）', turn: '只回傳這一回合（工具呼叫裡的）', off: '都不回傳' })}</select>
            <label>API 介面</label><select data-vf="api_style" title="這個模型商走哪種 OpenAI API。沒設定＝自動：官方 OpenAI 的推理模型走 Responses，其他相容端點維持 Chat Completions。模型自己在設定檔寫了就以模型的為準">${opt(['', 'chat', 'responses'], v.api_style || '', { '': '自動（推理模型走 Responses）', chat: 'Chat Completions', responses: 'Responses API' })}</select>` : ''}
        </div>
        ${v.auth === 'chatgpt_plan' ? '<div class="acct" id="chatgptBox">讀取中…</div>' : ''}
        <div class="mtable${S.cfg.cost_on ? ' priced' : ''}"><div class="mth"><span data-c="label">顯示名稱</span><span data-c="model">API 模型名稱</span><span data-c="ctx">上下文</span><span data-c="max" title="這個模型單次回覆最多輸出幾個 token（思考也算在內）。留空＝用模型商插件設定的預設值；填超過模型上限會被拒收">輸出上限</span>${S.cfg.cost_on ? '<span data-c="price" title="美元／每百萬 token：輸入 / 輸出 / 快取讀取">單價 $/M</span>' : ''}<span data-c="eff">思考強度</span><span data-c="def">預設</span><span data-c="echo" title="之前的思考要不要回傳給模型；照模型商＝用模型商的設定">思考回傳</span><span data-c="vis">看圖</span><span></span></div>
          ${mrows || '<div class="mtempty">還沒有模型</div>'}</div>
        ${learnedNote(models.map(([m]) => m))}
        <div class="vfoot"><span class="btn" data-addmodel>${ico('plus')}手動加模型</span>${v.provider !== 'claude_cli' ? `<span class="btn" data-fetchmodels>${ico('download')}從 API 取得模型</span>` : ''}${(discOf(v) || {}).has_key ? `<span class="btn" data-refreshmodels>${ico('download')}重新檢索</span>` : ''}<span class="btn" data-probe>${ico('play')}測試連線</span><span class="grow"></span>${FIXED_VENDORS.has(v.id) ? (v.key_pool && S.cfg.keys.some((k) => k.pool === v.key_pool) ? `<span class="btn danger" data-delkey>${ico('trash')}刪除 API key</span>` : '') : `<span class="btn danger" data-delvendor>${ico('trash')}刪除模型商</span>`}</div>
      </div></div>`;
  }).join('');
  box.innerHTML = `<div class="list vlist" data-f="vlist">${rows || '<div class="blank">還沒有模型商<small>從下面的範本挑一個，或按「自訂模型商」填位址和 key。</small></div>'}</div>
    <div class="vgal" id="vgal" data-f="vgal">${vendorGallery()}</div>`;
  if (S.cfg.vendors.some((v) => v.auth === 'chatgpt_plan' && S.openVendors.has(v.id))) renderChatGPT();
}
// 新增模型商：範本依類型分組、可搜尋；已加入的標出來，點一下跳到那一列
const VENDOR_GROUPS = [
  ['聚合平台', ['OpenRouter', 'AI Gateway（Vercel）', 'Kilo Code', 'Router', 'Hugging Face', 'DeepInfra', 'Fireworks AI', 'NovitaAI', 'Nebius Token Factory', 'GMI Cloud', 'Actual', 'CommandCode']],
  ['模型原廠', ['DeepSeek', 'OpenAI', 'NVIDIA NIM', 'Agnes AI', 'Z.AI / GLM', 'Kimi / Moonshot（國際）', 'Alibaba（Qwen，DashScope 國際）', 'Alibaba Coding Plan', 'MiniMax', 'Xiaomi MiMo', 'StepFun', 'Upstage', 'Arcee AI']],
  ['雲端', ['ChatGPT 方案', 'Ollama Cloud']],
  ['本機', ['GGUFRun', 'LM Studio（本機）', 'Ollama 本機']],
];
function vendorHost(u) { try { return new URL(u).host; } catch { return ''; } }
function vendorGalleryBody() {
  const q = (S.vgalQ || '').trim().toLowerCase();
  const have = new Map();
  S.cfg.vendors.forEach((v, i) => { const h = vendorKey(v); if (h) have.set(h, i); });
  const seen = new Set(VENDOR_GROUPS.flatMap((g) => g[1]));
  const groups = [...VENDOR_GROUPS, ['其他', Object.keys(VENDOR_TEMPLATES).filter((k) => !seen.has(k))]];
  const body = groups.map(([g, keys]) => {
    const tiles = keys.filter((k) => VENDOR_TEMPLATES[k]).filter((k) => !q || k.toLowerCase().includes(q) || (VENDOR_TEMPLATES[k].base_url || '').includes(q)).map((k) => {
      const t = VENDOR_TEMPLATES[k];
      const h = vendorKey(t);
      const at = have.get(h);
      return `<div class="vtile${at !== undefined ? ' have' : ''}" ${at !== undefined ? `data-gotov="${at}"` : `data-tpl="${esc(k)}"`} title="${at !== undefined ? '已加入，點一下跳過去' : '用這個範本新增'}">
        <b>${esc(k)}</b><small>${at !== undefined ? '已加入' : esc(t.auth === 'chatgpt_plan' ? '用 ChatGPT 帳號登入' : h)}</small></div>`;
    }).join('');
    return tiles ? `<div class="vg-h">${g}</div><div class="vg-grid">${tiles}</div>` : '';
  }).join('');
  return body || '<div class="mtempty">沒有符合的範本，按「自訂模型商」自己填位址</div>';
}
function vendorGallery() {
  return `<div class="vg-top"><b>新增模型商</b><input id="vgalQ" placeholder="搜尋範本，例如 qwen、ollama" value="${esc(S.vgalQ || '')}"><span class="grow"></span><span class="btn" id="addVendor">${ico('plus')}自訂模型商</span></div>
    <div id="vgBody">${vendorGalleryBody()}</div>`;
}
// 自動偵測記住的能力（woof/caps.py → data/model_caps.json）：撞到「不支援思考參數／不能看圖」時記下的
function learnedNote(models) {
  const items = [];
  for (const m of models) {
    const st = S.models.find((x) => x.id === m.id); const l = (st && st.learned) || {};
    const bits = [l.kind === 'image' ? '是生圖模型' : l.kind === 'video' ? '是影片模型' : '', l.no_vision ? '不能直接看圖' + (l.no_vision_why ? `（服務商回 ${l.no_vision_why}）` : '') : '', l.no_effort ? '不收思考參數' : '', (l.bad_effort || []).length ? `不收強度 ${l.bad_effort.join('、')}` : ''].filter(Boolean);
    if (bits.length) items.push(`<span data-capsone="${esc(m.id)}" title="清掉，下次重新偵測">${esc(m.label || m.model)}：${bits.join('、')} ×</span>`);
  }
  return items.length ? `<div class="mlearn"><em>自動偵測記住</em>${items.join('')}</div>` : '';
}
function slug(s) { return String(s || '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, ''); }
function uniqueId(base, list) { let id = base || 'item', n = 2; while (list.some((x) => x.id === id)) id = `${base}-${n++}`; return id; }
const VTYPES = {
  openai: { n: 'OpenAI 相容', d: 'OpenRouter、DeepSeek、Ollama、各家中轉', provider: 'openai_compat', url: true, key: true },
  anthropic: { n: 'Anthropic API', d: '用 API key 連 Claude', provider: 'anthropic', url: false, key: true },
  chatgpt: { n: 'ChatGPT 方案', d: '用 ChatGPT 帳號登入，花方案額度', provider: 'openai_compat', auth: 'chatgpt_plan' },
  claude_cli: { n: 'Claude Code CLI', d: '呼叫本機 claude 指令', provider: 'claude_cli' },
};
// 模型挑選：勾選要加入的模型
function pickerHtml(models, have) {
  const nFree = models.filter((m) => m.free).length;
  // 免費的排前面，其餘照原順序
  const list = [...models].sort((a, b) => (b.free ? 1 : 0) - (a.free ? 1 : 0));
  const tags = (m) => [m.free ? '<em class="pk-free">免費</em>' : '', m.vision === false ? '<em title="模型商目錄的輸入類型沒列圖片。目錄可能寫錯，加進來後會先直接送圖，被拒才改走看圖模型">目錄寫只收文字</em>' : '', m.reasoning === false ? '<em>沒有思考</em>' : ''].join('');
  return `<div class="pickhd"><input data-pq placeholder="搜尋 ${models.length} 個模型">${nFree ? `<label class="pk-only"><input type="checkbox" data-pfree>只看免費（${nFree}）</label>` : ''}<span class="btn sm" data-pall>全選</span><span class="btn sm" data-pnone>全不選</span></div>`
    + `<div class="picker">${list.map((m) => `<label class="${have.has(m.id) ? 'have' : ''}" data-pid="${esc(m.id)}"${m.free ? ' data-free' : ''}><input type="checkbox" value="${esc(m.id)}"${have.has(m.id) ? ' disabled' : ''}><span>${esc(m.name !== m.id ? `${m.name}` : m.id)}${tags(m)}</span><small>${esc(m.id)}${m.context ? ' · ' + fmtCtx(m.context) : ''}${have.has(m.id) ? ' · 已加入' : ''}</small></label>`).join('')}</div>`;
}
function bindPicker(root) {
  const q = $('[data-pq]', root); if (!q) return;
  const fo = $('[data-pfree]', root);
  q.oninput = () => {
    const s = q.value.trim().toLowerCase(), only = fo && fo.checked;
    $$('[data-pid]', root).forEach((l) => (l.style.display = (!s || l.textContent.toLowerCase().includes(s)) && (!only || l.hasAttribute('data-free')) ? '' : 'none'));
  };
  if (fo) fo.onchange = q.oninput;
  $('[data-pall]', root).onclick = () => $$('[data-pid]', root).forEach((l) => { const c = $('input', l); if (l.style.display !== 'none' && !c.disabled) c.checked = true; });
  $('[data-pnone]', root).onclick = () => $$('[data-pid] input', root).forEach((c) => (c.checked = false));
}
function modelFromProbe(vid, pm) {
  return { id: '', vendor: vid, label: pm.name && pm.name !== pm.id ? pm.name : pm.id.split('/').pop(), model: pm.id, context_window: pm.context ? Number(pm.context) : undefined, _new: true };   // 目錄寫只收文字也不寫 vision：目錄可能寫錯，先直接送圖、被拒才自動改走看圖模型
}
async function probe(body) {
  try {
    const r = await api('POST', '/api/vendors/probe', body);
    const seen = new Set();
    r.models = (r.models || []).map((m) => typeof m === 'string' ? { id: m } : m)
      .filter((m) => m && typeof m.id === 'string' && m.id.trim() && !seen.has(m.id) && seen.add(m.id))
      .map((m) => ({ ...m, name: m.name || m.label || m.id }));
    return r;
  }
  catch (e) { return { ok: false, models: [], message: e.message }; }
}
function openVendorDialog(tpl) {
  const st = { type: tpl ? (tpl.auth === 'chatgpt_plan' ? 'chatgpt' : tpl.provider === 'claude_cli' ? 'claude_cli' : tpl.provider === 'anthropic' ? 'anthropic' : 'openai') : 'openai', models: [] };
  const body = `<div class="fld"><span>類型</span><div class="types">${Object.entries(VTYPES).map(([k, v]) => `<div data-vt="${k}" class="${k === st.type ? 'on' : ''}"><b>${v.n}</b><small>${v.d}</small></div>`).join('')}</div></div>
    <div class="chips" data-tpls><em>快速填入</em>${Object.keys(VENDOR_TEMPLATES).filter((k) => VENDOR_TEMPLATES[k].provider === 'openai_compat' && !VENDOR_TEMPLATES[k].auth).map((k) => `<span data-qt="${esc(k)}">${esc(k)}</span>`).join('')}</div>
    <label class="fld"><span>名稱</span><input data-f="label" value="${esc((tpl && tpl.label) || '')}" placeholder="例如 我的中轉站"></label>
    <label class="fld" data-row="url"><span>API 位址</span><input data-f="base_url" value="${esc((tpl && tpl.base_url) || '')}" placeholder="https://api.example.com/v1" class="mono"><small>OpenAI 相容的位址通常以 /v1 結尾</small></label>
    <div class="frow2" data-row="key"><label class="fld"><span>API key</span><input data-f="key" type="password" placeholder="sk-…（本機 Ollama 可以留空）" class="mono"><small>存進 keys.toml，之後可再加更多把輪流用</small></label>
    <label class="fld"><span>或沿用現有金鑰池</span><select data-f="pool"><option value="">不沿用</option>${[...new Set((S.cfg ? S.cfg.keys : []).map((k) => k.pool))].map((p) => `<option>${esc(p)}</option>`).join('')}</select><small>同一組 key 給多個模型商用</small></label></div>
    <div class="acct" data-row="cgpt" id="chatgptBox" hidden></div>
    <div data-row="probe"><span class="btn" data-probe-new>${ico('download')}測試連線並取得模型</span></div>
    <div class="probe" data-probe-out hidden></div>
    <div data-pick></div>`;
  return modal({
    title: '新增模型商', wide: true, body, ok: '新增',
    desc: '填好位址和 key 後按「測試連線並取得模型」，勾選要用的模型就完成。',
    onOpen: (m) => {
      const sync = () => {
        const vt = VTYPES[st.type];
        $$('[data-vt]', m).forEach((d) => d.classList.toggle('on', d.dataset.vt === st.type));
        $('[data-row="url"]', m).hidden = !vt.url;
        $('[data-row="key"]', m).hidden = !vt.key;
        $('[data-tpls]', m).hidden = st.type !== 'openai';
        $('[data-row="cgpt"]', m).hidden = st.type !== 'chatgpt';
        if (st.type === 'chatgpt') renderChatGPT();
        const lab = $('[data-f="label"]', m);
        if (!lab.value || Object.values(VTYPES).some((x) => x.n === lab.value)) lab.value = st.type === 'openai' ? lab.value : vt.n;
      };
      m.addEventListener('click', async (e) => {
        const vt = e.target.closest('[data-vt]'); if (vt) { st.type = vt.dataset.vt; sync(); return; }
        const qt = e.target.closest('[data-qt]');
        if (qt) { const t = VENDOR_TEMPLATES[qt.dataset.qt]; $('[data-f="label"]', m).value = t.label; $('[data-f="base_url"]', m).value = t.base_url;
          const ps = $('[data-f="pool"]', m), guess = slug(t.label); if ([...ps.options].some((o) => o.value === guess)) ps.value = guess; $$('[data-qt]', m).forEach((x) => x.classList.toggle('on', x === qt)); return; }
        const pb = e.target.closest('[data-probe-new]');
        if (pb) {
          const vt2 = VTYPES[st.type];
          const out = $('[data-probe-out]', m);
          pb.classList.add('busy'); out.hidden = false; out.className = 'probe'; out.textContent = '連線中…';
          const r = await probe({ provider: vt2.provider, auth: vt2.auth, base_url: $('[data-f="base_url"]', m).value.trim(), key: $('[data-f="key"]', m).value.trim(), key_pool: $('[data-f="pool"]', m).value });
          pb.classList.remove('busy');
          out.className = 'probe ' + (r.ok ? 'ok' : 'bad'); out.textContent = r.message;
          st.models = r.models || [];
          $('[data-pick]', m).innerHTML = st.models.length ? pickerHtml(st.models, new Set()) : '';
          bindPicker(m);
        }
      });
      sync();
    },
    onOk: async (m) => {
      const vt = VTYPES[st.type];
      const label = $('[data-f="label"]', m).value.trim() || vt.n;
      const base = vt.url ? $('[data-f="base_url"]', m).value.trim() : '';
      const key = vt.key ? $('[data-f="key"]', m).value.trim() : '';
      if (vt.url && !base) { notify('warn', '請填 API 位址'); return false; }
      if (!S.cfg) await loadCfg();
      const reuse = vt.key ? $('[data-f="pool"]', m).value : '';
      const taken = [...S.cfg.vendors];
      if (key || (!reuse && vt.key)) {
        for (const k of S.cfg.keys) taken.push({ id: k.pool });
        for (const v of S.cfg.vendors) if (v.key_pool) taken.push({ id: v.key_pool });
      }
      const id = uniqueId(slug(label) || slug(hostOf(base)) || 'vendor', taken);
      const v = { id, label, provider: vt.provider };
      if (vt.auth) v.auth = vt.auth;
      if (base) v.base_url = base;  // 思考參數送法留空＝自動（後端 woof/caps.py 依位址判斷，撞到不支援就記住不送）
      if (vt.auth === 'chatgpt_plan') Object.assign(v, { base_url: 'https://api.openai.com/v1', api_style: 'responses', effort_style: 'openai' });
      const keys = key ? [{ pool: id, label: '主要', key, hint: '', _new: true }] : [];
      if (key || reuse || (vt.provider === 'openai_compat' && !vt.auth)) v.key_pool = key ? id : (reuse || id);
      const picked = $$('[data-pick] input:checked', m).map((c) => st.models.find((x) => x.id === c.value)).filter(Boolean);
      const models = picked.map(pm => modelFromProbe(id, pm));
      if (!await saveSettings({ vendors: [v], models, keys, open: id })) return false;
      notify('ok', `已新增 ${label}`, picked.length ? `加入 ${picked.length} 個模型` : '還沒有模型，展開後可以從 API 取得或手動加');
    },
  });
}
function addVendor(tpl) { return openVendorDialog(tpl); }
async function vendorProbe(v, fetchModels) {
  const n = notify('info', `${v.label || v.id}：連線中…`, '', 0);
  const r = await probe({ provider: v.provider, auth: v.auth, chatgpt_account: v.chatgpt_account, base_url: v.base_url, key_pool: v.key_pool });
  n.remove();
  if (!r.ok) { notify('error', `${v.label || v.id} 連線失敗`, r.message); return; }
  if (!fetchModels) { notify('ok', `${v.label || v.id} 連線正常`, r.message); return; }
  if (!r.models.length) { notify('warn', '連線成功，但沒有回傳模型清單', '請手動加模型。'); return; }
  const have = new Set(S.cfg.models.filter((m) => m.vendor === v.id).map((m) => m.model));
  await modal({
    title: `從 ${v.label || v.id} 加入模型`, wide: true, desc: r.message, body: pickerHtml(r.models, have), ok: '加入',
    onOpen: (m) => bindPicker(m),
    onOk: async (m) => {
      const picked = $$('.picker input:checked', m).map((c) => r.models.find((x) => x.id === c.value)).filter(Boolean);
      if (!picked.length) { notify('warn', '還沒有勾選模型'); return false; }
      if (!await saveSettings({ models: picked.map(pm => modelFromProbe(v.id, pm)), open: v.id })) return false;
      notify('ok', `已加入 ${picked.length} 個模型`);
    },
  });
}
$('#setList').addEventListener('click', (e) => {
  if (S.setSec === 'vendors') {
    if (e.target.closest('#addVendor')) return addVendor();
    const tpl = e.target.closest('[data-tpl]'); if (tpl) return addVendor({ ...VENDOR_TEMPLATES[tpl.dataset.tpl] });
    const gv = e.target.closest('[data-gotov]');
    if (gv) {
      const v0 = S.cfg.vendors[+gv.dataset.gotov]; S.openVendors.add(v0.id); renderSettings();
      const row = document.querySelector(`.vrow[data-vi="${gv.dataset.gotov}"]`); if (row) { row.scrollIntoView({ block: 'start', behavior: 'smooth' }); row.classList.add('flash'); setTimeout(() => row.classList.remove('flash'), 1200); }
      return;
    }
    const vr = e.target.closest('.vrow'); if (!vr) return;
    const v = S.cfg.vendors[+vr.dataset.vi];
    if (e.target.closest('[data-refreshmodels]')) { refreshDisc(v); return; }
    if (e.target.closest('.vhead')) {
      S.openVendors.has(v.id) ? S.openVendors.delete(v.id) : S.openVendors.add(v.id);
      vr.classList.toggle('open');
      if (vr.classList.contains('open') && v.auth === 'chatgpt_plan') renderChatGPT();
      return;
    }
    if (e.target.closest('[data-addmodel]')) {
      S.cfg.models.push({ id: '', vendor: v.id, label: '', model: '', _new: true });  // 看圖、思考不寫＝預設有（woof/caps.py）
      setDirty(true); renderSettings();
      const last = $$(`.vrow[data-vi="${vr.dataset.vi}"] .mtr`).pop(); if (last) $('input', last).focus();
      return;
    }
    if (e.target.closest('[data-probe]')) { flushSave().then(() => vendorProbe(v, false)); return; }
    if (e.target.closest('[data-fetchmodels]')) { flushSave().then(() => vendorProbe(v, true)); return; }
    if (e.target.closest('[data-delkey]')) {
      const n = S.cfg.keys.filter((k) => k.pool === v.key_pool).length;
      const users = S.cfg.vendors.filter((x) => x.key_pool === v.key_pool).length;
      if (!n) { notify('info', `「${v.label || v.id}」沒有 API key 可刪`); return; }
      confirmBox(`刪除「${v.label || v.id}」的 API key`,
        `會清掉金鑰池「${v.key_pool}」裡的 ${n} 把 key${users > 1 ? `（另外 ${users - 1} 個模型商也用這個金鑰池）` : ''}。模型商和模型都保留。`,
        { ok: '刪除', danger: true }).then((ok) => {
        if (!ok) return;
        S.cfg.keys = S.cfg.keys.filter((k) => k.pool !== v.key_pool);
        setDirty(true); renderSettings();
      });
      return;
    }
    if (e.target.closest('[data-delvendor]')) {
      const n = S.cfg.models.filter((m) => m.vendor === v.id).length;
      confirmBox(`刪除模型商「${v.label || v.id}」`, `${n ? `底下 ${n} 個模型會一起刪除。` : '模型商設定會一起刪除。'}`, { ok: '刪除', danger: true }).then((ok) => {
        if (!ok) return;
        const gone = new Set(S.cfg.models.filter((m) => m.vendor === v.id && m.id).map((m) => m.id));
        S.cfg.models = S.cfg.models.filter((m) => m.vendor !== v.id);
        dropModelRefs(gone);
        S.cfg.vendors.splice(+vr.dataset.vi, 1);
        setDirty(true); renderSettings();
      });
      return;
    }
    const cone = e.target.closest('[data-capsone]');
    if (cone) { api('DELETE', `/api/model_caps/${encodeURIComponent(cone.dataset.capsone)}`).then(async () => { await reloadModels(true); renderSettings(); notify('ok', '已清掉，下次送出會重新偵測'); }); return; }
    const tr = e.target.closest('.mtr');
    if (tr) {
      const m = S.cfg.models[+tr.dataset.mi];
      if (e.target.closest('[data-mdel]') && m) {
        S.cfg.models.splice(+tr.dataset.mi, 1);
        dropModelRefs(new Set(m.id ? [m.id] : []));
        setDirty(true); renderSettings();
      }
    }
  }
  if (S.setSec === 'keys') {
    const add = e.target.closest('[data-addkey]');
    if (add) { S.cfg.keys.push({ pool: add.dataset.addkey, label: '', key: '', hint: '', _new: true }); setDirty(true); renderSettings(); return; }
    if (e.target.closest('#addPool')) {
      promptBox('新增金鑰池', '名稱', '', { placeholder: 'openai、firecrawl…', mono: true, desc: '英文小寫。模型商或插件用這個名稱取 key。' }).then((raw) => {
        const name = slug(raw || ''); if (!name) return;
        S.cfg.keys.push({ pool: name, label: '主要', key: '', hint: '', _new: true });
        setDirty(true); renderSettings();
      });
      return;
    }
    const del = e.target.closest('[data-kdel]');
    if (del) { S.cfg.keys.splice(+del.dataset.kdel, 1); setDirty(true); renderSettings(); return; }
    const eye = e.target.closest('[data-keye]');
    if (eye) { const i = eye.previousElementSibling; i.type = i.type === 'password' ? 'text' : 'password'; }
  }
  if (e.target.closest('#costOn')) {
    const on = !S.cfg.cost_on;
    api('POST', '/api/budget', { enabled: on }).then((b) => { S.cfg.cost_on = on; e.target.closest('#costOn').classList.toggle('on', on); renderBudget(b); loadUsage(); })
      .catch((err) => notify('error', '沒存到', err.message));
    return;
  }
  if (e.target.closest('#auxFollow')) {
    // 只動看圖、壓縮、子代理；備用模型單獨一區，自動審核要自己挑
    const keep = {};
    if (S.cfg.aux.fallback) keep.fallback = S.cfg.aux.fallback;
    if (S.cfg.aux.review) keep.review = S.cfg.aux.review;
    S.cfg.aux = keep; setDirty(true); renderSettings(); return;
  }
  if (S.setSec === 'appearance') {
    const md2 = e.target.closest('[data-mode]'); if (md2) { WoofTheme.set({ mode: md2.dataset.mode }); renderSettings(); }
    const pr = e.target.closest('[data-preset]'); if (pr) { WoofTheme.set({ ...WoofTheme.presets[pr.dataset.preset], areas: {} }); renderSettings(); }
    const fo = e.target.closest('[data-tafollow]'); if (fo) { WoofTheme.setArea(fo.dataset.tafollow, null); refreshAreas(fo.closest('.card').parentElement); }
    if (e.target.closest('#themeReset')) { WoofTheme.reset(); renderSettings(); }
  }
});
$('#setList').addEventListener('input', (e) => {
  const el = e.target;
  if (el.id === 'vgalQ') { S.vgalQ = el.value; $('#vgBody').innerHTML = vendorGalleryBody(); return; }
  if (el.dataset.t) { onThemeInput(el); return; }
  if (el.dataset.ta) { onAreaInput(el); return; }
  if (el.dataset.aux) {
    if (el.value) S.cfg.aux[el.dataset.aux] = el.value; else delete S.cfg.aux[el.dataset.aux];
    setDirty(true); renderSettings(); return;
  }
  if (el.dataset.g) {
    if (el.dataset.g === 'allowed_dirs') S.cfg.allowed_dirs = el.value.split(/\r?\n|;/).map((s) => s.trim()).filter(Boolean);
    else S.cfg[el.dataset.g] = el.value.trim();
    setDirty(true); return;
  }
  const vr = el.closest('.vrow');
  if (vr && el.dataset.vf && el.tagName === 'INPUT') {
    const v = S.cfg.vendors[+vr.dataset.vi];
    if (el.dataset.vf === 'id') {
      const nid = slug(el.value) || el.value.trim();
      S.cfg.models.forEach((m) => { if (m.vendor === v.id) m.vendor = nid; });
      S.openVendors.delete(v.id); S.openVendors.add(nid); v.id = nid;
    } else v[el.dataset.vf] = el.value;
    if (el.dataset.vf === 'label') $('.vname b', vr).textContent = el.value || v.id;
    setDirty(true); return;
  }
  const tr = el.closest('.mtr');
  if (tr && el.dataset.mf && el.tagName === 'INPUT') {
    const m = S.cfg.models[+tr.dataset.mi];
    const f = el.dataset.mf;
    if (f === 'efforts') m.efforts = el.value.split(/[,，\s]+/).map((s) => s.trim().toLowerCase()).filter(Boolean);
    else if (f === 'context_window' || f === 'max_tokens') m[f] = el.value.trim() ? Number(el.value.replace(/[^0-9]/g, '')) || undefined : undefined;
    else if (f === 'price') {
      const nums = el.value.split(/[\/,，\s]+/).map((s) => s.trim()).filter(Boolean).map(Number).filter((n) => Number.isFinite(n) && n >= 0).slice(0, 3);
      m.price = nums.length ? nums : undefined;
    }
    else m[f] = el.value;
    setDirty(true); return;
  }
  const kr = el.closest('[data-ki]');
  if (kr && el.dataset.kf) { S.cfg.keys[+kr.dataset.ki][el.dataset.kf] = el.value; setDirty(true); }
});
$('#setList').addEventListener('change', (e) => {
  const el = e.target;
  if (el.matches('[data-redact]')) { S.cfg.redact_secrets = el.checked; setDirty(true); return; }
  const vr = el.closest('.vrow');
  if (vr && el.dataset.vf && el.tagName === 'SELECT') {
    const v = S.cfg.vendors[+vr.dataset.vi];
    let val = el.value;
    if (val === '__new') {
      el.value = v.key_pool || '';
      promptBox('新的金鑰池', '名稱', v.id, { mono: true, desc: '英文小寫。建好後到「API 金鑰」貼上 key。' }).then((raw) => {
        const name = slug(raw || ''); if (!name) return;
        if (!S.cfg.keys.some((k) => k.pool === name)) S.cfg.keys.push({ pool: name, label: '主要', key: '', hint: '', _new: true });
        v.key_pool = name; setDirty(true); renderSettings();
      });
      return;
    }
    if ((el.dataset.vf === 'echo_reasoning' || el.dataset.vf === 'api_style') && !val) delete v[el.dataset.vf]; else v[el.dataset.vf] = val;
    if (el.dataset.vf === 'auth' && val === 'chatgpt_plan') { delete v.key_pool; v.api_style = 'responses'; if (!v.base_url) v.base_url = 'https://api.openai.com/v1'; }
    if (el.dataset.vf === 'auth' && !val) delete v.auth;
    setDirty(true); renderSettings(); return;
  }
  const tr = el.closest('.mtr');
  if (tr && el.dataset.mf === 'default_effort') { S.cfg.models[+tr.dataset.mi].default_effort = el.value || undefined; setDirty(true); return; }
  if (tr && el.matches('[data-mecho]')) { const m = S.cfg.models[+tr.dataset.mi]; if (el.value) m.echo_reasoning = el.value; else delete m.echo_reasoning; setDirty(true); return; }
  if (tr && el.matches('[data-mvis]')) { const m = S.cfg.models[+tr.dataset.mi]; if (el.value === 'auto') delete m.vision; else m.vision = el.value === 'on'; setDirty(true); return; }
  if (tr && el.dataset.mf === 'efforts') renderSettings();
});

// ---- API 金鑰
function renderKeyEditor(box) {
  const llm = new Set(S.cfg.vendors.map((v) => v.key_pool).filter(Boolean));
  const pools = [...new Set(S.cfg.keys.map((k) => k.pool).concat([...llm]))];
  const usedBy = (pool) => S.cfg.vendors.filter((v) => v.key_pool === pool).map((v) => v.label || v.id);
  const status = (pool, label) => { const k = ((S.keys || {})[pool] || []).find((x) => x.label === label); if (!k) return ''; const [c, t] = KEY_TAG[k.status] || ['t-off', k.status]; return `<span class="tag ${c}">${t}</span>`; };
  const block = (pool) => {
    const rows = S.cfg.keys.map((k, i) => [k, i]).filter(([k]) => k.pool === pool).map(([k, i]) => `<div class="krow" data-ki="${i}">
      <input data-kf="label" value="${esc(k.label)}" placeholder="標籤，例如 主要／備用">
      <span class="kin"><input type="password" data-kf="key" value="${esc(k.key)}" placeholder="${k.hint ? esc(k.hint) + '（留空不改）' : '貼上 key'}" class="mono"><span class="ib" data-keye title="顯示／隱藏">${ico('search')}</span></span>
      <span class="cell">${k.error ? `<span class="tag t-ex" title="${esc(k.error)}">解不開，請重貼</span>` : status(pool, k.label)}</span><span class="ib" data-kdel="${i}" title="刪除">${ico('trash')}</span></div>`).join('');
    const who = llm.has(pool) ? usedBy(pool).join('、') : (TOOL_POOL_DESC[pool] ? `${TOOL_POOL_LABEL[pool] || pool} · ${TOOL_POOL_DESC[pool]}` : '工具或插件使用');
    return `<div class="kcard"><div class="ktop">${avatar(llm.has(pool) ? usedBy(pool)[0] || pool : TOOL_POOL_LABEL[pool] || pool)}<div class="khd"><b class="mono">${esc(pool)}</b><small>${esc(who)}</small></div>
      <span class="btn sm" data-addkey="${esc(pool)}">${ico('plus')}加一把</span></div><div class="kbody">${rows || '<div class="qempty">還沒有 key</div>'}</div></div>`;
  };
  // 模型商的金鑰池照模型商順序排：key 刪光了卡片也留在原位（還能按「加一把」），刪掉模型商才消失
  const a = [...new Set(S.cfg.vendors.map((v) => v.key_pool).filter(Boolean))], b = pools.filter((p) => !llm.has(p));
  box.innerHTML = `<div class="ksafe" data-f="kSafe"><div><b>金鑰保護</b><small>${S.cfg.keys_encrypted ? 'keys.toml 裡的 key 用這台電腦的 Windows 帳號加密，檔案被複製走也解不開；換電腦要重新貼 key。' : '這台電腦不支援加密，keys.toml 是明文，不要分享這個檔案。'}畫面上只顯示前 6 碼和後 4 碼。</small></div>
      <label class="ktog"><input type="checkbox" data-redact ${S.cfg.redact_secrets !== false ? 'checked' : ''}><span>工具輸出遮罩金鑰</span><small>終端、讀檔、網頁內容裡出現 key 時，換成「前 6 碼…後 4 碼」再給模型看、存進對話</small></label></div>
    <div data-f="kList"><h3 class="sh">模型商金鑰</h3>${a.map(block).join('') || '<div class="blank">沒有模型商使用金鑰池</div>'}
    <h3 class="sh">搜尋與工具金鑰</h3>${b.map(block).join('') || '<div class="blank">沒有工具類的金鑰池</div>'}</div>
    <div class="addbar" data-f="kAdd"><span class="btn" id="addPool">${ico('plus')}新增金鑰池</span></div>`;
}

// ---- MCP / 進階
function renderExternalMcpSec(box) {
  box.innerHTML = `<div class="mcp-bar"><div><b>外部 MCP 伺服器</b><small>按需連線：查詢只讀本機，使用時才連線，閒置 5 分鐘自動斷開。</small></div><button class="btn sm" id="mcpRefresh">重新整理</button></div><div id="mcpRows"><div class="blank">讀取中…</div></div>
    <div class="card mcpadd" id="mcpAdd"><div class="mcpadd-h"><b>新增伺服器</b><small>stdio 填「指令 參數」；HTTP 填網址，標頭可省略</small></div>
      <div class="mcpform">
        <label>名稱</label><input id="mcpName" placeholder="例如 fs" maxlength="40">
        <label>類型</label><select id="mcpKind"><option value="stdio">stdio（本機指令）</option><option value="http">HTTP（網址）</option></select>
        <label>指令／網址</label><input id="mcpTarget" class="mono" placeholder="npx -y @modelcontextprotocol/server-filesystem C:/path">
        <label for="mcpHeader" hidden>標頭</label><input id="mcpHeader" hidden type="password" autocomplete="off" class="mono" placeholder="可省略，例如 Authorization:Bearer 你的權杖">
        <span></span><span class="mcpbtns"><span class="btn primary" id="mcpSave">加入</span></span>
      </div></div>`;
  $('#mcpRefresh').onclick = loadMcp;
  $('#mcpKind').addEventListener('change', (e) => {
    $('#mcpHeader').hidden = box.querySelector('label[for=mcpHeader]').hidden = e.target.value !== 'http';
    $('#mcpTarget').placeholder = e.target.value === 'http' ? 'https://example.com/mcp' : 'npx -y 套件名 參數'; });
  $('#mcpSave').onclick = addMcpServer;
  loadMcp();
}
async function addMcpServer() {
  const name = $('#mcpName').value.trim(), target = $('#mcpTarget').value.trim(), hdr = $('#mcpHeader').value.trim();
  if (!name || !target) { notify('warn', '名稱與指令／網址都要填'); return; }
  if (/[|\r\n]/.test(name)) { notify('warn', '名稱不能含 | 或換行'); return; }
  const kind = $('#mcpKind').value;
  if (kind === 'http' && !/^https?:\/\//.test(target)) { notify('warn', 'HTTP 要以 http:// 或 https:// 開頭'); return; }
  const line = [name, target, kind === 'http' ? hdr : ''].filter((x, i) => i < 2 || x).join(' | ');
  try {
    const cur = await api('GET', '/api/mcp/servers');
    const lines = String(cur.servers || '').split('\n').filter(Boolean);
    if (lines.some((l) => l.split('|')[0].trim() === name)) { notify('warn', '名稱已存在', name); return; }
    await api('PUT', '/api/mcp/servers', { servers: [...lines, line].join('\n') });
    notify('ok', 'MCP 伺服器已加入', name);
    $('#mcpName').value = ''; $('#mcpTarget').value = ''; $('#mcpHeader').value = '';
    loadMcp();
  } catch (e) { notify('error', '加入失敗', e.message); }
}
async function removeMcpServer(name) {
  const ok = await confirmBox(`移除 MCP 伺服器「${name}」？`, '設定會從清單拿掉，已連線的會斷開。');
  if (!ok) return;
  try {
    const cur = await api('GET', '/api/mcp/servers');
    const lines = String(cur.servers || '').split('\n').filter((l) => l.trim() && l.split('|')[0].trim() !== name);
    await api('PUT', '/api/mcp/servers', { servers: lines.join('\n') });
    notify('ok', '已移除', name); loadMcp();
  } catch (e) { notify('error', '移除失敗', e.message); }
}
async function loadMcp() {
  const box = $('#mcpRows');
  if (!box) return;
  const restore = mcpView(box);
  const request = box._request = Symbol();
  try {
    const [rows, tools] = await Promise.all([api('GET','/api/mcp'), api('GET','/api/tools')]);
    if (box._request !== request || !box.isConnected) return;
    S.toolsAll = tools;
    box.innerHTML = mcpDirectory(tools.filter(t => t.mcp_server && !t.mcp_bootstrap),toolSettingRow,rows)
      || '<div class="list"><div class="blank sm">還沒有外部伺服器<small>在下方加入服務，預設按需連線。</small></div></div>';
    restore();
  } catch (e) { box.innerHTML = `<div class="blank">${esc(e.message)}</div>`; return; }
  box.onchange = async e => {
    const sel = e.target;
    if (sel.matches('[data-mcp-mode]')) {
      sel.disabled = true;
      try {
        await api('POST','/api/mcp/'+encodeURIComponent(sel.dataset.mcpMode),{mode:sel.value});
      } catch (err) { notify('error','連線模式未儲存',err.message); }
      await loadMcp();
      return;
    }
    if (e.target.matches('.mcp-pick select')) e.target.parentElement.querySelector('button').disabled = !e.target.value;
  };
  box.onclick = async e => {
    const sync = e.target.closest('[data-mcp-sync]');
    if (sync && !sync.disabled) {
      sync.disabled = true;
      sync.textContent = '讀取中…';
      try {
        const r = await api('POST','/api/plugins/mcp_client/act/sync',{server:sync.dataset.mcpSync},false);
        if (r.error) throw new Error(r.error);
        notify('ok','工具清單已更新',`${r.count} 個工具`);
      } catch (err) { notify('error','讀取未完成',err.message); }
      await loadMcp();
      return;
    }
    const save = e.target.closest('[data-mcp-app]');
    if (save && !save.disabled) {
      const row = save.parentElement, command = row.querySelector('[data-app-cmd]').value.trim();
      save.disabled = true;
      try {
        await api('POST','/api/mcp/'+encodeURIComponent(save.dataset.mcpApp),{launch:{command, port:row.querySelector('[data-app-port]').value.trim()}});
        notify('ok', command ? '已儲存，沒開時會自動開啟' : '已改成不自動開啟', save.dataset.mcpApp);
        await loadMcp();
      } catch (err) { notify('error','未儲存',err.message); save.disabled = false; }
      return;
    }
    const run = e.target.closest('[data-catalog]');
    if (run && !run.disabled) {
      const picker = run.parentElement.querySelector('select');
      if (!picker.value) return;
      const label = run.textContent;
      run.disabled = picker.disabled = true;
      run.textContent = '整理中…';
      try {
        const r = await api('POST','/api/plugins/mcp_client/act/organize',{server:run.dataset.catalog, model:picker.value},false);
        if (r.error) throw new Error(r.error);
        notify('ok', '工具目錄已儲存', `${run.dataset.catalog} · ${r.count} 個工具`);
        await loadMcp();
      } catch (err) {
        notify('error','整理未完成',err.message);
        run.disabled = picker.disabled = false;
        run.textContent = label;
      }
      return;
    }
    const b = e.target.closest('[data-mcp-rm],[data-tsw]');
    if (!b || b.disabled) return;
    if (b.dataset.mcpRm) return removeMcpServer(b.dataset.mcpRm);
    b.disabled = true;
    try {
      if (b.dataset.tsw) await toggleToolGlobal(b.dataset.tsw);
      await loadMcp();
    } catch (err) { notify('error','切換失敗',err.message); }
    finally { b.disabled = false; }
  };
}
function renderAbout(box) {
  box.innerHTML = `<div class="ab-hero"><span class="brand-mark xl"><svg><use href="#i-woof"/></svg></span>
      <b>WOOF</b><small id="aboutVer">個人 AI agent 桌面程式</small></div>
    <div class="ab-wrap" data-f="aboutAll">
      <div class="ab-h">版本資訊</div>
      <dl class="ab-dl" id="aboutGrid"><div><dt>讀取中…</dt><dd></dd></div></dl>
      <div class="ab-h" id="abLnkH" hidden>捷徑</div>
      <div class="card ab-lnk" id="abLnk" hidden>
        <div class="frow"><div><b>桌面捷徑</b><small>在桌面放一個 WOOF 圖示</small></div><div class="fctl"><span class="btn" data-lnk="desktop">建立</span></div></div>
        <div class="frow"><div><b>開始功能表</b><small>加到 Windows 開始功能表，可以用搜尋開啟</small></div><div class="fctl"><span class="btn" data-lnk="start">加入</span></div></div>
      </div>
    </div>`;
  if (!(D && D.appInfo)) return;
  Promise.all([D.appInfo(), appVer()]).then(([i, ver]) => {
    $('#aboutVer').textContent = `版本 ${ver || i.version} · ${i.packaged ? '安裝版' : '開發模式'}`;
    const rows = [['版本', ver || i.version], ['外殼', i.version], ['類型', i.packaged ? '安裝版（WOOF.exe）' : '開發模式'], ['Electron', i.electron], ['程式位置', i.exe], ['專案資料夾', i.root || '—']];
    $('#aboutGrid').innerHTML = rows.map(([k, v]) => `<div><dt>${k}</dt><dd title="${esc(v || '')}">${esc(v || '—')}</dd></div>`).join('');
    $('#abLnk').hidden = $('#abLnkH').hidden = !i.packaged;
    $('#abLnk').onclick = async (e) => {
      const b = e.target.closest('[data-lnk]'); if (!b) return;
      const r = await D.shortcut(b.dataset.lnk);
      if (r.ok) notify('ok', '捷徑已建立', r.file); else notify('error', '建立捷徑失敗', r.error);
    };
  });
}
// ---- 模式預設組：把「哪些插件可用」與「工具權限」打包成一鍵套用
const PRESET_PERM = { auto: '全自動', auto_ask: '自動', edits: '改檔自動', ask: '先問我', readonly: '唯讀' };
async function loadPresets() {
  try {
    const r = await api('GET', '/api/presets');
    S.presets = r.presets || []; S.presetPlugins = r.plugins || []; S.presetDefault = r.default || '';
  } catch { S.presets = S.presets || []; S.presetPlugins = S.presetPlugins || []; }
  return S.presets;
}
function renderPresetsSec(box) {
  box.innerHTML = '<div class="card"><div class="blank">讀取中…</div></div>';
  loadPresets().then(() => {
    const list = S.presets || [], plugins = S.presetPlugins || [];
    const rows = list.map((p) => `<div class="sty" data-pid="${esc(p.id)}">
      <div class="sty-main"><div class="sty-hd"><b>${esc(p.name)}</b>
        <span class="tag t-off">${p.builtin ? '內建' : '自訂'}</span>
        ${S.presetDefault === p.id ? '<span class="tag t-ok">新對話預設</span>' : ''}
        <span class="tag">${esc(PRESET_PERM[p.perm] || p.perm)}</span>
        <span class="tag t-off">${p.plugins.length} / ${plugins.length} 個插件</span></div>
        ${p.desc ? `<p>${esc(p.desc)}</p>` : ''}
        <div class="pm-chips">${p.plugins.map((x) => `<span>${esc(x)}</span>`).join('') || '<span>（這個模式沒有可用的插件）</span>'}</div></div>
      <div class="sty-acts">
        <span class="btn sm" data-puse>套用目前對話</span>
        ${S.presetDefault === p.id ? '' : '<span class="btn sm" data-pdef>設為新對話預設</span>'}
        ${p.builtin ? '' : '<span class="btn sm" data-pedit>修改</span><span class="btn sm" data-pdel>刪除</span>'}
      </div></div>`).join('');
    box.innerHTML = `<div class="card sty-list">${rows}
      <div class="sty-foot"><span class="muted">套用時權限下一則訊息就換；插件開關排到下次壓縮或開新對話才換，已經在進行的對話不會因此重算提示快取。</span><span class="grow"></span>
        ${S.presetDefault ? '<span class="btn" data-pnodef>取消新對話預設</span>' : ''}
        <span class="btn primary" data-pnew>新增模式</span></div>
    </div>`;
  });
}
$('#setList').addEventListener('click', async (e) => {
  if (S.setSec !== 'presets') return;
  const box = $('#setList');
  const row = e.target.closest('[data-pid]');
  const p = row && (S.presets || []).find((x) => x.id === row.dataset.pid);
  if (e.target.closest('[data-pnew]')) return presetEditor(null);
  if (!p) {
    if (e.target.closest('[data-pnodef]')) {
      try { await api('PUT', '/api/presets/default', { id: '' }); S.presetDefault = ''; notify('ok', '已取消新對話預設'); renderPresetsSec(box); }
      catch (err) { notify('error', '設定失敗', err.message); }
    }
    return;
  }
  if (e.target.closest('[data-puse]')) return applyPresetNow(p);
  if (e.target.closest('[data-pdef]')) {
    try { await api('PUT', '/api/presets/default', { id: p.id }); S.presetDefault = p.id; notify('ok', '新對話會用「' + p.name + '」', '開新對話時套用這個模式的插件與權限。'); renderPresetsSec(box); }
    catch (err) { notify('error', '設定失敗', err.message); }
    return;
  }
  if (e.target.closest('[data-pedit]')) return presetEditor(p);
  if (e.target.closest('[data-pdel]')) {
    const ok = await confirmBox(`刪除「${p.name}」？`, '只影響這個模式本身，已經在進行的對話不會被改。', { ok: '刪除', danger: true });
    if (!ok) return;
    try { await api('DELETE', `/api/presets/${encodeURIComponent(p.id)}`); if (S.presetDefault === p.id) S.presetDefault = ''; notify('ok', '已刪除'); renderPresetsSec(box); }
    catch (err) { notify('error', '刪除失敗', err.message); }
  }
});
async function applyPresetNow(p) {
  if (!await ensureSession()) return;
  try {
    const r = await api('POST', `/api/sessions/${S.sid}/preset`, { id: p.id });
    const s = cur();
    if (s) {
      const es = { ...(s.engine_state || {}), preset: r.preset };
      if (r.pending) { es.pending_off = r.off; es.pending_gen = (es.compress_count || 0); }
      else { es.plugins_off = r.off; delete es.pending_off; delete es.pending_gen; }
      s.engine_state = es; s.perm = r.perm;
    }
    renderPerm(); renderScopePill();
    notify('ok', '已套用「' + p.name + '」', r.pending ? '權限下一則訊息生效；插件開關等下次壓縮或開新對話才換。' : '這個對話還沒有訊息，插件已經換了。');
  } catch (err) { notify('error', '套用失敗', err.message); }
}
async function presetEditor(p) {
  await loadPresets();
  const plugins = S.presetPlugins || [];
  const on = new Set(p ? p.plugins : plugins);   // 新模式的預設是全部插件
  const box = (k, n) => `<div class="trow${on.has(k) ? '' : ' off'}"><span class="sw sm${on.has(k) ? ' on' : ''}" data-plug="${esc(k)}"></span><code>${esc(k)}</code></div>`;
  const body = `<label class="fld"><span>名稱</span><input data-pn maxlength="20" value="${esc(p ? p.name : '')}" placeholder="例：隨手問"></label>
    <label class="fld"><span>說明</span><input data-pd maxlength="60" value="${esc(p ? p.desc : '')}" placeholder="一句話說明什麼時候用它"></label>
    <div class="fld"><span>工具權限</span><div class="seg" data-pperm>${Object.entries(PRESET_PERM)
      .map(([k, n]) => `<b data-pv="${k}" class="${(p ? p.perm : 'ask') === k ? 'on' : ''}">${esc(n)}</b>`).join('')}</div>
      <small class="muted">套用這個模式時，對話的權限會換成這個。</small></div>
    <div class="tgrp"><h4>要用的插件<small>沒勾的插件在這個模式裡會被關掉</small></h4><div class="list">
      ${plugins.map(box).join('') || '<div class="blank">沒有插件</div>'}
    </div></div>`;
  const ok = await modal({
    title: p ? `修改「${p.name}」` : '新增模式', wide: true, ok: '儲存', body,
    onOpen: (m) => {
      m.addEventListener('click', (e) => {
        const sw = e.target.closest('[data-plug]');
        if (sw) { const k = sw.dataset.plug; if (on.has(k)) on.delete(k); else on.add(k); sw.classList.toggle('on', on.has(k)); sw.closest('.trow').classList.toggle('off', !on.has(k)); return; }
        const pv = e.target.closest('[data-pv]');
        if (pv) { m.querySelectorAll('[data-pv]').forEach((x) => x.classList.toggle('on', x === pv)); }
      });
    },
    onOk: (m) => {
      const name = $('[data-pn]', m).value.trim();
      if (!name) { notify('warn', '名稱要填'); return false; }
      const desc = $('[data-pd]', m).value.trim();
      const perm = (m.querySelector('[data-pv].on') || {}).dataset?.pv || 'ask';
      const custom = (S.presets || []).filter((x) => !x.builtin)
        .map((x) => ({ id: x.id, name: x.name, desc: x.desc, perm: x.perm, plugins: x.plugins }));
      const item = { id: p ? p.id : '', name, desc, perm, plugins: [...on] };
      const i = custom.findIndex((x) => x.id === item.id);
      if (i >= 0) custom[i] = item; else custom.push(item);
      return api('POST', '/api/presets', { presets: custom }).then(() => notify('ok', p ? '已修改' : '已新增', name));
    },
  });
  if (ok && S.setSec === 'presets') renderPresetsSec($('#setList'));
}
// ---- 檔案還原（快照）的保留規則與容量
const fmtBytes = (n) => n >= 1073741824 ? (n / 1073741824).toFixed(2) + ' GB' : n >= 1048576 ? (n / 1048576).toFixed(1) + ' MB' : n >= 1024 ? Math.round(n / 1024) + ' KB' : n + ' B';
// 封存的對話：側邊欄不顯示，只在這裡看、還原、刪除
async function renderArchiveSec(box) {
  await loadSessions().catch(() => {});
  const archived = new Set(S.sessions.filter((s) => s.archived).map((s) => s.id));
  const all = S.sessions.filter((s) => s.archived || archived.has(s.parent))
    .sort((a, b) => String(b.updated || b.created || '').localeCompare(String(a.updated || a.created || '')));
  const q = (S.arcQ || '').trim().toLowerCase();
  const list = q ? all.filter((s) => (s.title || '').toLowerCase().includes(q)) : all;
  const row = (s) => {
    const m = modelOf(s.model);
    return `<div class="frow arc-row" data-arc="${esc(s.id)}"><div><b>${esc(s.title || '新對話')}</b><small>${s.parent ? '<span>子代理</span> · ' : ''}${esc([m ? m.label : s.model, fmtTime(s.updated || s.created)].filter(Boolean).join(' · '))}</small></div>`
      + `<div class="fctl"><span class="btn" data-arcopen>開啟對話</span>${archived.has(s.parent) ? '<span class="muted">主對話已封存</span>' : '<span class="btn primary" data-arcback>還原</span>'}<button class="btn" data-arclock="${s.locked ? 'unlock' : 'lock'}">${s.locked ? ico('unlock') + '解鎖對話' : ico('lock') + '鎖定對話'}</button>${s.locked ? '' : '<span class="btn danger" data-arcdel>刪除</span>'}</div></div>`;
  };
  box.innerHTML = all.length
    ? `<div class="card" data-f="arcList"><div class="arc-top"><input type="search" id="arcQ" placeholder="搜尋標題" value="${esc(S.arcQ || '')}">`
      + `<span class="muted">${all.length} 個對話</span><span class="grow"></span><span class="btn" data-arcall>全部還原</span></div>`
      + (list.map(row).join('') || '<div class="blank">沒有符合的對話</div>') + '</div>'
    : '<div class="card"><div class="blank">沒有封存的對話。在對話欄按右鍵選「封存」就會移到這裡。</div></div>';
  const qi = $('#arcQ', box);
  if (qi) qi.oninput = () => { S.arcQ = qi.value; const p = qi.selectionStart; renderArchiveSec(box).then(() => { const n = $('#arcQ', box); n.focus(); n.setSelectionRange(p, p); }); };
  const unarc = async (sid) => {
    if (!archived.has(sid)) return;
    const s = S.sessions.find((x) => x.id === sid);
    Object.assign(s, await api('PATCH', `/api/sessions/${sid}`, { archived: false }));
  };
  box.onclick = async (e) => {
    if (e.target.closest('[data-arcall]')) {
      if (!await confirmBox('全部還原', `${all.length} 個封存的對話都放回對話欄？`, { ok: '還原' })) return;
      let bad = 0;
      for (const s of all) { try { await unarc(s.id); } catch (err) { bad++; } }
      if (bad) notify('error', '有幾個沒還原', `${bad} 個失敗`); else notify('ok', '已全部還原');
      renderSessions(); renderArchiveSec(box); return;
    }
    const r = e.target.closest('[data-arc]'); if (!r) return;
    const sid = r.dataset.arc;
    if (e.target.closest('[data-arcopen]')) { showView('chat'); openSession(sid); return; }
    if (e.target.closest('[data-arcback]')) {
      try { await unarc(sid); notify('ok', '已還原到對話欄'); } catch (err) { notify('error', '還原失敗', err.message); }
      renderSessions(); renderArchiveSec(box); return;
    }
    const lock = e.target.closest('[data-arclock]');
    if (lock) { await setChatLock(sid, lock.dataset.arclock === 'lock'); renderArchiveSec(box); return; }
    if (e.target.closest('[data-arcdel]')) { await deleteSession(sid); renderArchiveSec(box); }
  };
}
async function renderSnapshotsSec(box) {
  box.innerHTML = '<div class="card"><div class="blank">讀取中…</div></div>';
  let u;
  try { u = await api('GET', '/api/snapshots'); } catch (e) { box.innerHTML = `<div class="errbox">${esc(e.message)}</div>`; return; }
  const c = u.settings;
  const pct = Math.min(100, u.bytes / (c.max_total_mb * 1048576) * 100);
  const num = (k, min, max, unit) => `<label class="cin"><input type="number" data-snum="${k}" min="${min}" max="${max}" value="${c[k]}"><span>${unit}</span></label>`;
  const row = (t, h, ctl) => `<div class="frow"><div><b>${t}</b><small>${h}</small></div><div class="fctl">${ctl}</div></div>`;
  box.innerHTML = `<div class="card snp-use" data-f="snpUse">
      <div class="snp-num"><b>${fmtBytes(u.bytes)}</b><span>／ 上限 ${c.max_total_mb} MB</span></div>
      <div class="snp-bar"><i style="width:${pct.toFixed(1)}%"></i></div>
      <small>${u.sessions} 個對話・${u.checkpoints} 個還原點${u.logical ? `・若每次存整份要 ${fmtBytes(u.logical)}` : ''}${u.last_prune ? `・上次整理 ${fmtTime(u.last_prune)}` : ''}</small>
      <small>同一個檔第一次存完整內容，之後只存改動的那幾段；內容相同的只存一份，全部再壓縮。</small>
    </div>
    <div class="card" data-f="snpSet">
      ${row('自動存原檔', '模型寫檔、改檔前先存一份。關掉之後就不能還原。', `<div class="seg" data-snen>${[[true, '開'], [false, '關']].map(([v, n]) => `<b data-v="${v}" class="${c.enabled === v ? 'on' : ''}">${n}</b>`).join('')}</div>`)}
      ${row('每個對話保留', '超過就刪掉這個對話最舊的還原點。', num('max_per_session', 1, 500, '個'))}
      ${row('保留天數', '對話超過這麼多天沒有新的還原點，就整個清掉。', num('retention_days', 1, 3650, '天'))}
      ${row('總容量上限', '全部加起來超過就從最舊的還原點開始刪。', num('max_total_mb', 10, 100000, 'MB'))}
      ${row('單檔上限', '比這個大的檔不存，還原時會略過。', num('max_file_mb', 1, 1000, 'MB'))}
      <div class="cmp-foot"><span class="btn primary" data-snsave>儲存</span><span class="btn" data-snprune>立即整理</span><span class="grow"></span><span class="muted">開程式時、之後每 6 小時、寫檔時（最多每 10 分鐘）會自動整理。刪掉的對話，它的快照也一起清。</span></div>
    </div>`;
  let enabled = c.enabled, timer = 0, saving = Promise.resolve();
  // 改了就自動存（停手 0.6 秒後；離開欄位、切開關時立刻存）；數值夾在欄位範圍內，空白＝原本的值
  const save = () => {
    clearTimeout(timer);
    saving = saving.then(async () => {
      const body = { enabled };
      box.querySelectorAll('[data-snum]').forEach((el) => {
        let v = el.value.trim() === '' ? Number(c[el.dataset.snum]) : Math.round(Number(el.value));
        if (!Number.isFinite(v)) v = Number(c[el.dataset.snum]);
        v = Math.min(Number(el.max), Math.max(Number(el.min), v));
        el.value = v; body[el.dataset.snum] = v;
      });
      setSaveState('busy');
      try { Object.assign(c, (await api('PUT', '/api/snapshots/settings', body)) || body); }
      catch (err) { setSaveState('err', err.message); notify('error', '還原設定沒存到', err.message); return false; }
      setSaveState('ok');
      return true;
    });
    return saving;
  };
  box.oninput = (e) => { if (e.target.closest('[data-snum]')) { setSaveState('wait'); clearTimeout(timer); timer = setTimeout(save, 600); } };
  box.onchange = (e) => { if (e.target.closest('[data-snum]')) save(); };
  box.onclick = async (e) => {
    const sb = e.target.closest('[data-snen] b');
    if (sb) { enabled = sb.dataset.v === 'true'; box.querySelectorAll('[data-snen] b').forEach((b) => b.classList.toggle('on', b === sb)); save(); return; }
    if (e.target.closest('[data-snsave]')) {
      if (await save()) { notify('ok', '已儲存'); renderSnapshotsSec(box); }
      return;
    }
    if (e.target.closest('[data-snprune]')) {
      try {
        const r = await api('POST', '/api/snapshots/prune');
        notify('ok', '整理完成', r.skipped ? r.skipped : `清出 ${fmtBytes(r.freed || 0)}（刪掉 ${r.removed_checkpoints || 0} 個還原點、${r.removed_sessions || 0} 個對話）`);
        renderSnapshotsSec(box);
      } catch (err) { notify('error', '整理失敗', err.message); }
    }
  };
}
// 狀態列右下角版本：點一下開「設定 → 進階」
// 版本號看程式本身（pyproject.toml）：只換 B 包時外殼版本不變；後端舊版沒有這支 API 就退回外殼版本
let _appVer = null;
function appVer() {
  if (!_appVer) _appVer = api('GET', '/api/version').then((r) => r.version || '').catch(() => '');
  return _appVer;
}
if (D && D.appInfo) Promise.all([D.appInfo(), appVer()]).then(([i, ver]) => { const v = ver || i.version; $('#sbVerTxt').textContent = 'v' + v; $('#sbVer').title = `WOOF ${v}${i.packaged ? '' : '（開發模式）'} · 點一下看詳情`; });
$('#sbVer').onclick = () => openSettings('about');

// ---- 儲存
// auto：打字途中的自動儲存，不重畫畫面（不搶游標）、沒填完的模型先不送；不帶 auto＝新增模型商等動作後的完整儲存
async function saveSettings(opt = {}) {
  while (S.savingP) await S.savingP.catch(() => {});
  if (opt.auto && !S.dirty) return true;
  const cfg = S.cfg;
  // 新增視窗的內容等寫入成功才放進設定，失敗後可直接改好再按一次。
  const models = cfg.models.concat(opt.models || []);
  const vendors = cfg.vendors.concat(opt.vendors || []);
  const clean = (o) => { const r = {}; for (const [k, v] of Object.entries(o)) if (!k.startsWith('_') && v !== '' && v != null && !(Array.isArray(v) && !v.length)) r[k] = v; return r; };
  for (const m of models) {
    if (!m.label && !m.model) continue;   // 還沒填名稱：先不存，填了再存
    if (!m.id) m.id = uniqueId(slug(`${m.vendor}-${m.model || m.label}`) || 'model', models.filter((x) => x !== m));
    if (m.default_effort && (m.efforts || []).length && !m.efforts.includes(m.default_effort)) delete m.default_effort;
  }
  const ready = models.filter((m) => m.label || m.model).map((m) => clean({ ...m, label: m.label || m.model }));
  const sentRev = S.saveRev = (S.saveRev || 0) + 1;
  const saved = cfg.savedKeys || [];
  const rows = cfg.keys.concat(opt.keys || []).filter(k => k.key || !k._new);
  const present = new Set(rows);
  const changed = new Set(saved.filter(k => !present.has(k)).map(k => k.pool));
  for (const k of rows) if (k.key || k.label !== k.orig) changed.add(k.pool);
  // 只送改動的池。刪掉最後一把時也要送出該池的空清單。
  const batches = [...changed].map(pool => {
    const refs = rows.filter(k => k.pool === pool);
    const items = refs.map(k => ({ slot: k.slot, label: k.label || '主要', key: k.key || '' }));
    return { refs, change: { pool, version: cfg.keyVersions?.get(pool) || '', rows: items } };
  });
  clearTimeout(S.saveTimer);
  setSaveState('busy');
  const run = (async () => {
    const r = await api('POST', '/api/settings', {
      workdir: cfg.workdir, allowed_dirs: cfg.allowed_dirs, terminal_shell: cfg.terminal_shell || 'auto', image_cap_gb: cfg.image_cap_gb, default_model: cfg.default_model || '',
      api_retries: cfg.api_retries, cmd_timeout: cfg.cmd_timeout, first_timeout: cfg.first_timeout, idle_timeout: cfg.idle_timeout, retry_extra: cfg.retry_extra,
      vendors: vendors.map(clean), models: ready, aux: cfg.aux, prompts: cfg.prompts, flow: cfg.flow, redact_secrets: cfg.redact_secrets !== false,
      vision_route: cfg.vision_route === 'aux' ? 'aux' : 'native',
      ...(batches.length ? { key_changes: batches.map(b => b.change) } : {}),
    });
    for (const {refs, change} of batches) {
      cfg.keyVersions.set(change.pool, r.key_versions[change.pool]);
      refs.forEach((row, slot) => {
        const item = change.rows[slot];
        row.slot = slot;
        row.orig = item.label;
        if (!row.label && S.saveRev === sentRev) row.label = item.label;
        if (item.key) {
          row.hint = item.key.length > 12 ? item.key.slice(0, 6) + '…' + item.key.slice(-4) : '…';
          delete row.error;
          if (row.key === item.key) row.key = '';
        }
        delete row._new;
      });
    }
    cfg.savedKeys = rows;
    cfg.keys.push(...(opt.keys || []));
    cfg.vendors.push(...(opt.vendors || []));
    cfg.models.push(...(opt.models || []));
    if (opt.open) S.openVendors.add(opt.open);
    for (const m of models) if (m.id) delete m._new;
    if (r && r.dropped_aux && r.dropped_aux.length) notify('warn', '已清除失效的輔助模型指派', r.dropped_aux.join('；'));
    if (typeof r?.dropped_default === 'string') notify('warn', '已清除失效的預設模型', r.dropped_default);
    return r;
  })();
  S.savingP = run;
  try {
    await run;
  } catch (e) {
    setSaveState('err', e.message);
    if (!opt.auto) notify('error', '儲存失敗', e.message);
    return false;
  } finally { if (S.savingP === run) S.savingP = null; }
  if (S.saveRev === sentRev) S.dirty = false;
  setSaveState(S.dirty ? 'wait' : 'ok');
  // 模型選單由後端狀態和 state_changed 同步；新增視窗只等這次寫入。
  refreshState().catch(e => notify('warn', '更新模型清單失敗', e.message));
  if (!opt.auto) renderSettings();
  else if (S.setSec === 'vendors' || S.setSec === 'aux') refreshVendorHints();
  return true;
}
// 自動儲存後只更新「自動偵測記住」這類衍生資訊，不重畫輸入框
function refreshVendorHints() {}

// ------------------------------------------------------------- ChatGPT 方案（Sign in with ChatGPT）
// 登入在瀏覽器完成，授權後瀏覽器回到 WOOF 本機的 127.0.0.1 回呼；登入結束（成功、失敗、取消、逾時）後端推 chatgpt_login 事件
function cgptMins(sec) { const m = Math.floor((sec || 0) / 60); return m > 0 ? `token ${m} 分後到期（自動續期）` : 'token 使用時自動續期'; }
async function renderChatGPT() {
  const box = $('.modal #chatgptBox') || $('#chatgptBox');
  if (!box) return;
  let st;
  try { st = await api('GET', '/api/chatgpt/status'); }
  catch (e) { box.innerHTML = `<div class="errbox">讀不到 ChatGPT 登入狀態：${esc(e.message)}</div>`; return; }
  const prev = S.chatgptStatus?.active;
  const prevQ = S.chatgptStatus?.quota;
  S.chatgptStatus = st;
  const a = st.active || {};
  const q = st.quota || {};
  if ($('#paneKeys.on') && (prev?.client_id !== a.client_id || prev?.logged_in !== a.logged_in || prevQ?.logged_in !== q.logged_in)) loadPlan(true);
  const usage = `<a href="${esc(st.usage_url)}" target="_blank" rel="noopener">查看 ChatGPT 用量與上限</a>`;
  const quotaErr = q.login_error ? `<div class="errbox">上次額度授權沒完成：${esc(q.login_error)}</div>` : '';
  const quotaHtml = q.login_pending
    ? `<div class="acct-row"><span class="tag t-off">等待額度授權</span><span>在瀏覽器登入 ChatGPT 並允許 Codex 額度查詢授權。</span><span class="grow"></span><span class="btn sm" id="quotaReopen">重新開啟授權頁</span><span class="btn sm" id="quotaCancel">取消</span></div>`
    : q.logged_in
    ? `<div class="acct-row"><span class="tag t-ok">額度授權</span><span>${esc(q.email || 'ChatGPT')}${q.plan_type ? ' · ' + esc(q.plan_type) : ''} · 自動查詢 5 小時／每週額度</span><span class="grow"></span><span class="btn sm" id="quotaRelogin">重新授權</span><span class="btn sm" id="quotaLogout">中斷額度授權</span></div>`
    : `<div class="acct-row"><span class="tag t-rl">額度未連接</span><span>獨立 Codex 授權可查剩餘額度，也供啟用後的 image_generate2-GPT 生圖使用。無需安裝 Codex CLI。</span><span class="grow"></span><span class="btn sm" id="quotaLogin">連接額度授權</span></div>`;
  const bindQuota = () => {
    const b = $('#quotaLogin', box), r = $('#quotaRelogin', box);
    if (b) b.onclick = startCodexQuotaLogin;
    if (r) r.onclick = startCodexQuotaLogin;
    const ro = $('#quotaReopen', box);
    if (ro) ro.onclick = () => { const url = S.codexQuotaUrl || q.login_url; if (url) window.open(url, '_blank'); };
    const ca = $('#quotaCancel', box);
    if (ca) ca.onclick = async () => { try { await api('POST', '/api/chatgpt/quota/login/cancel'); } catch (e) { /* 已結束 */ } renderChatGPT(); };
    const lo = $('#quotaLogout', box);
    if (lo) lo.onclick = async () => {
      if (!await confirmBox('中斷額度授權', '會刪掉 WOOF 儲存的獨立額度授權 token；ChatGPT 推理登入不受影響。', { ok: '中斷', danger: true })) return;
      try { await api('POST', '/api/chatgpt/quota/logout'); toast('已中斷額度授權'); } catch (e) { toast('中斷失敗：' + e.message, 5000); }
      renderChatGPT();
    };
  };
  if (st.login_pending) {
    box.innerHTML = `<div class="acct-row"><span class="tag t-off">等待授權</span><span>在瀏覽器登入 ChatGPT 並按允許。若提示「僅供工作區成員使用」，請取消後選「新增帳號或工作區」。</span><span class="grow"></span>
        <span class="btn sm" id="cgptReopen">重新開啟授權頁</span><span class="btn sm" id="cgptCancel">取消</span></div>`;
    box.insertAdjacentHTML('beforeend', quotaHtml + quotaErr);
    $('#cgptReopen', box).onclick = () => { if (S.cgptUrl) window.open(S.cgptUrl, '_blank'); };
    $('#cgptCancel', box).onclick = async () => { try { await api('POST', '/api/chatgpt/login/cancel'); } catch (e) { /* 已結束 */ } renderChatGPT(); };
    bindQuota();
    return;
  }
  const err = st.login_error ? `<div class="errbox">上次登入沒完成：${esc(st.login_error)}</div>` : '';
  const label = (x) => `${x.email || x.name || (x.pending ? '未完成註冊' : '已登出')} · ${x.client_id.slice(-8)}`;
  const others = (st.accounts || []).filter((x) => x.client_id !== a.client_id);
  const switcher = others.length ? `<div class="acct-row"><span>其他註冊</span><select id="cgptActive"><option value="">選擇帳號或工作區</option>${others.map((x) => `<option value="${esc(x.client_id)}">${x.logged_in ? (x.limited ? '切換（額度用完）' : '切換') : x.pending ? '繼續註冊' : '重新登入'}：${esc(label(x))}</option>`).join('')}</select></div>` : '';
  const add = `<span class="btn sm" id="cgptAdd">${a.client_id ? '新增帳號或工作區' : '用 ChatGPT 登入'}</span>`;
  const note = `<div class="acct-note">同一工作區請沿用原註冊；換帳號或工作區請選「新增帳號或工作區」。登入時請允許「使用 ChatGPT 方案」。</div><div class="acct-note">目前帳號的額度用完，才會自動換到下一個已登入的帳號；新增的帳號先當備用。每個帳號各連一次額度授權，才看得到各自的剩餘額度和重置時間。</div>`;
  if (!st.logged_in) {
    const again = a.client_id ? `<span>${esc(label(a))}</span><span class="btn sm" id="cgptRelogin">${a.pending ? '繼續未完成註冊' : '重新登入'}</span>` : '';
    box.innerHTML = `<div class="acct-row"><span class="tag t-rl">尚未登入</span>${again}${add}</div>${note}${err}${switcher}`;
  } else {
    const plan = st.plan_granted ? '' : '<div class="errbox">請重新登入並允許「使用 ChatGPT 方案」。</div>';
    box.innerHTML = `<div class="acct-row"><span class="tag t-ok">已登入</span><span>${esc(label(a))}</span><span>${cgptMins(a.expires_in)}</span><span class="grow"></span>
        <span class="btn sm" id="cgptRelogin">重新登入</span>${add}<span class="btn sm" id="cgptLogout">登出</span></div>
      ${plan}${err}${switcher}${note}<div class="acct-note">${usage}</div>`;
    $('#cgptLogout', box).onclick = async () => {
      if (!await confirmBox('登出 ChatGPT', '會撤銷 WOOF 拿到的 token。WOOF 在 ChatGPT 的註冊會留著，之後重新登入沿用同一個。', { ok: '登出', danger: true })) return;
      try { await api('POST', '/api/chatgpt/logout', { client_id: a.client_id }); toast('已登出 ChatGPT'); }
      catch (e) { toast('登出失敗：' + e.message, 5000); }
      renderChatGPT();
    };
  }
  box.insertAdjacentHTML('beforeend', quotaHtml + quotaErr);
  bindQuota();
  $('#cgptAdd', box).onclick = () => startChatGPTLogin('');
  if (a.client_id) $('#cgptRelogin', box).onclick = () => startChatGPTLogin(a.client_id);
  const sel = $('#cgptActive', box);
  if (sel) sel.onchange = async () => {
    if (!sel.value) return;
    const selected = others.find((x) => x.client_id === sel.value);
    if (selected && !selected.logged_in) return startChatGPTLogin(selected.client_id);
    try { await api('POST', '/api/chatgpt/active', { client_id: sel.value }); } catch (e) { toast('切換失敗：' + e.message, 5000); }
    renderChatGPT();
  };
}
async function startChatGPTLogin(clientId) {
  let r;
  try { r = await api('POST', '/api/chatgpt/login/start', { client_id: clientId || '' }); }
  catch (e) { toast('無法開始登入：' + e.message, 6000); return; }
  S.cgptUrl = r.url;
  try { window.open(r.url, '_blank'); } catch (e) { toast('無法開啟瀏覽器'); }
  renderChatGPT();
}
async function startCodexQuotaLogin() {
  let r;
  try { r = await api('POST', '/api/chatgpt/quota/login/start'); }
  catch (e) { toast('無法開始額度授權：' + e.message, 6000); return; }
  S.codexQuotaUrl = r.url;
  try { window.open(r.url, '_blank'); } catch (e) { toast('無法開啟瀏覽器'); }
  if ($('#chatgptBox')) renderChatGPT();
  if ($('#paneKeys.on')) loadPlan(true);
}

// ------------------------------------------------------------------ 視窗按鈕
if (D) {
  $$('[data-win]').forEach((b) => (b.onclick = () => D.win(b.dataset.win)));
  D.onWinState((s) => ($('[data-win="max"]').innerHTML = s === 'max' ? '&#xE923;' : '&#xE922;'));
  D.onBackendExit((c) => { toast(`後端意外結束（exit ${c}），請重開 WOOF`, 10000); });
} else {
  $('.wc').style.display = 'none';
}

// ------------------------------------------------------------------ 啟動
(async () => {
  loginRestore();
  try {
    await refreshState();
    await loadSessions();
    restoreTabs();
    const cur0 = tab();
    if (!cur0.page && !input.value) { input.value = cur0.text || ''; autosize(); }
    if (cur0.sid) await showTab(S.tab);
    else { showView('chat'); renderAll(); renderChat(true); }
    loadWorkdir();
    refreshTasks();
    loadCtxCap();
    loadDefaultPerm();
    if (S.vendors.some((v) => v.auth === 'chatgpt_plan')) api('GET', '/api/chatgpt/status').then((st) => { S.chatgptStatus = st; }).catch(() => {});
  } catch (e) {
    $('#chat').innerHTML = `<div class="msg"><div class="errbox">無法連到後端：${esc(e.message)}</div></div>`;
  }
  connect();
})();

// ask_user 卡片現在畫在對話串裡（見 renderChat），事件一併掛在對話區
function askClick(e) {
  const o = e.target.closest('[data-ask]');
  if (o) { answerAsk(o.dataset.ask, o.dataset.val); return true; }
  const s = e.target.closest('[data-asksend]');
  if (s) {
    const id = s.dataset.asksend; const el = $(`[data-askin="${id}"]`); const v = el ? el.value.trim() : '';
    // 空白按送出＝略過這一題，不是當成沒按
    answerAsk(id, v || ASK_SKIP, !v);
    return true;
  }
  const pk = e.target.closest('[data-askpick]');
  if (pk) { askMultiPick(pk); return true; }
  const ms = e.target.closest('[data-askmsend]');
  if (ms) { askMultiSend(ms.dataset.askmsend); return true; }
  const k = e.target.closest('[data-askskip]');
  if (k) { const id = k.dataset.askskip; answerAsk(id, askIsMulti(S.asks[id]) ? {} : ASK_SKIP, true); return true; }
  return false;
}
$('#taskBar').addEventListener('click', askClick);
$('#chat').addEventListener('click', askClick);
$('#chat').addEventListener('keydown', (e) => {
  const el = e.target.closest && e.target.closest('[data-askin]');
  if (!el || e.key !== 'Enter' || e.isComposing) return;
  e.preventDefault();
  const k = el.dataset.askin;
  if (k.includes('|')) {   // 多題卡片：Enter 跳下一題，最後一題（或 Ctrl+Enter）送出
    const all = [...el.closest('.askmulti').querySelectorAll('[data-askin]')];
    const nx = all[all.indexOf(el) + 1];
    if (nx && !e.ctrlKey) nx.focus(); else askMultiSend(k.split('|')[0]);
    return;
  }
  const v = el.value.trim();
  if (v) answerAsk(k, v);
});
$('#chat').addEventListener('input', (e) => {
  const el = e.target.closest && e.target.closest('[data-askin]'); if (!el) return;
  askTouch(el.dataset.askin);
  const k = el.dataset.askin;
  if (k.includes('|')) {
    S.askDraft[k] = el.value;
    const [id, qid] = k.split('|'), a = S.asks[id], q = a && a.questions.find((x) => x.qid === qid);
    if (q && !q.multi && el.value.trim() && (S.askSel[id] || {})[qid]) {   // 單選打了字就以打的為準，選項取消
      S.askSel[id][qid] = null;
      for (const b of el.parentElement.querySelectorAll('[data-askpick]')) b.classList.remove('on');
    }
    askMultiCount(id);
  }
});
for (const t of ['focusin', 'pointerdown']) $('#chat').addEventListener(t, (e) => { const el = e.target.closest && e.target.closest('[data-askin]'); if (el) askHold(el.dataset.askin); });

i18nApply();   // 介面語言：開啟時套用一次，之後新出現的畫面由 MutationObserver 接手


// ---- 對話群組：分類、拖曳、改名、刪除（刪群組連對話一起刪會問兩次）
function syncGrpMenu() {
  const m = $('#grpMenu');
  if (!m || !m.dataset.gid) return;
  const g = grpById(m.dataset.gid);
  if (!g) { closePops(); return; }
  m.innerHTML = `<div class="mi" data-gact="rename">${ico('edit')}<span>改名</span></div>`
    + `<div class="mi danger" data-gact="del">${ico('trash')}<span>刪除群組…</span></div>`;
}

function openGrpMenu(anchor) {
  const gid = anchor.dataset.gmenu;
  const g = grpById(gid);
  if (!g) return;
  let m = $('#grpMenu');
  if (!m) { m = document.createElement('div'); m.id = 'grpMenu'; m.className = 'pop'; document.body.appendChild(m); }
  if (m.classList.contains('on') && m.dataset.gid === gid) { closePops(); return; }
  closePops();
  m.dataset.gid = gid;
  m.classList.add('on');
  syncGrpMenu();
  const a = (anchor.closest('.ghead') || anchor).getBoundingClientRect();
  m.style.position = 'fixed';
  m.style.width = '152px';
  m.style.left = Math.round(Math.max(8, a.right - 152)) + 'px';
  m.style.top = Math.round(a.bottom + 4) + 'px';
  m.style.bottom = 'auto';
}

async function newGroup() {
  const name = await promptBox('新增群組', '群組名稱（之後可以改）', '', { ok: '建立' });
  if (!name || !name.trim()) return;
  try { await api('POST', '/api/groups', { name: name.trim().slice(0, 40) }); await loadGroups(); }
  catch (e) { notify('error', '建立群組失敗', e.message); }
}

async function renameGroup(gid) {
  const g = grpById(gid);
  if (!g) return;
  const name = await promptBox('群組改名', '群組名稱', g.name, { ok: '儲存' });
  if (!name || !name.trim() || name.trim() === g.name) return;
  try { await api('PATCH', `/api/groups/${gid}`, { name: name.trim().slice(0, 40) }); await loadGroups(); }
  catch (e) { notify('error', '改名失敗', e.message); }
}

async function deleteGroupFlow(gid) {
  const g = grpById(gid);
  if (!g) return;
  const members = S.sessions.filter((s) => s.grp === gid);
  const n = members.length;
  const first = await confirmBox(`刪除群組「${g.name}」？`,
    n ? `這個群組裡有 ${n} 個對話。下一步會再問一次，要不要連對話一起刪掉。`
      : '這是空群組，刪掉不會影響任何對話。', { ok: '下一步' });
  if (!first) return;
  let withSessions = false;
  if (n) {
    withSessions = !!(await confirmBox(`「${g.name}」裡的 ${n} 個對話要一起刪掉嗎？`,
      '選「連對話一起刪掉」＝這些對話永久消失，救不回來。選「只刪群組」＝對話留著，回到未分組。',
      { ok: '連對話一起刪掉', cancel: '只刪群組', danger: true }));
  }
  try {
    if (withSessions && lockedIn(members.map((s) => s.id))) return;
    await api('DELETE', `/api/groups/${gid}?sessions=${withSessions ? 1 : 0}`);
    await loadSessions();
    if (S.sid && !S.sessions.some((s) => s.id === S.sid)) newSession();
    if (S.split && !S.sessions.some((s) => s.id === S.split)) closeSplit();
    if (withSessions) notify('ok', '群組與對話已刪除', `「${g.name}」和 ${n} 個對話都刪了。`);
    else if (n) notify('ok', '群組已刪除', `「${g.name}」刪了，${n} 個對話回到未分組。`);
    else notify('ok', '群組已刪除', '空群組已刪除。');
  } catch (e) { notify('error', '刪除群組失敗', e.message); }
}

async function toggleGroup(gid) {
  const g = grpById(gid);
  if (!g) return;
  g.collapsed = !g.collapsed;
  renderSessions();
  try { await api('PATCH', `/api/groups/${gid}`, { collapsed: g.collapsed }); } catch {}
}

function moveSessionToGroup(sid, gid) {
  const s = S.sessions.find((x) => x.id === sid);
  if (!s) return;
  if (s.parent) {
    // 子代理拖出來：拆成獨立對話，順便放進目標群組
    const before = { parent: s.parent, grp: s.grp };
    s.parent = ''; s.grp = gid;
    renderSessions();
    api('PATCH', `/api/sessions/${sid}`, { parent: '', grp: gid })
      .then(() => { loadGroups(); notify('ok', '已拆成獨立對話', s.title || ''); })
      .catch((e) => { Object.assign(s, before); renderSessions(); notify('error', '拆不出來', e.message); });
    return;
  }
  if ((s.grp || '') === gid) return;
  const before = s.grp || '';
  s.grp = gid;
  renderSessions();
  api('PATCH', `/api/sessions/${sid}`, { grp: gid })
    .then(() => loadGroups())
    .catch((e) => { s.grp = before; renderSessions(); notify('error', '搬到群組失敗', e.message); });
}

(function initGroupsUI() {
  const list = $('#sessionList');
  if (!list || !$('#grpNew')) return;
  $('#grpNew').addEventListener('click', newGroup);

  list.addEventListener('click', (e) => {
    const gm = e.target.closest('[data-gmenu]');
    if (gm) { e.preventDefault(); e.stopPropagation(); openGrpMenu(gm); return; }
    const head = e.target.closest('.ghead');
    if (head && head.dataset.gid) { e.stopPropagation(); toggleGroup(head.dataset.gid); }
  }, true);

  document.addEventListener('click', (e) => {
    const item = e.target.closest('#grpMenu [data-gact]');
    if (item) {
      const gid = $('#grpMenu').dataset.gid;
      const act = item.dataset.gact;
      closePops();
      if (act === 'rename') renameGroup(gid); else deleteGroupFlow(gid);
    }
  }, true);

  list.addEventListener('dragstart', (e) => {
    const it = e.target.closest('.item[data-sid]');
    if (!it) return;
    S.drag = it.dataset.sid;
    it.classList.add('dragging');
    try { e.dataTransfer.setData('text/plain', it.dataset.sid); e.dataTransfer.effectAllowed = 'move'; } catch {}
  });

  const clearDrop = () => list.querySelectorAll('[data-drop].drop').forEach((x) => x.classList.remove('drop'));
  list.addEventListener('dragend', () => {
    S.drag = null;
    clearDrop();
    list.querySelectorAll('.item.dragging').forEach((x) => x.classList.remove('dragging'));
  });
  list.addEventListener('dragover', (e) => {
    const t = e.target.closest('[data-drop]');
    if (!t || !S.drag) return;
    e.preventDefault();
    try { e.dataTransfer.dropEffect = 'move'; } catch {}
    clearDrop();
    t.classList.add('drop');
  });
  list.addEventListener('dragleave', (e) => {
    const t = e.target.closest('[data-drop]');
    if (t && !t.contains(e.relatedTarget)) t.classList.remove('drop');
  });
  list.addEventListener('drop', (e) => {
    const t = e.target.closest('[data-drop]');
    if (!t || !S.drag) return;
    e.preventDefault();
    const sid = S.drag;
    S.drag = null;
    clearDrop();
    const gid = t.dataset.drop || '';
    const g = gid && grpById(gid);
    if (g && g.collapsed) { g.collapsed = false; renderSessions(); }
    moveSessionToGroup(sid, gid);
  });
})();

// 並排視窗的關閉鈕（在 #paneB 裡，不歸分頁列管）
document.addEventListener('click', (e) => {
  if (e.target.closest('[data-splitclose]')) closeSplit();
}, true);

// 第二個畫面：載入後直接打開網址帶的那個對話
if (PANE2) {
  const sid2 = new URLSearchParams(location.search).get('sid') || '';
  const go2 = () => { if (sid2) openSession(sid2).catch(() => {}); };
  if (document.readyState === 'complete') setTimeout(go2, 400);
  else window.addEventListener('load', () => setTimeout(go2, 400));
}

// ---- 寵物：側邊自己的對話窗（訊息、提示詞、壓縮都跟主對話分開）
// 版面由上而下：對話紀錄 → 頭頂泡泡（他最新的一則）→ 他 → 一顆模型建議 → 固定回覆 → 輸入框
// 雙方都能對對方的訊息按表情；他一次可以連發幾則，前端一則一則冒出來。
const PET = { cfg: null, st: { face: 'happy', say: '', mood: '', at: 0 }, hist: [], older: [], more: true, stick: true, faces: [],
  busy: false, model: '', label: '', lastPetId: '', reveal: null, revealTimer: 0 };

document.addEventListener('input', (e) => {
  if (e.target && e.target.id === 'petIn') petGrow();
});
function petSprite(face) {
  const ch = (PET.st && PET.st.char) || (PET.cfg && PET.cfg.char) || 'dog';
  return `${BASE}/api/pet/sprite/${encodeURIComponent(face || 'happy')}?char=${encodeURIComponent(ch)}&token=${encodeURIComponent(TOKEN)}`;
}
function petReacts() {
  return (PET.st && PET.st.reacts) || ['❤️', '😂', '🥺', '👍', '😮', '🔥', '😴'];
}
function petLines(m) {
  return String((m && m.text) || '').split('\n').map((x) => x.trim()).filter(Boolean);
}
// 最後一則是他講的 → 放泡泡；其餘放紀錄
// 後端每次只回最近 40 則：新的一批進來時，被擠出去的舊的留在 PET.older，往上捲才看得到
function petSetHist(h) {
  const ids = new Set(h.map((m) => m.id).filter(Boolean));
  const have = new Set(PET.older.map((m) => m.id));
  const gone = PET.hist.filter((m) => m.id && !ids.has(m.id) && !have.has(m.id));
  if (gone.length) PET.older = PET.older.concat(gone);
  PET.hist = h;
}
// 捲到紀錄頂端：跟後端要更早的（含壓縮掉、他已經不記得原文的），補在上面且畫面不跳
async function petLoadOlder() {
  if (PET.oldBusy || PET.more === false) return;
  const all = [...PET.older, ...PET.hist];
  const first = all.find((m) => m.id);
  if (!first) return;
  PET.oldBusy = true;
  try {
    const d = await api('GET', `/api/pet/history?before=${encodeURIComponent(first.id)}&limit=60`);
    const have = new Set(all.map((m) => m.id));
    const add = (d.items || []).filter((m) => m.id && !have.has(m.id));
    PET.more = !!d.more && add.length > 0;
    if (add.length) {
      const h = $('#petHist');
      const fromBottom = h.scrollHeight - h.scrollTop;
      PET.older = add.concat(PET.older);
      petPaintHist();
      h.scrollTop = h.scrollHeight - fromBottom;
    }
  } catch {} finally { PET.oldBusy = false; }
}
function petSplit() {
  const list = [...PET.older, ...PET.hist];
  const last = list[list.length - 1];
  if (last && last.role === 'pet' && petLines(last).length) return { rows: list.slice(0, -1), top: last };
  return { rows: list, top: null };
}
// 新的一則：第一句馬上出現，後面的照字數一句一句冒（像真人連發）
function petMaybeReveal(animate) {
  const lastPet = [...PET.hist].reverse().find((m) => m.role === 'pet');
  const id = lastPet ? lastPet.id : '';
  if (!id || id === PET.lastPetId) return;
  PET.lastPetId = id;
  clearTimeout(PET.revealTimer);
  const lines = petLines(lastPet);
  if (!animate || lines.length < 2) { PET.reveal = null; return; }
  PET.reveal = { id, shown: 1 };
  const step = () => {
    if (!PET.reveal || PET.reveal.id !== id) return;
    PET.reveal.shown += 1;
    if (PET.reveal.shown >= lines.length) PET.reveal = null;
    petPaintStage();
    if (PET.reveal) PET.revealTimer = setTimeout(step, 450 + Math.min(lines[PET.reveal.shown].length * 45, 1200));
  };
  PET.revealTimer = setTimeout(step, 450 + Math.min(lines[1].length * 45, 1200));
}

const PET_DOTS = '<span class="dots"><i></i><i></i><i></i></span>';
function petRx(m) {
  // 訊息下面那顆小表情：使用者訊息顯示他按的，他的訊息顯示你按的
  if (m.role === 'pet') {
    return m.ureact ? `<button class="rx mine" data-pet="unrx" data-mid="${esc(m.id || '')}" title="收回">${esc(m.ureact)}</button>` : '';
  }
  return m.react ? `<span class="rx">${esc(m.react)}</span>` : '';
}
function petPokeLabel(m) {
  const pname = (PET.st && PET.st.name) || '沃夫';
  const n = Number((String(m.text || '').match(/(\d+)\s*下/) || [])[1] || 1);
  if (uiLang() === 'en') return n > 1 ? `You patted ${pname} ${n} times` : `You patted ${pname}`;
  return n > 1 ? `你摸了${pname} ${n} 下` : `你摸了摸${pname}`;
}
function petRow(m) {
  if (m.role !== 'pet' && m.kind === 'poke') return `<div class="pnote">${esc(petPokeLabel(m))}</div>`;
  // 遊戲裡你做了什麼（例如五子棋「我下 H8」），一行小字
  if (m.role !== 'pet' && m.kind === 'game') return `<div class="pnote pgame">${esc(String(m.text || '').replace(/^（五子棋）/, '五子棋 · '))}</div>`;
  if (m.role !== 'pet') {
    return `<div class="pmsg u">${petAttHtml(m)}${m.text ? `<div class="petline">${esc(m.text)}</div>` : ''}${petRx(m)}</div>`;
  }
  const lines = petLines(m);
  if (!lines.length) return '';
  return `<div class="pmsg p" data-mid="${esc(m.id || '')}">${lines.map((x) => `<div class="petline">${esc(x)}</div>`).join('')}`
    + (m.old ? '' : `<span class="rxadd" data-pet="rxpick" data-mid="${esc(m.id || '')}" title="按表情">☺</span>`) + `${petRx(m)}</div>`;
}
// 跟通訊軟體一樣：隔了一段時間才有下一則，就在中間標時間（看得出他是隔多久自己找你的）
function petWhen(t) {
  const d = new Date(t * 1000), now = new Date();
  const hm = `${d.getHours()}:${String(d.getMinutes()).padStart(2, '0')}`;
  if (d.toDateString() === now.toDateString()) return hm;
  const y = new Date(now); y.setDate(now.getDate() - 1);
  if (d.toDateString() === y.toDateString()) return `昨天 ${hm}`;
  return `${d.getMonth() + 1}/${d.getDate()} ${hm}`;
}
function petRows(rows) {
  let prev = 0, wasOld = false;
  return rows.map((m) => {
    const cut = wasOld && !m.old ? '<div class="pnote pcut">以上已壓縮成記憶，他不記得原文了</div>' : '';
    wasOld = !!m.old;
    const at = Number(m.at) || 0;
    const gap = at && (!prev || at - prev > 30 * 60) ? `<div class="pnote ptime">${esc(petWhen(at))}${m.kind === 'nudge' ? ' · 他主動找你' : ''}</div>` : '';
    if (at) prev = at;
    return cut + gap + petRow(m);
  }).join('');
}
function petPara(x) {
  const aside = /^[（(].*[）)]$/.test(x);
  return `<p${aside ? ' class="aside"' : ''}>${esc(x)}</p>`;
}
function petPaintStage() {
  const img = $('#petImg');
  if (!img) return;
  const src = petSprite(PET.st && PET.st.face);
  if (img.getAttribute('src') !== src) img.src = src;
  const mood = $('#petMood');
  if (mood) mood.textContent = (PET.st && PET.st.mood) || '';
  const bub = $('#petBub');
  if (!bub) return;
  const { top } = petSplit();
  let html = '';
  let size = 0;
  if (PET.busy) {
    html = `<div class="pmsg p top"><div class="bub typing">${PET_DOTS}</div></div>`;
  } else if (top) {
    const lines = petLines(top);
    const n = PET.reveal && PET.reveal.id === top.id ? PET.reveal.shown : lines.length;
    const shown = lines.slice(0, n);
    size = shown.join('').length;
    const multi = shown.length > 1 || size > 22;
    html = `<div class="pmsg p top" data-mid="${esc(top.id || '')}"><div class="bub${multi ? ' multi' : ''}">`
      + shown.map(petPara).join('') + (n < lines.length ? `<p class="more">${PET_DOTS}</p>` : '') + '</div>'
      + `<span class="rxadd" data-pet="rxpick" data-mid="${esc(top.id || '')}" title="按表情">☺</span>${petRx(top)}</div>`;
  }
  bub.innerHTML = html;
  bub.classList.toggle('on', !!html);
  // 他講很長時，圖縮小讓位給泡泡；泡泡本身有最大高度，超過就在裡面捲
  const wrap = bub.closest('.petwrap');
  if (wrap) wrap.classList.toggle('long', size > 70);
  const b = bub.querySelector('.bub');
  if (b) b.scrollTop = b.scrollHeight;
}
function petPaint() {
  if (!$('#petImg')) return;
  const pname = (PET.st && PET.st.name) || '沃夫';
  const nm = $('#petName');
  if (nm) nm.textContent = pname;
  const inp = $('#petIn');
  if (inp) inp.placeholder = uiLang() === 'en' ? `Talk to ${pname}…` : `跟${pname}說話…`;
  const sb = $('#petSug');
  if (sb) {
    const sug = PET.busy ? [] : ((PET.st && PET.st.sug) || []).slice(0, 1);
    const quick = (PET.cfg && PET.cfg.quick) || [];
    sb.innerHTML = (sug.length
      ? `<button class="sugbtn one" data-pet="sug" data-say="${esc(sug[0])}">${esc(sug[0])}</button>` : '')
      + (quick.length
        ? `<div class="sugrow">${quick.map((x) => `<button class="sugbtn fix" data-pet="sug" data-say="${esc(x)}">${esc(x)}</button>`).join('')}</div>`
        : '');
  }
  const h = petPaintHist();
  const pm = $('#petMode');
  if (pm) {
    const k = petMode();
    pm.textContent = PET_MODES[k].label + (PET.cfg && PET.cfg.on === false ? ' · 不主動' : '');
    pm.className = `petmode m-${k}${PET.cfg && PET.cfg.on === false ? ' quiet' : ''}`;
    pm.title = `${PET_MODES[k].label}模式：${PET_MODES[k].desc}（點一下切換）`;
  }
  petPaintStage();
  // 泡泡、建議鈕的高度會把紀錄區擠小：畫完上面再捲到底，最後一則才不會被泡泡蓋住
  // 你往上翻舊紀錄時（stick=false）不拉回底部；自己送出訊息會恢復黏底
  if (h && PET.stick !== false) { h.scrollTop = h.scrollHeight; requestAnimationFrame(() => { h.scrollTop = h.scrollHeight; }); }
}
function petPaintHist() {
  const h = $('#petHist');
  if (!h) return null;
  const { rows, top } = petSplit();
  h.innerHTML = rows.length || top || PET.busy
    ? (PET.more !== false && PET.older.length + PET.hist.length >= 40 ? '<div class="pnote pmore">往上捲載入更早的紀錄</div>' : '') + petRows(rows)
    : (PET.cfg && PET.cfg.on === false
      ? '<div class="pethint">主動說話關著：他不會自己開口。<br>想找他，直接打字或摸摸他就好。</div>'
      : `<div class="pethint">${esc(PET_MODES[petMode()].hint)}<br>想找他說話，直接打字就好。</div>`);
  return h;
}

// 紀錄區黏在底部：只有使用者自己捲（滾輪、拖捲軸、按鍵）才算離開底部；
// 程式捲動、面板隱藏（display:none 會把捲動歸零）、圖片晚載入都不算。面板或視窗重新顯示時回到底部
(function petHistStick() {
  const h = $('#petHist'); if (!h || !window.ResizeObserver) return;
  let stick = true, userAt = 0, lastH = h.clientHeight;
  const toEnd = () => { h.scrollTop = h.scrollHeight; };
  const mark = () => { userAt = Date.now(); };
  ['wheel', 'touchmove', 'pointerdown', 'keydown'].forEach((t) => h.addEventListener(t, mark, { passive: true }));
  h.addEventListener('scroll', () => {
    if (!h.clientHeight || Date.now() - userAt > 800) return;
    stick = h.scrollHeight - h.scrollTop - h.clientHeight < 24;
    PET.stick = stick;
    if (h.scrollTop < 80) petLoadOlder();
  }, { passive: true });
  new ResizeObserver(() => {
    const shown = !lastH && h.clientHeight;
    lastH = h.clientHeight;
    if (!h.clientHeight) return;
    if (shown) stick = PET.stick = true;
    if (stick) { toEnd(); requestAnimationFrame(toEnd); }
  }).observe(h);
  // 紀錄裡的圖片、字型晚載入會把內容撐高，但紀錄區本身大小沒變，ResizeObserver 不會觸發
  h.addEventListener('load', () => { if (stick) toEnd(); }, true);
  document.addEventListener('visibilitychange', () => { if (!document.hidden && stick) requestAnimationFrame(toEnd); });
  window.addEventListener('focus', () => { if (stick) requestAnimationFrame(toEnd); });
})();
async function petLoad() {
  try {
    const d = await api('GET', '/api/pet');
    PET.cfg = d.cfg; PET.st = d.state || PET.st; PET.faces = d.faces || [];
    PET.model = d.model; PET.label = d.label; PET.hist = d.history || []; PET.older = []; PET.more = true;
    PET.chars = d.chars || [];
    petMaybeReveal(false);
    petPaint();
  } catch (e) { /* 後端還沒好就算了，下次再讀 */ }
}

function petEvent(p, hist) {
  if (!p) return;
  PET.st = p;
  if (Array.isArray(hist) && !PET.busy) { petSetHist(hist); petMaybeReveal(true); }
  petPaint();
}

// 寵物輸入框右邊的表情：點了插進游標位置，可以接著打字，按送出才送
const EMOJI = ['😀', '😂', '🤣', '😊', '🥰', '😍', '😘', '😎', '🤔', '😅', '😭', '🥺', '😡', '😤', '😴', '🤯',
  '😱', '😇', '🤗', '😏', '😬', '🙄', '😋', '🫠', '👍', '👎', '👏', '🙏', '💪', '👌', '✌️', '🤝',
  '👀', '🙈', '❤️', '💔', '🔥', '✨', '🎉', '💯', '⭐', '💤', '💩', '🐶', '🐱', '🐟', '🍕', '🍰',
  '☕', '🍺', '🎮', '🌙', '☀️', '🍀', '🌧️', '🎁'];
function emoPick(btn) {
  const old = $('.emopop');
  if (old) { old.remove(); btn.classList.remove('on'); return; }
  const inp = $('#petIn');
  // 先記住游標位置：點表情時輸入框會失去焦點
  let a = inp.selectionStart ?? inp.value.length, z = inp.selectionEnd ?? a;
  const m = document.createElement('div');
  m.className = 'emopop';
  m.innerHTML = EMOJI.map((e) => `<b data-emo="${e}">${e}</b>`).join('');
  document.body.appendChild(m);
  const r = btn.getBoundingClientRect(), w = m.offsetWidth, h = m.offsetHeight;
  m.style.left = `${Math.max(8, Math.min(r.right - w, innerWidth - w - 8))}px`;
  m.style.top = `${Math.max(8, r.top - h - 6)}px`;
  btn.classList.add('on');
  const close = (ev) => {
    if (ev && (m.contains(ev.target) || btn.contains(ev.target))) return;
    m.remove(); btn.classList.remove('on');
    document.removeEventListener('mousedown', close, true); document.removeEventListener('keydown', onKey, true);
  };
  const onKey = (ev) => { if (ev.key === 'Escape') { ev.stopPropagation(); close(); inp.focus(); } };
  m.addEventListener('mousedown', (ev) => ev.preventDefault());   // 不搶輸入框的焦點
  m.addEventListener('click', (ev) => {
    const e = ev.target.closest('[data-emo]'); if (!e) return;
    const v = inp.value;
    inp.value = v.slice(0, a) + e.dataset.emo + v.slice(z);
    a = z = a + e.dataset.emo.length;
    inp.focus(); inp.setSelectionRange(a, a);
    inp.dispatchEvent(new Event('input', { bubbles: true }));
  });
  setTimeout(() => { document.addEventListener('mousedown', close, true); document.addEventListener('keydown', onKey, true); }, 0);
}

function petGrow() {
  const inp = $('#petIn');
  if (!inp) return;
  inp.style.height = 'auto';
  inp.style.height = `${Math.max(32, Math.min((inp.scrollHeight || 30) + 2, 120))}px`;
  inp.style.overflowY = inp.scrollHeight > 120 ? 'auto' : 'hidden';
}

// ---- 丟給寵物的圖片、文件：按 ＋、拖進寵物欄、在輸入框貼上
PET.att = [];
function petAddFiles(files) {
  for (const f of files || []) {
    if (PET.att.length >= 6) { toast('一次最多丟 6 個'); break; }
    if (f.size > FILE_MAX) { toast(`${f.name} 太大（${fmtBytes(f.size)}），上限 ${fmtBytes(FILE_MAX)}`); continue; }
    const r = new FileReader();
    r.onload = () => {
      const url = String(r.result);
      PET.att.push({ name: f.name || (f.type.startsWith('image/') ? '貼上的圖片.png' : '檔案'), media_type: f.type || 'application/octet-stream',
                     bytes: f.size, data: url.split(',')[1], preview: f.type.startsWith('image/') ? url : '' });
      petPaintAtt();
    };
    r.readAsDataURL(f);
  }
}
function petPaintAtt() {
  const box = $('#petAtts');
  if (!box) return;
  box.innerHTML = PET.att.map((a, i) => a.preview
    ? `<div class="pa img"><img src="${a.preview}" alt=""><span data-pet="attx" data-i="${i}" title="拿掉">×</span></div>`
    : `<div class="pa doc"><b>${esc(a.name)}</b><small>${esc(fmtBytes(a.bytes))}</small><span data-pet="attx" data-i="${i}" title="拿掉">×</span></div>`).join('');
  box.classList.toggle('on', PET.att.length > 0);
}
function petAttHtml(m) {
  const at = m.att || [];
  if (!at.length) return '';
  return `<div class="patt">${at.map((a) => a.kind === 'image' || a.preview
    ? `<img src="${a.preview || fileUrl(a.path)}" alt="" data-pet="attimg" title="${esc(a.name || '')}（點一下看大圖）">`
    : `<span class="pdoc" data-pet="attdoc" data-path="${esc(a.path || '')}" title="${esc((a.read === false ? '這種格式他讀不到內容 · ' : '') + '點一下打開')}">📄 ${esc(a.name || '檔案')}</span>`).join('')}</div>`;
}
$('#petAttIn').onchange = (e) => { petAddFiles(e.target.files); e.target.value = ''; };
// 寵物輸入框的草稿也記在本機，重開還在
{
  const pi = $('#petIn');
  const saved = localStorage.getItem('woof.petDraft');
  if (saved && !pi.value) { pi.value = saved; requestAnimationFrame(() => { try { petGrow(); } catch {} }); }
  const put = () => { if (pi.value.trim()) localStorage.setItem('woof.petDraft', pi.value); else localStorage.removeItem('woof.petDraft'); };
  pi.addEventListener('input', put);
}
$('#petIn').addEventListener('paste', (e) => {
  const fs = [...(e.clipboardData && e.clipboardData.files || [])];
  if (fs.length) { e.preventDefault(); petAddFiles(fs); }
});
// 拖進寵物欄的檔案給寵物，不要讓主輸入框也亮起「放這裡」（主視窗的 drag 樣式靠 document 的 drop 才拿掉）
['dragenter', 'dragover'].forEach((t) => $('#panePet').addEventListener(t, (e) => {
  if (![...(e.dataTransfer && e.dataTransfer.types || [])].includes('Files')) return;
  e.preventDefault(); e.stopPropagation();
  $('#panePet').classList.add('drop'); $('#cbox').classList.remove('drag');
}));
$('#panePet').addEventListener('dragleave', (e) => { if (!$('#panePet').contains(e.relatedTarget)) $('#panePet').classList.remove('drop'); });
$('#panePet').addEventListener('drop', (e) => {
  $('#panePet').classList.remove('drop'); $('#cbox').classList.remove('drag');
  if (!(e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length)) return;
  e.preventDefault(); e.stopPropagation();
  petAddFiles(e.dataTransfer.files);
});

async function petSay(forced) {
  const inp = $('#petIn');
  if (!inp || PET.busy) return;
  const text = String(forced || inp.value).trim();
  const att = forced ? [] : PET.att.slice();
  if (!text && !att.length) return;
  petRxClose();
  PET.busy = true; inp.value = ''; petGrow(); localStorage.removeItem('woof.petDraft');
  if (att.length) { PET.att = []; petPaintAtt(); }
  PET.stick = true;
  PET.hist.push({ role: 'user', text, id: '', att: att.map((a) => ({ name: a.name, preview: a.preview, kind: a.preview ? 'image' : 'file' })) });
  petPaint();
  try {
    const d = await api('POST', '/api/pet/say', { text, session_id: S.sid || '',
      att: att.map((a) => ({ name: a.name, media_type: a.media_type, data: a.data })) });
    PET.st = d; petSetHist(d.history || PET.hist);
    PET.busy = false;
    petMaybeReveal(true);
    petPaint();
  } catch (e) {
    PET.hist.pop();
    PET.busy = false;
    if (att.length) { PET.att = att.concat(PET.att); petPaintAtt(); }
    petPaint();
    notify('error', '他沒聽到', e.message);
    inp.value = text; if (!forced) localStorage.setItem('woof.petDraft', text);
  } finally {
    PET.busy = false; petGrow();
    // 只在焦點還留在寵物欄（按了送出鈕、建議句）或沒停在任何地方時拉回寵物輸入框；已經去別的輸入框打字就不搶
    const ae = document.activeElement;
    if (ae !== inp && (!ae || ae === document.body || ae.closest('#panePet'))) inp.focus();
  }
}

async function petReact(mid, emoji) {
  if (!mid) return;
  petRxClose();
  // 先畫上去，不等伺服器
  const m = PET.hist.find((x) => x.id === mid);
  const before = m ? m.ureact : undefined;
  if (m) m.ureact = m.ureact === emoji ? '' : emoji;
  petPaint();
  try {
    const d = await api('POST', '/api/pet/react', { id: mid, emoji });
    PET.st = d.state || PET.st; petSetHist(d.history || PET.hist);
    petPaint();
  } catch (e) {
    if (m) m.ureact = before;
    petPaint();
    notify('error', '沒按到', e.message);
  }
}

function petRxClose() {
  const old = $('#petRxPick');
  if (old) old.remove();
}
function petRxPick(anchor, mid) {
  const old = $('#petRxPick');
  if (old) { const same = old.dataset.mid === mid; old.remove(); if (same) return; }
  const m = PET.hist.find((x) => x.id === mid);
  const cur = m ? m.ureact : '';
  const box = document.createElement('div');
  box.id = 'petRxPick';
  box.dataset.mid = mid;
  box.innerHTML = petReacts().map((e) => `<span class="${e === cur ? 'on' : ''}" data-e="${esc(e)}">${esc(e)}</span>`).join('');
  document.body.appendChild(box);
  const r = anchor.getBoundingClientRect();
  const w = box.offsetWidth;
  const pane = $('#panePet').getBoundingClientRect();
  box.style.left = `${Math.max(pane.left + 6, Math.min(r.left - w / 2, pane.right - w - 6))}px`;
  box.style.top = `${Math.max(8, r.top - box.offsetHeight - 6)}px`;
  box.addEventListener('click', (ev) => {
    const it = ev.target.closest('[data-e]');
    if (it) petReact(mid, it.dataset.e);
  });
  const close = (ev) => {
    if (ev && (box.contains(ev.target) || anchor.contains(ev.target))) return;
    petRxClose();
    document.removeEventListener('mousedown', close, true);
    document.removeEventListener('keydown', onKey, true);
  };
  const onKey = (ev) => { if (ev.key === 'Escape') close(); };
  setTimeout(() => {
    document.addEventListener('mousedown', close, true);
    document.addEventListener('keydown', onKey, true);
  }, 0);
}

// 點他的圖＝摸頭：先動一下給回饋，連點會合併成「摸了 n 下」，停手 0.7 秒後才送
const PET_BOOP = { n: 0, t: 0 };
function petBoop() {
  const img = $('#petImg');
  if (!img || PET.busy) return;
  img.classList.remove('boop');
  void img.offsetWidth;
  img.classList.add('boop');
  PET_BOOP.n += 1;
  clearTimeout(PET_BOOP.t);
  PET_BOOP.t = setTimeout(async () => {
    const n = PET_BOOP.n;
    PET_BOOP.n = 0;
    petRxClose();
    PET.busy = true;
    PET.stick = true;
    PET.hist.push({ role: 'user', kind: 'poke', text: n > 1 ? `（連摸了你 ${n} 下）` : '（摸了摸你的頭）', id: '' });
    petPaint();
    try {
      const d = await api('POST', '/api/pet/poke', { n, session_id: S.sid || '' });
      PET.st = d; petSetHist(d.history || PET.hist);
      PET.busy = false;
      petMaybeReveal(true);
      petPaint();
    } catch (e) {
      PET.hist.pop();
      PET.busy = false;
      petPaint();
      notify('error', '他沒反應', e.message);
    }
  }, 700);
}

async function petSave(patch) {
  try {
    const d = await api('PUT', '/api/pet', patch);
    PET.cfg = d.cfg; PET.st = d.state || PET.st; PET.chars = d.chars || PET.chars;
    PET.hist = d.history || []; PET.older = []; PET.more = true;
    PET.lastPetId = ''; petMaybeReveal(false);
    petPaint();
    return d;
  } catch (e) { notify('error', '存不起來', e.message); return null; }
}

const PET_MODES = {
  heart: { label: '情感', desc: '不看你的對話，單純陪你聊', hint: '情感模式：他不看你的對話，會看時間偶爾找你聊兩句。' },
  mix: { label: '混合', desc: '看著你的對話，也會聊心情', hint: '他會看著你開著的對話，偶爾說一兩句。' },
  work: { label: '工作', desc: '看著你的對話，只聊工作（個性不變）', hint: '工作模式：他看著你的對話，只聊手上的事。' },
};
function petMode() { const k = PET.cfg && PET.cfg.mode; return PET_MODES[k] ? k : 'mix'; }
function petMenu(anchor) {
  const old = $('#petMenu');
  if (old) { old.remove(); return; }
  const r = anchor.getBoundingClientRect();
  const m = document.createElement('div');
  m.id = 'petMenu';
  m.className = 'mi petmenu';
  const cur = petMode();
  const on = !(PET.cfg && PET.cfg.on === false);
  m.innerHTML = '<div class="pm-hd">模式</div>'
    + Object.entries(PET_MODES).map(([k, x]) => `<div data-pm="mode" data-v="${k}" class="pm-mode${k === cur ? ' on' : ''}">`
      + `<span class="pm-tx"><b>${x.label}</b><small>${x.desc}</small></span><span class="pm-ck">${k === cur ? ico('check') : ''}</span></div>`).join('')
    + `<div class="pm-sep"></div><div data-pm="on" class="pm-sw"><span class="pm-tx"><b>主動說話</b><small>${on ? '會自己找你講話' : '只在你找他時回'}</small></span><span class="sw sm${on ? ' on' : ''}"></span></div>`
    + uiPlugins().filter((p) => p.ui.pet_menu).map((p, i) => `${i ? '' : '<div class="pm-sep"></div>'}<div data-pm="page" data-v="${esc(p.ui.page)}">${esc(p.ui.pet_menu)}</div>`).join('')
    + '<div class="pm-sep"></div><div data-pm="file">編輯寵物檔</div>'
    + '<div data-pm="reset">清空他的記憶</div><div data-pm="set">寵物設定</div>';
  document.body.appendChild(m);
  m.style.left = `${Math.max(8, r.right - 236)}px`;
  m.style.top = `${r.bottom + 6}px`;
  const close = (ev) => {
    if (ev && m.contains(ev.target)) return;
    m.remove();
    document.removeEventListener('click', close, true);
    document.removeEventListener('keydown', onKey);
  };
  const onKey = (ev) => { if (ev.key === 'Escape') close(); };
  setTimeout(() => {
    document.addEventListener('click', close, true);
    document.addEventListener('keydown', onKey);
  }, 0);
  m.addEventListener('click', (ev) => {
    const it = ev.target.closest('[data-pm]');
    if (!it) return;
    close();
    const k = it.dataset.pm;
    if (k === 'mode') {
      const v = it.dataset.v;
      if (v !== petMode()) petSave({ mode: v }).then((r) => r && notify('ok', `切到${PET_MODES[v].label}模式`, PET_MODES[v].desc));
      return;
    }
    if (k === 'on') { petSave({ on: !on }); return; }
    if (k === 'page') { openPage(it.dataset.v); return; }
    if (k === 'set' || k === 'file') openSettings('pet');
    if (k === 'reset') {
      confirmBox('清掉他記得的事？', '他自己的對話與摘要會清空。主對話完全不受影響。', { ok: '清空', danger: true })
        .then((ok) => ok && api('POST', '/api/pet/reset', {}).then((d) => {
          PET.st = d.state || PET.st; PET.hist = []; PET.older = []; PET.more = false; PET.lastPetId = ''; petPaint();
          notify('ok', '他忘記了', '重新開始。');
        }));
    }
  });
}

$('#panePet').addEventListener('click', (e) => {
  const b = e.target.closest('[data-pet]');
  if (!b) return;
  const k = b.dataset.pet;
  if (k === 'say') petSay();
  if (k === 'sug') petSay(b.dataset.say || '');
  if (k === 'menu') petMenu($('#panePet .petmore') || b);
  if (k === 'boop') petBoop();
  if (k === 'att') $('#petAttIn').click();
  if (k === 'emo') emoPick(b);
  if (k === 'attx') { PET.att.splice(+b.dataset.i, 1); petPaintAtt(); }
  // 點附件：圖片開看圖器（跟對話裡的圖一樣），文件照副檔名在預覽開或交給系統預設程式
  if (k === 'attimg') openViewer(b);
  if (k === 'attdoc') { if (b.dataset.path) openFileLink(b.dataset.path); else toast('還在送，等他回完再點'); }
  if (k === 'rxpick') petRxPick(b, b.dataset.mid || '');
  if (k === 'unrx') { const m = PET.hist.find((x) => x.id === b.dataset.mid); if (m) petReact(m.id, m.ureact); }
});
// 雙擊他的訊息＝按 ❤️（再雙擊收回），跟 Telegram 一樣
$('#panePet').addEventListener('dblclick', (e) => {
  const row = e.target.closest('.pmsg.p[data-mid]');
  if (!row || !row.dataset.mid || e.target.closest('[data-pet]')) return;
  window.getSelection && window.getSelection().removeAllRanges();
  petReact(row.dataset.mid, petReacts()[0]);
});
$('#panePet').addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && e.target.id === 'petIn' && !e.shiftKey && !e.isComposing) { e.preventDefault(); petSay(); }
});

// ---- 設定 → 寵物
// 數字設定都是「拉桿＋數字框」，兩邊同步；改值只存檔、只更新說明，不重畫整頁（不會跳回頂端）
const PET_NUM = {
  every_sec: { min: 3, max: 120, step: 1, unit: '秒', desc: (v) => `每 ${v} 秒瞄一眼你開著的對話，有新回覆才叫模型，放著不花錢。情感模式不看對話，這兩項不用。` },
  peek: { min: 300, max: 8000, step: 100, unit: 'tk', desc: (v) => `從主對話抓最近約 ${Number(v).toLocaleString()} tokens 給他看。越多越懂你在忙什麼，也越花錢。` },
  max_out: { min: 40, max: 800, step: 20, unit: 'tk', desc: (v) => `單次最多 ${v} tokens。平常他只講一兩句，用不到上限；只有你問想法、他講長的時候才會碰到。太低會被截斷。` },
  ctx: { min: 4000, max: 200000, step: 1000, unit: 'tk', desc: (v) => `${Number(v).toLocaleString()} tokens；超過八成他會自己整理成筆記。` },
  keep: { min: 2, max: 60, step: 1, unit: '則', desc: (v) => `整理筆記時保留最近 ${v} 則原文，更早的變成筆記。` },
};
function petNumRow(k, title, c) {
  const o = PET_NUM[k];
  return `<div class="frow"><div><b>${title}</b><small data-petd="${k}">${o.desc(c[k])}</small></div>
    <div class="fctl numrng"><input type="range" min="${o.min}" max="${o.max}" step="${o.step}" value="${c[k]}" data-petn="${k}">
      <label class="numbox"><input type="number" inputmode="numeric" min="${o.min}" max="${o.max}" step="${o.step}" value="${c[k]}" data-petn="${k}"><i>${o.unit}</i></label></div></div>`;
}
function petQuietDesc(c) {
  const a = Number(c.quiet_from), b = Number(c.quiet_to);
  return a === b ? '兩個一樣＝整天都可以找你。' : `${a} 點到${b < a ? '隔天 ' : ''}${b} 點不會看時間找你；你還在用、他看到對話有新東西，照樣會說。`;
}
function renderPetSec(box) {
  if (!box.innerHTML.trim()) box.innerHTML = '<div class="blank">讀取中…</div>';
  api('GET', '/api/pet').then((d) => {
    const c = d.cfg;
    const charCard = (x) => `<div class="charc${c.char === x.id ? ' on' : ''}" data-petchar="${esc(x.id)}">
        <img src="${BASE}/api/pet/sprite/happy?char=${encodeURIComponent(x.id)}&token=${encodeURIComponent(TOKEN)}" alt="">
        <div class="cc-tx"><b>${esc(x.name)}<span class="sig">${esc((x.reacts || []).slice(-1)[0] || '')}</span></b><small>${esc(x.note || '')}</small></div>
        <span class="cc-ck">${ico('check')}</span></div>`;
    const seg = (k, opts) => `<div class="seg">${opts.map(([v, n]) => `<b class="${c[k] === v ? 'on' : ''}" data-petseg="${k}" data-v="${v}">${n}</b>`).join('')}</div>`;
    const sw = (k) => `<span class="sw${c[k] ? ' on' : ''}" data-petf="${k}"></span>`;
    const row = (f, title, desc, ctl) => `<div class="frow" data-f="${f}"><div><b>${title}</b><small>${desc}</small></div><div class="fctl">${ctl}</div></div>`;
    const okModel = (m) => m.provider !== 'claude_cli' && m.kind !== 'image' && m.kind !== 'video';
    const petEffortRow = (c, mid, row) => {
      const m = (S.models || []).find((x) => x.id === mid) || {};
      const es = (m.efforts || []).map((e) => String(e).toLowerCase());
      if (!es.length) return row('pet_effort', '思考強度', `${esc(m.label || '這個模型')} 不能調思考強度。`, '');
      const cur = es.includes(String(c.effort || '').toLowerCase()) ? String(c.effort).toLowerCase() : (m.default_effort || es[es.length - 1]).toLowerCase();
      return row('pet_effort', '思考強度', `照他目前的模型（${esc(m.label || mid)}）能選的檔位。越高越慢、越花錢，聊天用最低的就夠。`,
        `<div class="seg">${es.map((e) => `<b class="${e === cur ? 'on' : ''}" data-petseg="effort" data-v="${esc(e)}">${esc(EFFORT_LABEL[e] || e)}</b>`).join('')}</div>`);
    };
    box.innerHTML = `<div class="petset">
    <div class="card"><div class="card-hd"><b>角色</b><small>每個角色有自己的角色檔、記憶與表情圖，切換不會共用。右上角的表情是他的招牌。</small></div>
      <div class="chargrid">${(d.chars || []).map(charCard).join('')}</div>
    </div>
    <div class="card"><div class="card-hd"><b>模式</b><small>寵物欄右上 ⋯ 也能切。你跟他說話、摸他，三種模式都一定會回。</small></div>
      ${row('pet_mode', '聊什麼', '情感：不看你的對話，單純陪你聊。混合：看著對話，也聊心情。工作：看著對話，只聊手上的事，個性和口頭禪照舊。', seg('mode', [['heart', '情感'], ['mix', '混合'], ['work', '工作']]))}
    </div>
    <div class="card"><div class="card-hd"><b>自己開口</b><small>他自己開口有兩種：看到你的對話有新東西時說一句（情感模式沒有這個），或隔一段時間自己找你。</small></div>
      ${row('pet_on', '主動說話', '關掉：他不會自己開口，也不看你的對話；你找他時照樣回。', sw('on'))}
      ${row('pet_nudge', '看時間找你', '你一陣子沒找他，或換到早上、中午、晚上時，他會自己傳一句，優先接你之前提過的事。每多一則你沒回，就隔更久；連續三則沒回就不再找，等你先開口。', seg('nudge', [['off', '不找'], ['rare', '很少'], ['some', '偶爾'], ['often', '常常']]))}
      <div class="frow" data-f="pet_quiet"><div><b>安靜時段</b><small data-petquiet>${petQuietDesc(c)}</small></div>
        <div class="fctl quiet"><label class="numbox"><input type="number" min="0" max="23" step="1" value="${c.quiet_from}" data-petq="quiet_from"><i>點</i></label><span class="to">到</span><label class="numbox"><input type="number" min="0" max="23" step="1" value="${c.quiet_to}" data-petq="quiet_to"><i>點</i></label></div></div>
      <div class="petlook${c.mode === 'heart' ? ' off' : ''}" data-petlook>
      ${petNumRow('every_sec', '多久瞄一次對話', c)}
      ${petNumRow('peek', '每次看多少', c)}
      </div>
    </div>
    <div class="card"><div class="card-hd"><b>互動</b><small>點寵物欄裡他的圖＝摸摸他，他會回應。</small></div>
      ${row('pet_rx', '按表情', '他一邊說話一邊對你的訊息按表情的頻率。你只回「好」「哈哈」時，他只按表情不說話，這種不受限。', seg('react_rate', [['off', '不按'], ['low', '偶爾'], ['high', '常常']]))}
      ${row('pet_quick', '固定回覆', '輸入框上方固定的幾顆，用 | 分隔，最多四個。上面那顆會變的是模型猜你想回的。', `<input data-petf="quick" value="${esc((c.quick || []).join('|'))}" placeholder="怎麼了？|繼續說">`)}
      ${row('pet_speak', '在主對話留言', '預設關＝完全唯讀：看得到你的對話但寫不進去。打開後，他主動說的話也會以招牌表情開頭出現在主對話。', sw('speak_up'))}
    </div>
    <div class="card"><div class="card-hd"><b>模型</b><small>他用自己的模型，跟主對話分開算錢。聊天用便宜快速的就夠，例如 DeepSeek Flash。</small></div>
      <div class="frow" data-f="pet_model"><div><b>服務商 → 模型</b><small>先選服務商，再選模型。不選就自動挑一個便宜的。</small></div>
        <div class="fctl">${mpPairHtml('pet:model', c.model || '', { filter: okModel, blank: '自動挑', set: (v) => petSave({ model: v }).then((r) => { if (r && r.cfg) c.model = r.cfg.model; renderPetSec(box); }) })}</div></div>
      ${petEffortRow(c, d.model, row)}
      ${petNumRow('max_out', '一次最多講多少', c)}
    </div>
    <div class="card"><div class="card-hd"><b>記憶</b><small>他自己的對話紀錄與筆記，跟主對話的壓縮完全分開。</small></div>
      ${petNumRow('ctx', '記憶上限', c)}
      ${petNumRow('keep', '整理後留幾則', c)}
      ${row('pet_reset', `現在有 <span data-petcount>${d.state.msgs}</span> 則訊息`, '清掉不影響主對話，只是他會忘記你們聊過什麼。', '<button class="btn" data-petf="reset">清空他的記憶</button>')}
    </div>
    <div class="card"><div class="card-hd"><b>角色檔</b><small>只寫「他是誰」：檔案、喜歡、討厭、小毛病、口頭禪、語氣、示範。怎麼聊（長度、按表情、輸出格式）是共用規則，不用寫在這裡。</small></div>
      <div class="petfile"><textarea id="petFile" rows="14" class="mono" spellcheck="false" placeholder="讀取中…"></textarea>
      <div class="petfile-ft"><small>存檔後，他下一句就用新的。</small><button class="btn primary" data-petf="saveFile">儲存角色檔</button></div></div>
    </div></div>`;
    api('GET', '/api/pet/file').then((f) => { const t = $('#petFile'); if (t) t.value = f.text; });
    const saveQuiet = (patch) => petSave(patch).then((r) => {
      if (r && r.cfg) Object.assign(c, r.cfg);
      return r;
    });
    const setNum = (k, v) => {
      box.querySelectorAll(`[data-petn="${k}"]`).forEach((x) => { if (Number(x.value) !== v) x.value = v; });
      const dsc = box.querySelector(`[data-petd="${k}"]`);
      if (dsc) dsc.textContent = PET_NUM[k].desc(v);
    };
    let numTimer = 0;
    box.oninput = (e) => {
      const el = e.target.closest('[data-petn]');
      if (!el) return;
      const k = el.dataset.petn;
      const o = PET_NUM[k];
      const v = Number(el.value);
      if (!Number.isFinite(v) || v < o.min || v > o.max) return;   // 數字框打到一半先不動拉桿
      setNum(k, v);
      clearTimeout(numTimer);
      numTimer = setTimeout(() => saveQuiet({ [k]: v }), el.type === 'range' ? 300 : 700);
    };
    box.onchange = (e) => {
      const q = e.target.closest('[data-petq]');
      if (q) {
        let v = Math.round(Number(q.value));
        if (!Number.isFinite(v)) v = c[q.dataset.petq];
        v = Math.max(0, Math.min(23, v)); q.value = v;
        saveQuiet({ [q.dataset.petq]: v }).then(() => { const s = box.querySelector('[data-petquiet]'); if (s) s.textContent = petQuietDesc(c); });
        return;
      }
      const n = e.target.closest('[data-petn]');
      if (n) {
        const k = n.dataset.petn;
        const o = PET_NUM[k];
        let v = Number(n.value);
        if (!Number.isFinite(v)) v = c[k];
        v = Math.max(o.min, Math.min(o.max, Math.round(v / o.step) * o.step));
        setNum(k, v);
        n.value = v;
        clearTimeout(numTimer);
        if (v !== c[k]) saveQuiet({ [k]: v });
        return;
      }
      const el = e.target.closest('[data-petf]');
      if (el && el.dataset.petf === 'quick') {
        saveQuiet({ quick: el.value }).then((r) => { if (r && r.cfg) el.value = (r.cfg.quick || []).join('|'); });
      }
    };
    box.onclick = (e) => {
      const ch = e.target.closest('[data-petchar]');
      if (ch) {
        if (ch.dataset.petchar !== c.char) {
          box.querySelectorAll('.charc').forEach((x) => x.classList.toggle('on', x === ch));
          saveQuiet({ char: ch.dataset.petchar }).then((r) => {
            api('GET', '/api/pet/file').then((f) => { const t = $('#petFile'); if (t) t.value = f.text; });
            const cnt = box.querySelector('[data-petcount]');
            if (cnt && r && r.state) cnt.textContent = r.state.msgs;
          });
        }
        return;
      }
      const sg = e.target.closest('[data-petseg]');
      if (sg) {
        sg.parentElement.querySelectorAll('b').forEach((x) => x.classList.toggle('on', x === sg));
        if (sg.dataset.petseg === 'mode') { const lk = box.querySelector('[data-petlook]'); if (lk) lk.classList.toggle('off', sg.dataset.v === 'heart'); }
        saveQuiet({ [sg.dataset.petseg]: sg.dataset.v });
        return;
      }
      const el = e.target.closest('[data-petf]');
      if (!el) return;
      const k = el.dataset.petf;
      if (k === 'on' || k === 'speak_up') {
        const on = !el.classList.contains('on');
        el.classList.toggle('on', on);
        saveQuiet({ [k]: on });
      } else if (k === 'saveFile') {
        api('PUT', '/api/pet/file', { text: $('#petFile').value })
          .then(() => notify('ok', '角色檔存好了', '他下一句就用新的。'))
          .catch((err) => notify('error', '存不起來', err.message));
      } else if (k === 'reset') {
        confirmBox('清掉他記得的事？', '他自己的對話與筆記會清空，主對話不受影響。', { ok: '清空', danger: true })
          .then((ok) => ok && api('POST', '/api/pet/reset', {}).then(() => {
            PET.hist = []; PET.older = []; PET.lastPetId = ''; petLoad();
            const cnt = box.querySelector('[data-petcount]');
            if (cnt) cnt.textContent = '0';
          }));
      }
    };
  }).catch((err) => { box.innerHTML = `<div class="errbox">讀取失敗：${esc(err.message)}</div>`; });
}

petLoad().then(() => {
  if (PET.cfg && PET.cfg.on && localStorage.getItem('woof.rtab') !== 'panePet') openTab('panePet');
});
