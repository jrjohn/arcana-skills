#!/usr/bin/env python3
"""問題箱的規則:等多久、在不在、答案是哪一題的、晚到怎麼記 —— 跑法:python3 manager_desk_selftest.py
時間是假的,不用真的等。AI 能不能假冒經理,在 vault_selftest.py 用真的 AI 身分考。
最後把規則一條一條弄壞,對應的題目要變紅。
"""
import importlib.util, os, shutil, sys, tempfile

SRC = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "manager_desk.py"), encoding="utf-8").read()
Q = ("聊天室上限幾人?建議 500", "規格沒寫", "查過 SRS 第 3 章和 SDD 第 2 章")


def every(src):
    m = importlib.util.module_from_spec(importlib.util.spec_from_loader("d", None)); exec(compile(src, "manager_desk.py", "exec"), m.__dict__)
    out, dirs = {}, []

    def new(here=True):
        dirs.append(tempfile.mkdtemp()); rows, t = [], [1000.0]
        d = m.Desk(dirs[-1], lambda p, r: rows.append((p, r["status"], r["question"], r["answer"])), lambda: t[0])
        here is None or d.report(here, "晚上")
        return d, rows, t
    ask = lambda d, q=Q, p="p1", full=False: d.ask(p, "SA", *q, lambda: full)
    try:
        d, rows, t = new(); a = ask(d)
        out["丟了馬上拿到題號,還沒寫進紀錄"] = a.get("status") == "還在等" and a["secondsLeft"] == 480 and rows == []
        out["經理看得到題目"] = [(x["question"], x["secondsLeft"]) for x in d.waiting()] == [(Q[0], 480)]
        t[0] += 60; out["回答收得下"] = d.answer(a["ticket"], "答覆", "500 人") == {"ok": True, "status": "答覆"}
        got = d.look("p1", a["ticket"]); d.look("p1", a["ticket"])
        out["拿得到答案,只記一次"] = got["answered"] and got["answer"] == "500 人" and [r[1] for r in rows] == ["答覆"] and d.waiting() == []
        out["答過的不能改"] = d.answer(a["ticket"], "答覆", "900 人")["ok"] is False and d.look("p1", a["ticket"])["answer"] == "500 人"
        out["別輪拿不到這一題"] = "error" in d.look("p2", a["ticket"])

        d, rows, t = new(); a, b = ask(d), ask(d, ("第二題", "規格互相矛盾", "3.1 說 5 人,4.2 說 9 人"))
        d.answer(b["ticket"], "待決定", "要問 John")
        out["兩題同時等,各拿各的"] = d.look("p1", a["ticket"])["waiting"] and d.look("p1", b["ticket"]).get("answer") == "要問 John"
        out["待決定:叫它寫進待決定,不要猜"] = "待決定" in d.look("p1", b["ticket"])["next"] and "不要自己猜" in d.look("p1", b["ticket"])["next"]
        out["一輪第三題不收"] = ask(d).get("capped") is True and "ticket" in ask(d, p="p2")

        d, rows, t = new(); a = ask(d); t[0] += 479; still = d.look("p1", a["ticket"])["status"]; t[0] += 2
        late = d.look("p1", a["ticket"])
        out["8 分鐘沒回,就叫它改問別人"] = still == "還在等" and late["status"] == "經理沒回" and not late["waiting"] and "pm" in late["next"] and [r[1] for r in rows] == ["經理沒回"]
        d.answer(a["ticket"], "答覆", "300 人"); x = d.look("p1", a["ticket"])
        out["晚到的答案照樣記,標晚到"] = [r[1] for r in rows] == ["經理沒回", "晚到"] and rows[-1][3] == "300 人" and x["status"] == "晚到" and x["answer"] == "300 人"

        d, rows, t = new(); a = ask(d); t[0] += 900
        out["AI 沒回來拿,判定時也看得到"] = d.pending("p1") == [] and [r[1] for r in rows] == ["經理沒回"]
        d, rows, t = new(); a = ask(d); out["還在等的,判定時也看得到"] = [r["status"] for r in d.pending("p1")] == ["還在等"] and d.pending("p2") == []

        d, rows, t = new(False); a = ask(d)
        out["經理不在:馬上說,不用等"] = a["status"] == "經理不在" and not a["waiting"] and [r[1] for r in rows] == ["經理不在"] and d.waiting() == []
        d.report(True); out["不在的那次不算用掉"] = all("ticket" in ask(d) for _ in range(2))
        d, rows, t = new(); t[0] += 181; out["外面 3 分鐘沒消息,就當不在"] = ask(d)["status"] == "經理不在"
        out["從來沒報到過,就當不在"] = ask(new(None)[0])["status"] == "經理不在"

        d, rows, t = new()
        out["沒附依據:退回,不打擾經理"] = all("退回" in ask(d, q).get("error", "") for q in ((Q[0], "", Q[2]), (Q[0], "我想問", Q[2]), (Q[0], Q[1], "查過了"), ("", Q[1], Q[2]))) and d.waiting() == []
        out["沒有流程編號:不收"] = "error" in ask(d, p="")
        out["總題數用完:不收"] = ask(d, full=True).get("capped") is True
        a = ask(d); out["答案種類不對、空的、題號不對:不收"] = not any(d.answer(*x)["ok"] for x in ((a["ticket"], "可以", "好"), (a["ticket"], "答覆", "  "), ("nope", "答覆", "好")))
        e = m.Desk(dirs[-1], lambda *_: None, lambda: t[0]); out["節點重開,題目還在"] = [x["id"] for x in e.waiting()] == [a["ticket"]]
    except Exception as e:                                       # noqa: BLE001
        out["整套跑得完"] = False; out["_"] = repr(e)[:200]
    finally:
        for x in dirs: shutil.rmtree(x, ignore_errors=True)
    return out


bad = 0
for k, v in every(SRC).items():
    bad += v is not True; print("  %s %s%s" % ("✓" if v is True else "✗", k, "" if v in (True, False) else ":" + str(v)))
print("把規則弄壞(要紅)")
for what, a, b, k in [
    ("拿掉等待上限", 'elif self.now() > t["until"]:', "elif False:", "8 分鐘沒回,就叫它改問別人"),
    ("不看在不在", "            if not here:", "            if False:", "經理不在:馬上說,不用等"),
    ("只看最後一次說的", 'if abs(self.now() - p["at"]) > SILENT:', "if False:", "外面 3 分鐘沒消息,就當不在"),
    ("不看題號", 't for t in self._tickets(piid) if t["id"] == ticket', "t for t in self._tickets(piid)", "兩題同時等,各拿各的"),
    ("不看是哪一輪", 't for t in self._tickets(piid) if t["id"] == ticket', 't for t in self._tickets() if t["id"] == ticket', "別輪拿不到這一題"),
    ("晚到當準時", 'if a and a["at"] <= t["until"]:', "if a:", "晚到的答案照樣記,標晚到"),
    ("晚到的丟掉", '["晚到"] if a else []', "[]", "晚到的答案照樣記,標晚到"),
    ("不檢查依據", "why not in WHYS or len(evidence) < 10", "False", "沒附依據:退回,不打擾經理"),
    ("不限題數", "if len(mine) >= PER_RUN:", "if False:", "一輪第三題不收"),
    ("答過還能改", '            if t["answer"]:\n                return {"ok": False', '            if False:\n                return {"ok": False', "答過的不能改"),
    ("待決定當一般答案", '"待決定": "先不要做這一項,也不要自己猜。把它寫進你產出裡的「待決定」,其他的照做。"', '"待決定": "照這個答案做。"', "待決定:叫它寫進待決定,不要猜"),
    ("每看一次就記一次", "if s not in told:", "if True:", "拿得到答案,只記一次"),
    ("判定前不結算", 'if self._settle(t) == "還在等"]', 'if False]', "還在等的,判定時也看得到"),
]:
    assert SRC.count(a) == 1, (what, SRC.count(a))
    red = every(SRC.replace(a, b)).get(k) is not True
    bad += not red; print("  %s %s → %s" % ("✓" if red else "✗ 沒抓到", what, k))
print("全部通過" if not bad else "✗ 有 %d 題不對" % bad); sys.exit(bool(bad))
