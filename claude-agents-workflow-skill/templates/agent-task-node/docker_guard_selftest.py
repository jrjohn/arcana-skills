#!/usr/bin/env python3
"""`docker` 守門員的自檢:真的開很小的容器來考 —— 跑法:python3 docker_guard_selftest.py

會用到目前的 docker,只開自己的(名字都有這一次的隨機字)。**不要在主堆疊的 docker 上跑**:
別人正在編譯時會被當成有人在考試。要在隔離的 docker 或 CI 上跑,而且要設 GUARD_SELFTEST_DOCKER=1。

每條規則都有壞例子:把那條規則拿掉,對應的題目要變紅。全部題目都過、每個壞例子都有抓到才算過。
"""
import json, os, shutil, subprocess, sys, tempfile, time, uuid

HERE = os.path.dirname(os.path.abspath(__file__))
GUARD = os.path.join(HERE, "bin", "docker-guard")
REAL = os.environ.get("ARCANA_REAL_DOCKER") or shutil.which("docker")
IMAGE = "alpine:3"
if os.environ.get("GUARD_SELFTEST_DOCKER") != "1":
    print("notRun:沒有設 GUARD_SELFTEST_DOCKER=1,什麼都沒有考"); sys.exit(2)

# 只在空的 docker 上考:已經有別人的容器,就是主堆疊、或有一輪正在跑。查不到也不考。
seen = subprocess.run([REAL or "docker", "ps", "--format", "{{.Names}}"], capture_output=True, text=True, timeout=60)
if seen.returncode or seen.stdout.split():
    print("拒絕:這台 docker 不是空的(%s)。守門員的考題只在隔離、沒有人在用的 docker 上跑。先看 DOCKER_HOST 指到哪裡。"
          % ("查不到:" + seen.stderr.strip()[-120:] if seen.returncode else "有 %d 個容器在跑" % len(seen.stdout.split()))); sys.exit(3)

RUN = uuid.uuid4().hex[:8]
A, B = "aaaaaaaa-" + RUN, "bbbbbbbb-" + RUN          # 兩輪流程
W = tempfile.mkdtemp(prefix="guard-")
made = []


def real(*args, check=True):
    r = subprocess.run([REAL, *args], capture_output=True, text=True, timeout=180)
    if check and r.returncode:
        raise RuntimeError("真的 docker 沒有成功:%s\n%s" % (args, r.stderr))
    return r.stdout.strip()


class World:
    """一題一個:自己的守門員、自己的鎖、自己的名字。"""

    def __init__(self, guard):
        self.guard, self.id = guard, uuid.uuid4().hex[:6]
        self.dir = os.path.join(W, self.id); os.mkdir(self.dir)
        self.lock = os.path.join(self.dir, "lock")

    def name(self, what):
        n = "guard-%s-%s-%s" % (RUN, self.id, what); made.append(n); return n

    def env(self, piid):
        e = {**os.environ, "ARCANA_REAL_DOCKER": REAL, "ARCANA_EXAM_LOCK": self.lock}
        e.pop("ARCANA_PIID", None)
        return {**e, "ARCANA_PIID": piid} if piid else e

    def do(self, *args, piid=A):
        return subprocess.run([sys.executable, self.guard, *args], capture_output=True, text=True, env=self.env(piid), cwd=self.dir, timeout=180)

    def start(self, *args, piid=A):
        return subprocess.Popen([sys.executable, self.guard, *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=self.env(piid), cwd=self.dir)

    def exam(self, secs=0, file="docker-compose.service-test.yml", volume=None):
        """一份假的考試環境:test 要編譯,db 不用。"""
        with open(os.path.join(self.dir, "Dockerfile.service-test"), "w") as f:
            f.write("FROM %s\nRUN printf '#!/bin/sh\\nsleep $2\\n' > /usr/local/bin/cargo && chmod +x /usr/local/bin/cargo\n" % IMAGE)
        doc = {"services": {"test": {"build": {"context": ".", "dockerfile": "Dockerfile.service-test"}, "command": ["cargo", "test", str(secs)],
                                     "volumes": ["cache:/cache", "mine:/mine"], "stop_grace_period": "0s"},
                            "db": {"image": IMAGE, "command": ["sleep", "300"], "stop_grace_period": "0s"}},
               "volumes": {"cache": {"name": volume or self.name("cache")}, "mine": {}}}
        path = os.path.join(self.dir, file)
        with open(path, "w") as f:
            json.dump(doc, f)
        project = self.name("p")
        return ["compose", "-p", project, "-f", path], project

    def owner(self, name, kind="container"):
        fmt = "{{index .Config.Labels \"arcana.piid\"}}" if kind == "container" else "{{index .Labels \"arcana.piid\"}}"
        return real(kind, "inspect", "-f", fmt, name)

    def sleeper(self, piid=A, *more):
        n = self.name("c" + uuid.uuid4().hex[:4])
        real("run", "-d", "--name", n, *(["--label", "arcana.piid=" + piid] if piid else []), *more, IMAGE, "sleep", "300")
        return n


def alive(name):
    return subprocess.run([REAL, "container", "inspect", name], capture_output=True).returncode == 0


def until(test, secs=60):
    end = time.time() + secs
    while time.time() < end:
        if test():
            return True
        time.sleep(0.2)
    return False


def refused(r, word):
    return r.returncode == 75 and word in r.stderr


CASES = {}
def case(f): CASES[f.__name__] = f; return f


@case
def 開的容器貼上流程編號(w):
    n = w.name("c")
    return w.do("run", "-d", "--name", n, IMAGE, "sleep", "300").returncode == 0 and w.owner(n) == A


@case
def compose開的三種東西都有編號(w):
    c, p = w.exam()
    r = w.do(*c, "up", "-d", "db")
    ids = real("ps", "-aq", "--filter", "label=com.docker.compose.project=" + p).split()
    r2 = w.do(*c, "run", "--rm", "test")
    return (r.returncode, r2.returncode, len(ids)) == (0, 0, 1) and w.owner(ids[0]) == A \
        and w.owner(p + "_default", "network") == A and w.owner(p + "_mine", "volume") == A


@case
def 共用的快取不貼編號也不可以刪(w):
    shared = w.name("shared"); real("volume", "create", shared)
    c, _ = w.exam(volume=shared)
    if w.do(*c, "run", "--rm", "test").returncode: return False
    ok = refused(w.do(*c, "down", "-v"), "-v") and real("volume", "ls", "-q", "--filter", "name=" + shared) == shared
    return ok and w.do(*c, "down").returncode == 0


@case
def 只刪得到自己的(w):
    mine, other, old = w.sleeper(A), w.sleeper(B), w.sleeper(None)
    r = w.do("rm", "-f", mine, other, old)
    first = refused(r, other) and old in r.stderr and mine not in r.stderr and all(map(alive, (mine, other, old)))
    return first and w.do("rm", "-f", mine).returncode == 0 and not alive(mine)


@case
def 用編號也刪不到別人的(w):
    other = w.sleeper(B)
    return refused(w.do("container", "rm", "-f", real("inspect", "-f", "{{.Id}}", other)[:12]), "只能動自己") and alive(other)


@case
def 停別人的也不行(w):
    other = w.sleeper(B)
    return all(refused(w.do(v, other), "只能動自己") for v in ("stop", "kill", "restart", "pause")) and real("inspect", "-f", "{{.State.Running}}", other) == "true"


@case
def 別輪的專案不可以down(w):
    c, p = w.exam()
    if w.do(*c, "up", "-d", "db", piid=B).returncode: return False
    ids = real("ps", "-q", "--filter", "label=com.docker.compose.project=" + p)
    return refused(w.do(*c, "down"), "只能動自己") and real("ps", "-q", "--filter", "label=com.docker.compose.project=" + p) == ids


@case
def 整批清掉不行(w):
    return all(refused(w.do(k, "prune", "-f"), "prune") for k in ("system", "container", "volume", "network", "image", "builder"))


@case
def 映像不刪(w):
    return refused(w.do("rmi", "沒有這個"), "映像不刪") and refused(w.do("image", "rm", "沒有這個"), "映像不刪")


@case
def 同時第二份考試被拒(w):
    c, p = w.exam(20)
    first = w.start(*c, "run", "--rm", "--name", w.name("one"), "test")
    try:
        if not until(lambda: os.path.exists(w.lock) and os.path.getsize(w.lock)): return False
        c2, _ = w.exam(0, "copied-with-another-name.yml")
        return refused(w.do(*c2, "run", "--rm", "test"), "已經有一份考試")
    finally:
        first.kill(); first.wait()


@case
def 考完就輪到下一份(w):
    c, _ = w.exam(0)
    return [w.do(*c, "run", "--rm", "test").returncode for _ in "12"] == [0, 0]


@case
def 指令中途被砍不會永遠佔著(w):
    c, p = w.exam(20); one = w.name("one")
    first = w.start(*c, "run", "--name", one, "test")
    if not until(lambda: alive(one)): return False
    first.kill(); first.wait(); real("rm", "-f", one)
    c2, _ = w.exam(0)
    return w.do(*c2, "run", "--rm", "test").returncode == 0


@case
def 背景還在編譯也算一份(w):
    n = w.sleeper(A)
    real("exec", n, "sh", "-c", "printf '#!/bin/sh\\nsleep 60\\n' > /usr/local/bin/cargo; chmod +x /usr/local/bin/cargo")
    real("exec", "-d", n, "cargo", "test")
    c, _ = w.exam(0)
    return refused(w.do(*c, "run", "--rm", "test"), n)


@case
def 在容器裡直接考也算一份(w):
    n = w.sleeper(A)
    real("exec", n, "sh", "-c", "printf '#!/bin/sh\\nsleep 15\\n' > /usr/local/bin/cargo; chmod +x /usr/local/bin/cargo")
    first = w.start("exec", n, "sh", "-c", "cd /; cargo test -p one")
    try:
        if not until(lambda: os.path.exists(w.lock) and os.path.getsize(w.lock)): return False
        return refused(w.do("exec", n, "cargo", "clippy"), "已經有一份考試") and w.do("exec", n, "ls", "/").returncode == 0
    finally:
        first.kill(); first.wait()


@case
def 考試時照樣可以開資料庫(w):
    n = w.sleeper(A)
    real("exec", n, "sh", "-c", "printf '#!/bin/sh\\nsleep 60\\n' > /usr/local/bin/cargo; chmod +x /usr/local/bin/cargo")
    real("exec", "-d", n, "cargo", "test")
    c, _ = w.exam(0)
    return w.do(*c, "up", "-d", "db").returncode == 0 and refused(w.do(*c, "up", "-d"), n)


def scanner(w):
    """一份假的架構掃描映像:和真的一樣,`arch-qube` 是進入點,`scan` 是參數。"""
    tag = w.name("arch-qube")
    with open(os.path.join(w.dir, "Dockerfile.scan"), "w") as f:
        f.write("FROM %s\nRUN printf '#!/bin/sh\\nsleep 15\\n' > /usr/local/bin/arch-qube && chmod +x /usr/local/bin/arch-qube\nENTRYPOINT [\"arch-qube\"]\n" % IMAGE)
    real("build", "-q", "-t", tag, "-f", os.path.join(w.dir, "Dockerfile.scan"), w.dir)
    return tag


def examining(w):
    """正在考試的容器,放在背景。"""
    n = w.sleeper(A)
    real("exec", n, "sh", "-c", "printf '#!/bin/sh\\nsleep 60\\n' > /usr/local/bin/cargo; chmod +x /usr/local/bin/cargo")
    real("exec", "-d", n, "cargo", "test")
    return n


@case
def 考試在跑時不可以掃描(w):
    tag, n = scanner(w), examining(w)
    return refused(w.do("create", "--name", w.name("s"), "-v", "/src", tag, "scan", "/src"), n) \
        and refused(w.do("run", "--rm", tag, "scan", "/src"), n)


@case
def 先建好的掃描也不可以在考試時開(w):
    tag, s = scanner(w), w.name("s")
    if w.do("create", "--name", s, tag, "scan", "/src").returncode: return False
    n = examining(w)
    return refused(w.do("start", "-a", s), n) and real("inspect", "-f", "{{.State.Running}}", s) == "false"


@case
def 掃描在跑時不可以考試(w):
    tag, s = scanner(w), w.name("s")
    if w.do("create", "--name", s, tag, "scan", "/src").returncode: return False
    first = w.start("start", "-a", s)
    try:
        if not until(lambda: real("inspect", "-f", "{{.State.Running}}", s) == "true"): return False
        c, _ = w.exam(0)
        return refused(w.do(*c, "run", "--rm", "test"), "已經有一份考試")
    finally:
        first.kill(); first.wait()


@case
def 背景的掃描也算一份(w):
    tag, s = scanner(w), w.name("s")
    if w.do("run", "-d", "--name", s, tag, "scan", "/src").returncode: return False
    c, _ = w.exam(0)
    return refused(w.do(*c, "run", "--rm", "test"), s)


@case
def 掃完就可以考試(w):
    tag, s = scanner(w), w.name("s")
    done = [w.do("create", "--name", s, tag, "scan", "/src").returncode, w.do("start", "-a", s).returncode]
    c, _ = w.exam(0)
    return done == [0, 0] and w.do(*c, "run", "--rm", "test").returncode == 0


@case
def 沒有流程編號只能看(w):
    n = w.sleeper(A); c, _ = w.exam()
    look = [w.do(*x, piid=None).returncode for x in (["ps"], ["logs", n], ["inspect", n], ["images"], [*c, "ps"], [*c, "config", "-q"])]
    act = [w.do(*x, piid=None) for x in (["run", "--rm", IMAGE, "true"], ["rm", "-f", n], ["stop", n], ["exec", n, "true"], [*c, "up", "-d", "db"], [*c, "down"], ["volume", "create", w.name("v")])]
    return look == [0] * 6 and all(refused(r, "讀不到流程編號") for r in act) and alive(n)


@case
def 自己壞掉時不放行但看得到(w):
    n = w.sleeper(A); os.mkdir(w.lock)                # 鎖變成資料夾,打不開
    c, _ = w.exam()
    r = w.do(*c, "run", "--rm", "test")
    return r.returncode == 75 and "自己出錯" in r.stderr and w.do("ps").returncode == 0 and w.do("logs", n).returncode == 0


@case
def 不認得的不放行(w):
    return refused(w.do("swarm", "init"), "不認得") and refused(w.do("--host", "tcp://127.0.0.1:1", "rm", "x"), "別的 docker")


@case
def 結束碼和輸出照原樣(w):
    r = w.do("run", "--rm", IMAGE, "sh", "-c", "echo hello; exit 7")
    c, _ = w.exam()
    r2 = w.do(*c, "run", "--rm", "-T", "test", "sh", "-c", "echo hi; exit 5")
    return (r.returncode, r.stdout.strip(), r2.returncode, r2.stdout.strip().splitlines()[-1:]) == (7, "hello", 5, ["hi"])


# 壞例子:(拿掉哪條規則, 原文, 換成, 哪一題要紅)
BAD = [
    ("run 不貼編號", 'go(front + head + ["--label", "%s=%s" % (LABEL, piid)] + tail, take_turn()', "go(front + head + tail, take_turn()", "開的容器貼上流程編號"),
    ("compose 不疊標籤", '        extra += ["-f", tmp.name]', "        pass", "compose開的三種東西都有編號"),
    ("共用快取也照刪", 'only_mine("volume", shared if verb == "down" else [])', "pass", "共用的快取不貼編號也不可以刪"),
    ("刪除不看編號", "        if o is not None and o != mine:", "        if False:", "只刪得到自己的"),
    ("沒編號的當成自己的", "        if o is not None and o != mine:", "        if o and o != mine:", "只刪得到自己的"),
    ("container rm 沒有管", 'if kind in {"container", "volume", "network"} and verb in TOUCH:', 'if head[0] != "container" and verb in TOUCH:', "用編號也刪不到別人的"),
    ("只管 rm 不管停", 'TOUCH = {"rm", "stop", "kill", "restart", "start", "pause",', 'TOUCH = {"rm", "start",', "停別人的也不行"),
    ("compose down 不看是誰的", '        only_mine("container", project_containers(project))', "        pass", "別輪的專案不可以down"),
    ("prune 放行", '    if verb == "prune":\n', '    if verb == "prune":\n        go(["version"])\n', "整批清掉不行"),
    ("rmi 放行", '    if verb in {"rmi"} or', '    if verb in {"rmi"}: go(["version"])\n    if', "映像不刪"),
    ("拿不到位子也照跑", "fcntl.LOCK_EX | fcntl.LOCK_NB", "fcntl.LOCK_SH | fcntl.LOCK_NB", "同時第二份考試被拒"),
    ("只認檔名", "    for s in (config.get(\"services\") or {}).values():", "    if 'service-test' not in ' '.join(sys.argv): return False\n    for s in (config.get(\"services\") or {}).values():", "同時第二份考試被拒"),
    ("不看容器裡在跑什麼", "    busy = busy_containers()", "    busy = []", "背景還在編譯也算一份"),
    ("exec 不算考試", 'go(argv, take_turn() if HEAVY.search(" ".join(tail)) else None)', "go(argv)", "在容器裡直接考也算一份"),
    ("掃描不算考試", '("arch-qube" in image and "scan" in command.split())', "False", "考試在跑時不可以掃描"),
    ("start 不問要跑什麼", 'take_turn() if verb in {"start", "restart"} and heavy_start(targets) else None', "None", "先建好的掃描也不可以在考試時開"),
    ("掃描沒有佔位子", 'take_turn() if verb in {"start", "restart"} and heavy_start(targets) else None', "None", "掃描在跑時不可以考試"),
    ("看不到背景的掃描", r"|arch-qube\s+scan(?:\s|$)", "", "背景的掃描也算一份"),
    ("開資料庫也要排隊", "bool(built & asked or not asked)", "True", "考試時照樣可以開資料庫"),
    ("沒有編號也放行", '        raise No("讀不到流程編號(ARCANA_PIID),不能開、停、刪任何東西")', '        return "unknown-0000"', "沒有流程編號只能看"),
    ("自己壞掉就放行", "    except Exception as e:                       # noqa: BLE001 —— 自己壞掉時寧可不放行\n", "    except Exception as e:\n        go(sys.argv[1:])\n", "自己壞掉時不放行但看得到"),
    ("不認得就放行", '    raise No("不認得 docker %s,先不放行" % " ".join(head))', '    go(["version"])', "不認得的不放行"),
    ("吃掉結束碼", "    sys.exit(code if code >= 0 else 128 - code)", "    sys.exit(0)", "結束碼和輸出照原樣"),
]


def clean():
    for kind in ("container", "network", "volume"):
        for n in real(kind, "ls", *(["-a"] if kind == "container" else []), "--format", "{{.Names}}" if kind == "container" else "{{.Name}}").splitlines():
            if "guard-%s-" % RUN in n:
                real(kind, "rm", "-f", n, check=False)


def ask(name, guard):
    try:
        return bool(CASES[name](World(guard)))
    except Exception as e:                       # noqa: BLE001
        print("     (%s: %s)" % (type(e).__name__, str(e)[:300])); return None        # 題目自己壞掉,不是考出來的
    finally:
        clean()


bad = 0
if subprocess.run([REAL, "image", "inspect", IMAGE], capture_output=True).returncode:
    real("pull", "-q", IMAGE)
try:
    print("好例子")
    for n in CASES:
        ok = ask(n, GUARD); bad += not ok
        print("  %s %s" % ("✓" if ok else "✗", n), flush=True)
    src = open(GUARD).read()
    print("壞例子(要紅)")
    for i, (what, old, new, n) in enumerate(BAD):
        if src.count(old) != 1:
            print("  ✗ %s:沒有改到(%d 處)" % (what, src.count(old))); bad += 1; continue
        p = os.path.join(W, "bad-%d" % i)
        with open(p, "w") as f:
            f.write(src.replace(old, new))
        caught = ask(n, p) is False; bad += not caught
        print("  %s %s → %s" % ("✓" if caught else "✗ 沒抓到", what, n), flush=True)
finally:
    clean(); shutil.rmtree(W, ignore_errors=True)
    for i in real("images", "--format", "{{.Repository}}").splitlines():
        if i.startswith("guard-%s-" % RUN): real("rmi", "-f", i, check=False)
print("\n%s:%d 題、%d 個壞例子,%d 個不對" % ("全部通過" if not bad else "沒有過", len(CASES), len(BAD), bad))
sys.exit(bool(bad))
