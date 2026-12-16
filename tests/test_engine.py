"""whisper 引擎與模型的安裝、換新（utils/engine.py）：成對替換、檢查碼、失敗時舊的還能用。
「網路」是本機的一個小網站，放假的引擎與模型。"""
import functools
import hashlib
import http.server
import platform
import shutil
import sys
import threading
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "utils"))
import engine  # noqa: E402
import transcribe_whisper  # noqa: E402

EXE = "vibe-server.exe" if engine.WIN else "vibe-server"
TURBO, VAD = "ggml-large-v3-turbo.bin", "ggml-silero-v6.2.0.bin"


@pytest.fixture
def site(tmp_path, monkeypatch):
    """假的下載網站，回傳放檔案的資料夾；engine 的網址與檢查碼都指到這裡。"""
    #====================================
    # 放上新版引擎與三個模型
    #====================================
    web = tmp_path / "web"
    web.mkdir()
    with zipfile.ZipFile(web / "server.zip", "w") as z:
        z.writestr(EXE, "新引擎")
        z.writestr("ffmpeg.exe", "ffmpeg")
    for m in engine.MODELS:
        (web / m).write_text("新的 " + m, encoding="utf-8")

    #====================================
    # 開網站
    #====================================
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(web)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/"

    #====================================
    # 換掉網址與檢查碼
    #====================================
    sha = lambda name: hashlib.sha256((web / name).read_bytes()).hexdigest()
    monkeypatch.setattr(engine, "RELEASE", url)
    monkeypatch.setattr(engine, "SERVERS", {(sys.platform, platform.machine().lower()): ("server.zip", sha("server.zip"))})
    monkeypatch.setattr(engine, "MODELS", {m: (url + m, sha(m)) for m in engine.MODELS})
    yield web
    server.shutdown()
    server.server_close()


@pytest.fixture
def old_install(tmp_path, monkeypatch):
    """裝著舊版那一組的電腦，回傳專案資料夾。"""
    root = tmp_path / "installed"
    (root / "vendor/vibe-server").mkdir(parents=True)
    (root / "vendor/models").mkdir()
    (root / "vendor/vibe-server" / EXE).write_text("舊引擎", encoding="utf-8")
    for m in (TURBO, VAD, engine.OLD_DIARIZE):
        (root / "vendor/models" / m).write_text("原本的 " + m, encoding="utf-8")
    monkeypatch.setattr(transcribe_whisper, "MODELS", root / "vendor/models")
    return root


def exe_text(root):
    return (root / "vendor/vibe-server" / EXE).read_text(encoding="utf-8")


def assert_old_pair_still_works(root):
    """舊引擎還在、轉錄會用舊的講者分離模型、沒有留下下載到一半的東西。"""
    assert exe_text(root) == "舊引擎"
    assert Path(transcribe_whisper.diarize_model()).name == engine.OLD_DIARIZE
    assert engine.usable(root) and not (root / "vendor/.download").exists()


#------------------------------------------------------------------------
# 安裝與換新
#------------------------------------------------------------------------
def test_installs_everything_on_a_new_computer(tmp_path, site):
    #====================================
    # 安裝
    #====================================
    assert engine.install(tmp_path)

    #====================================
    # 引擎與模型都就位，再執行一次沒有事要做
    #====================================
    assert exe_text(tmp_path) == "新引擎"
    assert sorted(f.name for f in (tmp_path / "vendor/models").iterdir()) == sorted(engine.MODELS)
    assert engine.todo(tmp_path) == [] and not (tmp_path / "vendor/.download").exists()


def test_replaces_the_old_engine_and_only_downloads_what_changed(old_install, site):
    #====================================
    # 換新之前：能用，轉錄用舊的那一組
    #====================================
    assert_old_pair_still_works(old_install)
    assert engine.todo(old_install) == ["vibe-server", engine.DIARIZE]

    #====================================
    # 換新之後：引擎與講者分離模型一起換，1.6 GB 的 whisper 模型沒有重新下載
    #====================================
    assert engine.install(old_install)
    assert exe_text(old_install) == "新引擎"
    assert Path(transcribe_whisper.diarize_model()).name == engine.DIARIZE
    assert (old_install / "vendor/models" / TURBO).read_text(encoding="utf-8") == "原本的 " + TURBO


#------------------------------------------------------------------------
# 失敗時舊的那一組還能用
#------------------------------------------------------------------------
def test_a_download_that_does_not_match_its_checksum_is_not_used(old_install, site, capsys):
    #====================================
    # 準備：網站上的講者分離模型被換過
    #====================================
    (site / engine.DIARIZE).write_text("被換過的", encoding="utf-8")

    #====================================
    # 不使用，舊的沒有動
    #====================================
    assert not engine.install(old_install)
    out = capsys.readouterr().out
    assert "SHA-256 不符" in out and "照常可以用" in out
    assert_old_pair_still_works(old_install)


def test_no_network(old_install, site, capsys):
    (site / "server.zip").unlink()
    assert not engine.install(old_install)
    assert "照常可以用" in capsys.readouterr().out
    assert_old_pair_still_works(old_install)


def test_old_engine_comes_back_when_the_swap_fails_halfway(old_install, site, monkeypatch):
    #====================================
    # 準備：引擎已經換好，放新模型的時候失敗（例如被防毒軟體鎖住）
    #====================================
    def locked(self, target):
        raise PermissionError("檔案正在使用")
    monkeypatch.setattr(Path, "replace", locked)

    #====================================
    # 舊引擎放回來，和舊模型還是一對
    #====================================
    assert not engine.install(old_install)
    assert_old_pair_still_works(old_install)


#------------------------------------------------------------------------
# 升級時
#------------------------------------------------------------------------
def test_upgrade_does_not_install_whisper_on_computers_without_it(tmp_path, monkeypatch):
    #====================================
    # 準備：沒裝過 whisper 的電腦
    #====================================
    monkeypatch.setattr(engine, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["engine.py", "--upgrade"])
    monkeypatch.setattr(engine, "install", lambda root: pytest.fail("不該安裝"))

    #====================================
    # 什麼都不做，也不算失敗
    #====================================
    assert engine.main() == 0


def test_upgrade_replaces_the_engine_on_computers_that_have_it(old_install, site, monkeypatch):
    monkeypatch.setattr(engine, "ROOT", old_install)
    monkeypatch.setattr(sys, "argv", ["engine.py", "--upgrade"])
    assert engine.main() == 0
    assert exe_text(old_install) == "新引擎" and engine.todo(old_install) == []


def test_both_programs_agree_on_the_model_names():
    assert transcribe_whisper.DIARIZE_MODELS == [engine.DIARIZE, engine.OLD_DIARIZE]
    assert list(engine.MODELS)[-1] == engine.DIARIZE     # 講者分離模型最後才放，swap() 靠這個順序
