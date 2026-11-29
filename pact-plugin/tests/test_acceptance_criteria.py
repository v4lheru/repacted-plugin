"""
Executable acceptance criteria.

  1. AC ids (`AC-1`..`AC-9999`, ASCII only) are refs of their own: a coder's work task names the ones
     it owns in metadata.refs, the HANDOFF disposes of each in handoff.refs, and `done` must cite a
     recorded run (a tcount log stem). They never reach the task-log bridge (T- refs only).
  2. `repact accept` refuses a HANDOFF that leaves a pinned AC undisposed or closes one with a run
     that does not pass the pinned command (shared/ops/accept.py ac_problems, tests/test_ops_flow.py);
     the judging itself (acceptance.judge, same test selection) is tested here.
  3. `repact inspect --acceptance <acceptance.md>` prints each AC with its latest run: the HANDOFF's cited
     run binds it; the command-token match is display only; no match reads `none` with the reason.
Everything runs in temp dirs through the World of the bridge tests.
"""
from __future__ import annotations

import json
import os
import subprocess

import pytest

from project_tasks_support import PLUGIN_ROOT, load
from test_project_tasks_bridge import TASK_B, TEAM, World

RULES = PLUGIN_ROOT / "hooks" / "shared" / "ref_dispositions.py"
ACCEPT = PLUGIN_ROOT / "bin" / "repact"
GREEN = "2026-10-18T120000Z-4812"
RED = "2026-10-18T110000Z-4811"
HANDOFF = {"rev": 1, "amendments": {}, "produced": ["x"], "decisions": [], "uncertainty": [],
           "integration": [], "open_questions": []}


@pytest.fixture()
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


@pytest.fixture()
def rules():
    return load("ref_dispositions_ac_under_test", RULES)


def plant(world, stem, passed, failed, cmd="tcount pytest -q tests/test_a.py", ts="2026-10-18T12:00:00+00:00",
          cwd=None):
    """One hook row for a tcount run with log `<stem>-pytest.log`, run in the world's repo."""
    runs = world.data / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    row = {"v": 1, "ts": ts, "team": TEAM, "task_id": TASK_B, "cwd": cwd or str(world.repo), "cmd": cmd,
           "runner": "pytest", "count_parsed": True, "log_path": str(runs / f"{stem}-pytest.log"),
           "collected": passed + failed, "passed": passed, "failed": failed, "errors": 0, "skipped": 0,
           "exit_code": 1 if failed else 0, "source": "hook"}
    with open(runs / "ledger.jsonl", "a") as handle:
        handle.write(json.dumps(row) + "\n")


# ---------------------------------------------------------------------------------------------
# 1. the AC grammar
# ---------------------------------------------------------------------------------------------

class TestGrammar:
    def test_an_ac_id_is_ascii_ac_dash_one_to_four_digits_without_a_leading_zero(self, rules):
        assert all(rules.is_ac(ok) for ok in ("AC-1", "AC-12", "AC-9999"))
        odd = ["AC-0", "AC-01", "AC-10000", "AC-" + "9" * 5000, "ac-1", "AC1", "AC-1 ", "AC-1\n", "",
               "ＡＣ-1", "AC-１", "АС-1", "AC-٣", "AC-1​", None, 3, ["AC-1"]]
        assert not any(rules.is_ac(bad) for bad in odd)

    def test_acs_are_carried_by_metadata_refs_and_never_reach_the_t_ref_readers(self, rules):
        metadata = {"refs": ["AC-2", "T-0123abcd", "AC-2", "AC-0", None, "AC-3"]}
        assert rules.metadata_acs(metadata) == ["AC-2", "AC-3"]
        assert rules.metadata_refs(metadata) == ["T-0123abcd"]
        handoff = {"refs": {"AC-2": f"done: {GREEN}", "T-0123abcd": "done"}}
        assert rules.dispositions(handoff) == {"T-0123abcd": "done"}   # the bridge never sees an AC
        assert rules.ac_dispositions(handoff) == {"AC-2": f"done: {GREEN}"}
        assert rules.malformed(handoff) == []


# ---------------------------------------------------------------------------------------------
# 2. the gate
# ---------------------------------------------------------------------------------------------


# ---------------------------------------------------------------------------------------------
# 3. repact inspect --acceptance
# ---------------------------------------------------------------------------------------------

def accept(world, *args):
    env = {**os.environ, "CLAUDE_PLUGIN_DATA": str(world.data), "CLAUDE_CONFIG_DIR": str(world.home)}
    verb, path, *rest = args                     # check|pin <file> [...] -> repact inspect --acceptance
    argv = ["inspect", "--acceptance", path, *rest] + (["--pin"] if verb == "pin" else [])
    return subprocess.run(["bash", str(ACCEPT), *argv], capture_output=True, text=True,
                          env=env, cwd=str(world.repo), timeout=60)


def criteria(world, text):
    path = world.repo / "docs" / "feat" / "acceptance.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return str(path)


class TestCheck:
    TEXT = ("# Acceptance: feat\n\n"
            "- AC-1: the parser rejects a bad id. `pytest -q tests/test_a.py`\n"
            "- AC-2: the writer keeps order. `pytest -q tests/test_b.py::test_order`\n"
            "- AC-3: the docs say so. `repact-docs-gen --check`\n"
            "- AC-4: nothing ran yet. `pytest -q tests/test_c.py`\n")

    def lines(self, result):
        return {line.split()[0]: line for line in result.stdout.splitlines() if line.startswith("AC-")}

    def test_each_ac_reads_green_red_or_none_by_its_command(self, world):
        plant(world, RED, 3, 2, ts="2026-10-18T11:00:00+00:00")
        plant(world, GREEN, 5, 0)
        plant(world, "2026-10-18T120500Z-4813", 1, 1, cmd="nice -n 19 tcount pytest -q tests/test_b.py::test_order")
        result = accept(world, "check", criteria(world, self.TEXT))
        rows = self.lines(result)
        assert result.returncode == 1, result.stdout + result.stderr
        assert " green " in rows["AC-1"] and GREEN in rows["AC-1"] and "red-first: yes" in rows["AC-1"]
        assert " red " in rows["AC-2"]
        assert " none " in rows["AC-3"] and "repact-docs-gen --check" in rows["AC-3"]
        assert " none " in rows["AC-4"] and "tests/test_c.py" in rows["AC-4"]

    def test_the_handoffs_cited_run_binds_the_ac_over_the_command_match(self, world):
        plant(world, RED, 3, 2, ts="2026-10-18T11:00:00+00:00")
        plant(world, GREEN, 5, 0)
        world.task(status="in_progress", refs=["AC-1"],
                   handoff={**HANDOFF, "refs": {"AC-1": f"done: {RED}"}})
        result = accept(world, "check", criteria(world, self.TEXT), "--team", TEAM, "--task", TASK_B)
        row = self.lines(result)["AC-1"]
        assert " red " in row and RED in row and f"#{TASK_B}" in row


# ---------------------------------------------------------------------------------------------
# 4. a done AC is bound to its criterion, refs cannot be shed, and an
#    AC-like ref that is not an AC id is named
# ---------------------------------------------------------------------------------------------

CLAIM = "2026-10-18T11:30:00+00:00"
BOUND_TEXT = ("- AC-1: the parser rejects a bad id. `pytest -q tests/test_a.py`\n"
              "- AC-2: the docs say so. `repact-docs-gen --check`\n")


def claimed(world, refs, acceptance=None, claim=CLAIM, **metadata):
    """A work task carrying `refs`, blocked by a task last written at `claim` (its claim time)."""
    import datetime
    if acceptance is not None:
        metadata["acceptance"] = acceptance
    body = world.task(status="in_progress", refs=refs, **metadata)
    if claim:
        teach = world.home / "tasks" / TEAM / "6.json"
        teach.write_text(json.dumps({"id": "6", "subject": "teachback", "status": "completed", "blockedBy": [],
                                     "blocks": [TASK_B], "metadata": {}}))
        stamp = datetime.datetime.fromisoformat(claim).timestamp()
        os.utime(teach, (stamp, stamp))
        body["blockedBy"] = ["6"]
        (world.home / "tasks" / TEAM / f"{TASK_B}.json").write_text(json.dumps(body))
    return body


class TestOptionValues:
    """A target named only as the value of --deselect, --ignore, --ignore-glob, -k or
    --exclude is not run, in the `--opt value` and the `--opt=value` form; and an option the AC's
    command carries must be in the run too (exact selection)."""

    @pytest.mark.parametrize("trick", ["--deselect tests/test_a.py",])
    def test_a_target_named_only_as_an_option_value_does_not_close_the_ac(self, trick, tmp_path):
        why = TestSelection.judged("pytest -q tests/test_a.py", f"tcount pytest -q tests/test_trivial.py {trick}",
                                   tmp_path)
        assert "does not run the AC command `pytest -q tests/test_a.py`" in why, why

    @pytest.mark.parametrize("ran, closes", [("tests/test_a.py --ignore=tests/test_slow.py", True),])
    def test_an_option_in_the_ac_command_must_be_in_the_run(self, ran, closes, tmp_path):
        why = TestSelection.judged("pytest -q tests/test_a.py --ignore tests/test_slow.py",
                                   f"tcount pytest -q {ran}", tmp_path)
        assert (why == "") is closes, why


PIN = {"AC-1": "pytest -q tests/test_a.py", "AC-2": "repact-docs-gen --check"}


class TestPin:
    """The lead pins each AC's command in metadata.acceptance_pin at dispatch; a
    coder who rewrites the acceptance file in its own checkout cannot move the binding."""

    def test_repact_accept_pin_prints_the_map_and_check_shows_a_mismatch(self, world):
        path = criteria(world, BOUND_TEXT)
        result = accept(world, "pin", path)
        assert result.returncode == 0 and json.loads(result.stdout) == PIN, result.stdout + result.stderr
        plant(world, GREEN, 5, 0, cmd="tcount pytest -q tests/test_trivial.py")
        criteria(world, BOUND_TEXT.replace("tests/test_a.py", "tests/test_trivial.py"))
        claimed(world, ["AC-1"], acceptance="docs/feat/acceptance.md", acceptance_pin=PIN,
                handoff={**HANDOFF, "refs": {"AC-1": f"done: {GREEN}"}})
        result = accept(world, "check", path, "--team", TEAM, "--task", TASK_B)
        row = [line for line in result.stdout.splitlines() if line.startswith("AC-1")][0]
        assert result.returncode == 1 and " red " in row and "the lead's pin says" in row, result.stdout


class TestSelection:
    """A run closes an AC only when it selects the same tests as the AC's command: the
    same runner, targets and selection options (-k, -m, --deselect, -c ...), compared exactly once
    the wrappers (tcount, nice, uv run, python -m) and the output-only options are set aside."""

    @staticmethod
    def judged(pinned, ran, tmp_path):
        from shared import acceptance as AC
        root = os.path.realpath(tmp_path)
        record = {"v": 1, "ts": "2026-10-18T12:00:00+00:00", "cwd": root, "run_cwd": root, "cmd": ran,
                  "run_cmd": ran, "runner": "pytest", "count_parsed": True,
                  "log_path": os.path.join(root, f"{GREEN}-pytest.log"), "collected": 1, "passed": 1,
                  "failed": 0, "errors": 0, "skipped": 0, "exit_code": 0, "source": "hook"}
        return AC.judge([GREEN], [record], pinned, root, 0.0)[1]

    def test_a_run_with_another_k_expression_does_not_close_the_ac(self, tmp_path):
        why = self.judged("pytest -q tests/test_auth.py -k expired_token",
                          "pytest -q tests/test_auth.py -k smoke", tmp_path)
        assert "does not run" in why and "expired_token" in why

    @staticmethod
    def selection_of(command):
        from shared import acceptance as AC
        return AC.selection(command)

    @pytest.mark.parametrize("command", [
        "FOO=1 pytest tests/test_auth.py",
        "FOO=1 BAR=2 tcount pytest tests/test_auth.py",
        "FOO=1 env BAR=2 nice -n 5 pytest tests/test_auth.py",
        "pytest -p no:cacheprovider tests/test_auth.py",
        "pytest -pno:cacheprovider tests/test_auth.py",
        "pytest --junitxml=report.xml tests/test_auth.py",
        "pytest --junitxml report.xml tests/test_auth.py",
        "pytest --junit-xml=report.xml tests/test_auth.py",
        "pytest --junit-xml report.xml tests/test_auth.py",
        "pytest -q -v -x --maxfail=2 tests/test_auth.py",
        "env FOO=1 nice -n 19 python3 -m pytest -q -p no:cacheprovider --junitxml=out.xml tests/test_auth.py",
    ])
    def test_wrapper_forms_that_change_nothing_read_as_the_plain_command(self, command):
        assert self.selection_of(command) == ("pytest", [], ["tests/test_auth.py"])

    def test_a_leading_assignment_before_python_m_unittest_reads_as_the_plain_command(self):
        assert self.selection_of("FOO=1 python3 -m unittest tests/test_a.py") == \
            ("unittest", [], ["tests/test_a.py"])

    @pytest.mark.parametrize("plain_npx_command, no_install_npx_command", [
        ("npx vitest run src/a.test.ts", "npx --no-install vitest run src/a.test.ts"),
        ("npx jest src/a.test.ts", "npx --no-install jest src/a.test.ts"),
    ])
    def test_npx_no_install_reads_as_plain_npx(self, plain_npx_command, no_install_npx_command):
        assert self.selection_of(plain_npx_command) is not None
        assert self.selection_of(no_install_npx_command) == self.selection_of(plain_npx_command)

    @pytest.mark.parametrize("command, narrowing_options", [
        ("FOO=1 pytest -k smoke tests/test_auth.py", [("-k", "smoke")]),
        ("pytest -p no:cacheprovider -m slow tests/test_auth.py", [("-m", "slow")]),
        ("pytest --deselect tests/test_auth.py::test_a tests/test_auth.py",
         [("--deselect", "tests/test_auth.py::test_a")]),
        ("pytest --lf --junitxml=report.xml tests/test_auth.py", [("--lf", "")]),
        ("pytest -p no:randomly tests/test_auth.py", [("-p", "no:randomly")]),
    ])
    def test_options_that_narrow_or_reorder_the_run_are_kept_beside_the_forms_that_count(
            self, command, narrowing_options):
        assert self.selection_of(command) == ("pytest", narrowing_options, ["tests/test_auth.py"])

    @pytest.mark.parametrize("command", [
        "PYTEST_ADDOPTS=-kx pytest tests/test_auth.py",
        "FOO=1 PYTHONPATH=elsewhere pytest tests/test_auth.py",
        "PYTHONPATH=x python3 -m unittest tests/test_a.py",
    ])
    def test_a_leading_assignment_of_a_selecting_variable_stays_unreadable(self, command):
        assert self.selection_of(command) is None

    @pytest.mark.parametrize("ran", [
        "FOO=1 pytest -q -p no:cacheprovider --junitxml=report.xml tests/test_auth.py",
        "env CI=1 nice -n 19 pytest -v tests/test_auth.py",
    ])
    def test_a_run_in_a_counting_wrapper_form_closes_the_plain_ac(self, ran, tmp_path):
        assert self.judged("pytest -q tests/test_auth.py", ran, tmp_path) == ""

    @pytest.mark.parametrize("command, options_pytest_applies", [
        ("pytest -q -k fast -k slow tests/test_x.py", [("-k", "slow")]),
        ("pytest -q -k slow -k fast tests/test_x.py", [("-k", "fast")]),
        ("pytest -m unit -m integration tests/test_x.py", [("-m", "integration")]),
        ("pytest -k fast -m unit -k slow tests/test_x.py", [("-k", "slow"), ("-m", "unit")]),
        ("pytest --deselect tests/test_x.py::a --deselect tests/test_x.py::b tests/test_x.py",
         [("--deselect", "tests/test_x.py::a"), ("--deselect", "tests/test_x.py::b")]),
    ])
    def test_a_repeated_k_or_m_keeps_only_the_last_value_as_pytest_does(self, command, options_pytest_applies):
        assert self.selection_of(command) == ("pytest", options_pytest_applies, ["tests/test_x.py"])

    @pytest.mark.parametrize("pinned, ran, closes", [
        ("pytest -q -k fast -k slow tests/test_x.py", "pytest -q -k slow -k fast tests/test_x.py", False),
        ("pytest -q -m unit -m slow tests/test_x.py", "pytest -q -m slow -m unit tests/test_x.py", False),
        ("pytest -q -k slow tests/test_x.py", "pytest -q -k fast -k slow tests/test_x.py", True),
    ])
    def test_swapped_k_or_m_values_are_another_selection(self, pinned, ran, closes, tmp_path):
        why = self.judged(pinned, ran, tmp_path)
        assert (why == "") is closes, why




class TestUnittestSelection:
    """`python -m unittest` reads as runner `unittest` with its targets and selecting options, python
    bare, versioned or by path and behind the wrappers; a bare `unittest` is no command. A selection
    stays exact: another file, another selecting option or pytest of the same file is another
    selection."""

    @staticmethod
    def picked(command):
        from shared import acceptance as AC
        return AC.selection(command)

    @pytest.mark.parametrize("command", [
        "python3 -m unittest scripts/tests/test_core_ui_kit_spec.py",
        "python -m unittest scripts/tests/test_core_ui_kit_spec.py",
        "python3.12 -m unittest scripts/tests/test_core_ui_kit_spec.py",
        "/usr/bin/python3 -m unittest scripts/tests/test_core_ui_kit_spec.py",
        "tcount python3 -m unittest scripts/tests/test_core_ui_kit_spec.py",
        "/opt/x/bin/tcount nice -n 19 python3 -m unittest -v scripts/tests/test_core_ui_kit_spec.py",
        "uv run python -m unittest --buffer scripts/tests/test_core_ui_kit_spec.py --locals",
        "python3 -m unittest -vbf scripts/tests/test_core_ui_kit_spec.py --durations 5",
    ])
    def test_python_m_unittest_reads_as_a_unittest_selection(self, command):
        assert self.picked(command) == ("unittest", [], ["scripts/tests/test_core_ui_kit_spec.py"])

    def test_dotted_module_targets_and_selecting_options_are_kept(self):
        assert self.picked("python3 -m unittest -k parse -q tests.test_a tests.test_b.Case") == \
            ("unittest", [("-k", "parse")], ["tests.test_a", "tests.test_b.Case"])

    @pytest.mark.parametrize("command, options", [
        ("python3 -m unittest discover -s tests -p 'test_*.py'",
         [("--pattern", "test_*.py"), ("--start-directory", "tests")]),
        ("python3 -m unittest discover --start-directory=tests --pattern test_*.py -t .",
         [("--pattern", "test_*.py"), ("--start-directory", "tests"), ("--top-level-directory", ".")]),
        ("python3 -m unittest discover -vstests", [("--start-directory", "tests")]),
        ("python3 -m unittest discover --start=tests", [("--start-directory", "tests")]),
        ("python3 -m unittest discover", []),
        ("python3 -m unittest DISCOVER -s tests", [("--start-directory", "tests")]),
        # Fix review-fix #4 F1: discover's positionals are start, pattern and top, in that order, the
        # same options as -s, -p and -t (the reviewer's command strings).
        ("python3 -m unittest discover tests 'test_*.py'", [("--pattern", "test_*.py"), ("--start-directory", "tests")]),
        ("python3 -m unittest discover tests test_trivial.py",
         [("--pattern", "test_trivial.py"), ("--start-directory", "tests")]),
        ("python3 -m unittest discover . test_trivial.py", [("--pattern", "test_trivial.py"), ("--start-directory", ".")]),
        ("python -m unittest discover tests nomatch_*.py", [("--pattern", "nomatch_*.py"), ("--start-directory", "tests")]),
        ("python3 -m unittest discover -v tests 'test_*.py' .",
         [("--pattern", "test_*.py"), ("--start-directory", "tests"), ("--top-level-directory", ".")]),
        ("python3 -m unittest discover -- tests", [("--start-directory", "tests")]),
    ])
    def test_discover_options_are_read_the_way_unittest_reads_them(self, command, options):
        """Discovery is a mode, ("discover", "") among the options, never a target: no word of a
        discover run is a module or file target."""
        assert self.picked(command) == ("unittest", sorted(options + [("discover", "")]), [])

    @pytest.mark.parametrize("command, options_unittest_applies", [
        ("python -m unittest discover -s tests -p test_smoke.py -p test_full.py",
         [("--pattern", "test_full.py"), ("--start-directory", "tests")]),
        ("python -m unittest discover -s tests -p test_full.py -p test_smoke.py",
         [("--pattern", "test_smoke.py"), ("--start-directory", "tests")]),
        ("python -m unittest discover -s other -s tests", [("--start-directory", "tests")]),
        ("python -m unittest discover -t other --top-level-directory .", [("--top-level-directory", ".")]),
        ("python -m unittest discover tests test_a.py -p test_b.py",
         [("--pattern", "test_b.py"), ("--start-directory", "tests")]),
        ("python -m unittest discover -p test_b.py tests test_a.py",
         [("--pattern", "test_a.py"), ("--start-directory", "tests")]),
        ("python -m unittest discover -s other tests", [("--start-directory", "tests")]),
    ])
    def test_discover_keeps_only_the_last_start_pattern_and_top_in_word_order(self, command,
                                                                              options_unittest_applies):
        """unittest's discover parser stores -s, -p and -t and their positionals in one place each, so
        the word given last wins (checked against unittest.main's parser on Python 3.9)."""
        assert self.picked(command) == ("unittest", sorted(options_unittest_applies + [("discover", "")]), [])

    def test_a_repeated_unittest_k_keeps_every_value_since_unittest_adds_them(self):
        assert self.picked("python3 -m unittest -k slow -k fast tests.test_a") == \
            ("unittest", [("-k", "fast"), ("-k", "slow")], ["tests.test_a"])

    @pytest.mark.parametrize("pinned, ran, closes", [
        ("python -m unittest discover -s tests -p test_smoke.py -p test_full.py",
         "python -m unittest discover -s tests -p test_full.py -p test_smoke.py", False),
        ("python -m unittest discover -s tests -p test_full.py",
         "python -m unittest discover -s tests -p test_smoke.py -p test_full.py", True),
    ])
    def test_swapped_discover_patterns_are_another_selection(self, pinned, ran, closes, tmp_path):
        why = TestSelection.judged(pinned, ran, tmp_path)
        assert (why == "") is closes, why

    @pytest.mark.parametrize("command, options, targets", [
        # Fix review-fix #4 F1/F3: `discover` is the mode only as the first word after `-m unittest`.
        ("python -m unittest tests discover", [], ["tests", "discover"]),
        ("python -m unittest -v discover -s tests", [("-s", "")], ["discover", "tests"]),
        ("python3 -m unittest -p x tests.test_a", [("-p", "")], ["x", "tests.test_a"]),
    ])
    def test_discover_after_another_word_is_a_module_target(self, command, options, targets):
        assert self.picked(command) == ("unittest", options, targets)

    @pytest.mark.parametrize("command", [
        "unittest scripts/tests/test_a.py",
        "tcount unittest scripts/tests/test_a.py",
        "env PYTHONPATH=/elsewhere python3 -m unittest scripts/tests/test_a.py",
        "PYTHONPATH=/elsewhere python3 -m unittest scripts/tests/test_a.py",
        "uv run --directory /elsewhere python -m unittest scripts/tests/test_a.py",
        "python3 -I -m unittest scripts/tests/test_a.py",
        # Fix review-fix #4 F4: PYTHONSAFEPATH drops the run's directory from sys.path.
        "env PYTHONSAFEPATH=1 python -m unittest tests.test_a",
        "env PYTHONSAFEPATH=1 python3 -m unittest scripts/tests/test_a.py",
    ])
    def test_bare_unittest_and_wrappers_that_change_what_runs_stay_unreadable(self, command):
        assert self.picked(command) is None

    @pytest.mark.parametrize("pinned, ran, closes", [
        ("python3 -m unittest scripts/tests/test_a.py", "tcount python3 -m unittest -v scripts/tests/test_a.py", True),
        ("python3 -m unittest scripts/tests/test_a.py", "python3 -m unittest scripts/tests/test_b.py", False),
        ("python3 -m unittest scripts/tests/test_a.py", "pytest scripts/tests/test_a.py", False),
        ("pytest scripts/tests/test_a.py", "python3 -m pytest scripts/tests/test_a.py", True),
        ("pytest scripts/tests/test_a.py", "python3 -m unittest scripts/tests/test_a.py", False),
        ("python3 -m unittest scripts/tests/test_a.py", "python3 -m unittest -k parse scripts/tests/test_a.py", False),
        ("python3 -m unittest discover -s tests", "python3 -m unittest discover -s other", False),
        # Fix review-fix #4 F3: `tests discover` loads two modules, it is no discovery.
        ("python -m unittest discover tests", "python -m unittest tests discover", False),
        ("python -m unittest discover tests", "python -m unittest discover --start-directory tests", True),
        ("python -m unittest discover tests", "python -m unittest discover tests -p 'test*.py'", False),
        ("python -m unittest discover", "python -m unittest -v discover", False),
        ("python3 -m unittest tests.test_a", "env PYTHONSAFEPATH=1 python3 -m unittest tests.test_a", False),
    ])
    def test_unittest_selections_compare_exactly(self, pinned, ran, closes, tmp_path):
        why = TestSelection.judged(pinned, ran, tmp_path)
        assert (why == "") is closes, why
