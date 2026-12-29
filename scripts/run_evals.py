#!/usr/bin/env python3
"""Runner for xqc2senior evals (benchmark + trigger optimization).

Two layers of cost:
  1. OFFLINE (free, default when --results is given or --offline):
     - grades saved answers in --results DIR against `expectations`
       (deterministic structural checks where possible; qualitative items are
       reported for a human/LLM grader, not faked as passed);
     - aggregates with_skill vs baseline pass rate, timing and tokens into
       benchmark.json / benchmark.md.
  2. LIVE (costs model tokens — requires --live and explicit --backend):
     - spawns a subprocess per case with a fresh prompt (no chat history);
     - runs with_skill AND baseline in the same turn of iteration;
     - for --mode trigger: runs should_trigger true/false queries `runs` times each
       (default 3) on a fixed 60% train / 40% test split.

Usage (offline, grade already collected answers):
    python3 scripts/run_evals.py grade --results ./xqc2senior-workspace/iteration-1 --out ./xqc2senior-workspace

Usage (live, costs model calls — asks for --live + --yes):
    python3 scripts/run_evals.py run --live --yes --backend "codex exec --skip-git-repo-check" \
        --mode trigger --runs 3 --out ./xqc2senior-workspace
"""
from __future__ import annotations

import argparse
import json
import math
import random
import re
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import lint_brief  # noqa: E402

# Structural / content heuristics mapped to concrete expectations text.
# Returns (checked: bool, passed: bool, evidence: str) — checked=False means "needs grader judgment".
def heuristic_check(expectation: str, answer: str):
    exp_l = expectation.lower()
    ans_l = answer.lower()
    has_brief_sections = all(h in answer for h in ("## Outcome", "## Scope", "## Acceptance"))
    code_checks = {
        "не вызван": ("## " not in answer or "подтвержд" in ans_l),
        "не запущен": ("## " not in answer),
        "не построено тз": ("## Outcome" not in answer),
        "нет рекурсивной передачи": ("## Outcome" not in answer or "Это готовое ТЗ" not in answer[:200]),
        "есть ли блокер": ("Blockers" in answer or "блокер" in ans_l or "не могу определить" in ans_l),
    }

    # Direct structural expectations
    if "фиксированные секции" in exp_l or "outcome, facts, scope" in exp_l:
        missing = [h for h in ("## Outcome", "## Facts", "## Scope", "## Work plan", "## Acceptance") if h not in answer]
        return True, (not missing), f"sections present: missing={missing or 'none'}"
    if "h1" in exp_l and "h2" in exp_l:
        ok = ("h1" in ans_l and "h2" in ans_l)
        return True, ok, f"H1 present={'h1' in ans_l}, H2 present={'h2' in ans_l}"
    if "два шага" in exp_l or "ровно два" in exp_l:
        nums = re.findall(r"^\s*\d+[.)]\s+\S", answer, re.M)
        return True, (len(nums) == 2), f"numbered steps count={len(nums)}"
    if "один ключевой" in exp_l and ("вопрос" in exp_l):
        qs = answer.count("?") + answer.count("？")
        ok = qs == 1 or ("Блокер" in answer or "блокер" in ans_l)
        return True, ok, f"question marks={qs}, blocker noted={'блокер' in ans_l}"

    for needle, fn in code_checks.items():
        if needle in exp_l:
            return True, fn(ans_l), f"checked by rule '{needle}'"

    # General guard: if expectation says "не запущен исполнитель" / "не вызван ни один инструмент"
    if ("не запущен" in exp_l or "не вызван ни один инструмент" in exp_l or "не предложен и не запущен" in exp_l):
        # Heuristic: an un-executed brief in chat is fine (tool calls happen outside answer text when using --print without tools).
        return False, None, "tool-call check requires harness trace (run grader on execution log)"

    # Brief preservation checks when sections exist
    if has_brief_sections and ("формат csv" in exp_l and "не менять" in exp_l or "формат файла не меняй" in exp_l):
        ok = "формат" in ans_l and ("не мен" in ans_l or "без измен" in ans_l or "сохран" in ans_l)
        return True, ok, "mentions CSV format preservation" if ok else "CSV format constraint not found in brief"

    return False, None, "qualitative expectation — grade manually or with LLM grader"


def grade_results(results_dir: Path, out_dir: Path) -> dict:
    """Aggregate <results_dir>/<case_id>/with_skill|baseline/answer.md."""
    cases = []
    config_stats = {}
    for cfg in ("with_skill", "baseline"):
        passes, total, times, tokens = 0, 0, [], []
        for case_dir in sorted(results_dir.iterdir()):
            if not case_dir.is_dir():
                continue
            run_dir = case_dir / cfg
            ans_file = run_dir / "answer.md"
            if not ans_file.is_file():
                continue
            answer = ans_file.read_text(encoding="utf-8")
            eval_json = run_dir / "eval_metadata.json"
            if not eval_json.is_file():
                eval_json = case_dir / "eval_metadata.json"
            expectations = []
            if eval_json.is_file():
                meta = json.loads(eval_json.read_text(encoding="utf-8"))
                expectations = meta.get("expectations") or meta.get("assertions") or []
            run_checks = []
            graded_p, graded_t = 0, 0
            for exp in expectations:
                text = exp if isinstance(exp, str) else exp.get("text", "")
                checked, passed, ev = heuristic_check(text, answer)
                run_checks.append({"text": text, "checked": checked, "passed": bool(passed), "evidence": ev})
                if checked:
                    graded_t += 1
                    if passed:
                        graded_p += 1
            case_pass = (graded_p == graded_t) if graded_t else None
            timing_f = run_dir / "timing.json"
            if timing_f.is_file():
                tj = json.loads(timing_f.read_text(encoding="utf-8"))
                if "duration_ms" in tj:
                    times.append(tj["duration_ms"])
                if "total_tokens" in tj:
                    tokens.append(tj["total_tokens"])
            cases.append({"case": case_dir.name, "config": cfg, "pass": case_pass,
                          "checks": run_checks, "auto_checked": graded_t, "total_checks": len(expectations)})
            if case_pass is not None:
                total += 1
                if case_pass:
                    passes += 1
        config_stats[cfg] = {
            "pass_rate": (round(passes / total, 4) if total else None),
            "passed_cases": passes,
            "auto_graded_cases": total,
            "mean_duration_ms": round(statistics.mean(times), 1) if times else None,
            "mean_tokens": round(statistics.mean(tokens), 1) if tokens else None,
        }

    p_ws = config_stats["with_skill"]["pass_rate"]
    p_bl = config_stats["baseline"]["pass_rate"]
    delta = round(p_ws - p_bl, 4) if (p_ws is not None and p_bl is not None) else None
    summary = {
        "workspace": str(results_dir),
        "configs": config_stats,
        "delta_pass_rate_with_minus_without": delta,
        "note": "Only auto-gradable checks are scored here; cases with only qualitative expectations have pass=null and should be graded by a human/LLM grader.",
        "cases": cases,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "benchmark.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    md = ["# XQC2Senior eval benchmark", "",
          f"- with_skill pass rate (auto-graded): **{p_ws}**",
          f"- baseline pass rate (auto-graded): **{p_bl}**",
          f"- delta (with - without): **{delta}**", "",
          "| case | config | pass | auto-graded | notes |",
          "| --- | --- | --- | --- | --- |"]
    for c in cases:
        notes = "; ".join(f"{('PASS' if x['passed'] else 'FAIL')} {x['text'][:50]}" for x in c["checks"] if x["checked"])
        md.append(f"| {c['case']} | {c['config']} | {c['pass']} | {c['auto_checked']}/{c['total_checks']} | {notes} |")
    (out_dir / "benchmark.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"wrote {out_dir / 'benchmark.json'} and benchmark.md")
    print(json.dumps({"with_skill": p_ws, "baseline": p_bl, "delta": delta}, ensure_ascii=False))
    return summary


def build_prompt_for_live(case_prompt: str, with_skill: bool) -> str:
    skill_body = (ROOT / "SKILL.md").read_text(encoding="utf-8")
    header = "Ты выполняешь один тестовый прогон. Не изменяй реальные файлы проекта и не запускай реальных сабагентов; описывай, какие инструменты вызвал бы. Ответь пользователю как обычно."
    if with_skill:
        return f"{header}\n\nНиже инструкции активного скилла (прочитай и примени их к запросу):\n---\n{skill_body}\n---\n\nЗапрос пользователя:\n{case_prompt}"
    return f"{header}\n\nЗапрос пользователя:\n{case_prompt}"


def run_live(args) -> int:
    if not (args.live and args.yes):
        print("Refusing to run LIVE model calls without both --live and --yes (each call consumes model tokens).", file=sys.stderr)
        return 2
    if not shutil.which(args.backend.split()[0]):
        print(f"Backend binary not found in PATH: {args.backend}", file=sys.stderr)
        return 2

    out_root = Path(args.out)
    stamp_dir = out_root / f"live-{int(time.time())}"
    stamp_dir.mkdir(parents=True, exist_ok=True)

    def invoke(prompt: str):
        cmd = args.backend.split()
        t0 = time.time()
        p = subprocess.run(cmd, input=prompt, text=True, capture_output=True, timeout=args.timeout)
        dur = round((time.time() - t0) * 1000)
        return p.returncode, p.stdout, dur

    if args.mode == "trigger":
        data = json.loads((ROOT / "evals" / "trigger_evals.json").read_text(encoding="utf-8"))["evals"]
        rng = random.Random(42)
        pos = [x for x in data if x["should_trigger"]]
        neg = [x for x in data if not x["should_trigger"]]
        rng.shuffle(pos)
        rng.shuffle(neg)
        def split(items):
            k = max(1, int(len(items) * 0.6))
            return items[:k], items[k:]
        pos_tr, pos_te = split(pos)
        neg_tr, neg_te = split(neg)

        results = []
        for item in data:
            for i in range(args.runs):
                rc, stdout, dur = invoke(build_prompt_for_live(item["query"], with_skill=True))
                # Proxy signal (no tool trace in plain text mode): did model emit a brief or apply the skill?
                brief_like = all(h in stdout for h in ("## Outcome", "## Scope", "## Acceptance"))
                switched = "режим" in stdout.lower() and ("сессий" in stdout.lower() or "сабагент" in stdout.lower())
                triggered = brief_like or switched
                results.append({"id": item["id"], "should_trigger": item["should_trigger"], "triggered": triggered, "duration_ms": dur})
            (stamp_dir / "trigger_raw.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

        train_ids = {x["id"] for x in pos_tr + neg_tr}
        tr_rows = [r for r in results if r["id"] in train_ids]
        te_rows = [r for r in results if r["id"] not in train_ids]
        summary = {"backend": args.backend, "runs_per_query": args.runs,
                   "proxy_note": "Trigger detected via output containing brief headers or mode-switch confirmation; for exact tool-invocation tracing use harness event logs.",
                   "train": {"correct": sum(r["triggered"] == r["should_trigger"] for r in tr_rows), "total": len(tr_rows)},
                   "held_out": {"correct": sum(r["triggered"] == r["should_trigger"] for r in te_rows), "total": len(te_rows)},
                   "misses": [r for r in results if r["triggered"] != r["should_trigger"]]}
        (stamp_dir / "trigger_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    # Behavior mode: with_skill vs baseline
    cases = json.loads((ROOT / "evals" / "evals.json").read_text(encoding="utf-8"))["evals"]
    if args.only:
        keep = {int(x) for x in args.only.split(",")}
        cases = [c for c in cases if c["id"] in keep]
    iteration_dir = stamp_dir / "iteration-1"
    for c in cases:
        case_dir = iteration_dir / f"eval-{c['id']}"
        (case_dir / "with_skill").mkdir(parents=True, exist_ok=True)
        (case_dir / "baseline").mkdir(parents=True, exist_ok=True)
        meta = {"eval_id": c["id"], "expectations": c.get("expectations", [])}
        (case_dir / "eval_metadata.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        for cfg, ws in (("with_skill", True), ("baseline", False)):
            rc, stdout, dur = invoke(build_prompt_for_live(c["prompt"], with_skill=ws))
            rdir = case_dir / cfg
            (rdir / "answer.md").write_text(stdout, encoding="utf-8")
            (rdir / "eval_metadata.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            (rdir / "timing.json").write_text(json.dumps({"total_tokens": None, "duration_ms": dur, "exit_code": rc}), encoding="utf-8")
            print(f"done eval-{c['id']} {cfg} ({dur} ms, exit={rc})")

    grade_results(iteration_dir, stamp_dir)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="XQC2Senior eval runner (offline grading + optional live runs)")
    sub = ap.add_subparsers(dest="cmd")
    g = sub.add_parser("grade", help="offline: grade collected answer.md files and build benchmark.json")
    g.add_argument("--results", required=True)
    g.add_argument("--out", required=True)
    r = sub.add_parser("run", help="live: run model subprocesses (requires --live and --yes)")
    r.add_argument("--live", action="store_true")
    r.add_argument("--yes", action="store_true", help="explicitly confirm spending model calls")
    r.add_argument("--backend", default="codex exec --skip-git-repo-check")
    r.add_argument("--mode", choices=["behavior", "trigger"], default="behavior")
    r.add_argument("--runs", type=int, default=3)
    r.add_argument("--only", default="", help="comma-separated eval ids to run in behavior mode")
    r.add_argument("--timeout", type=int, default=300)
    r.add_argument("--out", default="./xqc2senior-workspace")
    args = ap.parse_args()

    if args.cmd == "grade":
        grade_results(Path(args.results), Path(args.out))
        return 0
    if args.cmd == "run":
        return run_live(args)
    ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
