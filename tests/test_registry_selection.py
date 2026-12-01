"""Exact selectors must not expand into another provider's prefixed alias."""
from pathlib import Path

import pytest
from click.testing import CliRunner

import chatenv.cli as cli_module
from chatenv.cli import cli
from chatenv.fields import BaseEnvConfig, EnvField
from chatenv.registry import require_single_config, resolve_config_types
from chatenv.store import EnvStore


@pytest.fixture
def schemas(monkeypatch):
    monkeypatch.setattr(BaseEnvConfig, "_registry", [])
    monkeypatch.setattr(BaseEnvConfig, "_registry_keys", {})
    monkeypatch.setattr(cli_module, "load_config_providers", lambda: None)

    class RelayConfig(BaseEnvConfig):
        _title = "CRS Configuration"
        _storage_dir = "CRS"
        _aliases = ["crs", "chatcrs"]
        CRS_API_KEY = EnvField("CRS_API_KEY", is_sensitive=True)

    class OAuthConfig(BaseEnvConfig):
        _title = "Codex OAuth Configuration"
        _storage_dir = "Codex"
        _aliases = ["codex", "chatcrs-codex"]
        OPENAI_REFRESH_TOKEN = EnvField("OPENAI_REFRESH_TOKEN", is_sensitive=True)

    return RelayConfig, OAuthConfig


@pytest.mark.parametrize("query,index", [("crs", 0), ("chatcrs", 0), ("CRS", 0), ("CHATCRS", 0), ("codex", 1), ("chatcrs-codex", 1), ("Codex OAuth Configuration", 1)])
def test_exact_storage_title_or_alias_wins_over_prefix(schemas, query, index):
    assert resolve_config_types([query]) == [schemas[index]]
    assert require_single_config([query], "save") is schemas[index]


def test_prefix_fallback_and_explicit_multi_select_keep_registry_order(schemas):
    relay, oauth = schemas
    assert resolve_config_types(["chatcr"]) == [relay, oauth]
    with pytest.raises(ValueError, match="exactly one"):
        require_single_config(["chatcr"], "save")
    assert resolve_config_types(["codex", "chatcrs", "codex"]) == [relay, oauth]
    assert resolve_config_types(["chatcrs", "not-a-type"]) == [relay]
    assert resolve_config_types(["missing"]) == []
    assert resolve_config_types(None) is None
    assert resolve_config_types([]) is None


def test_exact_alias_collision_remains_ambiguous(schemas):
    relay, oauth = schemas
    relay._aliases = [*relay._aliases, "shared"]
    oauth._aliases = [*oauth._aliases, "shared"]
    assert resolve_config_types(["shared"]) == [relay, oauth]
    with pytest.raises(ValueError, match="exactly one"):
        require_single_config(["shared"], "save")


@pytest.mark.parametrize("selector,index", [("crs", 0), ("chatcrs", 0), ("codex", 1), ("chatcrs-codex", 1)])
def test_dispatcher_profile_write_never_crosses_namespace(schemas, tmp_path, selector, index):
    home = tmp_path / "arch"
    store = EnvStore(home / "envs")
    relay, oauth = schemas
    store.save_active(relay, {"CRS_API_KEY": "DUMMY_RELAY_CANARY"})
    store.save_active(oauth, {"OPENAI_REFRESH_TOKEN": "DUMMY_OAUTH_CANARY"})
    before = {c: store.active_path(c).read_bytes() for c in schemas}
    token = home / "tokens" / "Codex" / "receipt.json"
    token.parent.mkdir(parents=True)
    token.write_text('{"synthetic": true}', encoding="utf-8")
    token_before = token.read_bytes()
    runner = CliRunner()
    status = runner.invoke(cli, ["--home", str(home), "status", "-t", selector])
    assert status.exit_code == 0, status.output
    assert "Registered config platforms: 1" in status.output
    saved = runner.invoke(cli, ["--home", str(home), "save", "isolated", "-t", selector, "-I", "--yes"])
    assert saved.exit_code == 0, saved.output
    selected, other = schemas[index], schemas[1 - index]
    assert store.profile_path(selected, "isolated").exists()
    assert not store.profile_path(other, "isolated").exists()
    for cls in schemas:
        assert store.active_path(cls).read_bytes() == before[cls]
    assert token.read_bytes() == token_before
    cat = runner.invoke(cli, ["--home", str(home), "cat", "-t", selector])
    assert cat.exit_code == 0, cat.output
    expected = "CRS_API_KEY" if index == 0 else "OPENAI_REFRESH_TOKEN"
    excluded = "OPENAI_REFRESH_TOKEN" if index == 0 else "CRS_API_KEY"
    assert expected in cat.output
    assert excluded not in cat.output
    assert "DUMMY_RELAY_CANARY" not in cat.output
    assert "DUMMY_OAUTH_CANARY" not in cat.output
