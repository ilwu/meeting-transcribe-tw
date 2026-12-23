"""會議紀錄：從整理稿或逐字稿整理、要聽原音確認的重點、名字跟著換、直接改字。模型一律用假函式。"""
import json

import pytest

import notes
import readable
from helpers import read_project, seg, write_meeting

TALK = "我們先把流程圖整理出來再看每一個欄位"


def reply(**k):
    """模型回的會議紀錄。"""
    return {"title": "週會", "summary": "講者A 說明流程", "decisions": [], "action_items": [], "open_questions": [], "topics": [], "review_items": [], **k}


@pytest.fixture
def meeting(client, data_root, monkeypatch):
    """四行的會議加整理稿：第 1 行兩個引擎對不上。回傳 (資料夾, 網址, 設定模型回什麼, 模型收到的提示詞)。"""
    #====================================
    # 逐字稿與整理稿
    #====================================
    heard = {"text_whisper": "完全不一樣的內容", "whisper_cer": 0.9}
    d = write_meeting(data_root, "2026-01-05_週會", [{"text": TALK, "text_whisper": TALK, "whisper_cer": 0.1}, {"text": TALK, "speaker": "講者B", **heard},
                                                     {"text": TALK, "text_whisper": TALK, "whisper_cer": 0.1}, {"text": TALK, "speaker": "講者B", **heard}])
    paragraphs = [{"heading": "", "speaker": "", "from": i, "to": i, "text": f"整理過的第{i}段"} for i in range(4)]
    readable.save(d, {"paragraphs": readable.tidy(paragraphs, read_project(d)["segments"], {})[0], "_meta": {"id": "稿", "generated": "x"}})
    #====================================
    # 假的模型
    #====================================
    state, asked = {}, []
    monkeypatch.setattr(notes, "load_env", lambda: None)
    monkeypatch.setenv("GEMINI_API_KEY", "假的")

    def model(parts, key, as_json):
        asked.append(parts[0]["text"])
        return json.loads(json.dumps(state["reply"]))
    monkeypatch.setattr(notes, "gemini_text", model)
    return d, f"/api/project/{d.name}", lambda **k: state.update(reply=reply(**k)), asked


#------------------------------------------------------------------------
# 來源
#------------------------------------------------------------------------

def test_notes_come_from_the_version_the_user_is_looking_at(client, meeting):
    d, url, says, asked = meeting
    says()
    n = client.post(f"{url}/notes", json={"source": "readable"}).get_json()
    assert "整理過的第0段" in asked[-1] and TALK not in asked[-1] and n["_meta"]["source"] == "readable"
    n = client.post(f"{url}/notes", json={"source": "transcript"}).get_json()
    assert TALK in asked[-1] and "整理過的" not in asked[-1] and n["_meta"]["source"] == "transcript"
    assert client.post(f"{url}/notes", json={"source": "亂寫"}).status_code == 400


#------------------------------------------------------------------------
# 要聽原音確認的重點
#------------------------------------------------------------------------

def test_only_doubtful_parts_behind_decisions_and_tasks_are_listed(client, meeting):
    #====================================
    # 準備：第 1 段（可能聽錯）用在決議和待辦，第 3 段（也可能聽錯）只出現在主題
    #====================================
    d, url, says, _ = meeting
    says(decisions=[{"text": "先畫圖", "time": "00:10"}, {"text": "沒問題的", "time": "00:20"}],
         action_items=[{"owner": "講者B", "task": "整理欄位", "due": "", "time": "00:10"}],
         topics=[{"title": "其他", "start": "00:30", "points": [{"text": "閒聊", "time": "00:30"}]}])
    m = client.post(f"{url}/notes", json={"source": "readable"}).get_json()["_meta"]
    assert [(c["para"], c["used"]) for c in m["checks"]] == [(1, ["決議「先畫圖」", "待辦「整理欄位」"])]
    assert m["check_total"] == 1
    progress = lambda: client.get("/api/projects/overview").get_json()[0]["check"]
    assert progress() == {"done": 0, "total": 1}
    #====================================
    # 在整理稿按「沒問題」：清單清空，進度算完成
    #====================================
    client.post(f"{url}/readable/1", json={"id": "稿", "checked": True})
    m = client.get(f"{url}/notes").get_json()["_meta"]
    assert m["checks"] == [] and m["check_total"] == 1 and progress() == {"done": 1, "total": 1}


def test_progress_before_notes_exist(client, meeting):
    d, url, _, _ = meeting
    assert client.get("/api/projects/overview").get_json()[0]["check"] == {"done": 0, "total": None}
    (d / "readable.json").unlink()
    assert client.get("/api/projects/overview").get_json()[0]["check"] is None


def test_items_whose_source_changed_later_are_marked(client, meeting):
    d, url, says, _ = meeting
    says(decisions=[{"text": "甲", "time": "00:00"}, {"text": "乙", "time": "00:20"}])
    assert client.post(f"{url}/notes", json={"source": "readable"}).get_json()["_meta"]["changed"] == []
    client.post(f"{url}/readable/2", json={"id": "稿", "text": "後來改了"})
    assert client.get(f"{url}/notes").get_json()["_meta"]["changed"] == ["00:20"]


def test_speakers_who_were_mostly_misheard_are_named(client, meeting):
    #====================================
    # 話太少的不提醒：比例沒有意義
    #====================================
    d, url, says, _ = meeting
    says()
    assert client.post(f"{url}/notes", json={"source": "readable"}).get_json()["_meta"]["unclear"] == []
    #====================================
    # 話夠多：講者B 全部對不上，講者A 都對得上
    #====================================
    p = read_project(d)
    for s in p["segments"]:
        s["text"] = TALK * 6
    (d / "project.json").write_text(json.dumps(p, ensure_ascii=False), encoding="utf-8")
    assert client.get(f"{url}/notes").get_json()["_meta"]["unclear"] == [{"name": "講者B", "share": 1.0}]
    assert "講者B 的發言大多沒聽清楚" in client.get(f"{url}/notes/md").get_json()["text"]


#------------------------------------------------------------------------
# 名字跟著換
#------------------------------------------------------------------------

def test_renaming_and_merging_speakers_updates_the_notes(client, meeting):
    d, url, says, _ = meeting
    says(action_items=[{"owner": "講者B", "task": "講者A 給資料", "due": "", "time": "00:10"}])
    client.post(f"{url}/notes", json={"source": "readable"})
    task = lambda: [client.get(f"{url}/notes").get_json()["action_items"][0][k] for k in ("owner", "task")]
    client.post(f"{url}/speakers", json={"op": "rename", "label": "講者B", "name": "小明"})
    assert task() == ["小明", "講者A 給資料"]
    client.post(f"{url}/speakers", json={"op": "rename", "label": "講者A", "name": "王小明"})
    client.post(f"{url}/speakers", json={"op": "rename", "label": "講者B", "name": "Amy"})
    assert task() == ["Amy", "王小明 給資料"], "「小明」改名不能動到「王小明」"
    client.post(f"{url}/speakers", json={"op": "merge", "src": "講者B", "dst": "講者A"})
    assert task() == ["王小明", "王小明 給資料"]


def test_two_people_with_the_same_name_are_left_alone():
    p = lambda a, b: {"speakers": {"A": {"name": a}, "B": {"name": b}}}
    n = {"summary": "小明說好", "_meta": {"names": {"A": "小明", "B": "小明"}}}
    assert notes.sync_names(n, p("小明", "Amy"))["summary"] == "小明說好"
    n = {"summary": "甲問乙", "_meta": {"names": {"A": "甲", "B": "乙"}}}
    assert notes.sync_names(n, p("乙", "甲"))["summary"] == "乙問甲", "兩個人的名字對調"


#------------------------------------------------------------------------
# 直接改
#------------------------------------------------------------------------

def test_edit_and_delete_items(client, meeting):
    #====================================
    # 準備
    #====================================
    d, url, says, _ = meeting
    says(decisions=[{"text": "甲", "time": "00:00"}, {"text": "乙", "time": "00:20"}], action_items=[{"owner": "Amy", "task": "丙", "due": "2026-01-09", "time": "00:10"}])
    key = client.post(f"{url}/notes", json={"source": "readable"}).get_json()["_meta"]["id"]
    edit = lambda path, value, i=key: client.post(f"{url}/notes/item", json={"id": i, "path": path, "value": value})
    #====================================
    # 改字、清空欄位、清空主要內容等於刪掉那一條
    #====================================
    assert edit("decisions.1.text", " 改過 ").get_json()["decisions"][1]["text"] == "改過"
    assert edit("action_items.0.due", "").get_json()["action_items"][0]["due"] == ""
    assert [x["text"] for x in edit("decisions.0.text", "").get_json()["decisions"]] == ["改過"]
    assert "改過" in (d / "notes.md").read_text(encoding="utf-8")
    #====================================
    # 不能改的、找不到的、過期的
    #====================================
    before = (d / "notes.json").read_bytes()
    for path in ("_meta.id", "decisions.0.time", "decisions.9.text", "decisions.0", "title.x", "沒有"):
        assert edit(path, "壞").status_code == 400, path
    assert edit("title", "").status_code == 400
    assert edit("summary", "壞", "舊的").status_code == 409
    assert (d / "notes.json").read_bytes() == before
    #====================================
    # 重新整理之前留一份
    #====================================
    client.post(f"{url}/notes", json={"source": "readable"})
    assert "改過" in (d / "notes.prev.json").read_text(encoding="utf-8")


def test_answers_keep_the_edits_and_the_source(client, meeting):
    d, url, says, asked = meeting
    says(decisions=[{"text": "甲", "time": "00:00"}], review_items=[{"question": "誰負責？", "time": "00:00"}])
    key = client.post(f"{url}/notes", json={"source": "readable"}).get_json()["_meta"]["id"]
    client.post(f"{url}/notes/item", json={"id": key, "path": "decisions.0.text", "value": "我改的決議"})
    n = client.post(f"{url}/notes", json={"answers": {"誰負責？": "Amy"}}).get_json()
    assert "我改的決議" in asked[-1] and "Amy" in asked[-1] and n["_meta"]["source"] == "readable"
