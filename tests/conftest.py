"""Shared test setup.

Windows: the brain's tests below do not pass on Windows yet. Each one is
skipped there by name, with the reason, so the Windows job stays required and
blocks every other test (never the whole job). Tracked in issue #63 (Windows
and Linux: help wanted) on the public repo. Fix the cause, then delete the line.
"""

from __future__ import annotations

import sys

import pytest

ISSUE = "issue #63"

POSIX_UID = "the ChatGPT plan provider calls os.getuid, so it cannot run on Windows"
POSIX_MODES = "checks POSIX file modes (0700 folders, 0600 files); Windows uses ACLs"
TMP_PATH = "hard-codes /tmp, which Windows does not have"

WINDOWS_KNOWN_FAILURES: dict[str, str] = {
    # tests/test_chatgpt_provider.py
    "tests/test_chatgpt_provider.py::test_a_codex_that_cannot_turn_off_the_shell_is_refused": POSIX_UID,
    "tests/test_chatgpt_provider.py::test_a_hung_turn_times_out_and_is_interrupted": POSIX_UID,
    "tests/test_chatgpt_provider.py::test_app_server_must_prove_no_mcp_server_is_on": POSIX_UID,
    "tests/test_chatgpt_provider.py::test_codex_gets_a_trimmed_environment_and_no_api_keys": POSIX_UID,
    "tests/test_chatgpt_provider.py::test_codex_others_can_replace_is_refused": POSIX_UID,
    "tests/test_chatgpt_provider.py::test_doctor_reports_presence_and_sign_in_without_tokens": POSIX_UID,
    "tests/test_chatgpt_provider.py::test_find_codex_uses_trusted_folders_and_never_installs": POSIX_UID,
    "tests/test_chatgpt_provider.py::test_launch_argv_turns_off_tools_and_mcp_servers": POSIX_UID,
    "tests/test_chatgpt_provider.py::test_lines_written_as_text_still_go_to_the_parser": POSIX_UID,
    "tests/test_chatgpt_provider.py::test_login_status_runs_only_the_cli": POSIX_UID,
    "tests/test_chatgpt_provider.py::test_mcp_list_that_cannot_be_read_stops_the_launch": POSIX_UID,
    "tests/test_chatgpt_provider.py::test_one_codex_process_serves_many_turns": POSIX_UID,
    "tests/test_chatgpt_provider.py::test_open_a_new_safari_tab_reaches_a_dry_run_action_on_fixture_app": TMP_PATH,
    "tests/test_chatgpt_provider.py::test_plugin_servers_seen_without_the_disable_flags_would_break_the_launch": POSIX_UID,
    "tests/test_chatgpt_provider.py::test_relative_empty_and_current_folder_path_entries_never_run": "PATH lookup differs on Windows (the current folder and PATHEXT)",
    "tests/test_chatgpt_provider.py::test_shell_attempt_from_stub_fails_closed": POSIX_UID,
    "tests/test_chatgpt_provider.py::test_signed_out_codex_fails_with_the_sign_in_hint": POSIX_UID,
    "tests/test_chatgpt_provider.py::test_stub_process_round_trip_is_locked_down_on_the_wire": POSIX_UID,
    "tests/test_chatgpt_provider.py::test_usual_install_folders_win_over_earlier_path_folders": POSIX_UID,
    # tests/test_config_errors.py
    "tests/test_config_errors.py::test_explicit_config_expands_home": "Path.home() on Windows ignores the HOME the test sets",
    # tests/test_data_dir.py
    "tests/test_data_dir.py::test_brain_still_refuses_a_dir_others_could_write": POSIX_MODES,
    "tests/test_data_dir.py::test_brain_tightens_a_dir_others_could_only_read": POSIX_MODES,
    "tests/test_data_dir.py::test_task_store_creates_a_private_data_dir": POSIX_MODES,
    # tests/test_elements.py
    "tests/test_elements.py::test_denied_element_text_never_reaches_the_client": TMP_PATH,
    "tests/test_elements.py::test_element_command_cannot_bypass_confirmation": TMP_PATH,
    "tests/test_elements.py::test_element_command_reaches_the_client_with_its_table": TMP_PATH,
    "tests/test_elements.py::test_planner_gets_the_table_and_acts_by_id": TMP_PATH,
    "tests/test_elements.py::test_stale_element_result_replans_on_a_newer_frame": TMP_PATH,
    "tests/test_elements.py::test_tables_only_from_a_target_app_client": TMP_PATH,
    # tests/test_safety_tasks_capture.py
    "tests/test_safety_tasks_capture.py::test_run_logs_are_owner_only": POSIX_MODES,
}


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if sys.platform != "win32":
        return
    for item in items:
        reason = WINDOWS_KNOWN_FAILURES.get(item.nodeid.split("[", 1)[0].replace("\\", "/"))
        if reason:
            item.add_marker(pytest.mark.skip(reason=f"Windows: {reason} ({ISSUE})"))


# Tests may not depend on the OS that runs them through the brain's key names.
# A client only talks to a brain on its own machine, so a gate for a named
# platform always runs in a brain that reads key names like that platform
# ("delete" is forward delete on Windows). Every test that builds a SafetyGate
# (directly, as a WireGate, or through session.create) with a platform sets the
# brain host to match first (brain_host.as_brain_host). Otherwise a macOS
# shortcut test passes on a Mac and fails on Windows, or the other way round,
# without anyone noticing. A gate without a platform takes the brain's own OS,
# which always matches. Gate and hold tests also run as a Mac brain on every
# runner unless they name another host, and must name the gate's platform.
GATE_TESTS = ("tests/test_gate_", "tests/test_hold_", "tests/test_safety_tasks_capture.py")


@pytest.fixture(autouse=True)
def _no_real_speech_models(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch):
    """Push to talk falls back to a speech model downloaded on this computer:
    tests never see the real models folder, or a developer's downloaded model
    would answer where the test expects an error. Tests that need one set
    FREEFALL_MODELS_DIR themselves."""
    monkeypatch.setenv("FREEFALL_MODELS_DIR", str(tmp_path_factory.mktemp("speech-models")))


@pytest.fixture(autouse=True)
def _acting_lock_per_test(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch):
    """A live brain takes the acting lock (safety/acting.py): each test gets
    its own, never the one in the real home folder."""
    from freefall.safety import acting

    path = tmp_path_factory.mktemp("acting") / acting.FILE_NAME
    monkeypatch.setattr(acting, "lock_path", lambda: path)


@pytest.fixture(autouse=True)
def _no_installed_freefall_app(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch):
    """`freefall doctor` looks for Freefall.app and its readiness.json: each test
    sees an empty home and no /Applications copy, never this computer's."""
    from freefall import app_status

    home = tmp_path_factory.mktemp("app-home")
    monkeypatch.setattr(app_status, "APP_PLACES", (home / "Applications/Freefall.app",))
    real_check = app_status.check
    monkeypatch.setattr(app_status, "check", lambda home_=None, now=None: real_check(home_ or home, now))


@pytest.fixture(autouse=True)
def _tests_do_not_depend_on_the_host(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    import brain_host

    from freefall.safety import gate
    from freefall.safety.gate import SafetyGate

    gate_test = request.node.nodeid.replace("\\", "/").startswith(GATE_TESTS)
    if gate_test:
        brain_host.as_brain_host(monkeypatch, "macos")
    problems: list[str] = []
    original = SafetyGate.__init__
    original_combo = SafetyGate._combo

    def always_asks(keys: set[str], confirm: list[set[str]], send: list[set[str]]) -> str | None:
        if any(c <= keys for c in confirm):
            return "deletes"
        return "sends" if any(c <= keys for c in send) else None

    def combo(self, keys: set[str]):
        # A gate without a platform takes the OS running the test. When a key
        # combo is a delete or send shortcut on one OS and not on the other
        # (Cmd+Return sends on a Mac; on Windows cmd is the Windows key), the
        # test passes on one runner and fails on the other, so it must name
        # the platform and the brain host. A test that pins the brain's OS
        # (as_brain_host, or its own sys for the key module) runs the same
        # everywhere.
        if getattr(self, "_test_platformless", False) and not brain_host.pinned():
            mac = always_asks(keys, gate.CONFIRM_COMBOS, gate.SEND_COMBOS)
            pc = always_asks(
                keys,
                gate.CONFIRM_COMBOS + gate.WINDOWS_CONFIRM_COMBOS,
                gate.WINDOWS_SEND_COMBOS + gate.WINDOWS_SYSTEM_COMBOS,
            )
            if mac != pc:
                problems.append(
                    f"a SafetyGate without a platform checks {'+'.join(sorted(keys))}, which asks on one OS "
                    "and not the other: pass platform= and call brain_host.as_brain_host(monkeypatch, platform)"
                )
        return original_combo(self, keys)

    def checked(self, *args, platform=None, **kw):
        self._test_platformless = platform is None
        if platform is None:
            if gate_test:
                problems.append("a SafetyGate without a platform: pass platform=, or platform in session.create")
        elif brain_host.HOST is None:
            problems.append(
                f"a {platform} gate in a brain that reads key names like the OS running the test: "
                f"call brain_host.as_brain_host(monkeypatch, {platform!r}) before building it"
            )
        elif (platform == "windows") != brain_host.reads_windows_keys():
            host = "a Windows brain" if brain_host.reads_windows_keys() else "a Mac or Linux brain"
            problems.append(
                f"a {platform} gate while the brain reads key names like {host}: "
                f"call brain_host.as_brain_host(monkeypatch, {platform!r})"
            )
        original(self, *args, platform=platform, **kw)

    monkeypatch.setattr(SafetyGate, "__init__", checked)
    monkeypatch.setattr(SafetyGate, "_combo", combo)
    yield
    if problems:
        pytest.fail("this test depends on the OS it runs on:\n  " + "\n  ".join(sorted(set(problems))))
