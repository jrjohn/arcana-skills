#!/usr/bin/env python3
"""產品記憶的預先注入真的會注入東西 —— 跑法:python3 project_memory_recall_selftest.py

2026-12-21 查到:`project_memory_recall` 呼叫 `crs-sqlite vsearch --json`,但 crs-sqlite 沒有
`--json`(rc=2「unexpected argument」)。例外被吞掉、回空字串、沒有 log —— 這段預取從上線起
一次都沒有注入過東西。

  A 組:解析 —— crs-sqlite vsearch 的真實輸出行(12-21 從 agent 容器抓的)拆得出欄位
  B 組:篩選 —— 只留 AI 自己寫的判定 / 結論;工具輸出、附件、工具呼叫、短旁白、太遠的都丟掉
  C 組:整段 —— 假的 subprocess:命令列不帶 --json;有結果就注入;失敗要留 log、不能拋例外
  D 組:真的 crs-sqlite + 真的產品記憶(只在 agent 容器內、設 LIVE=1 時跑;沒跑就明說沒跑)
  E 組:走真正的呼叫路徑 —— `_with_memory(提示詞, 派工 payload)`,payload 形狀照 worker 實際送的

2026-12-21 第二次:恢復後第一輪 SA 記憶是「0 injected of 0 hits」。D 組會過,是因為它餵的是手寫的
好查詢,沒走 `_mem_query`;真實的查詢是提示詞前 400 字 = 每關共用的【節點契約】,查回來全是別輪同一段
提示詞,而且那種列沒有時間欄,被解析當成格式不符。E 組就是補這個洞:查詢要從真實 payload 組出來。

對照組:把這支對 main 版的 server.py 跑(SERVER=<路徑>),C 組的「不帶 --json」與
「有結果就注入」要紅。
"""
import importlib.util, io, os, sys, tempfile, contextlib, types

D = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, D)
os.environ.setdefault("STUB", "")
spec = importlib.util.spec_from_file_location("atn_server", os.environ.get("SERVER") or os.path.join(D, "server.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

ok = fail = 0
def check(label, cond):
    global ok, fail
    if cond: ok += 1; print("  ✓ %s" % label)
    else:    fail += 1; print("  ✗ %s" % label)

# 12-21 實際輸出(內容截短,格式原樣)
VERDICT = ("2026-10-25T03:43  [work-1ae02d93-f7b0-43c6-b78a-efbc7ffdc72]  assistant  (d=0.339)  "
           "My verdict on PR #765 is **HOLD**: a manager has to decide this one, and sending it back to "
           "Implement wouldn't help.  The last background search found nothing new.")
VERDICT_ZH = ("2026-11-21T12:56  [work-a53c14b4-1bd7-48f1-81c8-95dc941149a]  assistant  (d=0.328)  "
              "**選 (A):NO-OP + HOLD。** 本輪不改任何程式碼,不開 PR(arcana-ai-bpm 和 arcana-skills 都不開),"
              "回報「推送時檢查未交付」,#762 保持開著。  **為什麼不選 (B)** 1. 現在做會是一段永遠不會被執行的程式碼。")
ATTACH = ("2026-11-21T12:56  [work-a53c14b4-1bd7-48f1-81c8-95dc941149a]  attachment  (d=0.329)  "
          '{"attachment":{"data":{"answer":"選 (A):NO-OP + HOLD。本輪不改任何程式碼,不開 PR"}}}')
TOOL_RESULT = ("2026-10-20T21:55  [work-6b40d02d-5284-41f3-86f1-21a8f273c9e]  user  (d=0.337)  "
               "[TOOL_RESULT]      <!-- PM decision gate: GO -> ship; NOGO (under retry cap) -> bounded rework loop;")
TOOL_USE = ("2026-11-21T12:56  [work-a53c14b4-1bd7-48f1-81c8-95dc941149a]  assistant/StructuredOutput  (d=0.341)  "
            '[TOOL_USE StructuredOutput] input={"answer":"選 (A):NO-OP + HOLD。本輪不改任何程式碼"}')
NARRATION = ("2026-11-25T06:19  [work-cd6c73dc-3fd7-4aec-b469-0db6fce25d8]  assistant  (d=0.345)  "
             "Let me check the history first before I write the SRS, so I do not repeat a rejected approach here.")
NARRATION_ZH = ("2026-11-25T06:19  [work-cd6c73dc-3fd7-4aec-b469-0db6fce25d8]  assistant  (d=0.345)  "
                "我正在查這個產品的歷史紀錄,看看上一輪 PM 為什麼判 HOLD,查完再開始寫規格,免得重做已經被否決的做法。"
                "這一段只是旁白,不是結論,不應該被注入到下一個節點的提示詞裡面去。")
SHORT = ("2026-11-25T06:19  [work-cd6c73dc-3fd7-4aec-b469-0db6fce25d8]  assistant  (d=0.301)  "
         "Writing the SRS now.")
FAR = ("2026-08-11T06:11  [work-bc43f91e-dd14-4211-9eab-2759aa9454b]  assistant  (d=0.812)  "
       "**HOLD** — the code is done; the evidence is not, and the missing evidence is not Implement's to produce. "
       "This row is semantically far from the query.")
# 中繼資料列:沒有時間,行首兩個空白(12-21 恢復後第一輪,16 筆全是這種)
LASTPROMPT = ("  [work-02c3df6d-c555-4502-be71-2311cdf52a8]  last-prompt  (d=0.136)  "
              '{"lastPrompt":"【節點契約(三條,強制)】①進場自檢:先逐項確認本節點需要的輸入都在且完整"}')
SAMPLE = "\n".join([VERDICT_ZH, ATTACH, TOOL_RESULT, VERDICT, TOOL_USE, NARRATION, NARRATION_ZH, SHORT, FAR,
                    "garbage line that is not a hit", ""]) + "\n"

has_parse = hasattr(m, "_parse_vsearch") and hasattr(m, "_recall_keep")

print("A 組 —— 解析")
if has_parse:
    rows = m._parse_vsearch(SAMPLE)
    check("9 筆命中都拆得出來,格式不符的行略過", len(rows) == 9)
    r0 = rows[0]
    check("時間 / 角色 / 距離 / 內容各就各位",
          r0["ts"] == "2026-11-21T12:56" and r0["role"] == "assistant" and r0["tool"] == ""
          and abs(r0["distance"] - 0.328) < 1e-9 and r0["content"].startswith("**選 (A)"))
    tu = [r for r in rows if r["tool"]]
    check("role/tool 拆成兩欄(assistant/StructuredOutput)",
          len(tu) == 1 and tu[0]["role"] == "assistant" and tu[0]["tool"] == "StructuredOutput")
    check("空輸出 / None → 空清單,不拋例外", m._parse_vsearch("") == [] and m._parse_vsearch(None) == [])
    lp = m._parse_vsearch(LASTPROMPT)
    check("沒有時間的列(last-prompt)也拆得出來,不會讓 log 寫成 0 hits",
          len(lp) == 1 and lp[0]["ts"] == "" and lp[0]["role"] == "last-prompt"
          and lp[0]["project"].startswith("work-02c3df6d"))
else:
    check("server.py 有 _parse_vsearch / _recall_keep", False)

print("B 組 —— 篩選")
if has_parse:
    kept = [r["content"][:20] for r in m._parse_vsearch(SAMPLE) if m._recall_keep(r)]
    check("留下兩筆判定(中文那筆、英文那筆),而且只有這兩筆", len(kept) == 2
          and kept[0].startswith("**選 (A)") and kept[1].startswith("My verdict"))
    by = {r["content"][:12]: m._recall_keep(r) for r in m._parse_vsearch(SAMPLE)}
    check("附件(同一個答案的另一份)丟掉", not m._recall_keep(m._parse_vsearch(ATTACH)[0]))
    check("[TOOL_RESULT] 丟掉", not m._recall_keep(m._parse_vsearch(TOOL_RESULT)[0]))
    check("工具呼叫(assistant/StructuredOutput)丟掉", not m._recall_keep(m._parse_vsearch(TOOL_USE)[0]))
    check("英文旁白 Let me … 丟掉", not m._recall_keep(m._parse_vsearch(NARRATION)[0]))
    check("中文旁白 我正在 … 丟掉(就算很長)", not m._recall_keep(m._parse_vsearch(NARRATION_ZH)[0]))
    check("太短的一句丟掉", not m._recall_keep(m._parse_vsearch(SHORT)[0]))
    def one(text, d="0.330"):
        return m._parse_vsearch("2026-12-12T11:42  [work-x]  assistant  (d=%s)  %s" % (d, text))[0]
    check("短的進度旁白(Reading … before writing …)丟掉(12-21 真的撈到過)", not m._recall_keep(one(
        "Reading the existing designer code (lint, gateway editor, services) before writing the approval-gate feature.")))
    check("短的進度旁白(I've checked … Writing the SRS now.)丟掉", not m._recall_keep(one(
        "I've checked main against the history and PM has answered: this round continues PR #958, with no HOLD. Writing the SRS now.")))
    check("Nothing 開頭的結論要留(不是動名詞旁白)", m._recall_keep(one(
        "Nothing was tested: the runner image was missing, so this is BLOCKED, not a judgment on the work itself.")))
    check("長的動名詞開頭(結論被截在 200 字)要留", m._recall_keep(one(
        "Missing evidence is the whole story here: the code meets every AC, the PR CI is green, but the scenario "
        "walk never ran because the runner image was stale, so HOLD for a person to rebuild the runner.")))
    check("距離太遠(d=0.812)丟掉", not m._recall_keep(m._parse_vsearch(FAR)[0]))
    lp = m._parse_vsearch(LASTPROMPT)
    check("last-prompt(別輪的提示詞)丟掉", bool(lp) and not m._recall_keep(lp[0]))

print("C 組 —— 整段(假的 subprocess)")
tmp = tempfile.mkdtemp()
prod = "arcana-ai-bpm"
os.makedirs(os.path.join(tmp, prod), exist_ok=True)
open(os.path.join(tmp, prod, "session.db"), "w").close()
crs = os.path.join(tmp, "crs-sqlite"); open(crs, "w").close()
m.PROJECT_MEM = True
m.PROJECT_MEM_ROOT = tmp
m.PROJECT_MEM_DB_ROOT = ""
m.PROJECT_MEM_CRS = crs

calls = []
def fake_run(rc, out="", err=""):
    def run(argv, **kw):
        calls.append(list(argv))
        if "--json" in argv:   # 真的 crs-sqlite 就是這樣回的
            return types.SimpleNamespace(returncode=2, stdout="",
                                         stderr="error: unexpected argument '--json' found")
        return types.SimpleNamespace(returncode=rc, stdout=out, stderr=err)
    return run

m.subprocess = types.SimpleNamespace(run=fake_run(0, SAMPLE), PIPE=None)
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    block = m.project_memory_recall(prod, "上一輪 PM 為什麼 HOLD")
check("命令列不帶 --json(crs-sqlite 沒有這個參數)", calls and "--json" not in calls[-1])
check("有結果就注入:兩筆判定都在區塊裡", "**選 (A)" in block and "My verdict on PR #765" in block)
check("工具輸出 / 旁白沒有混進去", "[TOOL_RESULT]" not in block and "Let me check" not in block
      and "我正在查" not in block)
check("log 寫出注入幾筆", "project-memory recall: 2 injected" in buf.getvalue())

calls.clear()
m.subprocess = types.SimpleNamespace(run=fake_run(2, "", "error: something broke"), PIPE=None)
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    block = m.project_memory_recall(prod, "q")
check("crs 失敗 → 回空字串,不拋例外", block == "")
check("crs 失敗 → 留一行 log(以前是沉默的)", "recall failed rc=2" in buf.getvalue())

def boom(*a, **k): raise OSError("no such file")
m.subprocess = types.SimpleNamespace(run=boom, PIPE=None)
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    block = m.project_memory_recall(prod, "q")
check("執行不了(OSError)→ 回空字串 + log", block == "" and "recall failed" in buf.getvalue())

m.subprocess = types.SimpleNamespace(run=fake_run(0, NARRATION + "\n" + TOOL_RESULT + "\n"), PIPE=None)
with contextlib.redirect_stdout(io.StringIO()):
    block = m.project_memory_recall(prod, "q")
check("全是雜訊 → 不注入(空字串),不放一個空標題", block == "")

# worker 實際送的形狀(workflow-task-worker main.rs:`"prompt": ai_prompt`、`"data": 流程變數`;
# agent 再補 `_piid`)。提示詞開頭那段照 sdlc-code-flow.bpmn2 SA 節點原文。
CONTRACT = ("【節點契約(三條,強制)】①進場自檢:先逐項確認本節點需要的輸入都在且完整(被截斷、空值、佔位字串都算不完整)"
            "——缺就停下,輸出 `INPUT_INCOMPLETE` 並點名缺哪一項,禁止在殘缺輸入上猜著做。②出場驗收:交付前逐項自問。"
            "③交接摘要:輸出要附 handoff。")
SA_PROMPT = CONTRACT + "\n\n你是 SA。流程變數裡的 `feature_request` 是一個需求。把它分析成精簡結構化 SRS。\n\n【規格書品質】· 每條需求要有 id。"
FR = ("[成熟度] 測試關不再把「等 PR 的 CI」綁在自己身上(Jenkins 排隊會讓一輪升級給人)。"
      "Jenkins 只有 1 個執行位,PR 建置 46–306 分,排隊最長 9 小時,測試關只等 1 小時。〔稽核識別:maturity-sdlc-wait-pr-ci-step〕")
PIID = "02c3df6d-c555-4502-be71-2311cdf52a80"
SA_PAYLOAD = {"prompt": SA_PROMPT, "_piid": PIID, "_node": "SA",
              "data": {"feature_request": FR, "slug": "maturity-sdlc-wait-pr-ci-step", "projectId": "arcana-ai-bpm"}}

print("E 組 —— 真正的呼叫路徑(_with_memory + 真實形狀的 payload)")
q = m._mem_query(SA_PAYLOAD)
check("查詢裡沒有每關共用的【節點契約】", "節點契約" not in q and "進場自檢" not in q)
check("查詢是這張單的內容", "等 PR 的 CI" in q and "Jenkins" in q)
check("稽核識別標記不進查詢(那是給機器比對的,不是內容)", "稽核識別" not in q)
check("查詢不超過 400 字", len(q) <= 400)
q2 = m._mem_query({"prompt": SA_PROMPT})
check("沒有單子內容才用提示詞,而且先拿掉共用段落", "節點契約" not in q2 and "你是 SA" in q2)
q3 = m._mem_query({"prompt": SA_PROMPT, "data": {"job": "ai-bpm-pipeline/PR-1192", "cause": "ci/rust FAILURE"}})
check("ci 流程的 job / cause 照舊進查詢", "PR-1192" in q3 and "ci/rust" in q3 and "節點契約" not in q3)

OWN = ("2026-12-21T08:27  [work-02c3df6d-c555-4502-be71-2311cdf52a8]  assistant  (d=0.290)  "
       "I changed nothing yet: this round is still in SA, and the requirement is to move the PR CI wait out of "
       "the Test node into its own timer step so a long Jenkins queue no longer escalates the round.")
PREV = ("2026-12-17T20:08  [work-d425c3dc-321e-4206-afd5-fae9334d376]  assistant  (d=0.289)  "
        "I changed no code this round. The only thing blocking the PR is the Jenkins build that never started, "
        "so this is PR_CI_NOT_RUN and a person has to decide whether to wait or re-run Test later.")
seen_q = []
def run_capture(argv, **kw):
    seen_q.append(argv[-1])
    return types.SimpleNamespace(returncode=0, stdout="\n".join([LASTPROMPT, OWN, PREV, ""]), stderr="")
m.subprocess = types.SimpleNamespace(run=run_capture, PIPE=None)
m.PROJECT_MEM_ROOT = tmp; m.PROJECT_MEM_DB_ROOT = ""; m.PROJECT_MEM_CRS = crs
saved_fetch = getattr(m, "fetch_memory", None)
m.fetch_memory = lambda q: ""          # 團隊記憶在容器裡本來就是空的;這裡只看產品記憶
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    out = m._with_memory("ORIGINAL PROMPT", SA_PAYLOAD)
if saved_fetch: m.fetch_memory = saved_fetch
check("送進 crs 的查詢就是 _mem_query 組的(沒有節點契約)", seen_q and "節點契約" not in seen_q[-1]
      and "等 PR 的 CI" in seen_q[-1])
check("上一輪的結論有注入", "The only thing blocking the PR" in out)
check("這一輪自己剛說的話不注入", "I changed nothing yet" not in out)
check("別輪的提示詞不注入", "lastPrompt" not in out)
check("原本的提示詞還在最後", out.rstrip().endswith("ORIGINAL PROMPT"))
log = buf.getvalue()
check("log 寫出命中、注入、跳過幾筆這一輪的", "1 injected of 3 hits" in log and "2 from this round skipped" in log)

print("D 組 —— 真的 crs-sqlite + 真的產品記憶")
if os.environ.get("LIVE") == "1":
    import subprocess as real_sp
    m.subprocess = real_sp
    m.PROJECT_MEM_ROOT = os.environ.get("PROJECT_MEM_ROOT", "/work/_memory")
    m.PROJECT_MEM_DB_ROOT = os.environ.get("PROJECT_MEM_DB_ROOT", "")
    m.PROJECT_MEM_CRS = os.environ.get("PROJECT_MEM_CRS", "/usr/local/bin/crs-sqlite")
    if saved_fetch: m.fetch_memory = lambda q: ""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        block = m.project_memory_recall(prod, "上一輪 PM 為什麼 HOLD 測試沒有跑")
    print("    " + buf.getvalue().strip())
    n = block.count("\n- [")
    check("真的注入 >0 筆(修前永遠是 0)", n > 0)
    check("注入的內容沒有工具輸出", "[TOOL_RESULT]" not in block and "[TOOL_USE" not in block)
    # 這一條才是真的:走 _with_memory、用 SA 實際的 payload 形狀(D 組上面那條餵的是手寫查詢)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        out = m._with_memory("ORIGINAL PROMPT", SA_PAYLOAD)
    print("    " + buf.getvalue().strip().splitlines()[-1] if buf.getvalue().strip() else "    (沒有 log)")
    check("真實路徑(SA 的 payload)也注入 >0 筆", out.count("\n- [") > 0)
else:
    print("  – 沒跑(不算通過):要在 agent 容器內設 LIVE=1 才跑")

print("\n%d 過 / %d 失敗" % (ok, fail))
sys.exit(1 if fail else 0)
