#!/usr/bin/env python3
"""Package the runtime skill into a .skill (zip) file, Anthropic package_skill style.

Layout inside the zip:
    xqc2senior/SKILL.md
    xqc2senior/README.md
    xqc2senior/LICENSE
    xqc2senior/install.sh
    xqc2senior/agents/openai.yaml
    xqc2senior/references/routing.md
    xqc2senior/scripts/lint_brief.py
    xqc2senior/scripts/handoff.sh
    xqc2senior/snippets/AGENTS.md

Development-only folders (.git, .github, evals, tests, __pycache__) are excluded.
"""
from __future__ import annotations

import fnmatch
import sys
import zipfile
from pathlib import Path

EXCLUDE_DIRS = {".git", ".github", "__pycache__", "node_modules", "evals", "tests", ".venv"}
EXCLUDE_GLOBS = {"*.pyc"}
EXCLUDE_FILES = {
    ".DS_Store", ".gitignore",
    # Dev-only scripts stay in the repo, not in the runtime .skill package:
    "package.py", "run_evals.py", "validate_repo.py",
}


def should_exclude(rel_parts) -> bool:
    # rel_parts starts with the skill folder name, e.g. ("xqc2senior", "SKILL.md")
    rest = rel_parts[1:]
    if any(part in EXCLUDE_DIRS for part in rest):
        return True
    name = rel_parts[-1]
    if name in EXCLUDE_FILES:
        return True
    return any(fnmatch.fnmatch(name, pat) for pat in EXCLUDE_GLOBS)


def main() -> int:
    skill_dir = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]).resolve()
    out_dir = Path(sys.argv[2]) if len(sys.argv) > 2 else Path.cwd()
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{skill_dir.name}.skill"

    # Validate before packaging (in-process, no external deps).
    sys.path.insert(0, str(Path(__file__).parent))
    import lint_brief  # noqa: F401

    count = 0
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for fp in sorted(skill_dir.rglob("*")):
            if not fp.is_file():
                continue
            rel = fp.relative_to(skill_dir.parent)
            if should_exclude(rel.parts):
                continue
            zf.write(fp, rel.as_posix())
            print(f"  + {rel.as_posix()}")
            count += 1

    print(f"OK: packaged {count} files -> {out_path} ({out_path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
