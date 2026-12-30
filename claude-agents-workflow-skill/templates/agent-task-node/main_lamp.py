"""主線最新那一版測好而且全綠,PR 才可以合。不是的話先排隊,主線綠了再重新送。

為什麼(2026-12-30):合併只看 PR 自己的燈,沒看主線。cloud-rust 一個接一個合,主線最新版永遠輪不到測,
壞了也不知道是哪一個弄壞的。

- 主線在測、還沒測、紅的、讀不到 → 都不合。這不是 PR 的錯:排進名單,每 5 分鐘看一次。
- 該有的燈要點名。只看「有的燈都是綠的」不夠:有的專案主線只亮了「發版」那一盞,測試還沒跑。
- 沒有 CI 的專案要寫進 NO_CI 才放行,不用猜的。
- 主線紅的時候,修主線的 PR 也會被擋:由人看過再合。這裡沒有例外參數。
- 主線測一次要半天以上的專案,可以改成「疊的」(STACK,預設 0 = 不疊):主線在測時,從上次全綠那版算起,
  最多疊 STACK 個還沒測的版本。數的是主線上的提交,不管是誰合的。中間有一版是紅的 → 一個都不合。
- 重新送 = 從頭走一次完整的合併流程,用 PR 當時最新的版本;不沿用上一次的「可以」。

只用標準函式庫、不 import 別的檔:兩個環境的節點都裝得上。
"""
import json
import os
import re
import threading
import time

JENKINS = "continuous-integration/jenkins/branch"
LAMPS = {"jrjohn/arcana-skills": ("selftests",)}      # 不是 Jenkins 的專案:要看哪一盞
NO_CI = frozenset()                                    # 真的沒有 CI 的專案,一個一個寫
_BAD = {"FAILURE", "ERROR", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE", "STALE"}
_OK = {"SUCCESS", "NEUTRAL", "SKIPPED"}
STUCK_SECS, EVERY, RESEND_SECS = 2 * 3600, 300, 1800
STACK = 0                                                       # 還沒測完的主線版本最多疊幾個;0 = 主線最新版全綠才合下一個
MAX_TRIES = 5                                                   # 暫時的失敗試這麼多次還不行 → 叫人
WAIT_SECS = 24 * 3600                                        # PR 等主線等這麼久 → 叫人
_LOCK, _BORN = threading.RLock(), time.time()
_REPO = re.compile(r"[\w.-]+/[\w.-]+")


def wanted(repo):
    return LAMPS.get(repo, (JENKINS,))


def judge(repo, lamps):
    """lamps = [(名字, 結果)] → ("green" | "red" | "waiting", 一句話)。不認得的結果當成還沒好。"""
    if repo in NO_CI:
        return "green", "名單上寫明沒有 CI"
    lamps = [(str(n), str(s or "").upper()) for n, s in lamps]
    red = [n for n, s in lamps if s in _BAD]
    if red:
        return "red", "主線是紅的:%s" % "、".join(red[:5])
    if not lamps:
        return "waiting", "主線一盞燈都沒有,還沒測"
    wait = [n for n, s in lamps if s not in _OK]
    if wait:
        return "waiting", "主線還在測:%s" % "、".join(wait[:5])
    lost = [w for w in wanted(repo) if (w, "SUCCESS") not in lamps]
    if lost:
        return "waiting", "主線少了該有的燈:%s" % "、".join(lost)
    return "green", "主線全綠"


def _pages(gh, path, key):
    out, page = [], 1
    while True:
        d = gh(["api", "%s%sper_page=100&page=%d" % (path, "&" if "?" in path else "?", page)])
        got = d.get(key) if isinstance(d, dict) else None
        if not isinstance(got, list):
            raise RuntimeError("%s:回答裡沒有 %s" % (path, key))
        out += got
        if len(out) >= int(d.get("total_count") or 0):
            return out
        if not got:
            raise RuntimeError("%s:只拿到 %d 筆" % (path, len(out)))
        page += 1


def head_of(gh, repo, base):
    sha = str(((gh(["api", "repos/%s/git/ref/heads/%s" % (repo, base)]) or {}).get("object") or {}).get("sha") or "")
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise RuntimeError("讀不到 %s 的 %s 是哪一版" % (repo, base))
    return sha


def stacked(states):
    """states:主線從新到舊每一版的結果。→ (可不可以再合一個, 一句話)。只看最新版全綠的由呼叫端先處理。"""
    for n, s in enumerate(states):
        if s == "red":
            return "red", "主線往回數第 %d 版是紅的" % (n + 1)
        if s == "green":
            return ("green", "上次全綠以後疊了 %d 個,還可以再合" % n) if n < STACK else ("waiting", "還沒測完的已經疊了 %d 個,滿了" % n)
    return "waiting", "往回看 %d 版都沒有全綠的" % len(states)


def main_state(gh, repo, base="main"):
    """→ (主線版本, 狀態, 一句話)。讀不到就是 waiting,不丟例外:呼叫端只要看「是不是 green」。"""
    try:
        sha = head_of(gh, repo, base)
        state, why = _version(gh, repo, sha)
        if state != "waiting" or not STACK:
            return sha, state, why
        got = gh(["api", "repos/%s/commits?sha=%s&per_page=%d" % (repo, sha, STACK + 1)])
        shas = [str(c.get("sha") or "") for c in got] if isinstance(got, list) else []
        if not shas or shas[0] != sha:
            raise RuntimeError("讀不到前面幾版")
        states = [state]
        for s in shas[1:]:
            states.append(_version(gh, repo, s)[0])
            if states[-1] != "waiting":
                break
        state, more = stacked(states)
        return sha, state, "%s;%s" % (why, more)
    except Exception as e:                                       # noqa: BLE001
        return "", "waiting", "讀不到主線:%s" % str(e)[:160]


def _version(gh, repo, sha):
    """主線某一版的全部燈 → judge() 的答案。讀不到會丟例外。"""
    lamps = [(s.get("context"), s.get("state")) for s in _pages(gh, "repos/%s/commits/%s/status" % (repo, sha), "statuses")]
    newest = {}
    for r in _pages(gh, "repos/%s/actions/runs?head_sha=%s" % (repo, sha), "workflow_runs"):
        old = newest.get(r.get("workflow_id"))
        if old is None or (r.get("run_number") or 0) > (old.get("run_number") or 0):
            newest[r.get("workflow_id")] = r
    lamps += [(r.get("name"), r.get("conclusion") if r.get("status") == "completed" else r.get("status")) for r in newest.values()]
    return judge(repo, lamps)


_Q = """%s: repository(owner:"%s",name:"%s"){ defaultBranchRef{name} %s }"""
_Q_BASE = """%s: ref(qualifiedName:"refs/heads/%s"){ target{ ... on Commit{ oid status{ contexts{ context state createdAt } } %s} } }"""
_Q_PR = """%s: pullRequest(number:%d){ state isDraft title baseRefName headRefOid labels(first:30){nodes{name}} commits(last:1){nodes{commit{ status{ state contexts{ context state } } }}} }"""


def _security(pr):
    names = [str(n.get("name") or "").lower() for n in ((pr.get("labels") or {}).get("nodes") or [])]
    t = str(pr.get("title") or "").lower()
    return any("security" in n and "block" not in n for n in names) or bool(re.match(r"\w+\(security\)|\[security\]|security\b", t)) or "[security]" in t


class Queue:
    """等主線的 PR。存成檔,重開節點不會不見。一次檢查只問 GitHub 一次(GraphQL,全部專案一起問)。"""

    def __init__(self, path, gh, send, alarm, clock=time.time, say=print):
        self.path, self.gh, self.send, self.alarm, self.clock, self.say = path, gh, send, alarm, clock, say
        self.born = _BORN                                        # 這個程式什麼時候開的
        self.lock = _LOCK                                        # 整個程式同一把:排進名單和定時看是不同的物件

    def load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
        except FileNotFoundError:
            d = {}
        # 檔案壞了要說出來:當成空的會讓排隊的 PR 靜靜消失。
        for k in ("prs", "sent", "alarmed"):
            d.setdefault(k, {})
        d.setdefault("seeded", [])
        return d

    def save(self, d):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(self.path + ".tmp", self.path)

    def _entry(self, d, url, base):
        m = re.fullmatch(r"https://github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)/?", str(url or "").strip())
        if not m or not re.fullmatch(r"[\w./-]+", str(base or "")):
            return None, None
        u = m.group(0).rstrip("/")
        return u, d["prs"].setdefault(u, {"repo": m[1], "num": int(m[2]), "since": self.clock(), "base": base})

    def begin(self, url, job=""):
        """合併流程開始看這個 PR。先記下來:做到一半節點死掉,名單上還有它。"""
        with self.lock:
            d = self.load(); u, e = self._entry(d, url, "main")
            if not u:
                return False
            e.update(going=self.clock(), **({"job": str(job)[:200]} if job else {}))
            self.save(d)
        return True

    def finish(self, url, base=None, why="", job="", retry=False, person=None):
        """看完了。person = (燈, 版本):要有人看過,那盞燈綠了才再送,不算次數、不寄信;base = 主線還不能合,繼續排(不算次數);retry = 暫時的失敗,再試,到上限就叫人;都沒有 = 合了或真的不行,移走。"""
        with self.lock:
            d = self.load(); u, e = self._entry(d, url, base or "main")
            if not u:
                return False
            e.pop("going", None); d["sent"].pop("%s@%s" % (e["repo"], e["base"]), None)      # 有答案了,下一個不用再等
            if person:
                e["person"] = list(person)                       # 這一版等人看;推了新版就重新判
            else:
                e.pop("person", None)
            if not base and not retry and not person:
                del d["prs"][u]
            else:
                e.update(why=str(why)[:200], **({"base": base} if base else {}), **({"job": str(job)[:200]} if job else {}))
                if retry:
                    self._failed(d, u, e, why)
                else:
                    e.pop("tries", None)                         # 這次看得到、答得出來:失敗從頭數
            self.save(d)
        return True

    def _failed(self, d, url, e, why):
        """暫時的失敗又一次。到上限:寄信、移走;信寄不出去就留著,下次再寄。"""
        e.pop("going", None); e["tries"] = e.get("tries", 0) + 1; e["why"] = str(why)[:200]
        if e["tries"] < MAX_TRIES:
            return
        try:
            self.alarm("合不進去,要人看:%s#%d" % (e["repo"], e["num"]), "%s\n試了 %d 次都沒有成功,不再自動試。最後一次的原因:%s" % (url, e["tries"], e["why"]))
            del d["prs"][url]
        except Exception as x:                                   # noqa: BLE001
            self.say("[main-gate] 警報沒送出去,下次再試:%s" % str(x)[:160])

    def seed(self, repos):
        """第一次啟用:把已經開著的 PR 收進來一次。能不能合,之後照樣從頭判。草稿和標明等人看的不收。"""
        with self.lock:
            d = self.load()
            for repo in repos:
                if repo in d["seeded"] or not _REPO.fullmatch(repo):
                    continue
                prs = self.gh(["pr", "list", "-R", repo, "--state", "open", "--limit", "100", "--json", "number,url,isDraft,baseRefName,createdAt,labels"])
                if not isinstance(prs, list):
                    raise RuntimeError("讀不到 %s 開著的 PR" % repo)
                for p in prs:
                    if p.get("isDraft") or any("human" in str(x.get("name")) or "block" in str(x.get("name")) for x in p.get("labels") or []):
                        continue
                    d["prs"].setdefault(p["url"], {"repo": repo, "num": int(p["number"]), "base": p.get("baseRefName") or "main", "why": "第一次啟用時就開著",
                                                   "since": _when(p["createdAt"])})
                d["seeded"].append(repo)
            self.save(d)

    def _ask(self, d, watch):
        repos = {}
        for r, b in watch:
            repos.setdefault(r, {"bases": set(), "prs": []})["bases"].add(b)
        for url, e in d["prs"].items():
            x = repos.setdefault(e["repo"], {"bases": set(), "prs": []}); x["bases"].add(e["base"]); x["prs"].append((url, e))
        if not repos:
            return {}, {}
        q, where = [], {}
        for i, (r, x) in enumerate(sorted(repos.items())):
            parts = []
            for j, b in enumerate(sorted(x["bases"])):
                where["r%d" % i, "b%d" % j] = ("base", r, b); parts.append(_Q_BASE % ("b%d" % j, b, "history(first:%d){nodes{ status{ contexts{ context state } } }} " % (STACK + 1) if STACK else ""))
            for j, (url, e) in enumerate(x["prs"]):
                where["r%d" % i, "p%d" % j] = ("pr", url, None); parts.append(_Q_PR % ("p%d" % j, e["num"]))
            q.append(_Q % ("r%d" % i, r.split("/")[0], r.split("/")[1], " ".join(parts)))
        got = (self.gh(["api", "graphql", "-f", "query=query{ %s }" % " ".join(q)]) or {}).get("data") or {}
        bases, prs = {}, {}
        for (a, b), (kind, x, y) in where.items():
            v = (got.get(a) or {}).get(b)
            if kind == "base":
                bases[x, y] = (v or {}).get("target")
            else:
                prs[x] = v
        self.default = {r: ((got.get("r%d" % i) or {}).get("defaultBranchRef") or {}).get("name") for i, r in enumerate(sorted(repos))}
        return bases, prs

    def tick(self, watch=()):
        """看一次。回傳這次重新送了哪些。watch = 就算沒有 PR 在等,也要看主線有沒有紅太久的 [(repo, base)]。"""
        with self.lock:
            now, d = self.clock(), self.load()
            bases, prs = self._ask(d, watch)
            ready = {}
            for url, e in list(d["prs"].items()):
                p = prs.get(url)
                if not p:
                    continue                                     # 這次沒讀到:留著
                if p.get("state") != "OPEN":
                    del d["prs"][url]; self.say("[main-gate] %s 已經%s,移出名單" % (url, "合了" if p.get("state") == "MERGED" else "關了")); continue
                e.update(security=_security(p), base=p.get("baseRefName") or e["base"], head=p.get("headRefOid"))
                last = (((p.get("commits") or {}).get("nodes") or [{}])[0].get("commit") or {}).get("status") or {}
                e["state"] = "草稿" if p.get("isDraft") else "" if last.get("state") == "SUCCESS" else "PR 自己的燈不是全綠"
                if e.get("person"):
                    lamp, seen = e["person"]
                    if e["head"] != seen:
                        e.pop("person")                          # 有新的一版:重新判,不沿用
                    elif not e["state"] and (lamp, "SUCCESS") not in [(x.get("context"), x.get("state")) for x in last.get("contexts") or []]:
                        e["state"] = "等人看(%s 還沒綠)" % lamp
                e["side"] = bool(self.default.get(e["repo"])) and e["base"] != self.default[e["repo"]]       # 合進別人的分支:不看主線
                if "going" in e:
                    if now - e["going"] < RESEND_SECS:
                        continue                                 # 還在看
                    if e["going"] < self.born:
                        e.pop("going")                           # 節點自己重開過:不是 PR 的錯,不算一次
                    else:
                        self._failed(d, url, e, "送出去以後沒有下文(流程中途停掉?)")
                    if url not in d["prs"]:
                        continue
                if e.get("tries", 0) >= MAX_TRIES:
                    self._failed(d, url, e, e["why"]); continue
                if not e["state"]:
                    ready.setdefault((e["repo"], e["base"]), []).append((not e["security"], e.get("tries", 0), e["since"], url))
            for (repo, base), c in bases.items():
                self._stuck(d, repo, base, c, now)
            self._waiting(d, bases, now)
            out = []
            for (repo, base), items in sorted(ready.items()):
                c = bases.get((repo, base)) or {}
                lamps = [(x.get("context"), x.get("state")) for x in ((c.get("status") or {}).get("contexts") or [])]
                # 便宜的先看;Jenkins 那盞綠了,才花力氣把全部的燈讀一遍。
                side = d["prs"][items[0][3]]["side"]
                if not side and repo not in NO_CI and repo not in LAMPS and judge(repo, lamps)[0] != "green":
                    past = [judge(repo, [(x.get("context"), x.get("state")) for x in ((v.get("status") or {}).get("contexts") or [])])[0]
                            for v in ((c.get("history") or {}).get("nodes") or [])]
                    if not STACK or stacked(past)[0] != "green":
                        continue
                sent = d["sent"].get("%s@%s" % (repo, base)) or {}
                if sent.get("main") == c.get("oid") and now - sent.get("at", 0) < RESEND_SECS:
                    continue                                     # 一個專案一次送一個;上一個還在處理
                sha, state, why = (c.get("oid"), "green", "") if side else main_state(self.gh, repo, base)
                if state != "green":
                    continue
                url = min(items)[3]; e = d["prs"][url]; e["going"] = now
                d["sent"]["%s@%s" % (repo, base)] = {"url": url, "main": sha, "at": now}
                self.save(d)                                     # 先記再送:送到一半停掉,寧可少送也不要一直重送
                try:
                    self.send(url, e)
                    out.append(url); self.say("[main-gate] 主線綠了,重新送 %s(還有 %d 個在等)" % (url, len(items) - 1))
                except Exception as x:                           # noqa: BLE001
                    e.pop("going"); d["sent"].pop("%s@%s" % (repo, base)); self.say("[main-gate] 重新送失敗,放回名單:%s" % str(x)[:160])
            self.save(d)
            return out

    def _waiting(self, d, bases, now):
        """PR 等主線超過 24 小時 → 所有專案合成一封總表,一天一封。安全更新排最上面。"""
        rows = []
        for repo, base in sorted({(e["repo"], e["base"]) for e in d["prs"].values()}):
            mine = [(e["since"], u, e) for u, e in d["prs"].items() if (e["repo"], e["base"]) == (repo, base) and not e.get("state") and not e.get("side")]
            c = bases.get((repo, base)) or {}
            lamps = [(x.get("context"), x.get("state")) for x in ((c.get("status") or {}).get("contexts") or [])]
            state, why = judge(repo, lamps)
            if not mine or now - min(mine)[0] <= WAIT_SECS or state == "green":
                continue
            since = min(mine)[0]
            rows.append((not any(e.get("security") for _, _, e in mine), since, "%s 的 %s:%s,%d 個 PR 在等,最久的等了 %d 小時:%s"
                         % (repo, base, why, len(mine), (now - since) // 3600, min(mine)[1]), [u for _, u, e in sorted(mine, key=lambda x: x[0]) if e.get("security")]))
        if not rows or now - d["alarmed"].get("waiting", 0) < WAIT_SECS:
            return
        rows.sort(key=lambda r: r[:2])
        safe = [u for r in rows for u in r[3]]
        text = ("這些是安全更新,要人看:\n%s\n\n" % "\n".join(safe) if safe else "") + "\n".join(r[2] for r in rows)
        try:
            self.alarm("%d 個專案的 PR 等主線超過一天" % len(rows), text + "\n\n主線測好而且全綠才會合。請看主線的建置是不是排不到。一天只寄一封。")
            d["alarmed"]["waiting"] = now
        except Exception as x:                                   # noqa: BLE001
            self.say("[main-gate] 警報沒送出去,下次再試:%s" % str(x)[:160])

    def _stuck(self, d, repo, base, commit, now):
        """主線紅了超過 2 小時、沒有新的建置 → 叫人,同一個專案一天一次。不自動重跑。"""
        if not commit:
            return
        lamps = (commit.get("status") or {}).get("contexts") or []
        red = [x for x in lamps if str(x.get("state") or "").upper() in _BAD]
        key = "%s@%s" % (repo, base)
        if not red:
            return
        last = max(_when(x.get("createdAt")) for x in lamps)
        if now - last < STUCK_SECS or now - d["alarmed"].get(key, 0) < WAIT_SECS:
            return
        mine = [(u, e) for u, e in d["prs"].items() if (e["repo"], e["base"]) == (repo, base)]
        if any(e.get("side") for _, e in mine):
            return                                               # 不是主線
        ok = [u for u, e in sorted(mine, key=lambda x: x[1]["since"]) if e.get("state") == ""]
        try:
            self.alarm("主線紅太久:%s" % repo, "%s 的 %s 停在紅的已經 %d 小時,沒有新的建置(版本 %s,紅的:%s)。\n有 %d 個 PR 在等,主線沒綠都不會自動合。\n"
                       "修主線的 PR 也一樣,要有人看過、自己按合併。PR 自己已經全綠的:\n%s"
                       % (repo, base, (now - last) // 3600, str(commit.get("oid"))[:7], "、".join(x["context"] for x in red), len(mine), "\n".join(ok[:30]) or "(沒有)"))
            d["alarmed"][key] = now
        except Exception as x:                                   # noqa: BLE001
            self.say("[main-gate] 警報沒送出去,下次再試:%s" % str(x)[:160])


def _when(s):
    import calendar
    try:
        return calendar.timegm(time.strptime(str(s)[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return 0


def run_forever(q, repos=(), watch=()):
    bad = 0
    while True:
        try:
            q.seed(repos)
            q.tick(watch)
            bad = 0
        except Exception as e:                                   # noqa: BLE001
            bad += 1
            print("[main-gate] 這次沒看成(名單留著):%s" % str(e)[:200], flush=True)
            if bad == 12:                                        # 連續一小時都沒看成:沒有人在看名單了
                try:
                    q.alarm("等主線的名單一小時沒看成", "PR 都不會自動合。最後的錯:%s" % str(e)[:300])
                except Exception as x:                           # noqa: BLE001
                    bad = 0; print("[main-gate] 警報沒送出去:%s" % str(x)[:160], flush=True)
        time.sleep(EVERY)
