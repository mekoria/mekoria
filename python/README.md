# mekoria

The Mekoria open format as code: models for each record type, validators,
export reading and writing, a connector SDK and a command-line tool.

**Status:** pre-release. The package installs and `mekoria --version` runs.
The models, validators and export tools are not implemented yet.

## Development

```sh
uv sync
uv run ruff check
uv run ruff format --check
uv run pytest
```

Requires Python 3.11 or later.

## License

Apache License 2.0.
