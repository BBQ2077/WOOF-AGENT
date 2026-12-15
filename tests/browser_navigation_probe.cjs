const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
// 用 Chromium 實測設定頁切回對話、慢速歷史載入、快速切換與背景串流。
// 執行：node tests/browser_navigation_probe.cjs（先安裝 playwright；WOOF_CHROMIUM 可指定本機 Chromium）。
const root = path.resolve(process.argv[2] || path.join(__dirname, '..'), 'web/dist');
const wait = ms => new Promise(r=>setTimeout(r,ms));
const ss = ['a','b','c'].map(id => ({id, title:'Chat '+id.toUpperCase(), engine_state:{}, created:1, updated:1, busy:id==='a'}));
const content = (id, text) => ({id, role:'user', content:[{type:'text',text}], meta:{},created:1});
const server = http.createServer((req,res)=>{
  const u = new URL(req.url,'http://localhost');
  const s = u.pathname.match(/^\/api\/sessions\/([abc])\/messages$/);
  const reply = obj => {res.setHeader('Content-Type','application/json'); res.end(JSON.stringify(obj));};
  if(s){
    hits[s[1]]++;
    const send = ()=>reply([content(1,'history '+s[1])]);
    if(s[1]!=='a'||hits.a>1) setTimeout(send, 1800);
    else send();
    return;
  }
  if(u.pathname.startsWith('/api/')){
    const map = {'/api/session':{},'/api/ui-prefs':{values:{}},'/api/state':{models:[],vendors:[],plugins:[],keys:[],running:['a']},'/api/sessions':ss,'/api/groups':[],'/api/settings':{models:[],vendors:[],keys:[],allowed_dirs:[],discovery:[]},'/api/tasks':[],'/api/workspace':{workdir:''},'/api/plugins':[],'/api/cron':{jobs:[]},'/api/usage':{daily:[],by_model:[],input_tokens:0,output_tokens:0,calls:0},'/api/permissions/settings':{}};
    reply(map[u.pathname]||{});
    return;
  }
  const f=path.join(root,u.pathname==='/'?'index.html':u.pathname);
  if(!f.startsWith(root)||!fs.existsSync(f)||!fs.statSync(f).isFile()){res.writeHead(404);res.end();return;}
  res.setHeader('Content-Type',({'.js':'text/javascript','.css':'text/css','.html':'text/html','.svg':'image/svg+xml'})[path.extname(f)]||'application/octet-stream');
  fs.createReadStream(f).pipe(res);
});
const hits={a:0,b:0,c:0};
(async()=>{
 await new Promise(r=>server.listen(0,'127.0.0.1',r));
 const browser=await chromium.launch({executablePath:process.env.WOOF_CHROMIUM,headless:true,args:['--no-sandbox']});
 try{
  const page=await browser.newPage(); let socket;
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  await page.routeWebSocket('**/ws?*',ws=>{socket=ws});
  await page.addInitScript(()=>{localStorage.setItem('woof.tabs','["a"]');localStorage.setItem('woof.tab','0');});
  await page.goto(`http://127.0.0.1:${server.address().port}/`);
  const opt = {timeout:3500};
  await page.getByText('history a',{exact:true}).waitFor(opt);
  await page.locator('#navSet').click(); await page.locator('#setView.on').waitFor(opt);
  const start = Date.now();
  await page.locator('.item[data-sid="a"]').click();
  await page.locator('#chatView').waitFor({timeout:process.env.WOOF_BASELINE ? 4500 : 750});
  const cached=Date.now()-start;
  if(process.env.WOOF_BASELINE) {
    assert.equal(hits.a,2); assert.ok(cached >= 1700);
    assert.deepEqual(errors,[]);
    console.log('基準：同一對話耗時 '+cached+' ms（歷史 API 延遲 1.8 秒，多抓一次歷史）');
    return;
  }
  assert.equal(hits.a,1,'同一對話重新抓了歷史');
  assert.match(await page.locator('#chat').innerText(),/history a/);
  await page.locator('#navSet').click(); await page.locator('#setView.on').waitFor(opt);
  await page.locator('.item[data-sid="b"]').click();
  await page.getByText('正在載入對話…',{exact:true}).waitFor({timeout:750});
  await page.locator('.item[data-sid="c"]').click();
  await page.getByText('正在載入對話…',{exact:true}).waitFor({timeout:750});
  socket.send(JSON.stringify({type:'message',session_id:'c',message:content(3,'new live c')}));
  await page.getByText('history c',{exact:true}).waitFor(opt);
  assert.match(await page.locator('#chat').innerText(),/new live c/);
  assert.doesNotMatch(await page.locator('#chat').innerText(),/history b/);
  await page.locator('#navSet').click(); await page.locator('#setView.on').waitFor(opt);
  const n=await page.evaluate(()=>{ window.__mut=0;new MutationObserver(()=>window.__mut++).observe(document.querySelector('#chat'),{subtree:true,childList:true,characterData:true});return window.__mut; });
  socket.send(JSON.stringify({type:'message',session_id:'c',message:content(4,'while settings open')}));
  await wait(90);
  assert.equal(await page.evaluate(()=>window.__mut),n);
  await page.locator('.item[data-sid="c"]').click();
  await page.getByText('while settings open',{exact:true}).waitFor(opt);
  assert.deepEqual(errors,[]);
  console.log('通過：忙碌對話立即切回，耗時 '+cached+' ms（含 Playwright 點擊），歷史只抓一次');
  console.log('通過：慢速歷史先顯示載入；舊點擊不改目前對話；串流訊息保留；隱藏畫面略過重畫');
 } finally { await browser.close(); server.close(); }
})().catch(err=>{console.error(err);server.close();process.exitCode=1});
