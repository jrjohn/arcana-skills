#!/usr/bin/env python3
"""開輪前彩排:把已經合併的 PR 當「一定要過的考題」,重播給流程自己的檢查看。

    python3 rehearsal.py <錄音資料夾>        # 過 = 0;有檢查壞了 = 1;有東西沒檢查到 = 2

一輪流程要 1～3 小時,而前三輪都停在「檢查自己錯了」。這支不叫 AI、不碰 GitHub、不編譯:git 用錄音裡
真的兩個版本,docker 與 gh 換成放錄音,跑的是**這台節點正在用的 server.py**。

· 好例子每一條檢查都要過;每種檢查都有壞例子,要紅、而且要紅在對的那一條。
· 沒錄到的指令不會真的跑出去,而且算「沒檢查到」——不是過。數到 0 也是。

錄音資料夾(私人產品的放在那個產品自己的 repo,不放這裡):<例子>/case.json、product.git(main = 合併前,
work = PR 的版本)、srs.json、sdd.json、uiux.json(有畫面才有)、units/<第幾個服務>/{out.txt,lcov.info,
lcov-all.info,ui-walk.json},太大的可以壓成 .gz。"""
import base64
import contextlib
import copy
import gzip
import inspect
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
for _k in [k for k in os.environ if re.search(r"TOKEN|SECRET|PASS|KEY|PROXY|REGISTRY", k)]:
    del os.environ[_k]                                            # 彩排用不到任何祕密,也不該連得出去
TMP = tempfile.mkdtemp(prefix="rehearsal-")
os.environ.update(CONSOLE_DIR=TMP, AGENT_WALL="0", PR_CI_WAIT_SECS="0", GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0")
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True
import server as m                                                # noqa: E402
import uiux_gate                                                  # noqa: E402

SOCK = os.path.join(TMP, "docker.sock")
open(SOCK, "w").close()
m.WALL_DIND_SOCK = SOCK
_run, _Popen = subprocess.run, subprocess.Popen
UNRECORDED = []                                                   # 沒錄到的東西。server 會接住例外,所以另外記


class Unrecorded(RuntimeError):
    def __init__(self, what):
        UNRECORDED.append(what[:200])
        super().__init__("彩排沒有錄到:" + what[:200])


def _no_network(*a, **k):
    raise Unrecorded("連網路")


import socket                                                     # noqa: E402
socket.create_connection = _no_network
time.sleep = lambda s: None


def _browser(cmd):
    return cmd[:2] == ["docker", "run"] and cmd[cmd.index("--network") + 1:][:1] == ["none"] if "--network" in cmd else False


class _Guard(_Popen):
    """最後一道門:不管從哪裡叫,只有這幾種程式真的跑得起來。"""
    def __init__(self, cmd, *a, **k):
        name = os.path.basename(cmd[0]) if isinstance(cmd, (list, tuple)) and cmd else ""
        if not (name in ("git", "bash") or name.startswith("python3") or _browser(list(cmd))):
            raise Unrecorded("要跑程式 %s" % (cmd,))
        super().__init__(cmd, *a, **k)


subprocess.Popen = _Guard
R = lambda rc=0, out="", err="": subprocess.CompletedProcess([], rc, out, err)   # noqa: E731


class Case:
    """一個例子。改壞的時候改的是副本,不會影響下一題。"""
    def __init__(self, path):
        self.path = path
        def read(n):
            with (gzip.open if n.endswith(".gz") else open)(os.path.join(path, n), "rt", encoding="utf-8") as f:
                return f.read()
        self.meta = json.loads(read("case.json"))
        self.git = os.path.join(path, "product.git")
        self.srs, self.sdd = json.loads(read("srs.json")), json.loads(read("sdd.json"))
        self.ui = json.loads(read("uiux.json")) if os.path.exists(os.path.join(path, "uiux.json")) else None
        self.repo, self.slug, self.name = self.meta["repo"], self.meta["slug"], self.meta["title"]
        self.head, self.base = (self.show("rev-parse", b).strip() for b in ("work", "main"))
        self.units = []
        for d in sorted(os.listdir(os.path.join(path, "units"))):
            u = {}
            for n in os.listdir(os.path.join(path, "units", d)):
                u[n[:-3] if n.endswith(".gz") else n] = read(os.path.join("units", d, n))
            u["exit"] = self.meta["units"][int(d)]["exit"]
            self.units.append(u)
        self.checks = [{"context": c, "state": "success"} for c in self.meta["checks"]]
        # 兩件當時沒有記、規則是後來才加的事:哪些考題那時候的測試腳本本來就不跑;改到舊考題的地方有沒有人看過。
        self.not_here = list(self.meta.get("notRunHere") or [])
        if self.meta.get("examsReviewed"):
            self.checks.append({"context": m._REVIEW_LAMP, "state": "success"})
        # 主線的燈不在錄音裡(主線每次都不同):好例子一律當成全綠,壞例子把它弄壞。
        self.main_checks = [{"context": c, "state": "success"} for c in m.main_lamp.wanted(self.repo)]
        self.docs, self.arch = {}, self.meta["arch"]              # docs:PR 分支上被改過的檔(相對路徑 → 內容)
        self.pr = {"number": 1, "state": "open", "draft": False, "merged": False, "mergeable": True, "mergeable_state": "clean",
                   "html_url": self.url, "head": {"sha": self.head, "ref": "work", "repo": {"full_name": self.repo}}, "base": {"ref": "main", "repo": {"default_branch": "main"}}}
        self.sent = []                                            # 本來會寫到 GitHub 的東西

    url = property(lambda s: "https://github.com/%s/pull/1" % s.repo)

    def show(self, *args):
        r = _run(["git", "-C", self.git, *args], capture_output=True, text=True, timeout=60)
        if r.returncode:
            raise Unrecorded("git %s:%s" % (" ".join(args), r.stderr[-120:]))
        return r.stdout

    def doc(self, name):
        return "docs/specs/%s/%s" % (self.slug, name)

    def payload(self):
        p = {"repo": self.repo, "base": "main", "slug": self.slug, "_piid": "rehearsal", "_node": "Test",
             "prUrl": json.dumps({"prUrl": self.url, "branch": "work"}), "srs": self.srs, "sdd": self.sdd}
        if self.ui:
            p["uiuxSpec"] = self.ui
        return p

    # ── 放錄音 ──
    def gh_api(self, args):
        """gh api 的回答(物件)。沒錄到的網址 = 沒檢查到。"""
        path = next((a for a in args if a.startswith("repos/")), "")
        if any(a in ("POST", "PUT", "PATCH", "DELETE") for a in args):
            self.sent.append(list(args))
            return {"merged": True, "sha": "0" * 40} if path.endswith("/merge") else {}
        x = re.fullmatch(r"repos/%s/(.+)" % re.escape(self.repo), path)
        q = x.group(1) if x else ""
        if q == "pulls/1":
            return self.pr
        if q.startswith("actions/runs?"):
            return {"total_count": 0, "workflow_runs": []}
        if q == "git/ref/heads/main":
            return {"object": {"sha": self.base}}
        c = re.fullmatch(r"commits/(work|main|%s|%s)(/status|/check-runs)?(\?.*)?" % (self.head, self.base), q)
        if c:
            if c.group(2) == "/status":
                lamps = self.main_checks if c.group(1) in ("main", self.base) else self.checks
                return {"statuses": lamps, "total_count": len(lamps)}
            return {"check_runs": [], "total_count": 0} if c.group(2) else {"sha": self.base if c.group(1) == "main" else self.head}
        raise Unrecorded("gh api " + path)

    def content(self, args):
        f = re.fullmatch(r"repos/%s/contents/([^?]+)\?ref=(\S+)" % re.escape(self.repo), next(a for a in args if a.startswith("repos/")))
        if not f or f.group(2) not in ("work", "main", self.head, self.base):
            raise Unrecorded("gh api contents")
        if f.group(2) in ("work", self.head) and f.group(1) in self.docs:
            return self.docs[f.group(1)]
        r = _run(["git", "-C", self.git, "show", "%s:%s" % (f.group(2), f.group(1))], capture_output=True, text=True, timeout=60)
        return r.stdout if r.returncode == 0 else None

    def gh(self, cmd):
        if cmd[1] != "api":
            raise Unrecorded(" ".join(cmd))
        if any("/contents/" in a for a in cmd):
            text = self.content(cmd)
            if text is None:
                return R(1, "", "HTTP 404")
            return R(0, base64.b64encode(text.encode()).decode() if ".content" in cmd else text)
        got = self.gh_api(cmd[1:])
        return R(0, str(got["sha"]) if ".sha" in cmd else json.dumps(got))

    def docker(self, cmd, k):
        if (k.get("env") or {}).get("DOCKER_HOST") != "unix://" + SOCK:
            raise Unrecorded("沒有指向隔離 docker:" + " ".join(cmd)[:120])
        c = " ".join(cmd)
        if cmd[1] in ("info", "rm") or c.endswith("down --remove-orphans"):
            return R()
        # 第幾個服務:看 compose 檔(編、跑)或容器名稱(拿檔案)。
        if cmd[1] == "compose":
            f = cmd[cmd.index("-f") + 1]
            i = next((i for i, u in enumerate(self.meta["units"]) if u["compose"] == f), None)
        else:
            i = next((i for i, u in enumerate(self.units) if u.get("cname") == cmd[2].split(":")[0]), None)
        if i is None or i >= len(self.units):
            raise Unrecorded(c)
        u = self.units[i]
        if cmd[1] == "compose" and "build" in cmd:
            return R()
        if cmd[1] == "compose" and "run" in cmd:
            u["cname"] = cmd[cmd.index("--name") + 1]
            env = dict(cmd[n + 1].split("=", 1) for n, x in enumerate(cmd) if x == "-e")
            if "ui-walk.json" in u and not u.get("walk_kept"):    # 執行編號每次現給:換成這一次的,其他照錄音
                w = json.loads(u["ui-walk.json"])
                w["runId"] = env.get("ARCANA_UI_RUN_ID")
                u["ui-walk.json"], u["walk_kept"] = json.dumps(w), True
            return R(u["exit"], u["out.txt"])
        if cmd[1] == "cp":
            name = os.path.basename(cmd[2].split(":", 1)[1])
            if name not in u:
                return R(1, "", "no such file")
            with open(cmd[3], "w", encoding="utf-8") as g:
                g.write(u[name])
            return R()
        raise Unrecorded(c)

    def run(self, cmd, *a, **k):
        cmd = list(cmd)
        if cmd[0] == "gh":
            return self.gh(cmd)
        if cmd[0] == "docker" and not _browser(cmd):
            return self.docker(cmd, k)
        if cmd[0] == "git":
            cmd = [self.git if x == m._gh_url(self.repo) else x for x in cmd]
        return _run(cmd, *a, **k)

    def checkout(self, branch):
        wd = tempfile.mkdtemp(prefix="wd-", dir=TMP)
        r = _run(["git", "clone", "-q", "--branch", branch, self.git, wd], capture_output=True, text=True, timeout=120)
        if r.returncode:
            raise Unrecorded("git clone:" + r.stderr[-120:])
        return wd

    @contextlib.contextmanager
    def on(self):
        """節點的程式在這裡面看到的外面世界,全是這個例子的錄音。"""
        base_wd = self.checkout("main")
        old = m._ensure_checkout, m._arch_qube, m._registry_project, m._service_decl
        real = m._service_decl

        def decl(profile):                                        # 專案自己寫了名單就用它的,沒寫才用錄音裡補的
            d = real(profile)
            for u in (d or {}).get("units") or []:
                u["notRunHere"] = [] if self.not_here is None else u["notRunHere"] or list(self.not_here)
            return d
        m._service_decl = decl
        m._ensure_checkout, m._arch_qube = lambda p: base_wd, lambda p, wd=None: copy.deepcopy(self.arch)
        m._registry_project = lambda repo, branch: {"asked": True, "project": self.meta.get("project")}
        subprocess.run = self.run
        try:
            yield
        finally:
            subprocess.run = _run
            m._ensure_checkout, m._arch_qube, m._registry_project, m._service_decl = old

    # ── 三種重播。回傳 [(哪一條檢查, 說明)];[] = 過 ──
    def test_gate(self):
        self.store()
        with self.on():
            rep = m.test_flow(self.payload())
        rep = json.loads(rep["testReport"]) if "testReport" in rep else rep
        red = [(b["gate"], str(b.get("value")) + str(b.get("note") or "")) for b in rep.get("blockingReasons") or []]
        # 空的報告也會長得像全綠:真的有數到東西才算。
        cases = (rep.get("docTrace") or {}).get("cases") or []
        for what, n in (("測試", rep.get("passed")), ("產品程式檔", len(rep.get("changedCode") or [])), ("新程式覆蓋率", rep.get("newCodeCoverage")),
                        ("測試案例", len(cases)), ("CI 的燈", len((rep.get("prCi") or {}).get("checks") or []))):
            if not n and not red:
                UNRECORDED.append("%s:%s數到 0" % (self.name, what))
        if not red and rep.get("allPass") is not True:
            red = [("allPass", str(rep.get("reason")))]
        return red

    def merge_gate(self, judged=None):
        with self.on():
            out = m.server_merge(self.url, {"ready": True, "sha": self.head, **(judged or {})}, gh=self.gh_api)
        merged = any(a[:3] == ["api", "-X", "PUT"] for a in self.sent)
        if merged != bool(out["merged"]):
            UNRECORDED.append("%s:說的和做的不一樣(%s)" % (self.name, out["reason"][:100]))
        return [] if out["merged"] else [("merge", out["reason"])]

    def store(self):
        """畫面關存下來的東西:從 PR 裡的文件拼回去。"""
        d = m._uiux_store("rehearsal")
        shutil.rmtree(d, ignore_errors=True)
        if not self.ui:
            return d
        wd = self.checkout("work")
        src = os.path.join(wd, "docs", "specs", self.slug)
        shots = {}
        for n in uiux_gate.expected_files(self.ui)[2:]:
            with open(os.path.join(src, n), "rb") as f:
                shots[os.path.basename(n)[:-4]] = f.read()
        with open(os.path.join(src, "prototype", "index.html"), encoding="utf-8") as f:
            uiux_gate.save(d, self.ui, f.read(), shots)
        return d

    def documents(self, write=None):
        """寫程式關交件前放文件:從 PR 的版本開始,規格先弄亂,看它放不放得回來。"""
        self.store()
        wd = self.checkout("work")
        with self.on():
            files, ui, ui_why, trace = (write or m._write_documents)(wd, self.slug, self.payload())
        if not ui_why and (not files or (self.ui and not ui)):
            UNRECORDED.append("%s:一份文件都沒放" % self.name)
        return [("畫面文件", ui_why)] * bool(ui_why) + [("規格對照", trace)] * bool(trace)

    def screens(self, html=None):
        with open(os.path.join(self.store(), "index.html"), encoding="utf-8") as f:
            html = (html or (lambda x: x))(f.read())
        bad = uiux_gate.doc_problems(self.ui)
        if not bad:
            bad, _, counts = uiux_gate.click_through(self.ui, html)
            if any("瀏覽器沒跑成" in b for b in bad):
                UNRECORDED.append("%s:%s" % (self.name, bad[0][:150]))
            if not bad and not sum(counts.values()):
                UNRECORDED.append("%s:排版一個都沒量到" % self.name)
        return [("畫面", b) for b in bad]

    def poc(self, spoil=False):
        """提交說明寫得出用了哪一份 PoC。跑的是產品自己的檢查。"""
        wd = self.checkout("work")
        g = lambda *a: _run(["git", "-C", wd, "-c", "user.name=x", "-c", "user.email=x@x", *a], capture_output=True, text=True, timeout=60)   # noqa: E731
        if spoil:                                                 # 流程的提交說明只有一行,也沒有 POC.md
            g("rm", "-q", self.doc("POC.md"))
            g("reset", "-q", "--soft", "origin/main")
            g("commit", "-qm", "feat: x")
        if not os.path.exists(os.path.join(wd, "ci", "poc-source.sh")):
            UNRECORDED.append("%s:沒有 ci/poc-source.sh" % self.name)
            return []
        r = _run(["bash", "ci/poc-source.sh", "origin/main"], cwd=wd, capture_output=True, text=True, timeout=60)
        return [] if r.returncode == 0 else [("PoC 來源", r.stdout)]


# ── 怎麼弄壞 ──
def _sub(text, pattern, new, what):
    out, n = re.subn(pattern, new, text, count=1, flags=re.S)
    if not n:
        raise Unrecorded("壞例子做不出來:" + what)
    return out


def no_report(c):
    for u in c.units:
        u.pop("lcov.info", None)


def nothing_ran(c):
    for u in c.units:
        u["out.txt"] = "Finished\n"


def one_failed(c):
    c.units[0]["out.txt"] = _sub(c.units[0]["out.txt"], r"\.\.\. ok", "... FAILED", "測試失敗")
    c.units[0]["exit"] = 1


def case_not_run(c):
    """拿掉一個有編號的測試:剩下的都過,但那一條需求沒有人驗。"""
    mine = re.sub(r"^TC-|-\d+-\d+$", "", _cases(c)[0]).lower()
    for u in c.units:
        u["out.txt"] = re.sub(r"(?im)^.*tc[_-]%s[_-]\d+[_-]\d+.*$" % re.escape(mine), "", u["out.txt"])


def _cases(c):
    ids = re.findall(r"TC-[A-Z0-9]+-\d+-\d+", c.show("show", "work:" + c.doc("TEST-CASES.md")))
    if not ids:
        raise Unrecorded("TEST-CASES.md 沒有編號")
    return ids


def file_not_measured(c):
    """一個新的產品檔不在覆蓋率報告裡。"""
    new = c.show("diff", "--name-only", "--diff-filter=A", "main...work").split()
    for u in c.units:
        for n in ("lcov-all.info", "lcov.info"):
            for block in re.findall(r"SF:.*?end_of_record\n?", u.get(n, ""), re.S):
                path = block.splitlines()[0][3:]
                if "\nDA:" in block and any(m._is_product_code(x) and path.endswith("/" + "/".join(x.split("/")[-4:])) for x in new):
                    u[n] = u[n].replace(block, "")
                    return
    raise Unrecorded("壞例子做不出來:找不到新的產品檔")


def new_code_untested(c):
    for u in c.units:
        for n in ("lcov-all.info", "lcov.info"):
            if n in u:
                total = re.sub(r"(?m)^DA:(\d+),\d+", r"DA:\1,0", u[n]) if n == "lcov-all.info" or "lcov-all.info" not in u else u[n]
                u[n] = total


def requirement_lost(c):
    """PR 裡的 SRS 少了一條需求。"""
    text = c.show("show", "work:" + c.doc("SRS.md"))
    c.docs[c.doc("SRS.md")] = _sub(text, r"(?m)^### REQ-[A-Z0-9]+-\d+", "### 沒有編號", "需求標題")


def judge_changed(c):
    """真的在 PR 的版本上刪掉 CI 設定的一行。"""
    old_exam_changed(c, lambda f: bool(m.exam_guard._CI.search(f)))


def old_exam_changed(c, pick=lambda f: m.exam_guard.is_exam_file(f) and f.endswith(m.exam_guard._CODE)):
    """真的在 PR 的版本上刪掉一行舊考題(或 pick 挑的檔)。"""
    own = tempfile.mkdtemp(prefix="old-exam-", dir=TMP)          # 別的例子還要用原本那一份
    _run(["git", "clone", "-q", "--bare", c.git, own], capture_output=True, text=True, timeout=120)
    c.git = own
    wd = c.checkout("work")
    g = lambda *a: _run(["git", "-C", wd, "-c", "user.name=x", "-c", "user.email=x@x", *a], capture_output=True, text=True, timeout=60)   # noqa: E731
    for f in g("ls-tree", "-r", "--name-only", "origin/main").stdout.split():
        p = os.path.join(wd, f)
        if pick(f) and os.path.isfile(p) and os.path.getsize(p):
            with open(p, encoding="utf-8") as fh:
                lines = fh.read().split("\n")
            i = next((i for i, x in enumerate(lines) if x.strip()), None)
            if i is None:
                continue
            with open(p, "w", encoding="utf-8") as fh:
                fh.write("\n".join(lines[:i] + lines[i + 1:]))
            g("commit", "-qam", "x")
            r = g("push", "-q", c.git, "HEAD:refs/heads/work")
            c.head = g("rev-parse", "HEAD").stdout.strip()
            c.pr["head"].update(sha=c.head)
            c.checks = [x for x in c.checks if x["context"] != m._REVIEW_LAMP]
            if r.returncode:
                raise Unrecorded("壞例子做不出來:" + r.stderr[-120:])
            return
    raise Unrecorded("壞例子做不出來:主線沒有考題檔")


def missing_button(c):
    for u in c.units:
        if "ui-walk.json" in u:
            w = json.loads(u["ui-walk.json"])
            last = [e for e in w["events"] if not e.get("launch")][-1]
            w["events"] = [e for e in w["events"] if (e.get("button"), e.get("case")) != (last.get("button"), last.get("case"))]
            u["ui-walk.json"] = json.dumps(w)


def old_walk(c):
    for u in c.units:
        if "ui-walk.json" in u:
            u["walk_kept"] = True                                 # 照放錄音那一次的執行編號


def shot_gone(c):
    old = c.store
    def store():
        d = old()
        os.unlink(sorted(os.path.join(d, "shots", n) for n in os.listdir(os.path.join(d, "shots")))[0])
        return d
    c.store = store


def bad_target(c):
    b = next(b for s in c.ui["screens"] for b in s["buttons"])
    b["to"] = "SCR-GONE-999-nowhere"


def dead_button(html):
    """按鈕還在,按了沒反應。"""
    return _sub(html, r"</body>", "<script>addEventListener('click',e=>{e.stopImmediatePropagation();e.preventDefault()},true)</script></body>", "按鈕沒反應")


def before_163(attr):
    """把 #163 的修法拿掉。介面規則:一律說沒量到;放文件:補表之後又重寫一次。"""
    if attr == "interface":
        return {"_ONLY_SIGNATURES": {}}
    src = inspect.getsource(m._write_documents)
    ui, tc = (re.search(r"(?m)^    %s.*\n" % x, src) for x in (r"ui_files, ui_why = _place_uiux", r"files \+= _write_test_cases"))
    if not ui or not tc or ui.start() > tc.start():
        raise Unrecorded("壞例子做不出來:放文件的順序和想的不一樣")
    old = src[:ui.start()] + tc.group(0) + ui.group(0) + src[ui.end():tc.start()] + src[tc.end():]
    space = dict(vars(m))
    exec(old, space)                                              # noqa: S102 — 就是這個檔自己的原始碼,只換兩行的順序
    return space["_write_documents"]


def _light(**kv):
    def f(c):
        c.checks[0].update(kv)
    return f


def _pr(**kv):
    return lambda c: c.pr.update(kv)


# 檢查 → (怎麼重播, 有畫面才有, [(壞在哪, 怎麼弄壞, 要紅在哪一條, 說明裡要有的字)])
def gates():
    t, w, d = Case.test_gate, Case.merge_gate, Case.documents
    return [
        ("測試與覆蓋率", t, False, [
            ("有一題失敗", one_failed, "tests", "失敗"),
            ("一題都沒數到", nothing_ran, "tests", "一個都沒數到"),
            ("沒有覆蓋率報告", no_report, "coverage", "沒有覆蓋率報告")]),
        ("新程式有沒有測到", t, False, [
            ("一個新檔不在報告裡", file_not_measured, "featureTests", "不在覆蓋率報告裡"),
            ("新程式一行都沒跑到", new_code_untested, "featureTests", "被測到"),
            ("舊考題寫著卻沒跑到", lambda c: setattr(c, "not_here", None), "exams", "沒有跑到"),
            ("有編號的測試沒跑", case_not_run, "featureTests", "沒有「真的跑過而且通過」")]),
        ("規格、設計、考題對得起來", t, False, [("PR 裡少一條需求", requirement_lost, "docTrace", "不是同一份")]),
        ("架構檢查的結果讀得到", t, False, [
            ("一個檔都沒掃到", lambda c: c.arch.update(ran=False, notRun=1), "archQube", "沒跑成")]),
        ("交件前放文件", d, False, [
            ("畫面檔少一張截圖", shot_gone, "畫面文件", "放不進去"),
            ("把 #163 拿掉:補好的表又被蓋掉", "order", "規格對照", "")]),
        ("PoC 來源寫得出來", Case.poc, False, [("提交說明和文件都沒寫", "poc", "PoC 來源", "不算過")]),
        ("合併前", w, False, [
            ("少一盞必要的燈", lambda c: c.checks.__setitem__(slice(0, 1), [{"context": "other", "state": "success"}]), "merge", "expected checks missing"),
            ("燈是紅的", _light(state="failure"), "merge", "1 failing"),
            ("燈還在等", _light(state="pending"), "merge", "1 pending"),
            ("一盞燈都沒有", lambda c: c.checks.clear(), "merge", "0 total"),
            ("版本不是看過的那一個", lambda c: c.pr["head"].update(sha="f" * 40), "merge", "the reviewed commit was"),
            ("主線還沒測", lambda c: c.main_checks.clear(), "merge", "主線一盞燈都沒有"),
            ("主線是紅的", lambda c: c.main_checks[0].update(state="failure"), "merge", "主線是紅的"),
            ("改到舊考題,沒有人看過", old_exam_changed, "merge", "處被動過"),
            ("改到 CI 設定,沒有人看過", judge_changed, "merge", "決定考試過不過"),
            ("草稿", _pr(draft=True), "merge", "draft"),
            ("有衝突", _pr(mergeable=False), "merge", "mergeable=False")]),
        ("畫面關:文件與點過一遍", Case.screens, True, [
            ("按鈕去不存在的畫面", bad_target, "畫面", "不在清單裡"),
            ("按鈕按了沒反應", "dead", "畫面", "")]),
        ("做出來的畫面和文件一樣", t, True, [
            ("少按一顆", missing_button, "uiWalk", "App 裡沒有"),
            ("紀錄是上一次的", old_walk, "uiWalk", "執行編號對不上")]),
        ("沒有程式的介面不算沒測到", t, True, [("把 #163 拿掉", "interface", "featureTests", "不在覆蓋率報告裡")]),
    ]


def play(case, how, spoil=None):
    """重播一次 → (紅在哪, 沒檢查到什麼)。"""
    del UNRECORDED[:]
    red, said = [], io.StringIO()
    try:
        with contextlib.redirect_stdout(said):
            if spoil == "order":
                red = case.documents(before_163("order"))
            elif spoil == "poc":
                red = case.poc(spoil=True)
            elif spoil == "dead":
                red = case.screens(dead_button)
            elif spoil == "interface":
                keep = m._ONLY_SIGNATURES
                m._ONLY_SIGNATURES = before_163("interface")["_ONLY_SIGNATURES"]
                try:
                    red = how(case)
                finally:
                    m._ONLY_SIGNATURES = keep
            else:
                if spoil:
                    spoil(case)
                red = how(case)
    except Exception as e:                                        # noqa: BLE001 — 跑不起來也要說出來,不是過
        UNRECORDED.append("%s: %s" % (type(e).__name__, str(e)[:200]))
    return red, sorted(set(UNRECORDED))


def applies(case, name, spoil):
    """這個例子做得出這個壞法嗎。做不出來的壞例子,一定要有別的例子做得到(rehearse 會數)。"""
    if spoil in (shot_gone, "order"):
        return bool(case.ui)
    return True


def rehearse(folder, out=print):
    names = sorted(n for n in os.listdir(folder) if os.path.exists(os.path.join(folder, n, "case.json"))) if os.path.isdir(folder) else []
    broken, blind, good_n, bad_n = [], [], 0, 0
    if not names:
        blind.append("錄音資料夾裡一個例子都沒有")
    cache = {}
    for title, how, ui_only, bads in gates():
        out("\n" + title)
        goods, reds = 0, {b[0]: 0 for b in bads}
        for n in names:
            path = os.path.join(folder, n)
            try:
                case = Case(path)
            except Exception as e:                                # noqa: BLE001
                blind.append("例子 %s 讀不起來:%s" % (n, str(e)[:200]))
                continue
            if ui_only and not case.ui:
                continue
            if (how, n) not in cache:
                cache[how, n] = play(case, how)
            red, lost = cache[how, n]
            goods += not red and not lost
            out("  %s 好例子 %s%s" % ("✓" if not red and not lost else "✗" if red else "?", case.name,
                                   "".join("\n      紅:%s %s" % (g, w[:300]) for g, w in red) + "".join("\n      沒檢查到:" + x for x in lost)))
            broken += ["%s:好例子 %s 變紅" % (title, case.name)] * bool(red)
            blind += ["%s:%s" % (title, x) for x in lost]
            if red or lost:
                continue                                          # 好的都不過,壞的紅了也不能證明什麼
            for label, spoil, gate, word in bads:
                if not applies(case, title, spoil):
                    continue
                red, lost = play(Case(path), how, spoil)
                right = [w for g, w in red if g == gate and word in w]
                reds[label] += bool(right) and not lost
                out("  %s 壞例子 %s:%s" % ("✓" if right and not lost else "?" if lost else "✗", label,
                                       "紅在「%s」" % gate if right else "沒有紅" if not red else "紅錯地方 " + str(red)[:300]) + "".join("\n      沒檢查到:" + x for x in lost))
                broken += ["%s:壞例子「%s」%s" % (title, label, "紅錯地方" if red else "沒有紅")] * (not right and not lost)
                blind += ["%s:%s" % (title, x) for x in lost]
        good_n, bad_n = good_n + goods, bad_n + sum(reds.values())
        if not goods:
            blind.append("%s:沒有好例子可以放" % title)
        blind += ["%s:壞例子「%s」沒有放到" % (title, k) for k, v in reds.items() if not v]
    out("\n好例子過 %d 次,壞例子紅對 %d 次。" % (good_n, bad_n))
    blind = sorted(set(blind)) if not broken else [b for b in sorted(set(blind)) if "沒有放到" not in b and "沒有好例子" not in b]
    for head, items in (("流程檢查壞了", broken), ("沒檢查到", blind)):
        if items:
            out("%s:\n%s" % (head, "\n".join("  - " + x for x in items)))
    out("彩排:%s" % ("沒過,不要開輪" if broken or blind else "過"))
    return 1 if broken else 2 if blind else 0


if __name__ == "__main__":
    try:
        sys.exit(rehearse(sys.argv[1] if len(sys.argv) == 2 else ""))
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
