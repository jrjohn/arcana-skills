#!/usr/bin/env python3
"""主線檢查與等候名單的自檢 —— 跑法:python3 main_lamp_selftest.py

GitHub 和流程引擎都是假的;沒認得的呼叫一律丟例外。最後把規則一條一條拿掉,對應的題目要變紅。
"""
import importlib.util, json, os, re, sys, tempfile

D = os.path.dirname(os.path.abspath(__file__))
SRC = open(os.path.join(D, "main_lamp.py"), encoding="utf-8").read()
R, J = "o/app", "continuous-integration/jenkins/branch"
A, B = "a" * 40, "b" * 40
T0 = 1_800_000_000


def load(src):
    spec = importlib.util.spec_from_loader("mg", None); m = importlib.util.module_from_spec(spec); exec(compile(src, "main_lamp.py", "exec"), m.__dict__); return m


def iso(t):
    import time
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


class Hub:
    """mains = {(repo, base): (sha, {燈: 結果})};runs = Actions;prs = {號碼: 欄位}"""
    def __init__(self, lamps=None, runs=(), sha=A, prs=None, fail=False, at=T0, past=()):
        self.mains = {(R, "main"): (sha, {J: "success"} if lamps is None else lamps)}
        self.past = [("%040x" % (i + 1), l) for i, l in enumerate(past)]          # 主線更舊的版本,新的在前
        self.runs, self.prs, self.fail, self.at, self.calls = list(runs), prs or {}, fail, at, []

    def __call__(self, a):
        self.calls.append(a)
        if self.fail: raise RuntimeError("HTTP 502")
        if a[:2] == ["pr", "list"]:
            return [{"number": n, "url": url(n), "isDraft": p.get("isDraft", False), "baseRefName": "main", "createdAt": iso(p.get("born", T0)), "labels": [{"name": x} for x in p.get("labels", ())]}
                    for n, p in self.prs.items() if p.get("state", "OPEN") == "OPEN"]
        if a[1] == "graphql":
            q = a[3][len("query=query"):]; out = {}
            for ra, o, n, body in re.findall(r'(r\d+): repository\(owner:"([^"]+)",name:"([^"]+)"\)\{ defaultBranchRef\{name\} (.*?)\}(?= r\d+: |\s*\}$)', q):
                x = out[ra] = {"defaultBranchRef": {"name": "main"}}
                for ba, base in re.findall(r'(b\d+): ref\(qualifiedName:"refs/heads/([^"]+)"', body):
                    sha, lamps = self.mains["%s/%s" % (o, n), base]
                    x[ba] = {"target": {"oid": sha, "status": {"contexts": [{"context": c, "state": s.upper(), "createdAt": iso(self.at)} for c, s in lamps.items()]} if lamps else None}}
                    n = re.search(r"history\(first:(\d+)\)", body)
                    if n: x[ba]["target"]["history"] = {"nodes": [{"status": {"contexts": [{"context": c, "state": s.upper()} for c, s in l.items()]} if l else None} for l in [lamps] + [l for _, l in self.past]][:int(n[1])]}
                for pa, num in re.findall(r"(p\d+): pullRequest\(number:(\d+)\)", body):
                    p = self.prs.get(int(num))
                    x[pa] = None if p is None else {"state": p.get("state", "OPEN"), "isDraft": p.get("isDraft", False), "title": p.get("title", "x"), "baseRefName": p.get("base", "main"), "headRefOid": p.get("head", B),
                                   "labels": {"nodes": [{"name": l} for l in p.get("labels", ())]}, "commits": {"nodes": [{"commit": {"status": {"state": p.get("lamp", "SUCCESS"), "contexts": [{"context": c, "state": s} for c, s in p.get("ctx", {}).items()]}}}]}}
            return {"data": out}
        m = re.fullmatch(r"repos/([\w.-]+/[\w.-]+)/git/ref/heads/(.+)", a[1])
        if m: return {"object": {"sha": self.mains[m[1], m[2]][0]}}
        m = re.match(r"repos/([\w.-]+/[\w.-]+)/commits/(\w+)/status", a[1])
        if m:
            lamps = next(l for s, l in [v for (r, _), v in self.mains.items() if r == m[1]] + self.past if s == m[2])
            return {"total_count": len(lamps), "statuses": [{"context": c, "state": s} for c, s in lamps.items()]}
        m = re.fullmatch(r"repos/[\w.-]+/[\w.-]+/commits\?sha=(\w+)&per_page=(\d+)", a[1])
        if m: return [{"sha": s} for s in [m[1]] + [s for s, _ in self.past]][:int(m[2])]
        if "/actions/runs?" in a[1]:
            return {"total_count": len(self.runs), "workflow_runs": [{"workflow_id": i, "run_number": 1, "name": n, "status": s, "conclusion": c} for i, (n, s, c) in enumerate(self.runs)]}
        raise AssertionError("沒預期的呼叫:%s" % a)


url = lambda n: "https://github.com/%s/pull/%d" % (R, n)


def every(src):
    m = load(src); out = {}
    st = lambda **k: m.main_state(Hub(**k), R)[1]
    out["主線全綠 → 可以合"] = st() == "green"
    out["主線在測 → 不合"] = st(lamps={J: "pending"}) == "waiting"
    out["主線紅 → 不合"] = st(lamps={J: "error"}) == "red" and st(lamps={J: "failure"}) == "red"
    out["一盞燈都沒有 → 不合"] = st(lamps={}) == "waiting"
    out["讀不到 → 不合"] = st(fail=True) == "waiting"
    out["只有發版燈是綠的 → 不合(springboot 12-30 真的這樣)"] = st(lamps={}, runs=[("release-please", "completed", "success")]) == "waiting"
    out["Actions 紅、Jenkins 綠 → 不合"] = st(runs=[("deps", "completed", "failure")]) == "red"
    out["沒看過的結果 → 不合"] = st(runs=[("deps", "completed", "something_new")]) == "waiting"
    # 疊的(STACK = 3):W = 還沒測完、G = 全綠、X = 紅。最左邊是最新版。
    default = m.STACK; W, G, X = {J: "pending"}, {J: "success"}, {J: "error"}
    def pile(*v, k=3, **kw):
        m.STACK = k
        try: return m.main_state(Hub(lamps=v[0], past=v[1:], **kw), R)[1]
        finally: m.STACK = 0
    out["疊:疊了 1、2 個還可以再合"] = pile(W, G) == pile({}, W, G) == "green"
    out["疊:滿 3 個就等"] = pile(W, W, W, G) == "waiting"
    out["疊:主線紅 → 一個都不合"] = pile(X, G) == "red" and pile(W, X, G) == "red" and pile(W, {}, X, G) == "red"
    out["疊:看得到的都沒綠過 → 不合"] = pile(W, W, W, W, W) == "waiting" and pile(W) == "waiting"
    out["疊:讀不到 → 不合"] = pile(W, G, fail=True) == "waiting"
    out["疊:最新版全綠,不管前面"] = pile(G, X) == "green"
    out["不疊(預設):在測就等"] = default == 0 and pile(W, G, k=0) == "waiting"
    # 真實例子:cloud-rust #380,2026-12-30 08:16 合進去的時候,主線 feac218 的回答原樣
    real = lambda a: ({"object": {"sha": "feac218" + "0" * 33}} if "/git/ref/" in a[1] else {"total_count": 0, "statuses": []} if "/status" in a[1] else {"total_count": 3, "workflow_runs": [
        {"workflow_id": 1, "run_number": 1, "conclusion": "skipped", "name": "PR Agent (Gemini Review)", "status": "completed"}, {"workflow_id": 1, "run_number": 2, "conclusion": "skipped", "name": "PR Agent (Gemini Review)", "status": "completed"},
        {"workflow_id": 2, "run_number": 1, "conclusion": "success", "name": "release-please", "status": "completed"}]})
    out["cloud-rust #380 那時候 → 不合"] = m.main_state(real, "jrjohn/arcana-cloud-rust")[1] == "waiting"
    m.NO_CI = frozenset({"o/none"})
    h = Hub(lamps={}); h.mains["o/none", "main"] = (A, {})
    out["名單上寫明沒有 CI → 放行;沒寫的 → 不放"] = m.main_state(h, "o/none")[1] == "green" and m.main_state(h, R)[1] == "waiting"

    def q(hub, d=None, path=None, engine=None):
        path = path or os.path.join(tempfile.mkdtemp(), "q.json"); sent, mails = [], []; now = [T0]
        x = m.Queue(path, hub, engine or (lambda u, e: sent.append(u)), lambda s, b: mails.append((s, b)), lambda: now[0], lambda *_: None); x.born = 0
        return x, sent, mails, now, path
    P = lambda **k: {n: k.get("p%d" % n, {}) for n in range(1, 4)}

    def filled(hub, order=(1, 2, 3)):
        x = q(hub)
        for i, n in enumerate(order): x[3][0] = T0 + i; x[0].finish(url(n), "main", "主線在測")
        return x
    hub = Hub(lamps={J: "pending"}, prs=P()); x, sent, mails, now, path = filled(hub)
    x.tick(); a = list(sent); hub.mains[R, "main"] = (A, {J: "success"}); x.tick(); b = list(sent); x.tick(); c = list(sent)
    out["主線在測不送;綠了送一個;同一版主線不連送"] = (a, b, c) == ([], [url(1)], [url(1)])
    hub.mains[R, "main"] = (B, {J: "success"}); x.tick(); out["主線換新版又綠了,送下一個"] = sent == [url(1), url(2)]
    now[0] += 1900; x.tick(); out["上一個送了半小時主線沒動,換下一個"] = sent == [url(1), url(2), url(3)]
    x, sent, *_ = filled(Hub(prs=P(p3={"title": "fix(security): x"}))); x.tick(); out["安全問題先送"] = sent == [url(3)]
    x, sent, *_ = filled(Hub(prs=P()), (2, 3, 1)); x.tick(); out["其他的,等最久的先送"] = sent == [url(2)]
    hub = Hub(prs=P(p1={"state": "CLOSED"}, p2={"isDraft": True}, p3={"lamp": "FAILURE"})); x, sent, _, _, path = filled(hub); x.tick(); early = list(sent)
    left = json.load(open(path))["prs"]; hub.prs[2]["isDraft"] = False; x.tick()
    out["關掉的移出;草稿和紅的不送,好了才送"] = url(1) not in left and len(left) == 2 and early == [] and sent == [url(2)]
    hub = Hub(lamps={J: "pending"}, prs=P()); x, sent, _, _, path = filled(hub); y, sent2, *_ = q(Hub(prs=P()), path=path); y.tick()
    out["重開節點,名單還在"] = sent2 == [url(1)]
    open(path, "w").write("{壞")
    try: y.tick(); ok = False
    except ValueError: ok = open(path).read() == "{壞"
    out["名單檔壞了 → 說出來,不當成空的"] = ok
    # 定時那一邊正在問 GitHub 的時候,另一個物件排進新的 PR:兩個都要在。
    import threading
    hub = Hub(lamps={J: "pending"}, prs=P()); x, _, _, _, path = q(hub); x.finish(url(1), "main", ""); y, *_ = q(hub, path=path); late = []
    real_ask = x._ask
    def slow(*a):
        t = threading.Thread(target=lambda: y.finish(url(2), "main", "")); t.start(); t.join(0.3); late.append(t); return real_ask(*a)
    x._ask = slow; x.tick(); late[0].join(5)
    out["定時看的時候又有新的排進來 → 不會不見"] = sorted(json.load(open(path))["prs"]) == [url(1), url(2)]
    hub = Hub(lamps={J: "pending"}, prs=P()); hub.mains["o/two", "main"] = (A, {}); x, *_ = filled(hub); x.finish("https://github.com/o/two/pull/1", "main", ""); n = len(hub.calls); x.tick([("o/two", "main")])
    out["看一次只問 GitHub 一次"] = len(hub.calls) - n == 1
    def down(u, e): raise RuntimeError("引擎沒開")
    x, _, _, _, path = q(Hub(prs=P()), engine=down); x.finish(url(1), "main", ""); x.tick(); z = json.load(open(path)); out["送不出去 → 留在名單,下次還能送"] = "going" not in z["prs"][url(1)] and not z["sent"]
    m.STACK = 3
    try:
        for name, past, want in (("疊:定時看,還沒滿就送", [G], [url(1)]), ("疊:定時看,滿了不送", [W, W, G], []), ("疊:定時看,前面紅的不送", [X, G], [])):
            x, sent, *_ = q(Hub(lamps=W, prs={1: {}}, past=past)); x.finish(url(1), "main", ""); x.tick(); out[name] = sent == want
    finally: m.STACK = 0
    # 送出去以後:有答案才移走;沒下文、暫時的失敗會再試;到上限寄信。
    hub = Hub(prs={1: {}}); x, sent, mails, now, path = q(hub); prs = lambda: json.load(open(path))["prs"]
    x.finish(url(1), "main", ""); x.tick(); a = url(1) in prs(); x.finish(url(1)); out["送出去還在名單;合了或真的不行才移走"] = a and url(1) not in prs()
    x.begin(url(1), "j"); y, sent2, *_ = q(hub, path=path); a = url(1) in prs(); now2 = _[1]; now2[0] = T0 + 60; y.tick(); b = list(sent2); now2[0] = T0 + 1900; y.tick()
    out["看到一半節點死掉 → 30 分後自己再送"] = a and b == [] and sent2 == [url(1)]
    x, sent, mails, now, path = q(Hub(prs={1: {}, 2: {}}))
    for n in (1, 2): now[0] = T0 + n; x.finish(url(n), "main", "")
    x.tick(); x.finish(url(1), why="HTTP 502", retry=True); now[0] += 300; x.tick(); out["暫時的失敗 → 排到後面,下一個先"] = sent == [url(1), url(2)] and prs().get(url(1), {}).get("tries") == 1
    x, sent, mails, now, path = q(Hub(prs={1: {}})); x.finish(url(1), "main", "")
    for _ in range(9): now[0] += 300; x.tick(); (url(1) in prs() and "going" in prs()[url(1)]) and x.finish(url(1), why="HTTP 502", retry=True)
    out["一直失敗 → 試 5 次,寄一封信,不再試"] = len(sent) == 5 and len(mails) == 1 and "502" in mails[0][1] and prs() == {}
    x, sent, mails, now, path = q(Hub(prs={1: {}})); x.finish(url(1), "main", "")
    for _ in range(9): now[0] += 1900; x.tick()
    out["每次都沒有下文 → 也是 5 次就叫人"] = len(sent) == 5 and len(mails) == 1 and prs() == {}
    x, sent, mails, now, path = q(Hub(lamps={J: "pending"}, prs={1: {}}))
    for _ in range(9): x.finish(url(1), "main", "主線在測")
    x, sent, mails, now, path = q(Hub(prs={1: {}})); x.begin(url(1))
    for _ in range(6): now[0] += 1900; y, s2, m2, n2, _p = q(Hub(prs={1: {}}), path=path); y.born = n2[0] = now[0]; y.tick(); mails += m2; sent += s2
    out["重開 6 次,PR 還在名單,不算失敗"] = url(1) in prs() and "tries" not in prs()[url(1)] and mails == [] and len(sent) == 6
    x, sent, mails, now, path = q(Hub(prs={1: {}}))
    for _ in range(4): x.finish(url(1), why="502", retry=True)
    x.finish(url(1), "main", "主線在測"); [x.finish(url(1), why="502", retry=True) for _ in range(4)]; out["中間有一次正常 → 次數從頭數"] = mails == [] and prs().get(url(1), {}).get("tries") == 4
    x, sent, mails, now, path = q(Hub(lamps={J: "pending"}, prs={1: {}}))
    for _ in range(9): x.finish(url(1), "main", "主線在測")
    out["等主線不算失敗"] = "tries" not in prs()[url(1)] and mails == []
    # 等人看:沒燈一直留著、不算次數、不寄信;燈綠了自己再送;推了新版就重新判。
    L = "manager-review"; hub = Hub(prs={1: {"ctx": {J: "SUCCESS"}}}); x, sent, mails, now, path = q(hub); x.finish(url(1), why="舊考題被動過", person=(L, B))
    for _ in range(9): now[0] += 90000; x.tick()
    out["等人看:沒燈 → 不送,留在名單,不算次數、不寄信"] = sent == [] and mails == [] and "tries" not in prs().get(url(1), {"tries": 1})
    hub.prs[1]["ctx"][L] = "PENDING"; hub.prs[1]["lamp"] = "PENDING"; x.tick(); a = list(sent); hub.prs[1]["ctx"][L] = "SUCCESS"; hub.prs[1]["lamp"] = "SUCCESS"; x.tick()
    out["等人看:燈綠了 → 自己再送"] = a == [] and sent == [url(1)]
    x, sent, *_ = q(Hub(prs={1: {"head": A, "ctx": {J: "SUCCESS"}}})); x.finish(url(1), why="x", person=(L, B)); x.tick(); out["等人看:推了新的一版 → 重新判"] = sent == [url(1)]
    hub = Hub(prs={1: {"ctx": {J: "SUCCESS"}}}); x, sent, _, _, path = q(hub); x.finish(url(1), why="x", person=(L, B)); y, s2, *_ = q(hub, path=path); y.tick(); out["等人看:重開節點還記得"] = s2 == [] and url(1) in prs()
    def deaf(*a): raise RuntimeError("信寄不出去")
    x, sent, mails, now, path = q(Hub(prs={1: {}})); x.alarm = deaf
    for _ in range(5): x.finish(url(1), why="502", retry=True)
    a = url(1) in prs(); x.alarm = lambda s, b: mails.append(s); x.tick(); out["叫人的信寄不出去 → 留著,下次再寄"] = a and len(mails) == 1 and prs() == {} and sent == []
    hub = Hub(prs={1: {"base": "fix/red"}}, at=T0 - 99999); hub.mains[R, "fix/red"] = (B, {J: "error"}); x, sent, mails, now, path = q(hub); x.finish(url(1), why="502", retry=True); x.tick()
    out["合進別人的分支、暫時失敗 → 不看主線,直接再送"] = sent == [url(1)] and mails == []
    hub = Hub(prs=P(p2={"labels": ["needs-human-merge"]}, p3={"isDraft": True}), lamps={J: "pending"}); x, _, _, _, path = q(hub); x.seed([R]); x.seed([R])
    out["第一次啟用收進開著的;標明等人看的和草稿不收;只收一次"] = list(json.load(open(path))["prs"]) == [url(1)] and sum(c[:2] == ["pr", "list"] for c in hub.calls) == 1
    hub = Hub(lamps={J: "error"}, prs=P(), at=T0 - 3600); x, _, mails, now, _ = filled(hub); x.tick(); a = len(mails); now[0] += 3700; x.tick(); x.tick(); b = len(mails)
    hub.mains[R, "main"] = (B, {J: "error"}); now[0] += 3600; x.tick(); c = len(mails); now[0] += 86400; x.tick(); mails[:] = [z for z in mails if "紅" in z[0]]
    out["主線紅 1 小時不叫;超過 2 小時叫一次;同一個專案一天一次"] = (a, b, c, len(mails)) == (0, 1, 1, 2) and "3 個 PR" in mails[0][1] and all(url(n) in mails[0][1] for n in (1, 2, 3)) and "自己按合併" in mails[0][1]
    hub = Hub(lamps={J: "pending"}, prs=P()); x, _, mails, now, _ = filled(hub); x.tick(); now[0] += 80000; x.tick(); a = len(mails); now[0] += 9000; x.tick(); x.tick(); b = len(mails); now[0] += 90000; x.tick()
    out["PR 等超過一天 → 一天叫一次"] = (a, b, len(mails)) == (0, 1, 2) and url(1) in mails[0][1] and "3 個 PR 在等" in mails[0][1]
    hub = Hub(lamps={J: "pending"}, prs=P(p2={"title": "fix(security): x"})); hub.mains["o/two", "main"] = (A, {}); x, _, mails, now, _ = filled(hub); x.finish("https://github.com/o/two/pull/1", "main", ""); now[0] += 90000; x.tick()
    out["兩個專案合成一封;安全更新寫在最上面"] = len(mails) == 1 and "o/two" in mails[0][1] and "o/app" in mails[0][1] and mails[0][1].split("\n")[:2] == ["這些是安全更新,要人看:", url(2)]
    got = []; x, *_ = q(Hub(prs=P()), engine=lambda u, e: got.append(e.get("job"))); x.finish(url(1), "main", "", "rust/PR-1"); x.tick()
    out["重新送的時候,工作名稱還是原本那個"] = got == ["rust/PR-1"]
    x, _, mails, _, _ = q(Hub(lamps={J: "error"}, at=T0 - 9999)); x.tick([(R, "main")]); out["沒有 PR 在等,要看的專案照樣叫"] = len(mails) == 1
    x, _, mails, _, _ = q(Hub(lamps={}, at=T0 - 9999)); x.tick([(R, "main")]); out["只是還沒輪到測 → 不叫"] = mails == []
    out["怪網址不收"] = x.finish("https://github.com/o/app/pull/1\" x", "main", "") is False and x.finish(url(1), 'main"', "") is False
    return out


def run(src):
    try: return every(src)
    except Exception as e: return {"整套跑得完": False, "_why": repr(e)[:200]}


bad = 0
for k, v in run(SRC).items(): bad += v is not True; print("  %s %s" % ("✓" if v is True else "✗", k if v in (True, False) else k + str(v)))
print("把規則拿掉(要紅)")
for a, b, k in [
    ('    if wait:\n        return "waiting"', '    if False:\n        return "waiting"', "沒看過的結果 → 不合"),
    ("    if red:\n        return \"red\"", "    if False:\n        return \"red\"", "主線紅 → 不合"),
    ('    if lost:\n', "    if False:\n", "只有發版燈是綠的 → 不合(springboot 12-30 真的這樣)"),
    ('    if lost:\n', "    if False:\n", "cloud-rust #380 那時候 → 不合"),
    ('return "", "waiting", "讀不到主線', 'return "", "green", "讀不到主線', "讀不到 → 不合"),
    ("    if repo in NO_CI:", "    if repo in NO_CI or not lamps:", "名單上寫明沒有 CI → 放行;沒寫的 → 不放"),
    ('lamps += [(r.get("name")', '_ = [(r.get("name")', "Actions 紅、Jenkins 綠 → 不合"),
    ("now - sent.get(\"at\", 0) < RESEND_SECS", "False", "主線在測不送;綠了送一個;同一版主線不連送"),
    ('(not e["security"], e.get("tries", 0), e["since"], url)', '(True, 0, e["since"], url)', "安全問題先送"),
    ('(not e["security"], e.get("tries", 0), e["since"], url)', '(not e["security"], 0, 0, url)', "其他的,等最久的先送"),
    ('"草稿" if p.get("isDraft") else ', "", "關掉的移出;草稿和紅的不送,好了才送"),
    ("        except FileNotFoundError:", "        except (FileNotFoundError, ValueError):", "名單檔壞了 → 說出來,不當成空的"),
    ('e.pop("going"); d["sent"]', 'd["sent"]', "送不出去 → 留在名單,下次還能送"),
    ("or now - d[\"alarmed\"].get(key, 0) < WAIT_SECS", "", "主線紅 1 小時不叫;超過 2 小時叫一次;同一個專案一天一次"),
    ("now - min(mine)[0] <= WAIT_SECS", "False", "PR 等超過一天 → 一天叫一次"),
    ('text = ("這些是安全更新', 'text = ("" and "這些是安全更新', "兩個專案合成一封;安全更新寫在最上面"),
    ("now - d[\"alarmed\"].get(\"waiting\", 0) < WAIT_SECS", "False", "PR 等超過一天 → 一天叫一次"),
    ('**({"base": base} if base else {}), **({"job": str(job)[:200]} if job else {})', '**({"base": base} if base else {})', "重新送的時候,工作名稱還是原本那個"),
    ("self.lock = _LOCK ", "self.lock = threading.RLock() ", "定時看的時候又有新的排進來 → 不會不見"),
    ('if n < STACK else', 'if n <= STACK else', "疊:滿 3 個就等"),
    ('        if s == "red":\n            return "red", "主線往回', '        if False:\n            return "red", "主線往回', "疊:主線紅 → 一個都不合"),
    ('    return "waiting", "往回看', '    return "green", "往回看', "疊:看得到的都沒綠過 → 不合"),
    ('stacked(past)[0] != "green"', 'False', "疊:定時看,滿了不送") if False else ('if not STACK or stacked(past)[0] != "green":', "if True:", "疊:定時看,還沒滿就送"),
    ("STACK = 0  ", "STACK = 3  ", "不疊(預設):在測就等"),
    (" and not person:", ":", "等人看:沒燈 → 不送,留在名單,不算次數、不寄信"),
    ('elif not e["state"] and (lamp, "SUCCESS") not in', 'elif False and (lamp, "SUCCESS") not in', "等人看:沒燈 → 不送,留在名單,不算次數、不寄信"),
    ('(lamp, "SUCCESS") not in [', '(lamp, "NEVER") not in [', "等人看:燈綠了 → 自己再送"),
    ('if e["head"] != seen:', "if False:", "等人看:推了新的一版 → 重新判"),
    ('            if not base and not retry and not person:', "            if not base and not person:", "一直失敗 → 試 5 次,寄一封信,不再試"),
    ('                        self._failed(d, url, e, "送出去以後', '                        e.pop("going") and str("送出去以後', "每次都沒有下文 → 也是 5 次就叫人"),
    ('if e["going"] < self.born:', "if False:", "重開 6 次,PR 還在名單,不算失敗"),
    ('                    e.pop("tries", None) ', "                    pass ", "中間有一次正常 → 次數從頭數"),
    ('        if e["tries"] < MAX_TRIES:', "        if True:", "一直失敗 → 試 5 次,寄一封信,不再試"),
    ("            e.update(going=self.clock(), ", "            d[\"prs\"].pop(u); e.update(going=self.clock(), ", "看到一半節點死掉 → 30 分後自己再送"),
    ('e["side"] = bool(', 'e["side"] = False and bool(', "合進別人的分支、暫時失敗 → 不看主線,直接再送"),
    ('ok = [u for u, e in sorted(', 'ok = [] and [u for u, e in sorted(', "主線紅 1 小時不叫;超過 2 小時叫一次;同一個專案一天一次"),
    ("now - last < STUCK_SECS", "False", "主線紅 1 小時不叫;超過 2 小時叫一次;同一個專案一天一次"),
    ("if repo in d[\"seeded\"] or", "if", "第一次啟用收進開著的;標明等人看的和草稿不收;只收一次"),
    ("if p.get(\"isDraft\") or any(", "if any(", "第一次啟用收進開著的;標明等人看的和草稿不收;只收一次"),
]:
    if SRC.count(a) != 1: bad += 1; print("  ✗ 沒有改到(%d 處):%s" % (SRC.count(a), a[:50])); continue
    g = run(SRC.replace(a, b)); ok = g.get(k) is False; bad += not ok; print("  %s %s%s" % ("✓" if ok else "✗ 沒抓到", k, "" if ok else " " + str(g.get("_why"))))
print("全部通過" if not bad else "沒有過:%d" % bad); sys.exit(bool(bad))
