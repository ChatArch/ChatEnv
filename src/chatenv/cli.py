from __future__ import annotations

import json
import sys
from pathlib import Path
import click

from chatstyle import (
    BACK_VALUE,
    CommandField,
    CommandSchema,
    abort_if_force_without_tty,
    add_interactive_option,
    add_tree_option,
    ask_confirm,
    ask_select,
    ask_text,
    create_choice,
    resolve_command_inputs as _chatstyle_resolve_command_inputs,
    resolve_interactive_mode as _chatstyle_resolve_interactive_mode,
)

from . import __version__
from .discovery import get_provider_errors, load_config_providers
from .fields import BaseEnvConfig, EnvField, normalize_profile_name
from .paste import iter_fields_for_values, parse_pasted_env_text
from .paths import get_paths
from .policy import AUTO_PROMPT_ENV_VAR, FALSE_VALUES, resolve_auto_prompt_enabled
from .registry import normalize_test_profile, resolve_config_types, resolve_test_target
from .store import EnvStore
from .token_refreshers import refresh_token as refresh_runtime_token
from .tokens import TokenStore
from .utils import mask_secret


PROFILE_NAME_SCHEMA = CommandSchema(
    name="chatenv-profile-name",
    fields=(CommandField("name", prompt="profile name", required=True),),
)

NEW_PROFILE_NAME_SCHEMA = CommandSchema(
    name="chatenv-new-profile-name",
    fields=(CommandField("name", prompt="New profile name", required=True),),
)

KEY_SCHEMA = CommandSchema(
    name="chatenv-key",
    fields=(CommandField("key", prompt="key", required=True),),
)

KEY_VALUE_SCHEMA = CommandSchema(
    name="chatenv-key-value",
    fields=(CommandField("key_value", prompt="KEY=VALUE", required=True),),
)

TEST_TARGET_SCHEMA = CommandSchema(
    name="chatenv-test-target",
    fields=(CommandField("target", prompt="target", required=True),),
)


def _selected_home_for_auto_prompt() -> Path | None:
    """Read the selected root from the active Click context without mutation."""
    context = click.get_current_context(silent=True)
    while context is not None:
        if isinstance(context.obj, dict):
            paths = context.obj.get("paths")
            if paths is not None:
                return paths.home_dir
        context = context.parent
    return None


def auto_prompt_enabled(home: str | Path | None = None) -> bool:
    """Return ChatEnv's process/profile/default auto-prompt policy."""
    return resolve_auto_prompt_enabled(home)


def resolve_interactive_mode(
    interactive,
    *,
    auto_prompt_condition,
    respect_auto_prompt_env: bool = False,
):
    effective_auto_prompt_condition = auto_prompt_condition
    if respect_auto_prompt_env and interactive is None and auto_prompt_condition:
        effective_auto_prompt_condition = auto_prompt_enabled(
            _selected_home_for_auto_prompt()
        )
    return _chatstyle_resolve_interactive_mode(
        interactive,
        auto_prompt_condition=effective_auto_prompt_condition,
    )


def _resolve_required_input_interactive_mode(interactive, *, auto_prompt_condition):
    return resolve_interactive_mode(
        interactive,
        auto_prompt_condition=auto_prompt_condition,
        respect_auto_prompt_env=True,
    )


def resolve_command_inputs(*, schema, provided, interactive, usage):
    return _chatstyle_resolve_command_inputs(
        schema=schema,
        provided=provided,
        interactive=interactive,
        usage=usage,
        interactive_resolver_override=_resolve_required_input_interactive_mode,
    )


COMMAND_ORDER = [
    "init",
    "new",
    "paste",
    "use",
    "list",
    "status",
    "token",
    "cat",
    "get",
    "set",
    "save",
    "delete",
    "test",
]


class OrderedGroup(click.Group):
    command_order = COMMAND_ORDER

    def list_commands(self, ctx: click.Context) -> list[str]:
        commands = set(self.commands)
        ordered = [name for name in self.command_order if name in commands]
        ordered.extend(sorted(commands.difference(ordered)))
        return ordered


class TokenCommandGroup(OrderedGroup):
    command_order = ["status", "refresh", "import", "list", "clear"]


@click.group(name="chatenv", cls=OrderedGroup)
@click.version_option(__version__, prog_name="chatenv")
@add_tree_option(
    help="Print the registered command tree.",
    brief_help="Print the registered command tree without parameter signatures.",
)
@click.option("--home", type=click.Path(file_okay=False, path_type=Path), help="Override CHATARCH_HOME for this command.")
@click.pass_context
def cli(ctx: click.Context, home: Path | None):
    """Manage typed env profiles under $CHATARCH_HOME/envs."""
    paths = get_paths(home)
    ctx.obj = {
        "paths": paths,
        "store": EnvStore(paths.envs_dir),
        "token_store": TokenStore(tokens_dir=paths.tokens_dir),
    }
    load_config_providers()


def _store(ctx: click.Context) -> EnvStore:
    return ctx.obj["store"]


def _envs_dir(ctx: click.Context) -> Path:
    return ctx.obj["paths"].envs_dir


def _token_store(ctx: click.Context) -> TokenStore:
    return ctx.obj["token_store"]


def _tokens_dir(ctx: click.Context) -> Path:
    return ctx.obj["paths"].tokens_dir


def _matched_or_all(config_types: tuple[str, ...]) -> list[type[BaseEnvConfig]]:
    return _ordered_config_classes(resolve_config_types(config_types)) if config_types else _ordered_config_classes()


def _ensure_registered() -> None:
    if not BaseEnvConfig._registry:
        raise click.ClickException(
            "No configuration schemas registered. Import/register project schemas before using chatenv commands."
        )


def _require_one(config_types: tuple[str, ...], action: str) -> type[BaseEnvConfig]:
    matched = _resolve_config_types_or_prompt(
        config_types=config_types,
        action=action,
        interactive=False,
        allow_multi=False,
    )
    return matched[0]


def _ordered_config_classes(
    configs: list[type[BaseEnvConfig]] | None = None,
) -> list[type[BaseEnvConfig]]:
    registry = list(BaseEnvConfig._registry)
    target_configs = registry if configs is None else list(configs)
    registry_index = {config_cls: index for index, config_cls in enumerate(registry)}

    def sort_key(config_cls: type[BaseEnvConfig]) -> tuple[int, int]:
        default_order = registry_index.get(config_cls, len(registry))
        return int(getattr(config_cls, "_order", default_order)), default_order

    return sorted(target_configs, key=sort_key)


def _config_choice_title(config_cls: type[BaseEnvConfig]) -> str:
    aliases = getattr(config_cls, "_aliases", [])
    alias_text = f" ({', '.join(aliases)})" if aliases else ""
    return f"{config_cls.get_storage_name()}{alias_text}"


def _available_config_types_message() -> str:
    lines = ["Available types (and aliases):"]
    for config_cls in _ordered_config_classes():
        lines.append(f"  - {_config_choice_title(config_cls)}")
    return "\n".join(lines)


def _provider_name(config_cls: type[BaseEnvConfig]) -> str:
    return str(getattr(config_cls, "_provider", config_cls.__module__.split(".", 1)[0]))


def _status_config_line(config_cls: type[BaseEnvConfig], store: EnvStore) -> str:
    aliases = ",".join(getattr(config_cls, "_aliases", [])) or "-"
    profiles = store.list_profiles(config_cls)
    active_marker = "yes" if store.active_path(config_cls).exists() else "no"
    return (
        f"- {config_cls.get_storage_name()} | title={config_cls._title} | "
        f"provider={_provider_name(config_cls)} | aliases={aliases} | "
        f"fields={len(config_cls.get_fields())} | active={active_marker} | profiles={len(profiles)}"
    )


def _status_field_line(config_cls: type[BaseEnvConfig], field_name: str, field: EnvField) -> str:
    value_set = field.value not in (None, "")
    default = field.default
    if field.is_sensitive and default not in (None, ""):
        default_text = mask_secret(str(default))
    else:
        default_text = "" if default is None else str(default)
    parts = [
        f"  - {field.env_key}",
        f"name={field_name}",
        f"provider={_provider_name(config_cls)}",
    ]
    if field.desc:
        parts.append(f"desc={field.desc}")
    if default_text:
        parts.append(f"default={default_text}")
    if field.is_sensitive:
        parts.append("sensitive=yes")
    parts.append(f"configured={'yes' if value_set else 'no'}")
    return " | ".join(parts)


def _select_config_interactive(
    *,
    action: str,
    configs: list[type[BaseEnvConfig]] | None = None,
) -> type[BaseEnvConfig]:
    choices = [
        create_choice(title=_config_choice_title(config_cls), value=config_cls)
        for config_cls in _ordered_config_classes(configs)
    ]
    selected = ask_select(f"Select one config type for {action}:", choices=choices)
    if selected == BACK_VALUE:
        raise click.Abort()
    return selected


def _resolve_config_types_or_prompt(
    *,
    config_types: tuple[str, ...],
    action: str,
    interactive: bool | None,
    allow_multi: bool,
) -> list[type[BaseEnvConfig]]:
    _ensure_registered()
    usage = f"Usage: chatenv {action} [-t TYPE] [-i|-I]"
    matched = _ordered_config_classes(resolve_config_types(config_types) or [])
    needs_selection = not config_types or not matched or (not allow_multi and len(matched) != 1)
    resolution = resolve_interactive_mode(
        interactive,
        auto_prompt_condition=needs_selection,
        respect_auto_prompt_env=True,
    )
    abort_if_force_without_tty(
        resolution.force_interactive,
        resolution.can_prompt,
        usage,
    )

    if config_types and matched and (allow_multi or len(matched) == 1):
        return matched

    if resolution.need_prompt:
        if config_types and not matched:
            click.echo(f"No configuration types matched: {', '.join(config_types)}")
        elif config_types and len(matched) != 1:
            names = ", ".join(config_cls.get_storage_name() for config_cls in matched)
            click.echo(f"{action} requires exactly one config type. Matched: {names}")
        selectable = matched if config_types and len(matched) > 1 else None
        return [_select_config_interactive(action=action, configs=selectable)]

    if not config_types and allow_multi:
        raise click.ClickException(
            f"{action} requires --type/-t outside interactive mode.\n{_available_config_types_message()}"
        )
    if not config_types:
        raise click.ClickException(
            f"{action} requires --type/-t outside interactive mode.\n{_available_config_types_message()}"
        )
    if not matched:
        raise click.ClickException(
            f"No configuration types matched: {', '.join(config_types)}\n{_available_config_types_message()}"
        )
    names = ", ".join(config_cls.get_storage_name() for config_cls in matched)
    raise click.ClickException(
        f"{action} requires exactly one config type. Matched: {names}\n{_available_config_types_message()}"
    )


def _resolve_profile_name(
    *,
    name: str | None,
    action: str,
    interactive: bool | None,
    schema: CommandSchema = PROFILE_NAME_SCHEMA,
) -> str:
    inputs = resolve_command_inputs(
        schema=schema,
        provided={"name": name},
        interactive=interactive,
        usage=f"Usage: chatenv {action} [NAME] -t TYPE [-i|-I]",
    )
    return normalize_profile_name(inputs["name"])


def _field_line(field: EnvField, no_mask: bool = False) -> str:
    value = "" if field.value is None else str(field.value)
    if field.is_sensitive and not no_mask:
        value = mask_secret(value)
    return f"{field.env_key}='{value}'"


def _load_all(ctx: click.Context) -> None:
    BaseEnvConfig.load_all(_envs_dir(ctx))


def _write_active(ctx: click.Context, config_cls: type[BaseEnvConfig]) -> Path:
    return _store(ctx).save_active(config_cls)


def _configure_fields(config_cls: type[BaseEnvConfig]) -> None:
    click.echo(f"\n[{config_cls._title}]")
    for name, field in config_cls.get_fields().items():
        prompt = name if not field.desc else f"{name} ({field.desc})"
        default_value = field.value if field.value is not None else field.default
        if field.is_sensitive:
            hint = mask_secret(default_value) if default_value else ""
            suffix = f" [current: {hint}]" if hint else ""
            value = ask_text(
                f"{prompt}{suffix}",
                default="",
                password=True,
            )
            if value:
                field.value = value
        else:
            value = ask_text(
                prompt,
                default="" if default_value is None else str(default_value),
            )
            if value:
                field.value = value


@cli.command(name="init")
@click.option("--type", "config_types", "-t", multiple=True, help="Filter config types by title, storage name, or alias.")
@click.option("--interactive/--no-interactive", "interactive", "-i/-I", default=None, help="Auto prompt by default, -i forces interactive, -I disables interactive.")
@click.pass_context
def init_env(ctx: click.Context, config_types: tuple[str, ...], interactive: bool | None):
    """Create or update active typed env files."""
    configs = _resolve_config_types_or_prompt(
        config_types=config_types,
        action="init",
        interactive=interactive,
        allow_multi=True,
    )
    _load_all(ctx)
    resolution = resolve_interactive_mode(
        interactive,
        auto_prompt_condition=True,
    )
    abort_if_force_without_tty(
        resolution.force_interactive,
        resolution.can_prompt,
        "Usage: chatenv init [-t TYPE] [-i|-I]",
    )
    if resolution.need_prompt:
        for config_cls in configs:
            _configure_fields(config_cls)
    for config_cls in configs:
        _write_active(ctx, config_cls)
    click.echo(f"Configuration saved to {_envs_dir(ctx)}")


def _has_configured_values(config_cls: type[BaseEnvConfig], values: dict[str, str]) -> bool:
    """Return true when a profile has values beyond blanks and schema defaults."""
    fields_by_key = {field.env_key: field for field in config_cls.get_fields().values()}
    for key, value in values.items():
        field = fields_by_key.get(key)
        if field is None:
            if value:
                return True
            continue
        if value == "":
            continue
        if field.default is not None and str(field.default) == str(value):
            continue
        return True
    return False


@cli.command(name="list")
@click.option("--type", "config_types", "-t", multiple=True, help="Filter config types.")
@click.pass_context
def list_env(ctx: click.Context, config_types: tuple[str, ...]):
    """List active default and named profiles grouped by config type."""
    store = _store(ctx)
    configs = _matched_or_all(config_types)
    _ensure_registered()
    if config_types and not configs:
        raise click.ClickException(f"No configuration types matched: {', '.join(config_types)}")
    found = False
    for config_cls in configs:
        profiles = store.list_profiles(config_cls)
        active_path = store.active_path(config_cls)
        has_default = active_path.exists()
        show_default = has_default and _has_configured_values(config_cls, store.load_active(config_cls))
        if not show_default and not profiles:
            continue
        found = True
        click.echo(f"[{config_cls.get_storage_name()}]")
        if show_default:
            click.echo("- .env [default]")
        for profile in profiles:
            click.echo(f"- {profile}.env")
    if not found:
        click.echo(f"No profiles found under {_envs_dir(ctx)}")


@cli.command(name="status")
@click.option("--type", "config_types", "-t", multiple=True, help="Filter config types.")
@click.option("--detail", is_flag=True, help="Show each registered variable and its provider package.")
@click.pass_context
def status_env(ctx: click.Context, config_types: tuple[str, ...], detail: bool):
    """Show registered config platforms and provider ownership."""
    store = _store(ctx)
    configs = _matched_or_all(config_types)
    _ensure_registered()
    if config_types and not configs:
        raise click.ClickException(f"No configuration types matched: {', '.join(config_types)}")
    _load_all(ctx)
    click.echo(f"Registered config platforms: {len(configs)}")
    for index, config_cls in enumerate(configs):
        if index:
            click.echo("")
        click.echo(_status_config_line(config_cls, store))
        if not detail:
            continue
        for field_name, field in config_cls.get_fields().items():
            click.echo(_status_field_line(config_cls, field_name, field))
    errors = get_provider_errors()
    if errors:
        click.echo("")
        click.echo(f"Provider load errors: {len(errors)}")
        for provider, exc in errors.items():
            click.echo(f"- {provider}: {exc}")


@cli.group(name="token", cls=TokenCommandGroup)
def token_group():
    """Manage generic runtime token profiles."""
    pass


def _echo_json(payload: object) -> None:
    click.echo(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))


def _parse_summary(items: tuple[str, ...]) -> dict[str, str]:
    summary: dict[str, str] = {}
    for item in items:
        if "=" not in item:
            raise click.ClickException("--summary values must use KEY=VALUE format.")
        key, value = item.split("=", 1)
        key = key.strip()
        if not key:
            raise click.ClickException("--summary key cannot be blank.")
        summary[key] = value.strip()
    return summary


def _render_token_status(payload: dict[str, object]) -> None:
    for key in (
        "service",
        "profile",
        "token_type",
        "token_file",
        "token_file_exists",
        "token_present",
        "created_at",
        "updated_at",
        "expires_at",
        "source",
    ):
        value = payload.get(key)
        if value not in (None, ""):
            click.echo(f"{key}={value}")
    summary = payload.get("summary")
    if isinstance(summary, dict) and summary:
        click.echo("summary:")
        for key in sorted(summary):
            click.echo(f"- {key}={summary[key]}")


def _read_token_values(*, read_stdin: bool, value_file: Path | None) -> dict[str, object]:
    if read_stdin == bool(value_file):
        raise click.ClickException("token import requires exactly one of --stdin or --file.")
    text = sys.stdin.read() if read_stdin else value_file.read_text(encoding="utf-8")  # type: ignore[union-attr]
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise click.ClickException(f"token payload must be a JSON object: {exc}") from exc
    if not isinstance(payload, dict) or not payload:
        raise click.ClickException("token payload must be a non-empty JSON object.")
    return payload


@token_group.command(name="refresh")
@click.argument("service")
@click.argument("profile", required=False, default="default")
@click.option("--format", "output_format", type=click.Choice(["text", "json"]), default="text", show_default=True)
@click.pass_context
def token_refresh(ctx: click.Context, service: str, profile: str, output_format: str):
    """Refresh SERVICE/PROFILE through a registered service refresh provider."""
    try:
        payload = refresh_runtime_token(
            service,
            profile,
            home=ctx.obj["paths"].home_dir,
            env_store=_store(ctx),
            token_store=_token_store(ctx),
        )
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    if output_format == "json":
        _echo_json(payload)
    else:
        _render_token_status(payload)


@token_group.command(name="import")
@click.argument("service")
@click.argument("profile", required=False, default="default")
@click.option("--stdin", "read_stdin", is_flag=True, help="Read token JSON object from stdin.")
@click.option("--file", "value_file", type=click.Path(dir_okay=False, path_type=Path), help="Read token JSON object from a file.")
@click.option("--token-type", default="runtime", show_default=True, help="Caller-defined token/session type.")
@click.option("--summary", multiple=True, help="Safe status field in KEY=VALUE form. Values are printed by status/list.")
@click.option("--expires-at", default="", help="Optional caller-provided expiry timestamp.")
@click.option("--format", "output_format", type=click.Choice(["text", "json"]), default="text", show_default=True)
@click.pass_context
def token_import(
    ctx: click.Context,
    service: str,
    profile: str,
    read_stdin: bool,
    value_file: Path | None,
    token_type: str,
    summary: tuple[str, ...],
    expires_at: str,
    output_format: str,
):
    """Explicitly import externally refreshed runtime token JSON."""
    values = _read_token_values(read_stdin=read_stdin, value_file=value_file)
    try:
        payload = _token_store(ctx).write(
            service,
            profile,
            values=values,
            token_type=token_type,
            summary=_parse_summary(summary),
            expires_at=expires_at,
            source="import",
        )
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    if output_format == "json":
        _echo_json(payload)
    else:
        _render_token_status(payload)


@token_group.command(name="status")
@click.argument("service")
@click.argument("profile", required=False, default="default")
@click.option("--format", "output_format", type=click.Choice(["text", "json"]), default="text", show_default=True)
@click.pass_context
def token_status(ctx: click.Context, service: str, profile: str, output_format: str):
    """Show safe runtime token metadata for SERVICE/PROFILE."""
    try:
        payload = _token_store(ctx).status(service, profile)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    if output_format == "json":
        _echo_json(payload)
    else:
        _render_token_status(payload)


@token_group.command(name="list")
@click.argument("service", required=False)
@click.option("--format", "output_format", type=click.Choice(["text", "json"]), default="text", show_default=True)
@click.pass_context
def token_list(ctx: click.Context, service: str | None, output_format: str):
    """List runtime token profiles grouped by service."""
    payload = _token_store(ctx).list_tokens(service)
    if output_format == "json":
        _echo_json(payload)
        return
    if not payload:
        click.echo(f"No tokens found under {_tokens_dir(ctx)}")
        return
    current_service = None
    for item in payload:
        service_name = str(item["service"])
        if service_name != current_service:
            if current_service is not None:
                click.echo("")
            click.echo(f"[{service_name}]")
            current_service = service_name
        suffix = " [present]" if item.get("token_present") else ""
        click.echo(f"- {item['profile']}.json{suffix}")


@token_group.command(name="clear")
@click.argument("service")
@click.argument("profile", required=False, default="default")
@click.option("--execute", is_flag=True, help="Actually delete the token file. Omit for a dry run.")
@click.option("--format", "output_format", type=click.Choice(["text", "json"]), default="text", show_default=True)
@click.pass_context
def token_clear(ctx: click.Context, service: str, profile: str, execute: bool, output_format: str):
    """Clear a generic runtime token file for SERVICE/PROFILE."""
    try:
        payload = _token_store(ctx).clear(service, profile, execute=execute)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    if output_format == "json":
        _echo_json(payload)
    else:
        for key, value in payload.items():
            if value not in (None, ""):
                click.echo(f"{key}={value}")


@cli.command(name="cat")
@click.argument("name", required=False)
@click.option("--no-mask", is_flag=True, help="Show sensitive values in plain text.")
@click.option("--type", "config_types", "-t", multiple=True, help="Filter config types.")
@click.pass_context
def cat_env(ctx: click.Context, name: str | None, no_mask: bool, config_types: tuple[str, ...]):
    """Print active values, or a named typed profile with -t TYPE NAME."""
    if name:
        config_cls = _require_one(config_types, "cat")
        path = _store(ctx).profile_path(config_cls, name)
        if not path.exists():
            raise click.ClickException(f"Environment file '{path}' not found.")
        config_cls.load_from_dict(_store(ctx).load_path(path))
        for field in config_cls.get_fields().values():
            click.echo(_field_line(field, no_mask))
        return

    configs = _matched_or_all(config_types)
    _ensure_registered()
    if config_types and not configs:
        raise click.ClickException(f"No configuration types matched: {', '.join(config_types)}")
    _load_all(ctx)
    for index, config_cls in enumerate(configs):
        if len(configs) > 1:
            if index:
                click.echo("")
            click.echo(f"# {config_cls.get_storage_name()}")
        for field in config_cls.get_fields().values():
            click.echo(_field_line(field, no_mask))


@cli.command(name="new")
@click.argument("name", required=False)
@click.option("--type", "config_types", "-t", multiple=True, help="Target exactly one config type.")
@click.option("--yes", "yes", "-y", is_flag=True, help="Overwrite without prompting.")
@click.pass_context
@add_interactive_option
def new_env(ctx: click.Context, name: str | None, config_types: tuple[str, ...], yes: bool, interactive: bool | None):
    """Create a named typed profile without activating it."""
    config_cls = _resolve_config_types_or_prompt(
        config_types=config_types,
        action="new",
        interactive=interactive,
        allow_multi=False,
    )[0]
    prompt_for_values = name is None
    name = _resolve_profile_name(
        name=name,
        action="new",
        interactive=interactive,
        schema=NEW_PROFILE_NAME_SCHEMA,
    )
    store = _store(ctx)
    target = store.profile_path(config_cls, name)
    if target.exists() and not yes and not ask_confirm(f"Profile '{name}' already exists. Overwrite it?", default=False):
        raise click.Abort()
    _load_all(ctx)
    if prompt_for_values:
        _configure_fields(config_cls)
    store.save_profile(config_cls, name)
    click.echo(f"Created {config_cls.get_storage_name()} profile '{target.name}'")


@cli.command(name="save")
@click.argument("name", required=False)
@click.option("--type", "config_types", "-t", multiple=True, help="Target exactly one config type.")
@click.option("--yes", "yes", "-y", is_flag=True, help="Overwrite without prompting.")
@click.pass_context
@add_interactive_option
def save_env(ctx: click.Context, name: str | None, config_types: tuple[str, ...], yes: bool, interactive: bool | None):
    """Save current active values as a named profile."""
    config_cls = _resolve_config_types_or_prompt(
        config_types=config_types,
        action="save",
        interactive=interactive,
        allow_multi=False,
    )[0]
    name = _resolve_profile_name(name=name, action="save", interactive=interactive)
    store = _store(ctx)
    target = store.profile_path(config_cls, name)
    if target.exists() and not yes and not ask_confirm(f"Profile '{name}' already exists. Overwrite?", default=False):
        raise click.Abort()
    _load_all(ctx)
    store.save_profile(config_cls, name)
    click.echo(f"Saved current {config_cls.get_storage_name()} configuration to profile '{target.name}'")


@cli.command(name="use")
@click.argument("name", required=False)
@click.option("--type", "config_types", "-t", multiple=True, help="Target exactly one config type.")
@click.pass_context
@add_interactive_option
def use_env(ctx: click.Context, name: str | None, config_types: tuple[str, ...], interactive: bool | None):
    """Activate a named profile for one config type."""
    config_cls = _resolve_config_types_or_prompt(
        config_types=config_types,
        action="use",
        interactive=interactive,
        allow_multi=False,
    )[0]
    name = _resolve_profile_name(name=name, action="use", interactive=interactive)
    try:
        target = _store(ctx).use_profile(config_cls, name)
    except FileNotFoundError:
        click.echo(f"Error: Profile '{name}' not found.", err=True)
        return
    click.echo(f"Activated {config_cls.get_storage_name()} profile '{Path(target).name}'")


@cli.command(name="delete")
@click.argument("name", required=False)
@click.option("--type", "config_types", "-t", multiple=True, help="Target exactly one config type.")
@click.option("--yes", "yes", "-y", is_flag=True, help="Delete without prompting.")
@click.pass_context
@add_interactive_option
def delete_env(ctx: click.Context, name: str | None, config_types: tuple[str, ...], yes: bool, interactive: bool | None):
    """Delete a named profile for one config type."""
    config_cls = _resolve_config_types_or_prompt(
        config_types=config_types,
        action="delete",
        interactive=interactive,
        allow_multi=False,
    )[0]
    name = _resolve_profile_name(name=name, action="delete", interactive=interactive)
    target = _store(ctx).profile_path(config_cls, name)
    if not target.exists():
        click.echo(f"Error: Profile '{name}' not found.", err=True)
        return
    if not yes and not ask_confirm(f"Delete {config_cls.get_storage_name()} profile '{target.name}'?", default=False):
        raise click.Abort()
    try:
        target = _store(ctx).delete_profile(config_cls, name)
    except FileNotFoundError:
        click.echo(f"Error: Profile '{name}' not found.", err=True)
        return
    click.echo(f"Deleted {config_cls.get_storage_name()} profile '{target.name}'")


@cli.command(name="set")
@click.argument("key_value", required=False)
@click.pass_context
@add_interactive_option
def set_env(ctx: click.Context, key_value: str | None, interactive: bool | None):
    """Set a configuration value in the matching active typed env file."""
    inputs = resolve_command_inputs(
        schema=KEY_VALUE_SCHEMA,
        provided={"key_value": key_value},
        interactive=interactive,
        usage="Usage: chatenv set [KEY=VALUE] [-i|-I]",
    )
    key_value = inputs["key_value"]
    if "=" not in key_value:
        click.echo("Error: Invalid format. Use KEY=VALUE", err=True)
        return
    key, value = key_value.split("=", 1)
    match = BaseEnvConfig.find_field(key.strip())
    if match is None:
        click.echo(f"Error: Key '{key.strip()}' not found", err=True)
        return
    config_cls, field = match
    existing_values = _store(ctx).load_active(config_cls)
    existing_values[field.env_key] = value.strip()
    _store(ctx).save_active(config_cls, existing_values)
    click.echo(f"Set {key.strip()}={value.strip()}")


@cli.command(name="get")
@click.argument("key", required=False)
@click.pass_context
@add_interactive_option
def get_env(ctx: click.Context, key: str | None, interactive: bool | None):
    """Get a configuration value from active typed env files."""
    inputs = resolve_command_inputs(
        schema=KEY_SCHEMA,
        provided={"key": key},
        interactive=interactive,
        usage="Usage: chatenv get [KEY] [-i|-I]",
    )
    key = inputs["key"]
    _load_all(ctx)
    match = BaseEnvConfig.find_field(key)
    if match is None:
        click.echo(f"Error: Key '{key}' not found", err=True)
        return
    _, field = match
    click.echo("" if field.value is None else field.value)


def _complete_test_profiles(ctx: click.Context, param: click.Parameter, incomplete: str) -> list[str]:
    """Suggest named profiles for the selected service without loading their values."""
    target = ctx.params.get("target")
    if not target or ctx.params.get("profile_option") or ctx.params.get("profile"):
        return []
    # Click skips the group callback during completion, so ctx.obj is unavailable.
    load_config_providers()
    try:
        config_cls, fixed_profile = resolve_test_target(target)
    except ValueError:
        return []
    if config_cls is None:
        return []
    paths = get_paths(ctx.find_root().params.get("home"))
    store = EnvStore(paths.envs_dir)
    candidates = []
    profile_aware = callable(getattr(config_cls, "test_profile", None))
    for name in store.list_profiles(config_cls):
        if fixed_profile is not None and fixed_profile != name:
            continue
        if profile_aware:
            try:
                normalize_test_profile(name)
            except ValueError:
                continue
        if not name.startswith(incomplete) or not name.isprintable():
            continue
        if name.strip() != name or name in {".", ".."} or "\\" in name or name.endswith(".env"):
            continue
        if param.name == "profile" and name.startswith("-"):
            continue
        path = store.profile_path(config_cls, name)
        if (profile_aware or fixed_profile is not None) and path.is_symlink():
            continue
        if path.is_file():
            candidates.append(name)
    return candidates


def _test_selector(ctx: click.Context, param: click.Parameter, values: tuple[str, ...]) -> str | None:
    """Do not let a second selector silently replace a fixed test target."""
    if len(set(values)) > 1:
        raise click.BadParameter("Conflicting values for the same option.")
    return values[0] if values else None


@cli.command(name="test")
@click.argument("profile", required=False, shell_complete=_complete_test_profiles)
@click.option("--target", "-t", multiple=True, callback=_test_selector, help="Target service to test.")
@click.option(
    "--profile", "profile_option", metavar="NAME", shell_complete=_complete_test_profiles,
    multiple=True, callback=_test_selector,
    help="Test a named profile without activating it.",
)
@click.pass_context
@add_interactive_option
def test_env(ctx: click.Context, profile: str | None, target: str | None, profile_option: str | None, interactive: bool | None):
    """Test active configuration or a named PROFILE for one target."""
    load_config_providers()
    inputs = resolve_command_inputs(
        schema=TEST_TARGET_SCHEMA,
        provided={"target": target},
        interactive=interactive,
        usage="Usage: chatenv test [PROFILE] --target TEXT [--profile NAME] [-i|-I]",
    )
    target = inputs["target"]
    try:
        config_cls, fixed_profile = resolve_test_target(target)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    if config_cls is None:
        click.echo(f"❌ Unknown target: {target}", err=True)
        click.echo("Available targets:")
        for cls in BaseEnvConfig._registry:
            aliases = ", ".join(cls._aliases)
            click.echo(f"  - {cls._title}: {aliases}")
        raise click.Abort()
    try:
        hook = getattr(config_cls, "test_profile", None)
        profile_aware = fixed_profile is not None or callable(hook)
        normalize = normalize_test_profile if profile_aware else normalize_profile_name
        selected = {normalize(value) for value in (profile, profile_option) if value is not None}
        if fixed_profile is not None:
            selected.add(fixed_profile)
        if len(selected) > 1:
            raise click.ClickException("Conflicting target, PROFILE or --profile values.")
        selected_profile = profile_option if profile_option is not None else profile
        store = _store(ctx)
        if selected and profile_aware:
            selected_profile = selected.pop()
            if store.profile_path(config_cls, selected_profile).is_symlink():
                raise click.ClickException("Named test profiles cannot be symbolic links.")
        path = store.load_config(config_cls, profile=selected_profile)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    except FileNotFoundError as exc:
        raise click.ClickException(f"Environment profile '{exc.args[0]}' not found.") from exc
    if selected_profile is not None:
        click.echo(f"Profile: {config_cls.get_storage_name()}/{path.stem}")
        if callable(hook):
            hook(profile=path.stem, home=ctx.obj["paths"].home_dir)
            return
    config_cls.test()


def _read_paste_text(value: str | None, read_stdin: bool, interactive: bool | None) -> str:
    if value is not None and read_stdin:
        raise click.ClickException("--value and --stdin cannot be used together.")
    if value is not None:
        return value
    if read_stdin:
        return sys.stdin.read()
    resolution = resolve_interactive_mode(
        interactive,
        auto_prompt_condition=True,
        respect_auto_prompt_env=True,
    )
    abort_if_force_without_tty(
        resolution.force_interactive,
        resolution.can_prompt,
        "Usage: chatenv paste [--value TEXT | --stdin] [--profile NAME] [-i|-I]",
    )
    if not resolution.need_prompt:
        raise click.ClickException(
            "paste requires --value or --stdin outside interactive mode."
        )
    click.echo("Paste env text. Finish with an empty line:")
    lines: list[str] = []
    while True:
        line = click.prompt(">", default="", show_default=False)
        if line == "":
            break
        lines.append(line)
    return "\n".join(lines)


def _summarize_paste(result: PasteResult) -> None:
    click.echo(
        f"Parsed {result.recognized_count} recognized value{'s' if result.recognized_count != 1 else ''} "
        f"in {len(result.grouped)} config type{'s' if len(result.grouped) != 1 else ''}:"
    )
    for config_cls, values in result.grouped.items():
        click.echo(f"- {config_cls.get_storage_name()}")
        for field, value in iter_fields_for_values(config_cls, values):
            shown = mask_secret(value) if field.is_sensitive else value
            click.echo(f"  - {field.env_key}='{shown}'")
    if result.unknown:
        click.echo(f"Ignored {len(result.unknown)} unknown key{'s' if len(result.unknown) != 1 else ''}:")
        for key in result.unknown:
            click.echo(f"- {key}")


def _apply_values(grouped: dict[type[BaseEnvConfig], dict[str, str]]) -> None:
    for config_cls, values in grouped.items():
        fields_by_key = {field.env_key: field for field in config_cls.get_fields().values()}
        for key, value in values.items():
            field = fields_by_key.get(key)
            if field is not None:
                field.value = value


def _confirm_paste_write(yes: bool, message: str, interactive: bool | None) -> None:
    if yes:
        return
    resolution = resolve_interactive_mode(interactive, auto_prompt_condition=True)
    abort_if_force_without_tty(
        resolution.force_interactive,
        resolution.can_prompt,
        "Usage: chatenv paste [--value TEXT | --stdin] [--profile NAME] [-i|-I]",
    )
    if not resolution.need_prompt:
        raise click.ClickException("paste requires --yes outside interactive mode.")
    if not ask_confirm(message, default=False):
        raise click.Abort()


def _resolve_paste_profile(profile: str | None, yes: bool, interactive: bool | None) -> str | None:
    if profile:
        return normalize_profile_name(profile)
    if yes:
        return None
    resolution = resolve_interactive_mode(interactive, auto_prompt_condition=True)
    abort_if_force_without_tty(
        resolution.force_interactive,
        resolution.can_prompt,
        "Usage: chatenv paste [--value TEXT | --stdin] [--profile NAME] [-i|-I]",
    )
    if not resolution.need_prompt:
        return None
    profile_name = ask_text("Profile name (leave blank to write active .env)", default="")
    if profile_name == BACK_VALUE:
        raise click.Abort()
    profile_name = str(profile_name).strip()
    return normalize_profile_name(profile_name) if profile_name else None


@cli.command(name="paste")
@click.option("--value", help="Paste content passed as an argument.")
@click.option("--stdin", "read_stdin", is_flag=True, help="Read paste content from stdin.")
@click.option("--profile", help="Write to same-named typed profiles instead of active .env files.")
@click.option("--yes", "yes", "-y", is_flag=True, help="Confirm write operations without prompting.")
@click.pass_context
@add_interactive_option
def paste_env(ctx: click.Context, value: str | None, read_stdin: bool, profile: str | None, yes: bool, interactive: bool | None):
    """Paste loose env text and import recognized keys."""
    result = parse_pasted_env_text(_read_paste_text(value, read_stdin, interactive))
    if not result.grouped:
        if result.unknown:
            click.echo(f"Ignored {len(result.unknown)} unknown key{'s' if len(result.unknown) != 1 else ''}:")
            for key in result.unknown:
                click.echo(f"- {key}")
        raise click.ClickException("No registered configuration keys found in pasted text.")
    _summarize_paste(result)

    profile_name = _resolve_paste_profile(profile, yes, interactive)
    target_desc = f"profile '{profile_name}.env'" if profile_name else "active env files"
    if profile_name:
        existing = [
            (config_cls, _store(ctx).profile_path(config_cls, profile_name))
            for config_cls in result.grouped
            if _store(ctx).profile_path(config_cls, profile_name).exists()
        ]
        if existing:
            click.echo("Existing profiles will be overwritten:")
            for config_cls, target_path in existing:
                click.echo(f"- {config_cls.get_storage_name()}: {target_path}")
    _confirm_paste_write(
        yes,
        f"Write parsed values to {target_desc} for {len(result.grouped)} config type(s)?",
        interactive,
    )

    store = _store(ctx)
    click.echo("Written values:")
    for config_cls, values in result.grouped.items():
        if profile_name:
            target = store.save_profile(config_cls, profile_name, values)
        else:
            existing_values = store.load_active(config_cls)
            existing_values.update(values)
            target = store.save_active(config_cls, existing_values)
        click.echo(f"- {config_cls.get_storage_name()}: {target}")
        for field, _ in iter_fields_for_values(config_cls, values):
            click.echo(f"  - {field.env_key}")
    click.echo(f"Configuration saved to {_envs_dir(ctx)}")


def main() -> None:
    cli()


if __name__ == "__main__":
    main()
