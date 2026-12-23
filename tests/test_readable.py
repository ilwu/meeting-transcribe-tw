"""整理稿：分批、過濾 whisper 的亂字、驗證模型回的段落、提醒哪些段落要聽原音。模型一律用假函式。"""
import json
import re

import pytest

import readable
from helpers import read_project, seg, write_meeting

NAMES = {"講者A": "王小明", "講者B": "講者B"}
TALK = "我們先把流程圖整理出來再看每一個欄位"


def para(lo, hi, text="整理後的內容", **k):
    return {"heading": "", "speaker": "王小明", "from": lo, "to": hi, "text": text, **k}


#------------------------------------------------------------------------
# 送給模型之前
#------------------------------------------------------------------------

@pytest.mark.parametrize("text, heard, ok, why", [
    (TALK, "我們先把流程圖整理出來在看每一個欄位", True, "正常的對照"),
    (TALK, "", False, "沒有對照"),
    ("好。", "這一段其實沒有人說話但是引擎編了很長的一串字出來給我們看", False, "比原文長太多"),
    (TALK * 3, "這兩份應該是一樣的但是那個這兩份應該是一樣的但是那個這兩份應該是一樣的", False, "繞圈"),
])
def test_whisper_noise_is_not_sent(text, heard, ok, why):
    assert bool(readable.usable_whisper(seg(0, text, text_whisper=heard))) == ok, why


def test_chunks_break_when_the_speaker_changes(monkeypatch):
    #====================================
    # 每行 18 字、上限 40 字：第 3 行滿了，但到換人的第 4 行才切
    #====================================
    monkeypatch.setattr(readable, "CHUNK_CHARS", 40)
    segs = [seg(i, TALK, speaker="講者A" if i < 4 else "講者B") for i in range(6)]
    chunks = readable.split_chunks(segs)
    assert [s["id"] for c in chunks for s in c] == list(range(6))
    assert all(len(c) for c in chunks) and chunks[1][0]["id"] in (3, 4)


#------------------------------------------------------------------------
# 模型回來之後
#------------------------------------------------------------------------

def test_lines_the_model_skipped_come_back_as_they_are():
    #====================================
    # 模型漏了第 1、2 行：第 1 行是內容要補，第 2 行是附和不用
    #====================================
    segs = [seg(0, TALK), seg(1, "這一行模型沒有整理到"), seg(2, "好。"), seg(3, TALK)]
    out, missed = readable.tidy([para(0, 0), para(3, 3)], segs, NAMES)
    assert missed == 1
    assert [(q["from"], q.get("raw", False)) for q in out] == [(0, False), (1, True), (3, False)]
    assert out[1]["text"] == "這一行模型沒有整理到"


@pytest.mark.parametrize("bad", [
    None, "不是清單", [{"text": "沒有行號"}], [para(5, 9)], [para(1, 0)], [para(0, 1, text="  ")], ["字串"],
])
def test_unusable_reply_falls_back_to_the_transcript(bad):
    out, missed = readable.tidy(bad, [seg(0, TALK), seg(1, TALK)], NAMES)
    assert missed == 2 and [q["text"] for q in out] == [TALK, TALK]


@pytest.mark.parametrize("written, want, why", [
    ("王小明", "講者A", "取過名字的"),
    ("講者B", "講者B", "還沒取名字的"),
    ("路人甲", "講者B", "模型自己猜的名字不採用，取說最多話的人"),
    (None, "講者B", "沒寫"),
])
def test_speaker_must_really_be_in_those_lines(written, want, why):
    segs = [seg(0, "這樣可以嗎", speaker="講者A"), seg(1, TALK, speaker="講者B")]
    assert readable.pick_speaker(written, segs, NAMES) == want, why


@pytest.mark.parametrize("text, want, why", [
    ("Amy 說要先送簽", ["Amy"], "原話是「阿力說」，模型從詞彙表猜了一個人"),
    ("AB101 的資料放在 table 裡", [], "原話說「101」，補上代碼開頭不算；大小寫不同也不算"),
    ("BOM 要先審核", [], "只有 whisper 聽到的也算原話"),
])
def test_names_nobody_said_are_reported(text, want, why):
    src = [seg(0, "阿力說 101 的資料放在 Table 裡", text_whisper="發現說101的資料BOM放在裡面")]
    assert readable.added_words(text, src) == want, why


def test_names_nobody_said_are_marked_in_the_text():
    segs = [seg(0, "我去找了之後阿力說要先送簽，再看流程圖")]
    out, _ = readable.tidy([para(0, 0, "Amy 說要先送簽，〔？Amy〕再看流程圖")], segs, NAMES)
    assert out[0]["text"] == "〔？Amy〕 說要先送簽，〔？Amy〕再看流程圖" and out[0]["added"] == ["Amy"]


def test_words_the_user_checked_are_not_doubted():
    #====================================
    # 校對過的行：不送 whisper 的版本，模型標的問號也拿掉
    #====================================
    done = seg(0, "還有一塊叫備料庫", status="edited", text_whisper="還有一塊叫被料褲")
    assert "被料褲" not in readable.line_text(done, NAMES) and "已校對" in readable.line_text(done, NAMES)
    assert readable.trust_checked("還有一塊叫〔？備料庫〕", [done]) == "還有一塊叫備料庫"
    #====================================
    # 沒校對過的照樣標
    #====================================
    assert readable.trust_checked("還有一塊叫〔？備料庫〕", [{**done, "status": "pending"}]) == "還有一塊叫〔？備料庫〕"
    assert readable.trust_checked("這句〔？〕", [done]) == "這句〔？〕"


def test_overly_short_paragraph_is_reported():
    segs = [seg(0, TALK * 10)]
    assert readable.tidy([para(0, 0, "先整理流程圖")], segs, NAMES)[0][0]["thin"]
    assert not readable.tidy([para(0, 0, TALK * 5)], segs, NAMES)[0][0]["thin"]
    #====================================
    # 拆成好幾段的要合起來算
    #====================================
    assert not any(q["thin"] for q in readable.tidy([para(0, 0, TALK * 2), para(0, 0, TALK * 2)], segs, NAMES)[0])


def test_paragraphs_split_from_one_long_line_start_at_different_times():
    long = {**seg(0, TALK * 10), "end": 100.0}
    out, _ = readable.tidy([para(0, 0, "甲" * 30), para(0, 0, "乙" * 10)], [long], NAMES)
    assert [q["start"] for q in out] == [0.0, 75.0]


#------------------------------------------------------------------------
# 提醒：要聽原音的段落、逐字稿後來改過
#------------------------------------------------------------------------

def shown(segs, now=None):
    r = {"paragraphs": readable.tidy([para(0, len(segs) - 1)], segs, NAMES)[0], "_meta": {}}
    return readable.view(r, {"segments": now or segs, "speakers": NAMES})["paragraphs"][0]


def test_shaky_paragraphs_are_found_by_the_program():
    good, bad = seg(0, TALK, text_whisper=TALK, whisper_cer=0.1), seg(1, TALK, text_whisper="完全不一樣", whisper_cer=0.9)
    assert shown([good, bad])["shaky"]
    assert not shown([good, {**bad, "whisper_cer": 0.3}])["shaky"]
    assert not shown([good, {**bad, "status": "accepted"}])["shaky"], "使用者聽過、接受了就不用再提醒"
    assert not shown([seg(0, TALK), seg(1, TALK)])["shaky"], "整場沒跑 whisper，沒有東西可以對照"


def test_paragraph_follows_the_speaker_of_its_lines():
    #====================================
    # 第 0、1 行原本是講者A 的，後來改成講者B：整理稿跟著換，但不算逐字稿改過
    #====================================
    segs = [seg(0, TALK), seg(1, TALK), seg(2, "好。", speaker="講者B")]
    q = shown(segs, [{**s, "speaker": "講者B"} for s in segs])
    assert q["speaker"] == "講者B" and not q["changed"]


def test_paragraph_knows_its_lines_were_edited_later():
    segs = [seg(0, TALK), seg(1, TALK)]
    assert not shown(segs)["changed"]
    assert shown(segs, [segs[0], {**segs[1], "text": "校對過的內容"}])["changed"]
    assert shown(segs, [segs[0]])["changed"], "重建之後行數變了"


#------------------------------------------------------------------------
# 網頁的接口
#------------------------------------------------------------------------

def test_readable_is_made_saved_and_exported(client, data_root, monkeypatch):
    #====================================
    # 準備：假的模型只整理第 0 行
    #====================================
    d = write_meeting(data_root, "2026-01-05_週會", [TALK, "第二行沒有被整理到"], meta={"title": "週會"})
    before = (d / "project.json").read_bytes()
    monkeypatch.setattr(readable, "load_env", lambda: None)
    monkeypatch.setenv("GEMINI_API_KEY", "假的")
    monkeypatch.setattr(readable, "gemini_text", lambda parts, key, as_json: {"paragraphs": [para(0, 0, "理順之後的話", heading="流程")]})
    url = f"/api/project/{d.name}/readable"
    #====================================
    # 還沒整理
    #====================================
    assert client.get(url).get_json() is None
    assert client.get(url + "/md").status_code == 404
    #====================================
    # 整理：逐字稿一個位元組都不能變
    #====================================
    made = client.post(url, json={}).get_json()
    assert [q["text"] for q in made["paragraphs"]] == ["理順之後的話", "第二行沒有被整理到"]
    assert client.get(url).get_json() == made
    assert (d / "project.json").read_bytes() == before
    #====================================
    # 另存
    #====================================
    md = client.get(url + "/md").get_json()["text"]
    assert md.startswith("# 週會：整理稿") and "## 流程" in md and "**[00:00] 講者A**：理順之後的話" in md


def test_failure_keeps_the_previous_version(client, data_root, monkeypatch):
    #====================================
    # 準備：已經有一份整理稿，這次模型完全沒回
    #====================================
    d = write_meeting(data_root, "2026-01-05_週會", [TALK])
    r = {"paragraphs": readable.tidy([para(0, 0, "上一次的")], read_project(d)["segments"], NAMES)[0], "_meta": {"generated": "x"}}
    readable.save(d, r)
    monkeypatch.setattr(readable, "load_env", lambda: None)
    monkeypatch.setenv("GEMINI_API_KEY", "假的")
    monkeypatch.setattr(readable, "gemini_text", lambda parts, key, as_json: None)
    #====================================
    # 回報失敗，舊的還在
    #====================================
    assert client.post(f"/api/project/{d.name}/readable", json={}).status_code == 502
    assert json.loads((d / "readable.json").read_text(encoding="utf-8")) == r


#------------------------------------------------------------------------
# 使用者修改
#------------------------------------------------------------------------

def saved(root, texts, *paragraphs):
    """一場會議加一份整理稿，回傳 (資料夾, 網址)。"""
    d = write_meeting(root, "2026-01-05_週會", texts)
    segs = read_project(d)["segments"]
    readable.save(d, {"paragraphs": readable.tidy(list(paragraphs), segs, NAMES)[0], "_meta": {"id": "第一版", "generated": "x"}})
    return d, f"/api/project/{d.name}/readable"


def fake_model(monkeypatch):
    """假的模型：每一行整理成「重做#行號」，並記下每次收到哪幾行。"""
    asked = []

    def reply(parts, key, as_json):
        ids = [int(x) for x in re.findall(r"^#(\d+) \[", parts[0]["text"], re.M)]
        asked.append(ids)
        return {"paragraphs": [para(i, i, f"重做#{i}") for i in ids]}
    monkeypatch.setattr(readable, "load_env", lambda: None)
    monkeypatch.setenv("GEMINI_API_KEY", "假的")
    monkeypatch.setattr(readable, "gemini_text", reply)
    return asked


def test_edit_confirm_and_revert_one_paragraph(client, data_root):
    #====================================
    # 改文字：提醒消失、記得 AI 的版本、逐字稿不動
    #====================================
    d, url = saved(data_root, [{"text": TALK, "text_whisper": "完全不一樣的內容", "whisper_cer": 0.9}, TALK], para(0, 0, "Amy 說〔？乙〕"), para(1, 1))
    before = (d / "project.json").read_bytes()
    q = client.get(url).get_json()["paragraphs"][0]
    assert q["shaky"] and q["added"] == ["Amy"] and not q["edited"]
    q = client.post(f"{url}/0", json={"id": "第一版", "text": " 改好的內容 "}).get_json()
    assert q["text"] == "改好的內容" and q["edited"] and not q["shaky"] and not q["added"]
    assert client.get(url).get_json()["paragraphs"][0] == q
    assert (d / "project.json").read_bytes() == before
    #====================================
    # 再改一次之後還原：回到 AI 的版本，不是上一次改的
    #====================================
    client.post(f"{url}/0", json={"id": "第一版", "text": "又改一次"})
    q = client.post(f"{url}/0", json={"id": "第一版", "revert": True}).get_json()
    assert q["text"] == "〔？Amy〕 說〔？乙〕" and q["shaky"] and not q["edited"]
    #====================================
    # 沒問題：提醒消失，問號拿掉
    #====================================
    q = client.post(f"{url}/0", json={"id": "第一版", "checked": True}).get_json()
    assert q["text"] == "Amy 說乙" and not q["shaky"]


@pytest.mark.parametrize("body, status, why", [
    ({"id": "第一版", "text": "  "}, 400, "改成空的"),
    ({"id": "第一版", "speaker": "路人"}, 400, "沒有這位講者"),
    ({"id": "舊的", "text": "甲"}, 409, "別的分頁已經重新整理過"),
])
def test_bad_edits_change_nothing(client, data_root, body, status, why):
    d, url = saved(data_root, [TALK], para(0, 0))
    before = (d / "readable.json").read_bytes()
    assert client.post(f"{url}/0", json=body).status_code == status, why
    assert client.post(f"{url}/9", json={"id": "第一版", "text": "甲"}).status_code == 409
    assert (d / "readable.json").read_bytes() == before


def test_merging_speakers_updates_the_readable_version(client, data_root):
    #====================================
    # 準備：第 0 段照逐字稿是講者A，第 1 段使用者指定成講者B
    #====================================
    d, url = saved(data_root, [TALK, TALK, {"text": TALK, "speaker": "講者B"}, {"text": TALK, "speaker": "講者C"}], para(0, 0), para(1, 1), para(2, 2), para(3, 3))
    client.post(f"{url}/1", json={"id": "第一版", "speaker": "講者B"})
    who = lambda: [q["speaker"] for q in client.get(url).get_json()["paragraphs"]]
    assert who() == ["講者A", "講者B", "講者B", "講者C"]
    #====================================
    # 講者B 併到講者C：照逐字稿的和指定的都換，沒有一段算過期
    #====================================
    client.post(f"/api/project/{d.name}/speakers", json={"op": "merge", "src": "講者B", "dst": "講者C"})
    assert who() == ["講者A", "講者C", "講者C", "講者C"]
    assert not any(q["changed"] for q in client.get(url).get_json()["paragraphs"])


def test_redo_keeps_what_the_user_edited(client, data_root, monkeypatch):
    #====================================
    # 準備：第 1 行拆成兩段，只改了其中一段；第 3 行按過沒問題
    #====================================
    asked = fake_model(monkeypatch)
    d, url = saved(data_root, [TALK] * 5, para(0, 0), para(1, 1, "前半"), para(1, 1, "後半"), para(2, 2), para(3, 3, "確認過"), para(4, 4))
    client.post(f"{url}/1", json={"id": "第一版", "text": "改過的前半"})
    client.post(f"{url}/4", json={"id": "第一版", "checked": True})
    #====================================
    # 重新整理：改過的留著（拆開的另一半也留），其他重做，留著的行不送給模型
    #====================================
    r = client.post(url, json={}).get_json()
    assert [q["text"] for q in r["paragraphs"]] == ["重做#0", "改過的前半", "後半", "重做#2", "確認過", "重做#4"]
    assert sorted(asked) == [[0], [2], [4]] and r["_meta"]["kept"] == 3
    assert json.loads((d / "readable.prev.json").read_text(encoding="utf-8"))["_meta"]["id"] == "第一版"
    #====================================
    # 還是可以還原成 AI 的版本；舊的編號不能再用
    #====================================
    assert client.post(f"{url}/1", json={"id": "第一版", "revert": True}).status_code == 409
    assert client.post(f"{url}/1", json={"id": r["_meta"]["id"], "revert": True}).get_json()["text"] == "前半"


def test_edited_paragraph_is_redone_when_its_transcript_changed(client, data_root, monkeypatch):
    fake_model(monkeypatch)
    d, url = saved(data_root, [TALK, TALK], para(0, 0), para(1, 1))
    client.post(f"{url}/0", json={"id": "第一版", "text": "我改的"})
    client.post(f"/api/project/{d.name}/segment/0", json={"text": "逐字稿後來改了"})
    assert client.get(url).get_json()["paragraphs"][0]["changed"]
    assert [q["text"] for q in client.post(url, json={}).get_json()["paragraphs"]] == ["重做#0", "重做#1"]
    assert "我改的" in (d / "readable.prev.json").read_text(encoding="utf-8")


def test_redo_with_everything_kept_does_not_call_the_model(client, data_root, monkeypatch):
    asked = fake_model(monkeypatch)
    _, url = saved(data_root, [TALK, "好。"], para(0, 0))
    client.post(f"{url}/0", json={"id": "第一版", "checked": True})
    assert [q["text"] for q in client.post(url, json={}).get_json()["paragraphs"]] == ["整理後的內容"] and asked == []
