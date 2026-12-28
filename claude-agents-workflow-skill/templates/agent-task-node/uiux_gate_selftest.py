#!/usr/bin/env python3
"""UI/UX 關:文件、prototype、截圖要到齊而且對得上。跑法:python3 uiux_gate_selftest.py

好例子要過、壞例子要紅。瀏覽器那一段真的開瀏覽器點(要 docker 與 aaf-test-runner:local);
沒有就把跳過了什麼印出來。CI 沒有那個映像,所以改這兩個檔的人要在本機跑一次。
"""
import copy, importlib.util, json, os, re, shutil, subprocess, sys, tempfile
D = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, D)
T = tempfile.mkdtemp(); os.environ.update(CONSOLE_DIR=os.path.join(T, "console"), GIT_CONFIG_GLOBAL="/dev/null")
import uiux_gate as g
spec = importlib.util.spec_from_file_location("atn_server", os.path.join(D, "server.py")); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
ok = fail = 0
def check(l, c, more=""):
    global ok, fail
    if c: ok += 1; print("  ✓", l)
    else: fail += 1; print("  ✗", l, str(more)[:600])
def red(l, problems, word): check("壞例子要紅:" + l, any(word in p for p in problems), problems)

A, B = "SCR-AUTH-001-login", "SCR-HOME-001-list"
def btn(i, text, to="", effect="", **k): return {"id": i, "text": text, "type": "Button", "to": to, "effect": effect, "condition": "-", **k}
DOC = {"layout": "單欄", "hierarchy": "標題在上", "interactions": "點", "handoff": "無", "device": "phone", "screens": [
    {"id": A, "name": "登入", "description": "用公司帳號登入", "requirements": ["REQ-AUTH-001"],
     "elements": [{"id": "txt_user", "type": "TextField", "spec": "工號", "requirement": "REQ-AUTH-001"}],
     "buttons": [btn("btn_login", "登入", B), btn("btn_apple", "用 Apple 登入", "system:apple-login"),
                 btn("btn_show", "顯示密碼", effect="密碼變成看得到")]},
    {"id": B, "name": "聊天清單", "description": "看所有聊天", "elements": [{"id": "lst_chat", "type": "List", "spec": "一列一個聊天"}],
     "buttons": [btn("btn_logout", "登出", A)]}]}
HTML = """<!DOCTYPE html><html><head><meta charset="utf-8"><style>*{box-sizing:border-box}body{margin:0}[data-screen],[data-system]{display:none}.on{display:block}[data-screen].on{display:flex;flex-direction:column;height:100vh;overflow:hidden}button,input,[data-id]{min-height:44px;flex:none}</style></head><body>
<div data-screen="%s"><h1>登入</h1><input id="pw" type="password" value="123"><button data-id="btn_login" onclick="go('%s')">登入</button>
<button data-id="btn_apple" onclick="document.querySelector('[data-system]').className='on'">用 Apple 登入</button>
<button data-id="btn_show" onclick="pw.type='text'">顯示密碼</button></div>
<div data-screen="%s"><h1>聊天清單</h1><ul><li>王小明:早安</li></ul><button data-id="btn_logout" onclick="go('%s')">登出</button></div>
<div data-system="apple-login">Apple 登入(假的)</div>
<script>function go(i){location.hash=i} function show(){var i=location.hash.slice(1)||'%s';
document.querySelectorAll('[data-screen]').forEach(function(e){e.className=e.dataset.screen===i?'on':''})} onhashchange=show;show()</script></body></html>""" % (A, B, B, A, A)
def doc(f):
    d = copy.deepcopy(DOC); f(d); return d

print("\n════ 文件 ════")
check("好的文件會過", g.doc_problems(DOC) == [], g.doc_problems(DOC))
red("空的文件", g.doc_problems({}), "沒有畫面清單")
red("screens 是空的", g.doc_problems(doc(lambda d: d.update(screens=[]))), "沒有畫面清單")
red("按鈕沒寫去哪、也沒寫會怎樣", g.doc_problems(doc(lambda d: d["screens"][0]["buttons"][2].update(effect=""))), "沒有寫按了會怎樣")
red("去一個不存在的畫面", g.doc_problems(doc(lambda d: d["screens"][0]["buttons"][0].update(to="SCR-NO-001"))), "不在清單裡")
red("自己 App 的畫面標成系統畫面", g.doc_problems(doc(lambda d: d["screens"][0]["buttons"][0].update(to="system:chat-list"))), "不在系統畫面名單裡")
red("走不到的畫面", g.doc_problems(doc(lambda d: d["screens"][0]["buttons"][0].update(to="", effect="變色"))), "沒有任何按鈕走得到")
check("從通知進來的畫面,寫了 entry 就可以", g.doc_problems(doc(lambda d: (d["screens"][0]["buttons"][0].update(to="", effect="變色"), d["screens"][1].update(entry="點通知"), d["screens"][0].update(terminal="只能等通知")))) == [])
red("走不出去的畫面", g.doc_problems(doc(lambda d: d["screens"][1]["buttons"][0].update(to="", effect="變色"))), B + ":走不出去")
check("真的是終點,寫了原因就可以", g.doc_problems(doc(lambda d: (d["screens"][1]["buttons"][0].update(to="", effect="變色"), d["screens"][1].update(terminal="強制更新")))) == [])
check("只有失敗時才回得去,也算走得出去", g.doc_problems(doc(lambda d: d["screens"][1]["buttons"][0].update(to="", effect="變色", outcomes=[{"case": "expired", "to": A, "shows": "請重新登入"}]))) == [])
def two(d): d["screens"][0]["buttons"][0]["outcomes"] = [{"case": "wrong-user", "to": "", "shows": "找不到這個工號"}, {"case": "locked", "to": B, "shows": "王小明:早安"}]; return d
TWO = doc(two)
check("一顆按鈕寫好幾種結果,可以", g.doc_problems(TWO) == [], g.doc_problems(TWO))
def bad2(**k): return g.doc_problems(doc(lambda d: two(d)["screens"][0]["buttons"][0]["outcomes"][0].update(k)))
red("失敗的結果沒寫看到什麼", bad2(shows=" "), "沒有寫畫面上會看到什麼")
red("兩種情況同一個代號", bad2(case="locked"), "重複")
red("失敗時去不存在的畫面", bad2(to="SCR-NO-001"), "不在清單裡")
check("失敗的結果寫進文件,也各有一張截圖", all(x in g.screens_markdown(TWO) for x in ("wrong-user", "找不到這個工號")) and "images/phone/%s--btn_login--wrong-user.png" % A in g.expected_files(TWO))
sch = json.loads(g.with_screens('{"type":"object","properties":{"layout":{"type":"string"}},"required":["layout"]}'))
check("畫面清單是必填,原本的欄位還在", {"screens", "device", "layout"} <= set(sch["required"]) and "layout" in sch["properties"])

print("\n════ 真的 App 跟文件比 ════")
def ev(at, screen, button, arrived): return {"at": at, "screen": screen, "button": button, "arrived": arrived}
WALK = {"runId": "r1", "commit": "c1", "events": [{"at": 1, "launch": True, "arrived": A}, ev(2, A, "btn_show", A),
        ev(3, A, "btn_apple", "system:apple-login"), ev(4, A, "btn_login", B), ev(5, B, "btn_logout", A)]}
W = lambda f: g.walk_problems(DOC, (lambda w: (f(w), w)[1])(copy.deepcopy(WALK)), "r1", "c1")
check("真的走過 → 過", W(lambda w: None) == [], W(lambda w: None))
red("沒有紀錄", g.walk_problems(DOC, None, "r1", "c1"), "沒有「走過")
red("把文件直接複製成清單", g.walk_problems(DOC, dict(copy.deepcopy(DOC), runId="r1", commit="c1"), "r1", "c1"), "沒有「走過")
red("照文件排成事件,但不是點的時候寫的", g.walk_problems(DOC, {"runId": "r1", "commit": "c1", "events": [
    {"screen": s["id"], "button": b["id"], "arrived": b["to"] or s["id"]} for s in DOC["screens"] for b in s["buttons"]]}, "r1", "c1"), "沒有時間")
red("上一次測試的紀錄", W(lambda w: w.update(runId="old")), "不是這一次")
red("別的 commit 的紀錄", W(lambda w: w.update(commit="c0")), "不是這個 commit")
red("做出來少一顆按鈕", W(lambda w: w["events"].pop(1)), "App 裡沒有按過")
red("按鈕去錯地方", W(lambda w: w["events"].__setitem__(4, ev(5, B, "btn_logout", B))), "App 去了")
red("App 有一種錯誤,文件沒寫", W(lambda w: w["events"].insert(3, dict(ev(3.5, A, "btn_login", A), case="expired", text="過期"))), "btn_login,情況 expired:App 走過,文件沒有寫")
red("App 有一顆按鈕,文件沒寫", W(lambda w: w["events"].insert(2, ev(2.5, A, "btn_help", A))), "btn_help:App 走過,文件沒有寫")
red("前後接不起來", W(lambda w: w["events"].pop(3)), "接不起來")

W2 = lambda f: g.walk_problems(TWO, (lambda w: (f(w), w)[1])(copy.deepcopy(WALK)), "r1", "c1")
def fails(w, text="找不到 這個工號", to=A): w["events"][1:1] = [dict(ev(1.1, A, "btn_login", to), case="wrong-user", text=text)]; w["events"] += [dict(ev(6, A, "btn_login", B), case="locked", text="王小明:早安")]
check("成功和每種失敗都走過 → 過", W2(fails) == [], W2(fails))
red("失敗的路沒走過", W2(lambda w: None), "情況 wrong-user:App 裡沒有走過")
red("失敗時畫面說的不是文件寫的那句", W2(lambda w: fails(w, "發生錯誤")), "畫面上沒有「找不到這個工號」")
red("只走過失敗、沒走過成功", W2(lambda w: (fails(w), w["events"][4].update(case="locked", text="王小明:早安"))), "沒有按過")

print("\n════ 流程:缺一樣就補一次,還缺就停 ════")
WS, PI = os.path.join(T, "ws"), {"_piid": "iid-ui", "_node": "uiux", "prompt": "設計", "data": {"slug": "feat-x"}}
STORE = m._uiux_store("iid-ui")
m._ensure_checkout = lambda payload: WS
CALLS, real_click = [], g.click_through
def flow(*rounds, click=lambda s, h, y: ([], {x["id"]: b"\x89PNG" for x in s["screens"]}, {"center": 3})):
    shutil.rmtree(WS, ignore_errors=True); os.makedirs(WS); CALLS.clear()
    def fake(prompt, schema, payload, wall, cwd=None):
        d, html = rounds[min(len(CALLS), len(rounds) - 1)]; CALLS.append(prompt)
        p = os.path.join(WS, "docs/specs/feat-x/prototype"); os.makedirs(p, exist_ok=True)
        if html is not None: open(p + "/index.html", "w").write(html)
        return copy.deepcopy(d)
    m._invoke_claude, g.click_through = fake, click
    try: return m._run_uiux("設計", '{"type":"object","properties":{}}', PI)
    finally: g.click_through = real_click
r = flow((DOC, None))
check("壞例子要紅:沒交 prototype", r.get("ran") is False and "沒有交 prototype" in r["error"] and len(CALLS) == 2, r)
check("停下來時沒有留下可以拿去寫程式的東西", g.load(STORE) is None)
r = flow((DOC, None), (DOC, HTML))
check("補一次就齊 → 完成,而且有告訴他缺什麼", r.get("screens") and len(CALLS) == 2 and "沒有交 prototype" in CALLS[1], r)
r = flow(({"screens": []}, HTML))
check("壞例子要紅:空的文件", r.get("ran") is False and "沒有畫面清單" in r["error"], r)
r = flow((DOC, HTML), click=lambda s, h, y: (["瀏覽器沒跑成"], {}, {}))
check("瀏覽器沒跑成 → 不算過", r.get("ran") is False, r)
r = flow((DOC, HTML))
check("一次就好 → 只叫一次", r.get("screens") and len(CALLS) == 1, r)

real_run = subprocess.run
def settings(code, out="", err=""):
    m.subprocess.run = lambda *a, **k: subprocess.CompletedProcess(a, code, out, err)
    try: return m._uiux_layout({"data": {"repo": "x/y"}})
    finally: m.subprocess.run = real_run
check("專案沒有設定檔 → 用共用的", settings(1, err="gh: Not Found (HTTP 404)")[0]["names"] == g.LAYOUT_NAMES)
check("壞例子要紅:設定讀不到,不可以當成沒有設定", "讀不到" in settings(1, err="HTTP 500")[1])
check("壞例子要紅:設定的名稱打錯", "不認得" in settings(0, '{"uiuxLayout":{"names":{"tabz":".t"}}}')[1])
check("壞例子要紅:可以靠左卻沒寫原因", "為什麼" in settings(0, '{"uiuxLayout":{"left":{".x":""}}}')[1])
check("專案的名稱蓋過共用的,其他不變", (lambda n: n["tab"] == ".t" and n["tabs"] == g.LAYOUT_NAMES["tabs"])(settings(0, '{"uiuxLayout":{"names":{"tab":".t"}}}')[0]["names"]))
rep = lambda raw, **n: dict(g.layout_report(g.layout_settings(raw)[0], n))
check("壞例子要說出來:專案把清單檢查關掉", "關掉了" in rep({"names": {"listItem": ":not(*)"}}, center=2)["清單對齊"])
check("壞例子要說出來:專案改的名稱一個都沒中", "改過名稱" in rep({"names": {"tabs": ".nope"}})["亮的分頁是目前頁面"])
check("畫面上真的沒有 ≠ 關掉", rep({})["清單對齊"] == "沒有檢查(畫面上沒有這種東西)" and rep({}, list=4)["清單對齊"] == "4")
check("專案的每個例外都列出來", rep({"names": {"tapSkip": "*"}, "left": {".x": "表格"}}).get("專案自己的設定 names.tapSkip") == "`*`")
_l, m._uiux_layout = m._uiux_layout, lambda p: (None, "讀不到專案的排版設定:x")
r = flow((DOC, HTML)); m._uiux_layout = _l
check("壞例子要紅:設定讀不到就停,連設計都不叫", r.get("ran") is False and "讀不到" in r["error"] and not CALLS, r)
check("規則每個用到的名稱,共用設定都有", {x for x in re.findall(r"\bN\.(\w+)", open(os.path.join(D, "uiux_layout.mjs")).read())} <= set(g.LAYOUT_NAMES) | {"root", "opened"})
flow((DOC, HTML))

print("\n════ 寫程式之前 ════")
IMP = {"_piid": "iid-ui", "data": {"slug": "feat-x", "uiuxSpec": json.dumps(DOC)[:200], "sdd": json.dumps({"approach": "照規格"})}}
wd = os.path.join(T, "impl"); os.makedirs(wd)
files, why = m._place_uiux(wd, "feat-x", IMP)
check("UIUX.md、prototype、每個畫面一張截圖都放好了", not why and len(files) == 4 and all(os.path.isfile(os.path.join(wd, f)) for f in files), (files, why))
sdd = open(os.path.join(wd, "docs/specs/feat-x/SDD.md")).read()
check("SDD.md 有元件表、Button Navigation,並引用截圖", all(x in sdd for x in ("txt_user", "| btn_login | 登入 | Button | %s |" % B, "![%s](images/phone/%s.png)" % (A, A), "系統畫面:Apple 登入")), sdd[-900:])
check("排版量了幾個寫在文件裡,沒量到的寫「沒有檢查」", all(x in open(os.path.join(wd, "docs/specs/feat-x/UIUX.md")).read() for x in ("一樣高 | 3 |", "清單對齊 | 沒有檢查")))
check("UIUX.md 用完整的那一份,不是被截短的", "btn_logout" in open(os.path.join(wd, "docs/specs/feat-x/UIUX.md")).read())
check("提示詞說要照它做、不照要寫原因", "UIUX.md" in m._uiux_brief("feat-x", files) and "為什麼" in m._uiux_brief("feat-x", files))
check("沒有畫面的功能不受影響", m._place_uiux(wd, "feat-y", {"_piid": "iid-n", "data": {}}) == ([], "") and m._uiux_brief("feat-y", []) == "")
os.remove(os.path.join(STORE, "shots", B + ".png"))
check("壞例子要紅:少一張截圖就不開工", "放不進去" in m._place_uiux(wd, "feat-x", IMP)[1])
hub, seed = os.path.join(T, "hub.git"), os.path.join(T, "seed")
G = lambda *a, cwd=None: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=cwd, capture_output=True, text=True, check=True)
G("init", "-qb", "main", seed); open(seed + "/a", "w").write("a"); G("add", "-A", cwd=seed); G("commit", "-qm", "i", cwd=seed); G("clone", "-q", "--bare", seed, hub)
m._gh_url, m._implement_refusal, m._selftest_gaps = (lambda r: hub), (lambda r, b: None), (lambda w: set())
m._ensure_checkout = lambda payload: os.path.join(T, "ws2"); m._ensure_claude_config = lambda *a, **k: None
m._refuse_if_instance_gone = lambda payload, action, query=None: {"error": "自檢不推任何東西"}
wrote = []
m._invoke_claude = lambda *a, **k: wrote.append(a[0]) or open(os.path.join(T, "ws2", "new.rs"), "w").write("x") and {"summary": "s", "handoff": "h"}
job = {"repo": "x/y", "base": "main", "slug": "feat-x", "prompt": "做", "_piid": "iid-ui", "design": {"uiuxSpec": json.dumps(DOC)}}
r = m.implement_flow(dict(job))
check("壞例子要紅:工作目錄沒有 prototype 就開始寫", "沒有開始寫程式" in str(r.get("error")) and not wrote, r)
m._ensure_checkout = lambda payload: WS; flow((DOC, HTML)); m._ensure_checkout = lambda payload: os.path.join(T, "ws2")
m._invoke_claude = lambda *a, **k: wrote.append((a[0], os.path.isfile(os.path.join(T, "ws2/docs/specs/feat-x/prototype/index.html")))) or open(os.path.join(T, "ws2", "new.rs"), "w").write("x") and {"summary": "s", "handoff": "h"}
r = m.implement_flow(dict(job, dry_run=True))
check("寫程式的人一開始就看得到 prototype,提示詞也有說", wrote and wrote[0][1] and "畫面照這份做" in wrote[0][0], r)
want = {"docs/specs/feat-x/" + n for n in g.expected_files(DOC)}
check("PR 裡有 UIUX.md、prototype、截圖", want <= set(r.get("filesChanged") or []), r)
# 追蹤欄要在最後補:再放一次畫面檔會重寫 SRS.md,先補就被蓋掉(arcana-im #28)。替身腳本:--write 補字,--check 看字還在不在。
TRACE = """import sys
f = "docs/specs/%s/SRS.md" % sys.argv[2]; t = open(f).read()
if sys.argv[1] == "--write":
    open("docs/specs/%s/TEST-CASES.md" % sys.argv[2], "w").write("x"); open(f, "w").write(t + "WORD")
else:
    ok = "追蹤欄補好了" in t; print("" if ok else "SDD 追蹤欄對不上"); sys.exit(0 if ok else 1)
"""
G("clone", "-q", hub, os.path.join(T, "s1"))
def trace_round(word):
    os.makedirs(T + "/s1/scripts", exist_ok=True); open(T + "/s1/scripts/spec-trace.py", "w").write(TRACE.replace("WORD", word))
    G("add", "-A", cwd=T + "/s1"); G("commit", "-qm", "trace", cwd=T + "/s1"); G("push", "-q", "origin", "main", cwd=T + "/s1")
    return m.implement_flow(dict(job, dry_run=True, design={"uiuxSpec": json.dumps(DOC), "srs": json.dumps({"overview": "需求"})}))
r = trace_round("追蹤欄補好了")
got = subprocess.run(["git", "-C", os.path.join(T, "ws2"), "show", "HEAD:docs/specs/feat-x/SRS.md"], capture_output=True, text=True).stdout
check("有畫面的單子:補好的追蹤欄沒有被蓋掉", "追蹤欄補好了" in got and not r.get("error"), (r, got[-200:]))
r = trace_round("沒有補")
check("壞例子要紅:規格對照沒過就不開 PR,而且說出哪裡不對", "不開 PR" in str(r.get("error")) and "追蹤欄對不上" in str(r.get("error")), r)
real_wall = m._wall_run
def slow(argv, **k):
    if "spec-trace.py" in " ".join(argv): raise subprocess.TimeoutExpired(argv, 120)
    return real_wall(argv, **k)
m._wall_run = slow; r = trace_round("追蹤欄補好了 "); m._wall_run = real_wall
check("壞例子要紅:規格對照逾時要說出來,不可以整關當掉", "不開 PR" in str(r.get("error")) and "逾時" in str(r.get("error")), r)
G("rm", "-rq", "scripts", cwd=T + "/s1"); G("commit", "-qm", "no trace", cwd=T + "/s1"); G("push", "-q", "origin", "main", cwd=T + "/s1")
G("clone", "-q", hub, os.path.join(T, "s2")); open(os.path.join(T, "s2/.gitignore"), "w").write("*.png\n")
G("add", "-A", cwd=T + "/s2"); G("commit", "-qm", "ig", cwd=T + "/s2"); G("push", "-q", "origin", "main", cwd=T + "/s2")
r = m.implement_flow(dict(job, dry_run=True))
check("壞例子要紅:截圖沒進 PR(被 .gitignore 擋掉)", "PR 裡少了畫面文件" in str(r.get("error")), r)

print("\n════ 瀏覽器真的點 ════")
browser = subprocess.run(["sh", "-c", "docker image inspect aaf-test-runner:local"], capture_output=True).returncode == 0
if not browser:
    print("  notRun: 沒有 docker 或 aaf-test-runner:local,這一段沒有驗")
else:
    from concurrent.futures import ThreadPoolExecutor
    HTML2 = HTML.replace("onclick=\"go('%s')\">登入" % B, "onclick=\"signin()\">登入").replace("<h1>登入", "<p id='m'></p><h1>登入").replace(
        "function go(i)", "function signin(){var c=new URLSearchParams(location.search).get('case');if(c==='wrong-user')m.textContent='找不到這個工號';else go('%s')} function go(i)" % B)
    cases = {
        "好的": (DOC, HTML, ""),
        "文件有、prototype 少一個畫面": (DOC, HTML.replace('data-screen="%s"' % B, 'data-x="1"'), "prototype 打不開"),
        "死按鈕": (DOC, HTML.replace("onclick=\"pw.type='text'\"", ""), "點了沒有反應"),
        "按鈕去錯地方": (DOC, HTML.replace("onclick=\"go('%s')\">登入" % B, "onclick=\"go('%s')\">登入" % A), "點了卻在"),
        "按鈕被蓋住": (DOC, HTML.replace("<h1>登入", "<div style='position:fixed;inset:0;z-index:9'></div><h1>登入"), "點不到"),
        "執行時才載入外部網址": (DOC, HTML.replace("show()</script>", "show();new Image().src='ht'+'tps://cdn.example/x.png'</script>"), "載入外部網址"),
        "清單外的按鈕": (DOC, HTML.replace("<ul><li>王", "<button>刪除</button><ul><li>王"), "文件沒有寫它去哪裡"),
        "系統畫面沒有出現": (DOC, HTML.replace(".className='on'", ".className=''"), "沒有出現系統畫面"),
        "按鈕文字不一樣": (DOC, HTML.replace(">登出<", ">離開<"), "prototype 寫的是"),
        "用程式掛點擊的 div": (DOC, HTML.replace("<ul><li>王", "<div id='zz'>王大明</div><ul><li>王").replace("show()</script>", "show();document.getElementById('zz').addEventListener('click',function(){})</script>"), "「王大明」,文件沒有寫"),
        "手指游標的 div": (DOC, HTML.replace("<ul><li>王", "<div style='cursor:pointer'>李大華</div><ul><li>王"), "「李大華」,文件沒有寫"),
        "包在別顆按鈕裡的連結": (DOC, HTML.replace("<ul><li>王", "<ul><li>王").replace('<button data-id="btn_logout" onclick="go(\'%s\')">登出</button>' % A, '<div data-id="btn_logout" onclick="go(\'%s\')">登出 <a href="#x">條款</a></div>' % A), "「條款」,文件沒有寫"),
        "按了才冒出來的按鈕": (DOC, HTML.replace("onclick=\"pw.type='text'\"", "onclick=\"pw.type='text';hid.hidden=false\"").replace("<h1>登入", "<button id='hid' hidden>忘記密碼</button><h1>登入"), "「忘記密碼」,文件沒有寫"),
        "看不進去的 iframe": (DOC, HTML.replace("<ul><li>王", "<iframe srcdoc='x'></iframe><ul><li>王"), "看不到,不能當作檢查過"),
        "整個畫面代收點擊,可以": (DOC, HTML.replace("show()</script>", "show();document.addEventListener('click',function(){});document.querySelector('[data-screen]').addEventListener('click',function(){})</script>"), ""),
        "多種結果都對": (TWO, HTML2, ""),
        "失敗時沒有訊息": (TWO, HTML2.replace("m.textContent='找不到這個工號'", "m.textContent=''"), "情況 wrong-user:點了看不到"),
        "失敗時跑去成功的畫面": (TWO, HTML2.replace("if(c==='wrong-user')", "if(c==='nope')"), "情況 wrong-user:文件說留在這裡"),
        "還沒按就先顯示錯誤": (TWO, HTML2.replace("<p id='m'></p>", "<p id='m'></p><p>找不到這個工號</p>"), "還沒按就看得到"),
        "程式出錯": (DOC, HTML.replace("show()</script>", "show();沒有這個()</script>"), "程式出錯")}
    # 排版:同一個畫面放齊每一種東西,一次弄壞一個。
    LAY = {**DOC, "screens": [{"id": A, "name": "表單", "description": "填單", "tab": "首頁",
        "elements": [{"id": "lst", "type": "List", "spec": "清單"}, {"id": "dlg_ok", "type": "Dialog", "spec": "確認"}],
        "buttons": [btn("btn_no", "取消", effect="清空"), btn("btn_yes", "送出", effect="已送出"), btn("btn_m1", "改名", effect="改名中"), btn("btn_m2", "刪掉", effect="已刪掉"),
                    btn("btn_t1", "首頁", effect="重新整理"), btn("btn_t2", "我的", B)]},
        {"id": B, "name": "確認", "description": "問一次", "elements": [], "buttons": [btn("btn_back", "不要", A), btn("btn_ok", "好的", A)]}]}
    say = lambda t: "onclick=\"msg.textContent='%s'\"" % t
    PRETTY = """<!DOCTYPE html><html><head><meta charset="utf-8"><style>*{box-sizing:border-box}body{margin:0}[data-screen]{display:none}
[data-screen].on{display:flex;flex-direction:column;height:100vh;overflow:hidden;position:relative}button,input{height:44px;flex:none;min-width:44px;border:1px solid #888}
.sc{flex:1;overflow-y:auto}.r{display:flex;gap:8px;justify-content:center}.two{display:grid;grid-template-columns:1fr 1fr;gap:8px}.two input{width:100%%}ul{margin:0;padding:0;list-style:none}
.tabs{display:flex}.tabs button{flex:1}.menu button{display:block}.ov{position:absolute;inset:0;background:#0008;display:flex;align-items:center;justify-content:center}.dlg{background:#fff;padding:16px;width:280px}</style></head><body>
<div data-screen="%s"><h1>表單</h1><p id="msg">還沒動</p><div class="sc" data-part="scroll"><div class="two"><div><input value="甲"></div><div><input value="乙"></div></div>
<ul><li>王小明</li><li>李大華</li><li>陳小美</li></ul><p id="long">一段普通的字</p><div style="height:700px"></div><p>最下面</p></div>
<div class="menu"><button data-id="btn_m1" %s>改名</button><button data-id="btn_m2" %s>刪掉</button></div>
<div class="r" id="row"><button data-id="btn_no" %s>取消</button><button data-id="btn_yes" %s>送出</button></div>
<div class="tabs" data-part="tabs"><button data-part="tab" aria-current="page" data-id="btn_t1" %s><span>首頁</span></button><button data-part="tab" data-id="btn_t2" onclick="go('%s')"><span>我的</span></button></div></div>
<div data-screen="%s"><div class="ov" data-part="overlay"><div class="dlg" role="dialog"><h1>要送出嗎</h1><div class="r" data-part="actions"><button data-id="btn_back" onclick="go('%s')">不要</button><button data-id="btn_ok" onclick="go('%s')">好的</button></div></div></div></div>
<script>function go(i){location.hash=i} function show(){var i=location.hash.slice(1)||'%s';document.querySelectorAll('[data-screen]').forEach(function(e){e.className=e.dataset.screen===i?'on':''})} onhashchange=show;show()</script></body></html>""" % (
        A, say("改名中"), say("已刪掉"), say("清空"), say("已送出"), say("重新整理"), B, B, A, A, A)
    def ugly(a, b): assert a in PRETTY, a; return PRETTY.replace(a, b)
    chip = '<span style="flex:none;width:90px;height:36px">標籤</span>'
    slide = lambda inner: '<div data-part="hscroll" style="display:flex;overflow-x:auto">' + inner + "</div>"
    yes = 'data-id="btn_yes" %s>' % say("已送出")
    lay = {
        "排版都對": (LAY, PRETTY, ""),
        "按鈕沒有置中": (LAY, ugly('class="r" id="row"', 'class="r" id="row" style="justify-content:flex-start"'), "排版:「取消、送出」偏左"),
        "空白佔位的那一排": (LAY, ugly('id="row">', 'id="row"><i style="width:60px"></i>'), "排版:「取消、送出」偏右"),
        "同一排一高一低": (LAY, ugly(yes, yes[:-1] + ' style="margin-top:9px;height:52px">'), "一高一低"),
        "左右兩欄錯開": (LAY, ugly('<div><input value="乙">', '<div><div style="height:12px"></div><input value="乙">'), "左右兩欄第 1 格沒對齊"),
        "選單疊字": (LAY, ugly('data-id="btn_m2"', 'style="margin-top:-20px" data-id="btn_m2"'), "疊在一起"),
        "文字被切掉": (LAY, ugly('<p id="long">一段普通的字</p>', '<p style="width:60px;overflow:hidden;white-space:nowrap">一段比框框還要長很多的字</p>'), "左右被切掉"),
        "清單有一列歪掉": (LAY, ugly("<li>李", '<li style="padding-left:9px">李'), "文字沒跟同一張清單對齊"),
        "按過之後才歪掉": (LAY, ugly(say("已送出"), "onclick=\"msg.textContent='已送出';row.style.justifyContent='flex-end'\""), "按了「送出」之後,排版:「取消、送出」偏右"),
        "跳出小視窗後,按鈕沒置中": (LAY, ugly('data-part="actions"', 'data-part="actions" style="justify-content:flex-end"'), "排版:「不要、好的」偏右"),
        "遮罩沒有蓋滿": (LAY, ugly("inset:0;", "inset:0 0 90px 0;"), "遮罩沒有蓋滿畫面"),
        "手指點不到的小按鈕": (LAY, ugly('data-id="btn_m1"', 'style="height:24px" data-id="btn_m1"'), "只有 24px 高"),
        "亮錯分頁": (LAY, ugly(' aria-current="page"', "").replace('data-id="btn_t2"', 'aria-current="page" data-id="btn_t2"'), "這頁是「首頁」"),
        "用「可以左右滑」躲檢查": (LAY, ugly('class="r" id="row"', 'class="r" id="row" data-part="hscroll" style="justify-content:flex-start"'), "其實不能滑"),
        "標籤列真的可以左右滑,可以": (LAY, ugly('<p id="long">', slide(chip * 8) + '<p id="long">'), ""),
        "一張一張滑的照片,可以": (LAY, ugly('<p id="long">', slide('<span style="flex:none;width:390px;height:320px"><svg width="390" height="320"></svg></span>' * 3) + '<p id="long">'), ""),
        "要左右捲才看得完,又沒有標": (LAY, ugly('<p id="long">', slide(chip * 8).replace(' data-part="hscroll"', "") + '<p id="long">'), "要左右捲才看得完"),
        "寬表格貼名字": (LAY, ugly('<p id="long">', slide("<table><tr>" + "<td style='min-width:100px'>格</td>" * 8 + "</tr></table>") + '<p id="long">'), "裡面卻是表格"),
        "用 div 排成的多列假表格貼名字": (LAY, ugly('<p id="long">', slide(chip * 12).replace("display:flex", "display:grid;grid-template-columns:repeat(6,100px)") + '<p id="long">'), "裡面卻不只一排"),
        "假表格一欄一欄包起來貼名字": (LAY, ugly('<p id="long">', slide(("<div style='flex:none;width:100px'>" + "<p>格</p>" * 4 + "</div>") * 8) + '<p id="long">'), "裡面卻是大塊的東西"),
        "包一層小的、裡面撐大": (LAY, ugly('<p id="long">', slide('<div style="flex:none;width:50px;height:40px"><div style="width:900px;height:200px">一大塊</div></div>' * 2) + '<p id="long">'), "裡面卻是大塊的東西"),
        "小視窗的取消/確定靠左,貼名字躲置中": (LAY, ugly('class="r" data-part="actions"', 'class="r" data-part="actions hscroll" style="justify-content:flex-start;overflow-x:auto"'), "卻是動作按鈕"),
        "同上,連 actions 都不標": (LAY, ugly('class="r" data-part="actions"', 'class="r" data-part="hscroll" style="justify-content:flex-start;overflow-x:auto"'), "卻是動作按鈕"),
        "整個內容區貼名字": (LAY, ugly('data-part="scroll"', 'data-part="scroll hscroll"'), "卻是整個內容區"),
        "用「格狀」躲檢查": (LAY, ugly("<ul>", '<ul data-part="grid">'), "其實不是"),
        "小視窗沒標遮罩": (LAY, ugly(' data-part="overlay"', ""), "量不到"),
        "文件有清單,一個都量不到": (LAY, re.sub(r"<(/?)(ul|li)>", r"<\1div>", PRETTY), "一個都量不到"),
        "畫面沒有填滿": (LAY, ugly("height:100vh", "height:80vh"), "沒有剛好填滿")}
    cases.update(lay)
    only = os.environ.get("ONLY")                                # 改到一半先跑幾個;這樣跑一定不算過
    if only: cases = {k: v for k, v in cases.items() if k in {"好的", "多種結果都對", "排版都對"} | set(only.split("|"))}
    with ThreadPoolExecutor(3) as pool:
        got = dict(zip(cases, pool.map(lambda c: g.click_through(c[0], c[1]), cases.values())))
    check("好的會過,每個畫面一張圖", got["好的"][0] == [] and set(got["好的"][1]) == {A, B}, got["好的"][0])
    if os.environ.get("KEEP_SHOT"): open(os.environ["KEEP_SHOT"], "wb").write(got["好的"][1][A])
    check("失敗的結果也各截一張圖", got["多種結果都對"][0] == [] and set(g.outcome_shots(TWO)) <= set(got["多種結果都對"][1]), got["多種結果都對"][0])
    n = got["排版都對"][2]
    check("排版都對:每一項都真的量到", n and all(n[k] for k in ("center", "list", "current", "dialog", "touch")) and not n["message"], n)
    if os.environ.get("KEEP_LAY"): open(os.environ["KEEP_LAY"], "wb").write(got["排版都對"][1][A])
    for name, (_, _, word) in list(cases.items())[1:]:
        if word: red(name, got[name][0], word)
        else: check(name, got[name][0] == [], got[name][0])

shutil.rmtree(T, ignore_errors=True)
print("\n%d 過,%d 沒過" % (ok, fail)); sys.exit(1 if fail or ok < (104 if browser else 60) or os.environ.get("ONLY") else 0)
