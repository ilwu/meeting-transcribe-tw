"""校對工具的測試站（5078）：資料在暫存資料夾，一場 40 行的假會議和一場 2 行的；存檔刻意慢 400 毫秒，模擬大的會議。
整理稿與會議紀錄用假的模型：等 1 秒；整理稿每一行原樣放回來，會議紀錄固定那幾條。給 click.mjs、readable.mjs、notes.mjs 用，也可以自己開瀏覽器操作。用 Ctrl+C 關掉。"""
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "pipeline"), str(ROOT / "tests")]
import app  # noqa: E402
import notes  # noqa: E402
import readable  # noqa: E402
import recorder  # noqa: E402
import version  # noqa: E402
import voiceprints  # noqa: E402
from helpers import make_audio, seg, write_meeting  # noqa: E402

tmp = Path(tempfile.mkdtemp())
app.ROOT, recorder.MEETINGS, voiceprints.DB = tmp, tmp / "meetings", tmp / "voiceprints.json"
recorder.transcribe = lambda d: None
voiceprints.available = lambda: False
d = tmp / "meetings" / "2026-01-05_測試會議"
(d / "audio").mkdir(parents=True)
make_audio(d / "audio/16k.m4a", ("tone", 400))
segs = []
for i in range(40):
    s = seg(i, f"第 {i} 行的內容，" + "這一句會長一點，讓它折成兩行以上看看版面，" * (i % 3), speaker="講者A" if i % 2 else "講者B")
    if i % 5 == 1:
        s["fixes"] = [{"original": "內容", "suggestion": "內文", "reason": "測試用", "status": "pending"}]
    # 每 7 行有一行兩個引擎對不上，整理稿會提醒
    s.update(text_whisper="聽到的完全不一樣" if i % 7 == 3 else s["text"], whisper_cer=0.9 if i % 7 == 3 else 0.1)
    segs.append(s)
p = {"name": d.name, "audio": "audio/16k.m4a", "speakers": {"講者A": {"name": "王小明"}, "講者B": {"name": ""}}, "speaker_map": {}, "segments": segs}
(d / "project.json").write_text(json.dumps(p, ensure_ascii=False), encoding="utf-8")
(d / "meeting.json").write_text(json.dumps({"title": "測試會議", "date": "2026-01-05", "source": {"duration_sec": 400}}, ensure_ascii=False), encoding="utf-8")
other = write_meeting(tmp, "2026-01-04_另一場", ["第一行的內容", "第二行的內容"], meta={"title": "另一場", "date": "2026-01-04"})
make_audio(other / "audio/16k.m4a", ("tone", 20))
save = app.save
def slow(name, p):
    time.sleep(0.4)
    save(name, p)


app.save = slow


def fake_model(parts, key, as_json):
    time.sleep(1)
    found = re.findall(r"^#(\d+) \[.*\nA[^：]*：(.*)", parts[0]["text"], re.M)
    return {"paragraphs": [{"heading": "", "speaker": "", "from": int(i), "to": int(i), "text": t} for i, t in found]}


def fake_notes(parts, key, as_json):
    """決議用到第 3、4 行（第 3 行兩個引擎對不上），待辦用到第 10 行（也對不上）。"""
    time.sleep(1)
    return {"title": "測試會議", "summary": "講者B 說明流程", "decisions": [{"text": "先做甲", "time": "00:30"}, {"text": "再做乙", "time": "00:40"}],
            "action_items": [{"owner": "講者B", "task": "準備資料", "due": "2026-01-09", "time": "01:40"}], "open_questions": [],
            "topics": [{"title": "流程", "start": "00:00", "points": [{"text": "開場", "time": "00:00"}]}], "review_items": [{"question": "期限對嗎？", "time": "01:40"}]}


readable.gemini_text, readable.load_env = fake_model, lambda: None
notes.gemini_text, notes.load_env = fake_notes, lambda: None
os.environ.setdefault("GEMINI_API_KEY", "測試站不會用到")
app.VERSION.update(running=version.read(ROOT), ready=True, checking=False)      # 資料夾是暫存的、不是 git repo，版次直接給這個 repo 的
print("資料位置", tmp, flush=True)
app.app.run(host="127.0.0.1", port=5078, debug=False, threaded=True, load_dotenv=False)
