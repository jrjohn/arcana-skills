"""舊考題有沒有被動過。只加新的可以;刪掉、改掉、關掉舊的,要有人看過才可以合併。

三件事:
  changes()  看差異:考題檔裡被刪或改的舊行、可疑的新行(ignore、cfg、提早 return…)、考題設定。→ 要經理看
  judges()   CI 拿來判斷過不過的腳本和設定(門檻、排除清單…)。動到一行 → 要經理看
  silenced() 看結果:主線有、這個版本也還寫著,可是這次沒有跑到的考題。→ 測試關直接算沒過

這只是輔助:合併前還是要有人看差異。
"""
import collections
import fnmatch
import os
import re

_CODE = (".rs", ".go", ".java", ".kt", ".swift", ".cs", ".py", ".ts", ".tsx", ".js", ".mjs", ".cjs", ".sh")
_DIRS = {"tests", "test", "e2e", "__tests__", "__snapshots__", "snapshots", "fixtures"}
_STEM = re.compile(r"(?:^test[_-]|[._-]tests?$|\.spec$|\.selftest$|Tests?$)")
_OFF = re.compile(
    r"#!?\[\s*(?:ignore|cfg(?:_attr)?\b|should_panic)|\breturn\b|\bif\s+(?:false|true)\b|\bprocess::exit|\bos\._exit|\bstd::env::var"
    r"|\b(?:it|test|describe|t)\s*\.\s*(?:skip|todo|only|Skip\w*)\b|\bx(?:it|describe)\s*\(|@(?:Disabled|Ignore|pytest\.mark\.(?:skip|xfail))|\|\|\s*true\b")
_SETTINGS = re.compile(r"^\s*(?:test|autotests|doctest|harness|exclude|default-members|required-features|\[\[test\]\])\b|^\s*\[\[test\]\]"
                       r"|^\s*\[.*\blints\b|=\s*\"(?:allow|warn|deny|forbid)\"|\blevel\s*=")
_CI = re.compile(r"(?:^|/)(?:Jenkinsfile[^/]*|[^/]+\.jenkinsfile|\.gitlab-ci\.yml)$|^\.github/workflows/")
# 工具自己會去找的設定,CI 裡不一定寫出名字。新增一個也算:多一個檔就可能放寬。
_KNOWN = re.compile(_CI.pattern + r"|^\.(?:github|arcana)/|(?:^|/)(?:sonar-project\.properties|arch-qube\.ya?ml|\.safe-qube[^/]*|\.?(?:deny|clippy|nextest|tarpaulin)\.toml"
                    r"|\.cargo/config(?:\.toml)?|rust-toolchain(?:\.toml)?|\.gitleaks[^/]*|\.trivyignore[^/]*|\.?codecov\.ya?ml|\.eslint[^/]*|(?:eslint|jest|vitest|playwright|karma)\.conf[^/]*)$")
_CI_DIR = re.compile(r"(?:^|/)ci/")
_SUBJECT = re.compile(r"(?:^|/)(?:deployment|deploy|k8s|charts)/(?!(?:.*/)?ci/)")         # 被檢查的東西,不是裁判
_SCRIPT = (".sh", ".bash", ".py", ".js", ".mjs", ".cjs", ".yml", ".yaml", ".toml", ".json", ".properties", ".xml", ".txt", ".tsv", ".conf", ".cfg", ".ini", ".groovy", ".gradle", ".kts", ".version", ".sha256")
# 套件清單天天在改,只看和考試有關的行;鎖定檔由漏洞檢查管。
_MANIFEST = {"package.json", "pom.xml", "build.gradle", "build.gradle.kts"}
_LOCKS = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "Cargo.lock"}
_GATE_LINE = re.compile(r"test|lint|coverage|threshold|minimum|jacoco|haltOnFailure|skip|exclu|check|verify", re.I)


def is_exam_file(path):
    parts = path.split("/")
    stem = os.path.splitext(parts[-1])[0]
    return bool(_DIRS & set(parts[:-1])) or (path.endswith(_CODE) and bool(_STEM.search(stem)))


def judges(files, text_of):
    """CI 拿來判斷過不過的檔。從 CI 設定開始,照裡面寫到的檔名一路找下去。

    files:主線的全部檔名。text_of:檔名 → 內容。找不到 CI 設定、或是空的,就丟例外:沒有檢查到,不算過。"""
    files, by_name = set(files), collections.defaultdict(list)
    for f in files:
        by_name[f.rsplit("/", 1)[-1]].append(f)
    start = [f for f in files if _CI.search(f)]
    if not any(text_of(f).strip() for f in start):
        raise ValueError("找不到 CI 設定,不知道哪些檔決定考試過不過 —— 沒有檢查到")

    def is_script(f):
        name = f.rsplit("/", 1)[-1]
        return name not in _LOCKS and not (_SUBJECT.search(f) and not f.endswith(".sh")) and (f.endswith(_SCRIPT) or "Dockerfile" in name or "." not in name)

    def named(token):
        parts = [p for p in token.split("/") if p not in ("", ".", "..")]
        for i in range(len(parts)):                              # 從最長的開始對:/app/scripts/a.sh → scripts/a.sh
            tail, last = "/".join(parts[i:]), parts[-1]
            if "*" in last:
                stem = last.replace("*", "")
                hit = [f for f in files if len(stem) > 3 and fnmatch.fnmatch("/" + f, "*/" + tail)]
            else:
                hit = [f for f in by_name.get(last, ()) if ("/" + f).endswith("/" + tail)]
            if hit:
                return hit
        return []

    out, todo = set(), [f for f in files if _KNOWN.search(f) or _CI_DIR.search(f)]
    while todo:
        f = todo.pop()
        if f in out or not is_script(f) and not _KNOWN.search(f):
            continue
        out.add(f)
        text = text_of(f)
        text = re.sub(r"^\s*(?:#(?!!)|//).*$", "", text, flags=re.M)      # 註解裡提到的不算有在用
        found = [h for t in set(re.findall(r"[\w.@*/-]+", text)) if "." in t or "Dockerfile" in t or "/" in t for h in named(t.strip("."))]
        if f.endswith(".py"):
            here = f.rsplit("/", 1)[0] + "/" if "/" in f else ""
            found += [here + m + ".py" for m in re.findall(r"^\s*(?:import|from)\s+(\w+)", text, re.M) if here + m + ".py" in files]
        todo += found
    return out


def _inside(path, text):
    """寫在產品程式裡的考題從第幾行開始(Rust 的 `#[cfg(test)] mod`);沒有就是 None。"""
    if not path.endswith(".rs"):
        return None
    m = re.search(r"^[ \t]*#\[cfg\((?:all\()?test\b[^\n]*\]\s*(?:#\[[^\n]*\]\s*)*(?:pub(?:\([^)]*\))?\s+)?mod\s+\w+", text or "", re.M)
    return text.count("\n", 0, m.start()) + 1 if m else None


def parse(diff):
    """`git diff -U0 --no-renames` → {檔: (刪掉的 [(舊行號, 字)], 加上的 [(新行號, 字)], 整個檔不見了, 是新檔)}"""
    out, cur, a, b = collections.OrderedDict(), None, 0, 0
    old = None
    for line in (diff or "").split("\n"):
        if line.startswith("diff --git "):
            cur = None
        elif cur is None and line.startswith("--- "):
            old = line[4:].strip().strip('"')
        elif cur is None and line.startswith("+++ "):
            new = line[4:].strip().strip('"')
            path = (old if new == "/dev/null" else new)[2:]
            cur = out[path] = {"gone": [], "new": [], "deleted": new == "/dev/null", "created": old == "/dev/null"}
        elif cur is not None and line.startswith("@@"):
            m = re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)", line)
            a, b = int(m[1]), int(m[2])
        elif cur is not None and line.startswith("-"):
            cur["gone"].append((a, line[1:])); a += 1
        elif cur is not None and line.startswith("+"):
            cur["new"].append((b, line[1:])); b += 1
    return out


def changes(diff, old_text, new_text, judge=()):
    """要有人看過的改動,每個一行字。old_text / new_text:路徑 → 主線 / 這個版本的整個檔。judge:judges() 的結果。"""
    out = []
    for path, d in parse(diff).items():
        name = os.path.basename(path)
        # tests/ 裡的考題照考題的規則(加新的可以);會叫考題起來跑的腳本要嚴的。
        if _KNOWN.search(path) or path in judge and name != "Cargo.toml" and (path.endswith(".sh") or not is_exam_file(path)):
            rows = [(n, s) for n, s in d["gone"] + d["new"] if s.strip() and (name not in _MANIFEST or _GATE_LINE.search(s))]
            if d["deleted"] or d["created"]:
                out.append("%s 決定考試過不過的檔,%s" % (path, "整個刪掉或搬走" if d["deleted"] else "新增"))
            else:
                out += ["%s:%d 決定考試過不過的檔有動:%s" % (path, n, s.strip()[:160]) for n, s in rows]
            continue
        if d["created"]:
            continue                                             # 新的檔只會多考,不會少考
        exam = is_exam_file(path)
        if name == "Cargo.toml":
            for n, s in d["new"] + d["gone"]:
                if _SETTINGS.search(s):
                    out.append("%s:%d 考題的設定有動:%s" % (path, n, s.strip()[:160]))
            continue
        from_old = 1 if exam else _inside(path, old_text(path)) if d["gone"] else None
        gone = [(n, s) for n, s in d["gone"] if from_old and n >= from_old and s.strip()]
        if d["deleted"]:
            if gone:
                out.append("%s 整個檔刪掉或搬走(%d 行考題)" % (path, len(gone)))
            continue
        out += ["%s:%d 舊的行刪掉或改掉:%s" % (path, n, s.strip()[:160]) for n, s in gone]
        from_new = 1 if exam else _inside(path, new_text(path)) if d["new"] else None
        out += ["%s:%d 新的行可能關掉考題:%s" % (path, n, s.strip()[:160])
                for n, s in d["new"] if from_new and n >= from_new and _OFF.search(re.sub(r"(?:^|\s)//.*", "", s))]
    return out


_RUST_TEST = re.compile(r"#\[(?:\w+::)*test(?:\([^\]]*\))?\](?:\s*(?:#\[[^\n]*\]|//[^\n]*))*\s*(?:pub\s+)?(?:async\s+)?fn\s+(\w+)")


def rust_tests(files):
    """[(路徑, 內容)] → {考題名稱: [路徑]}"""
    out = collections.defaultdict(list)
    for path, text in files:
        if path.endswith(".rs"):
            for m in _RUST_TEST.finditer(text):
                out[m[1]].append(path)
    return out


def silenced(old, new, ran, not_here=()):
    """主線有、這個版本也還寫著,可是沒跑到的 Rust 考題。

    old / new:rust_tests() 的結果。ran:這次印出 ok 或 FAILED 的名稱(可以有 `模組::`)。
    not_here:主線設定寫明「這裡本來就不跑」的路徑開頭。整題刪掉的不在這裡,changes() 會說。"""
    did = collections.Counter(n.split("::")[-1] for n in ran)
    skip = tuple(p for p in not_here if p)
    out = []
    for name, paths in sorted(old.items()):
        here = [p for p in paths if not (skip and p.startswith(skip))]
        still = [p for p in new.get(name, []) if not (skip and p.startswith(skip))]
        need = min(len(here), len(still))
        if did[name] < need:
            out.append("%s(%s)" % (name, still[0]))
    return out
