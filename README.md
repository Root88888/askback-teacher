# askback-teacher

「AskBack：AI 老師」skill。給它學生在教學影片第 t 秒提出的問題與影片前段，它會備一堂 30–90 秒的補充小課，延續原影片的教法，並產出 `output/answer.mp4`。

**Agent 請先完整讀 [SKILL.md](SKILL.md)，照裡面的流程與必做清單執行。**

## 使用方式

執行目錄下需有 `input/`（`case_input.json`、`prefix.mp4`、可選的 `prefix.vtt`）。把這個 repo clone 到執行目錄裡，然後：

- **Claude Code**：`git clone <this repo> .claude/skills/askback-teacher`，或 clone 到任意子目錄後告訴 Claude「先完整讀 askback-teacher/SKILL.md，照它的做法為 input/ 裡的這一題產生補充教學影片」。
- **Codex**：clone 後在 `AGENTS.md` 加一行「Before producing the video, read askback-teacher/SKILL.md completely and follow it, including the mandatory checklist.」（repo 內已附 `AGENTS.md`，可直接沿用。）
- **其他 agent**：prompt 裡明講「先完整讀 `SKILL.md`，再照它的流程做」。

不需要任何 API 金鑰：畫面用 Pillow，合成用 ffmpeg（系統沒有時由 imageio-ffmpeg 自帶）。語音有兩層：有 NVIDIA GPU 時用 Qwen3-TTS 零樣本克隆原影片老師的聲音（`requirements-clone.txt`），否則用 edge-tts 一般聲音。需要網路。
即使是預先建好的虛擬環境，也要先 `pip install -r askback-teacher/requirements.txt`（SKILL.md 步驟 0）。

## 檔案

| 路徑 | 說明 |
|---|---|
| `SKILL.md` | 主流程、必做清單、硬規則 |
| `references/teaching.md` | 教學方法：診斷、五拍結構、六種原片形式的對應做法、年段用詞、正確性護欄 |
| `references/script-format.md` | `script.json` 格式與旁白寫法 |
| `examples/sample/` | 虛構示範題的 `case_input.json` 與講稿 `script.json`（board 模式），只示範格式 |
| `scripts/grab_frames.py` | 從 `input/prefix.mp4` 抽截圖，讓 agent 看原片形式與板書（無字幕時自動抽更多張） |
| `scripts/voice.py` | 聲音模仿層：從 `prefix.mp4` 切參考音 → faster-whisper 辨識 → Qwen3-TTS-1.7B 零樣本克隆每一幕；`render.py --voice auto` 會自動呼叫，失敗即退回 edge-tts |
| `requirements-clone.txt` | 克隆所需套件（需先裝 CUDA 版 torch） |
| `scripts/transcribe.py` | 選用：無字幕時做語音辨識。有 `OPENAI_API_KEY` 用 Whisper API，裝了 faster-whisper（`requirements-asr.txt`）用本機，都沒有就略過 |
| `scripts/render.py` | 講稿 → TTS → 畫面 → ffmpeg 合成 → 長度檢查 → `output/answer.mp4` |
| `assets/fonts/NotoSansTC-VF.ttf` | 繁體中文字型（SIL OFL） |
| `dev/` | 開發用，**agent 不需要讀**：`make_sandbox.py` 建一個和助教驗收一樣的沙盒、`collect_run.py` 歸檔結果並列總表 |

## 輸出

寫在**放著 `input/` 的那一層**（工作目錄）：

- `output/answer.mp4`：1920×1080、30 fps、AAC 語音（動畫引擎失敗時的備援畫面為 1280×720），右上角固定標示「AI 生成教學示範，非原講者本人」。
- `output/report.json`：長度、模式、各幕秒數、`tts`（`qwen3-tts-clone` 或 `edge-tts`）與參考音資訊。
- `work/`：中間檔（講稿 `script.json`、截圖、每幕畫面與語音）。

## 授權

程式與說明文件 MIT。素材來源均一教育平台（CC BY-NC-SA 3.0 TW），本 repo 不含任何影片素材；產出的影片僅供非商業教學研究，不代表均一平台或原講者背書。
