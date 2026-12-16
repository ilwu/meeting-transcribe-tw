"""版次：這個資料夾是第幾版（git 的第幾個 commit）、哪一天的、GitHub 上有沒有更新的。

不用人工維護，每推一次自動加一。不是用 git 取得的資料夾、電腦沒有 git，版次就是 None（顯示「版次不明」）。
"""
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# 使用者感覺得到的更新：只改了文件、測試的不算，不用列給使用者看，也不用為它升級
FOR_USERS = [".", ":(exclude)*.md", ":(exclude)docs", ":(exclude)tests", ":(exclude).github"]


def git(root, *args, timeout=20):
    """執行 git，回傳印出的內容；失敗、逾時、沒有 git 都回傳 None。"""
    #====================================
    # 執行：不能跳出來要帳號密碼（在背景跑，沒有人會回答）
    #====================================
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    try:
        r = subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=root, env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None

    #====================================
    # 成功才有結果
    #====================================
    return r.stdout.strip() if r.returncode == 0 else None


def read(root=ROOT):
    """資料夾裡現在是哪一版：{"number", "date", "commit"}，讀不到回傳 None。"""
    #====================================
    # 這個資料夾本身要是 git 取得的：放在別的 repo 底下時，git 會回答外面那個 repo 的版本
    #====================================
    if not (root / ".git").exists():
        return None
    head = git(root, "log", "-1", "--format=%h%x09%cd", "--date=short")
    if not head:
        return None
    commit, date = head.split("\t")

    #====================================
    # 第幾版；只抓了最近幾個 commit 的（git clone --depth）算出來會不對，就只顯示日期
    #====================================
    shallow = (root / ".git" / "shallow").exists()
    count = None if shallow else git(root, "rev-list", "--count", "HEAD")
    return {"number": int(count) if count else None, "date": date, "commit": commit}


def label(v):
    """給人看的寫法。"""
    if not v:
        return "版次不明"
    return f"第 {v['number']} 版・{v['date']}" if v["number"] else f"{v['date']} 版"


def changes(root, span="HEAD", limit=8):
    """改了什麼（FOR_USERS），新的在前：[{"date", "title"}]。span 是 git 的範圍，例如 HEAD..origin/main。"""
    #====================================
    # 讀 commit 的標題
    #====================================
    out = git(root, "log", f"-{limit}", "--format=%cd%x09%s", "--date=short", span, "--", *FOR_USERS)

    #====================================
    # 一行一筆
    #====================================
    return [dict(zip(("date", "title"), line.split("\t", 1))) for line in (out or "").splitlines()]


def newer(root=ROOT):
    """GitHub 上比這裡新的更新，新的在前；已經是最新是空的，查不到（沒有網路、不是 git 取得的）是 None。
    只會從 GitHub 抓版本資料，不會改動資料夾裡的程式，也不會送出任何東西。"""
    if not (root / ".git").exists() or git(root, "fetch", "--quiet", timeout=60) is None:
        return None
    if git(root, "rev-parse", "@{u}") is None:           # 沒有對應的遠端分支，無從比較
        return None
    return changes(root, "HEAD..@{u}", limit=50)
