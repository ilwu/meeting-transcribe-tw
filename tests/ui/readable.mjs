// 用真的滑鼠與鍵盤事件測整理稿模式：切換模式、看、改、確認、還原、重新整理、中間切到別場。
// 用法：先開測試站 python tests/ui/server.py（5078，假資料、假的模型），再 node tests/ui/readable.mjs <截圖要存的路徑，不含 .png>。每次都要重開測試站。
import { writeFileSync } from 'node:fs';
import { open } from './browser.mjs';
const shot = process.argv[2];
const { cdp, js, mouse, center, key, until, sleep, say, close, errors } = await open(9334);
const A = '2026-01-05_測試會議', B = '2026-01-04_另一場';
const mode = m => press(`#modes [data-mode=${m}]`);
const shown = sel => js(`document.querySelector(${JSON.stringify(sel)}).getBoundingClientRect().height > 0`);
const at = i => `#readableBody .para[data-i="${i}"]`;
// 捲到看得見，按下、隔一下、放開
const press = async sel => {
  await js(`document.querySelector(${JSON.stringify(sel)}).scrollIntoView({block:'nearest'})`);
  const [x, y] = await center(sel); await mouse('mouseMoved', x, y); await mouse('mousePressed', x, y); await sleep(80); await mouse('mouseReleased', x, y);
};
const type = async text => { await cdp('Input.insertText', { text }); await sleep(60); };
const q = i => js(`JSON.stringify(READ.paragraphs[${i}])`).then(JSON.parse);
const editing = () => js(`!!document.querySelector('.para.editing')`);
const top = i => js(`document.querySelector(${JSON.stringify(at(i))}).getBoundingClientRect().top`);
const openMeeting = async n => { await js(`loadProject(${JSON.stringify(n)})`); await until(`name === ${JSON.stringify(n)}`); await sleep(400); };

//------------------------------------------------------------------------
// 看
//------------------------------------------------------------------------
await cdp('Page.navigate', { url: 'http://127.0.0.1:5078/' }); await until(`typeof P !== 'undefined' && !!P`);
await openMeeting(A);
say(await shown('#list .row') && !await shown('#reader') && await js(`$('#export').textContent`) === '匯出逐字稿', '還沒有整理稿的會議，打開是逐字稿');
await mode('readable'); await sleep(300);
say(await js(`$('#readableBody').textContent.includes('還沒有整理稿')`) && await js(`$('#export').disabled`) && !await shown('#filters') && !await shown('#rtabs [data-tab=tools]'), '切到整理稿：有說明，逐字稿的篩選與 AI 工具收起來');
await press('#makeReadable'); await sleep(200);
say(await js(`$('#makeReadable').disabled`), '整理中按鈕不能再按');
await openMeeting(B);
const other = await shown('#list .row'); await mode('readable'); await sleep(200);
const free = await js(`!$('#makeReadable').disabled`); await sleep(2500);
say(other, '每場各自記住模式');
say(free && await js(`$('#readableBody').textContent.includes('還沒有整理稿')`), '整理中切到別場：別場可以按，整理好的不會顯示到別場');
await openMeeting(A);
say(await until(`READ?.paragraphs.length > 20`) && await shown('#reader .para'), '回到原本那場，直接是整理稿', await js(`$('#readableStat').textContent`));
await press(at(6) + ' .ts'); await sleep(500);
say(Math.abs(await js('audio.currentTime') - (await q(6)).start) < 2.5 && await js(`paraEl(6).classList.contains('playing')`), '點時間從那裡播放');
await key('Space', 32, 2); await sleep(200); const paused = await js('audio.paused'); await key('Space', 32, 2); await sleep(300);
say(paused && await js('!audio.paused'), 'Ctrl+空白 暫停與播放');
await js('audio.pause()');
await js(`focusId = 0`); await key('Enter', 13, 2); await sleep(700);
say(await js(`P.segments.every(s => s.status === 'pending')`), '整理稿模式按 Ctrl+Enter，不會去接受看不到的逐字稿');

//------------------------------------------------------------------------
// 切換模式：停在會議的同一個地方
//------------------------------------------------------------------------
await js(`paraEl(20).scrollIntoView({block: 'start'})`); await sleep(200); await mode('transcript'); await sleep(400);
const row = await js(`+document.querySelector('.row.focus').dataset.id`);
say(Math.abs(row - 20) <= 1 && await shown(`.row[data-id="${row}"]`), '切到逐字稿，停在同一個地方', `第 20 段 → 第 ${row} 行`);
await js(`rowEl(30).scrollIntoView({block: 'start'})`); await sleep(200); await mode('readable'); await sleep(700);
const seen = await js(`+topShown(reader, '.para').dataset.i`);
say(Math.abs(seen - 30) <= 1, '切回整理稿，也停在同一個地方', `第 30 行 → 第 ${seen} 段`);

//------------------------------------------------------------------------
// 改
//------------------------------------------------------------------------
const before = (await q(1)).text, gap = await top(2) - await top(1);
await press(at(1) + ' p'); await sleep(200);
say(await js(`document.activeElement.tagName`) === 'TEXTAREA' && Math.abs(await top(2) - await top(1) - gap) < 1, '點文字就能改，下面的段落不會跳');
{ const png = await cdp('Page.captureScreenshot', { format: 'png' }); writeFileSync(shot + '.png', Buffer.from(png.result.data, 'base64')); }
await type('加的字'); await press(at(3) + ' .ts'); await sleep(900);
say((await q(1)).text === before + '加的字' && Math.abs(await js('audio.currentTime') - (await q(3)).start) < 2.5, '點別段的時間：這段自動存，那段也有播放');
await js('audio.pause()');
await press(at(1) + ' p'); await sleep(150); await type('不要的字'); await key('Escape', 27); await sleep(400);
say((await q(1)).text === before + '加的字' && !await editing(), 'Esc 取消，打的字不會存');
await press(at(1) + ' p'); await sleep(150); await type('再加'); await key('Enter', 13, 2); await sleep(600);
say((await q(1)).text.endsWith('再加') && await js(`P.segments.every(s => s.status === 'pending')`), 'Ctrl+Enter 存檔，不會變成接受逐字稿');
await press(at(1) + ' p'); await sleep(150); await press(at(1) + ' .ts'); await sleep(400);
say(await editing() && await js('!audio.paused'), '改到一半點這段的時間，邊聽邊改');
await js('audio.pause()');
await js(`document.querySelector(${JSON.stringify(at(1) + ' select')}).focus()`); await sleep(150);
const kept = await editing();
const speaker = await js(`(()=>{const s=document.querySelector(${JSON.stringify(at(1) + ' select')});s.value=[...s.options].find(o=>!o.selected).value;return s.value})()`);
await js('document.activeElement.blur()'); await sleep(500);
say(kept && (await q(1)).speaker === speaker, '改講者', speaker);
await press(at(1) + ' [data-do=revert]'); await sleep(500);
say((await q(1)).text === before && !(await q(1)).edited, '還原成 AI 的版本');
const i = await js('READ.paragraphs.findIndex(needCheck)'), n = await js('READ.paragraphs.filter(needCheck).length');
await press(at(i) + ' [data-do=ok]'); await sleep(500);
say(await js('READ.paragraphs.filter(needCheck).length') === n - 1 && !await js(`document.querySelector(${JSON.stringify(at(i))}).classList.contains('shaky')`), '按「沒問題」不再提醒', `${n} → ${n - 1} 段`);

//------------------------------------------------------------------------
// 講者改名、合併
//------------------------------------------------------------------------
await js(`(()=>{const x=[...document.querySelectorAll('#speakers .spk')].find(e=>e.dataset.l==='講者B').querySelector('input');x.value='陳大文';x.dispatchEvent(new Event('change'))})()`); await sleep(900);
say(await js(`document.querySelector('#readableBody').textContent.includes('陳大文')`), '取名字，整理稿跟著換');
await js(`(()=>{const x=[...document.querySelectorAll('#speakers .spk')].find(e=>e.dataset.l==='講者B').querySelector('select');x.value='講者A';x.dispatchEvent(new Event('change'))})()`); await sleep(1500);
say(await js(`READ.paragraphs.every(x => x.speaker === '講者A' && !x.changed)`), '合併講者，整理稿跟著換，不會整份變成過期');

//------------------------------------------------------------------------
// 重新整理
//------------------------------------------------------------------------
await press(at(1) + ' p'); await sleep(150); await type('留著這段'); await js('document.activeElement.blur()'); await sleep(500);
const old = await js('READ._meta.id');
await press('#makeReadable'); await until(`READ._meta.id !== ${JSON.stringify(old)}`, 15000); await sleep(200);
say(await js(`READ.paragraphs.some(x => x.text.endsWith('留著這段')) && READ._meta.kept === 2`), '重新整理後，改過與確認過的留著', await js(`$('#toast').textContent`));
say(!errors.length, '沒有 JavaScript 錯誤', errors.join('／'));
close();
