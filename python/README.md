# mekoria

The Mekoria open format as code: models for each record type, validators,
export reading and writing, a connector SDK and a command-line tool.

**Status:** pre-release. `mekoria validate` works. The models, export reading
and writing, the connector SDK, `mekoria inspect` and `mekoria schema` are not
implemented yet.

## Validate an export

```sh
mekoria validate path/to/export
```

This makes the checks that section 8 of the
[spec](https://github.com/mekoria/mekoria/blob/main/spec/spec.md) names. If you
have several exports of one cell, give them all in one command, so that each is
checked against the others.

| Result | Exit status | Meaning |
|---|---|---|
| `valid` | 0 | Every check was made, and none failed. |
| `invalid` | 1 | At least one check failed. |
| none | 2 | There is no result: for example, the path is not a directory, or the export follows another version of the spec. |
| `incomplete` | 3 | No check failed, and some were not made, for example because an earlier export is missing. |

- `--json` prints the report as JSON, and `--all` prints every finding.
- `--head EXPORT_ID=HASH` gives the cell's chain hash at the time of an export,
  if you have it from somewhere else. The validator compares it with the export.

The validator reads only files inside the directories you give it, does not
follow symbolic links, and opens no network connection.

From Python:

```python
from mekoria.validate import validate

report = validate(["path/to/export"])
print(report.result)
for finding in report.failed:
    print(finding.name, finding.where, finding.message)
```

## Development

```sh
uv sync
uv run ruff check
uv run ruff format --check
uv run ty check
uv run pytest
```

Requires Python 3.11 or later.

## License

Apache License 2.0.
