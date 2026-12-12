#!/usr/bin/env python3
"""測試節點真的在牆內測嗎 —— 跑法:python3 disposable_stack_selftest.py

為什麼(2026-12-11,John 選 3A「拉牆」):runner 原本站在本機主堆疊的網路上,PR 的程式碼連得到
主堆疊的 API、引擎、LDAP、MinIO。現在產品在 base ref 宣告 `test.disposableStack`,每次測試起
一整套拋棄式後端,runner 只接那張 internal 網路。

這種改動最容易壞成「看起來接上了」:堆疊起來了、runner 卻還帶著一個主堆疊的 MINIO_URL;
或宣告讀的是 PR 的版本(PR 刪掉宣告就出去了)。所以驗的是**組好的 docker 指令**,不是常數。

  A 組:純函式 —— 專案名、宣告解析、runner 環境裡沒有主堆疊位址、NO_PROXY 涵蓋堆疊內每個名字
  B 組:宣告只讀 base ref
  C 組:test_flow 接線 —— 有宣告:runner 只接拋棄式網路、指令裡沒有任何主堆疊位址、情境走查打開、
        報告帶 disposableStack;截圖搬出;堆疊在 finally 拆掉
  D 組:失敗分流 —— 堆疊起不來 = escalate(不退回主堆疊);PR 後端編不過 = 照舊退回 implement
  E 組:對照 —— 沒宣告走舊路;把 runner 指令換回主網路,C 組的判準必須紅

不連網、不需要 docker、不呼叫 claude:subprocess 與所有外部呼叫都換成假的。
"""
import importlib.util
import json
import os
import sys

D = os.path.dirname(os.path.abspath(__file__))
os.environ.setdefault("AGENT_STUB", "1")
spec = importlib.util.spec_from_file_location("atn_server_disp", os.path.join(D, "server.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

ok = fail = 0


def check(label, cond):
    global ok, fail
    if cond:
        ok += 1
        print("  ✓ %s" % label)
    else:
        fail += 1
        print("  ✗ %s" % label)


# 主堆疊的位址長這樣(與 dashboard/e2e/lib/target-guard.mjs 同源):aaf-* 容器名、本機發布的 port、
# 容器裡連 Mac 的名字。runner 指令裡出現任何一個,牆就破了。
MAIN_MARKERS = ("aaf-", "host.docker.internal", ":8086", ":8081", ":8088", ":8180",
                "arcana-ai-agent-flow_default")


def main_leaks(cmd):
    """docker run 指令裡指向主堆疊的參數。只看值,不看容器自己的名字(--name aaf-test-… 是 runner 自己)。"""
    leaks = []
    for i, a in enumerate(cmd):
        if i > 0 and cmd[i - 1] == "--name":
            continue
        if a.startswith("TESTCASES_B64=") or a.startswith("ARCH_QUBE_B64=") or a.startswith("SONAR_B64="):
            continue
        if a == "aaf-test-runner:local":
            continue  # 映像名,不是位址
        if any(k in a for k in MAIN_MARKERS):
            leaks.append(a)
    return leaks


print("A 組 —— 純函式")
check("專案名以 aafd- 開頭、小寫", m._stack_project("8F3A-Bc12-xyz-0000").startswith("aafd-8f3a-bc12"))
check("專案名:空實例 → aafd-adhoc", m._stack_project("") == "aafd-adhoc")
check("專案名:怪字元被濾掉", m._stack_project("a/b;rm -rf") == "aafd-abrm-rf")
check("宣告:字串形式", m._disposable_decl({"test": {"disposableStack": "deploy/disposable/"}}) ==
      {"dir": "deploy/disposable", "bpmnDir": ""})
check("宣告:物件形式", m._disposable_decl({"test": {"disposableStack": {"dir": "d", "bpmnDir": "b/"}}}) ==
      {"dir": "d", "bpmnDir": "b"})
check("宣告:沒有 → None(其他產品走舊路)", m._disposable_decl({}) is None and m._disposable_decl(None) is None)
check("宣告:dir 空白 → None", m._disposable_decl({"test": {"disposableStack": {"dir": " "}}}) is None)
env = dict(m._disposable_runner_env({"api": m._DISPOSABLE["api"], "net": "aafd-x_stack"}))
check("runner 環境:沒有主堆疊位址", not any(any(k in v for k in MAIN_MARKERS) for v in env.values()))
check("runner 環境:API / 引擎 / MinIO 都是 disposable-*",
      all(env[k].startswith("http://disposable-") for k in ("API_TARGET", "ENGINE_URL", "MINIO_URL")))
check("runner 環境:四種 proxy 變數都指 egress-proxy",
      all(env[k] == "http://egress-proxy:3128" for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")))
noproxy = set(env["NO_PROXY"].split(","))
hosts = {v.split("//")[1].split(":")[0] for v in m._DISPOSABLE.values()}
check("NO_PROXY 涵蓋堆疊內每個名字(否則內部請求被 proxy 拒)", hosts <= noproxy and {"localhost", "127.0.0.1"} <= noproxy)
check("NO_PROXY 不含 github / npm / anthropic(那些要經 proxy)",
      not any(("github" in h or "npm" in h or "anthropic" in h) for h in noproxy))

print("B 組 —— 宣告只讀 base ref")
calls = []
real_run = m.subprocess.run


class R:
    def __init__(self, rc=0, out="", err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


def fake_gh(cmd, **kw):
    calls.append(cmd)
    return R(0, "")
m.subprocess.run = fake_gh
m._base_profile("jrjohn/arcana-ai-bpm", "main")
m.subprocess.run = real_run
check("gh api 帶 ref=main", any("ref=main" in " ".join(c) for c in calls))
check("只問一次(不先問 PR 分支)", len(calls) == 1)
src_tf = open(os.path.join(D, "server.py"), encoding="utf-8").read()
tf_body = src_tf[src_tf.index("def test_flow(payload):"):src_tf.index("# ── UI/UX 稽核的去重識別碼")]
check("test_flow 用 _base_profile 判宣告,不是 _load_profile", "_disposable_decl(_base_profile(repo, base))" in tf_body)


# ── C/D/E:把 test_flow 的外部呼叫全部換成假的,攔下 runner 的 docker 指令 ──────────────
def harness(decl, stack_result, profile_actors="boss,alice"):
    captured = {"runner": None, "legacy": False, "teardown": 0, "evidence": 0, "autofill_stack": "unset",
                "teardown_at_ci": None}
    m._base_profile = lambda repo, base: ({"test": {"disposableStack": decl}} if decl else {})
    m._pr_url_and_branch = lambda payload, recover=False: ("https://github.com/jrjohn/arcana-ai-bpm/pull/9", "feat/x")

    def fake_start(repo, branch, base, piid, d):
        def td():
            captured["teardown"] += 1
        return dict(stack_result), td
    m._start_disposable_stack = fake_start

    def fake_legacy(*a):
        captured["legacy"] = True
        return None, (lambda: None)
    m._start_pr_backend = fake_legacy

    def fake_autofill(payload, stack=None):
        captured["autofill_stack"] = stack
        return {"ran": False}
    m._scenario_autofill = fake_autofill
    m._load_profile = lambda payload: {"app": {}, "run": {}, "auth": {"scenarioActors": profile_actors},
                                       "nav": {}, "flow": {}}
    m._gen_testcases = lambda p: ""
    m._resolve_testcases = lambda gen, path: ("", "regression")
    m._testcases_cache_path = lambda p: "/nonexistent"
    m._sdd_files = lambda p: []
    m._gen_journeys = lambda p: ""
    m._gen_api_checks = lambda p: ""
    m._arch_qube = lambda p: {"applicable": False}
    m._sonar = lambda p: {"applicable": False}
    m._touched_flows = lambda p: []
    def fake_pr_ci(*a, **k):
        # 記下「開始等 PR 的 CI 那一刻,堆疊已經拆了幾次」。
        captured["teardown_at_ci"] = captured["teardown"]
        return {}
    m._pr_ci = fake_pr_ci
    m._fold_ci = lambda rep, ci: None
    m._post_commit_status = lambda *a, **k: None

    def fake_copy(stack, piid):
        captured["evidence"] += 1
        return True
    m._copy_evidence_out = fake_copy

    def fake_run(cmd, **kw):
        if cmd[:3] == ["docker", "run", "--rm"] and "--name" in cmd:
            captured["runner"] = list(cmd)
            return R(0, 'TESTREPORT:{"allPass": true, "total": 1, "passed": 1}\n')
        return R(0, "")
    m.subprocess.run = fake_run
    try:
        out = m.test_flow({"repo": "jrjohn/arcana-ai-bpm", "base": "main", "_piid": "abcd1234-0000"})
    finally:
        m.subprocess.run = real_run
    if isinstance(out, dict) and "testReport" in out and isinstance(out["testReport"], str):
        out = json.loads(out["testReport"])
    return out, captured


def envs(cmd):
    return {a.split("=", 1)[0]: a.split("=", 1)[1] for i, a in enumerate(cmd or [])
            if i > 0 and cmd[i - 1] == "-e" and "=" in a}


OK_STACK = {"ok": True, "project": "aafd-abcd1234-000", "net": "aafd-abcd1234-000_stack",
            "api": m._DISPOSABLE["api"], "prBackend": False, "readApiImage": "main 現成映像",
            "upSecs": 62, "memPeakMiB": 1457, "memSamples": 9}

print("C 組 —— 有宣告:runner 在牆內")
rep, cap = harness({"dir": "deploy/disposable", "bpmnDir": "b"}, OK_STACK)
cmd = cap["runner"] or []
e = envs(cmd)
check("runner 有被叫到", bool(cmd))
check("runner 只接拋棄式網路", cmd[cmd.index("--network") + 1] == OK_STACK["net"] if "--network" in cmd else False)
check("runner 只有一個 --network", cmd.count("--network") == 1)
check("指令裡沒有任何主堆疊位址(%s)" % main_leaks(cmd), not main_leaks(cmd))
check("API_TARGET = disposable-api", e.get("API_TARGET") == m._DISPOSABLE["api"])
check("MINIO_URL = disposable-minio(截圖不直接寫主 MinIO)", e.get("MINIO_URL") == m._DISPOSABLE["minio"])
check("ENGINE_URL = disposable-engine(起單閘的引擎端)", e.get("ENGINE_URL") == m._DISPOSABLE["engine"])
check("UXS_REFERENCE_BASE = disposable-dashboard(ux-scorecard 的對照組在牆內)",
      e.get("UXS_REFERENCE_BASE") == m._DISPOSABLE["dashboard"] == "http://disposable-dashboard")
check("NO_PROXY 含每一個 disposable-* 名字(不然被送去 proxy 擋掉)",
      all(u.split("//")[1].split(":")[0] in e.get("NO_PROXY", "").split(",")
          for k, u in m._DISPOSABLE.items() if k != "proxy"))
check("HTTPS_PROXY 指 egress-proxy", e.get("HTTPS_PROXY") == m._DISPOSABLE["proxy"])
check("每個環境變數只出現一次(重複時 docker 取最後一個,容易藏住舊值)",
      len([a for i, a in enumerate(cmd) if i > 0 and cmd[i - 1] == "-e"]) ==
      len({a.split("=", 1)[0] for i, a in enumerate(cmd) if i > 0 and cmd[i - 1] == "-e"}))
check("情境走查打開(只改前端的 PR 也跑)", e.get("SW_ACTORS") == "boss,alice")
check("情境自動補拿到堆疊", isinstance(cap["autofill_stack"], dict) and cap["autofill_stack"].get("ok"))
check("報告帶 disposableStack(used、峰值)", rep.get("disposableStack", {}).get("used") is True
      and rep["disposableStack"].get("memPeakMiB") == 1457)
check("截圖搬出主 MinIO 一次", cap["evidence"] == 1 and rep["disposableStack"].get("evidenceCopied") is True)
check("堆疊只拆一次(finally 不再拆第二次)", cap["teardown"] == 1)
check("等 PR 的 CI 之前就拆了(不陪著等 Jenkins 排隊)", cap["teardown_at_ci"] == 1)
check("報告的峰值是拆之前量的(disposableStack 在拆之後才組)", "memPeakMiB" in rep.get("disposableStack", {}))
check("沒有走舊路", cap["legacy"] is False)

print("D 組 —— 失敗分流")
rep, cap = harness({"dir": "d"}, {"ok": False, "kind": "env", "reason": "拋棄式後端沒起來(exit 1):x"})
check("堆疊起不來 → escalate", rep.get("disposition") == "escalate")
check("堆疊起不來 → 沒有退回主堆疊跑 runner", cap["runner"] is None and cap["legacy"] is False)
check("堆疊起不來 → 照樣拆(清殘留)", cap["teardown"] == 1)
check("堆疊起不來 → blockingReasons 指名 disposableStack",
      any(b.get("field") == "disposableStack" for b in rep.get("blockingReasons", [])))
rep, cap = harness({"dir": "d"}, {"ok": False, "kind": "compile", "reason": "PR backend build FAILED — 編譯錯誤"})
check("PR 後端編不過 → 不 escalate(改程式修得動,退回 implement)", "disposition" not in rep and rep.get("allPass") is False)

print("E 組 —— 對照")
rep, cap = harness(None, OK_STACK)
cmd = cap["runner"] or []
check("沒宣告 → 走舊路(其他產品不受影響)", cap["legacy"] is True)
check("沒宣告 → runner 在主網路(舊行為,證明 C 組量得到差別)",
      "arcana-ai-agent-flow_default" in cmd and bool(main_leaks(cmd)))
check("沒宣告 → 報告標 used=false", rep.get("disposableStack") == {"used": False})
bad_cmd = list(cap["runner"] or [])
check("判準會紅:主網路的指令被 main_leaks 抓到", bool(main_leaks(bad_cmd)))

print("\ndisposable_stack selftest: %d 過、%d 不符" % (ok, fail))
sys.exit(1 if fail else 0)
