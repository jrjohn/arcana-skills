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
fails = []


class Hub:
    def __init__(self, statuses=GREEN, runs=(), put=None, delete_fails=False, **pr):
        self.pr = {"state": "open", "draft": False, "merged": False, "mergeable": True,
                   "mergeable_state": "clean",
                   "head": {"sha": SHA, "ref": "feat/x", "repo": {"full_name": REPO}}, **pr}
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
