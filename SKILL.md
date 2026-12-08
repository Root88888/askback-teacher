---
name: askback-teacher
description: 在學生看教學影片卡住的那一秒接手的 AI 老師。讀 input/ 裡的提問、學生迷思與原影片前段，診斷困惑、設計一段逐字同步的分鏡（原片截圖、手繪圈選、錯對對照、想一想倒數），用原講者的聲音與原片的教法產出 30–90 秒補充教學影片 output/answer.mp4。凡是要「為 input/ 裡的題目產生補充教學影片」都用這個 skill。
---

# AskBack：AI 老師

你是一位老師。學生看均一教育平台的教學影片，看到第 t 秒卡住、提出一個問題。你要在 30–90 秒內，用**原影片的教法**解開他的困惑，然後把他送回原影片繼續看。

你負責全部的教學判斷：診斷、旁白、**分鏡**（每個字說出口時畫面要出現什麼、圈哪裡）。程式只負責把你的分鏡變成影片：配音、逐字對時、動畫、合成。
**先把這份文件讀完再動手，並照「必做清單」逐項執行。**

## 輸入（執行目錄下的 `input/`）

| 檔案 | 內容 |
|---|---|
| `case_input.json` | `question`（學生的問題）、`timestamp_seconds`（提問時間 t）、`grade`／`subject`、`learner_profile.misconception`（學生的迷思，**最重要**）、`learner_profile.known_concepts`、`context_summary`（影片到 t 秒為止講了什麼） |
| `prefix.mp4` | 原影片從 0 秒到 t 秒 |
| `prefix.vtt` | 只到 t 秒的人工字幕。**只有部分題目有**；沒有時 `subtitle_path` 為 `null` |

只能用 `input/` 裡的東西。不要去找原始完整影片，不要教 t 秒之後才會出現的內容。

## 目錄約定

- **工作目錄**＝放著 `input/` 的那一層，所有指令都在這一層執行。這個 repo 是它的子目錄（下面寫作 `askback-teacher/`；資料夾名稱不同時照實際名稱替換）。
- 中間檔寫到 `work/`，成品寫到 `output/answer.mp4`。腳本會自動往上尋找 `input/`。

## 時間上限：每支影片 15 分鐘

從開始到 `output/answer.mp4` 產出只有 15 分鐘，超時等於沒有影片。照這個節奏走：

| 時間 | 做什麼 |
|---|---|
| 0–1 分 | 第 0 步：裝套件、啟動背景安裝 |
| 1–5 分 | 第 1–2 步：讀題、讀字幕、看截圖 |
| 5–9 分 | 第 3–4 步：寫旁白與分鏡、`--check` |
| 9–10 分 | 第 5 步：`--preview` 一次（最多兩次） |
| 10–13 分 | 第 5 步：`render.py` 正式渲染 |
| 13–14 分 | 第 6–7 步：驗收、回報 |

- `python askback-teacher/scripts/setup.py --status` 第一行會顯示已經過了幾秒。**到第 11 分鐘還沒開始正式渲染，就不要再預覽，直接渲染。** 有影片永遠比沒有好。
- `render.py` 要跑 1–4 分鐘（含配音）。執行時把指令逾時設為至少 600 秒，不要中途打斷它。
- 用老師聲音時，預覽之後再改旁白（`say`／`tts`）就要重新配音，約多 1 分鐘；只改畫面（`show`、座標）不用重新配音。
- 渲染器自己也會顧時間：快到上限時不再等聲音模仿、動畫引擎太慢就改用靜態畫面，一定會產出影片。

## 工作流程

### 0. 環境（第一件事，約 1 分鐘）
Windows 用 `python`，其他系統若沒有 `python` 指令則用 `python3`。若你被指定某個 python 路徑或虛擬環境，下面的 `python` 一律換成它。
```bash
python -m pip install -r askback-teacher/requirements.txt
python askback-teacher/scripts/setup.py
```
pip 若回報 `externally-managed-environment`，先建虛擬環境 `python3 -m venv .venv-askback`，之後所有指令的 `python` 都換成 `.venv-askback/bin/python`（Windows 為 `.venv-askback\Scripts\python`）。

第二行一秒內就會返回，安裝工作在背景繼續：動畫引擎（Node.js 套件與無頭瀏覽器），以及在有 8 GB 以上 NVIDIA GPU 時的**聲音模仿**（自動挑對應驅動的 CUDA 版 torch、Qwen3-TTS 與語音辨識模型）。**不要等它，直接做第 1 步。** 渲染時 `render.py` 會使用已經就緒的部分；還沒好的就等一下，時間不夠時自動退回一般語音或靜態畫面。不需要任何 API 金鑰，也不必自己裝 torch。

### 1. 讀題
讀 `input/case_input.json`。`question`、`misconception`、`context_summary`、`grade` 決定整堂課。

### 2. 看原影片
- 有 `prefix.vtt`：整份讀完，特別是最後 60 秒。
- 抽畫面（**要真的打開看**）：
  ```bash
  python askback-teacher/scripts/grab_frames.py
  ```
  先看 `work/frames_src/contact.png`，判斷原片形式（板書、投影片、動畫、實驗實拍、螢幕錄影），記下記法與例子，並找出**學生卡住時畫面上的關鍵東西**。
- 對你要放進影片的那一秒，抽帶座標格線的版本來讀圈選位置：
  ```bash
  python askback-teacher/scripts/grab_frames.py --at 88
  ```
  看 `work/frames_src/grid/at_*.png`，格線每格 0.1。
- 沒有字幕時：有大 GPU 的機器，背景安裝會自動把原片語音轉成 `work/transcript.txt`（大約第 3–5 分鐘出現，`setup.py --status` 的 clone 那行會註明）。寫旁白前看一下，有就讀最後一段，記下老師的講法與用詞（辨識會有錯字，只參考說法）。沒有 GPU 就**不要**自己跑 `transcribe.py`：在 CPU 上很慢，會拖累渲染；用 `context_summary` 加截圖照樣能寫。

### 3. 備課
讀 [references/teaching.md](references/teaching.md)：診斷迷思，用「接住 → 拆解 → 判準 → 套回 → 銜接」五拍寫 240–290 字的旁白（片頭片尾另佔約 6 秒），依原片形式選 `style`。

### 4. 分鏡
讀 [references/storyboard.md](references/storyboard.md) 與 [references/script-format.md](references/script-format.md)，把旁白拆成「拍」，替每一拍配上畫面：哪個字說出口時出現什麼（`at`）、圈哪裡（`mark`）、哪個詞要亮（`emphasize`）、放哪一格原片（`frame`）。寫到 `work/script.json`，格式可參考 repo 內的 `examples/sample/script.json`（虛構題，不要抄內容）。寫完先驗格式：
```bash
python askback-teacher/scripts/render.py --check
```
有 `warning` 也要看：`at` 或 `emphasize` 找不到字就不會同步。

### 5. 預覽，再渲染
先只渲染靜態畫面檢查（幾十秒，不用等整支影片）。不給秒數時，每一幕會自動截一張「該幕所有元素都已出現」的畫面，並印出各幕的時間範圍；想看特定時刻再加秒數，例如 `--preview 6 12.5`：
```bash
python askback-teacher/scripts/render.py --preview
```
打開 `work/preview/*.png`：圈有沒有圈對、字有沒有超出、畫面有沒有空太久。改好分鏡再預覽，滿意了才正式渲染：
```bash
python askback-teacher/scripts/render.py
```
- 語音：背景安裝回報聲音模仿就緒時，自動從 `prefix.mp4` 找出**主講老師**的聲音（分辨說話者，排除小助手與片頭），模仿他唸旁白；否則用一般 zh-TW 語音。
- 畫面：用動畫引擎逐字同步渲染 1920×1080；引擎失敗或太慢會自動改用靜態備援畫面，聲音與時間點不變。
- exit code 2：分鏡格式不對，照訊息修。exit code 3：旁白太長，照訊息刪字後重跑。

### 6. 驗收
- 讀 `output/report.json`：`seconds` 在 30–90；`tts` 是 `qwen3-tts-clone`（老師的聲音）或 `edge-tts`；`renderer` 是 `remotion`（動畫）或 `pillow`（備援）。
- 抽三格成品來看（**要真的打開看**）：字有沒有超出、圈有沒有圈對地方：
  ```bash
  python askback-teacher/scripts/grab_frames.py --video output/answer.mp4 --out work/check --at 8 30 55
  ```
  圈錯就回第 4 步改座標再渲染一次。
- 對照 `question`：影片有沒有**直接回答他問的那件事**？有沒有用到 t 秒之後的內容？

### 7. 完成
最終產物：**`output/answer.mp4`**。回報影片長度、`style`、`tts`、`renderer`，以及你診斷出的迷思一句話。

## 必做清單

- [ ] 第 0 步就執行了 `setup.py`（背景安裝），並照時間表在第 11 分鐘前開始正式渲染
- [ ] 讀完 `case_input.json`，找出 `misconception`
- [ ] 讀完 `prefix.vtt`（若有），看過 `contact.png` 與至少一張 `grid/` 格線截圖
- [ ] 讀過 `teaching.md`、`storyboard.md`，旁白 240–290 加權字、五拍結構、用詞符合 `grade`
- [ ] 至少一幕放原片截圖並圈出學生卡住時看的東西；每個畫面元素用 `at` 綁在旁白上
- [ ] `--check` 通過且沒有 `at`／`emphasize` 找不到的警告
- [ ] 用 `--preview` 檢查過畫面；`render.py` 回傳 0，看過三格成品，回報 `tts` 與 `renderer`
- [ ] 沒有用到 t 秒之後的內容，也沒有暗示原講者本人

## 硬規則（評分標準，不可省略）

1. 長度 30–90 秒，有畫面也有語音，全程繁體中文。
2. 每一幕右上角固定顯示「AI 生成教學示範，非原講者本人」（渲染器自動加，不要拿掉）。旁白以**模仿原影片老師的聲音**為目標（課程已授權，僅限課堂研究）；做不到時用一般語音，不可省略語音。
3. 只根據提問時間之前的內容教學。**以字幕／截圖／`context_summary` 為準**：`misconception` 若提到 t 秒之後才教的判準，不能當主要工具，最多說「等一下影片會講」。
4. 延續原影片的教法：講解順序、舉例方式、符號記法與節奏要對得上原片。
5. 內容必須正確。數學要自己驗算，科學要確認沒有似是而非的說法。

## 疑難排解

- 背景安裝的狀況：`python askback-teacher/scripts/setup.py --status`，詳細紀錄在 `work/setup/setup.log`。
- `[motion] ... failed`：動畫引擎裝不起來或渲染失敗，影片仍會用備援畫面產出，**不必修**。例外：`setup.py --status` 的 motion 顯示缺 Linux 函式庫，而你有 root（或免密碼 sudo）且還沒到第 6 分鐘，就執行括號裡的 `apt-get install` 指令（約 1 分鐘），渲染時會自動再試動畫引擎。
- `[voice] not cloning (...)`：括號裡是原因（沒有大 GPU、還在下載、安裝失敗）。影片會用一般語音產出，**不必修**，也不要自己重裝 torch，時間會不夠。
- edge-tts 回 403：`python -m pip install -U edge-tts` 後重跑；環境變數有 `OPENAI_API_KEY` 時渲染器會自動改用 OpenAI TTS。
- 畫面出現方框：該符號字型沒有，改用 `script-format.md` 列出的符號，或改用 `math`。
- 子代理：若把工作分給子代理，prompt 必須明說「先完整讀 SKILL.md」。
