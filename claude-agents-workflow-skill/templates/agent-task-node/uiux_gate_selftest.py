#!/usr/bin/env python3
"""UI/UX 關:文件、prototype、截圖要到齊而且對得上。跑法:python3 uiux_gate_selftest.py

好例子要過、壞例子要紅。瀏覽器那一段真的開瀏覽器點(要 docker 與 aaf-test-runner:local);
沒有就把跳過了什麼印出來。CI 沒有那個映像,所以改這兩個檔的人要在本機跑一次。
"""
import copy, importlib.util, json, os, shutil, subprocess, sys, tempfile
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
HTML = """<!DOCTYPE html><html><head><meta charset="utf-8"><style>[data-screen],[data-system]{display:none}.on{display:block}</style></head><body>
<div data-screen="%s"><h1>登入</h1><input id="pw" type="password" value="123"><button data-id="btn_login" onclick="go('%s')">登入</button>
<button data-id="btn_apple" onclick="document.querySelector('[data-system]').className='on'">用 Apple 登入</button>
<button data-id="btn_show" onclick="pw.type='text'">顯示密碼</button></div>
<div data-screen="%s"><h1>聊天清單</h1><p>王小明:早安</p><button data-id="btn_logout" onclick="go('%s')">登出</button></div>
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
check("從通知進來的畫面,寫了 entry 就可以", g.doc_problems(doc(lambda d: (d["screens"][0]["buttons"][0].update(to="", effect="變色"), d["screens"][1].update(entry="點通知")))) == [])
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
red("前後接不起來", W(lambda w: w["events"].pop(3)), "接不起來")

print("\n════ 流程:缺一樣就補一次,還缺就停 ════")
WS, PI = os.path.join(T, "ws"), {"_piid": "iid-ui", "_node": "uiux", "prompt": "設計", "data": {"slug": "feat-x"}}
STORE = m._uiux_store("iid-ui")
m._ensure_checkout = lambda payload: WS
CALLS, real_click = [], g.click_through
def flow(*rounds, click=lambda s, h: ([], {x["id"]: b"\x89PNG" for x in s["screens"]})):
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
r = flow((DOC, HTML), click=lambda s, h: (["瀏覽器沒跑成"], {}))
check("瀏覽器沒跑成 → 不算過", r.get("ran") is False, r)
r = flow((DOC, HTML))
check("一次就好 → 只叫一次", r.get("screens") and len(CALLS) == 1, r)

print("\n════ 寫程式之前 ════")
IMP = {"_piid": "iid-ui", "data": {"slug": "feat-x", "uiuxSpec": json.dumps(DOC)[:200], "sdd": json.dumps({"approach": "照規格"})}}
wd = os.path.join(T, "impl"); os.makedirs(wd)
files, why = m._place_uiux(wd, "feat-x", IMP)
check("UIUX.md、prototype、每個畫面一張截圖都放好了", not why and len(files) == 4 and all(os.path.isfile(os.path.join(wd, f)) for f in files), (files, why))
sdd = open(os.path.join(wd, "docs/specs/feat-x/SDD.md")).read()
check("SDD.md 有元件表、Button Navigation,並引用截圖", all(x in sdd for x in ("txt_user", "| btn_login | 登入 | Button | %s |" % B, "![%s](images/phone/%s.png)" % (A, A), "系統畫面:Apple 登入")), sdd[-900:])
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
G("clone", "-q", hub, os.path.join(T, "s2")); open(os.path.join(T, "s2/.gitignore"), "w").write("*.png\n")
G("add", "-A", cwd=T + "/s2"); G("commit", "-qm", "ig", cwd=T + "/s2"); G("push", "-q", "origin", "main", cwd=T + "/s2")
r = m.implement_flow(dict(job, dry_run=True))
check("壞例子要紅:截圖沒進 PR(被 .gitignore 擋掉)", "PR 裡少了畫面文件" in str(r.get("error")), r)

print("\n════ 瀏覽器真的點 ════")
if subprocess.run(["docker", "image", "inspect", "aaf-test-runner:local"], capture_output=True).returncode != 0:
    print("  notRun: 沒有 docker 或 aaf-test-runner:local,這一段沒有驗")
else:
    from concurrent.futures import ThreadPoolExecutor
    cases = {
        "好的": (DOC, HTML, ""),
        "文件有、prototype 少一個畫面": (DOC, HTML.replace('data-screen="%s"' % B, 'data-x="1"'), "prototype 打不開"),
        "死按鈕": (DOC, HTML.replace("onclick=\"pw.type='text'\"", ""), "點了沒有反應"),
        "按鈕去錯地方": (DOC, HTML.replace("onclick=\"go('%s')\">登入" % B, "onclick=\"go('%s')\">登入" % A), "點了卻在"),
        "按鈕被蓋住": (DOC, HTML.replace("<h1>登入", "<div style='position:fixed;inset:0;z-index:9'></div><h1>登入"), "點不到"),
        "執行時才載入外部網址": (DOC, HTML.replace("show()</script>", "show();new Image().src='ht'+'tps://cdn.example/x.png'</script>"), "載入外部網址"),
        "清單外的按鈕": (DOC, HTML.replace("<p>王", "<button>刪除</button><p>王"), "文件沒有寫它去哪裡"),
        "系統畫面沒有出現": (DOC, HTML.replace(".className='on'", ".className=''"), "沒有出現系統畫面"),
        "按鈕文字不一樣": (DOC, HTML.replace(">登出<", ">離開<"), "prototype 寫的是"),
        "程式出錯": (DOC, HTML.replace("show()</script>", "show();沒有這個()</script>"), "程式出錯")}
    with ThreadPoolExecutor(3) as pool:
        got = dict(zip(cases, pool.map(lambda c: g.click_through(c[0], c[1]), cases.values())))
    check("好的會過,每個畫面一張圖", got["好的"][0] == [] and set(got["好的"][1]) == {A, B}, got["好的"][0])
    if os.environ.get("KEEP_SHOT"): open(os.environ["KEEP_SHOT"], "wb").write(got["好的"][1][A])
    for name, (_, _, word) in list(cases.items())[1:]: red(name, got[name][0], word)

shutil.rmtree(T, ignore_errors=True)
print("\n%d 過,%d 沒過" % (ok, fail)); sys.exit(1 if fail or ok < 34 else 0)
