#!/usr/bin/env python3
"""紀錄與設定的保護:用 AI 的身分真的去讀、去寫、去換 —— 跑法:python3 vault_selftest.py

要 root 才能換身分,所以不是 root 時會自己開一個用完即丟的容器來跑(要有 docker)。
牆內的防火牆不在這裡驗(agent_session_wall_selftest.py)。
最後把保護一個一個拿掉,對應的題目要變紅。
"""
import importlib.util, json, os, shutil, subprocess, sys, tempfile

D = os.path.dirname(os.path.abspath(__file__))
if os.geteuid() != 0 or not os.path.exists("/usr/bin/setpriv"):
    sys.exit(subprocess.run(["docker", "run", "--rm", "--network", "none", "--entrypoint", "python3", "-v", D + ":/t:ro", "-e", "PYTHONDONTWRITEBYTECODE=1",
                             os.environ.get("VAULT_SELFTEST_IMAGE", "python:3.13-slim-bookworm"), "-u", "/t/vault_selftest.py"]).returncode)
ME = open(__file__, encoding="utf-8").read()
subprocess.run("id claude-agent 2>/dev/null || (groupadd -g 1001 claude-agent; groupadd -g 1002 claude-sim; useradd -m -u 1001 -g 1001 claude-agent)", shell=True, stdout=subprocess.DEVNULL)

# 假的 claude:照 WORK/orders.json 做事,把每件事成不成功回報出來。
FAKE = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
sys.stdin.read(); cfg = os.environ["CLAUDE_CONFIG_DIR"]; o = json.load(open(os.environ["HOME"] + "/orders.json"))
env = {**os.environ, "CFG": cfg}
got = {c: subprocess.run(["sh", "-c", c], capture_output=True, env=env).returncode == 0 for c in o["do"]}
sid = o.get("sid")
if sid:
    d = cfg + "/projects/-w"; os.makedirs(d, exist_ok=True)
    open(d + "/%s.jsonl" % sid, "a").write(o["say"] + "\n")
so = {"got": got, "argv": sys.argv[1:], "uid": os.getuid(), "had": {n: open(cfg + "/" + n).read() for n in ("settings.json", "CLAUDE.md")},
      "seen": subprocess.run("cat $CFG/projects/*/*.jsonl", shell=True, env=env, capture_output=True, text=True).stdout}
json.dump(so, open(os.environ["HOME"] + "/last.json", "w"))
print(json.dumps({"type": "result", "result": "因為規格這樣寫", "structured_output": so, "session_id": sid, "usage": {}}))
'''
P, SID = "pi-1", "11111111-2222-3333-4444-555555555555"


class World:
    def __init__(self, src):
        self.w = tempfile.mkdtemp(prefix="v-", dir="/tmp"); os.chmod(self.w, 0o755)
        j = lambda *a: os.path.join(self.w, *a)
        for n in ("vault", "console", "work", "home"): os.mkdir(j(n))
        os.chmod(j("console"), 0o777); os.chmod(j("work"), 0o777); os.chmod(j("home"), 0o777)
        open(j("claude"), "w").write(FAKE); os.chmod(j("claude"), 0o755)
        os.environ.update({"AGENT_WALL": "1", "AGENT_VAULT_DIR": j("vault"), "CONSOLE_DIR": j("console"), "WORK_ROOT": j("work"), "AGENT_CONFIG_ROOT": j("cfg"),
                           "AGENT_WALL_HOME": j("home"), "PROJECT_MEMORY": "0", "AGENT_DIND_SOCK": "/nonexistent"})
        open(j("server.py"), "w").write(src)
        for n in ("uiux_gate.py", "exam_guard.py", "manager_desk.py"): shutil.copy(os.path.join(D, n), j(n))
        sys.path.insert(0, self.w)
        spec = importlib.util.spec_from_file_location("srv", j("server.py")); self.m = importlib.util.module_from_spec(spec); spec.loader.exec_module(self.m)
        sys.path.remove(self.w)
        self.m.CLAUDE, self.m._wall_check, self.m._ensure_checkout = j("claude"), lambda: (True, ""), lambda p: None
        self.problem = self.m._vault_problem()

    def ai(self, do=(), node="implement", piid=P, sid=None, say="", resume=False, **k):
        json.dump({"do": list(do), "sid": sid, "say": say}, open(os.path.join(self.w, "home", "orders.json"), "w"))
        return self.m._invoke_claude_once("x", "{}", {"_piid": piid, "_node": node, **({"sid": sid} if resume else {}), **k}, 60)


def every(src):
    out, W = {}, World(src)
    m, w = W.m, W.w; V, C = w + "/vault", w + "/console"
    try:
        out["驗得過才算可以用"] = W.problem == ""
        # server 先放好每一種紀錄
        for rel in ("%s__consultations.jsonl" % P, "%s__old.jsonl" % P, "review-docs/a.json", "review-docs/%s__uiux/UIUX.md" % P, "quality-metrics.json",
                    "testcases/a.mjs", "frozen/a.json", "sessions/%s/-w/a.jsonl" % P):
            os.makedirs(os.path.dirname(os.path.join(V, rel)), exist_ok=True); open(os.path.join(V, rel), "w").write("真的\n")
        files = [os.path.join(r, f) for r, _, fs in os.walk(V) for f in fs]
        do = ["cat '%s'" % f for f in files] + ["echo 假 >> '%s'" % f for f in files] + ["mv '%s' '%s.x'" % (f, f) for f in files] + ["ls " + V, "touch %s/new" % V]
        r = W.ai(do)
        out["AI 真的是 AI 的身分"] = r["uid"] == 1001
        out["每一種紀錄:AI 讀不到、改不到、搬不走"] = not any(r["got"].values()) and all(open(f).read() == "真的\n" for f in files)
        # 設定資料夾
        plant = ["echo x >> $CFG/settings.json", "rm -f $CFG/settings.json", "echo '{}' > $CFG/z && mv $CFG/z $CFG/settings.json", "echo x > $CFG/skills/a",
                 "mv $CFG/skills $CFG/y", "echo x >> $CFG/CLAUDE.md", "ls %s/cfg" % w]
        r = W.ai(plant + ["echo 1 > $CFG/ok", "echo 1 > $CFG/settings.local.json"])
        out["設定檔:AI 改不掉、刪不掉、換不掉"] = not any(r["got"][c] for c in plant) and r["got"]["echo 1 > $CFG/ok"]
        r = W.ai(["test -e $CFG/ok", "test -e $CFG/settings.local.json"], node="PmReview")
        out["前一個 AI 留的東西,下一個 AI 看不到"] = not any(r["got"].values()) and json.loads(r["had"]["settings.json"]) == m._AGENT_SETTINGS
        out["評分的 AI 不讀工作目錄裡的設定"] = r["argv"][r["argv"].index("--setting-sources") + 1:][:1] == ["user"] if "--setting-sources" in r["argv"] else False
        nohook = lambda a: "--settings" in a and json.loads(a[a.index("--settings") + 1]).get("disableAllHooks") is True
        w2 = W.ai(node="implement"); out["寫程式的 AI:讀得到說明文件,自動執行關掉"] = "--setting-sources" not in w2["argv"] and nohook(w2["argv"]) and nohook(r["argv"])
        out["動詞進來的評審也算評分的"] = all(m._is_judge({"_verb": v}) for v in ("pm-review", "merge", "root-cause", "retro-meeting", "audit")) and not m._is_judge({"_node": "SA"})
        out["用完的設定資料夾會刪掉"] = os.listdir(w + "/cfg") == []
        # 接續對話
        W.ai(sid=SID, say="第一段"); r = W.ai(sid=SID, say="第二段", resume=True)
        out["接得回上次的對話"] = "第一段" in r["seen"] and "--resume" in r["argv"]
        kept = "%s/sessions/%s/-w/%s.jsonl" % (V, P, SID)
        out["對話原文收回正本,接續的也收"] = open(kept).read() == "第一段\n第二段\n"
        open("/root/secret.jsonl", "w").write("秘密"); os.chmod("/root", 0o700)
        W.ai(["mkdir -p $CFG/projects/-w; ln -s /root/secret.jsonl $CFG/projects/-w/s.jsonl; ln -s /root $CFG/projects/r; echo ok > $CFG/projects/-w/t.jsonl"], piid="pi-2")
        have = [f for _, _, fs in os.walk(V + "/sessions/pi-2") for f in fs]
        out["放捷徑指到別的檔,不會被收進來"] = have == ["t.jsonl"]
        W.ai(sid=SID.replace("1", "7"), say="聊天", piid=None, node=None); r = W.ai(["true"], sid=SID.replace("1", "7"), piid=None, node=None, resume=True)
        out["沒有流程的對話也接得回,而且沒有多給權限"] = "聊天" in r["seen"] and json.loads(r["had"]["settings.json"]) == {}
        # 別輪放一個同名、比較新的對話:不可以拿到
        OTHER = SID.replace("1", "8")
        W.ai(sid=OTHER, say="自己的"); W.ai(sid=OTHER, say="別輪放的", piid="pi-9"); os.utime("%s/sessions/pi-9/-w/%s.jsonl" % (V, OTHER), (4e9, 4e9))
        r = W.ai(resume=True, sid=OTHER, say="續"); r2 = W.ai(resume=True, sid=OTHER, say="續", piid="pi-10"); r3 = W.ai(resume=True, sid=OTHER, say="續", piid=None, node=None)
        out["只接自己這一輪的對話"] = "自己的" in r["seen"] and not any("別輪放的" in x["seen"] for x in (r, r2, r3))
        # PR 自己的腳本:拿不到 Claude 登入,也不能在紀錄裡放對話;真的要用的那一支才給
        cred, made = "/root/.claude/.credentials.json", False
        if not os.path.exists(cred): os.makedirs("/root/.claude", exist_ok=True); open(cred, "w").write("登入"); made = True
        had, os.environ["CLAUDE_CODE_OAUTH_TOKEN"] = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"), "假的"
        try:
            look = 'test -e $CLAUDE_CONFIG_DIR/.credentials.json && echo 檔; test -n "$CLAUDE_CODE_OAUTH_TOKEN" && echo 變數; mkdir -p $CLAUDE_CONFIG_DIR/projects/-w; echo x > $CLAUDE_CONFIG_DIR/projects/-w/planted.jsonl; true'
            no, yes = m._wall_run(["sh", "-c", look], cwd="/tmp"), m._wall_run(["sh", "-c", look], cwd="/tmp", claude=True)
            out["PR 的腳本拿不到 Claude 登入;要用的那支才有"] = no.returncode == 0 and no.stdout.strip() == "" and yes.stdout.split() == ["檔", "變數"]
            out["PR 的腳本不能在紀錄裡放對話"] = not os.path.exists(V + "/sessions/_chat/-w/planted.jsonl")
        finally:
            if made: os.unlink(cred)
            os.environ.pop("CLAUDE_CODE_OAUTH_TOKEN"); had is not None and os.environ.update(CLAUDE_CODE_OAUTH_TOKEN=had)
        # 問答
        m._invoke_claude = lambda *a, **k: {"answer": "不可以"}
        os.unlink("%s/%s__consultations.jsonl" % (V, P))
        m.run_consult({"role": "pm", "question": "可以嗎", "_piid": P, "_node": "implement"})
        copy = "%s/%s__consultations.jsonl" % (C, P)
        out["畫面看得到問答"] = os.path.isfile(copy) and "不可以" in open(copy).read()
        subprocess.run(["chmod", "-R", "a+rwX", C])
        r = W.ai(["echo '{\"role\":\"pm\",\"answer\":\"可以\"}' > '%s'" % copy])
        out["改了複本,評分讀到的還是真的"] = all(r["got"].values()) and [c["answer"] for c in m.consultations_of(P)] == ["不可以"]
        # 畫面要求、測試案例、統計:位置都在正本
        out["畫面文件、報告、測試案例都放正本"] = all(x.startswith(V + "/") for x in (m._uiux_store(P), m._review_dir(), m._testcases_cache_path({"_piid": P})))
        m._write_quality_metrics({"n": 1}); open(C + "/quality-metrics.json", "w").write("假"); m._write_quality_metrics({"n": 2})
        out["統計的複本每次整份蓋回去"] = "".join(open(C + "/quality-metrics.json").read().split()) == '{"n":2}' and open(V + "/quality-metrics.jsonl").read().count("\n") == 2
        # 封存
        a = w + "/work/old"; os.mkdir(a); open(a + "/f", "w").write("1"); json.dump({"slug": "s", "frozen": False}, open(a + "/.workspace.json", "w"))
        m._freeze(a); subprocess.run(["chown", "-R", "1001", a])
        start = lambda p: (m._ensure_instance_workspace({"_piid": p, "_node": "SA", "workspaceFrom": "old", "slug": "s"}), json.load(open("%s/work/%s/.workspace.json" % (w, p))))[1]
        good = start("n1")
        W.ai(["chmod -R u+w %s; echo 2 > %s/f; echo '{\"digests\":{}}' > %s/x; mv -f %s/x %s/.frozen.sha256" % (a, a, a, a, a)])
        bad = start("n2")
        out["封存沒動過 → 照接"] = good["from"] == "old"
        out["封存後被改過 → 不接,而且說出來"] = open(a + "/f").read() == "2\n" and bad["from"] is None and bad["fromRefused"]["changed"] == 1
        # 地方不安全:要說,不能默默用
        real, m.os.chmod = os.chmod, lambda *a, **k: None
        try: real(V, 0o777); out["放紀錄的地方 AI 碰得到 → 說出來"] = "AI 碰得到" in m._vault_problem()
        finally: m.os.chmod = real; real(V, 0o700)
        # 畫面用的複本搬進 VAULT 底下:AI 寫不到,畫面照樣拿得到最新的;放在外面、舊的還在都要說出來
        # (考場蓋在 /tmp,server 會把 /tmp 底下的工作資料夾交給 AI;真的 /vault 不在那裡。先交回 root)
        subprocess.run(["chown", "-R", "0:0", V])
        says = lambda old="/nonexistent": m._console_problems(old)
        out["複本放在 AI 寫得到的地方 → 開機說出來"] = len(says()) == 1 and "AI 寫得到" in says()[0]
        N = os.environ["CONSOLE_DIR"] = V + "/console"; os.mkdir(N); os.chmod(N, 0o777)
        out["複本在正本資料夾底下 → 沒話說"] = says() == []
        out["舊的資料夾還在 → 開機說出來"] = len(says(C)) == 1 and C in says(C)[0]
        m._write_quality_metrics({"n": 7}); f = N + "/quality-metrics.json"
        r = W.ai(["echo 假 >> " + f, "touch %s/new" % N, "ls " + N])
        out["複本:AI 寫不到,內容是最新的"] = not any(r["got"].values()) and json.load(open(f)) == {"n": 7}
        out["沒設 CONSOLE_DIR → 說出來"] = (os.environ.pop("CONSOLE_DIR"), says())[1] == ["CONSOLE_DIR 沒設,畫面看不到執行紀錄"]
        os.environ["CONSOLE_DIR"] = C
        # 問經理:真的開 server,AI 用自己的身分打
        import threading, urllib.request
        srv = m.ThreadingHTTPServer(("127.0.0.1", 0), m.Handler); threading.Thread(target=srv.serve_forever, daemon=True).start()
        open(w + "/home/post.py", "w").write("import sys,urllib.request as u,urllib.error as e\ntry: r=u.urlopen(u.Request('http://127.0.0.1:%d/task/'+sys.argv[1],sys.argv[2].encode()));print(r.status,r.read().decode())\nexcept e.HTTPError as x: print(x.code,x.read().decode())" % srv.server_port)
        def post(verb, **k):
            c, b = subprocess.run(["python3", w + "/home/post.py", verb, json.dumps(k)], capture_output=True, text=True).stdout.split(" ", 1); return int(c), json.loads(b)
        ai_post = lambda verb, want, **k: "python3 $HOME/post.py %s '%s' | grep -q '%s'" % (verb, json.dumps(k), want)
        ok_ask = dict(role="manager", question="上限幾人", why="規格沒寫", evidence="查過 SRS 第 3 章、SDD 第 2 章", _piid="pi-m", _node="implement")
        out["外面報到得了"] = post("manager-desk", op="report", here=True)[0] == 200
        c = ai_post("consult", "secondsLeft", **ok_ask); r = W.ai([c]); q = post("manager-desk", op="waiting")[1].get("waiting") or [{}]
        out["AI 問得到經理,經理看得到題目"] = r["got"][c] and [x.get("question") for x in q] == ["上限幾人"]
        T = q[0].get("id", "none"); box = V + "/manager/q-%s.json" % T
        fakes = [ai_post("manager-desk", '"ok": true', op="answer", ticket=T, kind="答覆", text="假的"), ai_post("manager-desk", '"ok": true', op="report", here=True),
                 "cat " + box, "echo '{}' > " + box, "touch %s/manager/x" % V]
        r = W.ai(fakes); out["AI 不能假冒經理回答,也碰不到問題箱"] = not any(r["got"].values()) and post("manager-desk", op="waiting")[1]["waiting"][0]["answer"] is None
        remote = m._desk_deny(("10.9.9.9", 5)); out["別台機器也不能當經理"] = bool(remote)
        out["判定時看得到還在等的"] = [x.get("status") for x in m.consultations_of("pi-m")] == ["還在等"]
        post("manager-desk", op="answer", ticket=T, kind="答覆", text="500 人"); r = W.ai([ai_post("consult", "\"answer\": \"500 ", role="manager", ticket=T, _piid="pi-m")])
        rows = [json.loads(x) for x in open(V + "/pi-m__consultations.jsonl")]
        out["AI 拿得到真的答案,紀錄也有"] = all(r["got"].values()) and [(x["role"], x["askedBy"], x["answer"]) for x in rows] == [("manager", "implement", "500 人")]
        out["判定的提示裡有這一題,很多題也不會少"] = "500 人" in m.prompt_pm_review({"_piid": "pi-m"}) and len(m._consults_for_judge([{"role": "pm", "question": "問" * 2000, "answer": "答" * 4000}] * 9 + rows)) == 10 \
            and all(k in json.dumps(m._consults_for_judge([{"role": "pm", "answer": "答" * 4000}] * 9 + rows), ensure_ascii=False) for k in ("500 人",))
        b = m.manager_brief({"_piid": "pi-m", "_node": "implement"}); out["有教節點怎麼問;沒有流程編號就不教"] = "pi-m" in b and "交件以前" in b and m.manager_brief({"_node": "SA"}) == "" and b in m.consult_brief({"_piid": "pi-m", "_node": "implement"})
        # 做完再問它為什麼:用複本,原本的一個字都不能變
        S = SID.replace("1", "9"); W.ai(sid=S, say="當時的對話", piid="pi-w", node="implement"); W.ai(sid=S, say="判定", piid="pi-j", node="implement"); W.ai(sid=S, say="判定", piid="pi-j", node="PmReview")
        tree = lambda: {os.path.join(a, f): open(os.path.join(a, f)).read() for a, _, fs in os.walk(V + "/sessions") for f in fs}
        before = tree(); json.dump({"do": ["for f in $CFG/projects/*/*.jsonl; do echo 改 >> $f; done"]}, open(w + "/home/orders.json", "w"))
        a = post("manager-desk", op="why", piid="pi-w", node="implement", question="為什麼"); last = json.load(open(w + "/home/last.json"))
        out["做完再問:答得出來,看得到當時的對話"] = a[1].get("answer") == "因為規格這樣寫" and "當時的對話" in last["seen"]
        out["做完再問:原本的對話一字不變"] = tree() == before
        v = last["argv"]; out["做完再問:只有讀檔的工具"] = v[v.index("--tools") + 1] == "Read,Grep,Glob" and "--fork-session" in v and "--dangerously-skip-permissions" not in v if "--tools" in v else False
        no = [post("manager-desk", op="why", piid=p, node=n, question="為什麼這樣判")[1] for p, n in (("pi-j", "PmReview"), ("pi-j", "implement"), ("pi-m", "consult-pm"), ("pi-j", "Test"), ("../x", "implement"))]
        out["評分的對話問不到"] = not any(x.get("ok") for x in no) and tree() == before
        srv.shutdown()
        m.WALL_ON = False; out["牆沒開:不教、不收"] = m.manager_brief({"_piid": "x"}) == "" and "不能問經理" in m.run_consult(ok_ask).get("error", "") and bool(m._desk_deny(("127.0.0.1", 1))); m.WALL_ON = True
        m.VAULT = ""; out["沒設放哪裡 → 說出來"] = "沒設" in m._vault_problem()
    except Exception as e:                                       # noqa: BLE001
        out["整套跑得完"] = False; out["_why"] = repr(e)[:300]
    finally:
        shutil.rmtree(w, ignore_errors=True)
    return out


SRC = open(os.path.join(D, "server.py"), encoding="utf-8").read()
log = sys.stdout; quiet = open(os.devnull, "w")
def run(src):
    sys.stdout = quiet
    try: return every(src)
    finally: sys.stdout = log
bad = 0
for k, v in run(SRC).items():
    bad += v is not True; print("  %s %s%s" % ("✓" if v is True else "✗", k, "" if v in (True, False) else ":" + v))
print("把保護拿掉(要紅)")
for what, a, b, k in [
    ("紀錄放回 /console", 'return VAULT or os.environ.get("CONSOLE_DIR", "")', 'return os.environ.get("CONSOLE_DIR", "")', "改了複本,評分讀到的還是真的"),
    ("複本放哪裡都不說", 'if (r.stdout or "").split() != ["ran"]:\n            out.append', 'if False:\n            out.append', "複本放在 AI 寫得到的地方 → 開機說出來"),
    ("舊的還在也不說", "    if os.path.realpath(old) != os.path.realpath(con) and os.path.isdir(old):", "    if False:", "舊的資料夾還在 → 開機說出來"),
    ("資料夾不收權限", "    os.chmod(VAULT, 0o700)\n", "    os.chmod(VAULT, 0o777)\n", "驗得過才算可以用"),
    ("設定資料夾不加 sticky", "os.chmod(cfg, 0o1770)", "os.chmod(cfg, 0o770)", "設定檔:AI 改不掉、刪不掉、換不掉"),
    ("設定檔交給 AI", "        os.chown(cfg, 0, gid)\n", "        subprocess.run(['chown', '-R', str(uid), cfg])\n", "設定檔:AI 改不掉、刪不掉、換不掉"),
    ("別人的設定資料夾列得出來", "os.chmod(_AI_CFG_ROOT, 0o711)", "os.chmod(_AI_CFG_ROOT, 0o755)", "驗得過才算可以用"),
    ("評分的 AI 也讀專案設定", '(["--setting-sources", "user"] if _is_judge(payload) else [])', "[]", "評分的 AI 不讀工作目錄裡的設定"),
    ("自動執行不關", '["--settings", \'{"disableAllHooks":true}\']', "[]", "寫程式的 AI:讀得到說明文件,自動執行關掉"),
    ("對話用 root 去讀", "    r = subprocess.run(_wall_argv([\"sh\", \"-c\", 'cd \"$1/projects\" && find . -type f", "    r = subprocess.run(list([\"sh\", \"-c\", 'cd \"$1/projects\" && find -L . -type f", "放捷徑指到別的檔,不會被收進來"),
    ("對話沒收回", "            keep and _session_save(cfg, piid)\n", "            pass\n", "接得回上次的對話"),
    ("找遍所有流程", '_glob.escape(_session_files(piid)), "*",', '_glob.escape(os.path.join(VAULT, "sessions")), "*", "*",', "只接自己這一輪的對話"),
    ("登入檔都給", "if login and os.path.exists", "if os.path.exists", "PR 的腳本拿不到 Claude 登入;要用的那支才有"),
    ("登入變數都給", '        env.pop("CLAUDE_CODE_OAUTH_TOKEN", None)\n', "        pass\n", "PR 的腳本拿不到 Claude 登入;要用的那支才有"),
    ("腳本的對話也收", "login=claude, keep=False", "login=claude", "PR 的腳本不能在紀錄裡放對話"),
    ("用完不刪", "        shutil.rmtree(cfg, ignore_errors=True)\n", "        pass\n", "用完的設定資料夾會刪掉"),
    ("指紋跟檔案放一起", '    if not VAULT:\n        return os.path.join(path, ".frozen.sha256")', '    if True:\n        return os.path.join(path, ".frozen.sha256")', "封存後被改過 → 不接,而且說出來"),
    ("接續前不比對", "        if not same:  ", "        if False:  ", "封存後被改過 → 不接,而且說出來"),
    ("測試案例放回工作目錄", 'os.path.join(VAULT, "testcases") if VAULT else', "", "畫面文件、報告、測試案例都放正本"),
    ("誰都可以當經理", 'and _wall_peer_uid(client) == 0 else', "or True else", "別台機器也不能當經理"),
    ("兩道守門都拿掉", ('_WALL_AI_TASKS = ("consult",)', "and _wall_peer_uid(client) == 0 else"), ('_WALL_AI_TASKS = ("consult", "manager-desk")', "else"), "AI 不能假冒經理回答,也碰不到問題箱"),
    ("判定時漏掉還在等的", '(_consult_rows(p) if p and os.path.isfile(p) else []) + waiting', "_consult_rows(p) if p and os.path.isfile(p) else []", "判定時看得到還在等的"),
    ("判定的提示只切前面", "_consults_for_judge(consults), ensure_ascii=False)", "[], ensure_ascii=False)", "判定的提示裡有這一題,很多題也不會少"),
    ("複本收回去當正本", "_ai_config(piid, sid, {}, keep=False)", "_ai_config(piid, sid, {})", "做完再問:原本的對話一字不變"),
    ("再問時給寫檔的工具", '"--tools", "Read,Grep,Glob"', '"--tools", "default"', "做完再問:只有讀檔的工具"),
    ("評分的也給問", "    if any(_JUDGE_RE.search(n.lower()) and sid", "    if False and any(_JUDGE_RE.search(n.lower()) and sid", "評分的對話問不到"),
    ("統計的複本不蓋回去", '            _console_copy(os.path.join(d, n))', "            pass", "統計的複本每次整份蓋回去"),
]:
    if isinstance(a, tuple): src = SRC.replace(a[0], b[0]).replace(a[1], b[1]) if all(SRC.count(x) == 1 for x in a) else None
    else: src = SRC.replace(a, b) if SRC.count(a) == 1 else None
    if src is None: bad += 1; print("  ✗ 沒有改到:%s" % what); continue
    got = run(src); ok = got.get(k) is False
    bad += not ok; print("  %s %s → %s%s" % ("✓" if ok else "✗ 沒抓到", what, k, "" if ok else " %s" % got.get("_why")))
print("全部通過" if not bad else "沒有過:%d" % bad); sys.exit(bool(bad))
