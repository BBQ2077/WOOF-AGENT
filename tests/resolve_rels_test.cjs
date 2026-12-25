// 回覆裡的檔名問後端實際位置：還沒回來時畫面再重畫，不重問同一個，回來後新畫的也要補上
const test = require('node:test'), assert = require('node:assert'), fs = require('node:fs'), path = require('node:path');
const src = fs.readFileSync(path.join(__dirname, '../web/dist/app.js'), 'utf8');
const code = src.slice(src.indexOf('const REL_CACHE'), src.indexOf('function cleanPath('));

function setup(api) {
  const S = { sid: 's1' };
  const fn = new Function('S', '$$', 'api', code + '; return resolveRels;')(S, (_, box) => box, api);
  const link = (rel) => ({ dataset: { rel }, cls: new Set(), get classList() { return { add: (c) => this.cls.add(c), remove: (c) => this.cls.delete(c) }; } });
  return { fn, link };
}

test('同一個檔名只問一次，後來重畫的連結也補上', async () => {
  const asked = []; let done;
  const { fn, link } = setup((m, u, b) => { asked.push(b.rels); return new Promise((r) => { done = r; }); });
  const a = link('a.txt'), b = link('a.txt'), c = link('沒有.txt');
  const p1 = fn([a, c]), p2 = fn([b]);
  assert.deepEqual(asked, [['a.txt', '沒有.txt']]);
  done({ paths: { 'a.txt': 'C:/x/a.txt', '沒有.txt': null } });
  await Promise.all([p1, p2]);
  assert.equal(a.dataset.path, 'C:/x/a.txt');
  assert.equal(b.dataset.path, 'C:/x/a.txt');
  assert.ok(c.cls.has('missing'));
  await fn([link('a.txt'), link('沒有.txt')]);
  assert.equal(asked.length, 1);
});

test('問失敗不標成找不到，下次重畫再問', async () => {
  let n = 0;
  const { fn, link } = setup(async () => { n += 1; if (n === 1) throw new Error('斷線'); return { paths: { 'a.txt': 'C:/x/a.txt' } }; });
  const a = link('a.txt');
  await fn([a]);
  assert.equal(a.cls.size, 0);
  await fn([a]);
  assert.equal(a.dataset.path, 'C:/x/a.txt');
});
