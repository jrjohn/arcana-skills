"""節點問經理:問題箱。

AI 丟一題,拿到題號就回去做事;經理在外面回答;AI 拿題號來看好了沒。
這裡只管箱子裡的規則(在不在、等多久、答案是哪一題的、有沒有晚到),不碰網路、不叫 AI。
箱子放在 AI 進不去的地方。誰可以回答,由 server.py 的守門決定。
"""
import json
import os
import threading
import time
import uuid

WAIT = 480          # 一題最多等幾秒
SILENT = 180        # 外面多久沒報到,就當經理不在
PER_RUN = 2         # 一輪最多問幾題
KINDS = ("答覆", "待決定", "問別人")
WHYS = ("規格沒寫", "規格互相矛盾")
NOT_ASKED = ("經理不在", "晚到")   # 這兩種列不算用掉一題
NEXT = {
    "答覆": "照這個答案做。",
    "待決定": "先不要做這一項,也不要自己猜。把它寫進你產出裡的「待決定」,其他的照做。",
    "問別人": "經理請你改問 pm、spec 或 uiux。",
    "經理沒回": "經理沒回。改問 pm 或 spec,並在產出裡寫明這一點經理沒有回答。",
    "經理不在": "經理不在,不用等。改問 pm 或 spec,並在產出裡寫明這一點沒有問到經理。",
    "晚到": "這個答案晚到。還沒做到這裡就照它做;已經做了別的,就在產出裡寫明兩者差在哪。",
}


class Desk:
    def __init__(self, root, record, now=time.time):
        """record(piid, 列):把一題寫進這一輪的問答紀錄。只會叫一次。"""
        self.dir, self.record, self.now, self.lock = os.path.join(root, "manager"), record, now, threading.RLock()

    def _write(self, name, data):
        os.makedirs(self.dir, mode=0o700, exist_ok=True)
        tmp = os.path.join(self.dir, name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, os.path.join(self.dir, name))

    def _read(self, name):
        try:
            with open(os.path.join(self.dir, name), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def _tickets(self, piid=None):
        try:
            names = sorted(n for n in os.listdir(self.dir) if n.startswith("q-") and n.endswith(".json"))
        except OSError:
            return []
        got = [t for t in map(self._read, names) if t and (piid is None or t["piid"] == piid)]
        return sorted(got, key=lambda t: t["at"])

    # ── 經理在不在 ──
    def report(self, here, why=""):
        self._write("here.json", {"at": self.now(), "here": here is True, "why": str(why)[:200]})

    def present(self):
        p = self._read("here.json")
        if not p:
            return False, "外面沒有人報到過"
        if abs(self.now() - p["at"]) > SILENT:
            return False, "外面超過 %d 分鐘沒有消息" % (SILENT // 60)
        return p["here"], p["why"]

    # ── 一題的狀況 ──
    @staticmethod
    def _row(t, status, answer=None):
        a = answer or {}
        return {"role": "manager", "askedBy": t["node"], "question": t["question"], "why": t["why"], "evidence": t["evidence"],
                "answer": a.get("text", ""), "status": status, "confident": True if status == "答覆" else None, "missing": None,
                "ticket": t["id"], "waited": round((a.get("at") or t["until"]) - t["at"])}

    def _settle(self, t):
        """有結果就記下來,每種結果只記一次。回這一題現在的狀況。"""
        a, told = t["answer"], t["told"]
        if a and a["at"] <= t["until"]:
            now = [a["kind"]]
        elif self.now() > t["until"]:
            now = ["經理沒回"] + (["晚到"] if a else [])
        else:
            return "還在等"
        for s in now:
            if s not in told:
                self.record(t["piid"], self._row(t, s, None if s == "經理沒回" else a))
                told.append(s)
                self._write("q-%s.json" % t["id"], t)
        return now[-1]

    def _say(self, t, status):
        out = {"ticket": t["id"], "status": status, "waiting": status == "還在等", "answered": bool(t["answer"])}
        if status == "還在等":
            left = max(0, round(t["until"] - self.now()))
            return dict(out, secondsLeft=left, next="先繼續做別的。交件以前再拿這個題號來看一次;那時還在等,就等到剩 0 秒。")
        if t["answer"]:
            out["answer"], out["kind"] = t["answer"]["text"], t["answer"]["kind"]
        return dict(out, next=NEXT[status] + (NEXT[t["answer"]["kind"]] if status == "晚到" and t["answer"]["kind"] != "答覆" else ""))

    # ── AI 這一邊 ──
    def ask(self, piid, node, question, why, evidence, full):
        """full():這一輪的總題數是不是用完了。"""
        if not piid:
            return {"answered": False, "error": "沒有流程編號,不能問經理"}
        if not question or why not in WHYS or len(evidence) < 10:
            return {"answered": False, "error": "退回:問經理要附依據。`question` 寫問題;`why` 只能填 %s;`evidence` 寫你查過哪裡、"
                                                "或哪兩句互相矛盾。寫不出依據,就改問 pm、spec 或 uiux。" % " 或 ".join(WHYS)}
        with self.lock:
            mine = self._tickets(piid)
            if full():
                return {"answered": False, "capped": True, "error": "這一輪的題數用完了。用手上有的資料決定,並寫明是假設。"}
            if len(mine) >= PER_RUN:
                return {"answered": False, "capped": True, "error": "一輪最多問經理 %d 題,用完了。改問 pm 或 spec。" % PER_RUN}
            now = self.now()
            t = {"id": uuid.uuid4().hex[:8], "piid": piid, "node": node, "question": question[:2000], "why": why,
                 "evidence": evidence[:1000], "at": now, "until": now + WAIT, "answer": None, "told": []}
            here, reason = self.present()
            if not here:
                self.record(piid, dict(self._row(dict(t, until=now), "經理不在"), missing=reason))
                return {"answered": False, "status": "經理不在", "waiting": False, "reason": reason, "next": NEXT["經理不在"]}
            self._write("q-%s.json" % t["id"], t)
            return self._say(t, "還在等")

    def look(self, piid, ticket):
        with self.lock:
            t = next((t for t in self._tickets(piid) if t["id"] == ticket), None)
            if not t:
                return {"answered": False, "error": "這一輪沒有這個題號"}
            return self._say(t, self._settle(t))

    def pending(self, piid):
        """還沒有結果的題。有結果的順手記下來。"""
        with self.lock:
            return [dict(self._row(t, "還在等"), waited=None) for t in self._tickets(piid) if self._settle(t) == "還在等"]

    # ── 經理這一邊 ──
    def waiting(self):
        with self.lock:
            return [dict(t, status=s, secondsLeft=max(0, round(t["until"] - self.now()))) for t in self._tickets()
                    for s in [self._settle(t)] if not t["answer"]]

    def answer(self, ticket, kind, text):
        if kind not in KINDS or not text.strip():
            return {"ok": False, "error": "種類只能是 %s,而且要有內容" % "、".join(KINDS)}
        with self.lock:
            t = next((t for t in self._tickets() if t["id"] == ticket), None)
            if not t:
                return {"ok": False, "error": "沒有這個題號"}
            if t["answer"]:
                return {"ok": False, "error": "這一題答過了,不能改"}
            t["answer"] = {"kind": kind, "text": text.strip()[:4000], "at": self.now()}
            self._write("q-%s.json" % ticket, t)
            return {"ok": True, "status": self._settle(t)}
