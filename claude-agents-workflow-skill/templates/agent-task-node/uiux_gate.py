"""UI/UX 關的交件檢查:文件、prototype、截圖三樣都要有,而且說的是同一件事。

2026-12-28 John 定:寫畫面要有依據。以前 prototype 沒交、或跟文件對不上,都只印一行 log 就往下走;
寫程式的 AI 也看不到 prototype。這裡只有檢查與排版,不呼叫 AI。
"""
import base64
import json
import os
import re
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
SCREEN_ID = re.compile(r"SCR-[A-Z][A-Z0-9]*-\d{3}(-[a-z0-9]+)*")
CASE_ID = re.compile(r"[a-z][a-z0-9-]{1,39}")
ELEMENT_ID = re.compile(r"[a-z][a-z0-9_]{1,59}")
DEVICES = ("phone", "tablet", "desktop")
# 作業系統或第三方提供、我們畫不了也改不了的畫面。固定名單:自己 App 的畫面不可以用這個名義躲過檢查。
# 要加新的,先問經理。
SYSTEM_SCREENS = {"apple-login": "Apple 登入", "camera": "相機", "file-picker": "檔案選擇器",
                  "photo-picker": "照片選擇器", "permission-dialog": "系統權限詢問", "share-sheet": "系統分享選單",
                  "passkey-setup": "登入伺服器(Keycloak)的綁定通行密鑰頁"}

_TEXT = {"type": "string", "minLength": 1}
SCHEMA = {
    "device": {"type": "string", "enum": list(DEVICES)},
    "screens": {"type": "array", "minItems": 1, "items": {
        "type": "object", "required": ["id", "name", "description", "elements", "buttons"], "properties": {
            "id": {"type": "string", "pattern": "^%s$" % SCREEN_ID.pattern}, "name": _TEXT, "description": _TEXT,
            "requirements": {"type": "array", "items": {"type": "string"}},
            "entry": {"type": "string", "description": "不是從別的畫面點過來的才寫:從哪裡進來(例:點通知)。第一個畫面不用寫"},
            "tab": {"type": "string", "description": "有底部分頁才寫:這個畫面亮著的那一個分頁的文字"},
            "terminal": {"type": "string", "description": "這個畫面本來就走不出去才寫:為什麼(例:強制更新,只能去商店)"},
            "elements": {"type": "array", "items": {"type": "object", "required": ["id", "type", "spec"], "properties": {
                "id": _TEXT, "type": _TEXT, "spec": _TEXT, "requirement": {"type": "string"}}}},
            "buttons": {"type": "array", "items": {
                "type": "object", "required": ["id", "text", "type", "to", "effect", "condition"], "properties": {
                    "id": {"type": "string", "pattern": "^%s$" % ELEMENT_ID.pattern}, "text": _TEXT, "type": _TEXT,
                    "to": {"type": "string", "description": "去哪個畫面 ID,或 system:<名稱>;留在同一個畫面就空字串"},
                    "effect": {"type": "string", "description": "to 是空字串時必填:畫面上會變成怎樣"},
                    "condition": {"type": "string"},
                    "outcomes": {"type": "array", "description": "同一顆按鈕的其他結果:失敗、逾時、沒權限…", "items": {
                        "type": "object", "required": ["case", "to", "shows"], "properties": {
                            "case": {"type": "string", "pattern": "^%s$" % CASE_ID.pattern, "description": "情況的代號,例:code-expired"},
                            "to": {"type": "string", "description": "同 to:去哪個畫面;留在同一個畫面就空字串"},
                            "shows": {"type": "string", "minLength": 1, "description": "按了之後畫面上一定看得到的文字(逐字)"}}}}}}}}}},
}


# ── 排版檢查的設定。規則本身在 uiux_layout.mjs(原檔照抄),這裡只說「哪個東西是什麼」 ─────────────

def _part(*names):
    return ",".join('[data-part~="%s"]' % n for n in names)


NOTHING = ":not(*)"
LAYOUT_NAMES = {
    "scroll": _part("scroll"), "hscroll": _part("hscroll"), "hscrollOk": _part("hscroll"), "overlay": _part("overlay"),
    "dialog": "dialog,[role=dialog]," + _part("dialog"), "btns": _part("actions"),
    "frame": "button,[role=button],dialog,[role=dialog]," + _part("card", "message", "dialog"),
    "tab": _part("tab"), "tabs": _part("tabs"), "on": "[aria-current],[aria-selected=true]",
    "nav": _part("nav"), "drawer": _part("drawer"), "drawerOn": "[data-drawer-open]", "message": _part("message"),
    "listItem": "li," + _part("item"), "listLine": NOTHING, "listBox": "ul,ol," + _part("list"), "listSkip": _part("grid"),
    "nested": "li li", "menuItem": "[role=menuitem]", "skip": "img,svg," + _part("avatar"), "field": _part("field"),
    "end": NOTHING, "search": _part("search"), "tapSkip": NOTHING,
    "layers": "dialog,[role=dialog],header,footer," + _part("dialog", "tabs", "nav", "drawer", "scroll"), "proto": _part("proto")}
LAYOUT_LABEL = {"center": "按鈕置中、間距、同一排一樣高", "list": "清單對齊", "message": "對話沒有黏在一起", "current": "亮的分頁是目前頁面",
                "dialog": "跳出的小視窗", "touch": "手指點得到、沒有疊在一起", "float": "浮動按鈕沒有蓋住字"}


def layout_settings(raw=None):
    """專案自己的名稱與例外(main 的 .arcana/project.json 的 `uiuxLayout`)。回傳 (設定, 問題)。寫錯要說,不可以默默不檢查。"""
    raw = {} if raw is None else raw
    if not isinstance(raw, dict):
        return None, "uiuxLayout 要是一個物件"
    names, tab, left = (raw.get(k) or {} for k in ("names", "tab", "left"))
    text = lambda d: isinstance(d, dict) and all(isinstance(v, str) and v.strip() for v in d.values())
    if set(raw) - {"names", "tab", "left", "dialogAtBottom"} or not isinstance(raw.get("dialogAtBottom", False), bool):
        return None, "uiuxLayout 只能有 names、tab、left、dialogAtBottom(是/否)"
    if not text(names) or set(names) - set(LAYOUT_NAMES):
        return None, "uiuxLayout.names 有不認得的名稱或空的值:%s" % "、".join(sorted(set(names) - set(LAYOUT_NAMES)) if isinstance(names, dict) else [])
    if not text(tab) or not text(left):
        return None, "uiuxLayout.tab 要寫分頁名稱、left 要寫為什麼可以靠左,都不能空"
    names = {**LAYOUT_NAMES, **names}
    return {"names": names, "tab": tab, "left": {names["hscroll"]: "可以左右滑的一排", **left}, "dialogAtBottom": raw.get("dialogAtBottom", False), "raw": raw}, ""


# 每一項靠哪幾個名稱才量得到。專案把它改成誰都不會中,那一項就等於關掉,要講出來。
LAYOUT_NEEDS = {"list": ("listItem", "listBox"), "message": ("message",), "current": ("tabs", "nav"), "dialog": ("overlay", "dialog"), "float": ("scroll",)}


def layout_report(settings, counts):
    """寫進文件的那一份:每一項量了幾個、沒量的是為什麼、專案自己改了什麼。"""
    raw, names, out = settings["raw"], settings["names"], []
    mine = raw.get("names") or {}
    for k, label in LAYOUT_LABEL.items():
        off = [n for n in LAYOUT_NEEDS.get(k, ()) if n in mine and NOTHING in mine[n]]
        changed = [n for n in LAYOUT_NEEDS.get(k, ()) if n in mine]
        out.append([label, "**專案設定關掉了**(%s)" % "、".join(off) if off else str(counts[k]) if counts.get(k)
                    else "**沒有檢查:專案改過名稱,一個都沒有中**(%s)" % "、".join(changed) if changed else "沒有檢查(畫面上沒有這種東西)"])
    out.append(["清單分隔線", "有設定" if NOTHING not in names["listLine"] else "**專案設定關掉了**" if "listLine" in mine else "沒有檢查(專案沒有設定 listLine)"])
    if not settings["dialogAtBottom"]:
        out.append(["手機小視窗貼齊下面", "沒有檢查(專案沒有設定 dialogAtBottom)"])
    out += [["專案自己的設定 %s.%s" % (k, n), "`%s`" % v] for k in ("names", "tab", "left") for n, v in sorted((raw.get(k) or {}).items())]
    return out


def layout_gaps(spec, counts):
    """文件說有、卻一個都沒量到 = 沒有檢查,不能當成通過。"""
    kinds = " ".join(str(e.get("type") or "") for s in spec["screens"] for e in s.get("elements") or []).lower()
    want = {"list": ("list", "清單", "列表"), "dialog": ("dialog", "modal", "小視窗", "對話框"), "message": ("bubble", "泡泡")}
    return ["排版:文件有「%s」這種元件,prototype 卻一個都量不到。照說明標上 data-part" % next(w for w in ws if w in kinds)
            for k, ws in want.items() if any(w in kinds for w in ws) and not counts.get(k)]


def with_screens(schema):
    """在節點原本的輸出格式上,加上必填的畫面清單。"""
    sch = json.loads(schema)
    sch["properties"] = {**(sch.get("properties") or {}), **SCHEMA}
    sch["required"] = sorted(set(sch.get("required") or []) | set(SCHEMA))
    return json.dumps(sch, ensure_ascii=False)


def brief(slug):
    return ("""
## 要交兩樣:畫面清單,和一份可以按的 prototype
兩樣都會被機器檢查:瀏覽器會打開 prototype,照你的清單**每個畫面都開、每顆按鈕都真的點**。對不上就退回。這一段比前面「只輸出精簡 uiuxSpec」優先。

**一、輸出 JSON 的 `device` 與 `screens`**
- `device`:phone / tablet / desktop。
- 每個畫面都要列,ID 像 `SCR-AUTH-001-login`(空的、出錯的、載入中的樣子,如果是獨立畫面也要列)。
- `elements`:畫面上的元件與規格。`buttons`:**每一顆**按得動的東西(按鈕、連結、分頁、開關),寫清楚去哪個畫面;留在同一個畫面的,`to` 給空字串、`effect` 寫會變成怎樣。
- 按了不一定成功的按鈕(送出、下一步、儲存…),`to` 與 `effect` 寫成功的結果;**每一種失敗各寫一筆 `outcomes`**:`case` 是代號、`to` 去哪裡、`shows` 是按了之後畫面上的那句話。需求寫到幾種錯誤就要有幾筆。
- 每個畫面都要有離開的路:至少一顆按鈕去別的畫面。真的是終點的,在 `terminal` 寫原因。
- 每個畫面都要從第一個畫面一路點得到。從通知或外部連結進來的,在 `entry` 寫從哪裡來。
- 作業系統提供的畫面,`to` 寫 `system:<名稱>`,只准用這幾個:%s。自己 App 的畫面不可以寫成系統畫面。

- 有底部分頁的畫面,`tab` 寫亮著的那一個分頁的文字。

**二、用 Write 工具寫 `docs/specs/%s/prototype/index.html`(相對於目前工作目錄)**
- 一個檔就能打開:CSS 與 JS 都寫在裡面,**不載入任何外部網址**,不連 API,用假資料。介面文字用繁體中文。
- 每個畫面一個容器,標 `data-screen="<畫面 ID>"`,同一時間只看得到一個。
- 網址加 `#<畫面 ID>` 就直接打開那個畫面。
- 網址加 `?case=<代號>`(例:`index.html?case=code-expired#SCR-AUTH-002-code`)打開時,按那顆按鈕就出現那一種結果,而且要看得到 `shows` 的文字。按之前不可以先出現。
- 每顆按鈕標 `data-id="<按鈕 ID>"`,文字與清單相同。清單外不可以有按得動的東西:`addEventListener`、`cursor:pointer`、包在別顆按鈕裡面的連結都算。用一個事件代收全部點擊的話,掛在 `document` 或 `data-screen` 那一層。
- 按了之後才冒出來的按鈕也算。它不在這個畫面的清單裡,就把那個樣子做成獨立的畫面。
- 不用 iframe 與 shadow DOM:檢查看不進去。
- 按鈕的條件預設成立:一打開畫面就按得動,按了就到清單寫的地方。必填欄位先填好假資料。
- 系統畫面用一個假的代替,標 `data-system="<名稱>"`,點了才出現。
- 只寫這一個檔,不要改其他檔案,不要 commit。

**三、排版也會用尺量,打開時、每次按過之後都量**
- 每個 `data-screen` 剛好填滿螢幕(寬 100vw、高 100vh、body 沒有邊界);內容太長就在裡面放一塊 `data-part="scroll"` 上下捲,整頁不可以左右捲。
- 並排的按鈕:整組在正中間、間距一樣、一樣高、上下對齊。不要用空白的格子占位。左右兩欄的表單,第幾格就和第幾格一樣高。
- 手機和平板:每個按得動的東西、每個輸入框至少 44×44px,彼此不可以疊在一起。
- 字不可以被切掉、不可以跑出按鈕或卡片、不可以和底色太像。
- 清單用 `ul`/`li`(或 `data-part="list"`、`"item"`),每一列的文字左邊對齊;前面的頭像標 `data-part="avatar"`。
- 照這些名字標,檢查才認得:`overlay`(灰色遮罩,蓋滿畫面,小視窗放在它裡面)、`dialog`、`actions`(小視窗的按鈕排)、`tabs` 與 `tab`(文字包在 `span`,亮的加 `aria-current="page"`)、`nav`(側邊選單,亮的那項要和 `h1` 一樣)、`message`(一則對話)、`card`、`search`、`hscroll`(真的可以左右滑的一排)、`grid`(真的是格狀的)。
""" % ("、".join("`%s`(%s)" % kv for kv in SYSTEM_SCREENS.items()), slug))


def _targets(screen):
    """這個畫面的按鈕去得了的所有地方,失敗的結果也算。"""
    return [str(x.get("to") or "") for b in screen["buttons"] for x in [b, *(b.get("outcomes") or [])]]


def outcome_shots(spec):
    """每一種其他結果各一張截圖的名字。"""
    return ["%s--%s--%s" % (s["id"], b["id"], o["case"])
            for s in spec["screens"] for b in s["buttons"] for o in b.get("outcomes") or []]


def doc_problems(spec):
    """文件本身說不說得通。回傳問題清單;[] = 可以。"""
    screens = spec.get("screens") if isinstance(spec, dict) else None
    if not isinstance(screens, list) or not screens or not all(isinstance(s, dict) for s in screens):
        return ["文件沒有畫面清單(screens 是空的)"]
    out, ids = [], [str(s.get("id") or "") for s in screens]
    if spec.get("device") not in DEVICES:
        out.append("device 要是 %s 其中一個" % " / ".join(DEVICES))
    for s in screens:
        sid = str(s.get("id") or "")
        if not SCREEN_ID.fullmatch(sid):
            out.append("畫面 ID「%s」格式不對,要像 SCR-AUTH-001-login" % sid[:60])
        if ids.count(sid) > 1:
            out.append("%s:畫面 ID 重複" % sid)
        for k, label in (("name", "名稱"), ("description", "功能說明")):
            if not str(s.get(k) or "").strip():
                out.append("%s:沒有寫%s" % (sid, label))
        els, buttons = s.get("elements"), s.get("buttons")
        if not isinstance(buttons, list) or not all(isinstance(b, dict) for b in buttons):
            out.append("%s:沒有按鈕清單" % sid)
            continue
        if not isinstance(els, list) or not all(isinstance(e, dict) for e in els) or not (els or buttons):
            out.append("%s:沒有寫畫面上有什麼" % sid)
        bids = [str(b.get("id") or "") for b in buttons]
        for b in buttons:
            bid, to = str(b.get("id") or ""), str(b.get("to") or "")
            at = "%s 的按鈕 %s" % (sid, bid or "(沒有 ID)")
            if not ELEMENT_ID.fullmatch(bid) or bids.count(bid) > 1:
                out.append("%s:ID 格式不對或重複" % at)
            if not str(b.get("text") or "").strip():
                out.append("%s:沒有寫按鈕文字" % at)
            if to.startswith("system:"):
                if to[7:] not in SYSTEM_SCREENS:
                    out.append("%s:「%s」不在系統畫面名單裡;自己 App 的畫面要列進 screens" % (at, to))
            elif to and to not in ids:
                out.append("%s:要去的畫面 %s 不在清單裡" % (at, to))
            elif not to and not str(b.get("effect") or "").strip():
                out.append("%s:沒有寫按了會怎樣" % at)
            more = b.get("outcomes") or []
            if not isinstance(more, list) or not all(isinstance(o, dict) for o in more):
                out.append("%s:outcomes 格式不對" % at)
                b["outcomes"] = more = []
            names = [str(o.get("case") or "") for o in more]
            for o in more:
                case, there = str(o.get("case") or ""), str(o.get("to") or "")
                if not CASE_ID.fullmatch(case) or names.count(case) > 1:
                    out.append("%s:情況代號「%s」格式不對或重複" % (at, case[:40]))
                if not str(o.get("shows") or "").strip():
                    out.append("%s:情況 %s 沒有寫畫面上會看到什麼" % (at, case))
                if there and there not in ids and there[7:] not in (SYSTEM_SCREENS if there.startswith("system:") else ()):
                    out.append("%s:情況 %s 要去的畫面 %s 不在清單裡" % (at, case, there))
    if out:
        return sorted(set(out), key=out.index)
    todo = [screens[0]["id"]] + [s["id"] for s in screens if str(s.get("entry") or "").strip()]
    seen, by_id = set(), {s["id"]: s for s in screens}
    while todo:
        cur = todo.pop()
        if cur not in seen:
            seen.add(cur)
            todo += [t for t in _targets(by_id[cur]) if t in by_id]
    return ["%s:沒有任何按鈕走得到這個畫面" % i for i in ids if i not in seen] + [
        "%s:走不出去,沒有任何按鈕去別的畫面。真的是終點,就在 terminal 寫原因" % s["id"] for s in screens
        if len(ids) > 1 and not any(t in ids and t != s["id"] for t in _targets(s)) and not str(s.get("terminal") or "").strip()]


def click_through(spec, html, layout=None, image=None):
    """真的點一遍,順便量排版。回傳 (問題清單, {畫面 ID: png}, {排版項目: 量了幾個})。瀏覽器跑不起來也是問題,不是通過。"""
    js, rule = (open(os.path.join(HERE, n), encoding="utf-8").read() for n in ("uiux_click.js", "uiux_layout.mjs"))
    layout = layout or layout_settings()[0]
    tabs = {**{s["id"]: s["tab"].strip() for s in spec["screens"] if str(s.get("tab") or "").strip()}, **layout["tab"]}
    want = {"html": html, "device": spec["device"], "layout": {**layout, "tab": tabs, "js": rule}, "screens": [
        {"id": s["id"], "buttons": [{"id": b["id"], "text": b["text"].strip(), "to": b.get("to") or "",
                                     "outcomes": [{"case": o["case"], "to": o.get("to") or "", "shows": o["shows"].strip()}
                                                  for o in b.get("outcomes") or []]} for b in s["buttons"]]} for s in spec["screens"]]}
    try:
        r = subprocess.run(
            ["docker", "run", "--rm", "-i", "--network", "none", "--read-only", "--tmpfs", "/tmp:exec", "--cap-drop", "ALL",
             "--security-opt", "no-new-privileges", "--memory", "1500m", "--pids-limit", "600", "-w", "/e2e",
             "-e", "HOME=/tmp", "-e", "PLAYWRIGHT_BROWSERS_PATH=/root/.cache/ms-playwright", "--entrypoint", "node",
             image or os.environ.get("TEST_RUNNER_IMAGE", "aaf-test-runner:local"), "-e", js],
            input=json.dumps(want), capture_output=True, text=True, timeout=300)
        got = json.loads(r.stdout.strip().splitlines()[-1]) if r.returncode == 0 else None
    except Exception as e:                                       # noqa: BLE001
        return ["瀏覽器沒跑成,不能當作檢查過:%s" % str(e)[-200:]], {}, {}
    if not isinstance(got, dict):
        return ["瀏覽器沒跑成,不能當作檢查過:%s" % (r.stderr or "")[-300:]], {}, {}
    shots = {k: base64.b64decode(v) for k, v in got["shots"].items()}
    lost = [i for i in [s["id"] for s in spec["screens"]] + outcome_shots(spec) if not shots.get(i, b"").startswith(b"\x89PNG")]
    counts = got.get("layout") or {}
    return got["problems"] + layout_gaps(spec, counts) + [
        "%s:沒有截圖" % i for i in lost if not any(p.startswith(i.split("--")[0]) for p in got["problems"])], shots, counts


# ── 收好的一份:文件、prototype、截圖放在一起,寫程式那一關從這裡拿 ─────────────────────────────

def save(store, spec, html, shots):
    os.makedirs(os.path.join(store, "shots"), exist_ok=True)
    for sid, png in shots.items():
        with open(os.path.join(store, "shots", sid + ".png"), "wb") as f:
            f.write(png)
    with open(os.path.join(store, "index.html"), "w", encoding="utf-8") as f:
        f.write(html)
    with open(os.path.join(store, "spec.json"), "w", encoding="utf-8") as f:     # 最後寫:有它才算收齊
        json.dump(spec, f, ensure_ascii=False)


def load(store):
    """收齊的那一份的文件;沒有就 None。"""
    try:
        with open(os.path.join(store or "/nonexistent", "spec.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def expected_files(spec):
    return ["UIUX.md", "prototype/index.html"] + [
        "images/%s/%s.png" % (spec["device"], i) for i in [s["id"] for s in spec["screens"]] + outcome_shots(spec)]


def place(store, spec, base):
    """prototype 與截圖放進 `base`(docs/specs/<功能>)。回傳寫出的相對名稱。UIUX.md 由 write_specs 寫。"""
    out = []
    for name in expected_files(spec)[1:]:
        src = os.path.join(store, "index.html" if name.endswith(".html") else os.path.join("shots", os.path.basename(name)))
        dst = os.path.join(base, name)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(src, "rb") as f, open(dst, "wb") as g:
            g.write(f.read())
        out.append(name)
    return out


def missing_files(spec, base):
    """`base` 裡少了哪幾樣(空檔也算少)。"""
    return [n for n in expected_files(spec) if not os.path.isfile(os.path.join(base, n)) or not os.path.getsize(os.path.join(base, n))]


def _row(*cells):
    return "| %s |" % " | ".join(re.sub(r"\s+", " ", str(c or "-")).replace("|", "\\|").strip() or "-" for c in cells)


def _where(to, effect):
    return "系統畫面:%s" % SYSTEM_SCREENS[to[7:]] if (to or "").startswith("system:") else to or "(留在這裡)%s" % effect


def screens_markdown(spec):
    """每個畫面一節:元件表、Button Navigation、UI 原型參考。UIUX.md 與 SDD.md 用同一份。"""
    out = []
    for s in spec["screens"]:
        out += ["### %s: %s" % (s["id"], s["name"]), "", "| 屬性 | 內容 |", "|-----|------|", _row("**畫面 ID**", s["id"]),
                _row("**畫面名稱**", s["name"]), _row("**對應需求**", ", ".join(s.get("requirements") or []))]
        out += [_row("**從哪裡進來**", s["entry"])] if s.get("entry") else []
        out += [_row("**為什麼走不出去**", s["terminal"])] if s.get("terminal") else []
        out += ["", "**功能說明**:%s" % s["description"], "", "**UI 元件規格**:", "",
                "| 元件 ID | 元件類型 | 規格 | 對應需求 |", "|---------|---------|------|----------|"]
        out += [_row(e.get("id"), e.get("type"), e.get("spec"), e.get("requirement")) for e in s["elements"]]
        out += ["", "**Button Navigation**:", "", "| Element ID | Element Text | Type | Target Screen | Condition |",
                "|------------|--------------|------|---------------|-----------|"]
        for b in s["buttons"]:
            out.append(_row(b["id"], b["text"], b.get("type"), _where(b.get("to"), b.get("effect")), b.get("condition")))
        others = [(b, o) for b in s["buttons"] for o in b.get("outcomes") or []]
        if others:
            out += ["", "**其他結果**:", "", "| Element ID | 情況 | Target Screen | 畫面上看到 | 截圖 |", "|---|---|---|---|---|"]
            out += [_row(b["id"], o["case"], _where(o.get("to"), ""), o["shows"], "![%s](images/%s/%s--%s--%s.png)" % (
                o["case"], spec["device"], s["id"], b["id"], o["case"])) for b, o in others]
        out += ["", "**UI 原型參考**:", "", "![%s](images/%s/%s.png)" % (s["id"], spec["device"], s["id"]), ""]
    if spec.get("layoutChecked"):
        out += ["### 排版檢查", "", "| 項目 | 結果 |", "|---|---|"] + [_row(*r) for r in spec["layoutChecked"]] + [""]
    return "\n".join(out)


# ── 測試關:做出來的 App 跟文件比 ──────────────────────────────────────────────────────

def _flat(text):
    return re.sub(r"\s+", "", text)


def walk_problems(spec, walk, run_id, commit):
    """`walk` 是 UI 測試**一邊點一邊寫**的紀錄,跟文件比。[] = 每個畫面、每顆按鈕都真的走過而且去對地方。

    {"runId", "commit", "events": [{"at": 毫秒, "screen": 在哪, "button": 按了什麼, "arrived": 到了哪}]}
    走的是其他結果(`outcomes`)時,那一筆多寫 "case" 與按了之後畫面上的 "text"。
    第一次打開 App 是 {"at", "launch": true, "arrived": 畫面}。執行編號由測試關每次現給;照抄文件的清單沒有
    編號、沒有時間、也沒有前後接得起來的路。"""
    if not isinstance(walk, dict) or not isinstance(walk.get("events"), list) or not walk["events"]:
        return ["沒有「走過的畫面與按鈕」紀錄,不能當作做到了"]
    if not run_id or walk.get("runId") != run_id:
        return ["紀錄不是這一次測試寫的(執行編號對不上)"]
    if not commit or walk.get("commit") != commit:
        return ["紀錄不是這個 commit 的"]
    out, here, last, seen, went = [], None, 0, set(), {}
    for n, e in enumerate(walk["events"], 1):
        if not isinstance(e, dict) or not isinstance(e.get("at"), (int, float)) or e["at"] <= last:
            return ["第 %d 筆沒有時間,或時間沒有往前走:不是點的時候寫的" % n]
        last, to = e["at"], str(e.get("arrived") or "")
        if not e.get("launch"):
            if e.get("screen") != here:
                return ["第 %d 筆說在 %s 按按鈕,但上一步人在 %s:接不起來" % (n, e.get("screen"), here)]
            went.setdefault((here, str(e.get("button") or ""), str(e.get("case") or "")), {}).setdefault(to, []).append(
                str(e.get("text") or ""))
        seen.add(to)
        # 系統畫面關掉後回到原本的畫面。
        here = here if to.startswith("system:") else to
    # App 走過、文件沒寫的:文件漏了。需求有幾種錯誤機器讀不出來,但測試走了幾種看得到。
    wrote = {(s["id"], b["id"], c) for s in spec["screens"] for b in s["buttons"]
             for c in ["", *[o["case"] for o in b.get("outcomes") or []]]}
    for sid, bid, case in sorted(set(went) - wrote, key=str):
        out.append("%s 的按鈕 %s%s:App 走過,文件沒有寫" % (sid, bid, ",情況 " + case if case else ""))
    for s in spec["screens"]:
        if s["id"] not in seen:
            out.append("%s:文件有這個畫面,App 裡沒有走到" % s["id"])
        for b in s["buttons"]:
            for o in b.get("outcomes") or []:
                there, texts = o.get("to") or s["id"], went.get((s["id"], b["id"], o["case"]))
                at = "%s 的按鈕 %s,情況 %s" % (s["id"], b["id"], o["case"])
                if not texts:
                    out.append("%s:App 裡沒有走過" % at)
                elif there not in texts:
                    out.append("%s:文件說去 %s,App 去了 %s" % (at, there, "、".join(sorted(texts))))
                elif not any(_flat(o["shows"]) in _flat(t) for t in texts[there]):
                    out.append("%s:App 的畫面上沒有「%s」" % (at, o["shows"]))
            want, got = b.get("to") or s["id"], went.get((s["id"], b["id"], ""))
            if not got:
                out.append("%s 的按鈕 %s「%s」:App 裡沒有按過" % (s["id"], b["id"], b["text"]))
            elif want not in got:
                out.append("%s 的按鈕 %s:文件說去 %s,App 去了 %s" % (s["id"], b["id"], want, "、".join(sorted(got))))
    return out
