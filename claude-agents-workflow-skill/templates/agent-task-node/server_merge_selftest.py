#!/usr/bin/env python3
"""server_merge 的自驗 —— 跑法:python3 server_merge_selftest.py

守兩件事:
1. AI 說可以合,就真的合得進去,而且用的是 server 的 gh,不是 AI 的唯讀 token(2026-12-22 #1104)。
2. AI 說可以合不代表就合:PR 的狀態、commit、檢查由 server 重讀,少一項都不合。

GitHub 全部是假的:沒認得的呼叫一律丟例外,不會漏到真的 gh。
"""
import importlib.util
import os
import sys

D = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("atn_server", os.path.join(D, "server.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
m.time.sleep = lambda *_: None

REPO, SHA = "jrjohn/arcana-ai-bpm", "a" * 40
URL = "https://github.com/%s/pull/7" % REPO
READY = {"ready": True, "sha": SHA, "reason": "ok", "_usage": {"t": 1}}
GREEN = [{"context": "ci/rust", "state": "success"}, {"context": "ci/angular", "state": "success"}]
MAIN = "c" * 40
MAIN_GREEN = [{"context": "continuous-integration/jenkins/branch", "state": "success"}]
fails = []


class Hub:
    def __init__(self, statuses=GREEN, runs=(), put=None, delete_fails=False, main=(MAIN,), main_lamps=MAIN_GREEN, **pr):
        self.main, self.main_lamps = list(main), main_lamps       # main:每問一次給下一個(最後一個一直給)
        self.pr = {"state": "open", "draft": False, "merged": False, "mergeable": True,
                   "mergeable_state": "clean",
                   "head": {"sha": SHA, "ref": "feat/x", "repo": {"full_name": REPO}},
                   "base": {"ref": "main", "repo": {"default_branch": "main"}}, **pr}
        self.statuses, self.runs, self.put, self.delete_fails = list(statuses), list(runs), put, delete_fails
        self.writes = []

    def __call__(self, args):
        if "-X" in args:
            self.writes.append(args)
            if "PUT" in args:
                if isinstance(self.put, Exception):
                    raise self.put
                return self.put or {"merged": True}
            if self.delete_fails:
                raise RuntimeError("422")
            return None
        path = args[1]
        if path.endswith("/git/ref/heads/main"):
            return {"object": {"sha": self.main.pop(0) if len(self.main) > 1 else self.main[0]}}
        if "/commits/%s/" % MAIN in path:
            return {"statuses": self.main_lamps, "total_count": len(self.main_lamps)}
        if "head_sha=" + MAIN in path:
            return {"workflow_runs": [], "total_count": 0}
        if path == "repos/%s/pulls/7" % REPO:
            return self.pr
        if "/status?" in path:
            return {"statuses": self.statuses, "total_count": len(self.statuses)}
        if "/actions/runs?" in path:
            return {"workflow_runs": self.runs, "total_count": len(self.runs)}
        raise AssertionError("unexpected gh call: %s" % args)


def case(label, want, hub, judged=READY, url=URL, puts=None):
    r = m.server_merge(url, judged, gh=hub)
    n = sum("PUT" in w for w in hub.writes)
    ok = r.get("merged") is want and n == (puts if puts is not None else (1 if want else 0))
    print("  %s %s" % ("✓" if ok else "✗", label))
    if not ok:
        fails.append("%s: %s writes=%s" % (label, r, hub.writes))
    return r


h = Hub()
r = case("全過 → 合", True, h)
if ("sha=" + SHA) not in h.writes[0] or "DELETE" not in h.writes[1] or r.get("_usage") != {"t": 1}:
    fails.append("合併要帶 sha、合完刪分支、保留 _usage: %s %s" % (h.writes, r))
case("分支刪不掉,合併仍算成功", True, Hub(delete_fails=True))
h = Hub(head={"sha": SHA, "ref": "main", "repo": {"full_name": "someone/fork"}})
case("fork 的 PR 合得進去", True, h)
if any("DELETE" in w for w in h.writes):
    fails.append("不可以刪 fork 同名的分支")

case("AI 說不行", False, Hub(), {"ready": False, "sha": SHA, "reason": "x"})
case("AI 沒回 ready", False, Hub(), {"merged": True, "reason": "x"})
case("AI 整個失敗", False, Hub(), None)
case("看不懂的網址", False, Hub(), url="https://github.com/x/y/issues/7")
case("head 被推過新的 commit", False, Hub(head={"sha": "b" * 40, "ref": "x"}))
case("草稿", False, Hub(draft=True))
case("已關閉", False, Hub(state="closed"))
case("有衝突", False, Hub(mergeable=False))
case("GitHub 還沒算出衝突", False, Hub(mergeable=None))
case("UNSTABLE", False, Hub(mergeable_state="unstable"))
case("別人已經合了", True, Hub(state="closed", merged=True), puts=0)
case("一條檢查都沒有", False, Hub(statuses=[]))
case("少一條該來的檢查", False, Hub(statuses=GREEN[:1]))
case("檢查紅燈", False, Hub(statuses=GREEN + [{"context": "ci/deps", "state": "failure"}]))
case("檢查還在跑", False, Hub(statuses=GREEN + [{"context": "ci/deps", "state": "pending"}]))
case("Actions 紅燈", False, Hub(runs=[{"workflow_id": 1, "run_number": 1, "status": "completed", "conclusion": "failure"}]))
case("GitHub 拒絕合併", False, Hub(put=RuntimeError("409")), puts=1)

# 主線最新那一版沒綠就不合,而且要排隊(不是 PR 的錯)。
J = "continuous-integration/jenkins/branch"
def waits(label, hub, puts=0):
    r = case(label, False, hub, puts=puts)
    if r.get("waitBase") != "main":
        fails.append(label + ":沒有說要排隊 " + str(r))
waits("主線還在測", Hub(main_lamps=[{"context": J, "state": "pending"}]))
waits("主線紅", Hub(main_lamps=[{"context": J, "state": "error"}]))
waits("主線一盞燈都沒有", Hub(main_lamps=[]))
waits("檢查完到合併之間主線變了", Hub(main=(MAIN, "d" * 40)))
side = {"base": {"ref": "feat/x", "repo": {"default_branch": "main"}}}
case("合進別人的分支:不看主線", True, Hub(main_lamps=[], **side), puts=1)
if m._main_first(URL, Hub(main_lamps=[], **side)) is not None:
    fails.append("合進別人的分支,不該排隊等主線")
waits("名字叫修正、分支叫 fix,但合進主線 → 還是要看主線", Hub(main_lamps=[], title="fix: 修正別人的分支", head={"sha": SHA, "ref": "fix/feat-x", "repo": {"full_name": REPO}}))
case("讀不到要合進哪個分支", False, Hub(base={}), puts=0)
case("讀不到哪個是主線", False, Hub(base={"ref": "feat/x"}), puts=0)
if "waitBase" in m.server_merge(URL, READY, gh=Hub(draft=True)):
    fails.append("草稿是 PR 自己的事,不該排隊")
# 叫 AI 以前先看主線;排不進名單要說出來。
if m._main_first(URL, Hub()) is not None or (m._main_first(URL, Hub(main_lamps=[])) or {}).get("waitBase") != "main" or m._main_first(URL, Hub(state="closed")) is not None:
    fails.append("_main_first 判錯")
# 草稿:不叫 AI、留在名單(轉正式才送由 main_lamp_selftest 考)。關掉的草稿、讀不到是不是草稿的,不可以留。
for label, want, hub in [("草稿", "main", Hub(draft=True)), ("草稿,主線又是紅的", "main", Hub(draft=True, main_lamps=[{"context": J, "state": "error"}])),
                         ("草稿,合進別人的分支", "feat/x", Hub(draft=True, **side)), ("關掉的草稿", None, Hub(draft=True, state="closed")), ("沒說是不是草稿", None, Hub(draft=None))]:
    if (m._main_first(URL, hub) or {}).get("waitBase") != want or hub.writes:
        fails.append("送來的是%s:該排在 %s" % (label, want))
# 燈還沒亮完就送來:等,不叫 AI。有紅的、只差要人看的那一盞,都不是這一種。
late = {"context": "continuous-integration/jenkins/pr-merge", "state": "pending"}
for label, want, extra in [("還有一盞沒亮完", True, [late]), ("都亮了", False, []), ("有一盞是紅的", False, [late, {"context": "x", "state": "failure"}]), ("只差要人看的", False, [{"context": "manager-review", "state": "pending"}])]:
    r = m._main_first(URL, Hub(statuses=GREEN + extra)) or {}
    if bool(r.get("waitRetry")) is not want or "waitBase" in r:
        fails.append("送來時%s:%s" % (label, r))
class Q:
    got = []
    def finish(self, *a): self.got.append(a); return True
real_q, m._main_queue = m._main_queue, Q
res = {"merged": False, "reason": "x", "waitBase": "main"}; m._merge_wait({"prUrl": URL}, res)
if Q.got != [(URL, "main", "x", "", False, None)] or "waitBase" in res:
    fails.append("沒有排進名單:%s %s" % (Q.got, res))
def broken(): raise OSError("disk")
m._main_queue = broken; res = {"merged": False, "reason": "x", "waitBase": "main"}; m._merge_wait({"prUrl": URL}, res)
if "沒有排進" not in res["reason"]:
    fails.append("排不進名單卻沒說")
m._main_queue = real_q
# 哪些是暫時的(再試),哪些是真的不行(移走)。
def kind(label, retry, hub, judged=READY):
    r = m.server_merge(URL, judged, gh=hub)
    if r["merged"] or bool(r.get("waitRetry")) is not retry or "waitBase" in r:
        fails.append("%s:應該%s %s" % (label, "再試" if retry else "移走", r))
def dead(*a): raise RuntimeError("HTTP 502")
kind("GitHub 讀不到", True, dead); kind("還沒算好有沒有衝突", True, Hub(mergeable=None)); kind("按下去失敗", True, Hub(put=RuntimeError("409")))
kind("還有燈在等", True, Hub(statuses=GREEN + [{"context": "x", "state": "pending"}])); kind("AI 沒有回答", True, Hub(), {}); kind("AI 看的不是最新版", True, Hub(), dict(READY, sha="b" * 40))
kind("紅燈", False, Hub(statuses=GREEN + [{"context": "x", "state": "failure"}])); kind("草稿", False, Hub(draft=True)); kind("有衝突", False, Hub(mergeable=False)); kind("AI 說不行", False, Hub(), {"ready": False, "sha": SHA})

# 舊考題被動過:要有人看過(manager-review 的燈綠了)才合。算不出來也不合。
real, LAMP = m._exam_review, [{"context": "manager-review", "state": "success"}]
def boom(*_): raise RuntimeError("clone 失敗")
for label, want, touched, statuses in [
        ("沒動到舊考題", True, lambda *_: [], GREEN), ("動到舊考題、沒人看過", False, lambda *_: ["t.rs:3 舊的行刪掉或改掉"], GREEN),
        ("動到舊考題、燈還在等人", False, lambda *_: ["t.rs:3 舊的行刪掉或改掉"], GREEN + [dict(LAMP[0], state="pending")]),
        ("動到舊考題、看過了", True, lambda *_: ["t.rs:3 舊的行刪掉或改掉"], GREEN + LAMP), ("算不出來", False, boom, GREEN)]:
    m._exam_review = touched
    r = case(label, want, Hub(statuses=statuses))
    if (r.get("waitPerson") == ["manager-review", SHA]) is not (label.startswith("動到") and not want) or label.startswith("動到") and r.get("waitRetry"):
        fails.append("%s:要留在名單等人看,不算失敗 %s" % (label, r))
# 整條走一次:沒燈 → 不合、還在名單;燈綠 → 定時那一邊自己再送,這次合。
import tempfile as _tf
m._exam_review = lambda *_: ["t.rs:3 舊的行刪掉或改掉"]; path, again = os.path.join(_tf.mkdtemp(), "q.json"), []
def ask(ctx):
    def gh(a):
        assert a[1] == "graphql", a
        return {"data": {"r0": {"defaultBranchRef": {"name": "main"}, "b0": {"target": {"oid": MAIN, "status": {"contexts": [{"context": J, "state": "SUCCESS"}]}}},
                                "p0": {"state": "OPEN", "isDraft": False, "title": "x", "baseRefName": "main", "headRefOid": SHA, "labels": {"nodes": []},
                                       "commits": {"nodes": [{"commit": {"status": {"state": "SUCCESS", "contexts": ctx}}}]}}}}}
    return gh
queue = lambda ctx=(): m.main_lamp.Queue(path, ask([{"context": c, "state": "SUCCESS"} for c in ctx]), lambda u, e: again.append(u), lambda *_: fails.append("等人看卻寄信"), say=lambda *_: None)
real_state, m.main_lamp.main_state = m.main_lamp.main_state, lambda *_: (MAIN, "green", "")
m._main_queue = queue; res = m.server_merge(URL, READY, gh=Hub()); m._merge_wait({"prUrl": URL}, res); queue().tick(); early = (res["merged"], URL in queue().load()["prs"], list(again))
queue(["manager-review"]).tick(); m.main_lamp.main_state = real_state
res = m.server_merge(URL, READY, gh=Hub(statuses=GREEN + LAMP)); m._merge_wait({"prUrl": URL}, res)
if early != (False, True, []) or again != [URL] or not res["merged"] or queue().load()["prs"]:
    fails.append("等人看整條走一次:%s %s %s" % (early, again, res))
m._main_queue = real_q
m._exam_review = real
if m._exam_review(REPO, "main", SHA) != []:
    fails.append("平台自己的 repo 不該走這條")

# 專案名單:寫好的兩個用途都要拿到;沒寫、寫錯要叫人,不可以靜靜沒作用。
def lamp(value):
    got, mails, os.environ["MAIN_LAMP_REPOS"] = {}, [], value
    keep = m.threading.Thread, m._main_alarm, m._main_queue
    m.threading.Thread = lambda target, args, **k: type("T", (), {"start": lambda s: got.update(seed=args[1], watch=args[2])})()
    m._main_alarm, m._main_queue = lambda s, b: mails.append(b), lambda: None
    try: m._lamp_start()
    finally: m.threading.Thread, m._main_alarm, m._main_queue = keep; del os.environ["MAIN_LAMP_REPOS"]
    return got, mails
for label, value, repos, mail in [("兩個專案", "o/a, o/b", ["o/a", "o/b"], 0), ("沒寫", "", [], 1), ("寫錯一個:對的照看、叫人", "o/a,oops", ["o/a"], 1)]:
    got, mails = lamp(value)
    if got != {"seed": repos, "watch": [(r, "main") for r in repos]} or len(mails) != mail:
        fails.append("專案名單 %s:%s %s" % (label, got, mails))

# 提示與合約不能再叫 AI 自己合。
p = m.prompt_merge({"prUrl": URL})
if "Merge with:" in p or "DO NOT MERGE IT YOURSELF" not in p:
    fails.append("prompt_merge 還在叫 AI 自己合")
if set(m.SCHEMAS["merge"]["required"]) != {"ready", "sha", "reason"}:
    fails.append("merge 的 schema 沒有要求 ready/sha/reason")

for f in fails:
    print("  ✗", f)
print("server_merge selftest: %s" % ("FAIL %d" % len(fails) if fails else "ok"))
sys.exit(1 if fails else 0)
