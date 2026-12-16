// 用真的滑鼠與鍵盤事件測校對工具的逐字稿欄（功能鈕、接受後到下一行、打字自動存、還原、快捷鍵、改講者）。
// 改了 static/index.html 的點選或版面之後跑一次，每一項都要是「正常」。
// 用法：先開測試站 python tests/ui/server.py（5078，假資料），再 node tests/ui/click.mjs <截圖要存的路徑，不含 .png>。需要 Chrome 或 Edge。
// 每次都要重開測試站：上一輪會把幾行改成已接受，不重開的話那幾項怎麼按都會顯示正常。
import { spawn } from 'node:child_process';
import { mkdtempSync, writeFileSync, existsSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
const shot = process.argv[2];
const sleep = ms => new Promise(r => setTimeout(r, ms));
const exe = ['C:/Program Files/Google/Chrome/Application/chrome.exe', 'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe', 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'].find(existsSync);
const chrome = spawn(exe, ['--headless=new', '--remote-debugging-port=9333', '--user-data-dir=' + mkdtempSync(join(tmpdir(), 'ui-')), '--window-size=1500,900', '--no-first-run', 'about:blank'], { stdio: 'ignore' });
let ws, seq = 0; const wait = new Map();
for (let i = 0; i < 60 && !ws; i++) {
  await sleep(250);
  try { const t = (await (await fetch('http://127.0.0.1:9333/json')).json()).find(x => x.type === 'page'); ws = new WebSocket(t.webSocketDebuggerUrl); await new Promise((r, j) => { ws.onopen = r; ws.onerror = j; }); } catch { ws = null; }
}
ws.onmessage = m => { const d = JSON.parse(m.data); if (d.id) { wait.get(d.id)?.(d); wait.delete(d.id); } };
const cdp = (method, params = {}) => new Promise(r => { const id = ++seq; wait.set(id, r); ws.send(JSON.stringify({ id, method, params })); });
const js = async e => { const r = await cdp('Runtime.evaluate', { expression: e, awaitPromise: true, returnByValue: true }); if (r.result.exceptionDetails) throw new Error(JSON.stringify(r.result.exceptionDetails).slice(0, 400)); return r.result.result.value; };
const mouse = (type, x, y) => cdp('Input.dispatchMouseEvent', { type, x, y, button: type === 'mouseMoved' ? 'none' : 'left', buttons: type === 'mousePressed' ? 1 : 0, clickCount: type === 'mouseMoved' ? 0 : 1 });
const center = sel => js(`(()=>{const r=document.querySelector(${JSON.stringify(sel)}).getBoundingClientRect();return [r.left+r.width/2,r.top+r.height/2]})()`);
const load = async () => { await cdp('Page.navigate', { url: 'http://127.0.0.1:5078/#2026-01-05_測試會議' }); await sleep(500); await cdp('Page.reload'); for (let i = 0; i < 40; i++) { await sleep(200); if (await js(`document.querySelectorAll('.row').length`) === 40) break; } await sleep(300); };
// 像人一樣：先滑到那一行，再滑到按鈕上，按下，隔一下放開
const click = async (id, sel) => {
  let [x, y] = await center(`.row[data-id="${id}"] textarea`); await mouse('mouseMoved', x, y); await sleep(120);
  [x, y] = await center(`.row[data-id="${id}"] ${sel}`); await mouse('mouseMoved', x, y); await sleep(120);
  [x, y] = await center(`.row[data-id="${id}"] ${sel}`); await mouse('mouseMoved', x, y); await sleep(60);
  if (!await js(`!!document.elementFromPoint(${x},${y})?.closest('.row[data-id="${id}"]')`)) throw new Error(`測試寫錯了：第 ${id} 行的 ${sel} 不在畫面上`);
  await mouse('mousePressed', x, y); await sleep(80); await mouse('mouseReleased', x, y);
};
const status = id => js(`P.segments[${id}].status`);
const focus = () => js(`+(document.querySelector('.row.focus')?.dataset.id ?? -1)`);
const top = id => js(`document.querySelector('.row[data-id="${id}"]').getBoundingClientRect().top`);
const say = (ok, what, more = '') => console.log(ok ? '正常' : '有問題', '｜', what, more);
await cdp('Page.enable'); await cdp('Runtime.enable');

//------------------------------------------------------------------------
await load();
let a = []; for (const id of [2, 3, 4, 5]) { const [x, y] = await center(`.row[data-id="${id}"] textarea`); await mouse('mouseMoved', x, y); await sleep(100); a.push(await top(6)); }
say(new Set(a.map(Math.round)).size === 1, '滑鼠滑過各行時，下面的行會不會跳動', `第 6 行的位置 ${a.map(Math.round)}`);

await load(); await click(2, 'textarea'); await sleep(200); await click(5, 'button[data-act=accept]'); await sleep(900);
say(await status(5) === 'accepted', '選到第 2 行時，按第 5 行的「接受」', `狀態 ${await status(5)}`);

await load(); await click(0, 'textarea'); await sleep(200); await click(1, 'button[data-act=fix]'); await sleep(1200);
say(await js(`P.segments[1].fixes[0].status`) === 'accepted', '選到第 0 行時，按第 1 行錯字建議的「接受」', await js(`P.segments[1].fixes[0].status`));

for (const [where, edge] of [['上緣', 'top'], ['下緣', 'bottom']]) {
  await load(); await click(2, 'textarea'); await sleep(200);
  const id = 20;   // 捲到這一行有一點點超出畫面，但按鈕看得到
  await js(`(()=>{const b=scroller.getBoundingClientRect(),el=rowEl(${id});el.classList.add('focus');const r=el.getBoundingClientRect();scroller.scrollTop+=${edge === 'top' ? 'r.top-b.top+4' : 'r.bottom-b.bottom-4'};el.classList.remove('focus')})()`);
  await sleep(200); await click(id, 'button[data-act=accept]'); await sleep(900);
  say(await status(id) === 'accepted', `那一行有一點超出畫面${where}時按「接受」`, `狀態 ${await status(id)}`);
}

await load(); await click(1, 'button[data-act=accept]');
{ const [x, y] = await center('.row[data-id="5"] textarea'); await mouse('mouseMoved', x, y); await mouse('mousePressed', x, y); await sleep(60); await mouse('mouseReleased', x, y); }
const mid = await focus(); await sleep(1200);
say(mid === 5 && await focus() === 5 && await status(1) === 'accepted', '按第 1 行「接受」後馬上點第 5 行，會不會被拉回去', `點完選到第 ${mid} 行，存好後選到第 ${await focus()} 行；第 1 行 ${await status(1)}`);

await load(); await click(3, 'button[data-act=accept]'); await sleep(1000);
say(await focus() === 4, '按「接受」後自動到下一行', `選到第 ${await focus()} 行`);

await load(); await click(5, 'textarea'); await sleep(300);
const [mx, my] = await center('.row[data-id="8"] textarea'); await mouse('mouseMoved', mx, my); await sleep(200);
const png = await cdp('Page.captureScreenshot', { format: 'png' }); writeFileSync(shot + '.png', Buffer.from(png.result.data, 'base64'));
// 其他功能鈕與鍵盤
await load(); await click(1, 'textarea'); await sleep(150); await click(4, 'button[data-act=play]'); await sleep(500);
say(await js(`rowEl(4).classList.contains('playing') && !audio.paused`), '按「播放」');
await js(`rowEl(2).querySelector('textarea').focus()`); await cdp('Input.insertText', { text: '改' }); await sleep(1300);
const edited = await status(2); await click(2, 'button[data-act=revert]'); await sleep(1200);
say(edited === 'edited' && await status(2) === 'pending' && await js(`P.segments[2].text === P.segments[2].text_orig`), '打字會自動存，按「還原」會改回來', `${edited} → ${await status(2)}`);
await js(`rowEl(3).querySelector('textarea').focus()`);
for (const type of ['keyDown', 'keyUp']) await cdp('Input.dispatchKeyEvent', { type, key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, modifiers: 2 });
await sleep(1200);
say(await status(3) === 'accepted' && await js(`document.activeElement === rowEl(4).querySelector('textarea')`), 'Ctrl+Enter 接受並把游標移到下一行', `選到第 ${await focus()} 行`);
await load(); await js(`(()=>{const x=rowEl(2).querySelector('select');x.value='講者A';x.dispatchEvent(new Event('change',{bubbles:true}))})()`); await sleep(900);
say(await js(`P.segments[2].speaker`) === '講者A', '改這一行的講者');
ws.close(); chrome.kill(); process.exit(0);
