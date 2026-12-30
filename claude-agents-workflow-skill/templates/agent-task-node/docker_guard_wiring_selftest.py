#!/usr/bin/env python3
"""守門員有沒有真的接上(不用 docker)—— 跑法:python3 docker_guard_wiring_selftest.py

守門員寫得再好,AI 的 PATH 沒有先找到它、或沒有拿到流程編號,就等於沒有。
"""
import importlib.util, os, re, sys, tempfile

D = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, D); os.environ.setdefault("STUB", "")
source = open(os.path.join(D, "server.py")).read()


def load(text):
    d = tempfile.mkdtemp(); p = os.path.join(d, "server.py"); open(p, "w").write(text)
    spec = importlib.util.spec_from_file_location("atn_" + os.path.basename(d).replace("-", "_"), p)
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    m._ai_gh_token = lambda *_: None
    return m


def checks(text):
    m = load(text); m.WALL_AI_BIN = tempfile.mkdtemp()
    env = m._wall_env({"ARCANA_PIID": "66757bc7-x"})
    call = re.search(r"run_env = _wall_env\((.*)\)", text)
    return {
        "AI 先找到守門員": env["PATH"].split(os.pathsep)[0] == m.WALL_AI_BIN and "/usr" in env["PATH"],
        "開 AI 時有給流程編號": bool(call) and '"ARCANA_PIID": payload.get("_piid")' in call[1] and env.get("ARCANA_PIID") == "66757bc7-x",
        "專案名帶流程編號": m._impl_project({"_piid": "66757BC7-cfe4"}) == "impl-66757bc7" and m._impl_project({}) == "impl-local",
        "server 自己不經過守門員": m.WALL_AI_BIN not in os.environ.get("PATH", ""),
    }


bad = 0
docker = open(os.path.join(D, "Dockerfile")).read()
good = {**checks(source), "映像裡有守門員,路徑一致": "COPY bin/docker-guard /opt/ai-bin/docker\n" in docker and 'WALL_AI_BIN = "/opt/ai-bin"' in source}
for k, v in good.items():
    bad += not v; print("  %s %s" % ("✓" if v else "✗", k))
for what, old, new, k in [
    ("PATH 沒改", "if os.path.isdir(WALL_AI_BIN):", "if False:", "AI 先找到守門員"),
    ("沒給流程編號", ', "ARCANA_PIID": payload.get("_piid")}', "}", "開 AI 時有給流程編號"),
    ("專案名寫死", 'return "impl-" + (re.sub(', 'return "impl" or (re.sub(', "專案名帶流程編號"),
]:
    if source.count(old) != 1: bad += 1; print("  ✗ 壞例子沒有改到:%s" % what); continue
    caught = not checks(source.replace(old, new))[k]
    bad += not caught; print("  %s 壞例子:%s" % ("✓" if caught else "✗ 沒抓到", what))
print("全部通過" if not bad else "沒有過"); sys.exit(bool(bad))
