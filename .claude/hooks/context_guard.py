#!/usr/bin/env python3
"""Context guard v3 для будь-якої сесії Claude Code (без LLM, лише stdlib).

UserPromptSubmit -> попередження від WARN_PCT; від STOP_PCT один раз блокує запит (decision=block), наступна
                    спроба проходить; /compact, /clear та інші slash-команди не блокуються. Вимкнути: CONTEXT_GUARD_BLOCK=0.
Stop             -> лише рядок у журналі вимірів (хід = відповідь).
PreCompact       -> дописує «## Де зупинились (дата UTC)» у файл стану гілки + запасний хвіст у ~/.claude.
SessionStart     -> startup|compact|resume: шлях до файлу стану і його початок.

Файл стану (перший знайдений; корінь = git toplevel від CLAUDE_PROJECT_DIR/cwd):
  .claude/state/<гілка>.md (гілка: "/" -> "__"; комітиться разом із гілкою),
  docs/STATE.md, .claude/orchestrator-state.md, Реєстр/_дані/orchestrator-state.md,
  vault/Реєстр/_дані/orchestrator-state.md.
Пороги: CONTEXT_GUARD_WINDOW (400000 токенів), CONTEXT_GUARD_WARN_PCT (25), CONTEXT_GUARD_STOP_PCT (30) — межа власника 30%.
Журнал вимірів: .claude/state/_context-log.tsv (ts, branch, event, pct, tokens, session); без git -> ~/.claude.
Звіт: scripts/context_report.py <repo...>.
Хвіст, що йде в репо, маскується (токени, Bearer, password=). Будь-яка помилка -> exit 0, без виводу.
Режим --user: мовчить, лише якщо cwd — git-репо з власною копією хука (вона вже працює); у хмарному чаті
з кількома репо cwd не git -> корінь обирає project_root()."""
import datetime, json, os, pathlib, re, subprocess, sys

HOME = pathlib.Path.home()
FALLBACK_CANDIDATES = ("docs/STATE.md", ".claude/orchestrator-state.md", "Реєстр/_дані/orchestrator-state.md",
                       "vault/Реєстр/_дані/orchestrator-state.md")
SECTION = "## Де зупинились"
LOG_NAME = "_context-log.tsv"
LOG_HEADER = "ts\tbranch\tevent\tpct\ttokens\tsession\n"
USER_MODE = "--user" in sys.argv
MAX_LINES = 200
HEAD_LINES = 30
MASK = "[MASKED]"
SECRET_PATTERNS = (
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{8,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{8,}"),
    re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"\bsk-[A-Za-z0-9]{20,}"),
    re.compile(r"\btskey-[A-Za-z0-9_\-]{6,}"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=\-]{6,}"),
    re.compile(r"(?i)\b(?:password|passwd|pwd|secret|token|api[_-]?key)\s*[=:]\s*(?:\"[^\"]*\"|'[^']*'|\S+)"),
)


def mask(text):
    for rx in SECRET_PATTERNS:
        text = rx.sub(MASK, text)
    return text


def git(root, *args):
    try:
        r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    out = r.stdout.strip()
    return out if r.returncode == 0 and out else None


def project_root(data):
    """Корінь проєкту. Якщо cwd не git (хмарний чат з кількома репо в /home/user):
    CONTEXT_GUARD_ROOT -> <cwd>/vault (чат-оркестратор живе у vault) -> перший за абеткою підкаталог-репо
    з гілкою claude/* -> перший підкаталог-репо -> сам cwd."""
    base = pathlib.Path(os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or os.getcwd())
    top = git(base, "rev-parse", "--show-toplevel")
    if top:
        return pathlib.Path(top)
    forced = os.environ.get("CONTEXT_GUARD_ROOT")
    if forced and git(forced, "rev-parse", "--show-toplevel"):
        return pathlib.Path(git(forced, "rev-parse", "--show-toplevel"))
    if (base / "vault/.git").exists():
        return base / "vault"
    try:
        repos = sorted(d for d in base.iterdir() if d.is_dir() and (d / ".git").exists())
    except OSError:
        repos = []
    for d in repos:
        if (git(d, "rev-parse", "--abbrev-ref", "HEAD") or "").startswith("claude/"):
            return d
    return repos[0] if repos else base


def project_copy_active(data):
    base = pathlib.Path(os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or os.getcwd())
    top = git(base, "rev-parse", "--show-toplevel")
    return bool(top) and (pathlib.Path(top) / ".claude/hooks/context_guard.py").exists()


def branch_slug(root):
    b = git(root, "rev-parse", "--abbrev-ref", "HEAD")
    if not b or b == "HEAD":
        return None
    return re.sub(r"[^A-Za-z0-9._\-]+", "-", b.replace("/", "__")).strip("-") or None


def branch_state(root):
    slug = branch_slug(root)
    return root / ".claude/state" / f"{slug}.md" if slug else None


def find_state(root):
    p = branch_state(root)
    if p and p.exists():
        return p
    for rel in FALLBACK_CANDIDATES:
        if (root / rel).exists():
            return root / rel
    return p


def home_state_dir(root):
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", str(root)).strip("-") or "root"
    d = HOME / ".claude/context-state" / slug
    d.mkdir(parents=True, exist_ok=True)
    return d


def read_jsonl(path):
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    yield json.loads(line)
                except ValueError:
                    continue
    except (OSError, TypeError):
        return


def used_tokens(path):
    last = None
    for e in read_jsonl(path):
        if e.get("type") == "assistant" and not e.get("isSidechain"):
            u = (e.get("message") or {}).get("usage")
            if u:
                last = u
    if not last:
        return 0
    return sum(int(last.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))


def user_texts(path, n, width):
    out = []
    for e in read_jsonl(path):
        if e.get("type") != "user" or e.get("isSidechain"):
            continue
        c = (e.get("message") or {}).get("content")
        if isinstance(c, list):
            c = " ".join(p.get("text", "") for p in c if isinstance(p, dict) and p.get("type") == "text")
        if isinstance(c, str) and c.strip() and not c.lstrip().startswith("<"):
            out.append(" ".join(mask(c).split())[:width])
    return out[-n:]


def thresholds():
    env = os.environ
    window = int(env.get("CONTEXT_GUARD_WINDOW") or int(env.get("CONTEXT_WINDOW_K", "400")) * 1000)
    warn = float(env.get("CONTEXT_GUARD_WARN_PCT", "25"))
    stop = float(env.get("CONTEXT_GUARD_STOP_PCT", "30"))
    return window, warn, stop


def pct_of(used):
    window, _, _ = thresholds()
    return round(100 * used / window) if used and window > 0 else 0


def log_path(root):
    if not git(root, "rev-parse", "--show-toplevel"):
        return home_state_dir(root) / LOG_NAME
    return root / ".claude/state" / LOG_NAME


def log_event(data, root, event, used=None):
    if used is None:
        used = used_tokens(data.get("transcript_path"))
    try:
        p = log_path(root)
        p.parent.mkdir(parents=True, exist_ok=True)
        now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        sid = re.sub(r"[^A-Za-z0-9_-]", "", str(data.get("session_id") or ""))[:12] or "-"
        row = "\t".join([now, git(root, "rev-parse", "--abbrev-ref", "HEAD") or "-", event, str(pct_of(used)),
                         str(used), sid])
        new = not p.exists()
        with open(p, "a", encoding="utf-8") as f:
            f.write((LOG_HEADER if new else "") + row + "\n")
    except OSError:
        pass


def block_marker(data, root):
    key = re.sub(r"[^A-Za-z0-9_-]", "", str(data.get("session_id") or data.get("transcript_path") or ""))[-40:] or "nosession"
    return home_state_dir(root) / f"blocked-{key}"


def on_prompt(data, root):
    used = used_tokens(data.get("transcript_path"))
    window, warn, stop = thresholds()
    if not used or window <= 0:
        return
    pct = round(100 * used / window)
    if pct < warn:
        return
    state = find_state(root)
    where = state.relative_to(root) if state and state.is_relative_to(root) else (state or ".claude/state/<гілка>.md")
    if pct >= stop:
        prompt = str(data.get("prompt") or "").lstrip()
        marker = block_marker(data, root)
        if os.environ.get("CONTEXT_GUARD_BLOCK", "1") != "0" and not prompt.startswith("/") and not marker.exists():
            marker.write_text(f"{pct}\n", encoding="utf-8")
            log_event(data, root, "Block", used)
            print(json.dumps({"decision": "block", "reason":
                f"[context-guard] Контекст {pct}% (межа {stop:g}%): запиши стан у {where} і довгострокове у vault, "
                "закоміть, введи /compact. Наступна спроба цього запиту пройде без блоку."}, ensure_ascii=False))
            return
        print(f"[context-guard] Контекст {used // 1000} тис. ({pct}% вікна) ≥ {stop:g}%. НЕ запускай нових агентів і великих читань. "
              f"Онови файл стану {where}: відкриті задачі, PR, рішення, наступний крок — закоміть і попроси користувача: "
              "/compact з фокусом на файл стану.")
    else:
        print(f"[context-guard] Контекст {used // 1000} тис. ({pct}% вікна). Важке — в субагентів і файли, у чаті лише висновки; "
              f"тримай {where} актуальним.")


def trim(text, max_lines=MAX_LINES):
    lines = text.splitlines()
    while len(lines) > max_lines:
        starts = [i for i, l in enumerate(lines) if l.startswith(SECTION)]
        if len(starts) < 2:
            break
        end = starts[1]
        lines = lines[:starts[0]] + lines[end:]
    return "\n".join(lines).rstrip("\n") + "\n"


def on_precompact(data, root):
    log_event(data, root, f"PreCompact:{data.get('trigger') or '-'}")
    try:
        block_marker(data, root).unlink()
    except OSError:
        pass
    msgs = user_texts(data.get("transcript_path"), int(os.environ.get("STATE_KEEP_USER", "8")), 240)
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M")
    body = [f"- {m}" for m in msgs] or ["- (немає повідомлень користувача)"]
    section = [f"{SECTION} ({now} UTC)", "", "Авто (PreCompact), останні повідомлення користувача:"] + body
    try:
        tail = ["# Хвіст перед компактом", f"{root}", ""] + section
        (home_state_dir(root) / "tail.md").write_text("\n".join(tail) + "\n", encoding="utf-8")
    except OSError:
        pass
    p = branch_state(root)
    if not p:
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    old = p.read_text(encoding="utf-8") if p.exists() else (
        f"# Стан розробки: {p.stem.replace('__', '/')}\n\n"
        "Оновлюй перед паузою/компактом і коміть разом з кодом. Секції «Де зупинились» дописує хук.\n")
    p.write_text(trim(old.rstrip("\n") + "\n\n" + "\n".join(section) + "\n"), encoding="utf-8")


def last_section(text):
    i = text.rfind("\n" + SECTION)
    return text[i + 1:].strip() if i >= 0 else ""


def on_start(data, root):
    src = data.get("source")
    if src not in ("startup", "compact", "resume"):
        return
    log_event(data, root, f"SessionStart:{src}")
    state = find_state(root)
    text = state.read_text(encoding="utf-8") if state and state.exists() else ""
    rel = state.relative_to(root) if state and state.is_relative_to(root) else state
    if src == "startup":
        if state:
            print(f"[context-guard] Стан розробки: {rel}" + ("" if text else " (ще немає)")
                  + " — читай його замість перечитування, онови перед паузою/компактом і коміть разом з кодом.")
        if text:
            print("\n".join(text.splitlines()[:HEAD_LINES]))
        return
    parts = []
    if text:
        head = text.splitlines()[:HEAD_LINES]
        parts.append(f"Файл стану: {rel}\n" + "\n".join(head))
        last = last_section(text)
        if last and last not in "\n".join(head):
            parts.append(last)
    else:
        tail = home_state_dir(root) / "tail.md"
        if tail.exists():
            parts.append(tail.read_text(encoding="utf-8")[:4000])
    if parts:
        print("СТАН СЕСІЇ (з диска, після компакту/відновлення). Продовжуй з нього, не перечитуй усе заново:\n\n"
              + "\n\n".join(parts))


def main():
    raw = sys.stdin.read()
    try:
        data = json.loads(raw) if raw.strip() else {}
    except ValueError:
        data = {}
    root = project_root(data)
    if USER_MODE and project_copy_active(data):
        return
    ev = data.get("hook_event_name", "")
    if ev == "UserPromptSubmit":
        on_prompt(data, root)
    elif ev == "PreCompact":
        on_precompact(data, root)
    elif ev == "SessionStart":
        on_start(data, root)
    elif ev == "Stop":
        log_event(data, root, "Stop")


if __name__ == "__main__":
    import io
    real, buf = sys.stdout, io.StringIO()
    sys.stdout = buf
    try:
        main()
        ok = True
    except Exception:
        ok = False
    sys.stdout = real
    if ok:
        sys.stdout.write(buf.getvalue())
    sys.exit(0)
