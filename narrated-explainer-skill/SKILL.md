---
name: narrated-explainer-skill
description: 做「有人聲旁白的解說動畫」（narrated explainer animation）：用真實案例、照時間點講，左邊架構圖、右邊說明卡，包成一個 HTML 檔（雙擊就能看），再放上教程網站。流程：查事實 → 劇本 → 出圖和無聲預覽 → 使用者說「錄」→ 本機 AI 人聲 → 自動檢查 → 上線。當使用者說「做一課 AI 教程」「下一課」「做解說動畫」「用動畫解釋給同事看」「加旁白」「這個字念不清楚」「改那一幕」「加進教程網站」時載入。要做 3D 場景、4K 影片、上 YouTube，不適用。
---

# 有人聲的解說動畫

成品是一個 HTML 檔：有聲音、有時間點可以點、不用網路。

**先看 `~/.config/narrated-explainer/local.md`**（有的話）：這台電腦的作品位置、網站、以前做過的課都寫在那裡。沒有就照下面的預設。

## 開始

```bash
D=~/Movies/片名; mkdir -p $D/原始碼 && cp -R ~/.claude/skills/narrated-explainer-skill/template/. $D/原始碼/
cd $D/原始碼 && bash tools/setup.sh          # 第一次才會下載（約 4 GB）；改 config.json 的 name
```

以下指令都在 `原始碼/` 裡跑。

## 六步

| # | 做什麼 | 指令 | 過關才往下 | 細節 |
|---|---|---|---|---|
| 1 | 查事實，寫劇本 | 改 `script.js` | 每個時間、數字都在原始紀錄找得到 | `patterns/01-script.md` |
| 2 | 畫圖和卡片 | 改 `diagram.js`、`panels.js` | 自己看過每一張圖 | `patterns/02-picture.md` |
| 3 | 給使用者看 | `bash tools/make.sh preview` | **使用者說「錄」** | 下面第 1 條 |
| 4 | 錄音＋檢查 | `bash tools/make.sh record` | 印出「檢查都過了」 | `patterns/03-voice.md`、`patterns/04-check.md` |
| 5 | 上線 | `bash tools/publish.sh lesson-02 "第二課" --approved` | 上傳腳本說成功 | `patterns/05-publish.md` |
| 6 | 之後修改 | 見下表 | 同第 4、5 步 | |

## 修改時，走最短的路

| 使用者說 | 做法 |
|---|---|
| 畫面的字、卡片要改 | 改 `panels.js` → `make.sh check` → 看圖 |
| 某一句旁白要改 | 改 `script.js` → 給他看新句子 → 他同意 → `make.sh record`（只重錄改過的句子） |
| 某個字聽起來怪 | **字不要改**。`takes.py "那句的一段" --as 步驟=步奏` → `open shots/試聽.html` → 他選 → `takes.py "…" --use 號碼` → `make.sh check` |
| 只改一句的後半 | `splice.py 舊錄音 "前半，" "新的後半。"`，前半保留他選過的聲音 |
| 這段是什麼意思？ | 先回去查原始紀錄再回答，再把畫面改到不用問也看得懂 |

`.py` 用 `~/.cache/narrated-explainer-venv/bin/python tools/….py` 跑。

## 一定要遵守

1. 新的畫面或旁白，先出圖給使用者看；他說「錄」才錄。錄了才改，要全部重來。
2. 事實只寫紀錄裡有的。查不到就問或不寫；示範用的數字要標「示範」。
3. 一幕只講一件事：發生什麼 → 怎麼做 → 結果。AI 自己多查的旁枝不要放。
4. 畫面不放真名、工號、內部 IP、密碼、主機名、病毒檔名。寫「同事 A」。
5. 畫面只能由時間 `t` 決定。用了亂數或累加，點時間點就會跑錯。
6. 人聲只用 `ref.wav`（AI 合成的聲音），不複製真人的聲音。公司內容不送外部語音服務。
7. 檢查紅了就修原因，不要放寬標準。工具打勾也要自己看圖；聲音由使用者聽過才算數。
8. 上線預設要登入才看得到。使用者沒說公開，就不公開。

## 還有

- 踩過的坑：`references/pitfalls.md`（出錯先查這裡）
- 上線前清單：`checklists/before-publish.md`
