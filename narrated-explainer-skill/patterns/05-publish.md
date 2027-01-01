# 上線

網站位置寫在 `~/.config/narrated-explainer/site.env`（一行 `COURSE_SITE=資料夾`）。那個資料夾要有：

| 檔案 | 做什麼 |
|---|---|
| `網站/index.html` | 目錄頁，每一課一個 `<a href="lesson-02/">` |
| `部署/上傳.sh` | 把 `網站/` 傳到你的主機。**傳完要逐一確認每個網址都要登入、檔案跟這裡一樣，不對就要失敗** |

1. 新的一課：在目錄頁加一塊（課名、三個重點、幾分幾秒），放 `lesson-02/cover.jpg`（1280×500，用架構圖那張切）。
2. 改過的課：片長變了，要改目錄頁的「幾分幾秒」。
3. 人名、主機名這類字，先加進 `~/.config/narrated-explainer/block-words.txt`，一行一個。這個檔不能放進 skill 或網站。示範用的假位址，要寫進 `config.json` 的 `"scanAllow": ["192.168.0.22"]` 才會放行。
4. `DRY=1 bash tools/publish.sh lesson-02 "第二課" --approved` 先試跑，再拿掉 `DRY=1`。

它會：擋掉沒同意的、擋掉不是最新的、掃敏感字，再交給 `上傳.sh`。

登入後看不看得到，AI 測不到。請使用者打開看一次，並說「看到舊版就重新整理」。
