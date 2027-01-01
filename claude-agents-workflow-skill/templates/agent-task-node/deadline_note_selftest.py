#!/usr/bin/env python3
"""寫程式關有沒有告訴 AI 幾點會被切斷 —— 跑法:python3 deadline_note_selftest.py

每條都有壞例子:把那條規則拿掉,對應的題目要變紅。
"""
import importlib.util, os, sys, tempfile, time

D = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, D); os.environ.setdefault("STUB", "")
SOURCE = open(os.path.join(D, "server.py"), encoding="utf-8").read()
NOON = time.mktime((2027, 1, 3, 12, 0, 0, 0, 0, -1))


def load(text):
    d = tempfile.mkdtemp(); p = os.path.join(d, "server.py")
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)
    spec = importlib.util.spec_from_file_location("atn_" + os.path.basename(d).replace("-", "_"), p)
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    return m


def checks(text):
    m = load(text)
    note = m._deadline_note(3300, NOON)
    sent = []
    m.WALL_ON = False
    m._invoke_claude_in = lambda prompt, *_: sent.append(prompt) or {}
    m.time = type("T", (), {**{k: getattr(time, k) for k in dir(time) if not k.startswith("_")}, "time": staticmethod(lambda: NOON)})
    m._invoke_claude_once("做這件事", "{}", {"tell_deadline": True}, 3300)
    m._invoke_claude_once("做這件事", "{}", {}, 3300)
    m.time.time = staticmethod(lambda: NOON + 1800)
    m._invoke_claude_once("再做一次", "{}", {"tell_deadline": True}, 1800)
    body = text[text.index("def implement_flow("):]
    body = body[:body.index("\ndef ")]
    told, called = body.find('cp["tell_deadline"] = True'), body.find("_invoke_claude(full_prompt, schema, cp,")
    return {
        "說出幾點切斷": "12:55 會被直接切斷" in note,
        "最後 10 分鐘不開新考試": "12:45 以後不要再開新的完整考試、架構掃描" in note,
        "沒考完要照實寫": "`testsPass` 寫 false" in note,
        "真的送給 AI": "12:55" in sent[0],
        "別的關不受影響": sent[1] == "做這件事",
        "重做時重新算": "13:00 會被直接切斷" in sent[2],
        "時間很短時不叫它馬上停": "以後不要再開" not in m._deadline_note(900, NOON),
        "寫程式關有打開": 0 < told < called,
    }


bad = 0
for k, v in checks(SOURCE).items():
    bad += not v; print("  %s %s" % ("✓" if v else "✗", k))
for what, old, new, k in [
    ("時間算錯", "% (at(now + wall), at(now + wall - WRAP_UP_SECONDS))", "% (at(now), at(now + wall - WRAP_UP_SECONDS))", "說出幾點切斷"),
    ("沒有留收尾時間", "WRAP_UP_SECONDS = 600", "WRAP_UP_SECONDS = 0", "最後 10 分鐘不開新考試"),
    ("沒有要求照實寫", "`testsPass` 寫 false,", "", "沒考完要照實寫"),
    ("寫好但沒送出去", "        prompt += _deadline_note(wall)\n", "        _deadline_note(wall)\n", "真的送給 AI"),
    ("每一關都送", '    if payload.get("tell_deadline"):\n', "    if True:\n", "別的關不受影響"),
    ("時間寫死", "    now = time.time() if now is None else now\n", "    now = %r if now is None else now\n" % NOON, "重做時重新算"),
    ("短時限也叫它停", "    if wall <= WRAP_UP_SECONDS * 2:", "    if False:", "時間很短時不叫它馬上停"),
    ("寫程式關忘了打開", '        cp["tell_deadline"] = True\n', "", "寫程式關有打開"),
]:
    if SOURCE.count(old) != 1:
        bad += 1; print("  ✗ 壞例子沒有改到:%s" % what); continue
    caught = not checks(SOURCE.replace(old, new))[k]
    bad += not caught; print("  %s 壞例子:%s" % ("✓" if caught else "✗ 沒抓到", what))
print("全部通過" if not bad else "沒有過"); sys.exit(bool(bad))
