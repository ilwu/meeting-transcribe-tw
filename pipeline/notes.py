#!/usr/bin/env python3
"""由校對專案產生會議紀錄：每一條都附逐字稿時間點，AI 推測的人名、名詞、期限列成「待確認」。
用法: python pipeline/notes.py meetings/<資料夾> [--template general|logic] [--source readable|transcript] [--answers answers.json]

- general：摘要、決議、待辦（負責人、期限）、未決問題、主題
- logic：業務邏輯（每個作業的觸發時機、執行者、輸入、系統動作、規則、例外、待確認），整理系統開發用的現行做法
- --source：從整理稿或逐字稿整理（預設有整理稿就用整理稿）
- --answers：回答「待確認」後重新整理（{"題目": "回答", ...}），已回答的題目移除、時間點不變
輸出 <會議資料夾>/notes.json 與 notes.md；蓋掉有人改過的版本之前，先留一份 notes.prev.json。

逐字稿、整理稿、講者名字之後都可能再改，所以要提醒的事每次讀取時現算（view()）：
要聽原音確認的重點、引用的內容後來改過的條目、哪位講者聽不清楚。
"""
import hashlib, json, os, re, shutil, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from transcribe_gemini import load_env  # noqa: E402
from run import gemini_text, glossary, log  # noqa: E402
import readable  # noqa: E402
from textutil import fmt  # noqa: E402

MAX_REVIEW = 8

COMMON_RULES = """規則：
1. 只根據逐字稿與畫面紀錄的內容，不要補充會議中沒有講的事；講者的推測、不確定的說法要照實標明「待確認」。
2. 每一條都要附 time（mm:ss，取自逐字稿行首的時間；分鐘數可以超過 59，例如 75:20）。time 要填「具體講到這一條內容」的那一行——有細節、例子或規則的地方；
   會議開頭的議程、流程總覽只是帶過，除非這一條真的只在那裡出現，否則不要引用總覽的時間。使用者會點時間去聽原話，引用到概述就聽不到細節。
3. 用詞照會議中的說法，詞彙表只用來改正聽錯的字：會議裡說的詞沒有聽錯時，不要換成詞彙表裡意思相近的另一個詞（地方、單位、團隊的叫法尤其不能換）；人名用逐字稿中的講者名稱，不確定是誰時寫職稱或「待確認」。
4. 凡是你推測出來的人名、專有名詞寫法、負責人、期限、數字，都要另外列進 review_items（最多 {max_review} 題），每題附 time。
5. 輸出繁體中文（台灣用語），JSON 以外不要任何文字。"""

TEMPLATES = {
    "general": {
        "label": "一般會議",
        "schema": """{
 "title": "會議標題",
 "summary": "三到五句的摘要",
 "decisions": [{"text": "決議內容", "time": "mm:ss"}],
 "action_items": [{"owner": "負責人", "task": "要做的事", "due": "yyyy-MM-dd 或空字串", "time": "mm:ss"}],
 "open_questions": [{"text": "還沒有結論的問題", "time": "mm:ss"}],
 "topics": [{"title": "主題", "start": "mm:ss", "points": [{"text": "重點", "time": "mm:ss"}]}],
 "review_items": [{"question": "要使用者確認的事", "time": "mm:ss"}]
}""",
        "extra": "期限若是「下週三」這類說法，依會議日期換算成 yyyy-MM-dd，並列進 review_items。",
    },
    "logic": {
        "label": "業務邏輯",
        "schema": """{
 "title": "主題",
 "summary": "這場說明涵蓋的範圍（三到五句）",
 "processes": [{
   "name": "作業名稱", "code": "程式代碼（沒有就空字串）", "time": "mm:ss",
   "trigger": "觸發時機", "actors": "執行者（不同廠區不同時分開寫）",
   "inputs": "前置條件或輸入", "system_actions": "系統動作",
   "rules": [{"text": "業務規則", "time": "mm:ss"}],
   "exceptions": [{"text": "例外、現況問題或痛點", "time": "mm:ss"}],
   "open_points": [{"text": "會議中講到但還沒確認的事", "time": "mm:ss"}]
 }],
 "terms": [{"term": "名詞或代碼", "meaning": "意思", "time": "mm:ss"}],
 "review_items": [{"question": "要使用者確認的事", "time": "mm:ss"}]
}""",
        "extra": "依作業流程的先後排列 processes；同一個作業在不同時間被提到時合併成一筆，作業的 time 用詳細說明這個作業的那一行（不是開場總覽）。"
                 "現況的做法和未來想改的做法要分開寫清楚（未來的寫進 open_points 或 exceptions，不要寫成現行規則）。",
    },
}


def parse_time(s):
    m = re.fullmatch(r"\s*(\d+):(\d{1,2})(?::(\d{1,2}))?\s*", str(s or ""))
    if not m:
        return None
    if m.group(3):                                   # 模型偶爾回 h:mm:ss
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
    return int(m.group(1)) * 60 + int(m.group(2))


def display_names(p):
    return {k: (v.get("name") or k) for k, v in p.get("speakers", {}).items()}


def source_rows(p, r):
    """會議紀錄的來源，一列一句：r 是整理稿，None 就用逐字稿。check 是可能聽錯、還沒有人確認過的。"""
    if r is None:
        return [{"start": s["start"], "speaker": s["speaker"], "text": s["text"], "check": False} for s in p["segments"]]
    return [{"start": q["start"], "speaker": q["speaker"], "text": q["text"],
             "check": bool(q["shaky"] or q["added"] or ("〔" in q["text"] and not q["checked"]))} for q in readable.view(r, p)["paragraphs"]]


def build_transcript(rows, names, timeline):
    """一行一句「[mm:ss] 講者：文字」，畫面切換處插入「[mm:ss]（畫面）說明」。"""
    #====================================
    # 內容與畫面依時間合併
    #====================================
    rows = [(s["start"], 1, f"[{fmt(s['start'])}] {names.get(s['speaker'], s['speaker'])}：{s['text']}") for s in rows]
    last = None
    for x in timeline:
        if x.get("same_as_prev") or x.get("desc") == last:
            continue
        rows.append((x["t"], 0, f"[{fmt(x['t'])}]（畫面）{x['desc']}"))
        last = x.get("desc")
    return "\n".join(r for _, _, r in sorted(rows))


def snap_times(obj, starts, end_sec):
    """把所有 time／start 欄位對齊到最近、不晚於它的逐字稿行；超出範圍或格式不對的改成空字串並計數。"""
    bad = 0

    def fix(v):
        nonlocal bad
        t = parse_time(v)
        if t is None or t > end_sec + 5:
            bad += 1
            return ""
        prev = [s for s in starts if s <= t + 2]     # 容許模型取整造成的 1～2 秒誤差
        return fmt(prev[-1] if prev else starts[0])

    def walk(o):
        if isinstance(o, dict):
            return {k: (fix(v) if k in ("time", "start") and isinstance(v, str) else walk(v)) for k, v in o.items()}
        if isinstance(o, list):
            return [walk(x) for x in o]
        return o
    return walk(obj), bad


def generate(mdir, template="general", answers=None, previous=None, source=None):
    #====================================
    # 讀取校對專案、整理稿、畫面時間軸、會議資料
    #====================================
    p = json.loads((mdir / "project.json").read_text(encoding="utf-8"))
    r = readable.load(mdir) if source != "transcript" else None
    if source == "readable" and r is None:
        sys.exit("這場還沒有整理稿")
    rows, names = source_rows(p, r), display_names(p)
    if previous:
        previous = sync_names(previous, p)
    tl_path = mdir / "transcripts/screen_timeline.json"
    timeline = json.loads(tl_path.read_text(encoding="utf-8")) if tl_path.exists() else []
    meta_path = mdir / "meeting.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    tpl = TEMPLATES[template]

    #====================================
    # 組提示詞
    #====================================
    transcript = build_transcript(rows, names, timeline)
    kind = "整理稿（AI 把口語理順過的逐字稿；〔？〕裡是沒聽清楚的字，用到時照樣保留〔？〕）" if r else "逐字稿"
    head = (f"會議：{meta.get('title', mdir.name)}（{meta.get('date', '')}）\n"
            f"講者：{'、'.join(sorted(set(names.values())))}\n"
            f"詞彙表（正確寫法）：\n{glossary(mdir)}\n")
    if answers and previous:
        task = (f"以下是先前整理的{tpl['label']}紀錄，以及使用者對「待確認」的回答。請依回答修正紀錄："
                "已回答的題目從 review_items 移除，內容依回答更正，其他條目與時間點保持不變；仍不確定的可以保留或新增題目。\n\n"
                f"先前的紀錄：\n{json.dumps(previous, ensure_ascii=False)}\n\n使用者的回答：\n"
                + "\n".join(f"- 問：{q}\n  答：{a}" for q, a in answers.items()))
    else:
        task = f"請把以下會議逐字稿整理成{tpl['label']}紀錄。"
    prompt = (f"{task}\n\n輸出 JSON 格式：\n{tpl['schema']}\n\n{COMMON_RULES.format(max_review=MAX_REVIEW)}\n{tpl['extra']}\n\n"
              f"{head}\n{kind}（行首是時間；「（畫面）」是螢幕分享的內容說明）：\n{transcript}")

    #====================================
    # 呼叫模型並驗證時間點
    #====================================
    t0 = time.time()
    load_env()
    notes = gemini_text([{"text": prompt}], os.environ["GEMINI_API_KEY"], as_json=True)
    if not isinstance(notes, dict):
        sys.exit("整理失敗：模型沒有回傳可用的 JSON")
    starts = sorted(s["start"] for s in rows)
    notes, bad = snap_times(notes, starts, max(s["end"] for s in p["segments"]))
    notes["review_items"] = notes.get("review_items", [])[:MAX_REVIEW]
    notes["_meta"] = {"id": f"{time.time_ns():x}", "template": template, "source": "readable" if r else "transcript", "names": names,
                      "cited": {t: digest(row) for t, row in cited_rows(notes, rows).items()},
                      "to_check": [t for t, row in cited_rows(key_items(notes, template), rows).items() if row["check"]],
                      "generated": time.strftime("%Y-%m-%d %H:%M"),
                      "seconds": round(time.time() - t0), "invalid_times": bad,
                      "edited_segments": sum(1 for s in p["segments"] if s["status"] != "pending"),
                      "total_segments": len(p["segments"])}
    return notes


#------------------------------------------------------------------------
# 之後逐字稿、整理稿、講者名字又改過：每次讀取時現算
#------------------------------------------------------------------------

def digest(row):
    return hashlib.sha1(row["text"].encode("utf-8")).hexdigest()[:12]


def times_in(obj):
    """紀錄裡用到的所有時間點。"""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ("time", "start") and isinstance(v, str) and v:
                yield v
            elif not k.startswith("_"):
                yield from times_in(v)
    elif isinstance(obj, list):
        for x in obj:
            yield from times_in(x)


def cited_rows(obj, rows):
    """{時間點: 那個時間的那一列}。時間點只到秒，先找顯示時間一樣的，沒有才取不晚於它的最後一列。"""
    if not rows:
        return {}
    exact = {}
    for row in rows:
        exact.setdefault(fmt(row["start"]), row)
    out = {}
    for t in dict.fromkeys(times_in(obj)):
        sec = parse_time(t)
        out[t] = exact.get(t) or next((x for x in reversed(rows) if x["start"] <= sec + 0.5), rows[0])
    return out


def key_items(n, template):
    """聽錯了影響最大、值得花時間確認的部分：決議與待辦，業務邏輯範本是每個作業。"""
    return {k: n.get(k, []) for k in (("processes",) if template == "logic" else ("decisions", "action_items"))}


def used_in(n, template):
    """{時間點: [用在哪一條]}，只列重點的部分。"""
    out = {}
    def add(t, text):
        if t:
            out.setdefault(t, []).append(text)
    if template == "logic":
        for pr in n.get("processes", []):
            add(pr.get("time"), f"作業「{pr.get('name', '')}」")
            for label, k in (("規則", "rules"), ("例外", "exceptions"), ("待確認", "open_points")):
                for x in pr.get(k) or []:
                    add(x.get("time"), f"{label}「{x.get('text', '')}」")
    else:
        for x in n.get("decisions", []):
            add(x.get("time"), f"決議「{x.get('text', '')}」")
        for x in n.get("action_items", []):
            add(x.get("time"), f"待辦「{x.get('task', '')}」")
    return out


def sync_names(n, p, merged=None):
    """講者後來取名、改名，紀錄裡的名字跟著換，不用重新整理。merged 是剛剛合併掉的 {標籤: 併到哪個標籤}。"""
    #====================================
    # 哪些名字換了：同名的另一位還叫這個名字時分不出是誰，不動
    #====================================
    old, now, merged = n.get("_meta", {}).get("names") or {}, display_names(p), merged or {}
    target = {k: now.get(merged.get(k, k)) for k in old}
    changes = {v: target[k] for k, v in old.items() if target[k] and target[k] != v
               and not any(w == v and target[j] == v for j, w in old.items())}
    #====================================
    # 一次換完：長的先比，「小明」改名不會動到「王小明」
    #====================================
    pattern = re.compile("|".join(re.escape(v) for v in sorted(set(old.values()), key=len, reverse=True)) or r"(?!)")
    def walk(o):
        if isinstance(o, dict):
            return {k: (v if k.startswith("_") or k in ("time", "start") else walk(v)) for k, v in o.items()}
        if isinstance(o, list):
            return [walk(x) for x in o]
        return pattern.sub(lambda m: changes.get(m[0], m[0]), o) if isinstance(o, str) else o
    out = walk(n) if changes else dict(n)
    if old:
        out["_meta"] = {**n["_meta"], "names": now}
    return out


def view(n, p, r):
    """會議紀錄加上現在要提醒的事。r 是整理稿（沒有就 None）。"""
    n = sync_names(n, p)
    m = n.get("_meta", {})
    from_readable = m.get("source") == "readable" and r is not None
    rows = source_rows(p, r if from_readable else None)
    #====================================
    # 要聽原音確認的重點：同一段用在好幾條只列一次
    #====================================
    used, checks = used_in(n, m.get("template")), {}
    if from_readable:
        index = {id(row): i for i, row in enumerate(rows)}
        for t, row in cited_rows(key_items(n, m.get("template")), rows).items():
            if row["check"]:
                c = checks.setdefault(index[id(row)], {"para": index[id(row)], "time": fmt(row["start"]), "text": row["text"], "used": []})
                c["used"] += used.get(t, [])
    cited = cited_rows(n, rows)
    left = {t for t, row in cited.items() if row["check"]}
    #====================================
    # 組成要顯示的
    #====================================
    names = display_names(p)
    return {**n, "_meta": {**m, "checks": [checks[i] for i in sorted(checks)],
                           "check_total": len(checks) + sum(t not in left for t in m.get("to_check", [])),
                           "changed": [t for t, d in m.get("cited", {}).items() if t in cited and digest(cited[t]) != d],
                           "unclear": [{"name": names.get(k, k), "share": round(x, 2)} for k, x in readable.unclear_speakers(p)]}}


#------------------------------------------------------------------------
# 使用者修改
#------------------------------------------------------------------------

ITEM_TEXT = ("text", "task", "term", "question")     # 一條的主要內容：清空就是刪掉這一條
FIXED = ("time", "start")                            # 時間點是點了去聽原音用的，不給改


def amend(n, path, value):
    """改紀錄裡的一處，path 例如 decisions.0.text。回傳原因，沒問題回傳空字串。"""
    #====================================
    # 找到那一處
    #====================================
    keys = [int(k) if k.isdigit() else k for k in str(path).split(".")]
    if any(isinstance(k, str) and k.startswith("_") for k in keys) or keys[-1] in FIXED:
        return "這裡不能改"
    above, at = None, n
    try:
        for k in keys[:-1]:
            above, at = at, at[k]
        if not isinstance(at, dict) or not isinstance(at[keys[-1]], str):
            return "這裡不能改"
    except (KeyError, IndexError, TypeError):
        return "找不到這一處，請重開會議紀錄再改"
    #====================================
    # 改掉，或整條刪掉
    #====================================
    value = str(value).strip()
    if value:
        at[keys[-1]] = value
    elif keys[-1] in ITEM_TEXT and isinstance(above, list):
        above.remove(at)
    elif keys[-1] in ("title", "name"):
        return "名稱不能是空的"
    else:
        at[keys[-1]] = ""
    n["_meta"]["edited"] = n["_meta"].get("edited", 0) + 1
    return ""


def item_line(x, key="text"):
    t = f"[{x['time']}] " if x.get("time") else ""
    return f"- {t}{x.get(key, '')}"


def to_markdown(n):
    #====================================
    # 標題與摘要
    #====================================
    m = n.get("_meta", {})
    basis = ("從整理稿整理（AI 理順過的內容，不是原話），有爭議時以逐字稿和錄音為準" if m.get("source") == "readable"
             else f"逐字稿已校對 {m.get('edited_segments', 0)}/{m.get('total_segments', 0)} 行")
    out = [f"# {n.get('title', '')}", "",
           f"> {TEMPLATES[m.get('template', 'general')]['label']}紀錄，{m.get('generated', '')} 由 AI 整理；{basis}。方括號是時間，可回校對工具聽原話。", ""]
    #====================================
    # 給收到檔案的人看的提醒（另存時才有，見 view）
    #====================================
    if m.get("checks"):
        out += [f"> ⚠ 有 {len(m['checks'])} 處重點可能聽錯，還沒聽原音確認：{'、'.join(c['time'] for c in m['checks'])}。", ""]
    if m.get("unclear"):
        out += [f"> ⚠ {'、'.join(x['name'] for x in m['unclear'])} 的發言大多沒聽清楚，這份紀錄可能漏掉。", ""]
    out += ["## 摘要", "", n.get("summary", ""), ""]

    #====================================
    # 依範本輸出各段
    #====================================
    def section(title, items, key="text"):
        if items:
            out.extend([f"## {title}", "", *[item_line(x, key) for x in items], ""])

    if m.get("template") == "logic":
        for pr in n.get("processes", []):
            code = f"{pr['code']} " if pr.get("code") else ""
            t = f"（[{pr['time']}]）" if pr.get("time") else ""
            out += [f"## {code}{pr.get('name', '')}{t}", ""]
            for label, k in (("觸發時機", "trigger"), ("執行者", "actors"), ("前置條件／輸入", "inputs"), ("系統動作", "system_actions")):
                if pr.get(k):
                    out.append(f"- **{label}**：{pr[k]}")
            for label, k in (("業務規則", "rules"), ("例外與現況問題", "exceptions"), ("待確認", "open_points")):
                if pr.get(k):
                    out += [f"- **{label}**", *["  " + item_line(x) for x in pr[k]]]
            out.append("")
        if n.get("terms"):
            out += ["## 名詞", "", "| 名詞 | 意思 | 出處 |", "|---|---|---|",
                    *[f"| {x.get('term', '')} | {x.get('meaning', '')} | {x.get('time', '')} |" for x in n["terms"]], ""]
    else:
        section("決議", n.get("decisions"))
        if n.get("action_items"):
            out += ["## 待辦", "", "| 負責人 | 事項 | 期限 | 出處 |", "|---|---|---|---|",
                    *[f"| {x.get('owner', '')} | {x.get('task', '')} | {x.get('due', '')} | {x.get('time', '')} |"
                      for x in n["action_items"]], ""]
        section("未決問題", n.get("open_questions"))
        for tp in n.get("topics", []):
            t = f"（[{tp['start']}]）" if tp.get("start") else ""
            out += [f"## {tp.get('title', '')}{t}", "", *[item_line(x) for x in tp.get("points", [])], ""]
    section("待確認（請回答後重新整理）", n.get("review_items"), key="question")
    return "\n".join(out).rstrip() + "\n"


def load(mdir):
    f = mdir / "notes.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None


def save(mdir, notes):
    #====================================
    # 整份換新之前，上一版有人改過就留一份
    #====================================
    old = load(mdir)
    if old and old.get("_meta", {}).get("edited") and old["_meta"].get("id") != notes["_meta"].get("id"):
        shutil.copyfile(mdir / "notes.json", mdir / "notes.prev.json")
    #====================================
    # 存檔
    #====================================
    (mdir / "notes.json").write_text(json.dumps(notes, ensure_ascii=False, indent=1), encoding="utf-8")
    (mdir / "notes.md").write_text(to_markdown(notes), encoding="utf-8")


def main():
    #====================================
    # 解析參數
    #====================================
    args = sys.argv[1:]
    if not args:
        sys.exit(__doc__)
    mdir = Path(args[0]).resolve()
    if not (mdir / "project.json").exists():
        sys.exit(f"{mdir.name} 還沒有校對專案，請先執行 pipeline/run.py")
    answers = json.loads(Path(args[args.index("--answers") + 1]).read_text(encoding="utf-8")) if "--answers" in args else None
    previous = json.loads((mdir / "notes.json").read_text(encoding="utf-8")) if answers else None
    source = args[args.index("--source") + 1] if "--source" in args else None
    template = args[args.index("--template") + 1] if "--template" in args else (previous or {}).get("_meta", {}).get("template", "general")

    #====================================
    # 整理並存檔
    #====================================
    log(f"整理{TEMPLATES[template]['label']}紀錄：{mdir.name}")
    notes = generate(mdir, template, answers, previous, source)
    save(mdir, notes)
    m = notes["_meta"]
    log(f"完成：{m['seconds']}s，待確認 {len(notes.get('review_items', []))} 題，"
        f"無效時間點 {m['invalid_times']} 個 → notes.md")


if __name__ == "__main__":
    main()
