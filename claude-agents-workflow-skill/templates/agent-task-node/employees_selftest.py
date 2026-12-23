#!/usr/bin/env python3
"""AI 員工(教訓、回顧會、退回給對的人、進化提案)的自驗 —— 跑法:python3 employees_selftest.py"""
import base64
import importlib.util
import json
import os
import sys

D = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("atn_server", os.path.join(D, "server.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
fails = []


def check(label, ok, got=""):
    print("  %s %s" % ("✓" if ok else "✗", label))
    if not ok:
        fails.append("%s: %s" % (label, str(got)[:400]))


L = {"sd": [{"kind": "avoid", "lesson": "漏列\n檔案", "source": "john"}], "pmreview": [{"kind": "keep", "lesson": "引用證據", "source": "retro"}]}

# ── 教訓真的進到 AI 的提示裡(攔在真的 _invoke_claude,不是直接呼叫產生器)──
seen = []


class Stop(Exception):
    pass


def catch(payload):
    raise Stop


m._image_blocks = catch
real = m._lessons_brief
m._lessons_brief = lambda p: seen.append(real(p)) or seen[-1]


def brief_of(payload):
    try:
        m._invoke_claude("P", "{}", payload, 1)
    except Stop:
        pass
    return seen[-1]


b = brief_of({"_piid": "i1", "_node": "SD", "_lessons": L})
check("SD 帶著自己的教訓,換行收成一行,標出主管指正", "【不要】漏列 檔案(主管親自指正)" in b and "引用證據" not in b, b)
check("沒有教訓的職位不多一段話", brief_of({"_piid": "i1", "_node": "Test", "_lessons": L}) == "")
check("諮詢沒有帶 _lessons,也拿得到同一輪的", "引用證據" in brief_of({"_piid": "i1", "_node": "consult-pm"}))
check("別的實例拿不到", brief_of({"_piid": "i2", "_node": "consult-pm"}) == "")
check("沒有實例編號就不共用", brief_of({"_node": "consult-pm"}) == "")

# ── 退回給對的人 ──
data = {"reworkOwner": "SD", "sdd": "{}", "pmReview": json.dumps({"verdict": "NOGO", "owner": "SD", "feedback": "漏列 a.rs"}),
        "fixPlan": json.dumps({"owner": "implement", "rootCause": "舊的計畫"})}
r = m._owner_rework_brief("sd", {"data": data})
check("SD 被退回時看得到原因,不混進別人的計畫", "漏列 a.rs" in r and "舊的計畫" not in r and "`sdd`" in r, r)
check("第一次做的那一關不會看到退回說明", m._owner_rework_brief("sa", {"data": data}) == "" and m._owner_rework_brief("sd", {"data": {}}) == "")
for verb in ("pm-review", "root-cause"):
    p = m.PROMPTS[verb]({"prUrl": "x", "_piid": "none"})
    check("%s 的提示要求指出 owner" % verb, "`owner`" in p and "taskBoundary" in p)
    check("%s 的合約有 owner" % verb, "test-harness" in m.SCHEMAS[verb]["properties"]["owner"]["enum"])
check("面向可以是沒驗到(null)", "null" in m.SCHEMAS["pm-review"]["properties"]["dimensions"]["items"]["properties"]["pass"]["type"])

# ── 收尾:平台的問題不關掉 PR ──
ran = []


class R:
    returncode, stdout, stderr = 0, "", ""


m.subprocess.run = lambda a, **k: ran.append(a) or R()
base = {"pr": json.dumps({"prUrl": "https://github.com/a/b/pull/3"}), "slug": "x"}
out = m.dispose_pr({**base, "pmReview": json.dumps({"verdict": "NOGO", "owner": "platform"})})
check("NOGO 但該修的是平台 → 轉草稿,不關", out["action"] == "converted to draft" and not any("close" in a for a in ran), ran)
ran.clear()
out = m.dispose_pr({**base, "reworkOwner": "test-harness"})
check("根因分析指向測試工具、沒有 PM 判決 → 轉草稿並說清楚", out["action"] == "converted to draft"
      and any("平台或測試工具" in x for a in ran for x in a), ran)
ran.clear()
out = m.dispose_pr({**base, "pmReview": json.dumps({"verdict": "NOGO", "owner": "implement"})})
check("NOGO 是實作的問題 → 照舊關掉", out["action"] == "closed", out)

# ── 回顧會的提示 ──
p = m.prompt_retro_meeting({"_piid": "none", "outcome": "ESCALATED", "handoffs": {"sa": "甲"}, "knownLessons": [{"id": 7, "role": "sa", "lesson": "乙"}]})
check("回顧會看得到交接與已有的教訓", "甲" in p and '"id": 7' in p and "sameAs" in p)

# ── 進化提案 ──
T = "# S\n\n內文\n"
one = m._skill_with_lesson(T, "sa", "一", ["r1"])
two = m._skill_with_lesson(one + "\n## 後面的章節\n\nz\n", "sd", "二", ["r2"])
check("第一條開一節,原文不動", one.startswith(T.rstrip()) and one.count(m._LESSON_HEADING) == 1, one)
check("第二條接在同一節,不跑到後面的章節", two.index("二") < two.index("## 後面的章節") and two.count(m._LESSON_HEADING) == 1 and two.endswith("z\n"), two)
check("已經有的不重複加", m._skill_with_lesson(one, "sa", "一", []) is None)

calls = []


def gh(a):
    calls.append(a)
    path = a[a.index("-X") + 2] if "-X" in a else a[1]
    if path.endswith("/git/ref/heads/main"):
        return {"object": {"sha": "b" * 40}}
    if "/contents/" in path:
        return {"content": base64.b64encode(T.encode()).decode()}
    if path.endswith("/pulls"):
        return {"html_url": "https://github.com/x/y/pull/9", "number": 9}
    if "/git/" in path:
        return {"sha": "c", "tree": {"sha": "t"}}
    if path.endswith("/labels"):
        return []
    raise AssertionError(a)


r = m.propose_skill_lesson({"id": 5, "role": "pmreview", "lesson": "引用 <b>證據</b>\n-->", "evidence": ["aaaaaaaa-1", "b", "c"]}, gh=gh)
flat = [x for a in calls for x in a]
check("開得出 PR", r.get("prUrl", "").endswith("/9"), r)
check("一定是草稿,而且標明要人合", "draft=true" in flat and "labels[]=needs-human-merge" in flat)
check("只動那一份 SKILL.md", [x for x in flat if x.startswith("tree[][path]=")] == ["tree[][path]=arcana-pm-skill/SKILL.md"])
check("從來不碰 main", not any("heads/main" in x and "-X" in a for a in calls for x in a) and "ref=refs/heads/lesson/5" in flat)
check("教訓裡的 HTML 註解清掉", not any("-->\n" in x and "引用" in x and x.count("-->") > 1 for x in flat))
calls.clear()
check("沒有 skill 的職位不開 PR", m.propose_skill_lesson({"id": 1, "role": "test", "lesson": "x"}, gh=gh)["prUrl"] == "" and not calls)


def broken(a):
    raise RuntimeError("422")


check("GitHub 壞掉時說原因,不拋例外", "422" in m.propose_skill_lesson({"id": 1, "role": "sa", "lesson": "x"}, gh=broken)["reason"])
check("畫面類的實作教訓寫進 Angular 那一份", m._skill_for("implement", "元件要有空狀態") == "arcana-angular-developer-skill"
      and m._skill_for("implement", "SQL 要參數化") == "arcana-rust-developer-skill")

for f in fails:
    print("  ✗", f)
print("employees selftest: %s" % ("FAIL %d" % len(fails) if fails else "ok"))
sys.exit(1 if fails else 0)
