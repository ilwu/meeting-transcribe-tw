// 用真的滑鼠與鍵盤事件測整理稿模式的會議紀錄：流程列、要確認的重點、直接改字、名字跟著換、中間切到別場。
// 用法：先開測試站 python tests/ui/server.py（5078，假資料、假的模型），再 node tests/ui/notes.mjs <截圖要存的路徑，不含 .png>。每次都要重開測試站。
import { writeFileSync } from 'node:fs';
import { open } from './browser.mjs';
const shot = process.argv[2];
const { cdp, js, mouse, center, key, until, sleep, say, close, errors } = await open(9337);
const A = '2026-01-05_測試會議', B = '2026-01-04_另一場';
const press = async sel => {
  await js(`document.querySelector(${JSON.stringify(sel)}).scrollIntoView({block:'nearest'})`);
  const [x, y] = await center(sel); await mouse('mouseMoved', x, y); await mouse('mousePressed', x, y); await sleep(80); await mouse('mouseReleased', x, y);
};
const openMeeting = async n => { await js(`loadProject(${JSON.stringify(n)})`); await until(`name === ${JSON.stringify(n)}`); await sleep(400); };
const steps = () => js(`[...document.querySelectorAll('#steps button')].map(b => (b.classList.contains('ok') ? '✓' : b.classList.contains('now') ? '→' : '') + b.textContent.slice(1)).join('｜')`);
const body = () => js(`$('#notesBody').textContent`);
const bar = () => js(`document.querySelector('#meetings [data-p="${A}"] [title]').title`);
const edit = async (path, text) => { await press(`.ed[data-path="${path}"]`); await sleep(150); await cdp('Input.dispatchKeyEvent', { type: 'keyDown', key: 'a', code: 'KeyA', windowsVirtualKeyCode: 65, modifiers: 2, commands: ['selectAll'] }); if (text) await cdp('Input.insertText', { text }); else await key('Delete', 46); await sleep(60); };

//------------------------------------------------------------------------
// 照著流程走
//------------------------------------------------------------------------
await cdp('Page.navigate', { url: 'http://127.0.0.1:5078/' }); await until(`typeof P !== 'undefined' && !!P`);
await openMeeting(A);
await press('#modes [data-mode=readable]'); await sleep(200); await press('#makeReadable'); await until('!!READ'); await sleep(300);
say((await steps()).startsWith('→取名字 1/2｜會議紀錄'), '流程列從取名字開始', await steps());
await press('#steps [data-step=notes]'); await sleep(200);
await press('#makeNotes'); await sleep(200); await openMeeting(B); await sleep(1800);
say(await js(`NOTES === null`) && (await body()).includes('尚未整理'), '整理中切到別場，不會顯示到別場');
await openMeeting(A);
say(await until(`NOTES?._meta.checks.length === 2`) && await js(`NOTES._meta.source`) === 'readable', '從整理稿整理，列出要確認的重點', await js(`$('.checks b').textContent`));
say(await bar() === '重點確認 0／2 處', '左欄顯示重點確認了幾處', await bar());
{ const png = await cdp('Page.captureScreenshot', { format: 'png' }); writeFileSync(shot + '.png', Buffer.from(png.result.data, 'base64')); }

//------------------------------------------------------------------------
// 確認重點
//------------------------------------------------------------------------
await press('.check .ts'); await sleep(500);
say(Math.abs(await js('audio.currentTime') - 30) < 2.5 && await js(`paraEl(3).classList.contains('playing')`), '點重點的時間，中間播放那一段'); await js('audio.pause()');
await press('.check [data-check="3"]'); await sleep(700);
say(await js(`NOTES._meta.checks.length === 1 && !paraEl(3).classList.contains('shaky')`) && await bar() === '重點確認 1／2 處', '按「沒問題」：清單、整理稿、進度一起更新', await bar());
await press(`#readableBody .para[data-i="10"] p`); await sleep(200); await cdp('Input.insertText', { text: '改過' }); await js('document.activeElement.blur()'); await sleep(900);
say(await js(`NOTES._meta.checks.length === 0`) && (await body()).includes('內容後來改過') && (await steps()).includes('✓確認重點 2/2'), '在整理稿改好那一段：算確認完，用到它的待辦標出來', await steps());

//------------------------------------------------------------------------
// 直接改會議紀錄
//------------------------------------------------------------------------
await edit('decisions.0.text', '改過的決議'); await key('Enter', 13); await sleep(500);
say(await js(`NOTES.decisions[0].text`) === '改過的決議', '點文字改，Enter 存檔');
await edit('decisions.0.text', '不要的字'); await key('Escape', 27); await sleep(400);
say(await js(`NOTES.decisions[0].text`) === '改過的決議' && (await body()).includes('改過的決議'), 'Esc 取消，不會存');
await edit('action_items.0.due', ''); await js('document.activeElement.blur()'); await sleep(500);
say(await js(`NOTES.action_items[0].due`) === '', '期限可以清空');
await edit('decisions.1.text', ''); await js('document.activeElement.blur()'); await sleep(700);
say(await js(`NOTES.decisions.length`) === 1, '內容清空，問過之後刪掉那一條');
await press('[data-skip="0"]'); await sleep(500);
say(await js(`NOTES.review_items.length`) === 0, '待確認的問題可以按「不用問」');
await js(`(()=>{const x=[...document.querySelectorAll('#speakers .spk')].find(e=>e.dataset.l==='講者B').querySelector('input');x.value='陳大文';x.dispatchEvent(new Event('change'))})()`); await sleep(1200);
say(await js(`NOTES.action_items[0].owner === '陳大文' && NOTES.summary.startsWith('陳大文')`) && (await steps()).startsWith('✓取名字 2/2'), '取名字，會議紀錄裡的名字跟著換', await steps());

//------------------------------------------------------------------------
// 換成逐字稿模式
//------------------------------------------------------------------------
await press('#modes [data-mode=transcript]'); await sleep(400);
say(await js(`$('#makeNotes').title`) === '從逐字稿整理' && await bar() === '逐字稿校對 0／40 行' && !await js(`$('#steps').getBoundingClientRect().height`), '逐字稿模式：從逐字稿整理，進度看校對行數，沒有流程列', await bar());
await press('#rtabs [data-tab=notes]'); await sleep(200); await press('#makeNotes'); await until(`NOTES._meta.source === 'transcript'`); await sleep(200);
say(await js(`NOTES.decisions.length`) === 2 && !(await body()).includes('要確認的重點'), '重新整理（改過會先問）');
await press('#modes [data-mode=readable]'); await sleep(600);
say((await body()).includes('這份是從逐字稿整理的'), '切回整理稿，提醒這份不是從整理稿來的');
say(!errors.length, '沒有 JavaScript 錯誤', errors.join('／'));
close();
