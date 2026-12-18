"""Provider abstractions, factories, and registry for settings loading."""

from __future__ import annotations

from abc import ABC, abstractmethod
import json
import math
from pathlib import Path
import threading
from typing import Any, Protocol


class ProviderError(ValueError):
    """Raised when configuration reading, parsing, or validation fails."""


ALLOWED_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
ALLOWED_KEYS = frozenset({"host", "port", "debug", "timeout_seconds", "log_level"})


class ConfigSourceProtocol(Protocol):
    """Protocol implemented by raw configuration sources."""

    def read_raw(self) -> str:
        """Read the raw configuration payload as text."""


class ConfigSourceAdapter:
    """Adapts a filesystem Path to ConfigSourceProtocol."""

    def __init__(self, path: Path, encoding: str = "utf-8") -> None:
        self._path = path
        self._encoding = encoding

    def read_raw(self) -> str:
        try:
            return self._path.read_text(encoding=self._encoding)
        except OSError as exc:
            raise ProviderError(f"failed to read config file {self._path}: {exc}") from exc


class AbstractConfigParser(ABC):
    """Abstract base class for configuration payload parsers."""

    @abstractmethod
    def parse_raw(self, raw: str) -> dict[str, Any]:
        """Parse raw text into a top-level mapping."""


class JsonConfigParser(AbstractConfigParser):
    """JSON implementation of AbstractConfigParser."""

    def parse_raw(self, raw: str) -> dict[str, Any]:
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ProviderError(f"invalid json config: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ProviderError("config root must be a JSON object")
        return parsed


class AbstractConfigValidator(ABC):
    """Abstract base class for configuration schema validators."""

    @abstractmethod
    def validate(self, data: dict[str, Any]) -> dict[str, Any]:
        """Validate and normalize parsed configuration values."""


class DefaultSchemaValidator(AbstractConfigValidator):
    """Validates application settings against the built-in schema."""

    def validate(self, data: dict[str, Any]) -> dict[str, Any]:
        unknown = set(data.keys()) - ALLOWED_KEYS
        if unknown:
            raise ProviderError(f"unknown config keys: {sorted(unknown)}")

        host = data.get("host", "127.0.0.1")
        port = data.get("port", 8080)
        debug = data.get("debug", False)
        timeout_seconds = data.get("timeout_seconds", 30.0)
        log_level = data.get("log_level", "INFO")

        if not isinstance(host, str) or not host.strip():
            raise ProviderError("host must be a non-empty string")
        if not isinstance(port, int) or isinstance(port, bool) or not (1 <= port <= 65535):
            raise ProviderError("port must be an integer in [1, 65535]")
        if not isinstance(debug, bool):
            raise ProviderError("debug must be a boolean")
        if (
            not isinstance(timeout_seconds, (int, float))
            or isinstance(timeout_seconds, bool)
            or not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0
        ):
            raise ProviderError("timeout_seconds must be a finite positive number")
        if not isinstance(log_level, str) or log_level not in ALLOWED_LOG_LEVELS:
            raise ProviderError(f"log_level must be one of {sorted(ALLOWED_LOG_LEVELS)}")

        return {
            "host": host.strip(),
            "port": port,
            "debug": debug,
            "timeout_seconds": float(timeout_seconds),
            "log_level": log_level,
        }


class SourceFactory:
    """Factory creating configuration source adapters."""

    @staticmethod
    def create(path: Path, encoding: str = "utf-8") -> ConfigSourceProtocol:
        return ConfigSourceAdapter(path=path, encoding=encoding)


class ParserFactory:
    """Factory creating JSON configuration parsers."""

    @staticmethod
    def create() -> AbstractConfigParser:
        return JsonConfigParser()


class ValidatorFactory:
    """Factory creating schema validators."""

    @staticmethod
    def create() -> AbstractConfigValidator:
        return DefaultSchemaValidator()


class ProviderRegistry:
    """Thread-safe singleton registry mapping provider names to instances."""

    _instance: ProviderRegistry | None = None
    _class_lock = threading.Lock()

    def __new__(cls) -> ProviderRegistry:
        if cls._instance is None:
            with cls._class_lock:
                if cls._instance is None:
                    instance = super().__new__(cls)
                    instance._rw_lock = threading.Lock()
                    instance._parsers: dict[str, AbstractConfigParser] = {
                        "json": ParserFactory.create()
                    }
                    instance._validators: dict[str, AbstractConfigValidator] = {
                        "default": ValidatorFactory.create()
                    }
                    cls._instance = instance
        return cls._instance

    @classmethod
    def get_instance(cls) -> ProviderRegistry:
        """Return the singleton registry instance."""
        return cls()

    @classmethod
    def reset_for_tests(cls) -> None:
        """Reset the singleton instance for isolated unit testing."""
        with cls._class_lock:
            cls._instance = None

    def register_parser(self, name: str, parser: AbstractConfigParser) -> None:
        with self._rw_lock:
            self._parsers[name] = parser

    def get_parser(self, name: str) -> AbstractConfigParser:
        with self._rw_lock:
            parser = self._parsers.get(name)
        if parser is None:
            raise ProviderError(f"unknown parser: {name}")
        return parser

    def register_validator(self, name: str, validator: AbstractConfigValidator) -> None:
        with self._rw_lock:
            self._validators[name] = validator

    def get_validator(self, name: str) -> AbstractConfigValidator:
        with self._rw_lock:
            validator = self._validators.get(name)
        if validator is None:
            raise ProviderError(f"unknown validator: {name}")
        return validator
