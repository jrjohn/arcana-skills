#!/usr/bin/env python3
"""別的產品(不是 AI-BPM)走這條流程時的規矩(2026-12-26,接 arcana-im)。跑法:python3 multi_product_selftest.py

  A 設定:別的產品不套用 AI-BPM 的預設;平台自己的一個字都不變
  B 寫程式:名冊登記而且 active 才放行;名冊問不到就拒絕
  C 開工檢查:沒宣告怎麼測、沒宣告該有哪些檢查 → 擋
  D 測試:沒宣告 → 不測,絕不碰主堆疊;宣告了 → 只用隔離的 docker、考卷用主線版、不帶金鑰
  E 判定:零個測試、沒有覆蓋率、低於門檻、PR 自己降門檻、架構沒過 → 都不能綠
  F 合併:檢查少一條不合
所有外部指令都是假的;沒列到的指令一律當場失敗,不放行。SERVER_PY 可指向改之前的 server.py(應該紅)。
"""
import importlib.util, json, os, sys, tempfile, types, random
D = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, D); os.environ.setdefault("STUB", "")
spec = importlib.util.spec_from_file_location("atn", os.environ.get("SERVER_PY", os.path.join(D, "server.py")))
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
ok = fail = 0
def check(label, cond):
    global ok, fail
    try: good = bool(cond() if callable(cond) else cond)
    except Exception as e: good, label = False, "%s(例外 %r)" % (label, e)
    ok, fail = ok + good, fail + (not good)
    print("  ✓" if good else "  ✗", label)

IM, HOME = "jrjohn/arcana-im", "jrjohn/arcana-ai-bpm"
BASE = {"$repo": IM, "app": {"appDir": "server"}, "ci": {"expected": ["ci/im"]}, "qualityBar": {"coverage": 80, "archQube": 95},
        "archQube": {"targets": [{"dir": "server", "framework": "rust"}]},
        "test": {"service": {"compose": "server/test.yml", "service": "test", "protected": ["server/Dockerfile.test"]}}}
REG = {"asked": True, "project": {"projectId": "arcana-im", "status": "active", "qualityFloor": {"coverage": 80, "archQube": 95}}}
R = lambda rc=0, out="", err="": types.SimpleNamespace(returncode=rc, stdout=out, stderr=err)

print("A 設定")
real_run = m.subprocess.run
m.subprocess.run = lambda *a, **k: R(1)
im, home = m._load_profile({"repo": IM}), m._load_profile({"repo": HOME})
check("別的產品沒有 dashboard 預設", "dashboard" not in json.dumps(im))
check("平台自己的預設不變", home["app"]["appDir"] == "dashboard" and home["nav"]["navPath"].startswith("dashboard/"))
check("沒帶 repo 的舊呼叫不變", m._load_profile({})["app"]["appDir"] == "dashboard")

print("B 寫程式的權限")
def refusal(reg, repo=IM):
    m._registry_project = lambda r, b: reg
    return m._implement_refusal(repo, "main")
check("active → 放行", lambda: refusal(REG) == "")
check("onboarding → 拒絕", lambda: "onboarding" in refusal({"asked": True, "project": {"status": "onboarding"}}))
check("沒登記 → 拒絕", lambda: "not registered" in refusal({"asked": True, "project": None}))
check("名冊問不到 → 拒絕", lambda: "unreachable" in refusal({"asked": True, "error": "x"}))
check("沒有名冊 → 只認寫死的清單", lambda: refusal({"asked": False}) and refusal({"asked": False}, HOME) == "")
m._registry_project = lambda r, b: REG

print("C 開工檢查")
def pre(**over):
    prof = {**json.loads(json.dumps(BASE)), "_ref": "main", **over}
    m.subprocess.run = lambda *a, **k: R(0, "{}")
    return m.preflight({"repo": IM, "base": "main", "_profile": prof})
check("宣告齊全 → 放行", lambda: pre()["ok"] is True)
check("沒宣告怎麼測 → 擋", lambda: pre(test={})["ok"] is False and "怎麼測" in pre(test={})["reason"])
check("沒宣告 ci.expected → 擋", lambda: pre(ci={})["ok"] is False)
check("測試定義檔要存在(列入路徑檢查)", lambda: any("3 declared" in c for c in pre()["checks"]))

print("D/E 測試")
m._base_profile = lambda repo, base: json.loads(json.dumps(BASE))
m._pr_url_and_branch = lambda p, recover=False: ("https://github.com/%s/pull/1" % IM, "feat/x")
m._ensure_checkout = lambda p: (_ for _ in ()).throw(AssertionError("不該用共用的 checkout"))
m._fold_doc_trace = lambda rep, p, g: rep
REAL_STATUS = m._post_commit_status
m._post_commit_status = lambda *a: None
m._pr_ci = lambda *a, **k: {"verdict": "green"}
def boom(*a, **k): raise AssertionError("碰到了 AI-BPM 的測試路線")
for n in ("_start_pr_backend", "_start_disposable_stack", "_scenario_autofill"): setattr(m, n, boom)
SOCK = tempfile.NamedTemporaryFile(); m.WALL_DIND_SOCK = SOCK.name
GREEN = "test a::tc_abc_001_2_works ... ok\ntest result: ok. 7 passed; 0 failed; 0 ignored\ntest result: ok. 5 passed; 0 failed;\n"
calls = []
DIFF, CASES = "", []
def world(out=GREEN, rc=0, build=0, lcov="LF:100\nLH:90\n", aq=None, sock=True, pr_profile=None):
    calls.clear()
    m.WALL_DIND_SOCK = SOCK.name if sock else "/nonexistent.sock"
    m._arch_qube = lambda p, wd=None: aq or {"applicable": bool(p["_profile"]["archQube"]["targets"]), "ran": True, "fail": 0, "notRun": 0}
    def fake(cmd, **k):
        calls.append((list(cmd), k)); c = " ".join(cmd)
        if cmd[0] == "git":
            if "-U0" in cmd: return R(0, DIFF)
            return R(0, "server/Dockerfile.test\n" if " diff " in c else "")
        if cmd[0] == "docker":
            if " build " in c: return R(build, "error[E0425]" if build else "")
            if " run " in c: return R(rc, out)
            if cmd[1] == "cp":
                if lcov is None: return R(1)
                open(cmd[-1], "w").write(lcov); return R(0)
            if cmd[1] in ("info", "rm") or " down " in c: return R(0)
        raise AssertionError("沒預期的指令:" + c)
    m.subprocess.run = fake
    p = {"repo": IM, "base": "main", "_piid": "ABC-1"}
    if pr_profile: p["_profile"] = pr_profile
    rep = m.test_flow(p)
    return json.loads(rep["testReport"]) if "testReport" in rep else rep
g = lambda rep: {b["gate"] for b in rep.get("blockingReasons", [])}
r = world()
check("全部過 → 綠,兩段測試數加總 12", r["allPass"] is True and r["passed"] == 12 and r["coverage"] == 90.0)
dk = [(c, k) for c, k in calls if c[0] == "docker"]
check("每個 docker 指令都指向隔離的那間", dk and all((k.get("env") or {}).get("DOCKER_HOST") == "unix://" + SOCK.name for _, k in dk))
os.environ["GH_TOKEN"] = "zz-secret"; world()
check("測試的環境沒有金鑰", all("GH_TOKEN" not in (k.get("env") or {}) for c, k in calls if c[0] == "docker"))
co = [i for i, (c, _) in enumerate(calls) if "checkout" in c]; bd = [i for i, (c, _) in enumerate(calls) if "build" in c]
check("先換回主線的考卷才編譯", co and bd and co[0] < bd[0] and "server/test.yml" in calls[co[0]][0])
check("有說 PR 改過考卷", r["protectedRestored"] == ["server/Dockerfile.test"])
check("沒有隔離 docker → 不測,一個 docker 指令都不下", lambda: world(sock=False)["disposition"] == "escalate" and not [c for c, _ in calls if c[0] == "docker"])
check("零個測試 → 不綠", lambda: "tests" in g(world(out="test result: ok. 0 passed; 0 failed;")))
check("編譯失敗 → 不綠,不升級(implement 修得動)", lambda: world(build=1)["allPass"] is False and "disposition" not in world(build=1))
bad = world(out="test a::tc_abc_001_2_works ... FAILED\ntest result: FAILED. 6 passed; 1 failed;", rc=101)
check("測試失敗 → 點名測試案例編號", bad["allPass"] is False and bad["failures"][0]["id"] == "TC-ABC-001-2")
check("測試被強制停掉 → 說是記憶體,不說程式錯", lambda: "記憶體" in world(out="warning: unused", rc=137)["reason"] and "記憶體" not in world(out="x", rc=101)["reason"])
check("沒有覆蓋率 → 不綠", lambda: "coverage" in g(world(lcov=None)))
check("覆蓋率 79 → 不綠", lambda: "coverage" in g(world(lcov="LF:100\nLH:79\n")))
low = {**json.loads(json.dumps(BASE)), "qualityBar": {"coverage": 10}, "archQube": {"targets": []}}
check("PR 自己降門檻、拿掉架構檢查 → 沒有用", lambda: g(world(lcov="LF:100\nLH:79\n", pr_profile=low)) == {"coverage"})
check("架構沒過 → 不綠", lambda: "archQube" in g(world(aq={"applicable": True, "ran": True, "fail": 1})))
# 新功能要有自己的驗證:每一條都先餵壞的例子,看它會不會紅。
m._fold_doc_trace = lambda rep, p, g: {**rep, "docTrace": {"cases": m._tc_results(CASES, rep, "", "")}} if CASES and not rep.update(docTrace={"cases": m._tc_results(CASES, rep, "", "")}) else rep
F = "server/crates/im-core/src/room.rs"
DIFF = "+++ b/%s\n@@ -0,0 +1,4 @@\n+a\n+b\n+c\n+d\n+++ b/server/crates/im-core/tests/room.rs\n@@ -1 +1,9 @@\n" % F
OLD = "SF:/app/crates/im-core/src/old.rs\nDA:1,1\nLF:100\nLH:95\nend_of_record\n"
LC = OLD + "SF:/app/crates/im-core/src/room.rs\nDA:1,1\nDA:2,1\nDA:3,2\nDA:4,%d\nLF:4\nLH:4\n"
tc = lambda i, how="測試": {"id": i, "req": "REQ-ABC-001", "how": how, "sdd": ["SDD-ABC-001"]}
CASES = [tc("TC-ABC-001-2")]
r = world(lcov=LC % 1)
check("新功能有測、新程式有測到 → 綠", r["allPass"] is True and r["featureTests"] is True and r["newCodeCoverage"] == 100.0)
check("測試檔不算產品程式", r["changedCode"] == [F])
r = world(lcov=LC.replace("DA:2,1", "DA:2,0") % 0)
check("舊程式 95% 蓋不住新程式只有 50% → 不綠", r["coverage"] > 90 and r["newCodeCoverage"] == 50.0 and g(r) == {"featureTests"})
CASES = [tc("TC-ABC-001-2"), tc("TC-ABC-001-3")]
r = world(lcov=LC % 1)
check("少一個測試案例 → 不綠,點名少哪個", g(r) == {"featureTests"} and "TC-ABC-001-3" in r["reason"] and "TC-ABC-001-2、" not in r["reason"])
check("標成 ignore 的測試不算跑過", lambda: g(world(out=GREEN + "test a::tc_abc_001_3_x ... ignored\n", lcov=LC % 1)) == {"featureTests"})
check("補上那個測試 → 綠", lambda: world(out=GREEN + "test a::tc_abc_001_3_x ... ok\n", lcov=LC % 1)["allPass"] is True)
CASES = [tc("TC-ABC-001-2"), tc("TC-ABC-002-1", "檢查")]
check("驗證方法不是測試的 → 不要求自動測試", lambda: world(lcov=LC % 1)["allPass"] is True)
CASES = []
check("改了產品程式卻沒有規格可對 → 不綠", lambda: g(world(lcov=LC % 1)) == {"featureTests"})
CASES = [tc("TC-ABC-001-2")]
_d = DIFF
def lost(path, *lines):
    global DIFF
    DIFF = "+++ b/%s\n@@ -0,0 +1,%d @@\n" % (path, len(lines)) + "".join("+%s\n" % x for x in lines)
    return world(lcov=OLD)
def red(path, *lines):
    r = lost(path, *lines)
    return g(r) == {"featureTests"} and r["newCodeNotMeasured"] == [path] and path in r["reason"]
check("新的 Rust 函式不在報告裡 → 不綠,點名", lambda: red(F, "pub fn join(", "    a: [u8; 4],", ") -> bool {", "true }"))
check("新的 Swift / Kotlin 不在報告裡 → 不綠", lambda: red("ios/Sources/Room.swift", "let a = 1") and red("android/Room.kt", "val a = 1"))
check("Rust 只有宣告(trait 簽名、mod)→ 不擋", lambda: lost(F, "pub mod a;", "pub trait T {", "    fn join(&self, a: [u8; 4])", "        -> bool;", "}")["allPass"] is True)
check("註解掉的函式、build.rs → 不擋", lambda: lost(F, "// fn a() { }")["allPass"] is True and lost("server/build.rs", "fn main() {", "}")["allPass"] is True)
# Java 介面沒有一行可以量,報告裡不會有它(arcana-im #28 被誤判)。要看整個檔。
def java(src, on_disk=True, name="A.java"):
    """照測試關的順序走:先看報告裡有沒有它,沒有的再問要不要量。"""
    with tempfile.TemporaryDirectory() as root:
        if on_disk: open(root + "/" + name, "w").write(src)
        open(root + "/lcov", "w").write(OLD)
        diff = "+++ b/%s\n@@ -1 +1,1 @@\n+    boolean ok();\n" % name
        return m._needs_measuring(diff, m._new_code_coverage(root + "/lcov", m._added_lines(diff))[1], root)
check("Java 只有方法名字的介面 → 不擋", lambda: all(java(x) == [] for x in (
    "package a;\n/** 說明 { = } */\npublic interface A {\n  // x = 1\n  boolean ok();\n  @Named(\"{=}\") V go(String a) throws E;\n}\n",
    "interface A<T extends B> extends C<T>, D {\n  interface Inner { void x(); }\n}")))
check("壞例子要紅:Java 有東西可以量的 → 照樣要量", lambda: all(java(x) == ["A.java"] for x in (
    "interface A { default boolean ok() { return true; } }", "interface A { static int n() { return 1; } }",
    "interface A { void x(); private int n() { return 1; } }",
    "interface A { int N = compute(); }", "class A { boolean ok() { return true; } }", "interface A { void x(); class B { } }",
    "interface A { void x(); }\nclass B { void y() { run(); } }", "enum A { X, Y }", "record A(int x) { }", "@interface A { String value(); }")))
check("壞例子要紅:檔名像介面,其實是 class → 照樣要量", lambda: java("/** interface UserService { } */\npublic class UserService { String s = \"interface X {\"; void go() { run(); } }", name="UserService.java") == ["UserService.java"])
check("壞例子要紅:Java 檔讀不到 → 當成要量", lambda: java("interface A { }", on_disk=False) == ["A.java"])
# Kotlin / Swift:2026-12-29 每一個都真的編譯過、對過真的覆蓋率報告(Kover、JaCoCo、llvm-cov)。
# 好 = 報告裡沒有它或 0 行;壞 = 報告裡有程式。
free = lambda ext, src: java(src, name="A" + ext) == []
KT_GOOD = ["interface A {\n  val n: Int\n  suspend fun f(id: String): String?\n}", "sealed interface S", "fun interface C { fun on(x: Int) }",
           "interface D {\n  @Q(\"SELECT { = }\", on = 2)\n  fun one(id: String): String\n}",
           "sealed interface B<T : Any, K> :\n    Comparable<B<T, K>>,\n    java.io.Serializable where K : CharSequence {\n  val s: Int\n  interface P\n  interface Q { fun q() }\n}"]
KT_BAD = ["interface A {\n  fun f(): String = \"x\"\n}", "interface A { fun f(n: Int = 20): Int }", "interface A\ndata class D(val x: Int)", "enum class K { A, B }",
          "sealed interface E {\n  data object C : E\n}", "interface M\nfun go() { run() }", "interface M\nfun String.x(): Int { return 1 }",
          "interface M\nval x: Int get() { return 1 }", "interface M\ninterface N : M\nsealed interface O<T : Any> : M, N\nfun go() { run() }",
          "interface M {\n  interface I\n  fun go() { run() }\n}", "interface W<T> where T : Comparable<T>\nfun <T> go(t: T) { run() }", "interface M\n@Composable\nprivate fun P() { run() }",
          "interface N\ninterface M : N; fun go() { run() }", "import a.b; fun go() { run() }\ninterface M", "typealias A = Int; fun go() { run() }\ninterface M",
          "typealias A = Int; val x = run()\ninterface M"]
SW_GOOD = ["import Foundation\n@MainActor\npublic protocol A: Sendable where Self: AnyObject {\n  init(x: Int)\n  subscript(i: Int) -> Int { get set }\n  var n: String { get async throws }\n}",
           "struct D: Codable {\n  let id: String\n  var note: String?\n}", "enum K: String, CaseIterable { case a, b }"]
SW_BAD = ["protocol G { func n() }\nextension G { func h() { run() } }", "protocol G { func n() }\nlet s = [1].map { $0 }", "struct C { var l = 10 }", "struct C { var x: Int { 1 } }",
          "protocol C { func f() }\nstruct D: C { func f() {} }", "enum K { case a\n var t: Int { 1 } }", "struct V { @State var x: Int }", "func go() { run() }",
          "typealias A = Int; func go() { run() }\nprotocol P {}", "typealias A = Int; let x = run()\nprotocol P {}", "import Foundation; func go() { run() }\nprotocol P {}"]
check("Kotlin 只有介面 → 不擋", lambda: all(free(".kt", "package a\nimport b.c\n" + x) for x in KT_GOOD))
for x in KT_BAD: check("壞例子要紅:Kotlin %r" % x[:44], lambda x=x: not free(".kt", "package a\n" + x))
check("Swift 只有 protocol、欄位、選項 → 不擋", lambda: all(free(".swift", x) for x in SW_GOOD))
for x in SW_BAD: check("壞例子要紅:Swift %r" % x[:44], lambda x=x: not free(".swift", x))
def mixed():   # 好壞片段隨機混排:只要混進一段有程式的,就一定要量
    rnd = random.Random(165)
    for _ in range(4000):
        for ext, good, bad_ in ((".kt", KT_GOOD, KT_BAD), (".swift", SW_GOOD, SW_BAD)):
            a = [x.replace("import Foundation\n", "") for x in rnd.choices(good, k=rnd.randint(1, 4))]
            a.insert(rnd.randint(0, len(a)), rnd.choice(bad_))
            if m._ONLY_SIGNATURES[ext](rnd.choice(["\n", "; ", ";"]).join(a)): return False
    return True
check("好壞混排 8000 次,沒有放過任何有程式的檔", mixed)
check("壞例子要紅:Kotlin 第一行 package 後面接函式", lambda: not free(".kt", "package a; fun go() { run() }\ninterface M"))
check("C# 沒有量過 → 一律要量", lambda: not free(".cs", "interface IA { void Go(); }"))
check("Kotlin / Swift 檔讀不到 → 當成要量", lambda: java("interface A", on_disk=False, name="A.kt") == ["A.kt"] and java("protocol A {}", on_disk=False, name="A.swift") == ["A.swift"])
DIFF = _d
# 一個 repo 兩個服務:各自要過,不能互相掩護。
TWO = json.loads(json.dumps(BASE))
TWO["test"]["services"] = [{"compose": "services/keys/test.yml", "service": "test", "protected": ["services/keys/deny.toml"]}]
m._base_profile = lambda repo, base: json.loads(json.dumps(TWO))
def two(server=(GREEN, 0, "LF:100\nLH:90\n"), keys=(GREEN, 0, "LF:100\nLH:90\n"), diff="", cases=()):
    """server / keys = (輸出, 退出碼, 覆蓋率報告)。"""
    global DIFF, CASES
    DIFF, CASES = diff, list(cases)
    world(); base_fake = m.subprocess.run
    def fake(cmd, **k):
        c = " ".join(cmd); who = keys if ("services/keys" in c or "-run-1" in c) else server
        if cmd[0] == "docker" and " run " in c:
            calls.append((list(cmd), k)); return R(who[1], who[0])
        if cmd[0] == "docker" and cmd[1] == "cp":
            if who[2] is None: return R(1)
            open(cmd[-1], "w").write(who[2]); return R(0)
        return base_fake(cmd, **k)
    calls.clear(); m.subprocess.run = fake
    return m.test_flow({"repo": IM, "base": "main", "_piid": "ABC-1"})
BADT = "test result: FAILED. 6 passed; 1 failed;"
r = two()
check("兩個服務都過 → 綠,測試數加總 24", r["allPass"] is True and r["passed"] == 24)
check("兩個服務都有編譯、都有收乾淨", lambda: all(sum(1 for c, _ in calls if x in c and f in " ".join(c)) for f in ("svc-abc-1 ", "svc-abc-1-1 ") for x in ("build", "down")))
check("兩個服務的考卷都換回主線", lambda: {"server/test.yml", "services/keys/test.yml", "services/keys/deny.toml"} <= set(next(c for c, _ in calls if "checkout" in c)))
check("第二個服務測試失敗 → 不綠,點名", lambda: g(two(keys=(BADT, 101, "LF:100\nLH:90\n"))) == {"tests"} and "services/keys" in two(keys=(BADT, 101, "LF:1\nLH:1\n"))["reason"])
check("第一個服務測試失敗、第二個過 → 不綠", lambda: g(two(server=(BADT, 101, "LF:100\nLH:90\n"))) == {"tests"})
check("第二個服務沒有覆蓋率 → 不綠(不拿第一個的來抵)", lambda: g(two(keys=(GREEN, 0, None))) == {"coverage"} and two(keys=(GREEN, 0, None))["coverage"] is None)
check("第二個服務覆蓋率 50、第一個 99 → 不綠", lambda: g(two(server=(GREEN, 0, "LF:100\nLH:99\n"), keys=(GREEN, 0, "LF:100\nLH:50\n"))) == {"coverage"})
KD = "+++ b/services/keys/src/main.rs\n@@ -0,0 +1,2 @@\n+fn a() {\n+}\n"
MAIN = "SF:/app/src/main.rs\nDA:1,%d\nDA:2,%d\nLF:100\nLH:90\n"
check("新程式有測到 → 綠", lambda: two(keys=(GREEN, 0, MAIN % (1, 1)), diff=KD, cases=[tc("TC-ABC-001-2")])["allPass"] is True)
r = two(server=(GREEN, 0, MAIN % (1, 1)), keys=(GREEN, 0, MAIN % (0, 0)), diff=KD, cases=[tc("TC-ABC-001-2")])
check("同名檔:別的服務測到不算數 → 不綠", g(r) == {"featureTests"} and r["newCodeCoverage"] == 0.0)
r = two(server=(GREEN, 0, MAIN % (1, 1)), diff=KD, cases=[tc("TC-ABC-001-2")])
check("同名檔:自己的報告裡沒有 → 不綠,點名", g(r) == {"featureTests"} and r["newCodeNotMeasured"] == ["services/keys/src/main.rs"])
r = two(diff=KD.replace("keys", "ghost"), cases=[tc("TC-ABC-001-2")])
check("沒宣告的服務裡有新程式 → 不綠", g(r) == {"featureTests"} and r["newCodeNotMeasured"] == ["services/ghost/src/main.rs"])
def decl(extra, service=True):
    x = json.loads(json.dumps(BASE)); x["test"]["services"] = extra
    if not service: del x["test"]["service"]
    return m._service_decl(x)
check("第二個服務寫壞、同資料夾 → 整份不算", lambda: decl([{"compose": "services/a/t.yml"}]) is None and decl([{"compose": "server/b.yml", "service": "t"}]) is None and decl(["x"]) is None)
check("只有清單、沒有 service → 整份不算;空清單 → 照舊", lambda: decl([{"compose": "services/a/t.yml", "service": "t"}], False) is None and len(decl([])["units"]) == 1)
CASES = [tc("TC-ABC-001-2")]
m._base_profile = lambda repo, base: json.loads(json.dumps(BASE))
DIFF = "+++ b/README.md\n@@ -1 +1,3 @@\n"
check("只改文件 → 不要求", lambda: world()["allPass"] is True)
m._base_profile = lambda repo, base: {}
und = world()
check("沒宣告怎麼測 → 不測、不碰主堆疊", und["disposition"] == "escalate" and not calls)
m._base_profile = lambda repo, base: json.loads(json.dumps(BASE))

print("F 合併")
check("該有的檢查來自主線宣告", lambda: m._expected_checks(IM) == ("ci/im",))
check("平台自己的不變", lambda: m._expected_checks(HOME) == ("ci/rust", "ci/angular"))
check("提示詞點名別的產品的檢查", lambda: "ci/im" in m.prompt_merge({"prUrl": "https://github.com/%s/pull/1" % IM}))
check("平台自己的提示詞不變", lambda: m._expected_hint("https://github.com/%s/pull/1" % HOME) == "")
sha = "a" * 40
def gh(checks):
    def f(a):
        u = a[1]
        if "/pulls/" in u: return {"state": "open", "draft": False, "mergeable": True, "mergeable_state": "clean", "head": {"sha": sha}, "base": {"ref": "main"}}
        raise AssertionError("不該走到這裡:%s" % a)
    m._head_checks = lambda g_, r_, s_: checks
    return f
res = m.server_merge("https://github.com/%s/pull/1" % IM, {"ready": True, "sha": sha}, gh=gh([{"context": "別的", "state": "success"}]))
check("別的檢查綠、ci/im 沒回報 → 不合", res["merged"] is False and "ci/im" in res["reason"])
DIFF, CASES = "", []
print("燈上的字:照實寫,不改判定")
def light(**rep):
    said = []
    def gh(cmd, **k):
        said.extend(x[12:] for x in cmd if x.startswith("description="))
        return R(0, "abc123")
    m.subprocess.run = gh
    REAL_STATUS(IM, "feat/x", {"mode": "service", "passed": 3, "total": 3, "prBackendTested": True, "featureTests": True, "changedCode": [], **rep})
    return said[0]
check("服務型、畫面都走過 → 說走過,不說漏測", lambda: light(uiWalked=True) == "3/3 testcases, screens walked")
check("服務型、沒有畫面 → 不提畫面", lambda: light(uiWalked=None) == "3/3 testcases")
check("服務型、畫面沒走成 → 說沒走成", lambda: "screens not walked" in light(uiWalked=False))
check("新功能的驗證沒過 → 說得出原因", lambda: "new-feature check failed" in light(featureTests=False))
check("還沒跑到那一步 → 不說成沒過", lambda: "stopped before" in light(featureTests=False, changedCode=None))
check("AI-BPM 自己沒跑情境 → 照樣說", lambda: "no scenario walk" in light(mode=None))
check("真的跑一次:沒有畫面的功能,回報是 None", lambda: world()["uiWalked"] is None)
m.subprocess.run = real_run
print("\n  通過 %d,失敗 %d" % (ok, fail)); sys.exit(1 if fail else 0)
