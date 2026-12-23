#!/usr/bin/env python3
"""由校對專案產生「整理稿」：把口語理順、依話題分段，逐字稿不動。
用法: python pipeline/readable.py meetings/<資料夾>

- 一段對應逐字稿的哪幾行由模型填、程式驗證；模型漏掉的行照原文放進來，不會默默不見
- 講者照專案的，模型寫的名字只有真的在那幾行裡才採用
- 哪一段不可信由程式算（兩個引擎對不上的比例、多出原話沒有的名字、縮得太短），不靠模型自己承認
- 使用者改過、確認過的段落，重新整理時留著，只重做其他的
輸出 <會議資料夾>/readable.json；蓋掉有人改過的版本之前，先留一份 readable.prev.json。
"""
import hashlib, json, os, re, shutil, sys, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from transcribe_gemini import load_env  # noqa: E402
from run import gemini_text, glossary, log  # noqa: E402
from textutil import fmt, norm  # noqa: E402

CHUNK_CHARS = 2500           # 一次送多少字的逐字稿：一次送太多，模型會越寫越短、漏掉理由與細節
CONTEXT_LINES = 5            # 每一批附上前面幾行，讓模型看得懂「那個」「它」指什麼
MIN_SAID = 4                 # 不到這麼多字的是附和（好、對、了解），省略也不算漏
SHAKY_CER = 0.5              # 一行的差異率超過這麼多，兩個引擎等於各聽各的
SHAKY_SHARE = 0.4            # 一段裡這種行的字數占到這麼多，就請使用者聽原音
UNCLEAR_MIN = 150            # 說不到這麼多字的講者不提醒：幾句話的比例沒有意義
THIN_MIN = 150               # 原話至少這麼多字才檢查縮得太短：短的段落去掉口吃本來就剩不多
THIN_SHARE = 0.3             # 正常會留下四到七成
MAX_HEADING = 20

PROMPT = """下面是一場會議的逐字稿，同一段錄音有兩個聽寫版本：A 整體比較準，B 常聽錯同音字，但 A 也會聽錯。說話的人邊想邊講，有很多停頓、重複、講到一半換句。請改寫成「整理稿」，讓沒有參加會議的人讀得懂，而且可以放心引用。

一、整理，不是摘要
1. 每一個說到的事實、理由、原因、例子、問題、數字都要留下，只去掉口吃、重複、贅詞、講到一半放棄的句子，並把語序理順。寫完的篇幅通常是 A 的六到七成；不到一半就是漏了東西，要補回來。例子和「為什麼」最容易漏，要特別檢查。
2. 不能加入 A、B 都沒有的內容，不替說話的人下結論，不解釋名詞。
3. 說話的人有多確定，就寫多確定。「好像、可能、應該、我猜、還沒找到、還沒做過、還在研究、不確定、沒辦法操作」這類話，以及做不到或不知道的原因，都要留在那件事旁邊；不能把「有這個東西，但我還沒找到」寫成「有這個東西」。
4. 用說話的人自己的口氣寫（我、我們、你），不要改成第三人稱。單純的附和（嗯、對、好）整段省略，併進相鄰的段。

二、聽錯的地方
5. 改寫每一句之前先比對 A 和 B。會改變意思的地方兩邊不同時（誰說的、誰做的、人名、單位、數字、代碼、有沒有、是不是），用詞彙表和前後文判斷：有根據就用對的那個；A 出現一個詞彙表裡沒有的人名或名稱、B 同一處是普通的詞，而且用 B 句子才通順，就用 B。詞彙表裡的人名只能用來改正同音的寫法，不能因為 A 有個像人名的詞就換成詞彙表裡的某個人，更不能因此寫出「某某說」。判斷不出來才標不確定。
6. 不確定的寫法是只把有疑問的那幾個字放進〔？〕，例如「這塊由〔？甲部門〕負責」，句子其他部分照常整理。〔？〕裡面最多 15 個字。
7. 整句都聽不出在講什麼，寫〔聽不清楚〕。不要把整句亂碼照抄，也不要編成通順的句子。

三、格式
8. 同一個人講同一件事放一段，一段大約 60 到 120 字。內容多就拆成好幾段（from、to 可以和上一段相同），不能為了縮短一段而刪內容：A 有 400 字的說明，通常會是兩到四段。換人說話一定換段，看得出是誰問、誰答。
9. speaker 照抄行首的講者名稱，不要自己猜是誰。
10. from、to 是這一段對應的行號，從 #{first} 到 #{last} 每一行都要對應到，被省略的附和也算在相鄰的段裡。
11. heading 是大話題的小標題（10 字以內），大約每 3 到 5 分鐘才換一次，其他段給空字串。
12. 繁體中文（台灣用語），英文與代碼照原樣。

輸出 JSON，不要任何其他文字：{{"paragraphs": [{{"heading": 字串, "speaker": 字串, "from": 數字, "to": 數字, "text": 字串}}, ...]}}

會議：{title}
詞彙表（正確寫法，括號內是常見的聽錯寫法）：
{glossary}
{context}
逐字稿：
{lines}"""


#------------------------------------------------------------------------
# 送給模型之前
#------------------------------------------------------------------------

def usable_whisper(s):
    """whisper 在安靜或聽不清楚的地方會繞圈、編出一長串字，那種不能當對照，會被模型抄進去。"""
    said, heard = norm(s["text"]), norm(s.get("text_whisper") or "")
    if not heard or len(heard) > 3 * max(len(said), 8):
        return ""
    if re.search(r"(.{5,30}?)(?:.{0,6}\1){2,}", heard):
        return ""
    return s["text_whisper"]


def split_chunks(segs):
    """依字數分批，盡量切在換人說話的地方；行號不連續（中間的段落使用者改過、留著不重做）也要切開。"""
    chunks, cur, size = [], [], 0
    for s in segs:
        changed = cur and cur[-1]["speaker"] != s["speaker"]
        gap = cur and cur[-1]["id"] + 1 != s["id"]
        if gap or (size >= CHUNK_CHARS and changed) or size >= CHUNK_CHARS * 1.5:
            chunks.append(cur)
            cur, size = [], 0
        cur.append(s)
        size += len(s["text"])
    return chunks + [cur] if cur else chunks


def line_text(s, names):
    #====================================
    # 一行很長、字卻很少：大多沒有人在說話
    #====================================
    sec = s["end"] - s["start"]
    quiet = "（這段時間大多沒有人說話）" if sec > 60 and len(s["text"]) < sec else ""
    #====================================
    # 兩個版本並排；人校對過的行不給 B，免得模型又拿聽錯的來懷疑
    #====================================
    if s["status"] != "pending":
        return f"#{s['id']} [{fmt(s['start'])}] {names.get(s['speaker'], s['speaker'])}{quiet}\nA（已校對，用詞以這個為準）：{s['text']}"
    return (f"#{s['id']} [{fmt(s['start'])}] {names.get(s['speaker'], s['speaker'])}{quiet}\n"
            f"A：{s['text']}\nB：{usable_whisper(s) or '（沒有可用的對照）'}")


#------------------------------------------------------------------------
# 模型回來之後
#------------------------------------------------------------------------

def said_len(s):
    n = len(norm(s["text"]))
    return n if n >= MIN_SAID else 0


def pick_speaker(written, segs, names):
    """模型寫的名字要真的在這幾行裡才用，不然取這幾行說最多話的人：它會從詞彙表裡的人名自己猜。"""
    #====================================
    # 每位講者在這幾行說了多少
    #====================================
    total = {}
    for s in segs:
        total[s["speaker"]] = total.get(s["speaker"], 0) + said_len(s)
    #====================================
    # 名字對得上就用，對不上取最多的
    #====================================
    for label in total:
        if written in (label, names.get(label)):
            return label
    return max(total, key=total.get)


def added_words(text, segs):
    """整理稿裡有、原話兩個版本都沒有的英數詞：多半是模型從詞彙表猜來的人名。代碼只補了開頭（101 寫成 AB101）不算。"""
    #====================================
    # 這幾行的原話
    #====================================
    said = "".join(f"{s['text']} {s.get('text_whisper') or ''} " for s in segs).lower()
    #====================================
    # 逐詞比對
    #====================================
    out = []
    for w in dict.fromkeys(re.findall(r"[A-Za-z][A-Za-z0-9]*", text)):
        number = re.search(r"\d+", w)
        if w.lower() not in said and not (number and number[0] in said):
            out.append(w)
    return out


def trust_checked(text, segs):
    """人校對過的行裡有的詞，拿掉模型標的〔？〕。"""
    checked = "".join(s["text"] for s in segs if s["status"] != "pending")
    return re.sub(r"〔？([^〕]*)〕", lambda m: m[1] if m[1] and m[1] in checked else m[0], text)


def signature(segs):
    """這幾行現在的文字：之後逐字稿改過、重建過，就知道這一段過期了。不含講者：合併、改講者時整理稿直接跟著換，不算過期。"""
    return hashlib.sha1("\n".join(s["text"] for s in segs).encode("utf-8")).hexdigest()[:12]


def tidy(raw, segs, names):
    """驗證模型回的段落，回傳 (段落, 照原文補上的行數)。"""
    by_id = {s["id"]: s for s in segs}
    #====================================
    # 只留行號與內容都合理的段落
    #====================================
    out, covered = [], set()
    for x in raw if isinstance(raw, list) else []:
        try:
            lo, hi, text = int(x["from"]), int(x["to"]), str(x["text"]).strip()
        except (KeyError, TypeError, ValueError):
            continue
        if not text or lo > hi or lo not in by_id or hi not in by_id:
            continue
        src = [by_id[i] for i in range(lo, hi + 1)]
        covered.update(range(lo, hi + 1))
        out.append({"heading": str(x.get("heading") or "").strip()[:MAX_HEADING], "speaker": pick_speaker(x.get("speaker"), src, names),
                    "from": lo, "to": hi, "text": text})
    #====================================
    # 模型漏掉的行照原文放，附和不用補
    #====================================
    missed = [s for s in segs if s["id"] not in covered and said_len(s)]
    out += [{"heading": "", "speaker": s["speaker"], "from": s["id"], "to": s["id"], "text": s["text"], "raw": True} for s in missed]
    out.sort(key=lambda q: q["from"])
    #====================================
    # 時間與內容的簽章
    #====================================
    for q in out:
        src = [by_id[i] for i in range(q["from"], q["to"] + 1)]
        # 一行很長時會拆成好幾段，依字數估每一段大約從哪裡開始，點時間才不會都跳到開頭
        same = [r for r in out if (r["from"], r["to"]) == (q["from"], q["to"])]
        before = sum(len(r["text"]) for r in same[:next(i for i, r in enumerate(same) if r is q)])
        share = before / max(sum(len(r["text"]) for r in same), 1)
        q["start"] = round(src[0]["start"] + share * (src[-1]["end"] - src[0]["start"]), 1)
        q["sig"] = signature(src)
        q["lines"] = [s["id"] for s in src if s["speaker"] == q["speaker"]]     # 這一段的話出自哪幾行：那幾行換了講者，這一段跟著換
        q["text"] = trust_checked(q["text"], src)
        q["added"] = added_words(q["text"], src)
        for w in q["added"]:                         # 直接標在字上，另存出去的檔也看得到；已經在〔？〕裡的不重複標
            q["text"] = re.sub(rf"(?<![A-Za-z0-9？]){re.escape(w)}(?![A-Za-z0-9])", f"〔？{w}〕", q["text"])
        size = sum(len(norm(s["text"])) for s in src)
        q["thin"] = size >= THIN_MIN and sum(len(norm(r["text"])) for r in same) < THIN_SHARE * size
    return out, len(missed)


def kept_paragraphs(previous, segs):
    """上一版裡使用者改過或確認過、逐字稿之後沒再改的段落，連同和它行號重疊的一起留（一行拆成好幾段時不能只留一半）。"""
    by_id = {s["id"]: s for s in segs}
    #====================================
    # 行號重疊的段落歸成一組
    #====================================
    groups = []
    for q in sorted((previous or {}).get("paragraphs", []), key=lambda q: q["from"]):
        if groups and q["from"] <= groups[-1]["to"]:
            groups[-1]["items"].append(q)
            groups[-1]["to"] = max(groups[-1]["to"], q["to"])
        else:
            groups.append({"to": q["to"], "items": [q]})
    #====================================
    # 整組的逐字稿都沒變，而且有人動過，才留
    #====================================
    def same(q):
        src = [by_id[i] for i in range(q["from"], q["to"] + 1) if i in by_id]
        return signature(src) == q["sig"]
    return [q for g in groups if any(x.get("checked") for x in g["items"]) and all(same(x) for x in g["items"]) for q in g["items"]]


def generate(mdir, key=None):
    #====================================
    # 讀取校對專案與詞彙表
    #====================================
    p = json.loads((mdir / "project.json").read_text(encoding="utf-8"))
    meta_path = mdir / "meeting.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    names = {k: (v.get("name") or k) for k, v in p.get("speakers", {}).items()}
    segs = p["segments"]
    if not segs:
        sys.exit("這場會議沒有逐字稿可以整理")
    kept = kept_paragraphs(load(mdir), segs)
    done = {i for q in kept for i in range(q["from"], q["to"] + 1)}
    gl = glossary(mdir)
    if key is None:
        load_env(); key = os.environ["GEMINI_API_KEY"]

    #====================================
    # 每批送模型（並行）
    #====================================
    def one(chunk):
        before = segs[max(0, chunk[0]["id"] - CONTEXT_LINES):chunk[0]["id"]]
        context = ("\n前面剛說到的（只供理解，不要寫進整理稿）：\n"
                   + "\n".join(f"{names.get(s['speaker'], s['speaker'])}：{s['text']}" for s in before) + "\n") if before else ""
        prompt = PROMPT.format(title=meta.get("title", mdir.name), glossary=gl, context=context, first=chunk[0]["id"], last=chunk[-1]["id"],
                               lines="\n\n".join(line_text(s, names) for s in chunk))
        return gemini_text([{"text": prompt}], key, as_json=True)

    t0 = time.time()
    chunks = [c for c in split_chunks([s for s in segs if s["id"] not in done]) if any(said_len(s) for s in c)]
    with ThreadPoolExecutor(max_workers=3) as pool:
        replies = list(pool.map(one, chunks))
    if chunks and not any(replies):
        sys.exit("整理失敗：模型沒有回傳可用的內容")

    #====================================
    # 驗證並合併各批
    #====================================
    paragraphs, missed = list(kept), 0
    for chunk, reply in zip(chunks, replies):
        found, n = tidy((reply or {}).get("paragraphs"), chunk, names)
        paragraphs += found
        missed += n
    paragraphs.sort(key=lambda q: q["from"])
    log(f"整理稿：{len(paragraphs)} 段（{len(chunks)} 批，保留改過的 {len(kept)} 段），照原文補上 {missed} 行")
    return {"paragraphs": paragraphs,
            "_meta": {"id": f"{time.time_ns():x}", "generated": time.strftime("%Y-%m-%d %H:%M"), "seconds": round(time.time() - t0),
                      "missed": missed, "kept": len(kept),
                      "edited_segments": sum(1 for s in segs if s["status"] != "pending"), "total_segments": len(segs)}}


#------------------------------------------------------------------------
# 使用者修改
#------------------------------------------------------------------------

def speaker_now(q, p):
    """這一段現在算誰說的：使用者指定過的照他的，不然看那幾行逐字稿現在是誰。"""
    if "speaker_ai" in q and q["speaker"] in p["speakers"]:
        return q["speaker"]
    by_id = {s["id"]: s["speaker"] for s in p["segments"]}
    found = [by_id[i] for i in q.get("lines", []) if i in by_id]
    return max(found, key=found.count) if found else q["speaker"]


def merge_speaker(r, src, dst):
    """兩位講者合併成一位：使用者在整理稿指定過的也要換，那個標籤之後就不存在了。"""
    for q in r["paragraphs"]:
        for k in ("speaker", "speaker_ai"):
            if q.get(k) == src:
                q[k] = dst


def amend(q, body, p):
    """改一段：text、speaker 直接改，checked 是聽過沒問題，revert 回到 AI 的版本。內容不對回傳原因，沒問題回傳空字串。"""
    #====================================
    # 還原成 AI 的版本
    #====================================
    if body.get("revert"):
        q["text"], q["speaker"] = q.pop("text_ai", q["text"]), q.pop("speaker_ai", q["speaker"])
        q.pop("checked", None)
        return ""
    q["speaker"] = speaker_now(q, p)
    #====================================
    # 檢查內容；沒帶文字的是按「沒問題」，不確定的字就是對的，問號拿掉
    #====================================
    text = str(body["text"]).strip() if "text" in body else re.sub(r"〔？([^〕]+)〕", r"\1", q["text"])
    speaker = body.get("speaker", q["speaker"])
    if not text:
        return "內容不能是空的"
    if speaker not in p["speakers"]:
        return "沒有這位講者"
    #====================================
    # 記住 AI 的版本再改；改過就等於看過，不用再提醒
    #====================================
    for k, v in (("text", text), ("speaker", speaker)):
        if v != q[k]:
            q.setdefault(f"{k}_ai", q[k])
            q[k] = v
    q["checked"] = True
    return ""


#------------------------------------------------------------------------
# 顯示與另存：逐字稿會一直被校對，要提醒的事每次現算
#------------------------------------------------------------------------

def shaky(s):
    """兩個引擎對不上、也還沒有人校對過的行。"""
    return s["status"] == "pending" and (s.get("whisper_cer") is None or s["whisper_cer"] > SHAKY_CER)


def unclear_speakers(p):
    """話有不少、但大半兩個引擎對不上的講者：[(標籤, 對不上的比例)]。這些話多半沒聽清楚，會議紀錄可能漏掉。"""
    #====================================
    # 沒跑 whisper 就沒有東西可以對照
    #====================================
    if not any(s.get("text_whisper") for s in p["segments"]):
        return []
    #====================================
    # 每位講者對不上的字數比例；校對過的行也算進總數
    #====================================
    total, bad = {}, {}
    for s in p["segments"]:
        total[s["speaker"]] = total.get(s["speaker"], 0) + said_len(s)
        bad[s["speaker"]] = bad.get(s["speaker"], 0) + (said_len(s) if shaky(s) else 0)
    return sorted(((k, bad[k] / n) for k, n in total.items() if n >= UNCLEAR_MIN and bad[k] >= SHAKY_SHARE * n), key=lambda x: -x[1])


def view(r, p):
    """整理稿加上每一段的時間文字、要不要聽原音確認、逐字稿後來有沒有改過。"""
    by_id = {s["id"]: s for s in p["segments"]}
    # 沒跑 whisper 的會議沒有東西可以對照，全部標成不可信沒有意義
    compared = any(s.get("text_whisper") for s in p["segments"])
    out = []
    for q in r["paragraphs"]:
        src = [by_id[i] for i in range(q["from"], q["to"] + 1) if i in by_id]
        size = sum(said_len(s) for s in src)
        checked = bool(q.get("checked"))
        out.append({**q, "speaker": speaker_now(q, p), "time": fmt(q["start"]), "changed": signature(src) != q["sig"], "checked": checked,
                    "edited": "text_ai" in q or "speaker_ai" in q, "added": [] if checked else q["added"],
                    "shaky": not checked and compared and size > 0 and sum(said_len(s) for s in src if shaky(s)) >= SHAKY_SHARE * size})
    return {"paragraphs": out, "_meta": {**r["_meta"], "compared": compared}}


def to_markdown(r, p, title):
    #====================================
    # 標題與說明
    #====================================
    v = view(r, p)
    names = {k: (x.get("name") or k) for k, x in p.get("speakers", {}).items()}
    fixed = sum(q["checked"] for q in v["paragraphs"])
    out = [f"# {title}：整理稿", "",
           f"> {v['_meta']['generated']} 由 AI 把逐字稿理順，不是原話，{len(v['paragraphs'])} 段裡有 {fixed} 段經過人工修改或確認；"
           "有爭議時以逐字稿和錄音為準。方括號是時間，可回校對工具聽原音。"
           "〔？〕是不確定的字，⚠ 是可能聽錯、要聽原音確認的段落。", ""]
    #====================================
    # 逐段輸出
    #====================================
    for q in v["paragraphs"]:
        if q["heading"]:
            out += [f"## {q['heading']}", ""]
        out += [f"**[{q['time']}] {names.get(q['speaker'], q['speaker'])}**：{'⚠ ' if q['shaky'] or q['added'] else ''}{q['text']}", ""]
    return "\n".join(out).rstrip() + "\n"


def load(mdir):
    f = mdir / "readable.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None


def save(mdir, r):
    #====================================
    # 整份換新之前，上一版有人改過就留一份
    #====================================
    old = load(mdir)
    if old and old["_meta"].get("id") != r["_meta"].get("id") and any(q.get("checked") for q in old["paragraphs"]):
        shutil.copyfile(mdir / "readable.json", mdir / "readable.prev.json")
    #====================================
    # 存檔
    #====================================
    (mdir / "readable.json").write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    mdir = Path(sys.argv[1]).resolve()
    if not (mdir / "project.json").exists():
        sys.exit(f"{mdir.name} 還沒有校對專案，請先執行 pipeline/run.py")
    save(mdir, generate(mdir))
    log("完成 → readable.json，在校對工具的「整理稿」看")


if __name__ == "__main__":
    main()
