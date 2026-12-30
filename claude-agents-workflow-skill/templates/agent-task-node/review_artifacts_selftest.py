#!/usr/bin/env python3
"""測試報告 / PM 評審 / UI 原型進版控的自驗 —— 跑法:python3 review_artifacts_selftest.py

守三件事:
1. 合併前加的那個 commit 只准有兩份報告,而且只接在「PM 說 GO 的那個 commit」後面;
   任何一點對不上就照原本的 commit 合併,不碰分支。
2. 沒跑的閘寫「沒跑」、沒驗到的面向寫「沒驗到」,不寫成 0 個失敗或不過。
3. 原型只收得下自給自足的 HTML。

GitHub 全部是假的:沒認得的呼叫一律丟例外,不會漏到真的 gh。
"""
import importlib.util
import json
import os
import sys
import tempfile

D = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp()
os.environ["CONSOLE_DIR"] = os.path.join(TMP, "console")
spec = importlib.util.spec_from_file_location("atn_server", os.path.join(D, "server.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
m.time.sleep = lambda *_: None

REPO, SHA, NEW = "jrjohn/arcana-ai-bpm", "a" * 40, "c" * 40
URL = "https://github.com/%s/pull/7" % REPO
fails = []


def check(label, ok, got=""):
    print("  %s %s" % ("✓" if ok else "✗", label))
    if not ok:
        fails.append("%s: %s" % (label, str(got)[:400]))


REPORT = {"allPass": False, "passed": 3, "total": 3, "prCi": {"sha": SHA, "verdict": "green"},
          "scenarioRan": False, "scenarioFail": 0, "scenarioTotal": 9, "bpmnRan": True, "bpmnFail": 2, "bpmnChecked": 42,
          "blockingReasons": [{"gate": "bpmn", "note": "a|b\nc"}]}
GO = {"verdict": "GO", "feedback": "可以出貨", "dimensions": [
    {"name": "goal-fit", "pass": True}, {"name": "usability", "pass": None, "note": "沒畫面"}, {"name": "schedule", "pass": False}]}


def payload(**kw):
    # 流程變數是 JSON 字串,不是物件 —— 照節點真正收到的樣子餵。
    return {"prUrl": URL, "slug": "feat-x", "_piid": "iid-1", "testReport": json.dumps(REPORT), **kw}


# ── 內容 ──
t = m._test_report_markdown("feat-x", json.dumps({"testReport": json.dumps(REPORT)}), payload())
check("報告包兩層字串也解得開", "3 / 3 通過" in t and "`%s`" % SHA in t, t)
check("沒跑的閘寫沒跑,不寫 0 個失敗", "| 情境庫 | 沒跑 | — | — |" in t and "| 流程圖檢查 | 有 | 2 | 42 |" in t, t)
check("報告沒記的閘不裝成有跑", "| 旅程 | 報告沒有記 | — | — |" in t, t)
check("表格裡的直線與換行不會弄破表格", "a\\|b c" in t, t)
p = m._pm_review_markdown("feat-x", json.dumps(GO), payload(), SHA)
check("沒驗到不算不過", "| usability | 沒驗到 | 沒畫面 |" in p and "| schedule | 不過 |" in p, p)
check("轉 Word 要的「文件資訊」兩份都有", "## 文件資訊" in t and "## 文件資訊" in p)
check("空的不產出空殼", m._test_report_markdown("x", "", {}) == "" and m._pm_review_markdown("x", "null", {}, "") == "")


# ── 合併前加報告 ──
class Hub:
    def __init__(self, changed=None, status="ahead", ahead=1, same_tree=False, boom=None, merge=None):
        self.changed = changed if changed is not None else [
            "docs/specs/feat-x/TEST-REPORT.md", "docs/specs/feat-x/PM-REVIEW.md"]
        self.status, self.ahead, self.same_tree, self.boom, self.merge = status, ahead, same_tree, boom, merge
        self.calls, self.head = [], SHA

    def __call__(self, a):
        path = a[a.index("-X") + 2] if "-X" in a else a[1]
        self.calls.append((a[a.index("-X") + 1] if "-X" in a else "GET", path, a))
        if self.boom and self.boom in path:
            raise RuntimeError("422")
        if path.endswith("/git/commits/" + SHA):
            return {"tree": {"sha": "t0"}}
        if path.endswith("/git/trees"):
            return {"sha": "t0" if self.same_tree else "t1"}
        if path.endswith("/git/commits"):
            return {"sha": NEW}
        if "/compare/" in path:
            return {"status": self.status, "ahead_by": self.ahead, "files": [{"filename": f} for f in self.changed]}
        if "/git/refs/heads/" in path:
            if "PATCH" in a:
                self.head = NEW
            return {}
        if path.endswith("/pulls/7"):
            return {"html_url": URL, "state": "open", "draft": False, "merged": False, "mergeable": True, "mergeable_state": "clean",
                    "head": {"sha": self.head, "ref": "feat/x", "repo": {"full_name": REPO}}, "base": {"ref": "main", "repo": {"default_branch": "main"}}}
        if path.endswith("/pulls/7/merge"):
            return self.merge or {"merged": True}
        if path.endswith("/git/ref/heads/main"):
            return {"object": {"sha": "e" * 40}}
        if "/commits/" + "e" * 40 in path:
            return {"statuses": [{"context": "continuous-integration/jenkins/branch", "state": "success"}], "total_count": 1}
        if "/status?" in path:
            s = [{"context": c, "state": "success"} for c in ("ci/rust", "ci/angular")]
            return {"statuses": s, "total_count": 2}
        if "/actions/runs?" in path:
            return {"workflow_runs": [], "total_count": 0}
        raise AssertionError("unexpected gh call: %s" % a)

    def merged_sha(self):
        return next((x[4:] for v, pth, a in self.calls if pth.endswith("/merge") for x in a if x.startswith("sha=")), None)


READY = {"ready": True, "sha": SHA, "reason": "ok"}


def merge_case(label, want_sha, hub, stash=GO, **pl):
    f = os.path.join(m._review_dir(), m._pr_key(URL) + ".json")
    if os.path.exists(f):
        os.unlink(f)
    if stash:
        m.stash_review_docs(payload(**pl), stash)
    r = m.server_merge(URL, READY, gh=hub)
    moved = hub.head == NEW
    check(label, r["merged"] is True and hub.merged_sha() == want_sha and moved == (want_sha == NEW), (r, hub.calls))


h = Hub()
merge_case("GO → 加兩份報告再合新的 commit", NEW, h)
tree = next(a for v, pth, a in h.calls if pth.endswith("/git/trees"))
check("只送出那兩個路徑", sorted(x.split("=", 1)[1] for x in tree if x.startswith("tree[][path]=")) ==
      ["docs/specs/feat-x/PM-REVIEW.md", "docs/specs/feat-x/TEST-REPORT.md"], tree)
check("新 commit 的上一代是審過的那個", any("parents[]=" + SHA in a for _, _, a in h.calls))
check("不准強制推", any("force=false" in a for v, _, a in h.calls if v == "PATCH"))
merge_case("沒存報告 → 照原本合", SHA, Hub(), stash=None)
merge_case("存的是 HOLD → 不加", SHA, Hub(), stash=dict(GO, verdict="HOLD"))
merge_case("報告測的是別的 commit → 不加", SHA, Hub(),
           testReport=json.dumps(dict(REPORT, prCi={"sha": "d" * 40})))
merge_case("差異多了一個程式檔 → 不加,分支不動", SHA, Hub(changed=["docs/specs/feat-x/PM-REVIEW.md", "server.py"]))
merge_case("差異是空的 → 不加", SHA, Hub(changed=[]))
merge_case("不是只領先一個 commit → 不加", SHA, Hub(ahead=2))
merge_case("GitHub 說分岔 → 不加", SHA, Hub(status="diverged"))
merge_case("報告已經在分支上 → 不加", SHA, Hub(same_tree=True))
merge_case("建 commit 失敗 → 照原本合", SHA, Hub(boom="/git/trees"))
merge_case("移動分支失敗 → 照原本合", SHA, Hub(boom="/git/refs/heads/feat/x"))
check("slug 想跳出資料夾 → 不存", m.stash_review_docs(payload(slug="../../etc"), GO) is None)

# ── 重做的輪:implement 一起帶進去 ──
m.stash_review_docs(payload(), dict(GO, verdict="NOGO"))
wd = os.path.join(TMP, "repo")
os.makedirs(wd)
got = m.write_review_artifacts(wd, "feat-x", {"_piid": "iid-1"})
check("重做時帶上一次的報告", sorted(os.path.basename(g) for g in got) == ["PM-REVIEW.md", "TEST-REPORT.md"], got)
check("別的實例拿不到", m.write_review_artifacts(wd, "feat-x", {"_piid": "iid-2"}) == [])

# ── 原型 ──
OK_HTML = "<!DOCTYPE html><html><body><a href='https://example.com'>x</a><script>1</script></body></html>"
check("自給自足的 HTML 收(超連結不算載入)", m._prototype_problem(OK_HTML) == "", m._prototype_problem(OK_HTML))
for label, html in (("外部程式庫", OK_HTML.replace("<script>", "<script src='https://cdn.x/y.js'>")),
                    ("省略 https: 的外部圖", OK_HTML.replace("<body>", "<body><img src=//x/y.png>")),
                    ("CSS 外部字型", OK_HTML.replace("<body>", "<style>@import url(https://f.x/a.css)</style>")),
                    ("沒寫完", OK_HTML[:-7]), ("不是 HTML", "hello"), ("空檔", " ")):
    check("不收:" + label, m._prototype_problem(html) != "")
pdir = os.path.join(wd, "docs/specs/feat-x/prototype")
os.makedirs(pdir)
check("沒交就說沒交", "沒有交" in m._read_prototype(wd, "feat-x")[1])
os.symlink("/etc/hosts", os.path.join(pdir, "index.html"))
check("符號連結指到外面 → 不收", "沒有交" in m._read_prototype(wd, "feat-x")[1])
os.unlink(os.path.join(pdir, "index.html"))
with open(os.path.join(pdir, "index.html"), "w") as fh:
    fh.write(OK_HTML)
check("收得到", m._read_prototype(wd, "feat-x") == (OK_HTML, ""))

for f in fails:
    print("  ✗", f)
print("review_artifacts selftest: %s" % ("FAIL %d" % len(fails) if fails else "ok"))
sys.exit(1 if fails else 0)
