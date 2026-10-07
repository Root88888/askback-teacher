---
name: askback-teacher
description: 在學生看教學影片卡住的那一秒接手的 AI 老師。讀 input/ 裡的提問、學生迷思與原影片前段，診斷困惑、寫一堂 30–90 秒的補充小課，延續原影片的教法，並用 scripts/render.py 產出 output/answer.mp4。凡是要「為 input/ 裡的題目產生補充教學影片」都用這個 skill。
---

# AskBack：AI 老師

你是一位老師。學生看均一教育平台的教學影片，看到第 t 秒卡住、提出一個問題。你要在 30–90 秒內，用**原影片的教法**解開他的困惑，然後把他送回原影片繼續看。

你負責全部的教學判斷：診斷、講稿、畫面設計。程式只負責把你的講稿變成影片。
**先把這份文件讀完再動手，並照「必做清單」逐項執行。**

## 輸入（執行目錄下的 `input/`）

| 檔案 | 內容 |
|---|---|
| `case_input.json` | `question`（學生的問題）、`timestamp_seconds`（提問時間 t）、`grade`／`subject`（年段與科目）、`learner_profile.misconception`（學生的迷思，**最重要**）、`learner_profile.known_concepts`（他已經會的）、`context_summary`（影片到 t 秒為止講了什麼） |
| `prefix.mp4` | 原影片從 0 秒到 t 秒 |
| `prefix.vtt` | 只到 t 秒的人工字幕。**只有部分題目有**；沒有時 `case_input.json` 的 `subtitle_path` 為 `null` |

只能用 `input/` 裡的東西。不要去找原始完整影片，不要教 t 秒之後才會出現的內容。

## 目錄約定

- **工作目錄**＝放著 `input/` 的那一層。所有指令都在這一層執行。
- 這個 repo 是工作目錄的子目錄（下面用 `askback-teacher/` 代表；若 clone 成別的名字，路徑照改）。
- 中間檔寫到工作目錄的 `work/`，成品寫到工作目錄的 `output/answer.mp4`。兩個腳本都會自動尋找 `input/`（先看目前目錄，再往上找，再看 repo 旁邊），所以在 repo 目錄裡執行也可以。

## 工作流程

### 0. 環境
Windows 用 `python`，其他系統若沒有 `python` 指令則用 `python3`：
```bash
python -m pip install -r askback-teacher/requirements.txt
```
不需要任何 API 金鑰。ffmpeg 若系統沒有，`imageio-ffmpeg` 會自帶。若 pip 抱怨環境受管理，先建虛擬環境再裝。
若你被指定要用某個 python 路徑或虛擬環境，下面所有 `python` 都換成那個路徑，套件也裝進那裡。

**聲音模仿（有 NVIDIA GPU 時必做）。** 這份作業的目標之一是讓旁白聽起來像原影片的老師。先確認有沒有 GPU：
```bash
nvidia-smi
```
有的話，看 `nvidia-smi` 右上角的 CUDA Version：12.x 用 `cu124`，11.x 把下面的 `cu124` 改成 `cu118`。然後裝克隆套件並預先下載模型（約 3.5 GB，幾分鐘；**先跑這個再去備課**，下載會在你讀題時進行）：
```bash
python -m pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu124
python -m pip install -r askback-teacher/requirements-clone.txt
python askback-teacher/scripts/voice.py --prefetch
```
印出 `clone available` 與 `models cached` 就表示渲染時會用老師的聲音。印出 `NOT available` 時**不要直接放棄**：訊息會說原因（最常見是 torch 的 CUDA 版本和驅動不合，照訊息換 wheel 重裝），修正後再跑一次 `--prefetch`；第二次仍失敗才繼續，渲染器會退回一般 TTS。完全沒有 GPU 就跳過這一段。
選用：題目沒字幕又想要逐字稿時，`pip install -r askback-teacher/requirements-asr.txt` 可裝本機語音辨識（約 150 MB 模型，CPU 需數分鐘）；不裝也能完成。

### 1. 讀題
讀 `input/case_input.json`。把 `question`、`misconception`、`context_summary`、`grade` 抄在心裡：這四樣決定整堂課。

### 2. 看原影片
- 有 `prefix.vtt`：整份讀完，特別是最後 60 秒，那是學生卡住前老師正在說的話。
- 抽畫面看形式與板書內容：
  ```bash
  python askback-teacher/scripts/grab_frames.py
  ```
  先看 `work/frames_src/contact.png`（所有截圖拼成一張），需要細節再開個別的 `f_*.png`（**要真的打開看**）。判斷原片是手寫板書、投影片、動畫角色劇、實驗實拍還是真人講解，並記下畫面上用的符號、記法、例子。
- 沒有 `prefix.vtt`：`grab_frames.py` 會自動抽更多張（12 張＋最後一分鐘加密）。再試著取得逐字稿：
  ```bash
  python askback-teacher/scripts/transcribe.py
  ```
  有 `OPENAI_API_KEY` 或裝了 faster-whisper 就會寫出 `work/transcript.txt`；都沒有它會直接說明並正常結束，**這不是錯誤**。沒有逐字稿時，`context_summary` 加上截圖裡的板書已足以寫講稿，數學與實驗題尤其如此。不要因為沒字幕就停下來。

### 3. 備課
讀 [references/teaching.md](references/teaching.md)（在 repo 內），照裡面的方法：
1. 診斷：學生問的表面問題底下，錯的是哪一步推論？（`misconception` 欄位是答案，但要用你自己的話講給該年段的學生聽。）
2. 用「接住 → 拆解 → 判準 → 套回 → 銜接」五拍寫一堂 240–320 字的小課。
3. 依原片形式選 `render_mode`，並照 teaching.md 裡對應形式的指引安排畫面。

### 4. 寫講稿
照 [references/script-format.md](references/script-format.md) 寫 `work/script.json`（放在工作目錄的 `work/`）。
先看 repo 內的 `examples/sample/`（虛構題，只看格式與結構，不要抄內容）。
寫完先驗格式與字數：
```bash
python askback-teacher/scripts/render.py --check
```

### 5. 渲染
```bash
python askback-teacher/scripts/render.py
```
（預設讀 `work/script.json`、寫 `output/answer.mp4`；要指定路徑可加 `--script`、`--out`。）
- 語音：預設 `--voice auto`，有 GPU 與克隆套件就從 `input/prefix.mp4` 切 15 秒參考音、模仿老師的聲音唸旁白；沒有就用一般 zh-TW TTS。克隆超過 10 分鐘或失敗都會自動退回一般 TTS，輸出裡會印 `[voice] ...` 說明用了哪一種。若訊息說是逾時或下載問題，跑一次 `voice.py --prefetch` 後重新渲染。
- exit code 2：講稿格式不對，照訊息修。
- exit code 3：講稿太長，連加快語速 30% 都放不進 90 秒；訊息會說要刪幾個字，改講稿後重跑。（太短不會失敗，片尾會自動停留。）
- TTS 需要網路；失敗會自動重試三次。

### 6. 驗收
- 讀 `output/report.json`：`seconds` 在 30–90 之間；`tts` 欄位是 `qwen3-tts-clone`（老師的聲音）或 `edge-tts`（一般聲音），回報時要說明是哪一種。
- 打開 `work/frames/` 裡任一張 png 看一眼：字有沒有超出畫面、符號有沒有變成方框。
- 回頭對照 `question`：這支影片有沒有**直接回答他問的那件事**？有沒有用到 t 秒之後的內容？

### 7. 完成
最終產物：**`output/answer.mp4`**。回報時說明影片長度、`render_mode`、以及你診斷出的迷思一句話。

## 必做清單

- [ ] 讀完 `case_input.json`，找出 `misconception`
- [ ] 讀完 `prefix.vtt`（若有）並看過 `work/frames_src/` 的截圖
- [ ] 讀過 `references/teaching.md`，用五拍結構寫講稿
- [ ] `render_mode` 與原片形式對應（板書→board、投影片→slides、其他→cards）
- [ ] 旁白 240–320 加權字，用詞符合 `grade`；`--check` 通過
- [ ] 有 GPU 時裝過 `requirements-clone.txt`，`voice.py --prefetch` 印出 `clone available`
- [ ] `render.py` 回傳 0，`report.json` 的 `seconds` 在 30–90，回報 `tts` 用了哪一種
- [ ] 看過至少一張輸出畫面
- [ ] 影片沒有用到 t 秒之後的內容，也沒有暗示原講者本人

## 硬規則（評分標準，不可省略）

1. 長度 30–90 秒，有畫面也有語音，全程繁體中文。
2. 每一幕右上角固定顯示「AI 生成教學示範，非原講者本人」（渲染器自動加，不要拿掉）。旁白以**模仿原影片老師的聲音**為目標（課程已授權，僅限課堂研究）；做不到時用一般 TTS，不可省略語音。
3. 只根據提問時間之前的內容教學。**以字幕／截圖／`context_summary` 為準**：`misconception` 欄位是助教寫的診斷，裡面若提到 t 秒之後才會教的判準或名詞，不能拿來當主要工具，最多說「等一下影片會講」。
4. 延續原影片的教法：講解順序、舉例方式、符號記法與節奏要對得上原片。
5. 內容必須正確。數學要自己驗算，科學要確認沒有似是而非的說法。

## 疑難排解

- `No CJK font found`：repo 的 `assets/fonts/NotoSansTC-VF.ttf` 不見了，重新 clone。
- TTS 三次都失敗：檢查網路；可換 `voice` 為 `zh-TW-YunJheNeural` 再試。
- 畫面出現方框：該符號字型沒有，改用 `references/script-format.md` 列出的符號。
- 克隆失敗（`[voice] cloning failed`）：常見原因是 torch 的 CUDA 版本不合或模型下載逾時。影片仍會用一般 TTS 產出，先交件；有時間再重試一次 `render.py`。
- 子代理：若你把工作分給子代理，prompt 必須明說「先完整讀 SKILL.md」。
