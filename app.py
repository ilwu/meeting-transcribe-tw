#!/usr/bin/env python3
"""逐字稿校對工具（本機網頁）。啟動: python app.py  然後開 http://127.0.0.1:5077"""
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, abort, jsonify, request, send_file, send_from_directory

ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT / "pipeline"))
sys.path.append(str(ROOT / "utils"))
from run import FALLBACK_MODEL, glossary  # noqa: E402  共用備援模型與詞彙表讀取
import recorder  # noqa: E402  實體會議錄音
import notes as notes_mod  # noqa: E402  會議紀錄
import readable  # noqa: E402  整理稿
import correct as correct_mod  # noqa: E402  錯字建議
import fillers as fillers_mod  # noqa: E402  清語助詞
import voiceprints  # noqa: E402  聲紋
import version  # noqa: E402  版次
import engine  # noqa: E402  whisper 的引擎裝的是哪一版
from bundled import use_bundled_ffmpeg  # noqa: E402
use_bundled_ffmpeg()


def seed_meetings(meetings, demo):
    """全新安裝第一次啟動：建立會議資料夾（錄音、待轉錄清單都要它在），並放進示範會議，打開就有一場可以試。
    只在資料夾還不存在時做：使用者之後把示範會議刪掉，不會再跑回來。"""
    if meetings.exists():
        return

    #====================================
    # 先在旁邊的暫存資料夾備好
    #====================================
    # 複製到一半被中斷（當機、被關掉）時 meetings/ 還不存在，下次啟動會重來，不會留下殘缺的示範會議
    staging = meetings.with_name(meetings.name + ".tmp")
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    for project in sorted(demo.glob("*/project.json")):
        shutil.copytree(project.parent, staging / project.parent.name)

    #====================================
    # 整包換成正式的名字
    #====================================
    staging.rename(meetings)


# 校對專案：每個資料夾一個 project.json，專案名稱即資料夾名
PROJECT_GLOBS = ["meetings/*/project.json", "research/projects/*/project.json"]
app = Flask(__name__, static_folder=str(ROOT / "static"), static_url_path="/static")
_lock = threading.Lock()


@app.before_request
def only_own_page():
    """只接受這台電腦上、這個工具自己的頁面發來的請求。
    綁在 127.0.0.1 只擋得住別台電腦：瀏覽器允許使用者正在看的任何網站對 127.0.0.1 發請求，
    而這個工具會錄音、存會議內容、呼叫要錢的 API。"""
    #====================================
    # Host 必須是本機
    #====================================
    # 外面的網域可以臨時指到 127.0.0.1（DNS rebinding），瀏覽器會把這裡當成那個網站自己的，讀得到回應
    if urlsplit("//" + request.host).hostname not in ("127.0.0.1", "localhost", "::1"):
        abort(403)

    #====================================
    # 判斷是不是自己的頁面發的
    #====================================
    # 沒有這些標頭的是命令列工具（自我檢查、curl），不是瀏覽器裡別的網站，放行
    origin, site = request.headers.get("Origin"), request.headers.get("Sec-Fetch-Site")
    foreign = (origin is not None and origin != f"{request.scheme}://{request.host}") or site not in (None, "same-origin", "none")

    #====================================
    # 讀取：別的網站只能用連結開頁面，不能讀資料或把錄音嵌進去
    #====================================
    if request.method in ("GET", "HEAD"):
        # 連過來只能是整頁開啟，不能放進框（iframe）裡：框裡的頁面算這個工具自己的來源，別的網站把它疊成透明的，
        # 騙使用者點一下就能開始錄音
        whole_page = request.headers.get("Sec-Fetch-Mode") == "navigate" and request.headers.get("Sec-Fetch-Dest") in (None, "document")
        if foreign and not whole_page:
            abort(403)
        return

    #====================================
    # 會改東西的請求：必須來自自己的頁面，而且是 JSON
    #====================================
    # 要求 JSON 是第二道：跨站請求帶不了這個標頭（瀏覽器會先問，這裡不答應），舊瀏覽器沒有來源標頭時靠它擋
    if foreign or request.mimetype != "application/json":
        abort(403)


@app.after_request
def same_origin_only(resp):
    # 請瀏覽器自己也擋：別的網站不能嵌入這裡的資源，也不能把這裡的頁面放進框裡（沒有 Sec-Fetch 標頭的舊瀏覽器靠這些）
    resp.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Content-Security-Policy"] = "frame-ancestors 'none'"
    return resp


def project_dirs():
    return {f.parent.name: f.parent for g in PROJECT_GLOBS for f in sorted(ROOT.glob(g))}


def pdir(name):
    d = project_dirs().get(name)
    if d is None:
        abort(404)
    return d


def audio_path(name, p):
    """project.json 的 audio 是相對於專案資料夾的路徑。"""
    return pdir(name) / p["audio"]


def load(name):
    return json.loads((pdir(name) / "project.json").read_text(encoding="utf-8"))


def save(name, p):
    #====================================
    # 寫入
    #====================================
    d = pdir(name)
    (d / "project.json").write_text(json.dumps(p, ensure_ascii=False, indent=1), encoding="utf-8")

    #====================================
    # 丟掉這一場的快取：修改時間的精度有限，存檔和上一次讀取隔太近時時間會一樣，快取分不出內容變了
    #====================================
    _overview_cache.pop(d, None)
    _search_cache.pop(d, None)


def spk_name(p, label):
    return p["speakers"].get(label, {}).get("name") or label


def fmt(s):
    return f"{int(s) // 60:02d}:{int(s) % 60:02d}"


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


# 啟動時載入的是哪一版、GitHub 上有沒有更新的。要記啟動當時的：資料夾裡的程式換新了、沒有重開的話，跑的還是舊的
VERSION = {"ready": False, "checking": True, "running": None, "newer": None}


def load_version():
    """在背景做：git 在慢的電腦上要好幾百毫秒，問 GitHub 沒有網路時會等更久，不能擋住啟動。"""
    VERSION.update(running=version.read(ROOT), ready=True)
    VERSION.update(newer=version.newer(ROOT), checking=False)


@app.get("/api/version")
def app_version():
    """版次、要使用者做的事（重開、再升級一次、有新版）、最近改了什麼。"""
    #====================================
    # 跑的是哪一版、資料夾裡是哪一版
    #====================================
    running, disk = VERSION["running"], version.read(ROOT)
    restart = bool(running and disk and running["commit"] != disk["commit"])
    newer = [] if restart else VERSION["newer"] or []    # 資料夾已經換新時，啟動時查到的「還沒升級到的」不準了

    #====================================
    # 要使用者做的事，只說一件：升級會連引擎一起換，換引擎也要重開，做了前面的，後面的就一起做到了
    #====================================
    update = "update.bat" if sys.platform == "win32" else "./update.sh"
    notice = ""
    if newer:
        notice = f"有新版可以升級（{len(newer)} 項更新）：關掉校對工具，執行 {update}"
    elif engine.usable(ROOT) and engine.todo(ROOT):
        notice = f"whisper 的引擎有新版：關掉校對工具，再執行一次 {update}"
    elif restart:
        notice = "程式已經更新，關掉校對工具、重新開啟才會用到"

    #====================================
    # 回傳
    #====================================
    installed = engine.server_exe(ROOT).exists()
    return jsonify({"ready": VERSION["ready"], "checking": VERSION["checking"], "running": running, "label": version.label(running),
                    "notice": notice, "newer": newer, "recent": version.changes(ROOT, running["commit"]) if running else [],
                    "engine": (engine.server_version(ROOT) or "舊版") if installed else None})


@app.get("/api/projects")
def projects():
    return jsonify(sorted(project_dirs()))


_overview_cache = {}                                     # 專案資料夾 → (幾個檔的 mtime, 摘要)


def _sort_key(kv):
    # 日期開頭的會議由新到舊，research/projects 的實驗專案（不是日期開頭）放最後
    return (kv[0][:4].isdigit(), kv[0])


def _check_progress(d, p):
    """用整理稿的會議看的進度：重點確認了幾處。沒有整理稿是 None；還沒做會議紀錄時不知道要確認什麼，total 是 None。"""
    r = readable.load(d)
    if r is None:
        return None
    n = notes_mod.load(d)
    if not n or n.get("_meta", {}).get("source") != "readable":
        return {"done": 0, "total": None}
    m = notes_mod.view(n, p, r)["_meta"]
    return {"done": m["check_total"] - len(m["checks"]), "total": m["check_total"]}


@app.get("/api/projects/overview")
def projects_overview():
    """左欄會議清單：標題、日期、長度、校對進度（依 mtime 快取，校對中每次存檔只重讀那一場）。"""
    out = []
    for name, d in sorted(project_dirs().items(), key=_sort_key, reverse=True):
        mj = d / "meeting.json"
        key = tuple(f.stat().st_mtime if f.exists() else 0 for f in (d / "project.json", mj, d / "readable.json", d / "notes.json"))
        cached = _overview_cache.get(d)
        if not cached or cached[0] != key:
            p = json.loads((d / "project.json").read_text(encoding="utf-8"))
            meta = json.loads(mj.read_text(encoding="utf-8")) if mj.exists() else {}
            dated = name[:4].isdigit()
            title = meta.get("title") or (name[11:] if dated else name)
            # 錄音頁的標題可能自己又打了日期；清單另有日期欄，開頭的日期不重複顯示
            title = re.sub(r"^\d{4}-\d{2}-\d{2}[-_ ]*", "", title) or title
            cached = (key, {"name": name, "title": title,
                            "date": meta.get("date") or (name[:10] if dated else ""),
                            "duration": meta.get("source", {}).get("duration_sec"),
                            "silent": meta.get("silent_ranges") if "silent_ranges" in meta else (
                                [[meta["silent_tail_from_sec"], meta.get("source", {}).get("duration_sec")]]
                                if meta.get("silent_tail_from_sec") else []),
                            "computer_audio": (meta.get("recording") or {}).get("computer_audio"),
                            "screen_aligned_by": (meta.get("screen") or {}).get("aligned_by"),
                            "check": _check_progress(d, p),
                            "done": sum(1 for s in p["segments"] if s["status"] != "pending"),
                            "total": len(p["segments"])})
            _overview_cache[d] = cached
        out.append(cached[1])
    return jsonify(out)


_search_cache = {}                                     # 專案資料夾 → (project.json 的 mtime, 每行 (id, start, 講者, 文字))
SEARCH_LIMIT = 300


@app.get("/api/search")
def search():
    """跨會議搜尋校對後的文字：空白分開的每個詞都要出現（不分大小寫），新的會議在前。"""
    #====================================
    # 解析關鍵字
    #====================================
    terms = [t.lower() for t in request.args.get("q", "").split()]
    if not terms:
        return jsonify({"results": [], "total": 0, "limit": SEARCH_LIMIT})

    #====================================
    # 逐場比對
    #====================================
    results, total = [], 0
    for name, d in sorted(project_dirs().items(), key=_sort_key, reverse=True):
        f = d / "project.json"
        mtime = f.stat().st_mtime
        cached = _search_cache.get(d)
        if not cached or cached[0] != mtime:          # 每打一個字就搜一次，沒改過的專案不重讀
            p = json.loads(f.read_text(encoding="utf-8"))
            cached = (mtime, [(s["id"], s["start"], spk_name(p, s["speaker"]), s["text"]) for s in p["segments"]])
            _search_cache[d] = cached
        for sid, start, speaker, text in cached[1]:
            low = text.lower()
            if all(t in low for t in terms):
                total += 1
                if len(results) < SEARCH_LIMIT:
                    results.append({"project": name, "id": sid, "start": start, "speaker": speaker, "text": text})

    #====================================
    # 回傳
    #====================================
    return jsonify({"results": results, "total": total, "limit": SEARCH_LIMIT})


@app.get("/api/project/<name>")
def project(name):
    p = load(name)
    tl = pdir(name) / "transcripts/screen_timeline.json"   # 影片會議的畫面時間軸（run.py 產生）
    p["timeline"] = json.loads(tl.read_text(encoding="utf-8")) if tl.exists() else []
    p["voiceprint_available"] = voiceprints.available()
    return jsonify(p)


@app.get("/api/project/<name>/notes")
def get_notes(name):
    d = pdir(name)
    n = notes_mod.load(d)
    return jsonify(notes_mod.view(n, load(name), readable.load(d)) if n else None)


@app.get("/api/project/<name>/notes/md")
def notes_md(name):
    """另存用的 Markdown：從 notes.json 現產，和面板顯示的一定是同一份。"""
    d = pdir(name)
    n = notes_mod.load(d)
    if not n:
        abort(404)
    return jsonify({"text": notes_mod.to_markdown(notes_mod.view(n, load(name), readable.load(d)))})


@app.post("/api/project/<name>/notes")
def make_notes(name):
    """整理會議紀錄（約 30～60 秒，同步執行）。source 是從整理稿或逐字稿整理；帶 answers 時是依「待確認」的回答重新整理。"""
    #====================================
    # 解析參數
    #====================================
    b = request.get_json(silent=True) or {}
    d = pdir(name)
    answers = {q: a.strip() for q, a in (b.get("answers") or {}).items() if a and a.strip()}
    previous = notes_mod.load(d) if answers else None
    source = b.get("source") or (previous or {}).get("_meta", {}).get("source", "transcript")
    template = b.get("template") or (previous or {}).get("_meta", {}).get("template", "general")
    if template not in notes_mod.TEMPLATES or source not in ("readable", "transcript"):
        abort(400)

    #====================================
    # 整理並存檔
    #====================================
    try:
        n = notes_mod.generate(d, template, answers or None, previous, source)
    except SystemExit as e:                          # generate 失敗時用 sys.exit 帶訊息
        return jsonify({"error": str(e)}), 502
    with _lock:
        notes_mod.save(d, n)
    return jsonify(notes_mod.view(n, load(name), readable.load(d)))


@app.post("/api/project/<name>/notes/item")
def amend_notes(name):
    """改會議紀錄的一處（內容見 notes.amend），回傳改完的整份。"""
    body = request.get_json()
    d = pdir(name)
    with _lock:
        #====================================
        # 畫面上的要和存的是同一份
        #====================================
        n = notes_mod.load(d)
        if not n or body.get("id") != n.get("_meta", {}).get("id"):
            return jsonify({"error": "會議紀錄已經重新整理過，請重開這個分頁再改"}), 409
        #====================================
        # 先把名字換成現在的再改：使用者看到、改的是換過名字的版本
        #====================================
        p = load(name)
        n = notes_mod.sync_names(n, p)
        problem = notes_mod.amend(n, body.get("path", ""), body.get("value", ""))
        if problem:
            return jsonify({"error": problem}), 400
        notes_mod.save(d, n)
    return jsonify(notes_mod.view(n, p, readable.load(d)))


@app.get("/api/project/<name>/readable")
def get_readable(name):
    r = readable.load(pdir(name))
    return jsonify(readable.view(r, load(name)) if r else None)


@app.get("/api/project/<name>/readable/md")
def readable_md(name):
    """另存用的 Markdown：和面板一樣現算要提醒的段落。"""
    #====================================
    # 讀取整理稿與標題
    #====================================
    r = readable.load(pdir(name))
    if not r:
        abort(404)
    meta = pdir(name) / "meeting.json"
    title = (json.loads(meta.read_text(encoding="utf-8")) if meta.exists() else {}).get("title") or name
    #====================================
    # 回傳
    #====================================
    return jsonify({"text": readable.to_markdown(r, load(name), title)})


@app.post("/api/project/<name>/readable")
def make_readable(name):
    """產生整理稿（一小時的會議約 1～2 分鐘，同步執行）。只寫 readable.json，不動逐字稿。"""
    #====================================
    # 整理並存檔
    #====================================
    d = pdir(name)
    try:
        r = readable.generate(d)
    except SystemExit as e:                          # generate 失敗時用 sys.exit 帶訊息
        return jsonify({"error": str(e)}), 502
    with _lock:
        readable.save(d, r)
    #====================================
    # 回傳：整理的這段時間逐字稿可能改過，所以重讀
    #====================================
    return jsonify(readable.view(r, load(name)))


@app.post("/api/project/<name>/readable/<int:i>")
def amend_readable(name, i):
    """改整理稿的一段（內容見 readable.amend），回傳改完的那一段。逐字稿不動。"""
    body = request.get_json()
    d = pdir(name)
    with _lock:
        #====================================
        # 畫面上的要和存的是同一份：重新整理過之後，同一個編號已經是別的段落
        #====================================
        r = readable.load(d)
        if not r or body.get("id") != r["_meta"].get("id") or i >= len(r["paragraphs"]):
            return jsonify({"error": "整理稿已經重新整理過，請重開這個分頁再改"}), 409
        #====================================
        # 修改並存檔
        #====================================
        p = load(name)
        problem = readable.amend(r["paragraphs"][i], body, p)
        if problem:
            return jsonify({"error": problem}), 400
        readable.save(d, r)
    return jsonify(readable.view(r, p)["paragraphs"][i])


@app.get("/record")
def record_page():
    return send_from_directory(app.static_folder, "record.html")


def _rec_call(fn, *a, **k):
    try:
        return jsonify(fn(*a, **k))
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 409
    except Exception as e:                               # 音效裝置的錯誤千奇百怪，不能變成 500 讓頁面只看到解析失敗
        import traceback
        with open(ROOT / "recorder.log", "a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {fn.__name__}\n{traceback.format_exc()}\n")
        return jsonify({"error": f"{type(e).__name__}: {e}（細節在 recorder.log）"}), 500


@app.get("/api/rec/devices")
def rec_devices():
    return jsonify(recorder.list_devices())


@app.get("/api/rec/status")
def rec_status():
    return jsonify(recorder.status())


@app.post("/api/rec/start")
def rec_start():
    b = request.get_json()
    return _rec_call(recorder.start, b.get("title", ""), b.get("device"), b.get("auto_transcribe", False))


@app.post("/api/rec/stop")
def rec_stop():
    b = request.get_json(silent=True) or {}
    return _rec_call(recorder.stop, b.get("next_title"))


@app.post("/api/rec/transcribe/<folder>")
def rec_transcribe(folder):
    """對還沒轉逐字稿、或後來才放進影片的會議資料夾執行 run.py（原始檔由 run.py 自動整理，已經做過的步驟會跳過）。"""
    st = recorder.status()
    if folder not in st["pending"] + st["screen_pending"]:
        abort(404)
    recorder.transcribe(recorder.MEETINGS / folder)
    return jsonify(recorder.status())


@app.post("/api/rec/finalize/<folder>")
def rec_finalize(folder):
    """合併上次沒正常結束的錄音。"""
    d = next((x.parent for x in recorder.unfinished() if x.parent.name == folder), None)
    if d is None:
        abort(404)
    threading.Thread(target=recorder.finalize, args=(d,), daemon=True).start()
    return jsonify(recorder.status())


@app.get("/frame/<name>/<path:fname>")
def frame(name, fname):
    return send_from_directory(pdir(name) / "frames", fname)


@app.get("/audio/<name>")
def audio(name):
    a = str(audio_path(name, load(name)))
    mime = "audio/mp4" if a.endswith((".m4a", ".mp4")) else None
    return send_file(a, conditional=True, mimetype=mime)


@app.post("/api/project/<name>/segment/<int:sid>")
def update_segment(name, sid):
    body = request.get_json()
    with _lock:
        p = load(name)
        s = p["segments"][sid]
        for k in ("text", "speaker", "status", "llm_suggestion"):
            if k in body:
                s[k] = body[k]
        if body.get("llm_suggestion") == "":       # 使用者忽略或還原了建議：批次重聽不要再送這行
            s["llm_tried"] = True
        if "text" in body and body["text"] != s["text_orig"] and s["status"] == "pending":
            s["status"] = "edited"
        if "text" in body and body["text"] == s["text_orig"]:
            s.pop("cleaned", None)                 # 還原成原文，就不再算清過語助詞
        s["updated"] = time.time()
        save(name, p)
    return jsonify(s)


@app.post("/api/project/<name>/speakers")
def speakers(name):
    body = request.get_json()
    with _lock:
        p = load(name)
        if body.get("op") == "rename":
            sp = p["speakers"].setdefault(body["label"], {})
            sp.update(name=body.get("name", ""), name_source="manual" if body.get("name") else "", voice_score=None,
                      voice_warning="")
            if voiceprints.available():              # 取名就記住這個人的聲音（背景算，約幾秒）
                threading.Thread(target=_enroll, args=(name, body["label"], body.get("name", "")), daemon=True).start()
        elif body.get("op") == "merge":
            src, dst = body["src"], body["dst"]
            for s in p["segments"]:
                if s["speaker"] == src:
                    s["speaker"] = dst
            p["speakers"].pop(src, None)
            r = readable.load(pdir(name))
            if r:
                readable.merge_speaker(r, src, dst)
                readable.save(pdir(name), r)
            n = notes_mod.load(pdir(name))
            if n:
                notes_mod.save(pdir(name), notes_mod.sync_names(n, p, {src: dst}))
        save(name, p)
    return jsonify(p["speakers"])


@app.post("/api/project/<name>/export")
def export(name):
    p = load(name)
    lines = [f"# {name} 校對版逐字稿", ""]
    corrections = []
    for s in p["segments"]:
        # 每行之間空一行，Markdown 才會分段顯示（單一換行會被併成同一段）
        lines += [f"**[{fmt(s['start'])}] {spk_name(p, s['speaker'])}**：{s['text']}", ""]
        if s["text"] != s["text_orig"]:
            corrections.append({"id": s["id"], "start": s["start"], "orig": s["text_orig"],
                                "fixed": s["text"], "whisper": s.get("text_whisper", "")})
    d = pdir(name)
    md = "\n".join(lines)
    # 會議資料夾裡一律留一份，頁面另存到使用者選的位置用回傳的 text
    (d / "corrected.md").write_text(md, encoding="utf-8")
    (d / "corrections.json").write_text(
        json.dumps({"speakers": p["speakers"], "corrections": corrections}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    done = sum(1 for s in p["segments"] if s["status"] != "pending")
    return jsonify({"md": (d / "corrected.md").relative_to(ROOT).as_posix(), "text": md, "corrections": len(corrections),
                    "done": done, "total": len(p["segments"])})


def _relisten(name, sid):
    """剪出該行前後 2 秒的音訊，連同上下文與詞彙表請 Gemini 重聽這一行。"""
    from transcribe_gemini import load_env, call
    load_env()
    key = os.environ["GEMINI_API_KEY"]
    p = load(name)
    segs = p["segments"]
    s = segs[sid]
    lo, hi = max(0, s["start"] - 2), s["end"] + 2
    tmp = Path(tempfile.gettempdir()) / f"relisten_{name}_{sid}.m4a"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(lo), "-t", str(hi - lo), "-i", str(audio_path(name, p)),
                    "-ac", "1", "-ar", "16000", "-c:a", "aac", "-b:a", "48k", str(tmp)], check=True)
    ctx_prev = "\n".join(f"{spk_name(p, x['speaker'])}：{x['text']}" for x in segs[max(0, sid - 3):sid])
    ctx_next = "\n".join(f"{spk_name(p, x['speaker'])}：{x['text']}" for x in segs[sid + 1:sid + 3])
    gl = glossary(pdir(name))  # 全域詞彙表 + 本場詞彙表
    whisper_line = f"另一個引擎聽到的是：{s['text_whisper']}\n\n" if s.get("text_whisper") else ""
    prompt = ("這是一場會議逐字稿的校對。附上的音訊片段涵蓋「目前這一行」及其前後各約 2 秒。\n"
              "請仔細聽，只重新轉寫「目前這一行」講的內容，輸出繁體中文（台灣用語）一行，"
              "保留原話、不要摘要、不要加任何說明。\n\n"
              f"前文：\n{ctx_prev}\n\n目前這一行（機器辨識，可能有誤）：{s['text']}\n\n"
              f"{whisper_line}後文：\n{ctx_next}\n\n專有名詞表：\n{gl}")
    data = base64.b64encode(tmp.read_bytes()).decode()
    tmp.unlink(missing_ok=True)
    body = {"contents": [{"role": "user", "parts": [
        {"inline_data": {"mime_type": "audio/m4a", "data": data}}, {"text": prompt}]}]}
    text, model, dt, resp, error = "", "", 0, {}, ""
    for model in ("gemini-3.6-flash", FALLBACK_MODEL):
        try:
            resp, dt = call(model, body, key)
        except OSError as e:                 # 連線中斷、逾時
            resp, dt = {"error": {"message": repr(e)}}, 0
        text = "".join(pt.get("text", "") for c in resp.get("candidates", [])
                       for pt in c.get("content", {}).get("parts", [])).strip()
        if text:
            break
        error = resp.get("error", {}).get("message", "")[:200]
    text = text.splitlines()[0].strip() if text else ""
    if "：" in text[:12]:
        text = text.split("：", 1)[1]
    blocked = resp.get("promptFeedback", {}).get("blockReason")
    # 只有拿到建議才覆寫；連線或 HTTP 錯誤時保留原本的建議，也不標記為已重聽，下次批次會再試
    if text or blocked:
        with _lock:
            p = load(name)
            if text:
                p["segments"][sid]["llm_suggestion"] = text
            p["segments"][sid]["llm_tried"] = True
            save(name, p)
    return {"suggestion": text, "model": model, "seconds": round(dt, 1), "blocked": blocked,
            "error": "" if text else error}


@app.post("/api/project/<name>/relisten/<int:sid>")
def relisten(name, sid):
    return jsonify(_relisten(name, sid))


@app.post("/api/project/<name>/fixes")
def find_fixes(name):
    """AI 找錯字（約 20～60 秒）：模型呼叫在鎖外做，回來後再在鎖內讀最新的專案合併，避免蓋掉這段時間的修改。"""
    #====================================
    # 呼叫模型找錯字
    #====================================
    found = correct_mod.suggest(pdir(name), load(name))

    #====================================
    # 合併進專案
    #====================================
    with _lock:
        p = load(name)
        n = correct_mod.merge(p, found)
        save(name, p)
    return jsonify({"new": n, "segments": sum(1 for s in p["segments"] if any(x.get("status") == "pending" for x in s.get("fixes", [])))})


@app.post("/api/project/<name>/fillers")
def clean_fillers(name):
    """清語助詞（規則加模型，約 20～60 秒）：模型在鎖外跑，回來後只套用到這段時間沒被動過、仍未處理的行。"""
    #====================================
    # 規則與模型清理
    #====================================
    found = fillers_mod.clean(pdir(name), load(name))

    #====================================
    # 合併進專案
    #====================================
    with _lock:
        p = load(name)
        n = 0
        for s in p["segments"]:
            before, after = found.get(s["id"], (None, None))
            if before is None or s["status"] != "pending" or s["text"] != before:
                continue
            s["text"], s["cleaned"] = after, True
            for f in s.get("fixes", []):
                if f.get("status") == "pending" and f["original"] not in after:
                    f["status"] = "stale"             # 錯字建議的原文片段被清掉了
            n += 1
        save(name, p)
    return jsonify({"cleaned": n, "segments": p["segments"]})


@app.post("/api/project/<name>/fillers/undo")
def undo_fillers(name):
    """復原清語助詞：只改回還沒處理的行；清過之後使用者又改過或接受的，以使用者為準不動。"""
    with _lock:
        p = load(name)
        n = 0
        for s in p["segments"]:
            if s.get("cleaned") and s["status"] == "pending":
                s["text"] = s["text_orig"]
                del s["cleaned"]
                n += 1
        save(name, p)
    return jsonify({"undone": n, "segments": p["segments"]})


@app.post("/api/project/<name>/segment/<int:sid>/fix")
def apply_fix(name, sid):
    """接受或忽略一則錯字建議；all=true 時同一組「原文→建議」在全部的行一起處理。
    接受過的記進 project["learned"]，供詞彙表建議使用。"""
    #====================================
    # 解析參數
    #====================================
    b = request.get_json()
    action, idx = b.get("action"), int(b.get("index", -1))
    if action not in ("accept", "dismiss"):
        abort(400)

    with _lock:
        #====================================
        # 找出要處理的建議
        #====================================
        p = load(name)
        segs = p["segments"]
        fixes = segs[sid].get("fixes", [])
        if not 0 <= idx < len(fixes):
            abort(404)
        pair = (fixes[idx]["original"], fixes[idx]["suggestion"])
        targets = [(s, f) for s in segs for f in s.get("fixes", [])
                   if f.get("status") == "pending" and (f["original"], f["suggestion"]) == pair
                   and (b.get("all") or s["id"] == sid)]

        #====================================
        # 套用
        #====================================
        changed = []
        for s, f in targets:
            if action == "dismiss":
                f["status"] = "dismissed"
            elif f["original"] in s["text"]:
                s["text"] = s["text"].replace(f["original"], f["suggestion"])   # 同一行出現幾次就改幾次
                f["status"] = "accepted"
                if s["status"] == "pending":
                    s["status"] = "edited"
                p.setdefault("learned", []).append({"original": f["original"], "suggestion": f["suggestion"],
                                                    "reason": f.get("reason", ""), "segment": s["id"]})
            else:
                f["status"] = "stale"                  # 使用者已經手動改過這段，原文片段不在了
            s["updated"] = time.time()
            changed.append(s)
        save(name, p)
    return jsonify({"segments": changed})


@app.post("/api/project/<name>/guess_speakers")
def guess_speakers(name):
    """AI 從對話內容猜講者名字（只當建議，存在 project["name_suggestions"]，套用由前端呼叫改名）。"""
    found = correct_mod.guess_speaker_names(pdir(name), load(name))
    with _lock:
        p = load(name)
        p["name_suggestions"] = found
        save(name, p)
    return jsonify(found)


@app.post("/api/project/<name>/name_suggestions/dismiss")
def dismiss_name_suggestion(name):
    b = request.get_json()
    with _lock:
        p = load(name)
        p["name_suggestions"] = [x for x in p.get("name_suggestions", [])
                                 if not (x["speaker"] == b.get("speaker") and x["name"] == b.get("name"))]
        save(name, p)
    return jsonify(p["name_suggestions"])


_vp_lock = threading.Lock()                         # 聲紋資料庫是單一檔案，學習與比對不要同時寫


def _enroll(name, label, person):
    with _vp_lock:
        _, warn = voiceprints.enroll(pdir(name), load(name), label, person)
    # 背景算完才知道有沒有學；警告寫進專案，講者欄重新載入時顯示
    with _lock:
        p = load(name)
        sp = p["speakers"].get(label)
        if sp is not None and sp.get("name") == person and sp.get("voice_warning", "") != warn:
            sp["voice_warning"] = warn
            save(name, p)


@app.post("/api/project/<name>/voiceprint/match")
def voiceprint_match(name):
    """聲紋比對：相似度夠高的直接帶入名字（標「自動」），次高的列為名字建議；同時更新各講者的一致性（偵測混到別人）。"""
    if not voiceprints.available():
        return jsonify({"error": "需要 pip install sherpa-onnx 與聲紋模型（見 README）"}), 501
    with _vp_lock:
        found, purity = voiceprints.match(pdir(name), load(name))
    with _lock:
        p = voiceprints.apply_match(load(name), found, purity)
        save(name, p)
    return jsonify({"speakers": p["speakers"], "name_suggestions": p["name_suggestions"], "speaker_purity": purity,
                    "auto": voiceprints.auto_count(found)})


@app.post("/api/project/<name>/voiceprint/reject")
def voiceprint_reject(name):
    """「不是他」：清掉自動帶入的名字，之後這場這位講者不再帶入這個人。"""
    label = request.get_json().get("label")
    with _lock:
        p = load(name)
        sp = p["speakers"].get(label) or abort(404)
        if sp.get("name"):
            voiceprints.reject(pdir(name), label, sp["name"])
        sp.update(name="", name_source="", voice_score=None)
        save(name, p)
    return jsonify(p["speakers"])


@app.get("/api/glossary/suggestions")
def glossary_suggestions():
    return jsonify(correct_mod.glossary_suggestions(ROOT))


@app.post("/api/glossary/suggestions")
def glossary_suggestion_action():
    """詞彙表建議：global＝加入全域詞彙表、meeting＝加入這場的詞彙表、ignore＝之後不再建議。"""
    b = request.get_json()
    term, action = (b.get("term") or "").strip(), b.get("action")
    if not term or action not in ("global", "meeting", "ignore"):
        abort(400)
    if action == "ignore":
        correct_mod.ignore_term(ROOT, term)
    elif action == "global":
        correct_mod.add_glossary_line(ROOT / "glossary.txt", term, b.get("variants") or [])
    else:
        correct_mod.add_glossary_line(pdir(b.get("project", "")) / "glossary.txt", term, b.get("variants") or [])
    return jsonify(correct_mod.glossary_suggestions(ROOT))


@app.post("/api/project/<name>/prepass")
def prepass(name):
    """對可疑、尚未處理、也還沒重聽過的行批次重聽（並行 4 個）。?limit=N 控制一次處理幾行。
    已重聽過（含使用者忽略或還原過建議）、已接受或已修改的行都不再送。"""
    p = load(name)
    ids = [s["id"] for s in p["segments"] if s.get("flag") == "suspect" and s["status"] == "pending"
           and not s.get("llm_suggestion") and not s.get("llm_tried")]
    limit = int(request.args.get("limit", 20))

    def one(sid):
        try:
            return _relisten(name, sid)
        except Exception as e:               # 單行失敗（例如 ffmpeg 錯誤）不影響整批
            return {"suggestion": "", "error": repr(e)[:200]}

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(one, ids[:limit]))
    failed = sum(1 for r in results if r.get("error"))
    return jsonify({"processed": len(results), "failed": failed,
                    "suggested": sum(1 for r in results if r.get("suggestion")),
                    "remaining": max(0, len(ids) - limit) + failed})


if __name__ == "__main__":
    # 放在這裡而不是檔案最外層：只是 import（例如跑測試）不該在真的資料位置建資料夾
    seed_meetings(recorder.MEETINGS, ROOT / "demo")
    threading.Thread(target=load_version, daemon=True).start()
    if "--open" in sys.argv:                         # 啟動捷徑用：伺服器起來後再開瀏覽器，免得先看到連不上
        import webbrowser
        threading.Timer(1.5, lambda: webbrowser.open("http://127.0.0.1:5077/")).start()
    # .env 由 transcribe_gemini.load_env 自己讀；關掉 Flask 的 python-dotenv 提示，免得使用者以為少裝了東西
    app.run(host="127.0.0.1", port=5077, debug=False, threaded=True, load_dotenv=False)
