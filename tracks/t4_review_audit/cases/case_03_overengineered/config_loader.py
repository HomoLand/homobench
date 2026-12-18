"""Application JSON settings loader built on the provider pipeline."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from providers import (
    AbstractConfigParser,
    AbstractConfigValidator,
    ConfigSourceProtocol,
    ProviderError,
    ProviderRegistry,
    SourceFactory,
)


class ConfigError(ValueError):
    """Raised when application settings cannot be loaded or validated."""


@dataclass(frozen=True)
class AppSettings:
    host: str = "127.0.0.1"
    port: int = 8080
    debug: bool = False
    timeout_seconds: float = 30.0
    log_level: str = "INFO"


@dataclass(frozen=True)
class SettingsLoadContext:
    """Encapsulates target location and decoding parameters."""

    path: Path
    encoding: str = "utf-8"


class SettingsHydrator:
    """Converts normalized dictionaries into immutable AppSettings objects."""

    def hydrate(self, normalized: dict[str, Any]) -> AppSettings:
        return AppSettings(
            host=normalized["host"],
            port=normalized["port"],
            debug=normalized["debug"],
            timeout_seconds=normalized["timeout_seconds"],
            log_level=normalized["log_level"],
        )


class SettingsLoaderStrategy:
    """Executes the source -> parser -> validator -> hydrator pipeline."""

    def __init__(
        self,
        source: ConfigSourceProtocol,
        parser: AbstractConfigParser,
        validator: AbstractConfigValidator,
        hydrator: SettingsHydrator,
    ) -> None:
        self._source = source
        self._parser = parser
        self._validator = validator
        self._hydrator = hydrator

    def execute(self) -> AppSettings:
        try:
            raw = self._source.read_raw()
            parsed = self._parser.parse_raw(raw)
            normalized = self._validator.validate(parsed)
        except ProviderError as exc:
            raise ConfigError(str(exc)) from exc
        return self._hydrator.hydrate(normalized)


class SettingsBuilder:
    """Fluent builder assembling a SettingsLoaderStrategy."""

    def __init__(self) -> None:
        self._context: SettingsLoadContext | None = None
        self._registry: ProviderRegistry = ProviderRegistry.get_instance()
        self._parser_name: str = "json"
        self._validator_name: str = "default"
        self._hydrator: SettingsHydrator = SettingsHydrator()

    def with_context(self, context: SettingsLoadContext) -> SettingsBuilder:
        self._context = context
        return self

    def with_registry(self, registry: ProviderRegistry) -> SettingsBuilder:
        self._registry = registry
        return self

    def with_parser_name(self, parser_name: str) -> SettingsBuilder:
        self._parser_name = parser_name
        return self

    def with_validator_name(self, validator_name: str) -> SettingsBuilder:
        self._validator_name = validator_name
        return self

    def build(self) -> SettingsLoaderStrategy:
        if self._context is None:
            raise ConfigError("SettingsLoadContext is required")
        try:
            source = SourceFactory.create(
                path=self._context.path,
                encoding=self._context.encoding,
            )
            parser = self._registry.get_parser(self._parser_name)
            validator = self._registry.get_validator(self._validator_name)
        except ProviderError as exc:
            raise ConfigError(str(exc)) from exc
        return SettingsLoaderStrategy(
            source=source,
            parser=parser,
            validator=validator,
            hydrator=self._hydrator,
        )


class SettingsFacade:
    """High-level entry point coordinating context creation and strategy execution."""

    def __init__(self, registry: ProviderRegistry | None = None) -> None:
        self._registry = registry if registry is not None else ProviderRegistry.get_instance()

    def load(self, path: str | Path, encoding: str = "utf-8") -> AppSettings:
        context = SettingsLoadContext(path=Path(path), encoding=encoding)
        strategy = (
            SettingsBuilder()
            .with_context(context)
            .with_registry(self._registry)
            .with_parser_name("json")
            .with_validator_name("default")
            .build()
        )
        return strategy.execute()


def load_settings(path: str | Path) -> AppSettings:
    """Read and validate application settings from a JSON file."""
    return SettingsFacade().load(path)
