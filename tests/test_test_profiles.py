"""Configuration test selection must not silently validate other credentials."""

import pytest
from click.shell_completion import BashComplete, ZshComplete
from click.testing import CliRunner

from chatenv.cli import cli
from chatenv.configs import OpenAIConfig
from chatenv.fields import BaseEnvConfig, EnvField
from chatenv.store import EnvStore


class ProbeConfig(BaseEnvConfig):
    _title = "Test Profile Probe"
    _aliases = ["profile-probe"]
    _storage_dir = "ProfileProbe"

    PROBE_SECRET = EnvField("PROFILE_PROBE_SECRET", is_sensitive=True)
    PROBE_URL = EnvField("PROFILE_PROBE_URL", default="https://default.invalid")


@pytest.fixture
def probe(monkeypatch, tmp_path):
    calls = []

    def test_config(cls):
        calls.append({name: field.value for name, field in cls.get_fields().items()})

    monkeypatch.setattr(ProbeConfig, "test", classmethod(test_config))
    monkeypatch.delenv("PROFILE_PROBE_SECRET", raising=False)
    monkeypatch.delenv("PROFILE_PROBE_URL", raising=False)
    home = tmp_path / "arch"
    return CliRunner(), home, EnvStore(home / "envs"), calls


@pytest.mark.parametrize("shell", [BashComplete, ZshComplete])
def test_complete_profiles_by_target_without_loading_values(probe, monkeypatch, shell):
    _, home, store, calls = probe
    store.save_active(ProbeConfig, {"PROFILE_PROBE_SECRET": "active-secret"})
    store.save_profile(ProbeConfig, "work", {"PROFILE_PROBE_SECRET": "work-secret"})
    store.save_profile(ProbeConfig, "personal", {})
    store.save_profile(OpenAIConfig, "unrelated", {})
    store.profile_path(ProbeConfig, "directory").mkdir()
    store.profile_path(ProbeConfig, "bad\nname").touch()
    store.save_profile(ProbeConfig, "-option", {})
    (store.config_dir(ProbeConfig) / ".env.env").touch()
    monkeypatch.setenv("CHATARCH_HOME", str(home.parent / "other-home"))
    monkeypatch.setattr(EnvStore, "load_path", lambda *a, **kw: pytest.fail("read profile contents"))
    completion = shell(cli, {}, "chatenv", "_CHATENV_COMPLETE")

    def complete(args, prefix=""):
        return [item.value for item in completion.get_completions(args, prefix)]

    args = ["--home", str(home), "test", "-t", "PROFILE-PROBE"]
    assert complete(args) == ["personal", "work"]
    assert complete(args, "wo") == ["work"]
    assert complete([*args, "--profile"], "p") == ["personal"]
    assert complete([*args, "--profile", "work"]) == []
    assert complete(args, "none") == []
    assert complete(args[:-2]) == []
    assert complete([*args[:-1], "unknown"]) == []
    assert complete(["test", "-t", "profile-probe"]) == []
    monkeypatch.setenv("CHATARCH_HOME", str(home))
    assert complete(["test", "--target", "ProfileProbe"]) == ["personal", "work"]
    assert calls == []


def test_test_without_profile_loads_active_from_selected_home(probe, monkeypatch, tmp_path):
    runner, home, store, calls = probe
    monkeypatch.setenv("CHATARCH_HOME", str(tmp_path / "other-home"))
    monkeypatch.setenv("PROFILE_PROBE_SECRET", "process-secret")
    store.save_active(ProbeConfig, {"PROFILE_PROBE_SECRET": "active-secret"})

    result = runner.invoke(cli, ["--home", str(home), "test", "-t", "profile-probe", "-I"])

    assert result.exit_code == 0, result.output
    assert calls == [{"PROBE_SECRET": "active-secret", "PROBE_URL": "https://default.invalid"}]


def test_test_without_profile_preserves_process_fallback(probe, monkeypatch):
    runner, home, store, calls = probe
    monkeypatch.setenv("PROFILE_PROBE_SECRET", "process-secret")

    result = runner.invoke(cli, ["--home", str(home), "test", "-t", "profile-probe"])

    assert result.exit_code == 0, result.output
    assert calls[0]["PROBE_SECRET"] == "process-secret"
    assert not store.active_path(ProbeConfig).exists()


@pytest.mark.parametrize("name", ["work", "work.env"])
def test_test_named_profile_is_isolated_and_does_not_activate(probe, monkeypatch, name):
    runner, home, store, calls = probe
    active = store.save_active(ProbeConfig, {"PROFILE_PROBE_SECRET": "active-secret"})
    profile = store.save_profile(ProbeConfig, "work", {"PROFILE_PROBE_SECRET": "work-secret"})
    original_active = active.read_bytes()
    original_profile = profile.read_bytes()
    monkeypatch.setenv("PROFILE_PROBE_SECRET", "process-secret")
    monkeypatch.setenv("PROFILE_PROBE_URL", "https://process.invalid")
    monkeypatch.setattr(OpenAIConfig.OPENAI_API_KEY, "value", "unrelated-state")
    store.save_active(OpenAIConfig, {"OPENAI_API_KEY": "unrelated-file-secret"})

    result = runner.invoke(cli, ["--home", str(home), "test", "-t", "profile-probe", name])

    assert result.exit_code == 0, result.output
    assert calls == [{"PROBE_SECRET": "work-secret", "PROBE_URL": "https://default.invalid"}]
    assert active.read_bytes() == original_active
    assert profile.read_bytes() == original_profile
    assert OpenAIConfig.OPENAI_API_KEY.value == "unrelated-state"
    assert "work" in result.output
    for secret in ("work-secret", "active-secret", "process-secret"):
        assert secret not in result.output


def test_named_profile_missing_secret_does_not_reuse_other_credentials(probe, monkeypatch):
    runner, home, store, calls = probe
    store.save_active(ProbeConfig, {"PROFILE_PROBE_SECRET": "active-secret"})
    store.save_profile(ProbeConfig, "empty", {})
    monkeypatch.setenv("PROFILE_PROBE_SECRET", "process-secret")
    monkeypatch.setattr(ProbeConfig.PROBE_SECRET, "value", "previous-command-secret")

    result = runner.invoke(cli, ["--home", str(home), "test", "-t", "profile-probe", "empty"])

    assert result.exit_code == 0, result.output
    assert calls == [{"PROBE_SECRET": None, "PROBE_URL": "https://default.invalid"}]


def test_missing_named_profile_fails_without_testing_or_changing_active(probe):
    runner, home, store, calls = probe
    active = store.save_active(ProbeConfig, {"PROFILE_PROBE_SECRET": "active-secret"})
    original = active.read_bytes()

    result = runner.invoke(cli, ["--home", str(home), "test", "-t", "profile-probe", "missing"])

    assert result.exit_code != 0
    assert "missing" in result.output
    assert "not found" in result.output.lower()
    assert calls == []
    assert active.read_bytes() == original


def test_default_after_named_profile_reloads_active(probe):
    runner, home, store, calls = probe
    store.save_active(ProbeConfig, {"PROFILE_PROBE_SECRET": "active-secret"})
    store.save_profile(ProbeConfig, "work", {"PROFILE_PROBE_SECRET": "work-secret"})
    args = ["--home", str(home), "test", "-t", "profile-probe"]

    named = runner.invoke(cli, [*args, "work"])
    active = runner.invoke(cli, args)

    assert named.exit_code == 0, named.output
    assert active.exit_code == 0, active.output
    assert [call["PROBE_SECRET"] for call in calls] == ["work-secret", "active-secret"]


def test_load_from_sources_can_explicitly_disable_process_fallback(monkeypatch):
    monkeypatch.setenv("PROFILE_PROBE_SECRET", "process-secret")
    monkeypatch.setenv("PROFILE_PROBE_URL", "https://process.invalid")

    ProbeConfig.load_from_sources(env_values={}, include_process_env=False)

    assert ProbeConfig.PROBE_SECRET.value is None
    assert ProbeConfig.PROBE_URL.value == "https://default.invalid"


@pytest.mark.parametrize("args", [
    ["--profile", "work"],
    ["work", "--profile", "work"],
    ["work.env", "--profile", "work"],
])
def test_test_profile_option_accepts_legacy_and_equivalent_positionals(probe, args):
    runner, home, store, calls = probe
    store.save_profile(ProbeConfig, "work", {"PROFILE_PROBE_SECRET": "work-secret"})

    result = runner.invoke(cli, ["--home", str(home), "test", "-t", "profile-probe", *args])

    assert result.exit_code == 0, result.output
    assert calls[0]["PROBE_SECRET"] == "work-secret"


def test_conflicting_profile_option_and_positional_fail_before_test(probe):
    runner, home, store, calls = probe
    store.save_profile(ProbeConfig, "work", {"PROFILE_PROBE_SECRET": "work-secret"})
    store.save_profile(ProbeConfig, "other", {"PROFILE_PROBE_SECRET": "other-secret"})

    result = runner.invoke(cli, ["--home", str(home), "test", "-t", "profile-probe", "work", "--profile", "other"])

    assert result.exit_code != 0
    assert "conflict" in result.output.lower()
    assert calls == []


@pytest.mark.parametrize("profile_args, expected", [([], "active-secret"), (["--profile", "work"], "work-secret")])
def test_legacy_provider_loader_and_parameterless_test_still_work(probe, monkeypatch, profile_args, expected):
    runner, home, store, calls = probe
    store.save_active(ProbeConfig, {"PROFILE_PROBE_SECRET": "active-secret"})
    store.save_profile(ProbeConfig, "work", {"PROFILE_PROBE_SECRET": "work-secret"})
    monkeypatch.setenv("PROFILE_PROBE_SECRET", "process-secret")
    loader_calls = []

    def legacy_loader(cls, env_values=None, override_values=None):
        loader_calls.append(True)
        BaseEnvConfig.load_from_sources.__func__(cls, env_values, override_values)

    monkeypatch.setattr(ProbeConfig, "load_from_sources", classmethod(legacy_loader))

    result = runner.invoke(cli, ["--home", str(home), "test", "-t", "profile-probe", *profile_args])

    assert result.exit_code == 0, result.output
    assert calls[0]["PROBE_SECRET"] == expected
    assert loader_calls == ([] if profile_args else [True])


def test_store_load_config_is_reusable_without_cli(probe, monkeypatch):
    runner, home, store, calls = probe
    active = store.save_active(ProbeConfig, {"PROFILE_PROBE_SECRET": "active-secret"})
    named = store.save_profile(ProbeConfig, "work", {})
    monkeypatch.setenv("PROFILE_PROBE_SECRET", "process-secret")

    assert store.load_config(ProbeConfig) == active
    assert ProbeConfig.PROBE_SECRET.value == "active-secret"
    assert store.load_config(ProbeConfig, profile="work") == named
    assert ProbeConfig.PROBE_SECRET.value is None
    with pytest.raises(FileNotFoundError):
        store.load_config(ProbeConfig, profile="missing")


def test_named_profile_does_not_interpolate_process_credentials(probe, monkeypatch):
    runner, home, store, calls = probe
    monkeypatch.setenv("PROFILE_PROBE_SECRET", "process-secret")
    store.save_profile(ProbeConfig, "reference", {"PROFILE_PROBE_SECRET": "${PROFILE_PROBE_SECRET}"})

    result = runner.invoke(cli, ["--home", str(home), "test", "-t", "profile-probe", "--profile", "reference"])

    assert result.exit_code == 0, result.output
    assert calls[0]["PROBE_SECRET"] == "${PROFILE_PROBE_SECRET}"
    assert "process-secret" not in result.output


@pytest.mark.parametrize("profile", [".env", "..", "../Other/work", "Other\\work"])
def test_store_load_config_rejects_names_outside_target_profile(probe, profile):
    runner, home, store, calls = probe

    with pytest.raises(ValueError, match="Profile name"):
        store.load_config(ProbeConfig, profile=profile)


@pytest.fixture
def shortcuts(probe, monkeypatch):
    runner, home, store, calls = probe

    def test_profile(cls, *, profile, home):
        calls.append((profile, home, cls.PROBE_SECRET.value, cls.PROBE_URL.value))

    monkeypatch.setattr(ProbeConfig, "test_profile", classmethod(test_profile), raising=False)
    monkeypatch.setattr(ProbeConfig, "_test_profile_aliases", {"probe-work": "work"})
    return runner, home, store, calls


@pytest.mark.parametrize("args", [
    ["-t", "profile-probe", "work.env"],
    ["-t", "ProfileProbe", "--profile", "work"],
    ["-t", "PROBE-WORK"],
    ["-t", "probe-work", "work", "--profile", "work.env"],
])
def test_named_hook_receives_canonical_profile_and_root(shortcuts, monkeypatch, args):
    runner, home, store, calls = shortcuts
    monkeypatch.setenv("CHATARCH_HOME", str(home.parent / "other"))
    monkeypatch.setenv("PROFILE_PROBE_SECRET", "process-secret")
    monkeypatch.setenv("PROFILE_PROBE_URL", "https://process.invalid")
    active = store.save_active(ProbeConfig, {"PROFILE_PROBE_SECRET": "active-secret"})
    named = store.save_profile(ProbeConfig, "work", {"PROFILE_PROBE_SECRET": "${PROFILE_PROBE_SECRET}"})
    before = [path.read_bytes() for path in (active, named)]
    result = runner.invoke(cli, ["--home", str(home / ".." / "arch"), "test", *args, "-I"])
    assert result.exit_code == 0, result.output
    assert calls == [("work", home.resolve(), "${PROFILE_PROBE_SECRET}", "https://default.invalid")]
    assert [path.read_bytes() for path in (active, named)] == before
    assert "ProfileProbe/work" in result.output and "secret" not in result.output.lower()


def test_default_test_keeps_parameterless_hook_even_with_shortcuts(shortcuts, monkeypatch):
    runner, home, store, calls = shortcuts
    monkeypatch.setattr(ProbeConfig, "_test_profile_aliases", {"profile-probe": "work"})
    store.save_active(ProbeConfig, {"PROFILE_PROBE_SECRET": "active"})
    result = runner.invoke(cli, ["--home", str(home), "test", "-t", "profile-probe"])
    assert result.exit_code == 0, result.output
    assert calls[0]["PROBE_SECRET"] == "active"


def test_shortcut_supports_legacy_provider_after_isolated_load(probe, monkeypatch):
    runner, home, store, calls = probe
    monkeypatch.setattr(ProbeConfig, "_test_profile_aliases", {"probe-work": "work.env"})
    monkeypatch.setenv("CHATARCH_HOME", str(home))
    store.save_profile(ProbeConfig, "work", {"PROFILE_PROBE_SECRET": "named"})
    result = runner.invoke(cli, ["test", "-t", "probe-work"])
    assert result.exit_code == 0, result.output
    assert calls[0]["PROBE_SECRET"] == "named"


@pytest.mark.parametrize("extra", [
    ["other"], ["--profile", "other"], ["-t", "profile-probe"],
    ["--profile", "other", "--profile", "work"],
])
def test_shortcut_conflicts_fail_before_loading(shortcuts, monkeypatch, extra):
    runner, home, _, calls = shortcuts
    monkeypatch.setattr(EnvStore, "load_config", lambda *a, **kw: pytest.fail("unexpected load"))
    result = runner.invoke(cli, ["--home", str(home), "test", "-t", "probe-work", *extra])
    assert result.exit_code != 0 and "conflict" in result.output.lower()
    assert not calls


@pytest.mark.parametrize("target", ["openai", "PROBE-WORK"])
def test_collision_with_another_provider_fails_before_loading(shortcuts, monkeypatch, target):
    runner, home, _, calls = shortcuts
    monkeypatch.setattr(ProbeConfig, "_test_profile_aliases", {"openai": "work", "probe-work": "work"})
    monkeypatch.setattr(OpenAIConfig, "_test_profile_aliases", {"Probe-Work": "other"})
    monkeypatch.setattr(EnvStore, "load_config", lambda *a, **kw: pytest.fail("unexpected load"))
    result = runner.invoke(cli, ["--home", str(home), "test", "-t", target])
    assert result.exit_code != 0 and "ambiguous" in result.output.lower()
    assert not calls


@pytest.mark.parametrize("name", [None, "", ".", ".env", "../work", "other\\work", "work.env.env", "work.ENV", " work", "bad\nname"])
def test_invalid_fixed_profile_cannot_select_active_or_another_file(shortcuts, monkeypatch, name):
    runner, home, _, calls = shortcuts
    monkeypatch.setattr(ProbeConfig, "_test_profile_aliases", {"probe-work": name})
    monkeypatch.setattr(EnvStore, "load_config", lambda *a, **kw: pytest.fail("unexpected load"))
    result = runner.invoke(cli, ["--home", str(home), "test", "-t", "probe-work"])
    assert result.exit_code != 0 and "profile" in result.output.lower()
    assert not calls


def test_named_hook_rejects_double_suffix_before_loading(shortcuts, monkeypatch):
    runner, home, _, calls = shortcuts
    monkeypatch.setattr(EnvStore, "load_config", lambda *a, **kw: pytest.fail("unexpected load"))
    result = runner.invoke(cli, ["--home", str(home), "test", "-t", "profile-probe", "work.env.env"])
    assert result.exit_code != 0 and "profile" in result.output.lower()
    assert not calls


def test_shortcut_skips_missing_profile_and_rejects_link_to_active(shortcuts):
    runner, home, store, calls = shortcuts
    active = store.save_active(ProbeConfig, {"PROFILE_PROBE_SECRET": "other"})
    args = ["--home", str(home), "test", "-t", "probe-work"]
    missing = runner.invoke(cli, args)
    assert missing.exit_code != 0 and "not found" in missing.output.lower()
    store.profile_path(ProbeConfig, "work").symlink_to(active)
    linked = runner.invoke(cli, args)
    assert linked.exit_code != 0 and "symbolic" in linked.output.lower()
    assert not calls


def test_shortcut_is_not_a_general_selector_or_prefix(shortcuts, monkeypatch):
    runner, home, store, calls = shortcuts
    monkeypatch.setattr(ProbeConfig, "_aliases", ["profile-probe", "probe-work-extra"])
    active = store.save_active(ProbeConfig, {"PROFILE_PROBE_SECRET": "active"})
    store.save_profile(ProbeConfig, "work", {"PROFILE_PROBE_SECRET": "other"})
    before = active.read_bytes()
    for args in (["cat"], ["use", "work", "-I"], ["delete", "work", "--yes", "-I"]):
        result = runner.invoke(cli, ["--home", str(home), *args, "-t", "probe-work"])
        assert result.exit_code != 0 and "No configuration types matched" in result.output
    assert active.read_bytes() == before
    assert store.profile_path(ProbeConfig, "work").exists()
    assert not calls


@pytest.mark.parametrize("shell", [BashComplete, ZshComplete])
def test_shortcut_completion_offers_only_the_fixed_name(shortcuts, monkeypatch, shell):
    _, home, store, calls = shortcuts
    store.save_profile(ProbeConfig, "work", {})
    store.save_profile(ProbeConfig, "other", {})
    monkeypatch.setattr(EnvStore, "load_path", lambda *a, **kw: pytest.fail("read values"))
    completion = shell(cli, {}, "chatenv", "_CHATENV_COMPLETE")
    args = ["--home", str(home), "test", "-t", "PROBE-WORK"]
    assert [c.value for c in completion.get_completions(args, "")] == ["work"]
    assert [c.value for c in completion.get_completions([*args, "--profile"], "w")] == ["work"]
    assert not completion.get_completions(args, "o")
    assert not calls
