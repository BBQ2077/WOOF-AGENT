// 以最小 DOM 與假傳輸載入 app.js 的處理函式，測試分頁切換、佇列與設定儲存。
// 執行：node --test tests/ui_navigation_queue_test.cjs
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const file = process.env.WOOF_UI_SOURCE || path.resolve(__dirname, '../web/dist/app.js');
const src = fs.readFileSync(file, 'utf8');
const block = (start, end) => src.slice(src.indexOf(start), src.indexOf(end, src.indexOf(start)));
const pending = () => { let resolve, reject; const p = new Promise((yes, no) => { resolve=yes; reject=no; }); return { p, resolve, reject }; };
const chat = id => ({sid:id, msgs:[], text:`draft ${id}`, loaded:false, files:[], attach:[]});
function harness(tabs = [chat('a')]) {
  const calls = [], waiting = {}, renders = [], sent = [], timers = [], listeners = {}, saved = {};
  const st = { tabs, tab:0, sessions:['a','b','c'].map(id=>({id, busy:false})), todos:{}, planOn:{}, gate:{}, usage:{}, queue:{}, srvQ:{}, running:new Set(), ws:null };
  for (const k of ['sid', 'msgs', 'follow', 'attach', 'files']) {
    Object.defineProperty(st,k,{get:()=>st.tabs[st.tab][k],set:v=>{st.tabs[st.tab][k]=v}});
  }
  const view = {style:{display:'none'}};
  const input = {value:tabs[0].text,focus(){}};
  const node = {style:{},addEventListener:(k,fn)=>{listeners[k]=fn}};
  const call = f => () => { renders.push(f); };
  const ctx = vm.createContext({
    S:st, input, NL:'\n', WS_MAX:8192, $:sel=>sel==='#chatView'?view:sel==='#input'?input:node, localStorage:{setItem(){}},
    tab:()=>st.tabs[st.tab], tabOf:sid=>st.tabs.find(x=>x.sid===sid), cur:()=>st.sessions.find(x=>x.id===st.sid),
    draftFlush:()=>{st.tabs[st.tab].text=input.value}, draftGet:sid=>`draft ${sid}`, leavePage(){}, attPark(){}, attLoad(){st.files=[];st.attach=[];},
    renderAttach:call('attach'), autosize(){}, requestAnimationFrame:fn=>{fn();return 1}, stickBottom(){}, updateToBottom(){},
    renderAll:call('all'), renderChat:call('chat'), renderFiles(){}, renderTaskBar(){}, loadSessions:async()=>{},
    showView:name=>{view.style.display=name==='chat'?'flex':'none';}, notify(){}, fmtBytes:String,
    api:(_method, url) => {calls.push(url); if (!url.endsWith('/messages')) return Promise.resolve({});
      const d=pending(); (waiting[url.split('/')[3]] ||= []).push(d); return d.p;},
    renderQueue(){}, setTimeout(fn){timers.push(fn);return timers.length;}, isBusy:sid=>st.running.has(sid), queueSave:sid=>{saved[sid]=st.queue[sid].length;},
    pendingAsk:()=>null, send:soft=>{ctx.wsSend({type:'send',session_id:st.sid,text:input.value,soft:!!soft});if(soft)st.softAt={sid:st.sid,t:Date.now()};input.value='';},
    queueMsg:()=>{(st.queue.a ||= []).push({text:input.value});input.value='';}, redirectMsg(){}, busyMode:()=>'steer',
  });
  vm.runInContext([
    block('const busyAction = busyMode','function redirectMsg('), block('function busySubmit(', "$('#steerBtn')"), block('async function softDrop(', "$('#queueBox').addEventListener"),
    block('async function showTab(', 'function closeTab('),
    block('async function loadTab(', 'function renderAll('),
    block('async function openSession(', 'function newSession('),
    block('function wsSend(', '// 每個對話最近一次有動靜'),
    block("$('#queueBox').addEventListener('click'", '// ---- 用量'),
  ].join('\n'),ctx);
  vm.runInContext('renderQueue = () => {}',ctx);
  function wsOnline(){ st.ws={readyState:1,send:s=>sent.push(JSON.parse(s))}; }
  const click=(action,index)=>listeners.click({ target:{closest:sel=>sel===`[data-${action}]`?{dataset:{[action]:String(index)}}:null} });
  return {ctx,saved,st,input,view,calls,renders,sent,timers,waiting,wsOnline,click,open:(...a)=>ctx.openSession(...a),
          switchTab:i=>ctx.switchTab(i),drain:sid=>ctx.drainQueue(sid),resume:()=>ctx.resumeQueuedSends()};
}
test('已載入的忙碌對話從設定切回時沿用歷史', async () => {
  const a=chat('a'); a.loaded=true; a.msgs=[{id:1}];
  const h=harness([a]); h.st.running.add('a');
  const p=h.open('a'); assert.equal(h.view.style.display,'flex');
  await p; assert.deepEqual(h.calls,[]); assert.equal(a.msgs[0].id,1);
});
test('冷對話先顯示載入中，慢回來的歷史不改目前頁面', async () => {
  const h=harness();
  const p=h.open('b'); assert.equal(h.view.style.display,'flex');
  h.view.style.display='none'; h.waiting.b[0].resolve([{id:2}]); await p;
  assert.equal(h.view.style.display,'none'); assert.deepEqual(h.st.msgs,[{id:2}]);
});
test('快速切換 A→B 保留串流訊息與目前分頁', async () => {
  const h=harness();
  const a=h.open('a'), b=h.open('b'); assert.equal(h.st.sid,'b');
  h.st.msgs.push({id:3});
  h.waiting.b[0].resolve([{id:2},{id:3}]); await b;
  h.waiting.a[0].resolve([{id:1}]); await a;
  assert.equal(h.st.sid,'b'); assert.deepEqual(h.st.msgs.map(m=>m.id),[2,3]); assert.equal(h.input.value,'draft b');
});
test('歷史載入失敗時留在畫面並可重試', async () => {
  const h=harness(); const a=h.open('a'); h.waiting.a[0].reject(Error('offline'));
  await a; assert.equal(h.view.style.display,'flex'); assert.equal(h.st.tabs[0].loadError,'offline');
  const retry=h.open('a'); h.waiting.a[1].resolve([{id:1}]); await retry;
  assert.equal(h.st.tabs[0].loaded,true); assert.equal(h.st.tabs[0].loadError,'');
});
test('WebSocket 送不出去的佇列項目在重連後補送一次', () => {
  const h=harness(); h.st.queue.a=[{text:'kept',files:[{path:'one.txt'}]}];
  h.drain('a'); h.drain('a'); assert.equal(h.timers.length,1); h.timers.shift()();
  assert.equal(h.st.queue.a.length,1);
  h.wsOnline(); h.resume(); h.resume(); assert.equal(h.timers.length,1); h.timers.shift()();
  assert.equal(h.st.queue.a.length,0);assert.equal(h.sent.length,1);
  assert.equal(h.sent[0].files[0].path,'one.txt'); assert.equal(h.saved.a,0);
});
test('執行中：Enter 等這一步做完就插，再按一次立刻插，Ctrl+Enter 排隊', async () => {
  const h=harness(); h.wsOnline(); h.st.running.add('a');
  h.input.value='補充一句'; h.ctx.busySubmit(false);
  assert.deepEqual([h.sent[0].type,h.sent[0].soft],['send',true]);
  h.ctx.busySubmit(false); assert.equal(h.sent[1].type,'steer_now');          // 排隊列還沒回來也算
  h.st.softAt=null; h.ctx.busySubmit(false); assert.equal(h.sent.length,2);   // 沒有在等的話就什麼都不做
  h.st.srvQ.a=[{qid:'q1',text:'補充一句',plain:true}]; h.ctx.busySubmit(true); assert.equal(h.sent.length,2);
  h.click('qnow',''); assert.equal(h.sent[2].type,'steer_now');
  h.input.value='最後再做'; h.ctx.busySubmit(true); assert.equal(h.sent.length,3); assert.equal(h.st.queue.a[0].text,'最後再做');
  h.ctx.api=async()=>({ok:true}); await h.ctx.softDrop('a','q1',true); assert.equal(h.input.value,'補充一句');
  h.ctx.api=async()=>({ok:false}); await h.ctx.softDrop('a','q1',true); assert.equal(h.input.value,'補充一句');
});
test('只補圖片按一次 Enter 也走一般插話', () => {
  const h=harness(); h.wsOnline(); h.st.running.add('a');
  h.input.value=''; h.st.attach=[{data:'image'}]; h.ctx.busySubmit(false);
  assert.deepEqual(h.sent.map(m=>[m.type,m.soft]),[['send',true]]);
});
test('畫面以為沒在跑時送出，也不會變成立刻插', () => {
  const h=harness(); h.wsOnline();
  h.input.value='補充一句'; h.ctx.busySubmit(false);
  assert.deepEqual([h.sent[0].type,h.sent[0].soft],['send',true]);
});
test('插話失敗與編輯佇列項目時保留附件和草稿', () => {
  const h=harness(); h.st.queue.a=[{text:'rendered',draft:'queued draft',images:[{data:'image'}],
    draftFiles:[{name:'notes.txt',path:'notes.txt',paste:true}]}];
  h.click('qins',0); assert.equal(h.st.queue.a.length,1);
  h.click('qedit',0); assert.equal(h.st.files[0].name,'notes.txt');
  assert.equal(h.st.attach[0].data,'image'); assert.equal(h.input.value,'draft a\n\nqueued draft');
});

test('存檔期間再修改，離開設定前送出最新內容', async () => {
  const st = {cfg:{models:[],vendors:[],keys:[],workdir:'first'},dirty:false};
  const outbound = [];
  const ctx = vm.createContext({
    S: st, setTimeout(){return 1}, clearTimeout(){}, $:()=>null, notify(){},
    refreshState:async()=>{}, refreshVendorHints(){}, loadWorkdir(){}, renderSettings(){},
    api:(_method, url, body)=>{
      assert.equal(url,'/api/settings');
      const d=pending(); outbound.push({d,workdir:body.workdir}); return d.p;
    },
  });
  vm.runInContext([
    block('function setDirty(', 'function renderSettings('),
    block('async function saveSettings(', '// 自動儲存後只更新'),
  ].join('\n'),ctx);
  ctx.setDirty(true);
  const first=ctx.saveSettings({auto:true});
  st.cfg.workdir='latest';
  ctx.setDirty(true);
  const leaving=ctx.flushSave();
  assert.equal(outbound[0].workdir,'first');
  outbound[0].d.resolve({ok:true});
  await first;
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(outbound.length,2);
  assert.equal(outbound[1].workdir,'latest');
  outbound[1].d.resolve({ok:true});
  await leaving;
  assert.equal(st.dirty,false);
});

test('背景回合在離線期間結束，重連後排隊項目只送一次', () => {
  const h=harness(); h.st.queue.b=[{text:'排隊'}]; h.wsOnline();
  h.resume(); h.resume(); assert.equal(h.timers.length,1);
  h.timers.shift()(); assert.equal(h.sent.length,1); assert.equal(h.sent[0].session_id,'b');
  h.resume(); assert.equal(h.timers.length,0);
});
test('傳輸失敗時保留附件，下一次連線再送', () => {
  const h=harness(); h.st.queue.a=[{text:'排隊',files:[{name:'n.txt'}]}];
  h.st.ws={readyState:1, send(){throw Error('離線')}}; h.drain('a');h.timers.shift()();
  assert.equal(h.st.queue.a.length,1); h.wsOnline(); h.resume(); h.timers.shift()();
  assert.equal(h.sent[0].files[0].name,'n.txt'); assert.equal(h.st.queue.a.length,0);
});
const settingsBlock = block('function setDirty(', 'function renderSettings(') + block('async function saveSettings(', '// 自動儲存後只更新');
test('第一筆設定尚未寫完時改金鑰標籤，第二筆沿用已存的名稱', async () => {
  const row={pool:'pool',label:'甲',orig:'甲',key:'',slot:0};
  const S={cfg:{models:[],vendors:[],keys:[row],keyVersions:new Map([['pool','v0']]),savedKeys:[row]}};
  const posts=[], ctx=vm.createContext({S,$:()=>null,setTimeout(){},clearTimeout(){},notify(){},refreshState:async()=>{},
    api:(_m,_u,body)=>{const d=pending();posts.push({d,body});return d.p;}});
  vm.runInContext(settingsBlock,ctx);
  row.label='新甲';ctx.setDirty(true);const first=ctx.saveSettings({auto:true});row.label='乙';ctx.setDirty(true);const last=ctx.flushSave();
  posts[0].d.resolve({ok:true,key_versions:{pool:'v1'}}); await first;await new Promise(setImmediate);
  assert.equal(posts[0].body.key_changes[0].rows[0].label,'新甲');
  assert.equal(posts[0].body.key_changes[0].rows[0].slot,0);
  assert.equal('keys' in posts[0].body,false);
  assert.equal(posts[1].body.key_changes[0].rows[0].label,'乙');
  assert.equal(posts[1].body.key_changes[0].version,'v1');
  posts[1].d.resolve({ok:true,key_versions:{pool:'v2'}}); await last;
  assert.equal(row.orig,'乙');assert.equal(S.dirty,false);assert.equal(S.cfg.keyVersions.get('pool'),'v2');
});
test('新增與刪除模型不帶入未改的同名金鑰，存檔後不復活', async () => {
  const k1={pool:'agnes',label:'主要',orig:'主要',key:'',slot:0};
  const k2={pool:'agnes',label:'主要',orig:'主要',key:'',slot:1};
  const v={id:'openrouter',provider:'openai_compat'};
  const old={id:'m-old',vendor:'openrouter',label:'舊模型',model:'old'};
  const fresh={id:'m-new',vendor:'openrouter',label:'新模型',model:'new'};
  const S={cfg:{models:[old],vendors:[v],keys:[k1,k2],keyVersions:new Map([['agnes','v0']]),savedKeys:[k1,k2],aux:{}},dirty:true,saveRev:0};
  const slug=s=>String(s||'').toLowerCase().replace(/[^a-z0-9]+/g,'-').replace(/^-|-$/g,''),uniqueId=(base,list)=>{let id=base||'item',n=2;while(list.some(x=>x.id===id))id=`${base}-${n++}`;return id;};
  const posts=[], ctx=vm.createContext({S,slug,uniqueId,$:()=>null,setTimeout(){},clearTimeout(){},notify(){},refreshState:async()=>{},renderSettings(){},loadWorkdir(){},
    api:(_m,_u,body)=>{const d=pending();posts.push({d,body});return d.p;}});
  vm.runInContext(settingsBlock,ctx);
  S.cfg.models.push(fresh);
  let p=ctx.saveSettings({auto:true});
  assert.deepEqual(posts[0].body.models.map(m=>m.id),['m-old','m-new']);
  assert.equal('keys' in posts[0].body,false);assert.equal('key_changes' in posts[0].body,false);
  posts[0].d.resolve({ok:true,key_versions:{}}); await p;
  S.cfg.models=S.cfg.models.filter(m=>m!==old);
  ctx.setDirty(true);p=ctx.saveSettings({auto:true});
  assert.deepEqual(posts[1].body.models.map(m=>m.id),['m-new']);
  assert.equal('keys' in posts[1].body,false);assert.equal('key_changes' in posts[1].body,false);
  posts[1].d.resolve({ok:true,key_versions:{}}); await p;
  assert.equal(S.cfg.models.some(m=>m.id==='m-old'),false);assert.equal(S.dirty,false);
});
test('新增模型商失敗不污染設定，修正後可重試', async () => {
  const S={cfg:{models:[],vendors:[],keys:[],keyVersions:new Map(),savedKeys:[]},dirty:false,saveRev:0,openVendors:new Set()};
  const slug=s=>String(s||'').toLowerCase().replace(/[^a-z0-9]+/g,'-').replace(/^-|-$/g,''),uniqueId=(base,list)=>{let id=base||'item',n=2;while(list.some(x=>x.id===id))id=`${base}-${n++}`;return id;};
  const posts=[], ctx=vm.createContext({S,slug,uniqueId,$:()=>null,setTimeout(){},clearTimeout(){},notify(){},refreshState:async()=>{},renderSettings(){},loadWorkdir(){},
    api:(_m,_u,body)=>{const d=pending();posts.push({d,body});return d.p;}});
  vm.runInContext(settingsBlock,ctx);
  const v={id:'other',label:'Other',provider:'openai_compat'},k={pool:'other',label:'主要',key:'fake',hint:'',_new:true},m={id:'',vendor:'other',label:'X',model:'x',_new:true};
  let p=ctx.saveSettings({vendors:[v],models:[m],keys:[k],open:'other'});
  assert.equal(S.cfg.vendors.length,0);assert.equal(S.cfg.keys.length,0);
  posts[0].d.reject(new Error('假失敗'));assert.equal(await p,false);
  assert.equal(S.cfg.vendors.length,0);assert.equal(S.cfg.keys.length,0);assert.equal(S.cfg.models.length,0);
  p=ctx.saveSettings({vendors:[v],models:[m],keys:[k],open:'other'});
  assert.equal(posts[1].body.key_changes.length,1);assert.equal(posts[1].body.key_changes[0].rows[0].key,'fake');
  posts[1].d.resolve({ok:true,key_versions:{other:'v1'}});assert.equal(await p,true);
  assert.equal(S.cfg.vendors.length,1);assert.equal(S.cfg.keys.length,1);assert.equal(S.cfg.models.length,1);
  assert.equal(k.key,'');assert.equal(S.openVendors.has('other'),true);
  assert.equal(S.cfg.keyVersions.get('other'),'v1');
});
test('自動額度查詢失敗時使用相同帳號的快照，顯示正確來源',()=>{
  const store={},box={},S={chatgptStatus:{active:{client_id:'a'},quota:{logged_in:true,owner:'b',email:'B'}},
    planOwner:'quota:b',planLive:{source:'codex_oauth',windows:[]},planError:'等待'};
  const ctx=vm.createContext({S,$:()=>box,localStorage:{getItem:k=>store[k]},esc:String,ico:()=>'',avatar:()=>'',planTime:()=>'',planWindow:w=>`剩餘${w.remaining}`});
  vm.runInContext(block('let planSeq =','async function loadPlan('),ctx);
  store['woof.plan.a']=JSON.stringify({windows:[{remaining:17}]});ctx.drawPlan();assert.doesNotMatch(box.innerHTML,/剩餘17/);
  store['woof.plan.quota:b']=JSON.stringify({windows:[{remaining:63}]});ctx.drawPlan();assert.match(box.innerHTML,/剩餘63/);
  assert.doesNotMatch(box.innerHTML,/OAuth 自動更新/);assert.match(box.innerHTML,/手動快照/);
});
test('歷史先到、同一則串流後到，前景與背景都只留一則',()=>{
  const a=chat('a'),b=chat('b');a.msgs=[{id:7}];b.msgs=[{id:8}];
  const S={sid:'a',msgs:a.msgs,live:{},wait:{},prep:{},tabs:[a,b]};
  const ctx=vm.createContext({S,tabOf:id=>S.tabs.find(t=>t.sid===id),renderChat(){},renderFiles(){},renderTabbar(){}});
  const start=src.indexOf("case 'message':",src.indexOf('function onEvent('));
  vm.runInContext('function receive(sid,ev){switch(ev.type){'+src.slice(start,src.indexOf("case 'tool_start':",start))+'}}',ctx);
  for (const t of S.tabs) {ctx.receive(t.sid,{type:'message',message:{id:t.msgs[0].id,role:'assistant'}});assert.equal(t.msgs.length,1);}
});
test('模型只送「還活著」的訊號、還沒送文字時，三個點旁要寫出在做什麼',()=>{
  let now=1e6;
  const S={sid:'a',running:new Set(['a']),live:{a:{thinking:'',text:''}},wait:{},prep:{a:now},stage:{},approvals:{}};
  const ctx=vm.createContext({S,Date:{now:()=>now},scheduleLive(){},writingName:w=>w.name});
  const on=src.indexOf('function onEvent('),cut=(a,b)=>src.slice(src.indexOf(a,on),src.indexOf(b,src.indexOf(a,on)));
  vm.runInContext(block('function waitText(','function updateWaitText(')+"function receive(sid,ev){switch(ev.type){"
    +cut("case 'step_wait':","case 'flow_stage':")+cut("case 'step_data':","case 'run_end':")+cut("case 'delta':","case 'message':")+'}}',ctx);
  const text=()=>ctx.waitText('a')[0];
  now+=3000;assert.equal(text(),'處理中 · 3 秒');
  ctx.receive('a',{type:'step_wait',first_s:60,idle_s:600});now+=3000;assert.equal(text(),'等待回應 3 秒');
  ctx.receive('a',{type:'delta',kind:'thinking',text:''});
  for(let i=0;i<10;i++){now+=2000;ctx.receive('a',{type:'step_data'});}
  assert.equal(text(),'模型在想，文字還沒送來 · 23 秒');
  ctx.receive('a',{type:'delta',kind:'thinking',text:'有字了'});assert.equal(text(),'');
  S.wait={};S.live.a={thinking:'',text:''};ctx.receive('a',{type:'step_data'});now+=3000;assert.match(text(),/^模型在想/);
});
test('重連後切到背景分頁才讀取離線期間的歷史',async()=>{
  const a=chat('a'),b=chat('b');a.loaded=b.loaded=true;b.msgs=[{id:1}];const h=harness([a,b]);
  vm.runInNewContext(block('for (const t of S.tabs) if (t.sid) { t.loaded = false;', 'restoreConnection(ws);'),{S:h.st});
  const opened=h.open('b');h.waiting.b[0].resolve([{id:1},{id:2}]);await opened;assert.deepEqual(b.msgs.map(m=>m.id),[1,2]);
});

test('重開立即顯示已存用量，切換對話、壓縮及重連時保留最新數字', async () => {
  const ring = {style:{setProperty(){}},classList:{toggle(){},remove(){}}};
  const el = {'#meterFill':{parentElement:ring},'#meterTxt':{},'#meterTip':{}};
  const saved = {id:'a',engine_state:{compress_count:11,usage:{context_used:112500}}};
  const S = {sid:'a',usage:{},tabs:[],sessions:[saved,{id:'b'}],ctxCap:225000};
  let response = pending();
  const ctx = vm.createContext({S,$:s=>el[s],cur:()=>S.sessions.find(s=>s.id===S.sid),
    selectedModel:()=>({context_window:272000}),api:()=>response.p,loadGroups:async()=>{}});
  vm.runInContext([block('const currentUsage =', '// ------------------------------------------------------------------ 對話內容'),
    block('const sessWin =','async function renderCompressSec('),
    block('async function loadSessions(', 'async function loadGroups(')].join('\n'),ctx);
  const text = () => { ctx.renderMeter(); return el['#meterTxt'].textContent; };
  assert.equal(text(),'上下文 50% · 壓縮 11 次');
  S.sid='b'; assert.equal(text(),'上下文 —');
  S.sid='a'; S.usage.a={context_used:45000,estimated:true};
  assert.equal(text(),'上下文 約 20% · 壓縮 11 次');
  const first=ctx.loadSessions(true); response.resolve([saved]); await first;
  assert.equal(el['#meterTxt'].textContent,'上下文 50% · 壓縮 11 次');
  S.usage.a={context_used:90000}; response=pending();
  const second=ctx.loadSessions(true); S.usage.a={input_tokens:67000,output_tokens:500};
  response.resolve([saved]); await second;
  assert.equal(el['#meterTxt'].textContent,'上下文 30% · 壓縮 11 次');
});

test('MEDIA: 指定的圖全部顯示，順便提到的路徑最多預覽 6 個', () => {
  const ctx = vm.createContext({});
  vm.runInContext(block('const MEDIA_RE =', 'const IMG_EXT') + block('function mediaPaths(', 'function attachMedia('), ctx);
  const list = (n, head, name) => Array.from({length:n}, (_, i) => `${head}C:/x/${name}${i}.png`).join('\n');
  assert.equal(ctx.mediaPaths(list(12, 'MEDIA:', 'a')).length, 12);
  assert.equal(ctx.mediaPaths(list(20, '', 'b')).length, 6);
  const mixed = ctx.mediaPaths(list(8, '', 'b') + '\n' + list(9, 'MEDIA:', 'a') + '\nMEDIA:C:/x/b7.png\nMEDIA:C:/x/a0.png');
  assert.equal(mixed.length, 16);
  assert.ok(mixed.includes('C:/x/b7.png'));
});
test('看大圖只在這一則的圖之間照排列切換，到頭到尾就停', () => {
  const reply=(...names)=>{ const box={querySelectorAll:()=>box.imgs};
    box.imgs=names.map(src=>({src,closest:s=>s==='.msg'?box:null})); return box; };
  const old=reply('c','d'), now=reply('a','b','c','d','e');
  const node={querySelectorAll:()=>[...old.imgs,...now.imgs],classList:{add(){},toggle(){}}};
  const ctx=vm.createContext({$:()=>node,V:{list:[],i:0},showViewerImg(){}});
  vm.runInContext(block('function openViewer(','function closeViewer(')+block('function viewerStep(','function viewerAct('),ctx);
  const V=ctx.V;
  ctx.openViewer(now.imgs[1]);
  assert.deepEqual([...V.list],['a','b','c','d','e']); assert.equal(V.i,1);
  for(let k=0;k<9;k++) ctx.viewerStep(1);
  assert.equal(V.list[V.i],'e');
  for(let k=0;k<9;k++) ctx.viewerStep(-1);
  assert.equal(V.list[V.i],'a');
  ctx.openViewer(old.imgs[0]); assert.deepEqual([...V.list],['c','d']);
  ctx.openViewer({src:'d'}); assert.equal(V.list.length,5); assert.equal(V.i,3);
  ctx.openViewer({src:'x'}); assert.deepEqual([...V.list],['x']); assert.equal(V.i,0);
  ctx.openViewer({src:'n'},['m','n']); assert.equal(V.i,1);
});
