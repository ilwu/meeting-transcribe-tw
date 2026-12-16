#!/usr/bin/env python3
"""whisper 的引擎與模型：缺的下載、舊的換新，核對 SHA-256 後放進 vendor/。

用法: python utils/engine.py             安裝（或補齊、換新），已經是最新的不動
      python utils/engine.py --upgrade   升級時用：沒裝過 whisper 的電腦不做任何事
結束碼：都是最新的為 0，否則為 1（這時原本裝好的不會被動到，照樣能用）。
"""
import hashlib
import http.client
import platform
import shutil
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WIN = sys.platform == "win32"
MB = 1024 * 1024

#------------------------------------------------------------------------
# 版本、網址、檢查碼（換版時只改這裡）
#------------------------------------------------------------------------
VERSION = "0.6.19"
RELEASE = f"https://github.com/thewh1teagle/vibe/releases/download/server-v{VERSION}/"
SERVERS = {                                              # (系統, CPU) → (檔名, SHA-256)；只有 Windows 實測過
    ("win32", "amd64"): ("vibe-server-windows-amd64-with-ffmpeg.zip", "1fd5f11b5f2fcc8025e168abdba6daaeaafab6fdfcdae7b98e42d3a7168e0cc4"),
    ("darwin", "arm64"): ("vibe-server-darwin-arm64-with-ffmpeg.tar.gz", "24d230e677aa519e9df981a6198fd830cd958bb317513c5e372c825a7e0b93cf"),
    ("darwin", "x86_64"): ("vibe-server-darwin-amd64-with-ffmpeg.tar.gz", "06759d066e85a3e255da0a730c0a3f777dcacf3c6592b97d3378c11b3ba7b789"),
    ("linux", "x86_64"): ("vibe-server-linux-amd64", "9bc26edcde88b264595bae0e652413f39510b7a89dcc16b9f8cf4f50e7459f1e"),
    ("linux", "aarch64"): ("vibe-server-linux-arm64", "173582653b2a63aa645fade92fb18b7a5479771f4d4f4a14cd22d3bd595ddc5a"),
}
DIARIZE = "nemotron-3-diarization-Q8_0.gguf"
OLD_DIARIZE = "diar_streaming_sortformer_4spk-v2.q8_0.gguf"   # 0.6.10 以前的引擎用的，新引擎讀不了
MODELS = {                                               # 檔名 → (網址, SHA-256)。講者分離模型要放最後，見 swap()
    "ggml-large-v3-turbo.bin": ("https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo.bin",
                                "1fc70f774d38eb169993ac391eea357ef47c88757ef72ee5943879b7e8e2bc69"),
    "ggml-silero-v6.2.0.bin": ("https://huggingface.co/ggml-org/whisper-vad/resolve/main/ggml-silero-v6.2.0.bin",
                               "2aa269b785eeb53a82983a20501ddf7c1d9c48e33ab63a41391ac6c9f7fb6987"),
    DIARIZE: (f"https://huggingface.co/vibe-app/nemotron-3-diarization-gguf/resolve/main/{DIARIZE}",
              "a25f026847d765c8661fd5095c73a0e5f20d310dcb8249c654e3828592a2fc73"),
}


#------------------------------------------------------------------------
# 現在裝了什麼
#------------------------------------------------------------------------
def server_exe(root):
    return root / "vendor/vibe-server" / ("vibe-server.exe" if WIN else "vibe-server")


def server_version(root):
    """裝好時記在旁邊的版本；沒有記的是這支程式出現以前手動裝的舊版。"""
    #====================================
    # 版本記在引擎旁邊的檔案裡
    #====================================
    f = root / "vendor/vibe-server/version.txt"

    #====================================
    # 沒有就是舊版
    #====================================
    return f.read_text(encoding="utf-8").strip() if f.exists() else ""


def todo(root):
    """還缺的、或要換新的；空的代表都是最新。"""
    #====================================
    # 引擎
    #====================================
    server_ok = server_exe(root).exists() and server_version(root) == VERSION

    #====================================
    # 模型
    #====================================
    return ([] if server_ok else ["vibe-server"]) + [m for m in MODELS if not (root / "vendor/models" / m).exists()]


def usable(root):
    """現在裝的能不能轉錄（舊的那一組也算）。"""
    #====================================
    # 講者分離模型新舊有一個就可以
    #====================================
    models = root / "vendor/models"
    diarize = (models / DIARIZE).exists() or (models / OLD_DIARIZE).exists()

    #====================================
    # 引擎與其他模型都要在
    #====================================
    return server_exe(root).exists() and diarize and all((models / m).exists() for m in MODELS if m != DIARIZE)


#------------------------------------------------------------------------
# 下載與替換
#------------------------------------------------------------------------
def fetch(url, dest, sha):
    """下載一個檔，邊下載邊算檢查碼；不符就刪掉並丟出 ValueError。"""
    #====================================
    # 下載
    #====================================
    digest, done, shown = hashlib.sha256(), 0, 0
    with urllib.request.urlopen(url, timeout=60) as r, open(dest, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        print(f"  下載 {dest.name}（{total / MB:.0f} MB）", flush=True)
        while chunk := r.read(MB):
            f.write(chunk)
            digest.update(chunk)
            done += len(chunk)
            if done - shown >= 200 * MB:                 # 大檔要好幾分鐘，讓人看得到有在動
                shown = done
                print(f"    {done / MB:.0f} / {total / MB:.0f} MB", flush=True)

    #====================================
    # 核對
    #====================================
    if digest.hexdigest() != sha:
        dest.unlink()
        raise ValueError(f"{dest.name} 的 SHA-256 不符，沒有使用下載的檔案")


def unpack_server(archive, dest):
    """把引擎放進 dest 資料夾，並記下版本。"""
    #====================================
    # 解開（Linux 的不是壓縮檔，就是執行檔本身）
    #====================================
    dest.mkdir()
    if archive.name.endswith(".zip"):
        shutil.unpack_archive(archive, dest)
    elif archive.name.endswith(".tar.gz"):
        shutil.unpack_archive(archive, dest, filter="data")
    else:
        shutil.move(archive, dest / "vibe-server")
    if not WIN:
        for f in dest.iterdir():
            f.chmod(0o755)

    #====================================
    # 記下版本
    #====================================
    (dest / "version.txt").write_text(VERSION + "\n", encoding="utf-8")


def swap(root, tmp, names):
    """把 tmp 裡準備好的換到正式的位置，中途失敗就把舊引擎放回去。

    引擎和講者分離模型要成對，而轉錄時是看「有沒有新模型」決定用哪一組，所以先換引擎、新模型最後放：
    新模型出現的時候，新引擎一定已經在了。"""
    server, old = root / "vendor/vibe-server", tmp / "old-server"
    try:
        #====================================
        # 引擎
        #====================================
        if "vibe-server" in names:
            if server.exists():
                server.rename(old)
            (tmp / "vibe-server").rename(server)

        #====================================
        # 模型（照 MODELS 的順序，講者分離在最後）
        #====================================
        for m in MODELS:
            if m in names:
                (tmp / m).replace(root / "vendor/models" / m)
    except OSError:
        if old.exists():
            if server.exists():
                shutil.rmtree(server)
            old.rename(server)
        raise


def install(root):
    """補齊或換新，回傳是否都是最新的了。"""
    #====================================
    # 要做什麼、這個平台有沒有
    #====================================
    names = todo(root)
    if not names:
        print("whisper 的引擎與模型都是最新的。")
        return True
    asset = SERVERS.get((sys.platform, platform.machine().lower()))
    if "vibe-server" in names and not asset:
        print(f"沒有適合這台電腦的 vibe-server（{sys.platform} {platform.machine()}），whisper 裝不了。")
        return False

    #====================================
    # 全部下載、核對好，才動正式的位置；暫存放在 vendor/ 裡，同一個磁碟才能直接改名換過去
    #====================================
    tmp = root / "vendor/.download"
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        tmp.mkdir(parents=True)
        (root / "vendor/models").mkdir(exist_ok=True)
        for n in names:
            if n == "vibe-server":
                archive = tmp / asset[0]
                fetch(RELEASE + asset[0], archive, asset[1])
                unpack_server(archive, tmp / "vibe-server")
            else:
                fetch(MODELS[n][0], tmp / n, MODELS[n][1])
        swap(root, tmp, names)
    except (OSError, ValueError, http.client.HTTPException) as e:   # 連不到網路、檢查碼不符、檔案正在使用
        print(f"  沒有完成：{e}")
        if usable(root):
            print("  原本的引擎沒有動，轉錄照常可以用；再執行一次會重試。")
        return False
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    #====================================
    # 結果
    #====================================
    print(f"whisper 的引擎與模型都換成最新的了（vibe-server {VERSION}）。")
    if (root / "vendor/models" / OLD_DIARIZE).exists():
        print(f"  vendor/models/{OLD_DIARIZE} 是舊引擎用的，不再需要，可以自己刪掉。")
    return True


def main():
    try:
        sys.stdout.reconfigure(errors="replace")        # 主控台是 cp950 時，印不出的字變成 ? 而不是整個當掉
    except (AttributeError, ValueError):
        pass
    if "--upgrade" in sys.argv and (not server_exe(ROOT).exists() or not todo(ROOT)):
        return 0                                         # whisper 是選用的：沒裝過的不替使用者裝
    return 0 if install(ROOT) else 1


if __name__ == "__main__":
    sys.exit(main())
