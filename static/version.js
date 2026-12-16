// 版次，校對工具與錄音頁共用：畫在 <div id="version"> 裡，點開看最近改了什麼；要使用者做的事（重開、升級、重新整理）用橘字直接寫出來。
(() => {
  const box = document.getElementById('version');
  const esc = t => (t || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  let pageCommit = null, last = 0, retry = 0;

  const list = (title, rows) => rows.length ? `<h4>${title}</h4><ul>${rows.map(r => `<li><span>${esc(r.date.slice(5))}</span>${esc(r.title)}</li>`).join('')}</ul>` : '';

  async function check() {
    last = Date.now();
    let v;
    try { const r = await fetch('/api/version'); if (!r.ok) return; v = await r.json(); } catch { return; }   // 校對工具關掉了：維持原樣

    // 剛啟動時還在讀版次、還在問 GitHub，等一下再問
    if (v.checking && retry++ < 20) setTimeout(check, 3000);
    if (!v.ready) return;

    // 這個分頁是用哪一版開的。校對工具升級、重開之後，舊分頁的程式還是舊的，和新的後端搭不起來
    const commit = v.running ? v.running.commit : '';
    pageCommit ??= commit;
    const notice = pageCommit === commit ? v.notice : '校對工具換成新版了，請重新整理這個頁面';

    const open = box.querySelector('.ver-panel')?.classList.contains('open') ? ' open' : '';
    box.innerHTML = `<button class="ver" title="看最近改了什麼">${esc(v.label)}${notice ? `<b>● ${esc(notice)}</b>` : ''}</button>
      <div class="ver-panel${open}">
        ${notice ? `<p class="note">${esc(notice)}</p>` : ''}
        ${list(`還沒升級到的更新（${v.newer.length} 項）`, v.newer)}${list('最近的更新', v.recent)}
        <p class="muted mt-3">${v.engine ? `whisper 引擎：vibe-server ${esc(v.engine)}` : '沒有安裝 whisper'}${commit ? `　程式：${esc(commit)}` : ''}</p>
      </div>`;
  }

  box.addEventListener('click', e => { if (e.target.closest('.ver')) box.querySelector('.ver-panel').classList.toggle('open'); });
  document.addEventListener('click', e => { if (!box.contains(e.target)) box.querySelector('.ver-panel')?.classList.remove('open'); });
  // 分頁常常一開好幾天：切回來的時候再看一次
  window.addEventListener('focus', () => { if (Date.now() - last > 60000) check(); });
  check();
})();
