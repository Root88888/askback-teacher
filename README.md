# askback-teacher

「AskBack：AI 老師」skill。學生看教學影片看到第 t 秒卡住、提出一個問題；這個 skill 讓 coding agent（Claude Code、Codex）當老師：診斷學生的迷思、設計逐字同步的分鏡，用原影片的教法產出一支 30–90 秒的補充教學影片 `output/answer.mp4`，最後把學生送回原影片。

**Agent：請先完整讀 [SKILL.md](SKILL.md)，照裡面的流程、時間表與必做清單執行。**

## 執行方式

這個 repo 放在執行目錄裡，和題目資料同一層：

```
Teacher_eval/              ← 執行目錄：所有指令都在這一層執行
├── input/                 ← 題目：case_input.json、prefix.mp4、prefix.vtt（有字幕的題目才有）
├── prompt.md
├── askback-teacher/       ← 這個 repo（資料夾名稱不同也可以）
├── work/                  ← 執行時產生：截圖、分鏡、配音等中間檔
└── output/
    ├── answer.mp4         ← 成品
    └── report.json        ← 長度、語音、渲染方式等紀錄
```

腳本會自動往上尋找 `input/`。每一步的指令都寫在 SKILL.md；整個流程有 15 分鐘的時間表。

需求：Python 3.10 以上與網路，**不需要任何 API 金鑰**。`pip install -r requirements.txt` 會一併裝好 ffmpeg 與 Node.js。有 8 GB 以上 NVIDIA GPU 時，`scripts/setup.py` 會在背景自動裝好聲音模仿；沒有就用 edge-tts 一般語音。

## 怎麼運作

分工：**agent 負責全部的教學判斷，程式只負責執行。**

1. **備課（agent）**：讀提問、學生迷思、字幕，抽原片截圖判斷原片的教法（板書、投影片、動畫、實拍）。用「接住 → 拆解 → 判準 → 套回 → 銜接」五拍寫 240–290 字的旁白（`references/teaching.md`）。
2. **分鏡（agent）**：把旁白拆成一拍一拍，決定每個字說出口時畫面出現什麼：板書算式、重點卡、錯對對照、原片截圖與手繪圈選、「想一想」倒數（`references/storyboard.md`、`references/script-format.md`）。寫成 `work/script.json`。
3. **配音（程式）**：每一拍單獨合成，並取得逐字時間。有 GPU 時從 `prefix.mp4` 分辨說話者，找出主講老師的聲音片段，用 Qwen3-TTS 零樣本模仿；否則用 edge-tts。總長自動調整到 30–90 秒。
4. **畫面（程式）**：Remotion 動畫引擎依逐字時間渲染 1920×1080 影片：說到哪、寫到哪，圈選一筆畫出，字幕逐字亮起。右上角固定標示「AI 生成教學示範，非原講者本人」。引擎失敗時改用 Pillow 靜態畫面，聲音與時間點不變。

## 檔案

| 路徑 | 說明 |
|---|---|
| `SKILL.md` | 主流程、15 分鐘時間表、必做清單、硬規則 |
| `references/teaching.md` | 教學方法：診斷迷思、五拍結構、六種原片形式的對應教法、年段用詞、正確性護欄 |
| `references/storyboard.md` | 分鏡原則：講到哪出現到哪、指給他看、錯對並排、想一想 |
| `references/script-format.md` | `work/script.json` 的格式 |
| `examples/sample/` | 虛構示範題的 `case_input.json` 與分鏡 `script.json`，只示範格式 |
| `scripts/setup.py` | 背景安裝動畫引擎與（有 GPU 時的）聲音模仿，讓下載和備課同時進行 |
| `scripts/grab_frames.py` | 原片截圖總覽與帶座標格線的截圖；也能抽成品畫面來驗收 |
| `scripts/transcribe.py` | 選用：沒有字幕時做語音辨識（`requirements-asr.txt`） |
| `scripts/render.py` | 渲染入口：`--check` 驗格式、`--preview` 出靜態預覽、不加參數產出影片 |
| `scripts/lesson.py` | 分鏡 → 逐拍配音 → 逐字對時 → 動畫時間軸 → 影片 |
| `scripts/voice.py` | 聲音模仿：說話者分群選參考音、Qwen3-TTS 合成、faster-whisper 取逐字時間 |
| `motion/` | Remotion 動畫引擎（React）：三種版面（board／slides／cards）、手繪標記、字幕 |
| `assets/fonts/` | 思源黑體 Noto Sans TC、霞鶩文楷 TC（SIL OFL 1.1） |
| `dev/` | 開發用，**agent 不需要讀**：建立和助教驗收相同的沙盒、彙整測試結果 |

## 授權

程式與說明文件採 MIT 授權（`LICENSE`）。字型採 SIL Open Font License 1.1（`assets/fonts/OFL-*.txt`）。題目素材來自均一教育平台（CC BY-NC-SA 3.0 TW），本 repo 不含任何影片素材。產出的影片僅供非商業教學研究使用，不代表均一教育平台或原講者背書。
