from __future__ import annotations

from collections.abc import Mapping

from .fields import BaseEnvConfig, normalize_profile_name
from .tokens import normalize_token_profile


def _test_aliases(target: str) -> list[tuple[type[BaseEnvConfig], str]]:
    matches = []
    for cls in BaseEnvConfig._registry:
        aliases = getattr(cls, "_test_profile_aliases", None)
        if isinstance(aliases, Mapping):
            matches.extend(
                (cls, profile) for alias, profile in aliases.items()
                if isinstance(alias, str) and alias.lower() == target
            )
    return matches


def normalize_test_profile(name: str) -> str:
    """Use one canonical file and runtime key for profile-aware tests."""
    if not isinstance(name, str) or name != name.strip():
        raise ValueError("Invalid test profile name.")
    profile = normalize_profile_name(name)
    if profile.lower().endswith(".env"):
        raise ValueError("Invalid test profile name.")
    return normalize_token_profile(profile)


def resolve_test_target(target: str) -> tuple[type[BaseEnvConfig] | None, str | None]:
    """Match an exact service selector before an exact, test-only profile alias."""
    key = target.strip().lower()
    ordinary = BaseEnvConfig.get_config_by_alias(key)
    aliases = _test_aliases(key)
    if not aliases:
        return ordinary, None
    if len(aliases) > 1 or (ordinary is not None and aliases[0][0] is not ordinary):
        raise ValueError("Ambiguous test target. Use a unique service name.")
    if ordinary is not None:
        return ordinary, None
    cls, profile = aliases[0]
    return cls, normalize_test_profile(profile)


def resolve_config_types(config_types: tuple[str, ...] | list[str] | None) -> list[type[BaseEnvConfig]] | None:
    if not config_types:
        return None
    normalized = [item.lower() for item in config_types]
    candidates = []
    for config_cls in BaseEnvConfig._registry:
        title = getattr(config_cls, "_title", config_cls.__name__).lower()
        aliases = [alias.lower() for alias in getattr(config_cls, "_aliases", [])]
        storage_name = config_cls.get_storage_name().lower()
        candidates.append((config_cls, [title, storage_name, *aliases]))

    selected: set[type[BaseEnvConfig]] = set()
    for item in normalized:
        exact = [config_cls for config_cls, names in candidates if item in names]
        if exact:
            selected.update(exact)
        elif not _test_aliases(item):
            # A test shortcut must not accidentally select another service by prefix.
            selected.update(
                config_cls
                for config_cls, names in candidates
                if any(name.startswith(item) for name in names)
            )
    return [config_cls for config_cls in BaseEnvConfig._registry if config_cls in selected]


def require_single_config(config_types: tuple[str, ...] | list[str] | None, action: str) -> type[BaseEnvConfig]:
    if not config_types:
        raise ValueError(f"{action} requires --type/-t to select exactly one config type.")
    matched = resolve_config_types(config_types) or []
    if len(matched) != 1:
        names = ", ".join(config_cls.get_storage_name() for config_cls in matched) or "none"
        raise ValueError(f"{action} requires exactly one config type. Matched: {names}")
    return matched[0]
