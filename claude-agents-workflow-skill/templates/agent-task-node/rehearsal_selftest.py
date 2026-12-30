#!/usr/bin/env python3
"""開輪前彩排自己的考題。用一個現做的小產品(沒有畫面),不用 docker、不連網路。"""
import json
import os
import re
import sys
import tempfile

import rehearsal as r

fails = 0


def check(label, cond):
    global fails
    try:
        ok = bool(cond() if callable(cond) else cond)
    except Exception as e:                                        # noqa: BLE001
        ok, label = False, "%s(%s: %s)" % (label, type(e).__name__, str(e)[:200])
    fails += not ok
    print("  %s %s" % ("✓" if ok else "✗", label))


D = tempfile.mkdtemp(prefix="rehearsal-self-", dir=r.TMP)
run = r._run
SRS = {"requirements": [{"id": "REQ-DEMO-001", "name": "示範", "verification": "測試"}]}
TRACE = '''import json,re,sys
if sys.argv[1]=="--json":
    q=json.load(open(sys.argv[2])); ids=sorted(set(re.findall(r"### (REQ-[A-Z]+-\\d+)", q.get("srs") or "")))
    print(json.dumps([{"id":i.replace("REQ","TC")+"-1","req":i,"how":"測試","sdd":["SDD-DEMO-001"]} for i in ids] if q["want"]=="cases" else []))
elif sys.argv[1]=="--write":
    open("docs/specs/%s/TEST-CASES.md"%sys.argv[2],"w").write("### TC-DEMO-001-1\\n")
'''


def product(folder, name="1"):
    wd, d = tempfile.mkdtemp(dir=D), os.path.join(folder, name)
    git = lambda *a: run(["git", "-C", wd, "-c", "user.name=x", "-c", "user.email=x@x", *a], check=True, capture_output=True)   # noqa: E731

    def put(path, text):
        os.makedirs(os.path.dirname(os.path.join(wd, path)), exist_ok=True)
        with open(os.path.join(wd, path), "w", encoding="utf-8") as f:
            f.write(text)
    git("init", "-q", "-b", "main")
    put(".arcana/project.json", json.dumps({"test": {"service": {"compose": "app/c.yml", "service": "test", "lcov": "/app/coverage/lcov.info"}},
                                            "ci": {"expected": ["ci/x"]}, "archQube": {"targets": [{"dir": "app", "framework": "rust"}]}}))
    put("app/c.yml", "services: {}\n")
    put("Jenkinsfile", "pipeline {\n  sh 'ci/poc-source.sh'\n}\n")
    put("app/tests/old.rs", "#[test]\nfn old_one() {\n    assert!(true);\n}\n")
    put("app/other/off.rs", "#[test]\nfn not_here() {\n    assert!(true);\n}\n")           # 這個產品本來就不跑的考題
    put("scripts/spec-trace.py", TRACE)
    put("ci/poc-source.sh", 'git log --format=%B "$1..HEAD" | cat - docs/specs/demo/POC.md 2>/dev/null | grep -q "^PoC" || { echo 不算過; exit 1; }\n')
    git("add", "-A"); git("commit", "-qm", "base")
    git("checkout", "-qb", "work")
    put("app/src/a/new.rs", "fn a() {}\nfn b() {}\n")
    for n, k in (("SRS.md", "srs"), ("SDD.md", "sdd")):
        put("docs/specs/demo/" + n, r.m._spec_markdown(k, "demo", SRS if k == "srs" else {"design": "SDD-DEMO-001"}))
    put("docs/specs/demo/TEST-CASES.md", "### TC-DEMO-001-1\n")
    put("docs/specs/demo/POC.md", "PoC 來源:x\n")
    git("add", "-A"); git("commit", "-qm", "feat: demo")
    os.makedirs(os.path.join(d, "units", "0"))
    run(["git", "clone", "-q", "--bare", wd, os.path.join(d, "product.git")], check=True, capture_output=True)
    files = {"srs.json": json.dumps(SRS), "sdd.json": json.dumps({"design": "SDD-DEMO-001"}),
             "case.json": json.dumps({"title": "示範", "repo": "someone/demo", "slug": "demo", "checks": ["ci/x"], "units": [{"compose": "app/c.yml", "exit": 0}], "notRunHere": ["app/other/"],
                                      "project": None, "arch": {"applicable": True, "ran": True, "fail": 0, "notRun": 0}}),
             "units/0/out.txt": "test a::tc_demo_001_1_ok ... ok\ntest old_one ... ok\ntest result: ok. 2 passed; 0 failed;\n",
             "units/0/lcov.info": "SF:/app/src/a/new.rs\nDA:1,1\nDA:2,1\nLF:2\nLH:2\nend_of_record\n"}
    for n, t in files.items():
        with open(os.path.join(d, n), "w", encoding="utf-8") as f:
            f.write(t)
    return d


def _raises(f):
    try:
        f()
    except r.Unrecorded:
        return True
    return False


def rehearse(folder):
    said = []
    return r.rehearse(folder, said.append), "\n".join(said)


def edit(d, name, f):
    p = os.path.join(d, name)
    with open(p, encoding="utf-8") as g:
        text = g.read()
    with open(p, "w", encoding="utf-8") as g:
        g.write(f(text))


real = r.gates
r.gates = lambda: [g for g in real() if not g[2]]                 # 小產品沒有畫面;畫面那幾條用真的錄音跑
for t, _, _, bads in real():
    check("每一種檢查都有壞例子:%s" % t, len(bads) > 0)
KEEP = lambda: [(t, how, ui, [b for b in bads if b[1] not in (r.shot_gone, "order")]) for t, how, ui, bads in real() if not ui]   # noqa: E731
r.gates = KEEP
A = tempfile.mkdtemp(dir=D)
one = product(A)
rc, said = rehearse(A)
print(said if rc else "")
check("好的小產品:過", rc == 0)
check("每一個壞例子都紅對地方", said.count("✓ 壞例子") == sum(len(b) for *_, b in KEEP()) and "✗" not in said)
check("要寫到 GitHub 的東西沒有真的送出去", lambda: (lambda c: (c.merge_gate(), [a[2] for a in c.sent][:1] == ["PUT"]))(r.Case(one))[1])

r.gates = lambda: [g for g in real() if not g[2]]
rc, said = rehearse(A)
check("有壞例子沒放到 → 不算過", rc == 2 and "沒有放到" in said)
r.gates = KEEP
rc, said = rehearse(tempfile.mkdtemp(dir=D))
check("沒有錄音 → 不算過", rc == 2 and "一個例子都沒有" in said)
check("資料夾不在 → 不算過", rehearse(os.path.join(D, "nope"))[0] == 2)

B = tempfile.mkdtemp(dir=D)
edit(product(B), "units/0/lcov.info", lambda t: t.replace("DA:2,1", "DA:2,0").replace("LH:2", "LH:1"))
rc, said = rehearse(B)
check("好例子自己紅了 → 流程檢查壞了", rc == 1 and "好例子 示範 變紅" in said)

keep = r.m._fold_feature_tests
r.m._fold_feature_tests = lambda rep, want: rep
rc, said = rehearse(A)
check("檢查被弄壞、什麼都放行 → 壞例子沒有紅,抓得到", rc == 1 and "沒有紅" in said)
r.m._fold_feature_tests = keep
keep = r.m._check_buckets
r.m._check_buckets = lambda x: (1, 0)
rc, said = rehearse(A)
check("檢查變成永遠紅 → 好例子變紅,抓得到", rc == 1 and "合併前" in said)
r.m._check_buckets = keep
keep = r.m._lcov_percent
r.m._lcov_percent = lambda p: None
check("壞例子不可以靠別的原因紅", lambda: rehearse(A)[0] == 1)
r.m._lcov_percent = keep

keep = r.m._post_commit_status
r.m._post_commit_status = lambda *a: r.subprocess.run(["gh", "api", "repos/someone/else"], capture_output=True)
rc, said = rehearse(A)
check("叫了沒錄到的 gh → 沒檢查到,不是過", rc == 2 and "someone/else" in said)
r.m._post_commit_status = lambda *a: r.subprocess.Popen(["curl", "https://example.com"])
rc, said = rehearse(A)
check("叫了別的程式 → 不會跑出去,而且不算過", rc == 2 and "curl" in said)
r.m._post_commit_status = keep
check("拿不到祕密", not [k for k in os.environ if re.search("TOKEN|SECRET|PASS", k)])
check("會連出去的都擋住", lambda: _raises(lambda: r.socket.create_connection(("example.com", 443))))

r.shutil.rmtree(r.TMP, ignore_errors=True)
print("\n  %s" % ("全過" if not fails else "失敗 %d" % fails))
sys.exit(1 if fails else 0)
