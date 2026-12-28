#!/usr/bin/env python3
"""implement 撞到時限時,寫到一半的程式要留得住,而且不能被當成交件。跑法:python3 implement_rescue_selftest.py

真的 git(本機裸倉庫當 GitHub)、真的被時限停掉的子行程;只有 claude 與 gh 是替身。
沒列到的 gh 指令一律失敗並記下來,不會碰到真的 GitHub。
"""
import importlib.util, json, os, shutil, subprocess, sys, tempfile, time
D = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, D)
T = tempfile.mkdtemp(); BIN = os.path.join(T, "bin"); os.makedirs(BIN)
HUB, GHLOG = os.path.join(T, "hub.git"), os.path.join(T, "gh.log")
def tool(name, body):
    p = os.path.join(BIN, name); open(p, "w").write("#!/bin/sh\n" + body); os.chmod(p, 0o755)
tool("gh", 'printf "%s\\n" "$*" | tr "\\n" " " >> ' + GHLOG + '; echo >> ' + GHLOG + '\n'
     '[ -e ' + T + '/gh-broken ] && { echo "boom https://github.com/x/y/pull/99" >&2; exit 1; }\n'
     'case "$1 $2" in "pr create") echo https://github.com/x/y/pull/41;; *) exit 1;; esac\n')
os.environ.update(PATH=BIN + ":" + os.environ["PATH"], GH_TOKEN="dummy", GIT_CONFIG_GLOBAL="/dev/null",
                  CONSOLE_DIR=os.path.join(T, "console"))
spec = importlib.util.spec_from_file_location("atn_server", os.path.join(D, "server.py")); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
ok = fail = 0
def check(l, c, more=""):
    global ok, fail
    if c: ok += 1; print("  ✓", l)
    else: fail += 1; print("  ✗", l, more)
def git(*a, cwd=None): return subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()

seed = os.path.join(T, "seed"); git("init", "-q", "-b", "main", seed); open(seed + "/a.txt", "w").write("a\n")
git("add", "-A", cwd=seed); git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init", cwd=seed)
git("clone", "-q", "--bare", seed, HUB)

WS = os.path.join(T, "ws")
m.WALL_ON = False
m.CLAUDE = os.path.join(BIN, "claude")
m._gh_url = lambda repo: HUB
m._implement_refusal = lambda repo, base: None
m._ensure_checkout = lambda payload: os.path.join(WS, "repo")
m._workspace = lambda payload: WS
m._instance_claude_config = lambda piid: None
m._ensure_claude_config = lambda *a, **k: None
m._selftest_gaps = lambda wd: set()
m._refuse_if_instance_gone = lambda payload, action, query=None: GONE
GONE = None

def run(claude, **extra):
    shutil.rmtree(WS, ignore_errors=True); os.makedirs(WS)
    open(GHLOG, "w").close(); tool("claude", claude)
    t = time.time()
    r = m.implement_flow({"repo": "x/y", "base": "main", "slug": "demo", "prompt": "做", "_piid": "cee6eb2b-d3b6",
                          "_node": "implement", "wall": 2, **extra})
    return r, time.time() - t, open(GHLOG).read()
WRITES = "cat >/dev/null\nmkdir -p src; echo hello > src/new.rs; echo b >> a.txt\n"

print("\n════ 撞到時限(2 秒):寫好的要留住 ════")
r, took, gh = run(WRITES + "exec sleep 60\n")
saved = r.get("rescued") or {}
check("真的是時限停掉的,不是等它自己做完", took < 30, took)
check("這一關仍然是失敗,而且說得出是時限", "時限" in str(r.get("error")), r)
check("走的是正式環境那條路(有寫對話紀錄)", os.listdir(os.path.join(T, "console")) != [])
check("有存起來", saved.get("saved") is True, r)
wip = saved.get("wipBranch") or "?"
check("遠端那條分支真的有寫到一半的檔", "hello" in subprocess.run(["git", "-C", HUB, "show", wip + ":src/new.rs"], capture_output=True, text=True).stdout)
check("遠端也有改到的舊檔", subprocess.run(["git", "-C", HUB, "show", wip + ":a.txt"], capture_output=True, text=True).stdout == "a\nb\n")
check("檔案數對得上", saved.get("files") == 2, saved)
check("沒有碰 feat/ 分支與 main", git("-C", HUB, "for-each-ref", "--format=%(refname:short)").split() == ["main", wip])
check("開的是草稿,標題寫未完成、未驗證", "--draft" in gh and "[未完成、未驗證] demo" in gh, gh)
check("說明寫了不可以合併", "不可以合併" in gh)
check("記下草稿編號", saved.get("draftPr") == 41, saved)

print("\n════ 不能被當成交件 ════")
text = json.dumps(r, ensure_ascii=False)
check("回傳裡沒有任何 PR 網址(Test、PM、合併都靠它找)", not m._PR_URL_RE.search(text), text)
check("上層沒有 prUrl、branch、pushed", not {"prUrl", "branch", "pushed"} & set(r), r)
check("Test 關解析出來是「沒有 PR、沒有分支」", m._pr_url_and_branch({"prUrl": text}) == ("", ""))

print("\n════ 其他情況 ════")
r, _, gh = run("cat >/dev/null\nexec sleep 60\n")
check("什麼都沒寫 → 不開分支、不開 PR", r["rescued"]["saved"] is False and "沒有寫" in r["rescued"]["reason"] and "pr create" not in gh, r)
r, _, _ = run(WRITES + "git add -A; git -c user.name=a -c user.email=a@a commit -qm mine; git fetch -q origin main; exec sleep 60\n")
check("AI 自己提交過、又 fetch 過 → 一樣留得住", r["rescued"].get("saved") is True and r["rescued"]["files"] == 2, r)
r, _, _ = run(WRITES + "echo oops >&2; exit 3\n")
check("不是時限、是 claude 自己掛掉 → 也留得住,錯誤照原樣", r["rescued"].get("saved") is True and "claude exit 3" in r["error"], r)
open(T + "/gh-broken", "w").close(); r, _, _ = run(WRITES + "exec sleep 60\n"); os.remove(T + "/gh-broken")
check("PR 開不成 → 分支還在,錯誤訊息裡的網址也遮掉", r["rescued"].get("saved") is True and r["rescued"].get("draftPrError") and not m._PR_URL_RE.search(json.dumps(r)), r)
GONE = {"error": "instance gone"}; r, _, gh = run(WRITES + "exec sleep 60\n"); GONE = None
check("流程已經被中止 → 不推,並說原因", r["rescued"]["saved"] is False and "pr create" not in gh, r)
hub2 = HUB; m._gh_url = lambda repo: T + "/nowhere.git"; r, _, _ = run(WRITES); m._gh_url = lambda repo: hub2
check("連工作目錄都沒準備好 → 原本的錯誤照報", "clone failed" in r["error"], r)

shutil.rmtree(T, ignore_errors=True)
print("\n%d 過,%d 沒過" % (ok, fail)); sys.exit(1 if fail or ok < 20 else 0)
