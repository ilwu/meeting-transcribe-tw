// 介面測試共用：開一個沒有畫面的 Chrome（或 Edge），用真的滑鼠與鍵盤事件操作。
import { spawn } from 'node:child_process';
import { mkdtempSync, existsSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

export async function open(port) {
  //====================================
  // 啟動瀏覽器並接上控制的管道
  //====================================
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const exe = ['C:/Program Files/Google/Chrome/Application/chrome.exe', 'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe', 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'].find(existsSync);
  const chrome = spawn(exe, ['--headless=new', `--remote-debugging-port=${port}`, '--user-data-dir=' + mkdtempSync(join(tmpdir(), 'ui-')), '--window-size=1500,900', '--no-first-run', 'about:blank'], { stdio: 'ignore' });
  let ws, seq = 0; const wait = new Map(), errors = [];
  for (let i = 0; i < 60 && !ws; i++) {
    await sleep(250);
    try { const t = (await (await fetch(`http://127.0.0.1:${port}/json`)).json()).find(x => x.type === 'page'); ws = new WebSocket(t.webSocketDebuggerUrl); await new Promise((r, j) => { ws.onopen = r; ws.onerror = j; }); } catch { ws = null; }
  }
  ws.onmessage = m => {
    const d = JSON.parse(m.data);
    if (d.id) { wait.get(d.id)?.(d); wait.delete(d.id); }
    if (d.method === 'Runtime.exceptionThrown') errors.push((d.params.exceptionDetails.exception?.description ?? d.params.exceptionDetails.text).slice(0, 200));
    if (d.method === 'Page.javascriptDialogOpening') cdp('Page.handleJavaScriptDialog', { accept: true });
  };
  //====================================
  // 操作用的函式
  //====================================
  const cdp = (method, params = {}) => new Promise(r => { const id = ++seq; wait.set(id, r); ws.send(JSON.stringify({ id, method, params })); });
  const js = async e => { const r = await cdp('Runtime.evaluate', { expression: e, awaitPromise: true, returnByValue: true }); if (r.result.exceptionDetails) throw new Error(JSON.stringify(r.result.exceptionDetails).slice(0, 400)); return r.result.result.value; };
  const mouse = (type, x, y) => cdp('Input.dispatchMouseEvent', { type, x, y, button: type === 'mouseMoved' ? 'none' : 'left', buttons: type === 'mousePressed' ? 1 : 0, clickCount: type === 'mouseMoved' ? 0 : 1 });
  const center = sel => js(`(()=>{const r=document.querySelector(${JSON.stringify(sel)}).getBoundingClientRect();return [r.left+r.width/2,r.top+r.height/2]})()`);
  const key = async (name, code, modifiers = 0) => { for (const type of ['keyDown', 'keyUp']) await cdp('Input.dispatchKeyEvent', { type, key: name, code: name, windowsVirtualKeyCode: code, modifiers }); };
  const until = async (e, ms = 6000) => { for (const end = Date.now() + ms; Date.now() < end; await sleep(100)) if (await js(e)) return true; return false; };
  const say = (ok, what, more = '') => console.log(ok ? '正常' : '有問題', '｜', what, more);
  const close = () => { ws.close(); chrome.kill(); process.exit(0); };
  await cdp('Page.enable'); await cdp('Runtime.enable');
  return { cdp, js, mouse, center, key, until, sleep, say, close, errors };
}
