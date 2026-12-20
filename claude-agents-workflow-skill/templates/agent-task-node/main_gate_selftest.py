#!/usr/bin/env python3
"""mainGate:main 自己的 CI 拿 /task/test 量 main(2026-12-11)—— 跑法:python3 main_gate_selftest.py

aaf 的 Jenkinsfile 在 main 建置最後一格呼叫這個端點(scripts/main-ui-gate.mjs),讀回 blockingReasons
裡的畫面重疊與功能檢查兩道閘 —— 與進化圈同一個入口、同一份判準。呼叫者**就是** main 的 CI,所以:

  · 不可以等這個分支的 CI 落地(_pr_ci):呼叫者自己的 continuous-integration/jenkins/branch 在它
    跑完前永遠是 pending,舊行為是白等 PR_CI_WAIT_SECS(本機 3600 秒)再回 notRun —— 死結。
  · 不可以貼 arcana/sdlc-test 到 main 的 commit(呼叫者貼自己的 ci/main-ui-gates)。
  · 不重跑 Sonar / arch-qube(同一個 main 建置自己就跑)。
  · runner 那一段不變:BRANCH=main、同一個映像。

這支真的走一遍 test_flow(GitHub 與 docker 換成假的),檢查:
  1. mainGate + branch==base、沒有 PR → 上面四件都成立,報告帶 mainGate=true
  2. 對照組:同一個 payload 不帶 mainGate → 照舊等 CI、照舊貼狀態、照舊跑 Sonar / arch-qube
  3. 帶著 PR 網址的 mainGate → 不理(不能變成 PR 跳過自己 CI 的後門)
  4. 分支不是 base 的 mainGate → 不理
  5. runner 沒吐報告時,mainGate 也不貼狀態
SERVER_PY 可指向別份 server.py;指向改之前那份應該紅(對照組)。不打網路、不需要 docker。
"""
import base64, importlib.util, json, os, subprocess, sys
D = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, D); os.environ.setdefault("STUB", "")
SRV = os.environ.get("SERVER_PY", os.path.join(D, "server.py"))
spec = importlib.util.spec_from_file_location("atn_server", SRV); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
ok = fail = 0
def check(l, c):
    global ok, fail
    if c: ok += 1; print("  ✓", l)
    else: fail += 1; print("  ✗", l)

calls = []
def rec(name, ret):
    def f(*a, **k):
        calls.append(name)
        return ret() if callable(ret) else ret
    return f

for f, v in {"_start_pr_backend": lambda repo, branch, base, piid, net: (None, lambda: None),
             # 3A-2 (#125) added a second path that builds and starts a whole stack
             # when the base declares one. Not stubbed, the selftest really built it.
             "_disposable_decl": lambda profile: None,
             "_scenario_autofill": lambda p, stack=None: {"ran": False},
             "_load_profile": lambda p: {"app": {}, "run": {}, "auth": {}, "nav": {}, "flow": {}},
             "_gen_testcases": lambda p: "", "_resolve_testcases": lambda gen, path: ("", "regression"),
             "_testcases_cache_path": lambda p: "", "_sdd_files": lambda p: [],
             "_gen_journeys": lambda p: "", "_gen_api_checks": lambda p: "",
             "_gh_pr_head_ref": lambda url: "feat/x",
             # base 的設定檔要打網路;aaf main 12-12 起宣告了 test.disposableStack,不擋的話這支會
             # 真的 clone、真的起一整套拋棄式後端(12-12 實測:起了 aafd-main-ui-gate 九個容器)。
             # 這裡量的是 mainGate 的判斷,不是堆疊 —— 堆疊有 disposable_stack_selftest。
             "_base_profile": lambda repo, base: {},
             "_touches_backend": lambda *a, **k: False,     # 這兩支會打 gh api 查 PR 檔案清單
             "_touched_flows": lambda p: []}.items():
    setattr(m, f, v)
m._arch_qube = rec("arch_qube", {"applicable": True, "ran": True, "fail": 0, "notRun": 0, "targets": []})
m._sonar = rec("sonar", {"applicable": True, "ran": True, "fail": 0})
m._pr_ci = rec("pr_ci", {"applicable": True, "verdict": "notRun", "summary": "pending"})
m._post_commit_status = rec("post_status", None)

runs = []
unexpected = []
emit = {"report": True}
_real_run = subprocess.run
def fake_run(cmd, *a, **k):
    if isinstance(cmd, list) and cmd[:2] == ["docker", "run"]:
        runs.append(list(cmd))
        out = 'TESTREPORT:{"allPass": false, "total": 1, "passed": 1, "blockingReasons": []}\n' if emit["report"] else "boom\n"
        return subprocess.CompletedProcess(cmd, 0 if emit["report"] else 1, out, "")
    if isinstance(cmd, list) and cmd[:2] == ["docker", "rm"]:
        return subprocess.CompletedProcess(cmd, 0, "", "")
    # 「不打網路、不需要 docker」要真的成立:其他指令一律不放行,記下來讓檢查紅。
    # (以前是 return _real_run(...) —— 沒擋到的呼叫會默默變成真的動作。)
    unexpected.append(cmd if isinstance(cmd, list) else [str(cmd)])
    return subprocess.CompletedProcess(cmd, 1, "", "main_gate_selftest: 不放行真的指令")

def run_test(payload, report=True):
    runs.clear(); calls.clear(); emit["report"] = report
    subprocess.run = fake_run
    try:
        return m.test_flow(dict({"repo": "jrjohn/arcana-ai-bpm", "slug": "main-ui-gate"}, **payload))
    finally:
        subprocess.run = _real_run

def env_of(cmd, name):
    return next((c.split("=", 1)[1] for c in cmd if c.startswith(name + "=")), None)

def b64_env(cmd, name):
    v = env_of(cmd, name)
    return json.loads(base64.b64decode(v)) if v else {}

MAIN = {"branch": "main", "base": "main", "mainGate": True}

print("1. mainGate:main 自己的 CI 在量 main")
rep = run_test(MAIN)
check("跑了 runner,BRANCH=main(量的是 main 的程式)", runs and env_of(runs[0], "BRANCH") == "main")
check("沒有等 CI(_pr_ci 沒被叫 —— 不會等到呼叫者自己)", "pr_ci" not in calls)
check("沒有貼 arcana/sdlc-test", "post_status" not in calls)
check("沒有重跑 Sonar / arch-qube", "sonar" not in calls and "arch_qube" not in calls)
aq, sq = b64_env(runs[0], "ARCH_QUBE_B64"), b64_env(runs[0], "SONAR_B64")
check("交給 runner 的 arch-qube / sonar 是 notApplicable,並寫明原因",
      aq.get("applicable") is False and "mainGate" in aq.get("reason", "")
      and sq.get("applicable") is False and "mainGate" in sq.get("reason", ""))
check("報告帶 mainGate=true", isinstance(rep, dict) and rep.get("mainGate") is True)
check("報告沒有被折進 prCi(沒有假的 notRun)", "prCi" not in rep)

print("2. 對照組:同一個 payload 不帶 mainGate → 行為照舊")
rep = run_test({"branch": "main", "base": "main"})
check("照舊等 CI、照舊貼狀態", "pr_ci" in calls and "post_status" in calls)
check("照舊跑 Sonar / arch-qube", "sonar" in calls and "arch_qube" in calls)
check("報告沒有 mainGate", "mainGate" not in (rep or {}))

print("3. 帶著 PR 網址的 mainGate → 不理")
run_test({"prUrl": json.dumps({"prUrl": "https://github.com/jrjohn/arcana-ai-bpm/pull/9", "branch": "main"}),
          "base": "main", "mainGate": True})
check("照舊等 CI、照舊貼狀態(旗標不能讓 PR 跳過自己的 CI)", "pr_ci" in calls and "post_status" in calls)

print("4. 分支不是 base 的 mainGate → 不理")
run_test({"branch": "feat/x", "base": "main", "mainGate": True})
check("照舊等 CI、照舊貼狀態", "pr_ci" in calls and "post_status" in calls)

print("5. runner 沒吐報告")
rep = run_test(MAIN, report=False)
check("回 allPass=false 與原因", rep.get("allPass") is False and "no TESTREPORT" in rep.get("reason", ""))
check("mainGate 也不貼狀態", "post_status" not in calls)
rep = run_test({"branch": "main", "base": "main"}, report=False)
check("對照組:不帶 mainGate 照舊貼", "post_status" in calls)

print("6. 自己不碰真的東西")
check("整支跑下來沒有任何沒被替身擋下的真指令(找到:%s)" % ([" ".join(map(str, c[:4])) for c in unexpected[:5]] or "無"),
      not unexpected)

print("\n%s —— %d 過 / %d 不過" % ("pass" if not fail else "FAIL", ok, fail))
sys.exit(1 if fail else 0)
