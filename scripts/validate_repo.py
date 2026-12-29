#!/usr/bin/env python3
"""Repository validation for xqc2senior (runs in CI without third-party deps).

Checks:
  - SKILL.md frontmatter against Agent Skills spec rules;
  - evals/evals.json and evals/trigger_evals.json schemas;
  - scripts pass py_compile / bash -n / shellcheck (when installed);
  - README example brief passes lint_brief.py;
  - no leftover 'briefboss' naming in skill files;
  - unit tests pass (optional via --with-tests, default ON in CI).
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

ALLOWED_FRONTMATTER = {
    "name", "description", "license", "compatibility", "metadata", "allowed-tools",
}


def check(cond: bool, msg: str, errors: list) -> None:
    if cond:
        print(f"  ok: {msg}")
    else:
        print(f"  FAIL: {msg}")
        errors.append(msg)


def parse_frontmatter_simple(text: str):
    """Parse top-level scalar keys and one-level `metadata:` map (stdlib only)."""
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    if not m:
        return None, "missing frontmatter block"
    body = m.group(1)
    data = {}
    meta = None
    for line in body.splitlines():
        if not line.strip():
            continue
        if line.startswith("  ") and meta is not None and ":" in line:
            k, v = line.strip().split(":", 1)
            meta[k.strip()] = v.strip().strip('"').strip("'")
            continue
        if line.startswith(" ") or ":" not in line:
            return None, f"unparseable frontmatter line: {line!r}"
        k, v = line.split(":", 1)
        k = k.strip()
        v = v.strip()
        if k == "metadata":
            meta = {}
            data[k] = meta
            continue
        if v.startswith('"') and v.endswith('"'):
            v = v[1:-1]
        data[k] = v
    return data, None


def main() -> int:
    errors = []
    sys.path.insert(0, str(ROOT / "scripts"))
    import lint_brief  # noqa: E402

    print("1. SKILL.md frontmatter & structure")
    skill_md = (ROOT / "SKILL.md").read_text(encoding="utf-8")
    fm, err = parse_frontmatter_simple(skill_md)
    check(fm is not None, f"frontmatter parses ({err or 'ok'})", errors)
    if fm:
        extra = set(fm) - ALLOWED_FRONTMATTER
        check(not extra, f"frontmatter keys allowed (extra: {extra})", errors)
        name = fm.get("name", "")
        check(bool(re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name)) and len(name) <= 64,
              f"name is valid kebab-case: {name!r}", errors)
        check(name == ROOT.name, f"name matches directory ({name} == {ROOT.name})", errors)
        desc = fm.get("description", "")
        check(1 <= len(desc) <= 1024, f"description length {len(desc)} within 1..1024", errors)
        check("<" not in desc and ">" not in desc, "description has no angle brackets", errors)
        check("compatibility" not in fm or len(fm["compatibility"]) <= 500,
              "compatibility <= 500 chars", errors)

    print("2. Linked files exist")
    for rel in ("references/routing.md", "scripts/lint_brief.py", "scripts/handoff.sh",
                "scripts/validate_repo.py", "agents/openai.yaml", "snippets/AGENTS.md"):
        check((ROOT / rel).is_file(), f"{rel} exists", errors)
    # Routing references in SKILL.md must be one level deep and real
    links = re.findall(r"\]\((references/[^)]+)\)", skill_md)
    check(len(links) >= 1 and all((ROOT / l).is_file() for l in links),
          f"SKILL.md reference links resolve: {links}", errors)

    print("3. agents/openai.yaml sanity")
    oyaml = (ROOT / "agents" / "openai.yaml").read_text(encoding="utf-8")
    check("allow_implicit_invocation: true" in oyaml,
          "openai.yaml keeps implicit invocation enabled", errors)
    check("$xqc2senior" in oyaml, "openai.yaml default_prompt mentions $xqc2senior", errors)
    m_sd = re.search(r'short_description:\s*"([^"]+)"', oyaml)
    check(bool(m_sd and 25 <= len(m_sd.group(1)) <= 64),
          f"openai.yaml short_description length in 25..64 ({len(m_sd.group(1)) if m_sd else 'missing'})", errors)

    print("4. evals schemas")
    ej = json.loads((ROOT / "evals" / "evals.json").read_text(encoding="utf-8"))
    check(ej.get("skill_name") == name, "evals.json skill_name matches", errors)
    ids = [e["id"] for e in ej.get("evals", [])]
    check(len(ids) >= 12 and len(set(ids)) == len(ids), f"evals.json unique ids ({len(ids)} cases)", errors)
    for e in ej.get("evals", []):
        ok = isinstance(e.get("prompt"), str) and isinstance(e.get("expected_output"), str) and isinstance(e.get("expectations"), list)
        if not ok or not all(isinstance(x, str) and x.strip() for x in e.get("expectations", [])):
            errors.append(f"eval {e.get('id')} malformed")
    check(not any("eval " in x and "malformed" in x for x in errors), "every eval has prompt/expected_output/expectations", errors)

    tj = json.loads((ROOT / "evals" / "trigger_evals.json").read_text(encoding="utf-8"))
    tlist = tj.get("evals", tj if isinstance(tj, list) else [])
    pos = sum(1 for x in tlist if x.get("should_trigger") is True)
    neg = sum(1 for x in tlist if x.get("should_trigger") is False)
    check(len(tlist) >= 20, f"trigger_evals has >=20 queries ({len(tlist)})", errors)
    check(pos >= 8 and neg >= 8, f"balanced should_trigger positives={pos} negatives={neg}", errors)

    print("5. README example brief passes linter")
    rm = (ROOT / "README.md").read_text(encoding="utf-8")
    blocks = re.findall(r"```markdown\n(# .*?)\n```", rm, re.S)
    check(bool(blocks), f"README has {len(blocks)} markdown example brief(s)", errors)
    for b in blocks:
        fb = lint_brief.lint(b)
        blocking = [f for f in fb if f["severity"] in ("CRITICAL", "HIGH")]
        check(not blocking, f"example brief lints clean ({blocking})", errors)

    print("6. No leftover old name 'briefboss'")
    stale = []
    for p in ROOT.rglob("*"):
        if not p.is_file() or ".git" in p.parts or "__pycache__" in p.parts or p == Path(__file__).resolve():
            continue
        if p.suffix in (".py", ".md", ".sh", ".json", ".yaml", ".yml", ".txt") or p.name in ("install.sh", ".gitignore", "LICENSE"):
            try:
                t = p.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            if "briefboss" in t.lower():
                stale.append(str(p.relative_to(ROOT)))
    # lint_brief.py docstring is clean already; report any leftovers
    check(not stale, f"no 'briefboss' strings left (found in: {stale})", errors)

    print("7. Script syntax checks")
    for py in ROOT.rglob("*.py"):
        if ".git" in py.parts:
            continue
        r = subprocess.run([sys.executable, "-m", "py_compile", str(py)], capture_output=True, text=True)
        check(r.returncode == 0, f"py_compile {py.relative_to(ROOT)}", errors)
    for sh in list(ROOT.rglob("*.sh")):
        if ".git" in sh.parts:
            continue
        r = subprocess.run(["bash", "-n", str(sh)], capture_output=True, text=True)
        check(r.returncode == 0, f"bash -n {sh.relative_to(ROOT)}", errors)
    try:
        subprocess.run(["shellcheck", "--version"], capture_output=True, check=True)
        r = subprocess.run(["shellcheck", str(ROOT / "install.sh"), str(ROOT / "scripts" / "handoff.sh")],
                           capture_output=True, text=True)
        check(r.returncode == 0, f"shellcheck clean ({r.stdout.strip()[:200]})", errors)
    except FileNotFoundError:
        print("  skip: shellcheck not installed")

    if "--no-tests" not in sys.argv:
        print("8. Unit tests")
        suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"))
        res = unittest.TextTestRunner(verbosity=1).run(suite)
        check(res.wasSuccessful(), "unit tests passed", errors)

    print(f"\nRESULT: {len(errors)} error(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
