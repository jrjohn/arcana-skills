#!/usr/bin/env python3
"""設計器「發佈」一律開草稿 PR(B1,2026-12-06)—— 跑法:python3 publish_draft_selftest.py

事件:模擬走查在設計器按「發佈」→ 開出 #1067,不是草稿;BPMN codegen 43 秒就綠。
merge-flow 合併任何「非草稿 + CI 全綠」的 PR,所以那張 PR 沒有任何人看過就會上線。

這支真的走一遍 publish_flow(git / gh 換成假的,不打網路),檢查:
  1. 新發佈:`gh pr create` 帶 --draft,PR 說明不再寫「Do not auto-merge without the green gate」
  2. 再發佈、PR 還開著且已被轉成 ready:**推之前**先 `gh pr ready --undo`,不再開第二張,回原 PR 網址
  3. 再發佈、PR 還是草稿:照推,不開第二張,不去動它
  4. 查不到有沒有開著的 PR:不推(查不到不等於沒有)
  5. 轉不回草稿:不推
對照組兩種:
  · 內建:把 server.py 的 `--draft` 拿掉另存一份再跑一次,第 1 條必須抓得到(閘不是擺設)。
  · SERVER_PY 指向修之前那份 server.py:應該紅。
"""
import importlib.util, json, os, sys, tempfile

D = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, D)
os.environ.setdefault("STUB", "")
SRV = os.environ.get("SERVER_PY", os.path.join(D, "server.py"))

ok = fail = 0
def check(label, cond):
    global ok, fail
    if cond: ok += 1; print("  ✓", label)
    else:    fail += 1; print("  ✗", label)


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


BPMN = """<?xml version="1.0" encoding="UTF-8"?>
<bpmn2:definitions xmlns:bpmn2="http://www.omg.org/spec/BPMN/20100524/MODEL" id="_d">
  <bpmn2:process id="selftest-flow" name="Selftest" isExecutable="true">
    <bpmn2:property id="requester" name="requester"/>
    <bpmn2:startEvent id="start"/>
  </bpmn2:process>
</bpmn2:definitions>"""
OLD_PR = "https://github.com/jrjohn/arcana-ai-bpm/pull/1067"
NEW_PR = "https://github.com/jrjohn/arcana-ai-bpm/pull/9999"


class R:
    def __init__(self, rc=0, out="", err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


def publish(mod, open_prs="[]", list_rc=0, undo_rc=0):
    """跑一次 publish_flow;回 (結果, 依序的指令清單)。open_prs = `gh pr list` 的 stdout。"""
    calls = []
    real = mod.subprocess.run

    def fake(cmd, *a, **k):
        c = list(cmd) if isinstance(cmd, (list, tuple)) else [str(cmd)]
        calls.append(c)
        if c[:2] == ["git", "clone"]:
            os.makedirs(c[-1], exist_ok=True)
            return R()
        if c[:1] == ["git"]:
            return R()
        if c[:3] == ["gh", "pr", "list"]:
            return R(list_rc, open_prs if list_rc == 0 else "", "boom" if list_rc else "")
        if c[:3] == ["gh", "pr", "ready"]:
            return R(undo_rc, "", "cannot convert" if undo_rc else "")
        if c[:3] == ["gh", "pr", "create"]:
            return R(0, NEW_PR + "\n")
        return R(97, "", "unexpected command in selftest: %r" % c)

    mod.subprocess.run = fake
    try:
        res = mod.publish_flow({"processId": "selftest-flow", "bpmnXml": BPMN})
    finally:
        mod.subprocess.run = real
    return res, calls


def find(calls, *prefix):
    return [i for i, c in enumerate(calls) if c[:len(prefix)] == list(prefix)]


def pushes(calls):
    return [i for i, c in enumerate(calls) if c[:1] == ["git"] and "push" in c]


def create_argv(calls):
    idx = find(calls, "gh", "pr", "create")
    return calls[idx[0]] if idx else []


def body_of(argv):
    return argv[argv.index("--body") + 1] if "--body" in argv else ""


m = load(SRV, "atn_server")
print("  server.py:", SRV)

print("\n1. 新發佈 → 草稿 PR")
res, calls = publish(m)
argv = create_argv(calls)
check("有開 PR(gh pr create 被呼叫一次)", len(find(calls, "gh", "pr", "create")) == 1)
check("gh pr create 帶 --draft", "--draft" in argv)
check("PR 說明不再寫「Do not auto-merge without the green gate」",
      "Do not auto-merge without the green gate" not in body_of(argv))
check("PR 說明說清楚是草稿、管理者合併才上線", "DRAFT" in body_of(argv) and "管理者" in body_of(argv))
check("回傳 prUrl 是新 PR、draft=True", res.get("prUrl") == NEW_PR and res.get("draft") is True)

print("\n2. 再發佈:PR 還開著、已被轉成 ready → 推之前先轉回草稿")
res, calls = publish(m, open_prs=json.dumps([{"url": OLD_PR, "isDraft": False}]))
undo = [i for i in find(calls, "gh", "pr", "ready") if "--undo" in calls[i] and OLD_PR in calls[i]]
p = pushes(calls)
check("對原 PR 跑了 gh pr ready --undo", len(undo) == 1)
check("轉回草稿發生在 push 之前", bool(undo) and bool(p) and undo[0] < p[0])
check("不開第二張 PR", not find(calls, "gh", "pr", "create"))
check("回原 PR 網址、prReused=True、不是錯誤",
      res.get("prUrl") == OLD_PR and res.get("prReused") is True and "error" not in res)

print("\n3. 再發佈:PR 還是草稿 → 照推,不動它、不開第二張")
res, calls = publish(m, open_prs=json.dumps([{"url": OLD_PR, "isDraft": True}]))
check("沒有呼叫 gh pr ready", not find(calls, "gh", "pr", "ready"))
check("有推", len(pushes(calls)) == 1)
check("不開第二張 PR", not find(calls, "gh", "pr", "create"))
check("回原 PR 網址", res.get("prUrl") == OLD_PR and "error" not in res)

print("\n4. 查不到有沒有開著的 PR → 不推")
res, calls = publish(m, list_rc=1)
check("回錯誤", "error" in res)
check("沒有推", not pushes(calls))
check("沒有開 PR", not find(calls, "gh", "pr", "create"))

print("\n5. 開著的 ready PR 轉不回草稿 → 不推")
res, calls = publish(m, open_prs=json.dumps([{"url": OLD_PR, "isDraft": False}]), undo_rc=1)
check("回錯誤", "error" in res)
check("沒有推", not pushes(calls))

if "SERVER_PY" not in os.environ:
    print("\n對照組:把 server.py 的 --draft 拿掉,第 1 條必須抓得到")
    src = open(SRV, encoding="utf-8").read()
    needle = '["gh", "pr", "create", "-R", PUBLISH_REPO, "--draft",'
    n = src.count(needle)
    check("找得到要拿掉的那一處(恰好一處;找不到就是對照組沒做成,不是通過)", n == 1)
    if n == 1:
        tmp = tempfile.NamedTemporaryFile("w", suffix="_nodraft_server.py", delete=False, encoding="utf-8")
        tmp.write(src.replace(needle, '["gh", "pr", "create", "-R", PUBLISH_REPO,'))
        tmp.close()
        try:
            mutant = load(tmp.name, "atn_server_nodraft")
            _, mcalls = publish(mutant)
            margv = create_argv(mcalls)
            check("對照:沒有 --draft 的版本仍有開 PR(比較的是同一條路)", bool(margv))
            check("對照:沒有 --draft 的版本會被第 1 條判紅", "--draft" not in margv)
        finally:
            os.unlink(tmp.name)

print("\n  %d 過 / %d 不過" % (ok, fail))
sys.exit(1 if fail else 0)
