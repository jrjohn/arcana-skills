# narrated-explainer-skill

做有人聲的解說動畫，包成一個 HTML，可以再放上自己的教程網站。

## 怎麼用

跟 Claude 說：「做第二課，主題是 ⋯⋯」或「改第一課第三幕」。

Claude 會先查事實、寫劇本、出圖給你看。你說「錄」才錄音；你說「上線」才上線。

## 需要

Apple 晶片的 Mac、Google Chrome、`node`、`uv`、`ffmpeg`。聲音模型約 4 GB，`tools/setup.sh` 會裝。

## 裡面有什麼

| 資料夾 | 內容 |
|---|---|
| `template/` | 可以直接跑的範本（4 幕的小動畫）和所有工具 |
| `patterns/` | 劇本、畫面、聲音、檢查、上線的做法 |
| `references/pitfalls.md` | 踩過的坑 |
| `checklists/` | 上線前清單 |
