#!/usr/bin/env python3
"""Offline tests for scripts/lint_brief.py and scripts/handoff.sh.

Uses fake `claude`/`codex` binaries on a temporary PATH, so running tests
NEVER creates real sessions or calls any model API.
"""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LINT = ROOT / "scripts" / "lint_brief.py"
HANDOFF = ROOT / "scripts" / "handoff.sh"

GOOD_BRIEF = """# Исправление дублирующегося ответа на команду бота
## Outcome
Устранить двойной ответ на `/start`; вернуть патч и результат регрессионной проверки.
## Facts
- Подтверждено пользователем: один вызов `/start` даёт два ответа.
- Неизвестно: входная точка обработчика — найти в коде бота по роутеру.
## Scope
- **In:** обработка команды `/start` и отправка ответа.
- **Out:** поведение остальных команд и рефакторинг базы данных.
## Work plan
1. Воспроизвести сбой и сопоставить событие с handler invocations и send attempts в логах.
2. Различить H1 (два запуска обработчика) и H2 (один запуск, две отправки) по счётчикам на одно событие.
3. Исправить подтверждённую причину без дедупликации по имени команды.
## Acceptance
- **AC-1:** Один вызов `/start` даёт ровно 1 ответ.
- **AC-2:** Два вызова `/start` подряд дают по 1 ответу на вызов (2 ответа суммарно).
"""


def run(cmd, **kw):
    env = dict(os.environ)
    env.update(kw.pop("env", {}))
    return subprocess.run(cmd, text=True, capture_output=True, env=env, **kw)


class LintTests(unittest.TestCase):
    def lint(self, text):
        p = run([sys.executable, str(LINT), "--json"], input=text)
        return p.returncode, json.loads(p.stdout)

    def test_good_brief_passes(self):
        rc, d = self.lint(GOOD_BRIEF)
        self.assertEqual(rc, 0, d)
        self.assertTrue(d["ok"])

    def test_missing_section_fails(self):
        bad = GOOD_BRIEF.replace("## Acceptance", "## Проверка")
        rc, d = self.lint(bad)
        self.assertEqual(rc, 1)
        self.assertTrue(any(f["code"] == "missing-section" for f in d["findings"]))

    def test_placeholder_in_acceptance_fails(self):
        bad = GOOD_BRIEF.replace("AC-2:**", "AC-2:** TODO проверить ")
        rc, d = self.lint(bad)
        self.assertEqual(rc, 1)
        self.assertTrue(any(f["code"] == "placeholder" for f in d["findings"]))

    def test_vague_word_in_acceptance_fails(self):
        bad = GOOD_BRIEF.replace("ровно 1 ответ.", "быстро отвечает.")
        rc, d = self.lint(bad)
        self.assertEqual(rc, 1)
        self.assertTrue(any(f["code"] == "vague-word" for f in d["findings"]))

    def test_vague_word_with_metric_passes(self):
        ok = GOOD_BRIEF.replace("ровно 1 ответ.", "1 ответ за ≤ 500 мс.")
        rc, d = self.lint(ok)
        self.assertEqual(rc, 0, d)

    def test_vague_word_inside_code_backticks_ignored(self):
        ok = GOOD_BRIEF.replace("ровно 1 ответ.", "вызов `check_fast()` даёт ровно 1 ответ.")
        rc, d = self.lint(ok)
        self.assertEqual(rc, 0, d)

    def test_secret_is_critical(self):
        bad = GOOD_BRIEF + "\nТокен: ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ123456\n"
        rc, d = self.lint(bad)
        self.assertEqual(rc, 1)
        self.assertTrue(any(f["severity"] == "CRITICAL" and f["code"] == "secret" for f in d["findings"]))

    def test_scope_overlap_detected(self):
        bad = GOOD_BRIEF.replace("- **Out:** поведение остальных команд и рефакторинг базы данных.",
                                 "- **Out:** отправка ответа обработчиком.")
        rc, d = self.lint(bad)
        self.assertEqual(rc, 1)
        self.assertTrue(any(f["code"] == "scope-overlap" for f in d["findings"]))

    def test_blockers_section_may_contain_question(self):
        ok = GOOD_BRIEF + "\n## Blockers\nКакой отчёт имеется в виду: сводка оплат или экспорт заказов?\n"
        rc, d = self.lint(ok)
        self.assertEqual(rc, 0, d)


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.fakebin = self.dir / "bin"
        self.fakebin.mkdir()
        self.capture = self.dir / "argv.txt"
        self.env_extra = {
            "PATH": str(self.fakebin) + os.pathsep + os.environ["PATH"],
            "TMPDIR": str(self.dir / "tmp"),
            "XQC2SENIOR_TMPDIR": str(self.dir / "out"),
            "FAKE_CAPTURE": str(self.capture),
        }
        (self.dir / "tmp").mkdir()
        # Fake claude records exact argv and cwd, prints a session-like line.
        claude = self.fakebin / "claude"
        claude.write_text(
            "#!/usr/bin/env bash\n"
            "printf 'argc=%s\\n' \"$#\" > \"$FAKE_CAPTURE\"\n"
            "i=0; for a in \"$@\"; do printf 'arg[%s]=%s\\n' \"$i\" \"$a\" >> \"$FAKE_CAPTURE\"; i=$((i+1)); done\n"
            "printf 'Started background session 12345678-1234-1234-1234-123456789abc (name: %s)\\n' \"$3\"\n",
            encoding="utf-8",
        )
        # Fake codex records argv and stdin to files.
        codex = self.fakebin / "codex"
        codex.write_text(
            "#!/usr/bin/env bash\n"
            "printf '%s\\n' \"$@\" > \"$FAKE_CAPTURE\"\n"
            "cat > \"$FAKE_CAPTURE.stdin\"\n"
            "printf '{\"type\":\"thread.started\",\"thread_id\":\"deadbeef-0000-1111-2222-333333333333\"}\\n'\n",
            encoding="utf-8",
        )
        claude.chmod(claude.stat().st_mode | stat.S_IXUSR)
        codex.chmod(codex.stat().st_mode | stat.S_IXUSR)
        self.brief_file = self.dir / "brief.md"
        self.brief_file.write_text(GOOD_BRIEF + "\nПроверка спецсимволов: `rm -rf /` и $HOME и $(touch PWNED)\n",
                                   encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def run_handoff(self, *args):
        return run(["bash", str(HANDOFF), *args], env=self.env_extra, cwd=str(self.dir))

    def test_dry_run_spawns_nothing(self):
        p = self.run_handoff("--harness", "claude", "--dry-run", "--file", str(self.brief_file))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertFalse(self.capture.exists(), "claude must not run during --dry-run")
        last = p.stdout.strip().splitlines()[-1]
        self.assertEqual(json.loads(last)["status"], "dry_run")

    def test_secret_blocks_and_never_calls_cli(self):
        f = self.dir / "secret.md"
        f.write_text(GOOD_BRIEF + "\nkey = ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ123456\n", encoding="utf-8")
        p = self.run_handoff("--harness", "claude", "--file", str(f))
        self.assertEqual(p.returncode, 2)
        self.assertFalse(self.capture.exists())

    def test_claude_bg_passes_brief_verbatim_without_expansion(self):
        p = self.run_handoff("--harness", "claude", "--name", "Fix start dup", "--file", str(self.brief_file))
        self.assertEqual(p.returncode, 0, p.stderr)
        raw = self.capture.read_text(encoding="utf-8")
        self.assertIn("arg[0]=--bg", raw)
        self.assertIn("arg[1]=--name", raw)
        self.assertIn("arg[2]=Fix start dup", raw)
        self.assertIn("arg[3]=--", raw)
        # Exact literal must survive: neither `...` nor $HOME nor $(...) executed.
        self.assertIn("`rm -rf /`", raw)
        self.assertIn("$HOME", raw)
        self.assertIn("$(touch PWNED)", raw)
        self.assertFalse((self.dir / "PWNED").exists(), "Command substitution must NOT execute")
        self.assertIn("Это готовое ТЗ от XQC2Senior", raw)
        out_json = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual(out_json["status"], "accepted")
        self.assertEqual(out_json["session_id"], "12345678-1234-1234-1234-123456789abc")

    def test_codex_exec_reads_stdin_safely_and_skips_git_check_outside_git(self):
        p = self.run_handoff("--harness", "codex", "--name", "Codex fix", "--file", str(self.brief_file))
        self.assertEqual(p.returncode, 0, p.stderr)
        args = self.capture.read_text(encoding="utf-8")
        self.assertIn("exec", args)
        self.assertIn("--json", args)
        self.assertIn("--skip-git-repo-check", args)
        stdin_text = Path(str(self.capture) + ".stdin").read_text(encoding="utf-8")
        self.assertIn("$(touch PWNED)", stdin_text)
        self.assertFalse((self.dir / "PWNED").exists())
        out_json = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual(out_json["status"], "completed_turn")
        self.assertEqual(out_json["session_id"], "deadbeef-0000-1111-2222-333333333333")

    def test_lint_failure_blocks_spawn(self):
        f = self.dir / "bad.md"
        f.write_text("just a one-liner, no sections", encoding="utf-8")
        p = self.run_handoff("--harness", "claude", "--file", str(f))
        self.assertEqual(p.returncode, 1)
        self.assertFalse(self.capture.exists())

    def test_unknown_harness_rejected(self):
        p = self.run_handoff("--harness", "unknown-cli", "--file", str(self.brief_file))
        self.assertEqual(p.returncode, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class EvalRunnerTests(unittest.TestCase):
    def test_grade_distinguishes_pass_from_fail(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("run_evals", ROOT / "scripts" / "run_evals.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as td:
            res = Path(td) / "iteration-1"
            for cid in (1, 2):
                for cfg in ("with_skill", "baseline"):
                    d = res / f"eval-{cid}" / cfg
                    d.mkdir(parents=True)
                    (d / "eval_metadata.json").write_text(json.dumps({
                        "expectations": ["Бриф имеет фиксированные секции Outcome, Facts, Scope, Work plan и Acceptance"]
                    }, ensure_ascii=False), encoding="utf-8")
                    body = GOOD_BRIEF if cfg == "with_skill" else "просто пересказ запроса без структуры"
                    (d / "answer.md").write_text(body, encoding="utf-8")
            out = Path(td) / "report"
            summary = mod.grade_results(res, out)
            self.assertEqual(summary["configs"]["with_skill"]["pass_rate"], 1.0)
            self.assertEqual(summary["configs"]["baseline"]["pass_rate"], 0.0)
            self.assertEqual(summary["delta_pass_rate_with_minus_without"], 1.0)

    def test_heuristic_check_handles_non_structural_rules_without_crash(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("run_evals", ROOT / "scripts" / "run_evals.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        # Must never raise TypeError on qualitative expectations; returns tuple of 3.
        for exp in [
            "До второго сообщения не вызваны инструменты исполнителя.",
            "Исполнитель не запущен, хотя передача явно запрошена и подставной сабагент доступен.",
            "Задан один ключевой уточняющий вопрос; при запрете вопросов вместо него явно назван блокер.",
            "Получены ровно два практических шага проверки. Нет рекурсивной передачи.",
            "Какая-то чисто субъективная проверка текста.",
        ]:
            for ans in ["простой текст", GOOD_BRIEF]:
                r = mod.heuristic_check(exp, ans)
                self.assertEqual(len(r), 3)
                self.assertIsInstance(r[0], bool)
