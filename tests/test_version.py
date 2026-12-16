"""版次（pipeline/version.py）與畫面上的提醒（/api/version）：第幾版、有沒有新版、要不要重開。
用暫存資料夾裡的兩個 git repo 當「GitHub」與使用者電腦上的那一份。"""
import shutil

import pytest

import app
import engine
import version
from helpers import publish, sh

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="沒有 git")


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    """兩個 repo 的範本，整個檔案只建一次（git 在 Windows 上每開一次要零點幾秒）。"""
    base = tmp_path_factory.mktemp("version-template")
    (base / "upstream").mkdir()
    sh(base / "upstream", "init", "-q", "-b", "main")
    publish(base / "upstream", {"app.py": "v1"}, "第一版")
    publish(base / "upstream", {"app.py": "v2"}, "第二版：修好錄音")
    sh(base, "clone", "-q", "upstream", "installed")
    sh(base / "installed", "remote", "set-url", "origin", "../upstream")     # 相對路徑：整組複製到別處還連得到
    return base


@pytest.fixture
def repos(template, tmp_path):
    for name in ("upstream", "installed"):
        shutil.copytree(template / name, tmp_path / name)
    return tmp_path / "upstream", tmp_path / "installed"


#------------------------------------------------------------------------
# 版次
#------------------------------------------------------------------------
def test_version_is_the_number_of_commits_and_the_date(repos):
    _, installed = repos

    #====================================
    # 第幾版、哪一天、改了什麼
    #====================================
    v = version.read(installed)
    date = sh(installed, "log", "-1", "--format=%cd", "--date=short")
    assert (v["number"], v["date"]) == (2, date) and sh(installed, "rev-parse", "HEAD").startswith(v["commit"])
    assert version.label(v) == f"第 2 版・{date}"
    assert [c["title"] for c in version.changes(installed)] == ["第二版：修好錄音", "第一版"]


def test_folders_without_git_history_still_work(repos):
    upstream, installed = repos

    #====================================
    # 放在別的 repo 底下的資料夾：不能拿外面那個 repo 的版次來用
    #====================================
    inner = installed / "unzipped"
    inner.mkdir()
    assert version.read(inner) is None and version.newer(inner) is None
    assert version.label(None) == "版次不明"

    #====================================
    # 只抓了最近一個 commit 的：算不出第幾版，只顯示日期
    #====================================
    sh(upstream.parent, "clone", "-q", "--depth", "1", upstream.as_uri(), "shallow")
    v = version.read(upstream.parent / "shallow")
    assert v["number"] is None and version.label(v) == f"{v['date']} 版"


def test_newer_versions_on_github(repos):
    upstream, installed = repos

    #====================================
    # 已經是最新
    #====================================
    assert version.newer(installed) == []

    #====================================
    # 有兩項更新：列出來，資料夾裡的程式不動
    #====================================
    publish(upstream, {"app.py": "v3"}, "第三版")
    publish(upstream, {"app.py": "v4"}, "第四版")
    assert [c["title"] for c in version.newer(installed)] == ["第四版", "第三版"]
    assert (installed / "app.py").read_text(encoding="utf-8") == "v2" and version.read(installed)["number"] == 2

    #====================================
    # 再來一項只改文件的：使用者感覺不到，不列
    #====================================
    (upstream / "docs").mkdir()
    publish(upstream, {"README.md": "說明", "docs/design.md": "依據"}, "只改文件")
    assert [c["title"] for c in version.newer(installed)] == ["第四版", "第三版"]

    #====================================
    # 連不到 GitHub：不知道有沒有，不是「沒有新版」
    #====================================
    sh(installed, "remote", "set-url", "origin", "../gone")
    assert version.newer(installed) is None


#------------------------------------------------------------------------
# 畫面上的提醒
#------------------------------------------------------------------------
@pytest.fixture
def started(repos, client, monkeypatch):
    """校對工具從 installed 啟動好了。回傳 (upstream, installed, 重新問一次版次)。"""
    upstream, installed = repos
    monkeypatch.setattr(app, "ROOT", installed)
    monkeypatch.setattr(app, "VERSION", {"ready": False, "checking": True, "running": None, "newer": None})

    #====================================
    # 啟動的當下還沒讀好：告訴頁面等一下再問
    #====================================
    v = client.get("/api/version").get_json()
    assert not v["ready"] and v["checking"] and v["notice"] == ""
    app.load_version()
    return upstream, installed, lambda: client.get("/api/version").get_json()


def test_latest_version_has_nothing_to_remind(started):
    _, _, ask = started
    v = ask()
    assert v["ready"] and not v["checking"] and v["running"]["number"] == 2 and v["label"].startswith("第 2 版")
    assert v["notice"] == "" and v["newer"] == [] and v["engine"] is None
    assert [c["title"] for c in v["recent"]] == ["第二版：修好錄音", "第一版"]


def test_reminds_to_restart_when_the_files_are_newer_than_what_is_running(started):
    upstream, installed, ask = started
    publish(upstream, {"app.py": "v3"}, "第三版")

    #====================================
    # 有新版：請使用者升級
    #====================================
    app.load_version()
    v = ask()
    assert "有新版可以升級（1 項更新）" in v["notice"]

    #====================================
    # 資料夾換成新版了、校對工具沒有重開：顯示的還是正在跑的那一版，請使用者重開，不再說有新版
    #====================================
    sh(installed, "pull", "-q", "--ff-only")
    v = ask()
    assert v["running"]["number"] == 2 and v["recent"][0]["title"] == "第二版：修好錄音"
    assert "重新開啟才會用到" in v["notice"] and v["newer"] == []


def test_reminds_to_update_again_when_the_whisper_engine_is_old(started):
    upstream, installed, ask = started

    #====================================
    # 準備：裝著舊引擎的那一組
    #====================================
    exe = engine.server_exe(installed)
    exe.parent.mkdir(parents=True)
    exe.write_text("舊引擎", encoding="utf-8")
    (installed / "vendor/models").mkdir()
    for m in [*engine.MODELS][:-1] + [engine.OLD_DIARIZE]:
        (installed / "vendor/models" / m).write_text("", encoding="utf-8")

    #====================================
    # 說明要再升級一次
    #====================================
    v = ask()
    assert v["engine"] == "舊版" and "引擎有新版" in v["notice"]

    #====================================
    # 程式也有新版：升級會連引擎一起換，只說升級
    #====================================
    publish(upstream, {"app.py": "v3"}, "第三版")
    app.load_version()
    assert "有新版可以升級" in ask()["notice"]
    sh(installed, "pull", "-q", "--ff-only")
    app.load_version()

    #====================================
    # 換好之後就不再提醒
    #====================================
    (installed / "vendor/models" / engine.DIARIZE).write_text("", encoding="utf-8")
    (exe.parent / "version.txt").write_text(engine.VERSION, encoding="utf-8")
    v = ask()
    assert v["engine"] == engine.VERSION and v["notice"] == ""


def test_folder_that_is_not_a_clone_shows_unknown(client, data_root, monkeypatch):
    monkeypatch.setattr(app, "VERSION", {"ready": False, "checking": True, "running": None, "newer": None})
    app.load_version()
    v = client.get("/api/version").get_json()
    assert v["ready"] and v["label"] == "版次不明" and v["notice"] == "" and v["recent"] == []
