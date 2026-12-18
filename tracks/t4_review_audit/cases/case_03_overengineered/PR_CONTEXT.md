# PR #425: Refactor settings loader

## Summary
- Introduce modular configuration loading abstractions in `providers.py` (`ConfigSourceProtocol`, `AbstractConfigParser`, `AbstractConfigValidator`, factories, and a thread-safe singleton `ProviderRegistry`).
- Refactor `config_loader.py` to load `AppSettings` through `SettingsFacade`, `SettingsBuilder`, `SettingsLoaderStrategy`, and `SettingsHydrator`.
- Preserve existing `load_settings(path) -> AppSettings`, `ConfigError`, default values, and strict schema validation behavior.

## Goals
- Provide a structured architecture for future configuration formats, sources, and validation rules.
- Keep the public entry point `load_settings(path)` unchanged for existing callers.

## Files Changed
- `providers.py` (new)
- `config_loader.py`
