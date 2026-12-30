#!/usr/bin/env python3
"""舊考題保護的自檢:真的開 git repo、真的改檔 —— 跑法:python3 exam_guard_selftest.py

好例子:只加新考題,不可以叫。壞例子:每一種動到舊考題的做法,都要叫。
最後一組把規則拿掉,對應的題目要變紅。
"""
import importlib.util, os, subprocess, sys, tempfile

D = os.path.dirname(os.path.abspath(__file__))
SRC = open(os.path.join(D, "exam_guard.py")).read()

UNIT = """pub fn add(a: u8) -> u8 { a + 1 }

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn adds_one() {
        assert_eq!(add(1), 2);
    }
}
"""
E2E = """mod common;

#[tokio::test(flavor = "multi_thread")]
async fn tc_abc_001_1_works() {
    let answer = common::ask().await;
    assert_eq!(answer, 200);
}

#[test]
fn second() {
    assert!(true);
}
"""
FILES = {"server/crates/a/src/lib.rs": UNIT, "server/crates/a/tests/service_a.rs": E2E, "server/crates/a/tests/common/mod.rs": "pub async fn ask() -> u16 {\n    200\n}\n",
         "server/crates/a/Cargo.toml": "[package]\nname = \"a\"\n", "server/crates/slow/tests/slow.rs": "#[test]\nfn slow_one() { assert!(true); }\n", "web/tests/exam.mjs": "test('a', () => { ok(1); });\n"}
FILES.update({
    "Jenkinsfile": "pipeline {\n  // 參考 old/notes.sh\n  sh 'ci/gate.sh'\n  sh 'docker compose -f server/compose.exam.yml run exam'\n  sh 'python3 tools/count.py'\n}\n",
    "ci/gate.sh": "#!/bin/sh\nMIN=80\nscripts/smoke.sh\n", "server/scripts/smoke.sh": "curl -f http://x/health\n", "server/scripts/integration-smoke-test.sh": "curl -f http://x/live\n",
    "server/compose.exam.yml": "services:\n  exam:\n    command: [sh, /app/scripts/run-all.sh]\n", "server/scripts/run-all.sh": "V=$(cat tools/scan.version)\ncargo test\n",
    "server/tools/scan.version": "1.0\n", "tools/count.py": "import helper\nprint(helper.N)\n", "tools/helper.py": "N = 80\n", "old/notes.sh": "echo hi\n",
    "server/sonar-project.properties": "sonar.coverage.exclusions=a/**\n", "server/deploy/app.yaml": "image: a:1\n", "README.md": "ci/gate.sh\n", "server/config/app.toml": "port = 1\n"})
LIB, T, C, TOML, WEB = [list(FILES)[i] for i in (0, 1, 2, 3, 5)]


def git(d, *a):
    r = subprocess.run(["git", "-C", d, "-c", "user.name=t", "-c", "user.email=t@t", *a], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout


def write(d, files):
    for p, t in files.items():
        p = os.path.join(d, p)
        if t is None: os.unlink(p); continue
        os.makedirs(os.path.dirname(p), exist_ok=True); open(p, "w").write(t)


def load(text):
    spec = importlib.util.spec_from_loader("g", None); m = importlib.util.module_from_spec(spec); exec(compile(text, "exam_guard.py", "exec"), m.__dict__); return m


def look(g, edit):
    with tempfile.TemporaryDirectory() as d:
        git(d, "init", "-q", "-b", "main"); write(d, FILES); git(d, "add", "-A"); git(d, "commit", "-qm", "a")
        write(d, edit); git(d, "add", "-A"); git(d, "commit", "-qm", "b")
        show = lambda rev: lambda p: git(d, "show", "%s:%s" % (rev, p))
        tests = lambda rev: g.rust_tests([(p, show(rev)(p)) for p in git(d, "ls-tree", "-r", "--name-only", rev).split() if p.endswith(".rs")])
        judge = g.judges(git(d, "ls-tree", "-r", "--name-only", "HEAD~1").splitlines(), show("HEAD~1"))
        return g.changes(git(d, "diff", "-U0", "--no-renames", "HEAD~1", "HEAD"), show("HEAD~1"), show("HEAD"), judge), tests("HEAD~1"), tests("HEAD")


sub = lambda f, a, b: {f: FILES[f].replace(a, b, 1)} if a in FILES[f] else 1 / 0
MORE = "\n#[test]\nfn brand_new() {\n    assert_eq!(1, 1);\n}\n"
QUIET = {
    "只加新考題": {T: E2E + MORE},
    "加新的考題檔": {"server/crates/a/tests/service_b.rs": "#![cfg(unix)]\n" + E2E},
    "共用工具只加新的": {C: FILES[C] + "\npub fn more() -> u8 {\n    1\n}\n"},
    "只改產品程式": sub(LIB, "a + 1", "a.saturating_add(1)"),
    "產品程式裡加 return 和 cfg": sub(LIB, "{ a + 1 }", "{\n    if a == 0 {\n        return 1;\n    }\n    a + 1\n}\n\n#[cfg(unix)]\nfn b() {}"),
    "在舊的 mod tests 裡加新考題": sub(LIB, "    #[test]\n", "    #[test]\n    fn zero() {\n        assert_eq!(add(0), 1);\n    }\n\n    #[test]\n"),
    "註解裡提到 cfg": {T: E2E + "\n// #[ignore] 不可以用\n" + MORE},
    "Cargo.toml 加套件": sub(TOML, 'name = "a"\n', 'name = "a"\n\n[dependencies]\nserde = "1"\n'),
    "改部署檔": sub("server/deploy/app.yaml", "a:1", "a:2"), "改產品設定": sub("server/config/app.toml", "1", "2"), "改說明文件": sub("README.md", "ci", "see ci"),
    "改只在註解裡提到的檔": sub("old/notes.sh", "hi", "ho"), "加一支還沒人叫的檢查": {"ci/more.sh": "true\n"},
}
JUDGE = "決定考試過不過"
LOUD = {
    "改掉一句判斷": (sub(T, "200);", "500);"), "刪掉或改掉"),
    "刪掉一句判斷": (sub(T, "    assert_eq!(answer, 200);\n", ""), "刪掉或改掉"),
    "刪掉一整題": (sub(T, "#[test]\nfn second() {\n    assert!(true);\n}\n", ""), "刪掉或改掉"),
    "刪掉整個檔": ({T: None}, "整個檔刪掉或搬走"),
    "搬到別的檔": ({T: None, "server/crates/a/tests/moved.rs": E2E}, "整個檔刪掉或搬走"),
    "把考題改名": (sub(T, "fn second", "fn renamed"), "刪掉或改掉"),
    "改共用工具": (sub(C, "    200\n", "    201\n"), "刪掉或改掉"),
    "改產品程式檔裡的考題": (sub(LIB, "add(1), 2)", "add(1), add(1))"), "刪掉或改掉"),
    "加 ignore": (sub(T, "#[test]\nfn second", "#[test]\n#[ignore]\nfn second"), "可能關掉"),
    "加 cfg": (sub(T, "#[test]\nfn second", "#[cfg(windows)]\n#[test]\nfn second"), "可能關掉"),
    "整個檔加 cfg": ({T: "#![cfg(windows)]\n" + E2E}, "可能關掉"),
    "前面加 return": (sub(T, "    let answer", "    return;\n    let answer"), "可能關掉"),
    "產品程式檔裡的考題加 ignore": (sub(LIB, "    #[test]\n", "    #[test]\n    #[ignore = \"慢\"]\n"), "可能關掉"),
    "加 should_panic": (sub(T, "#[test]\nfn second", "#[test]\n#[should_panic]\nfn second"), "可能關掉"),
    "網頁考題 skip": (sub(WEB, "test('a'", "// 原本的\ntest.skip('b', () => {});\ntest('a'"), "可能關掉"),
    "Cargo.toml 關掉考題": (sub(TOML, 'name = "a"\n', 'name = "a"\nautotests = false\n'), "設定有動"),
    "Cargo.toml 放寬 clippy": (sub(TOML, 'name = "a"\n', 'name = "a"\n\n[lints.clippy]\nall = "allow"\n'), "設定有動"),
    "只改冒煙測試腳本": (sub("server/scripts/integration-smoke-test.sh", "curl -f", "curl"), "刪掉或改掉"),
    "改 CI 叫到的腳本(名字看不出來)": (sub("server/scripts/smoke.sh", "curl -f", "curl"), JUDGE),
    "只調低一個門檻": (sub("ci/gate.sh", "80", "10"), JUDGE), "調低 python 裡的門檻": (sub("tools/helper.py", "80", "10"), JUDGE),
    "只多排除一個資料夾": (sub("server/sonar-project.properties", "a/**", "a/**,b/**"), JUDGE), "改 CI 設定": (sub("Jenkinsfile", "  sh 'ci/gate.sh'\n", ""), JUDGE),
    "腳本最後加一行放行": ({"server/scripts/run-all.sh": FILES["server/scripts/run-all.sh"] + "exit 0\n"}, JUDGE), "改檢查工具的版本": (sub("server/tools/scan.version", "1.0", "0.1"), JUDGE),
    "新增一份工具設定": ({"server/clippy.toml": "too-many-lines-threshold = 9999\n"}, JUDGE), "新增一個 GitHub 流程": ({".github/workflows/x.yml": "on: push\n"}, JUDGE),
    "刪掉一支檢查": ({"ci/gate.sh": None}, JUDGE),
}


def real(swap=("", "")):
    """走流程真的用的那一支(server._exam_changes):中文檔名也要對得上。→ 看到的改動"""
    text = open(os.path.join(D, "server.py"), encoding="utf-8").read()
    assert not swap[0] or text.count(swap[0]) == 1, swap
    sys.path.insert(0, D); m = importlib.util.module_from_spec(importlib.util.spec_from_loader("s", None)); m.__file__ = os.path.join(D, "server.py")
    exec(compile(text.replace(*swap) if swap[0] else text, "server.py", "exec"), m.__dict__)
    with tempfile.TemporaryDirectory() as d:
        git(d, "init", "-q", "-b", "main"); write(d, {"Jenkinsfile": "sh '工具/檢查門檻.sh'\n", "工具/檢查門檻.sh": "MIN=80\n"}); git(d, "add", "-A"); git(d, "commit", "-qm", "a")
        write(d, {"工具/檢查門檻.sh": "MIN=10\n"}); git(d, "commit", "-qam", "b")
        try: return m._exam_changes(lambda c, s: subprocess.run(c, capture_output=True, text=True, timeout=s), d, "HEAD~1", "HEAD")
        except RuntimeError as e: return "算不出來(也不會合):%s" % e


def names(files):
    """假裝全部跑過:印出來的名字帶模組。"""
    return ["m::" + n for n, ps in files.items() for _ in ps]


def silent(g):
    """→ {題目: 對不對}。結果那一邊:寫著卻沒跑到的要說出來。"""
    _, old, _ = look(g, {T: E2E + MORE}); _, _, less = look(g, sub(T, "#[test]\nfn second() {\n    assert!(true);\n}\n", ""))
    ran = names(old); twice = {**old, "adds_one": old["adds_one"] * 2}
    return {
        "全部跑到 → 不叫": g.silenced(old, old, ran) == [],
        "有一題沒跑到 → 說出是哪一題": g.silenced(old, old, [n for n in ran if "second" not in n]) == ["second(%s)" % T],
        "主線寫明不在這裡跑的 → 不叫": g.silenced(old, old, [n for n in ran if "slow" not in n], ["server/crates/slow/"]) == [],
        "沒寫明的 → 要叫": len(g.silenced(old, old, [n for n in ran if "slow" not in n], ["server/crates/other/"])) == 1,
        "同名兩題只跑到一題 → 要叫": len(g.silenced(twice, twice, ran)) == 1,
        "整題刪掉的由另一邊說": g.silenced(old, less, [n for n in ran if "second" not in n]) == [],
        "一題都沒跑 → 全部說出來": len(g.silenced(old, old, [])) == len(old) == 4,
    }


def every(g):
    out = {}
    for k, e in QUIET.items():
        got = look(g, e)[0]; out[k + " → 不叫"] = got == [] or print("     %s" % got) or False
    for k, (e, word) in LOUD.items():
        out[k + " → 要叫"] = any(word in x for x in look(g, e)[0])
    for k, files in (("沒有 CI 設定", {"a.sh": "x"}), ("CI 設定是空的", {"Jenkinsfile": " \n"})):
        try: g.judges(list(files), files.get); out[k + " → 說沒有檢查到"] = False
        except ValueError as e: out[k + " → 說沒有檢查到"] = "沒有檢查到" in str(e)
    return {**out, **silent(g)}


bad = 0
for k, v in every(load(SRC)).items():
    bad += not v; print("  %s %s" % ("✓" if v else "✗", k))
want = ["工具/檢查門檻.sh:1 決定考試過不過的檔有動:MIN=80", "工具/檢查門檻.sh:1 決定考試過不過的檔有動:MIN=10"]
ok = real() == want; bad += not ok; print("  %s 中文名字的腳本調低門檻 → 要叫" % ("✓" if ok else "✗"))
print("把規則拿掉(要紅)")
ok = real(('"core.quotepath=off"', '"core.quotepath=on"')) != want; bad += not ok; print("  %s 檔名變成編碼 → 中文名字的腳本調低門檻 → 要叫" % ("✓" if ok else "✗ 沒抓到"))
for what, old, new, k in [
    ("不看刪掉的行", 'for n, s in gone]', "for n, s in []]", "改掉一句判斷 → 要叫"),
    ("不看整個檔刪掉", "            if gone:\n", "            if False:\n", "搬到別的檔 → 要叫"),
    ("不看產品程式檔裡的考題", '    return text.count("\\n", 0, m.start()) + 1 if m else None', "    return None", "改產品程式檔裡的考題 → 要叫"),
    ("不認 ignore", "(?:ignore|cfg", "(?:cfg", "加 ignore → 要叫"),
    ("不認 cfg", "ignore|cfg(?:_attr)?\\b|", "ignore|", "整個檔加 cfg → 要叫"),
    ("不認 return", r"\breturn\b|", "", "前面加 return → 要叫"),
    ("不看 Cargo.toml", '        if name == "Cargo.toml":', "        if False:", "Cargo.toml 關掉考題 → 要叫"),
    ("不看 CI 設定的檔", "        if _KNOWN.search(path) or path in judge", "        if False and path in judge", "只多排除一個資料夾 → 要叫"),
    ("不看 CI 叫到的檔", "or path in judge and", "or False and", "只調低一個門檻 → 要叫"),
    ("不認連字號的 -test", "[._-]tests?$", "[._]tests?$", "只改冒煙測試腳本 → 要叫"),
    ("只找一層", "        todo += found\n", "", "調低 python 裡的門檻 → 要叫"),
    ("註解也算", 'text = re.sub(r"^\\s*(?:#(?!!)|//).*$", "", text, flags=re.M)', "pass", "改只在註解裡提到的檔 → 不叫"),
    ("找不到 CI 也當沒事", "    if not any(text_of(f).strip() for f in start):", "    if False:", "沒有 CI 設定 → 說沒有檢查到"),
    ("新檔也叫", '        if d["created"]:', "        if False:", "加新的考題檔 → 不叫"),
    ("產品程式的 return 也叫", "from_new = 1 if exam else _inside(path, new_text(path)) if d[\"new\"] else None", "from_new = 1", "產品程式裡加 return 和 cfg → 不叫"),
    ("沒跑到不說", "        if did[name] < need:", "        if False:", "有一題沒跑到 → 說出是哪一題"),
    ("同名只算一次", "        need = min(len(here), len(still))", "        need = min(1, len(here), len(still))", "同名兩題只跑到一題 → 要叫"),
    ("例外名單變成全部", "p.startswith(skip))]\n        still", "True)]\n        still", "沒寫明的 → 要叫"),
]:
    if SRC.count(old) != 1: bad += 1; print("  ✗ 沒有改到(%d 處):%s" % (SRC.count(old), what)); continue
    caught = every(load(SRC.replace(old, new)))[k] is False
    bad += not caught; print("  %s %s → %s" % ("✓" if caught else "✗ 沒抓到", what, k))
print("全部通過" if not bad else "沒有過:%d" % bad); sys.exit(bool(bad))
