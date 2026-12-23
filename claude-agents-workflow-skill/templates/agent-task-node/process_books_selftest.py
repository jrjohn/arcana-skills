#!/usr/bin/env python3
"""流程備註與案卷(agent 這一側)的自驗 —— 跑法:python3 process_books_selftest.py

全部從真的入口進去(真的 HTTP 伺服器或真的 run_claude*),只換掉最裡面叫模型的那一步。"""
import importlib.util
import json
import os
import sys
import threading
import urllib.request

D = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("atn_server", os.path.join(D, "server.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
fails = []


def check(label, ok, got=""):
    print("  %s %s" % ("✓" if ok else "✗", label))
    if not ok:
        fails.append("%s: %s" % (label, str(got)[:400]))


seen, answer = [], {}


def model(prompt, schema, payload, wall, cwd=None):
    seen.append((prompt, json.loads(schema)))
    return json.loads(json.dumps(answer))


m._invoke_claude_core = model
m._guarded_runner = lambda img: ()
m._restore_runner = lambda img, *g: None
m._with_memory = lambda prompt, payload: prompt
m.project_memory_ingest = lambda *a, **k: None
m._account = lambda *a, **k: None

NOTES = {"entries": [{"entryId": "e1", "version": 2, "status": "decision", "content": "標誌要看得到", "author": "john", "authorKind": "human"}]}
CASE = {"stages": [{"node": "SA", "attempt": 1, "handoff": "三條需求"}]}
EDIT = {"op": "add", "content": "設計決定用彈窗", "status": "decision"}

srv = m.ThreadingHTTPServer(("127.0.0.1", 0), m.Handler) if hasattr(m, "Handler") else None
check("找得到真的 HTTP 處理器", srv is not None, [n for n in dir(m) if "andler" in n])
if srv is None:
    sys.exit(1)
threading.Thread(target=srv.serve_forever, daemon=True).start()


def post(task, payload):
    r = urllib.request.Request("http://127.0.0.1:%d/task/%s" % (srv.server_port, task),
                               data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=30) as f:
        return json.loads(f.read())


# ① 通用節點(每一種流程):內容在 Input data 裡一次,規則與可以交回的欄位都有
answer = {"brief": "ok", "_logbook": [EDIT]}
out = post("execute", {"_node": "Execute", "_piid": "p1", "prompt": "寫摘要", "data": {"process_notes": NOTES}})
prompt, schema = seen[-1]
check("通用節點看得到備註,而且只有一份", prompt.count("標誌要看得到") == 1 and "流程備註怎麼用" in prompt, prompt)
check("合約多了 _logbook,但不是必填", "_logbook" in schema["properties"] and "_logbook" not in schema.get("required", []))
check("AI 的修改交得回 worker", out.get("_logbook") == [EDIT] and out.get("brief") == "ok", out)

# ② 沒有簿子的部署:一個字都不變
answer = {"brief": "ok"}
out = post("execute", {"_node": "Execute", "_piid": "p1", "prompt": "寫摘要", "data": {"a": 1}})
check("沒有 process_notes 就完全照舊", "流程備註" not in seen[-1][0] and "_logbook" not in seen[-1][1]["properties"] and "_logbook" not in out)

# ③ 空的簿子也寫得了第一段;讀不到的簿子不請 AI 寫
post("execute", {"_node": "Execute", "prompt": "x", "data": {"process_notes": {"entries": []}}})
check("空的簿子寫得了第一段", "_logbook" in seen[-1][1]["properties"])
post("execute", {"_node": "Execute", "prompt": "x", "data": {"process_notes": {"unavailable": "HTTP 503"}}})
check("讀不到簿子時不請 AI 寫", "_logbook" not in seen[-1][1]["properties"])

# ④ PM:提示是固定的,兩本要自己放進去;PM 的合約不受影響
answer = {"verdict": "GO", "dimensions": [], "_logbook": [EDIT]}
out = post("pm-review", {"_node": "PmReview", "_piid": "p1", "prUrl": "x", "process_notes": NOTES, "case_file": CASE})
prompt, schema = seen[-1]
check("PM 看得到備註與案卷", "標誌要看得到" in prompt and "三條需求" in prompt)
check("PM 的判定照舊,修改也交得回去", out["verdict"] == "GO" and out["_logbook"] == [EDIT] and "owner" in schema["properties"], out)

# ⑤ 自己組回覆的動詞(implement 只取 summary):修改不會在半路不見
def implement(payload):                       # 叫兩次模型,然後自己組一份沒有用量的回覆
    for _ in range(2):
        m._invoke_claude("p", "{}", dict(payload, add_dirs=[]), 1)
    return {"prUrl": "u"}


m.implement_flow = implement
m.preflight = lambda payload: {"ok": True, "checks": [], "reason": ""}
answer = {"summary": "s", "_logbook": [EDIT, EDIT, "壞的"], "_usage": {"cost_usd": 1.5, "session_id": "s1", "output": 10}}
out = post("implement", {"_node": "implement", "design": {"process_notes": NOTES}})
check("implement 的修改交得回去,重複與壞的去掉", out["prUrl"] == "u" and out["_logbook"] == [EDIT], out)
check("最貴的那一關,花費與對話編號不會弄丟", (out["_usage"]["cost_usd"], out["_usage"]["session_id"], out["_usage"]["calls"]) == (3.0, "s1", 2), out)
check("有備註的流程,寫給人看的字用中文", "一律用繁體中文" in m._with_books("p", "{\"properties\":{}}", {"process_notes": NOTES})[0])

# ⑥ 上一個請求的修改不會跑到下一個
answer = {"brief": "ok"}
check("每個請求各自一個籃子", "_logbook" not in post("execute", {"_node": "Execute", "prompt": "x", "data": {"process_notes": NOTES}}))

# ⑦ 內容很大時,備註不能是第一個被砍的
big = {"process_notes": {"entries": [{"entryId": "e", "content": "重" * 3000}]}, "junk": ["x" * 5000] * 60}
check("放不下時先砍別的,不砍備註", "重" * 3000 in m._bounded_json(big))

# ⑧ 狀態的名字要和 AI-BPM 收的一模一樣(domain.rs / process-logbook.model.ts),不然「不做」寫不進去
check("狀態名稱與 AI-BPM 相同", m._LOGBOOK_SCHEMA["items"]["properties"]["status"]["enum"] == ["open", "done", "decision", "dropped"])
check("回顧會的提示帶得到備註變更", "把甲改成乙" in m.prompt_retro_meeting({"_piid": "none", "logbook": {"noteChanges": [{"after": {"content": "把甲改成乙"}}]}}))

srv.shutdown()
for f in fails:
    print("  ✗", f)
print("process_books selftest: %s" % ("FAIL %d" % len(fails) if fails else "ok"))
sys.exit(1 if fails else 0)
