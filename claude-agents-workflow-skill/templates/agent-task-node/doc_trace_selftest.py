#!/usr/bin/env python3
"""文件交件前驗證與比對的自驗 —— 跑法:python3 doc_trace_selftest.py

用真的 git checkout、真的子行程跑一支縮小版 spec-trace.py;只換掉叫模型、叫 GitHub 的那一步。
規則本身對不對由產品 repo 的 scripts/spec-trace.selftest.py 管,這裡管的是「有沒有問、問完有沒有照做」。
給 SPEC_TRACE=<真的腳本> 就改用真的那一支。"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile

D = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("atn_server", os.path.join(D, "server.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
fails = []


def check(label, ok, got=""):
    print("  %s %s" % ("✓" if ok else "✗", label))
    if not ok:
        fails.append("%s: %s" % (label, str(got)[:500]))


MINI = r'''
import json, re, sys
if sys.argv[1] == "--write":
    open("docs/specs/%s/TEST-CASES.md" % sys.argv[2], "w").write("x"); sys.exit(0)
q = json.load(open(sys.argv[2]))
req = re.findall(r"^### (REQ-[A-Z]+-\d+)", q["srs"], re.M); trace = " ".join(re.findall(r"reqTrace\*\* \| (.*)", q.get("sdd") or ""))
if q["want"] == "cases":
    print(json.dumps([{"id": "TC-" + r[4:] + "-1", "req": r, "how": "測試", "text": "t", "sdd": ["SDD-A-001"] if r in trace else []} for r in req])); sys.exit(0)
out = [r + " 沒有任何設計認領" for r in req if q.get("sdd") is not None and r not in trace]
out += ["前一版的 %s 不見了" % r for r in re.findall(r"^### (REQ-[A-Z]+-\d+)", q.get("prev") or "", re.M) if r not in q["srs"]]
print(json.dumps(out))
'''
real = os.environ.get("SPEC_TRACE")
repo = tempfile.mkdtemp()
os.makedirs(repo + "/scripts")
open(repo + "/scripts/spec-trace.py", "w").write(open(real).read() if real else MINI)
g = lambda *a: subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", *a], check=True, capture_output=True)  # noqa: E731
g("init", "-q", "-b", "main"), g("add", "-A"), g("commit", "-qm", "x"), g("update-ref", "refs/remotes/origin/main", "HEAD")

asked, answers, docs = [], [], {}


def model(prompt, schema, payload, wall, cwd=None):
    asked.append(prompt)
    return json.loads(json.dumps(answers.pop(0)))


m._invoke_claude_core = model
m._guarded_runner = lambda img: ()
m._restore_runner = lambda img, *g: None
m._with_memory = lambda prompt, payload: prompt
m._ensure_checkout = lambda payload: repo
m.project_brief = lambda *a: ""
m.consult_brief = lambda *a: ""
m._pr_url_and_branch = lambda payload, recover=False: ("https://github.com/o/r/pull/1", "feat/s")
m._doc_at = lambda payload, name, refs: docs.get(name, "")


def req(i, **k):
    return dict({"id": i, "name": "名稱", "description": "系統應做到", "source": "需求單", "verification": "測試", "acceptance": ["Given 甲"]}, **k)


def des(i, t):
    return {"id": i, "name": "設計", "description": "這樣做", "reqTrace": t}


SRS = {"problem": "壞了", "requirements": [req("REQ-A-001"), req("REQ-A-002")]}
GOOD = {"approach": "做法", "design": [des("SDD-A-001", ["REQ-A-001", "REQ-A-002"])]}
BAD = {"approach": "做法", "design": [des("SDD-A-001", ["REQ-A-001"])]}


def run(node, outs, **data):
    asked.clear()
    answers[:] = outs
    return m.run_claude_generic({"_node": node, "_piid": "i", "prompt": "做", "data": dict({"slug": "s", "repo": "o/r"}, **data)})


print("== SD:有需求沒人認領 → 當場退回重寫")
r = run("SD", [BAD, GOOD], srs=json.dumps(SRS))
check("問了兩次模型", len(asked) == 2, len(asked))
check("第二次的提示點名缺的那一條,並附上他剛交的", "REQ-A-002 沒有任何設計認領" in asked[-1] and '"SDD-A-001"' in asked[-1], asked[-1][-600:])
check("交出去的是修好的那份,並留下紀錄", r["design"] == GOOD["design"] and r["docCheck"]["verdict"] == "pass" and r["docCheck"]["rewrites"] == 1, r)
r = run("SD", [BAD] * 5, srs=json.dumps(SRS))
check("一直修不好:最多重寫兩次,而且說沒過", len(asked) == 3 and r["docCheck"]["verdict"] == "fail" and r["docCheck"]["problems"], (len(asked), r.get("docCheck")))
r = run("SD", [GOOD], srs=json.dumps(SRS))
check("本來就對的不多花一次", len(asked) == 1 and r["docCheck"]["verdict"] == "pass", r.get("docCheck"))
print("== SA:和前一版比對")
docs["SRS.md"] = "### REQ-A-001: 甲\n\n### REQ-A-009: 舊的\n"
r = run("SA", [dict(SRS), dict(SRS, requirements=SRS["requirements"] + [req("REQ-A-009")])])
check("前一版的需求不見了 → 退回", len(asked) == 2 and "REQ-A-009 不見了" in asked[-1], asked[-1][-300:])
r = run("SA", [{"problem": "INPUT_INCOMPLETE: 缺 feature_request"}])
check("說輸入不完整而停下的,不逼他補", len(asked) == 1 and "docCheck" not in r, r)
r = run("IntakeReview", [{"a": 1}])
check("別的關卡不受影響", "docCheck" not in r, r)
docs.clear()

print("== 測試關:逐條結果與比對")
MD = lambda v, k: m._spec_text(k, {"data": {"slug": "s"}}, v)                      # noqa: E731
if real:
    ns = {"__name__": "x", "__file__": repo + "/scripts/spec-trace.py"}
    exec(open(real).read(), ns)
    T = ns["render"]("s", "", *ns["model"](MD(SRS, "srs"), MD(GOOD, "sdd")), lambda i: ["a.spec.ts"] if i == "REQ-A-002" else [])
else:
    T = "### TC-A-001-1: x\n\n| **自動測試** | 沒有 |\n\n### TC-A-002-1: y\n\n| **自動測試** | `a.spec.ts` |\n"
P = {"_piid": "i", "data": {"slug": "s", "repo": "o/r", "srs": json.dumps(SRS), "sdd": json.dumps(GOOD)}}


def test(rep, gen="", **over):
    docs.clear()
    docs.update({"SRS.md": MD(SRS, "srs"), "SDD.md": MD(GOOD, "sdd"), "TEST-CASES.md": T}, **over)
    return m._fold_doc_trace(dict({"allPass": True, "prCi": {"verdict": "green"}}, **rep), P, gen)


by = lambda rep: {c["id"]: c["result"] for c in rep["docTrace"]["cases"]}           # noqa: E731
r = test({}, "[{ id: 'TC-A-001-1', name: 'x' }]")
check("都對得上:不擋", r["allPass"] is True and r["docTrace"]["verdict"] == "pass", r)
check("畫面測試與 CI 測試各算各的", by(r) == {"TC-A-001-1": "通過", "TC-A-002-1": "通過"}, by(r))
check("對照組:失敗的那一條寫不通過", by(test({"failures": ["TC-A-001-1"]}, "id: 'TC-A-001-1'"))["TC-A-001-1"] == "不通過")
check("對照組:沒有測試就寫沒有,不寫通過", by(test({}))["TC-A-001-1"] == "沒有自動測試", by(test({})))
check("對照組:CI 沒結果就不說通過", by(test({"prCi": {"verdict": "notRun"}}))["TC-A-002-1"] == "CI 還沒有結果")
r = test({}, **{"TEST-CASES.md": ""})
check("對照組:PR 沒有 TEST-CASES.md 要擋", r["allPass"] is False and r["blockingReasons"][0]["gate"] == "docTrace", r)
r = test({}, **{"SRS.md": MD(dict(SRS, requirements=SRS["requirements"][:1]), "srs")})
check("對照組:PR 裡的 SRS 被改過要擋", r["allPass"] is False and "不是同一份" in str(r["docTrace"]["problems"]), r["docTrace"]["problems"])
md = m._test_report_markdown("s", test({}, "id: 'TC-A-001-1'"), P)
check("測試報告逐條列出每個編號與它的需求、設計", "| TC-A-001-1 | REQ-A-001 | SDD-A-001 | 通過 |" in md and "| TC-A-002-1 | REQ-A-002 |" in md, md[-700:])

print("== 測試與實作的提示拿得到編號;沒有腳本的產品不受影響")
check("提示列出每個編號", "TC-A-002-1" in m._tc_brief(P, "x"), m._tc_brief(P, "x"))
wd = tempfile.mkdtemp()
subprocess.run(["cp", "-r", repo + "/scripts", wd], check=True)
os.makedirs(wd + "/docs/specs/s")
open(wd + "/docs/specs/s/SRS.md", "w").write(MD(SRS, "srs"))
open(wd + "/docs/specs/s/SDD.md", "w").write(MD(GOOD, "sdd"))
check("implement 會把 TEST-CASES.md 寫進 PR", m._write_test_cases(wd, "s") == ["docs/specs/s/TEST-CASES.md"])
g("rm", "-rqf", "scripts"), g("commit", "-qm", "y"), g("update-ref", "refs/remotes/origin/main", "HEAD")
r = run("SD", [BAD], srs=json.dumps(SRS))
check("沒有這支腳本 = 不適用,不擋也不重寫", len(asked) == 1 and r["docCheck"]["verdict"] == "notApplicable", r.get("docCheck"))
check("測試關也一樣", "docTrace" not in test({}))

print("\nGREEN" if not fails else "\nRED\n" + "\n".join(fails))
sys.exit(1 if fails else 0)
