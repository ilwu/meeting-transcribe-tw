# CLAUDE.md

給在這個 repo 工作的 Claude Code（以及人類開發者）的開發指引。

**新安裝的電腦**（使用者請你安裝、或這台還沒有 `.venv`／`.env`）：照 [`docs/install.md`](docs/install.md) 做，下面的開發指引先不用讀。使用者請你升級，也照那一份的「升級」一節。

## 文件地圖

| 文件 | 內容 |
|---|---|
| `README.md` | 功能、安裝、使用方式、已知限制 |
| `docs/install.md` | 安裝步驟（給 Claude Code 照做；下載網址、版本、檢查碼寫在這裡，whisper 的寫在 `utils/engine.py`） |
| `docs/design.md` | 每個設計的實驗依據與沒採用的方案 |
| 本檔 | 架構、資料模型與不變量、開發慣例、驗證方式 |

- **寫文件規則**：只寫現在為真的內容，推翻的移出（過程寫進 commit 訊息）；同一件事只在一處當本體，其他處一句＋指標；門檻等數值以程式常數為準，文件只寫它的依據（`docs/design.md`）。repo 裡的文件是要公開的最終狀態：待辦、草案、討論中的傾向不寫進來。
- 若有 `CLAUDE.local.md`（不進 git），那是這台電腦自己的狀態與筆記指標，先讀它。

## 專案在做什麼

把會議錄音／影片轉成繁體中文逐字稿，再用本機網頁工具逐行聽、逐行校對：

```
source.* ─ffmpeg→ audio/16k.m4a ─(>28 分鐘切段)→ Gemini 加詞彙表 ─┐
                                └─ whisper（vibe-server，選用）────┤
                                                                   ↓
         build_project.py：合併各段、以 whisper 校正時間戳、跨段講者對齊、標可疑行
                                                                   ↓
                     project.json ←→ app.py + static/index.html（校對工具）→ corrected.md
```

## 檔案職責

| 檔案 | 職責 |
|---|---|
| `pipeline/run.py` | 一個指令跑完整流程，最後接著做整理稿（`make_readable()`，做不成不影響逐字稿；只有這次真的轉錄的才做，重跑補畫面不會多花錢；`--no-readable` 不做）；開頭 `import_raw()` 把直接丟進資料夾的原檔整理好（唯一的媒體檔 → `source.*`、已經有聲音來源時另外放進來的那一個影片 → `screen.*`、`*.vtt` → `transcripts/teams.vtt`、補建 `meeting.json`）；每步產出已存在就跳過（`--force` 重跑），可中斷後重跑。影片來源會先抽關鍵畫面建畫面詞彙表、PDF 建資料詞彙表；結尾超過 1 分鐘的完全無聲不送轉錄；錄音頁錄的雙聲道檔在 `prepare_audio()` 決定用不用電腦那一軌（`computer_audio()`：右聲道累計有聲音達 `COMPUTER_MIN_SEC` 才和麥克風混在一起，`--computer-audio on|off|auto` 可手動指定，要和 `--force` 一起用）；`--force` 重轉時已經切好的各段會照原來的位移從新的音檔重切（`recut()`）；有 `screen.*` 時畫面從它來：`screen_offset()` 用兩邊聲音「變大聲的瞬間」做比對（`align()`）算出它比錄音晚幾秒開始，對不上就用檔名或檔案裡的開錄時間估，截圖與畫面時間軸一律換算成錄音的時間（`--screen-offset` 可手動指定，只重做畫面） |
| `pipeline/transcribe_gemini.py` | Gemini generateContent 呼叫（`call`、`load_env`），也可單獨當 CLI 測試 |
| `pipeline/gemini_transcribe.py` | Gemini 3.5 Transcribe 專用模型與 Files API 上傳（`upload_file`） |
| `pipeline/transcribe_whisper.py` | 啟動 vibe-server、送 whisper 轉錄（講者分離 + VAD）；引擎與模型由 `utils/engine.py` 安裝 |
| `pipeline/build_project.py` | 由各段稿與 whisper JSON 建立／重建 `project.json` |
| `pipeline/notes.py` | 會議紀錄：`generate()` 把逐字稿（校對後文字、講者名稱）與畫面時間軸合併送 Gemini（JSON 輸出），範本 `general`／`logic`，來源是整理稿或逐字稿（`source_rows()`）；`view()` 每次讀取時現算要確認的重點（決議、待辦引用到而且可能聽錯的段落）、來源內容後來改過的條目、聽不清楚的講者，`sync_names()` 讓講者改名、合併跟著換，`amend()` 改一處；`snap_times()` 把所有 time 對齊到不晚於它的逐字稿行、超出範圍的清空並計數；`--answers` 依「待確認」回答重整。輸出 `notes.json`、`notes.md`；校對工具 `/api/project/<名>/notes` 讀寫 |
| `pipeline/readable.py` | 整理稿：`generate()` 依字數分批（`split_chunks()`，切在換人說話的地方）把兩個引擎的文字並排送 Gemini，`tidy()` 驗證回來的段落：行號要對得上、漏掉的行照原文補、講者照專案的、原話沒有的英數詞標〔？〕；`view()` 每次讀取時現算哪些段落要聽原音（兩個引擎對不上）、哪些段落的逐字稿後來改過。講者跟著那幾行逐字稿走（`speaker_now()`），合併、改名不算過期；`amend()` 改一段、確認沒問題、還原（AI 的版本留在 `text_ai`、`speaker_ai`）；重新整理時 `kept_paragraphs()` 留著 `checked` 而且逐字稿沒再改的段落，那幾行不送給模型，`save()` 換新之前把有人改過的上一版留成 `readable.prev.json`。只寫 `readable.json`，不動 `project.json`。校對工具 `/api/project/<名>/readable`、`/readable/<第幾段>`、`/readable/md` |
| `pipeline/correct.py` | 校對輔助：`suggest()`／`merge()` 錯字建議（只收「最短原文片段 → 建議」，程式驗證後才給使用者）；`glossary_suggestions()` 彙整所有會議的 `learned` 與講者名稱；`guess_speaker_names()` 從對話推測講者名字，名字或別名（`name_aliases()` 從詞彙表抓）必須出現在證據時間附近 |
| `pipeline/fillers.py` | 清語助詞：`clean_rules()` 規則刪純語助詞；`clean()` 再請 Gemini 刪要看上下文的贅詞，`only_deletions()` 驗證只刪不改、每段刪除都是贅詞清單裡的詞或與緊鄰的字重複、英數字不刪、刪除比例有上限；只處理 `status` 為 `pending` 的行。校對工具 `/api/project/<名>/fillers`、`/fillers/undo` |
| `pipeline/voiceprints.py` | 聲紋（sherpa-onnx + ERes2Net，`vendor/models/spk/`）：`speaker_prints()` 每個講者的聲紋與一致性 `purity`（剔除不像的段落）；`enroll()` 取名時學，聲音明顯更像另一個已知的人就不學、回傳警告（存成 `speakers[標籤].voice_warning`）；`match()`／`apply_match()` 很像的自動帶入、次像的列為名字建議，每位講者只考慮自己最像的人、一人一場只自動帶入一位（兩位都最像同一人時列「合併」建議 `merge_into`），不跟同一場比；`reject()`「不是他」。門檻見程式常數與 `docs/design.md`；資料庫 `voiceprints.json` 在根目錄（不進 git） |
| `pipeline/textutil.py` | 共用的文字正規化 `norm` 與 `cer` |
| `pipeline/compare.py` | 多份逐字稿兩兩 CER（支援 txt、Teams vtt、whisper json） |
| `app.py`、`static/index.html` | 校對工具（Flask + 單頁 HTML，三欄：會議清單／整理稿或逐字稿／講者・AI 工具・會議紀錄；中間兩種模式由 `setMode()` 切換，HTML 上的 `data-in` 寫明哪個模式才看得到），port 5077；每個請求先過 `only_own_page()`（Host 必須是本機；別的來源只能用連結整頁開啟，不能放進框裡；會改東西的請求必須來自自己的頁面而且是 JSON），回應一律帶 `X-Frame-Options` 與 `frame-ancestors 'none'`；`/api/projects/overview` 給左欄（標題、日期、進度，依 mtime 快取）；`/api/project` 另附 `transcripts/screen_timeline.json`（不寫回 project.json），`/frame/<專案>/<檔名>` 提供截圖；`/api/search` 跨會議搜尋 `text`（依 project.json 的 mtime 快取） |
| `recorder.py`、`static/record.html` | 錄音（`/record`）：只有一條錄音路徑。`_capture()` 用 soundcard 抓麥克風與**所有喇叭**播出的聲音（WASAPI loopback；會議軟體可自己指定喇叭，不一定是 Windows 預設），以麥克風為時鐘寫成雙聲道交給 ffmpeg 的 stdin：左聲道是麥克風、右聲道是電腦播出的聲音。`_SpeakerMix` 管喇叭那一軌：每個喇叭一條讀取執行緒，沒有資料的時段是靜音，打不開的喇叭記在 `capture.log` 後略過，每 `SPEAKER_SCAN_SEC` 秒重新找一次喇叭（錄音中途接上的也會錄）。開錄前 `_probe()` 先試開麥克風，失敗不建資料夾；`meeting.json` 的 `recording.channels` 記著這是兩軌的檔；每 `SEGMENT_SEC` 秒存一個 ADTS 小檔到 `<會議>/rec/`，結束時無損合併成 `source.m4a` 並刪掉小檔；當機留下的 `rec/` 由 `unfinished()` 偵測、`finalize()` 合併；`pending()` 列出有媒體檔但沒有 `project.json` 的會議供頁面一鍵轉錄，`screen_pending()` 列出已經有逐字稿、之後才放進影片而畫面還沒處理的（同一個按鈕、同一支 `run.py`，做過的步驟會跳過，所以只補畫面、不重轉）；`transcribe()` 只是排進佇列，一次只跑一場 `run.py`（同時跑會搶同一顆內顯跑 whisper），排隊的狀態是「排隊中」、佇列不跨 app.py 重開；開始下一場前會等系統裡別處開的 `run.py`（app.py 重開前留下的、命令列開的）跑完；轉錄進度一律從各會議的 `run.log` 解析（app.py 重開後仍看得到） |
| `static/tailwind.css` → `static/app.css` | 兩個頁面共用的樣式：Tailwind v4，`tailwind.css` 是來源（逐字稿行、按鈕等 JS 動態產生的元件定義成 class），編好的 `app.css` 進 git，使用者不用建置 |
| `docs/install.md`、`utils/doctor.py`、`start.bat`／`start.sh` | 安裝：給 Claude Code 照做的安裝指南（固定下載網址與 SHA-256、要停下來問使用者的點）；自我檢查（必要／建議／選用，`--online` 驗金鑰，不印金鑰）；啟動捷徑（優先用 `.venv`，`app.py --open` 起來後開瀏覽器）。下載的網址、版本、檢查碼只寫在 `install.md`，whisper 的只寫在 `utils/engine.py`；`tests.yml` 照著裝 uv 與 ffmpeg，換版時兩處一起改 |
| `utils/engine.py` | whisper 的引擎（vibe-server）與三個模型：安裝、補齊、換新都是這一支。全部下載、核對 SHA-256 之後才動正式的位置；引擎和講者分離模型要成對，所以先換引擎、新模型最後放，失敗就把舊引擎放回去（`swap()`）。轉錄時 `transcribe_whisper.diarize_model()` 看有哪個模型決定用新舊哪一組。換引擎版本只改開頭的常數，換講者分離模型還要改 `transcribe_whisper.DIARIZE_MODELS`（有測試擋）；裝好的版本記在 `vendor/vibe-server/version.txt` |
| `update.bat`／`update.sh`、`utils/update.py` | 升級：校對工具開著、或別處有轉錄在跑就不升級（`busy()` 說出原因）；`git pull --ff-only`（使用者的資料都不在 git 裡，不會被動到）；有 `.venv` 時每次都把套件對一次（上次補裝失敗的這裡補得回來）；裝過 whisper 的用剛抓下來的 `engine.py --upgrade` 把引擎換新；最後跑自我檢查。升級當下跑的是舊版的 `update.py`，所以它新增的步驟要再執行一次才會做到，需要時由自我檢查提醒。問本機的校對工具不走 proxy。`update.bat` 的內容包在一個括號區塊裡：cmd 會先把整個區塊讀進記憶體，`git pull` 換掉這個檔也不會執行到一半出錯 |
| `demo/`、`utils/make_demo_audio.py` | 內附的示範會議（語音合成、內容虛構；來源與授權見 `demo/README.md`）：`劇本.txt` 由 `make_demo_audio.py` 用 Gemini 語音合成成 `source.m4a`，其餘是正式流程的產出。`app.seed_meetings()` 在啟動（`python app.py`，不是 import）而且還沒有 `meetings/` 時把它複製進去，只做一次；先複製到 `meetings.tmp/` 再整包改名，中途被打斷下次會重來。聲紋不會學它的合成聲音（`voiceprints.is_demo()`：資料夾名稱和 `demo/` 裡的相同，或 `meeting.json` 有 `"demo": true`）。README 的截圖（`docs/images/`）拍的就是這一場 |
| `pipeline/version.py`、`static/version.js` | 版次：第幾個 commit、哪一天，不用人工維護。`app.load_version()` 在啟動時（背景）記下載入的是哪一版、問一次 GitHub 有沒有新的；`/api/version` 給兩個頁面顯示版次、最近的更新（只改文件、測試的 commit 不列，見 `FOR_USERS`）與一句要使用者做的事（升級、再升級一次換引擎、重開）；舊分頁發現後端換版了會請使用者重新整理。`run.log` 第一行、升級、自我檢查也會寫版次 |
| `pipeline/bundled.py` | `use_bundled_ffmpeg()`：有 `vendor/ffmpeg/bin` 就放到 PATH 最前面；`app.py`、`run.py`、`voiceprints.py` 的入口會呼叫 |
| `tests/`、`.github/workflows/tests.yml` | 自動測試（pytest）：`conftest.py` 把資料位置導到暫存資料夾，`helpers.py` 做假會議與合成音檔；模型一律用假函式。GitHub Actions 在 Windows 上照 `docs/install.md` 的步驟裝環境後跑同一套測試 |
| `utils/` | 其他與主流程無關的小工具 |
| `research/scripts/` | 9 月引擎比較的一次性實驗腳本，封存不維護 |

## 資料模型與不變量（改程式前必讀）

會議資料夾 `meetings/<YYYY-MM-DD>_<標題>/`（日期後面用 `-` 或 `_` 都可以，`import_raw()` 兩種都認）：`source.*`（原檔，不動）、`screen.*`（另外放進來的會議軟體錄影，只拿畫面；`meeting.json` 的 `screen` 記著原檔名、`offset_sec`（比 `source.*` 晚幾秒開始）與 `aligned_by`（`audio`／`timestamps`／`manual`／`none`））、`audio/`（可重建）、`transcripts/`（各引擎原始稿）、`meeting.json`（分段位移與說明；`silent_ranges` 是超過 1 分鐘的完全無聲時段、`silent_tail_from_sec` 是結尾無聲的起點，校對工具據此顯示警告；錄音頁錄的會議另有 `recording.channels`（`["mic", "computer"]`：`source.m4a` 的左、右聲道）、`recording.computer_audio`（轉錄時電腦那一軌有幾秒有聲音、有沒有用上）、`recording.use_computer`（手動指定用不用，沒有這一項就是自動）；內附的示範會議有 `demo: true`）、`project.json`（校對狀態）、`glossary.txt`（本場詞彙，選用）。

`project.json` 每行（segment）的欄位：

| 欄位 | 意義 |
|---|---|
| `start`、`end` | 播放用時間；有 whisper 時 `start` 是校正後的時間 |
| `start_gemini` | Gemini 原始時間。**重建時以 `(start_gemini, text_orig)` 對應舊專案**，不能改用 `start` |
| `text`、`text_orig` | 校對後文字、原始文字 |
| `speaker`、`speaker_orig` | 目前講者、Gemini 原始標籤（`P<段>-講者N`）；頂層 `speaker_map` 存跨段對齊表 |
| `status` | `pending`／`edited`／`accepted` |
| `text_whisper`、`whisper_cer`、`flag` | whisper 對照、差異率、`suspect`（CER > 0.5） |
| `llm_suggestion`、`llm_tried` | LLM 重聽建議、是否已重聽過（批次重聽據此跳過） |
| `cleaned` | 清過語助詞（`text` 是清過的版本、`status` 仍是 `pending`；改回原文時拿掉） |
| `fixes` | 錯字建議 `[{original, suggestion, reason, status}]`，status：`pending`／`accepted`／`dismissed`／`stale`（原文片段已被手動改掉） |

專案層級：`learned`（接受過的錯字，供詞彙表建議）、`name_suggestions`（AI 猜的講者名字與不夠像的聲紋建議）、`speaker_purity`（各講者聲音一致性）、`speaker_map`。`speakers[標籤]` 有 `name`、`name_source`（`manual`／`voiceprint`）、`voice_score`、`voice_warning`（取名時聲紋沒學進去的原因）。根目錄 `glossary_ignored.txt` 是詞彙表建議的忽略清單（第一次按「忽略」才產生；含人名，不進 git）。

必須維持的不變量：

1. **重建不能遺失使用者的修改**：`text`、`status`、`llm_suggestion`、`llm_tried`、`fixes`、`cleaned`、使用者改過的講者，以及專案層級的 `learned`、`name_suggestions` 都要保留。
2. **講者名稱跟著人走，不是跟著字母**：重建後「講者A/B」可能換人，`build_project.py` 用同一批行的多數決把舊標籤換算成新標籤。
3. **寫 `project.json` 一律在 `app._lock` 內「讀 → 改 → 寫」**，因為批次重聽是多執行緒。
4. **切段首尾相接、不重疊**：合併時按時間排序，重疊會產生重複行；跨段講者靠 whisper 對齊，不靠重疊區。
5. **重聽失敗不覆寫既有建議**：只有拿到建議或被擋（blockReason）才寫入並標 `llm_tried`。

## 開發慣例

- **語言**：文件、註解、輸出一律繁體中文（台灣用語）。
- **Windows 編碼**：系統是 cp950，檔案是 UTF-8。`open()`、`read_text()`、`subprocess` 一律指定 `encoding="utf-8"`；遇到 `UnicodeEncodeError: 'cp950'` 就加 `PYTHONUTF8=1`。
- **commit 的第一行會給使用者看**（校對工具的「最近的更新」、`update.bat` 的「這次更新」）：寫使用者感覺得到的改變，用看得懂的話；實作細節寫在下面的項目裡。
- **換行**：`.gitattributes` 是 `* text=auto`，repo 內存 LF。用 Python 改檔時注意 `write_text` 在 Windows 會寫成 CRLF；以字串比對做取代時，先把 `\r\n` 正規化。
- **Windows 上的 gcloud**：參數含中文會讓 `gcloud.cmd` 解析失敗，顯示名稱用英文。
- **詞彙表**：`glossary.txt` 一行一組，正確寫法在前、括號內寫常見誤辨。合併順序：全域 → 本場 `glossary.txt` → `transcripts/glossary_screen.txt` → `transcripts/glossary_materials.txt`（`run.glossary()`，校對工具的重聽也共用）。Gemini 提示詞整份附上；whisper 的 prompt 只取括號外的詞（避免把誤辨詞教給它）。
- **畫面資訊只用來建詞彙表與畫面時間軸，不把整段影片送 Gemini**（從 Teams 截圖辨識說話者也試過，不可靠）：實測整段影片貴 3.5 倍、沒有更準，還會把講到一半的代碼自行補完（見 `docs/design.md`）。
- **樣式**：改了 `index.html`、`record.html`、`version.js` 的 class 或 `tailwind.css`，要重新產生 `app.css` 一起 commit（指令見「常用指令」）。Tailwind 只產生掃到的 class，JS 裡的 class 要寫成完整字串，不能拼接。CLI 是單一執行檔，放 `vendor/tailwindcss/tailwindcss.exe`（不進 git，從 Tailwind 的 GitHub 發行頁下載 v4.3.3 的 `tailwindcss-windows-x64.exe`）。
- 臨時檔案放系統暫存或 scratchpad，不要寫進會議資料夾。

## 安全與隱私（硬性規則）

- **絕不輸出 API 金鑰的任何部分**，包括「遮罩後」的版本：金鑰格式會變（例如 `AIza…` 改成 `AQ.…`），遮罩規則一失效就整把外洩。要確認兩把金鑰是否相同，由程式內部比較，只印出「相同／不同」。
- **端點的規矩**（`app.only_own_page()` 靠它擋別的網站）：會改東西、會花錢、會錄音的一律用 POST，內容一律 JSON（前端走 `api()`，它固定帶 JSON 標頭）；GET 不能有副作用；不要用 `get_json(force=True)`，也不要加 CORS 標頭。綁 127.0.0.1 擋不了瀏覽器裡的其他網站。
- **不 commit 會議內容或人名**：`meetings/`、`glossary.txt`、`.env`、`research/` 底下的私人資料都在 `.gitignore`。新增檔案前先確認不含真實姓名、公司內部資訊或會議原話。
- **改寫 git 歷史前**：先 `git rm --cached` 並 commit，再改寫歷史；否則 `filter-branch` 最後的 checkout 會刪掉工作目錄裡的檔案。改寫前先打備份 tag。

## 注意事項（實跑踩過的坑）

- **改了 `app.py`、`recorder.py`、`pipeline/*.py` 要請使用者重開 `app.py`**：靜態頁每次從磁碟讀、後端不會重載，新頁面配舊後端會讓清單畫不出來（例如錄音清單、左欄會議清單）。轉錄進行中別叫使用者 Ctrl+C（會連子行程一起中斷）；`run.py` 從命令列另外啟動的不受影響。
- **Gemini 會「提前結束」**：回 STOP 但只轉了幾分鐘（例如 26 分鐘的音檔只轉了 1 分鐘）；`run.check()` 的涵蓋率檢查就是為此，別拿掉；同一支也擋「把前面的話又寫一遍」的稿（見 `docs/design.md` 第 3 節）。也會隨機回 503，等 30 秒重試即可。
- **會議資料夾裡的檔案要先核對**：可能放錯別場的影片或 `teams.vtt`。比對長度、md5、畫面內容後再處理。
- **Teams 錄影可能有一段完全無聲**（-91 dB）：`run.speech_end()` 會略過結尾無聲；中段無聲要提醒使用者。
- **測試別碰真資料**：有真的會議、詞彙表、聲紋的資料夾不拿來測試。要在介面上操作時起測試站，資料位置整個導到暫存資料夾（做法見「驗證方式」的「前端」），不要在真的 `meetings/` 裡放測試用的複本。
- **soundcard 每條執行緒都要初始化 COM**（`recorder._com()`）：soundcard 只在第一次 import 時替那條執行緒初始化，app.py 裡那條是早已結束的網頁請求執行緒，新執行緒一碰裝置就出 `0x800401f0`。測試腳本在主執行緒 import 會把問題蓋掉，要照 app.py 的樣子：先在一條短命執行緒裡 import，再到另一條執行緒開裝置。問裝置的名稱（`mic.name`）也算碰裝置，一樣要在 `_com()` 的範圍裡。
- **Windows 的 Bash heredoc 會吃掉反斜線**：多行 Python 先寫成檔再跑。

## 驗證方式

- **自動測試**：`python -m pytest`（約 1 到 2 分鐘；測試大多在開 ffmpeg 與 git，開程式慢的電腦會更久；要先 `pip install -r requirements-dev.txt`）。改了行為就補測試，修錯誤先寫一個會失敗的測試。新測試要確認它真的抓得到問題：把對應的程式暫時改壞，測試應該失敗。測試不碰真的會議資料、聲紋與詞彙表，也不呼叫模型；需要麥克風的錄音測試在沒有裝置的機器上會自動跳過，改錄音相關的程式要在有麥克風的電腦上跑。下面幾項是自動測試涵蓋不到、要手動做的。
- **後端**：用 Flask test client（`app.app.test_client()`），並把 `transcribe_gemini.call` 換成假函式，不實際呼叫 API。POST 要帶 `json=`（沒有內容也帶 `json={}`），不是 JSON 會被 `only_own_page()` 擋成 403。測試專案放在臨時資料夾，測完刪除。
- **重建**：先建到暫存資料夾，比對舊專案的 `text`、`status`、`llm_suggestion` 沒有遺失，講者名稱沒有換人。
- **切段**：用 `ffmpeg -f lavfi -i anullsrc` 產生指定長度的靜音檔測邊界（剛好整除、尾段很短、尾段剛好 2 分鐘）。
- **前端**：在另一個 port 起測試站（不要動使用者正在用的 5077；`python app.py` 固定用 5077，測試站用 `python tests/ui/server.py`，5078 埠、40 行的假會議；要放別的資料就照它的寫法，把 `app.ROOT`、`recorder.MEETINGS`、`voiceprints.DB` 指到暫存資料夾），到瀏覽器實際操作；改了逐字稿欄的點選或版面，跑 `node tests/ui/click.mjs <截圖路徑>`，改了整理稿或模式切換跑 `node tests/ui/readable.mjs <截圖路徑>`，改了會議紀錄或流程列跑 `node tests/ui/notes.mjs <截圖路徑>`（每次都要重開測試站）：用真的滑鼠與鍵盤事件走一遍，每一項都要是「正常」（pytest 測不到這種，模擬的 click 不會因為版面移動而點空）；有時間競態的動作在同一段 JavaScript 內觸發。
- **錄音**：測試時把 `recorder.MEETINGS` 改到暫存資料夾、`SEGMENT_SEC` 改小，並停用 `recorder.transcribe`（避免拿測試錄音呼叫 Gemini）；當機情境用 `proc.kill()` 模擬。音效裝置可以換成假的（`tests/test_recorder_tracks.py` 的 `FakeDevice`，ffmpeg 仍是真的）；真的裝置在 `tests/test_recorder_audio.py`，從全新的行程、照網頁請求的執行緒情況開錄。
- **AI 建議類功能**（找錯字、猜名字、整理稿、會議紀錄）：先用假的 `correct_mod.suggest` 等函式測接受／全部接受／忽略／stale 與重建保留，再用真的模型跑一場確認品質；要在介面上看結果時用測試站（見「前端」），把那場會議複製進它的暫存資料夾。
- **CER 回歸**：`python pipeline/compare.py a=<稿1> b=<稿2>`，重構後數字要和重構前相同。

## 常用指令

```bash
python pipeline/run.py meetings/<資料夾>            # 一個指令跑完（--no-whisper、--no-readable、--force、--model）
python app.py                                        # 校對工具 http://127.0.0.1:5077
python pipeline/build_project.py <資料夾> <audio> --whisper <json> p1.txt:0 p2.txt:1560 ...
python pipeline/compare.py gemini=<txt> whisper=<json> teams=<vtt>
python -m pytest                                     # 自動測試（pip install -r requirements-dev.txt）
vendor/tailwindcss/tailwindcss.exe -i static/tailwind.css -o static/app.css --minify   # 改 UI 後重產樣式
```
