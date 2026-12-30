#!/usr/bin/env python3
"""3A-1 牆:AI 工作階段關進牆內(2026-12-11)—— 跑法:python3 agent_session_wall_selftest.py

以前每個 `claude -p`、以及 PR 自帶的 scenario-autofill.py / scenario-matrix.py,都是 root、
帶 server 整份環境(GH_TOKEN、ARCHIVE_PG、UIUX_AUDIT_PASS…)、連得到主堆疊每一個埠。
這支真的走一遍那幾條路(subprocess / iptables 換成假的),檢查:

  A. 防火牆規則(純函式,用一個小的規則求值器逐條走):主堆疊、host.docker.internal、Mac 區網、
     私網的 443 → 拒;公網 443、DNS、本容器 loopback → 放;公網 80 → 拒。dind-wall.sh 的私網清單與它相同。
  B. 立牆:假 iptables 上規則數、掛鉤都對 → up;加規則失敗 → down,而 AI 工作階段**不開**(fail closed)。
  C. _invoke_claude_once:指令前面接 setpriv(claude-agent、no_new_privs、capability 全清);
     環境沒有任何服務密碼 / GH token;AGENT_CLAUDE_GH_TOKEN 有設才給、而且給的是那一把。
  D. scenario-autofill(PR 的檔案):以 claude-agent / claude-sim 群組、白名單環境跑;只在執行期間、
     只對 claude-sim 放行 server 交給它的位址,結束就撤。
  E. scenario-matrix(checkout 裡的檔案):同樣走牆。
  F. :8090 依對端 uid 分權:AI 只能打 consult;root 與外部照舊;查不到身分的本機來源不收;
     從 AI docker 網路那側進來的一律不收。
  G. clone 網址不嵌 token;舊 checkout 的 .git/config 洗得掉;原始碼沒有嵌 token 的寫法(掃描器先驗過舊寫法)。
  H. Dockerfile:裝 iptables、safe.directory、credential helper、crs-sqlite 放在 claude-agent 進得去的地方。
  I. agent-dind 預載:比的是映像層、不是 ID(主機 containerd 映像庫與 dind 傳統映像庫的 ID 永遠不同)。

SERVER_PY 可指向別份 server.py;指向 3A-1 之前那份應該紅(對照組:C/D/E 的環境裡會有 GH_TOKEN)。
不打網路、不需要 docker / iptables / root。
"""
import importlib.util, ipaddress, json, os, re, subprocess, sys, tempfile, types
D = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, D)

FAKE = {"GH_TOKEN": "ghp_SELFTESTserverWRITEtoken000000000001",
        "GITHUB_TOKEN": "ghp_SELFTESTgithubtoken00000000000000002",
        "ARCHIVE_PG": "postgres://archive:SELFTEST-pg-pass@arcana.boo/archive_main",
        "UIUX_AUDIT_PASS": "SELFTEST-uiux-pass",
        "SONARQUBE_TOKEN": "squ_SELFTESTsonartoken",
        "RBAC_SVC_PASS": "SELFTEST-rbac-pass",
        "MINIO_ROOT_PASSWORD": "SELFTEST-minio-pass"}
AI_TOKEN = "sk-ant-oat01-SELFTEST-claude-token-not-real-0003"
AI_GH = "github_pat_SELFTESTreadonly00000000000000000000000000004"
WORK = tempfile.mkdtemp(prefix="wall-selftest-")
SOCK = os.path.join(WORK, "dind", "docker.sock")
os.makedirs(os.path.dirname(SOCK))
open(SOCK, "w").close()
os.environ.update(FAKE)
os.environ.update({"AGENT_WALL": "1", "CLAUDE_CODE_OAUTH_TOKEN": AI_TOKEN, "WORK_ROOT": WORK,
                   "AGENT_DIND_SOCK": SOCK, "AGENT_DIND_HOST": "agent-dind", "PROJECT_MEMORY": "0",
                   "SCENARIO_AUTOFILL": "1", "STUB": "", "AGENT_CONFIG_ROOT": os.path.join(WORK, "cfg")})
os.environ.pop("CONSOLE_DIR", None)
os.environ.pop("AGENT_CLAUDE_GH_TOKEN", None)
SRV = os.environ.get("SERVER_PY", os.path.join(D, "server.py"))
spec = importlib.util.spec_from_file_location("atn_server", SRV)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

ok = fail = 0
def check(label, cond):
    global ok, fail
    if cond:
        ok += 1; print("  ✓", label)
    else:
        fail += 1; print("  ✗", label)

def has(name):
    return hasattr(m, name)

def secret_leaks(env):
    """環境裡出現的服務祕密(值或名字)。"""
    vals = set(FAKE.values())
    hit = sorted(k for k, v in (env or {}).items() if v in vals or k in FAKE)
    return hit

# ── 假的 iptables:記得 chain 與規則,-C / -S 照實回答 ─────────────────────────────
class FakeIPT:
    def __init__(self):
        self.t = {False: {"OUTPUT": []}, True: {"OUTPUT": []}}
        self.fail = None
    def __call__(self, args, v6=False, check=True):
        args = [str(a) for a in args]
        tab, op = self.t[v6], args[0]
        rc, out = 0, ""
        if self.fail and self.fail(args, v6):
            rc = 1
        elif op == "-N":
            rc = 1 if args[1] in tab else 0
            tab.setdefault(args[1], [])
        elif op == "-F":
            if args[1] in tab: tab[args[1]] = []
            else: rc = 1
        elif op == "-A":
            tab.setdefault(args[1], []).append(args[2:])
        elif op == "-I":
            tab.setdefault(args[1], []).insert(0, args[2:])
        elif op == "-D":
            try: tab.get(args[1], []).remove(args[2:])
            except ValueError: rc = 1
        elif op == "-C":
            rc = 0 if args[2:] in tab.get(args[1], []) else 1
        elif op == "-S":
            out = "\n".join("-A %s %s" % (args[1], " ".join(r)) for r in tab.get(args[1], []))
        p = types.SimpleNamespace(returncode=rc, stdout=out, stderr="boom" if rc else "")
        if check and rc:
            raise RuntimeError("iptables %s 失敗" % " ".join(args))
        return p

IPT = FakeIPT()
RESOLVE = {"agent-dind": "172.30.9.2", "aaf-sim-autofill-selftest": "172.22.0.50",
           "aaf-arcana-cloud-rust": "172.22.0.10", "aaf-kogito-bpmn": "172.22.0.11",
           "aaf-data-index": "172.22.0.12",
           "disposable-engine": "172.31.5.11", "disposable-api": "172.31.5.10",
           "disposable-data-index": "172.31.5.12"}
if has("_ipt"):
    m._ipt = IPT
    m._wall_resolve = lambda h: RESOLVE.get(h)
    m._wall_ids = lambda: (1001, 1001, 1002)
    m._SETPRIV = sys.executable          # 只要「存在」;不會真的執行
# 放紀錄的地方要真的換身分才驗得到 —— 那在 vault_selftest.py(容器裡、root)。這裡只看有沒有接上。
VAULT_SAYS = [""]
m._vault_problem = lambda: VAULT_SAYS[0]
m._session_save = lambda cfg, piid: 0
m.os.chown = lambda *a, **k: None

# ── A. 規則求值器 ─────────────────────────────────────────────────────────────────
def verdict(rules, dst, port, proto="tcp", out_if="eth0", gid=1001, chains=None):
    """照 iptables 的語意逐條走:第一條命中的決定結果。走完沒命中 = 不擋(OUTPUT 預設 ACCEPT)。"""
    return _walk(rules, dst, port, proto, out_if, gid, chains or {}) or "ACCEPT"

def _walk(rules, dst, port, proto, out_if, gid, chains):
    """-j 到子 chain:命中 ACCEPT/REJECT 就結束,走完沒命中(None)就回來繼續下一條。"""
    ip = ipaddress.ip_address(dst)
    for r in rules:
        a = list(r); match = True
        i = 0
        while i < len(a):
            k = a[i]
            if k == "-d":
                if ip not in ipaddress.ip_network(a[i + 1], strict=False): match = False
                i += 2
            elif k == "-o":
                if a[i + 1] != out_if: match = False
                i += 2
            elif k == "-p":
                if a[i + 1] != proto: match = False
                i += 2
            elif k == "--dport":
                if int(a[i + 1]) != port: match = False
                i += 2
            elif k == "-m":
                if a[i + 1] == "conntrack":       # 新連線,不是回應
                    match = False; i = len(a)
                elif a[i + 1] == "owner":
                    i += 2
                    if a[i] == "--gid-owner":
                        if int(a[i + 1]) != gid: match = False
                        i += 2
                else:
                    i += 2
            elif k == "-j":
                tgt = a[i + 1]
                if match:
                    if tgt in ("ACCEPT", "REJECT", "DROP"):
                        return tgt
                    if tgt in chains:
                        v = _walk(chains[tgt], dst, port, proto, out_if, gid, chains)
                        if v:
                            return v
                i += 2
            else:
                i += 1
    return None

print("A. 防火牆規則")
if has("_wall_rules"):
    R = m._wall_rules()
    C = {"AGENT_WALL_TMP": [], "AGENT_WALL_DYN": [["-d", "172.30.9.2/32", "-j", "ACCEPT"]]}
    cases = [  # (說明, 目的地, 埠, 期望, out_if)
        ("主堆疊 aaf-* 容器 172.22.0.10:8080", "172.22.0.10", 8080, "REJECT", "eth0"),
        ("主堆疊 Data Index 172.22.0.12:8080", "172.22.0.12", 8080, "REJECT", "eth0"),
        ("host.docker.internal 192.168.65.254:8086", "192.168.65.254", 8086, "REJECT", "eth0"),
        ("Mac 區網 IP 192.168.1.23:8086", "192.168.1.23", 8086, "REJECT", "eth0"),
        ("Mac 區網 10.0.0.23:8081", "10.0.0.23", 8081, "REJECT", "eth0"),
        ("私網的 443 也拒(10.1.2.3:443)", "10.1.2.3", 443, "REJECT", "eth0"),
        ("link-local / 雲端 metadata 169.254.169.254:80", "169.254.169.254", 80, "REJECT", "eth0"),
        ("公網 80 拒(只開 443)", "104.18.0.1", 80, "REJECT", "eth0"),
        ("Anthropic 160.79.104.10:443", "160.79.104.10", 443, "ACCEPT", "eth0"),
        ("GitHub 140.82.112.3:443", "140.82.112.3", 443, "ACCEPT", "eth0"),
        ("npm registry 104.16.1.34:443", "104.16.1.34", 443, "ACCEPT", "eth0"),
        ("docker 內建 DNS 127.0.0.11", "127.0.0.11", 53, "ACCEPT", "lo"),
        ("本容器 loopback(AI 自己的 ng test)127.0.0.1:9876", "127.0.0.1", 9876, "ACCEPT", "lo"),
        ("AI 自己的 docker(agent-dind 172.30.9.2:5432)", "172.30.9.2", 5432, "ACCEPT", "eth1"),
    ]
    for label, dst, port, want, oif in cases:
        got = verdict(R, dst, port, out_if=oif, chains=C)
        check("%s → %s(得到 %s)" % (label, want, got), got == want)
    check("對照:求值器對「沒有牆」(空規則)判 172.22.0.10:8080 為放行 —— 它看得出差別",
          verdict([], "172.22.0.10", 8080) == "ACCEPT")
    check("最後一條是全拒", R[-1] == ["-j", "REJECT"])
    try:
        sh = open(os.path.join(D, "dind", "dind-wall.sh"), encoding="utf-8").read()
        priv = re.search(r'^PRIV="([^"]+)"', sh, re.M).group(1).split()
    except (OSError, AttributeError):
        priv = None
    check("dind-wall.sh 的私網清單與 server.py 相同", priv == list(m._WALL_PRIVATE))
else:
    check("server.py 有 _wall_rules(3A-1 之前沒有)", False)

# ── B. 立牆 / 失敗就關 ─────────────────────────────────────────────────────────────
print("B. 立牆與失敗就關")
real_geteuid = os.geteuid
if has("_wall_setup"):
    os.geteuid = lambda: 0
    try:
        up, why = m._wall_setup()
    finally:
        os.geteuid = real_geteuid
    check("假 iptables 上立得起來(%s)" % why, up)
    check("OUTPUT 依 uid 1001 接到 AGENT_WALL", ["-m", "owner", "--uid-owner", "1001", "-j", "AGENT_WALL"] in IPT.t[False]["OUTPUT"])
    check("AGENT_WALL 規則數 = _wall_rules()", len(IPT.t[False]["AGENT_WALL"]) == len(m._wall_rules()))
    check("agent-dind 的位址寫進動態放行", ["-d", "172.30.9.2/32", "-j", "ACCEPT"] in IPT.t[False]["AGENT_WALL_DYN"])
    check("IPv6 也接上(只留回應與 lo)", any(r[-1] == "AGENT_WALL6" for r in IPT.t[True]["OUTPUT"]))
    VAULT_SAYS[0] = "AI 碰得到放紀錄的地方"
    os.geteuid = lambda: 0
    try:
        up1, why1 = m._wall_setup()
    finally:
        os.geteuid = real_geteuid
    check("放紀錄的地方 AI 碰得到 → 判 down(%s)" % why1, not up1 and "AI 碰得到" in why1)
    VAULT_SAYS[0] = ""
    # 失敗:加規則就報錯
    bad = FakeIPT()
    bad.fail = lambda args, v6: args[0] == "-A" and args[1] == "AGENT_WALL"
    m._ipt = bad
    os.geteuid = lambda: 0
    try:
        up2, why2 = m._wall_setup()
    finally:
        os.geteuid = real_geteuid
    check("規則加不上去 → 判 down(%s)" % why2, not up2)
    ran = []
    real_run = subprocess.run
    subprocess.run = lambda *a, **k: ran.append(a) or types.SimpleNamespace(returncode=0, stdout="{}", stderr="")
    try:
        m._invoke_claude_once("x", "{}", {}, 30)
        refused = None
    except Exception as e:  # noqa: BLE001
        refused = str(e)
    r97 = m._wall_run(["python3", "x.py"], cwd=WORK)
    subprocess.run = real_run
    check("牆 down 時 AI 工作階段不開(%s)" % (refused or "竟然開了"), bool(refused) and "牆" in refused
          and not any("claude" in " ".join(map(str, x[0])) for x in ran if x))
    check("牆 down 時 PR 的腳本也不跑(rc=%s)" % r97.returncode, r97.returncode == 97)
    m._ipt = IPT
    os.geteuid = lambda: 0
    try:
        m._wall_setup()
    finally:
        os.geteuid = real_geteuid
else:
    check("server.py 有 _wall_setup(3A-1 之前沒有)", False)

# ── C. _invoke_claude_once ───────────────────────────────────────────────────────
print("C. claude -p 的身分與環境")
RESULT = {"type": "result", "subtype": "success", "is_error": False, "structured_output": {"reply": "ok"},
          "usage": {"input_tokens": 1, "output_tokens": 1}, "session_id": "s1"}
seen = []
def fake_run(cmd, *a, **k):
    cmd = [str(x) for x in cmd]
    seen.append({"cmd": cmd, "env": k.get("env"), "cwd": k.get("cwd")})
    if cmd[:1] in (["find"], ["chown"]):
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
    return types.SimpleNamespace(returncode=0, stdout=json.dumps(RESULT), stderr="")
real_run = subprocess.run
subprocess.run = fake_run
def claude_call(payload):
    seen.clear()
    try:
        m._invoke_claude_once("回答 ok", json.dumps({"type": "object"}), payload, 30)
        err = None
    except Exception as e:  # noqa: BLE001
        err = e
    calls = [s for s in seen if any(x.endswith("claude") or x == m.CLAUDE for x in s["cmd"])]
    return (calls[-1] if calls else {}), err

call, err = claude_call({"_piid": "pi-selftest", "_node": "SA", "skip_permissions": True})
cmd, env = call.get("cmd") or [], call.get("env") or {}
check("沒丟例外(%s)" % (err or "無"), err is None)
check("指令前面接 setpriv,降成 uid 1001", cmd[:3] == [m.__dict__.get("_SETPRIV", "?"), "--reuid", "1001"])
check("no_new_privs、capability 全清", "--no-new-privs" in cmd and "--bounding-set=-all" in cmd and "--inh-caps=-all" in cmd)
check("真正的 claude 指令在 -- 之後原封不動", "--" in cmd and cmd[cmd.index("--") + 1] == m.CLAUDE and "-p" in cmd)
check("環境沒有任何服務祕密(找到:%s)" % (secret_leaks(env) or "無"), not secret_leaks(env))
check("環境沒有 GH_TOKEN(沒設 AGENT_CLAUDE_GH_TOKEN 時)", "GH_TOKEN" not in env)
check("有 Claude 的 token", env.get("CLAUDE_CODE_OAUTH_TOKEN") == AI_TOKEN)
check("HOME 是 claude-agent 自己的、不是 /root", env.get("HOME") and not env["HOME"].startswith("/root"))
check("DOCKER_HOST 指向 AI 自己的 docker(agent-dind)", env.get("DOCKER_HOST") == "unix://" + SOCK)
check("CLAUDE_CONFIG_DIR 是這個實例的(不是 /root/.claude)", (env.get("CLAUDE_CONFIG_DIR") or "").startswith(WORK))
check("有流程編號(docker 守門員要用)", env.get("ARCANA_PIID") == "pi-selftest")
extra = sorted(set(env) - set(getattr(m, "_WALL_ENV_KEEP", ())) - {"HOME", "USER", "LOGNAME", "DOCKER_HOST", "CLAUDE_CONFIG_DIR", "IS_SANDBOX", "ARCANA_PIID"})
check("環境只有白名單裡的(多出:%s)" % (extra or "無"), not extra)
os.environ["AGENT_CLAUDE_GH_TOKEN"] = AI_GH
call, err = claude_call({"_piid": "pi-selftest", "_node": "PmReview"})
env = call.get("env") or {}
check("設了 AGENT_CLAUDE_GH_TOKEN → 給的是那一把(不是 server 的)", env.get("GH_TOKEN") == AI_GH)
os.environ.pop("AGENT_CLAUDE_GH_TOKEN")
call, err = claude_call({})          # 沒有 _piid 的呼叫(對話、表單助手)
env, cwd = call.get("env") or {}, call.get("cwd")
check("沒有 _piid 的呼叫:cwd 不是 /root(claude-agent 進不去)(%s)" % cwd, cwd and not str(cwd).startswith("/root"))
check("沒有 _piid 的呼叫:也有自己的 CLAUDE_CONFIG_DIR", (env.get("CLAUDE_CONFIG_DIR") or "").startswith(WORK))
subprocess.run = real_run

# ── C2. GitHub App 安裝 token(2026-12-20)────────────────────────────────────────
# fine-grained PAT 讀不到私人 repo 的 Actions 檢查 → 改由 App 換 1 小時唯讀 token。真的簽 JWT(openssl
# 現產一把 RSA 測試金鑰、再用公鑰驗);GitHub 那一端換成假的 urlopen(不打網路)。
print("C2. GitHub App 安裝 token")
if hasattr(m, "_ai_gh_token") and hasattr(m, "_gh_app_jwt"):
    import base64 as _b64, datetime as _dt, urllib.request as _ur
    KEYF, PUBF = os.path.join(WORK, "app-test.pem"), os.path.join(WORK, "app-test.pub")
    real_run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", KEYF],
             capture_output=True, check=True)
    real_run(["openssl", "pkey", "-in", KEYF, "-pubout", "-out", PUBF], capture_output=True, check=True)
    KEY = open(KEYF, "rb").read()
    APP_TOK = "ghs_SELFTESTappINSTALLtoken-0000.0000_0000000000000000000000000005"

    def jwt_ok(jwt):
        """(簽章用公鑰驗得過, payload)"""
        h, b, sig = jwt.split(".")
        pad = lambda x: x + "=" * (-len(x) % 4)
        sigf = os.path.join(WORK, "jwt.sig")
        open(sigf, "wb").write(_b64.urlsafe_b64decode(pad(sig)))
        r = real_run(["openssl", "dgst", "-sha256", "-verify", PUBF, "-signature", sigf],
                     input=("%s.%s" % (h, b)).encode(), capture_output=True)
        return r.returncode == 0, json.loads(_b64.urlsafe_b64decode(pad(b)))

    good, pl = jwt_ok(m._gh_app_jwt("12345", KEY, now=1_800_000_000))
    check("JWT 簽章用公鑰驗得過(金鑰經 pipe 交給 openssl)", good)
    check("JWT 的 iss 是 App ID、效期 ≤ 10 分鐘(%s)" % pl, pl.get("iss") == "12345" and 0 < pl["exp"] - pl["iat"] <= 600)

    reqs, resp = [], {}
    class _R:
        def __init__(self, body): self.body = body
        def read(self): return self.body
        def __enter__(self): return self
        def __exit__(self, *a): return False
    def fake_urlopen(req, timeout=None):
        reqs.append(req)
        if resp.get("raise"):
            raise OSError("selftest: GitHub 連不上")
        return _R(json.dumps(resp["body"]).encode())
    def gh_resp(perms=None, secs=3600):
        exp = _dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(seconds=secs)
        return {"token": APP_TOK, "expires_at": exp.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "permissions": perms or dict(m._GH_APP_PERMS)}
    real_urlopen, real_jwt_fn = _ur.urlopen, m._gh_app_jwt
    _ur.urlopen = fake_urlopen
    os.environ.update({"AGENT_GH_APP_ID": "12345", "AGENT_GH_APP_INSTALLATION_ID": "678",
                       "AGENT_GH_APP_KEY_B64": _b64.b64encode(KEY).decode()})
    try:
        m._GH_APP_CACHE.update(token="", exp=0.0)
        resp.update(body=gh_resp())
        tok = m._ai_gh_token(3300)
        check("App 有設 → 給的是換來的安裝 token", tok == APP_TOK)
        r0 = reqs[0] if reqs else None
        body = json.loads(r0.data) if r0 else {}
        check("打的是 POST /app/installations/678/access_tokens(%s)" % (r0 and r0.full_url),
              r0 is not None and r0.get_method() == "POST" and r0.full_url.endswith("/app/installations/678/access_tokens"))
        check("要的權限全是 read、含 checks(%s)" % body.get("permissions"),
              body.get("permissions", {}).get("checks") == "read"
              and set(body.get("permissions", {}).values()) == {"read"})
        auth = (r0.get_header("Authorization") or "") if r0 else ""
        check("帶的 JWT 用 App 金鑰簽、驗得過", auth.startswith("Bearer ") and jwt_ok(auth[7:])[0])
        n = len(reqs)
        check("短工作(600 秒)→ 用快取、不重換", m._ai_gh_token(600) == APP_TOK and len(reqs) == n)
        check("剩的時間不夠這次的時限(3550 秒)→ 重換", m._ai_gh_token(3550) == APP_TOK and len(reqs) == n + 1)

        m._GH_APP_CACHE.update(token="", exp=0.0)
        resp.update(body=gh_resp(perms=dict(m._GH_APP_PERMS, contents="write")))
        check("回來的權限有 write → 不給(fail closed)", m._ai_gh_token(600) == "")
        resp["raise"] = True
        check("GitHub 連不上 → 不給", m._ai_gh_token(600) == "")
        resp.pop("raise")

        # 經過真正的 _invoke_claude_once:App 換不到時,環境裡也不能出現 server 的 GH_TOKEN 或舊 PAT
        os.environ["AGENT_CLAUDE_GH_TOKEN"] = AI_GH
        subprocess.run = fake_run                  # 底下 openssl 也是假的 → 簽章換成固定值,只測「換 token」這段
        m._gh_app_jwt = lambda *a, **k: "h.b.s"
        m._GH_APP_CACHE.update(token="", exp=0.0)
        resp["raise"] = True
        call, err = claude_call({"_piid": "pi-selftest", "_node": "Merge"})
        env = call.get("env") or {}
        check("App 換不到 → 環境沒有 GH_TOKEN(不退回 server 的、也不退回舊 PAT)", "GH_TOKEN" not in env)
        resp.pop("raise")
        resp.update(body=gh_resp())
        m._GH_APP_CACHE.update(token="", exp=0.0)
        call, err = claude_call({"_piid": "pi-selftest", "_node": "Merge"})
        env = call.get("env") or {}
        check("App 跟 PAT 都有設 → AI 拿到的是 App 的 token", env.get("GH_TOKEN") == APP_TOK)
        check("AI 環境沒有 App 金鑰 / App 設定", not any(k.startswith("AGENT_GH_APP") for k in env))
        subprocess.run = real_run

        red = m._redact_secrets("t=%s k=%s" % (APP_TOK, os.environ["AGENT_GH_APP_KEY_B64"]))
        check("App token 與金鑰都會被遮(console / 報告)", APP_TOK not in red and os.environ["AGENT_GH_APP_KEY_B64"] not in red)
        other = "ghs_SELFTESTolderTOKEN-1111.2222_33333333333333333333333333333333"
        check("不在快取裡的舊 App token(含 - . _)整串遮掉", other[4:] not in m._SECRET_SHAPES.sub("<r>", "x " + other + " y"))
    finally:
        subprocess.run = real_run
        _ur.urlopen = real_urlopen
        m._gh_app_jwt = real_jwt_fn
        for k in ("AGENT_GH_APP_ID", "AGENT_GH_APP_INSTALLATION_ID", "AGENT_GH_APP_KEY_B64", "AGENT_CLAUDE_GH_TOKEN"):
            os.environ.pop(k, None)
        m._GH_APP_CACHE.update(token="", exp=0.0)
else:
    check("server.py 有 _ai_gh_token / _gh_app_jwt(12-20 之前沒有)", False)

# ── D. scenario-autofill ─────────────────────────────────────────────────────────
print("D. scenario-autofill(PR 的檔案)")
FLOWSIM = os.path.join(WORK, "flow-sim")
open(FLOWSIM, "w").close()
os.environ["FLOW_SIM_BIN"] = FLOWSIM
m._touched_flows = lambda p: ["leave"]
m._pr_url_and_branch = lambda p: ("https://github.com/jrjohn/arcana-ai-bpm/pull/1", "feat/x")
af = {}
def fake_run2(cmd, *a, **k):
    cmd = [str(x) for x in cmd]
    out = ""
    if cmd[:1] == [FLOWSIM]:
        out = json.dumps({"scenarioSchema": 2})
    elif cmd[:2] == ["git", "clone"]:
        af["clone"] = cmd
        dst = cmd[-1]
        os.makedirs(os.path.join(dst, "scripts"), exist_ok=True)
        open(os.path.join(dst, "scripts", "scenario-autofill.py"), "w").close()
    elif cmd[:2] == ["docker", "run"] and "curlimages/curl:latest" in cmd:
        out = "200"
    elif any(x.endswith("scenario-autofill.py") for x in cmd):
        af["cmd"], af["env"] = cmd, k.get("env")
        af["tmp_during"] = [list(r) for r in IPT.t[False].get("AGENT_WALL_TMP", [])]
        out = "無需自動補"
    return types.SimpleNamespace(returncode=0, stdout=out, stderr="")
subprocess.run = fake_run2
try:
    res = m._scenario_autofill({"_piid": "selftest", "repo": "jrjohn/arcana-ai-bpm"})
except Exception as e:  # noqa: BLE001
    res = {"error": str(e)}
subprocess.run = real_run
acmd, aenv = af.get("cmd") or [], af.get("env") or {}
check("autofill 有跑到(%s)" % res, bool(acmd))
check("以 setpriv 降成 uid 1001、主群組 claude-sim(1002)", acmd[:5] == [m.__dict__.get("_SETPRIV", "?"), "--reuid", "1001", "--regid", "1002"])
check("環境沒有任何服務祕密(找到:%s)" % (secret_leaks(aenv) or "無"), not secret_leaks(aenv))
check("環境沒有 GH_TOKEN", "GH_TOKEN" not in aenv)
check("server 交給它的位址還在(SIM_ENGINE_URL)", "SIM_ENGINE_URL" in aenv)
tmp = af.get("tmp_during") or []
check("執行期間:只對 claude-sim(gid 1002)放行它的引擎 172.22.0.50:8080",
      ["-d", "172.22.0.50/32", "-p", "tcp", "--dport", "8080", "-m", "owner", "--gid-owner", "1002", "-j", "ACCEPT"] in tmp)
check("執行期間的放行全部只認 gid 1002", bool(tmp) and all("--gid-owner" in r and r[r.index("--gid-owner") + 1] == "1002" for r in tmp))
check("結束後臨時放行撤乾淨", IPT.t[False].get("AGENT_WALL_TMP", ["?"]) == [])
check("其他 AI 工作階段(gid 1001)在同一時間仍連不到那個引擎",
      verdict(m._wall_rules() if has("_wall_rules") else [], "172.22.0.50", 8080, gid=1001,
              chains={"AGENT_WALL_TMP": tmp, "AGENT_WALL_DYN": []}) == "REJECT")
check("clone 網址沒有 token", af.get("clone") and not any("@" in x and "github.com" in x for x in af["clone"]))

# D2. 拋棄式堆疊那條路(3A-2 與 3A-1 合併後):同樣走牆,不能把整份環境交出去。
#     合併時抓到:3A-2 這條路原本是 dict(os.environ) + update —— 牆開著也會把 server 的祕密全給 PR 的腳本。
af.clear()
subprocess.run = fake_run2
try:
    res2 = m._scenario_autofill({"_piid": "selftest", "repo": "jrjohn/arcana-ai-bpm"},
                                stack={"ok": True, "net": "aafd-selftest_stack", "api": "http://disposable-api:8080"})
except Exception as e:  # noqa: BLE001
    res2 = {"error": str(e)}
subprocess.run = real_run
acmd2, aenv2 = af.get("cmd") or [], af.get("env") or {}
check("拋棄式那條路:autofill 有跑到(%s)" % res2, bool(acmd2))
check("拋棄式那條路:也以 setpriv 降成 uid 1001 / gid 1002", acmd2[:5] == [m.__dict__.get("_SETPRIV", "?"), "--reuid", "1001", "--regid", "1002"])
check("拋棄式那條路:環境沒有任何服務祕密(找到:%s)" % (secret_leaks(aenv2) or "無"), not secret_leaks(aenv2))
check("拋棄式那條路:環境沒有 GH_TOKEN", "GH_TOKEN" not in aenv2)
check("拋棄式那條路:位址是 disposable-*(SIM_ENGINE_URL=%s)" % aenv2.get("SIM_ENGINE_URL"),
      aenv2.get("SIM_ENGINE_URL") == "http://disposable-engine:8080" and aenv2.get("SIM_API_URL") == "http://disposable-api:8080")
tmp2 = af.get("tmp_during") or []
check("拋棄式那條路:執行期間只對 gid 1002 放行拋棄式引擎 172.31.5.11:8080",
      ["-d", "172.31.5.11/32", "-p", "tcp", "--dport", "8080", "-m", "owner", "--gid-owner", "1002", "-j", "ACCEPT"] in tmp2)
check("拋棄式那條路:結束後臨時放行撤乾淨", IPT.t[False].get("AGENT_WALL_TMP", ["?"]) == [])

# ── E. scenario-matrix ───────────────────────────────────────────────────────────
print("E. scenario-matrix(checkout 裡的檔案)")
wd = os.path.join(WORK, "pi-x", "repo")
os.makedirs(os.path.join(wd, "scripts"), exist_ok=True)
open(os.path.join(wd, "scripts", "scenario-matrix.py"), "w").close()
m._load_profile = lambda p: {"flow": {}, "app": {}, "run": {}, "auth": {}, "nav": {}}
sm = {}
def fake_run3(cmd, *a, **k):
    cmd = [str(x) for x in cmd]
    if any(x.endswith("scenario-matrix.py") for x in cmd):
        sm["cmd"], sm["env"] = cmd, k.get("env")
        return types.SimpleNamespace(returncode=0, stdout=json.dumps({"cellsRequired": {"leave": ["who"]}}), stderr="")
    return types.SimpleNamespace(returncode=0, stdout="", stderr="")
subprocess.run = fake_run3
cells = m._required_cells({}, wd)
subprocess.run = real_run
check("結果照舊(%s)" % cells, cells == {"leave": ["who"]})
check("以 setpriv 降成 uid 1001", (sm.get("cmd") or [])[:3] == [m.__dict__.get("_SETPRIV", "?"), "--reuid", "1001"])
check("環境沒有任何服務祕密(找到:%s)" % (secret_leaks(sm.get("env")) or "無"), not secret_leaks(sm.get("env")))

# ── F. :8090 依對端 uid 分權 ──────────────────────────────────────────────────────
print("F. :8090 只讓 AI 打 consult")
if has("_wall_gate"):
    proc = os.path.join(WORK, "tcp")
    with open(proc, "w") as f:
        f.write("  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n")
        f.write("   0: 0100007F:C350 0100007F:1F9A 01 00000000:00000000 00:00000000 00000000  1001        0 1 1\n")
        f.write("   1: 0100007F:C351 0100007F:1F9A 01 00000000:00000000 00:00000000 00000000     0        0 2 1\n")
    check("/proc/net/tcp 解析:127.0.0.1:50000 的對端 uid = 1001", m._wall_peer_uid(("127.0.0.1", 50000), proc) == 1001)
    check("/proc/net/tcp 解析:127.0.0.1:50001 的對端 uid = 0", m._wall_peer_uid(("127.0.0.1", 50001), proc) == 0)
    check("/proc/net/tcp 解析:外部來源查不到 → None", m._wall_peer_uid(("172.22.0.7", 41000), proc) is None)
    UID = {50000: 1001, 50001: 0}
    m._wall_peer_uid = lambda c, proc_tcp=None: UID.get(c[1]) if str(c[0]).startswith("127.") else None
    g = m._wall_gate
    check("AI → implement:拒", bool(g(("127.0.0.1", 50000), "127.0.0.1", "POST", "implement")))
    check("AI → publish-flow:拒", bool(g(("127.0.0.1", 50000), "127.0.0.1", "POST", "publish-flow")))
    check("AI → consult:放", g(("127.0.0.1", 50000), "127.0.0.1", "POST", "consult") is None)
    check("root(本機)→ implement:放", g(("127.0.0.1", 50001), "127.0.0.1", "POST", "implement") is None)
    check("worker(外部)→ implement:放", g(("172.22.0.7", 41000), "172.22.0.9", "POST", "implement") is None)
    check("本機來源但查不到身分 → 拒", bool(g(("127.0.0.1", 59999), "127.0.0.1", "POST", "implement")))
    side = (m._WALL_STATE.get("dindSideIps") or [None])[0]
    m._WALL_STATE["dindSideIps"] = [side or "172.30.9.3"]
    check("從 AI docker 網路那側進來 → 連 GET 都拒", bool(g(("172.30.9.2", 41000), m._WALL_STATE["dindSideIps"][0], "GET")))
else:
    check("server.py 有 _wall_gate(3A-1 之前沒有)", False)

# ── G. token 不進 checkout ───────────────────────────────────────────────────────
print("G. clone 網址不嵌 token")
OLD = re.compile(r'x-access-token:%s@|"x-access-token:"\s*\+|x-access-token:\{')
check("掃描器認得舊寫法(對照)", bool(OLD.search('url = "https://x-access-token:%s@github.com/%s" % (t, r)'))
      and bool(OLD.search('auth = "x-access-token:" + os.environ["GH_TOKEN"] + "@"')))
src = open(SRV, encoding="utf-8").read()
found = ["%d" % (src.count("\n", 0, mt.start()) + 1) for mt in OLD.finditer(src)]
check("server.py 沒有嵌 token 的 clone 網址(找到第 %s 行)" % (",".join(found) or "無"), not found)
if has("_gh_url"):
    check("_gh_url 不帶帳密", "@" not in m._gh_url("jrjohn/arcana-ai-bpm"))
    repo = os.path.join(WORK, "old-ckout")
    os.makedirs(os.path.join(repo, ".git"))
    with open(os.path.join(repo, ".git", "config"), "w") as f:
        f.write('[core]\n\tbare = false\n[remote "origin"]\n\turl = https://x-access-token:%s@github.com/jrjohn/x\n'
                '\tfetch = +refs/heads/*:refs/remotes/origin/*\n' % FAKE["GH_TOKEN"])
    changed = m._wall_scrub_remote(repo)
    cfg = open(os.path.join(repo, ".git", "config")).read()
    check("舊 checkout 的 token 洗掉了", changed and FAKE["GH_TOKEN"] not in cfg and "url = https://github.com/jrjohn/x" in cfg)
    check("其他設定原樣保留", "bare = false" in cfg and "fetch = +refs/heads/*" in cfg)
else:
    check("server.py 有 _gh_url(3A-1 之前沒有)", False)

# ── H. Dockerfile ────────────────────────────────────────────────────────────────
print("H. Dockerfile")
try:
    df = open(os.path.join(os.path.dirname(SRV), "Dockerfile"), encoding="utf-8").read()
except OSError:
    df = ""
check("裝了 iptables", "install" in df and "iptables" in df)
check("git safe.directory(root 與 claude-agent 輪流碰同一份 checkout)", "safe.directory" in df)
check("git credential helper 讀呼叫者自己的 GH_TOKEN", "credential.https://github.com.helper" in df and "$GH_TOKEN" in df)
check("crs-sqlite 放在 claude-agent 進得去的地方", "/usr/local/bin/crs-sqlite" in df)
check("claude-agent 有自己的 HOME", "/home/claude-agent" in df)

# ── I. agent-dind 預載 ───────────────────────────────────────────────────────────
# 2026-12-11 測試複本實測:同一顆 alpine:3.20,主機(containerd 映像庫)ID d9e853e8…、
# dind(傳統映像庫)ID ab3fe4de…。拿 ID 比 → 每次都判「不同」、每次重灌、而且永遠回報「複製失敗」。
print("I. agent-dind 預載(主機 → dind 單向)")
if has("_dind_preload"):
    LAYERS = '["sha256:aaa","sha256:bbb"]'
    calls = []
    def fake_run4(cmd, *a, **k):
        cmd = [str(x) for x in cmd]
        calls.append(cmd)
        if "inspect" in cmd:
            fmt = cmd[cmd.index("--format") + 1]
            dind = "-H" in cmd
            if "RootFS.Layers" in fmt:
                return types.SimpleNamespace(returncode=0, stdout=LAYERS + "\n", stderr="")
            return types.SimpleNamespace(returncode=0, stdout=("sha256:ab3fe4de\n" if dind else "sha256:d9e853e8\n"), stderr="")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
    class FakePopen:                      # 不真的 docker save(CI 上也沒有 docker)
        def __init__(self, cmd, *a, **k):
            calls.append([str(x) for x in cmd]); self.stdout = open(os.devnull, "rb")
        def wait(self, timeout=None):
            return 0
    real_popen = subprocess.Popen
    subprocess.run, subprocess.Popen = fake_run4, FakePopen
    os.environ["AGENT_DIND_PRELOAD"] = "alpine:3.20"
    m._WALL_STATE.pop("preload", None)
    try:
        m._dind_preload()
    finally:
        subprocess.run, subprocess.Popen = real_run, real_popen
        os.environ.pop("AGENT_DIND_PRELOAD")
    got = (m._WALL_STATE.get("preload") or {}).get("alpine:3.20")
    check("兩邊映像庫 ID 不同、層相同 → 判成同一版、不重灌(%s)" % got, got == "已是同一版")
    check("沒有 docker save / load", not any(("load" in c or "save" in c) for c in calls))
else:
    check("server.py 有 _dind_preload(3A-1 之前沒有)", False)

print("\n%d 過、%d 沒過" % (ok, fail))
sys.exit(1 if fail else 0)
