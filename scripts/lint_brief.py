#!/usr/bin/env python3
"""Lint an XQC2Senior Markdown brief before handing it off.

Usage:
    python3 scripts/lint_brief.py brief.md
    cat brief.md | python3 scripts/lint_brief.py
    python3 scripts/lint_brief.py --json brief.md

Exit codes:
    0 — no CRITICAL or HIGH findings (MEDIUM/LOW are reported as notes)
    1 — has CRITICAL or HIGH findings, or input could not be read

Pure stdlib Python 3.8+. Checks outside fenced code blocks (``` / ~~~) and
ignores inline code spans (`...`) and URLs (<https://...>) when scanning for
placeholders, vague words and secrets in code examples.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

REQUIRED_SECTIONS = ("Outcome", "Facts", "Scope", "Work plan", "Acceptance")
OPTIONAL_SECTIONS = ("Clarifications", "Blockers")
ALL_KNOWN_SECTIONS = set(REQUIRED_SECTIONS) | set(OPTIONAL_SECTIONS)

# High-confidence secret patterns — never ship a secret inside a brief.
SECRET_PATTERNS = [
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"), "GitHub token"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"), "OpenAI/compatible API key"),
    (re.compile(r"\bsk-ant-[A-Za-z0-9_-]{15,}\b"), "Anthropic API key"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "AWS access key id"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"), "Slack token"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "Private key block"),
    (re.compile(r"(?i)\b(?:api[_-]?key|token|password|secret)\s*[:=]\s*['\"]?[A-Za-z0-9+/=_-]{24,}"), "Inline credential assignment"),
]

PLACEHOLDER_RE = re.compile(
    r"(?<![\w])<(?!\s*https?://)[^<>\n]{1,120}?>|\bTODO\b|\bTBD\b|\bFIXME\b|\bXXX\b|\?\?\?|\[NEEDS CLARIFICATION[^\]]*\]",
    re.IGNORECASE,
)

# Words that promise an outcome without a measurable test (Spec Kit / analyze pass B).
VAGUE_WORDS_RE = re.compile(
    r"(?<![А-Яа-яЁёA-Za-z])("
    r"быстро|быстрый|быстрая|быстрое|"
    r"надёжн(?:о|ый|ая|ое)|надежн(?:о|ый|ая|ое)|"
    r"удобн(?:о|ый|ая|ое)|интуитивн(?:о|ый|ая)|понятн(?:о|ый|ая)|"
    r"масштабируем(?:о|ый|ая)|оптимальн(?:о|ый|ая)|"
    r"безупречн(?:о|ый|ая)|бесшовн(?:о|ый|ая)|"
    r"seamlessly|seamless|intuitive|scalable|user-friendly|robust|"
    r"as fast as possible"
    r")(?![А-Яа-яЁёA-Za-z])",
    re.IGNORECASE,
)

NUMBER_WITH_UNIT_RE = re.compile(r"\d+\s*(?:%|ms|мс|s|с\b|сек|сек\.|min|мин|мин\.|MB|МБ|KB|КБ|GB|ГБ|rps|req/s|штук|раз\b)", re.IGNORECASE)

STOPWORDS = {
    "и", "в", "на", "с", "по", "для", "от", "до", "из", "не", "что", "как", "это", "без", "при",
    "the", "and", "for", "with", "from", "into", "that", "this", "all", "any", "only", "code",
    "файл", "файлы", "файлов", "менять", "изменения", "логика", "поведение", "остальное",
}


def strip_code(text: str) -> str:
    """Remove fenced blocks and inline code spans so checks see prose."""
    out_lines = []
    fence = None
    for line in text.splitlines():
        stripped = line.lstrip()
        if fence is None and (stripped.startswith("```") or stripped.startswith("~~~")):
            fence = stripped[:3]
            continue
        if fence is not None:
            if stripped.startswith(fence):
                fence = None
            continue
        # mask inline code spans (keep surrounding whitespace so words don't glue)
        out_lines.append(re.sub(r"`[^`\n]+`", " ", line))
    return "\n".join(out_lines)


def parse_sections(text: str):
    """Return (title, {name: body}, duplicates)."""
    sections = {}
    duplicates = []
    current = "__preamble__"
    order = {current: []}
    for line in text.splitlines():
        m = re.match(r"^##\s+(.+?)\s*$", line)
        if m:
            name = m.group(1).strip()
            current = name
            if name in sections and not current.endswith("__dup__"):
                duplicates.append(name)
            # accumulate even if repeated
            order.setdefault(current, []).append(line)
            sections[current] = sections.get(current, "")
            continue
        order.setdefault(current, []).append(line)
        sections[current] = sections.get(current, "") + "\n" + line
    title = ""
    for line in sections.get("__preamble__", "").splitlines():
        if line.startswith("# "):
            title = line[2:].strip()
            break
    for k in list(sections):
        sections[k] = sections[k].strip()
    return title, sections, duplicates


def finding(severity: str, code: str, message: str):
    return {"severity": severity, "code": code, "message": message}


def extract_scope_items(body: str, label: str):
    # Note: \s* after **In:** could swallow newlines; restrict to horizontal spaces.
    m = re.search(rf"^[ \t]*-[ \t]*\*\*{label}:\*\*[ \t]*(.*?)(?=\n[ \t]*-[ \t]*\*\*(?:In|Out):\*\*|\Z)",
                  body, re.M | re.S)
    if not m:
        return None
    return m.group(1).strip()


def significant_words(s: str):
    words = re.findall(r"[A-Za-zА-Яа-яЁё]{4,}", s.lower())
    return {w for w in words if w not in STOPWORDS}


def lint(text: str) -> list:
    findings = []
    prose = strip_code(text)
    title, secs, duplicates = parse_sections(prose)

    # 0. Secrets first — highest severity.
    raw_secrets = text
    for rx, label in SECRET_PATTERNS:
        m = rx.search(raw_secrets)
        if m:
            findings.append(finding("CRITICAL", "secret", f"Обнаружен секрет ({label}) — удали ключ/токен из брифа перед передачей."))
            break

    # 1. Title
    if not title or title.startswith("<"):
        findings.append(finding("MEDIUM", "title", "Нет осмысленного заголовка `# <объект и суть задачи>` первой строкой."))

    # 2. Required sections presence and content
    for name in REQUIRED_SECTIONS:
        if name not in secs:
            findings.append(finding("CRITICAL", "missing-section", f"Нет обязательной секции `## {name}`."))
        elif not secs[name]:
            findings.append(finding("HIGH", "empty-section", f"Секция `## {name}` пустая — заполни содержанием, а не заголовком."))

    for d in set(duplicates):
        findings.append(finding("LOW", "duplicate-section", f"Секция `## {d}` повторяется несколько раз — объедини в одну."))

    # Unknown sections (drift from template)
    for name in secs:
        if name != "__preamble__" and name not in ALL_KNOWN_SECTIONS:
            findings.append(finding("LOW", "unknown-section", f"Нестандартная секция `## {name}` — лучше оставить фиксированный шаблон."))

    # 3. Placeholders (excluding Blockers, where open questions are expected as plain text)
    for name, body in secs.items():
        if name in ("Blockers", "__preamble__"):
            continue
        for m in PLACEHOLDER_RE.finditer(body):
            token = m.group(0)
            # allow angle brackets inside quoted user errors? still warn as MEDIUM unless template-like
            sev = "HIGH" if name in ("Outcome", "Scope", "Work plan", "Acceptance") else "MEDIUM"
            findings.append(finding(sev, "placeholder", f"Секция `{name}` содержит незакрытую заглушку `{token}`. Замени на факт или конкретный шаг проверки."))
            break  # one per section is enough signal

    # 4. Scope structure and In/Out overlap
    scope_body = secs.get("Scope", "")
    if scope_body:
        in_items = extract_scope_items(scope_body, "In")
        out_items = extract_scope_items(scope_body, "Out")
        if in_items is None:
            findings.append(finding("HIGH", "scope-in", "В `Scope` не найден пункт `- **In:** ...`."))
        if out_items is None:
            findings.append(finding("MEDIUM", "scope-out", "В `Scope` желательно явно указать `- **Out:** ...` (что не входит и не трогаем)."))
        elif not out_items:
            findings.append(finding("MEDIUM", "scope-out-empty", "Пункт `Out` пуст — укажи хотя бы основной non-goal задачи."))
        if in_items and out_items:
            common = significant_words(in_items) & significant_words(out_items)
            if len(common) >= 2 or (len(common) == 1 and len(significant_words(in_items)) <= 2):
                findings.append(finding("HIGH", "scope-overlap", f"Пункты `In` и `Out` пересекаются по смыслу ({', '.join(sorted(common))}) — уточни границу."))

    # 5. Work plan & Acceptance structure
    wp = secs.get("Work plan", "")
    if wp and not re.search(r"^\s*\d+[.)]\s+\S", wp, re.M):
        findings.append(finding("HIGH", "workplan-steps", "`Work plan` должен содержать нумерованные шаги (`1. ...`, `2. ...`)."))

    ac = secs.get("Acceptance", "")
    if ac:
        ac_items = re.findall(r"^\s*(?:-\s*\*\*AC-\d+\*\*|AC-\d+|\d+[.)]|-)\s*:?\s*(.+)$", ac, re.M)
        if not ac_items:
            findings.append(finding("HIGH", "acceptance-items", "`Acceptance` должен содержать проверяемые критерии (`- **AC-1:** ...` или нумерованный список)."))

    # 6. Vague adjectives without measurement
    for sec_name in ("Acceptance", "Outcome", "Scope", "Work plan"):
        body = secs.get(sec_name, "")
        if not body:
            continue
        for line in body.splitlines():
            m = VAGUE_WORDS_RE.search(line)
            if m and not NUMBER_WITH_UNIT_RE.search(line) and "регресс" not in line.lower():
                sev = "HIGH" if sec_name == "Acceptance" else "MEDIUM"
                findings.append(finding(sev, "vague-word", f"В секции `{sec_name}` двусмысленное слово «{m.group(1)}» без числа/проверки: дай наблюдаемый критерий или команду."))
                break

    return findings


def main() -> int:
    args = sys.argv[1:]
    as_json = "--json" in args
    args = [a for a in args if a != "--json"]
    try:
        if args:
            text = Path(args[0]).read_text(encoding="utf-8")
        else:
            text = sys.stdin.read()
    except OSError as e:
        if as_json:
            print(json.dumps({"ok": False, "error": str(e), "findings": []}, ensure_ascii=False))
        else:
            print(f"lint_brief.py: cannot read input: {e}", file=sys.stderr)
        return 1

    if not text.strip():
        findings = [finding("CRITICAL", "empty-input", "Пустой ввод: бриф не найден.")]
    else:
        findings = lint(text)

    blocking = [f for f in findings if f["severity"] in ("CRITICAL", "HIGH")]
    ok = not blocking

    if as_json:
        print(json.dumps({"ok": ok, "counts": {
            s: sum(1 for f in findings if f["severity"] == s)
            for s in ("CRITICAL", "HIGH", "MEDIUM", "LOW")
        }, "findings": findings}, ensure_ascii=False, indent=2))
    else:
        if not findings:
            print("OK: бриф прошёл проверку (0 замечаний).")
        else:
            order = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3}
            for f in sorted(findings, key=lambda x: order[x["severity"]]):
                print(f"[{f['severity']}] ({f['code']}) {f['message']}")
            if ok:
                print(f"\nOK: критичных замечаний нет ({len(findings)} некритичных замечаний выше).")
            else:
                print(f"\nFAIL: {len(blocking)} замечаний уровня CRITICAL/HIGH — исправь и прогони снова.")

    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
