# Mekoria

Mekoria records which version of a document a team sent, and why. It runs in
the customer's own environment and stores what it captures in an open format.

**Status:** alpha. The [`mekoria` Python package](python/) works: it validates,
reads and writes exports, and has an SDK for connectors, with one for folders and
one for sent mail. It follows version 0.2 of the [spec](spec/). The next versions
can still change the format and the API in ways that are not compatible. Of the
system itself, only a part of the [store](core/) works: it keeps records in
PostgreSQL and the content of files in an encrypted directory, and writes exports
of both. The rest of the store, the other connectors and the deployment are not
implemented yet.

## They exploit it. We can't.

A vendor that hosts your data can read it, lock you out of it, make leaving
expensive and change the software under you. Mekoria is built so that we
cannot do any of the four, and so that you can check this yourself.

| Guarantee | What it means |
|---|---|
| **Read** | Your records and files are in an open, documented format: JSON Lines with JSON Schema for records, OCFL for content. Each stored file is encrypted under its own key, and you read files outside Mekoria through an export, which has them as they were. The cipher is not part of the spec (section 7.5); [decision 0005](docs/decisions/0005-content-keys.md) describes the one that the store uses. The tools that read and validate the format are open source and work without our system. |
| **Cut-off** | The system keeps running without us. The core never asks our servers for permission to run and calls nothing outside an allowlist you can inspect. An expired license slows the system to read-only and never shuts it down. |
| **Leave** | One command exports every record and all the content the system stores to a BagIt bag in the open format. The export and import tools are open source. |
| **Push** | We cannot push changes to you. Releases are signed, and you pull an update when you choose. For a release built from this repository, anyone can check which public commit produced it. |

The split between open and proprietary code, and the rules we bind ourselves
to, are in [docs/decisions/0001-open-core.md](docs/decisions/0001-open-core.md).

## Layout

| Path | Contents |
|---|---|
| [`spec/`](spec/) | The open format: JSON Schema and spec documents. Versioned on its own, with tags such as `spec-v0.1`. |
| [`python/`](python/) | The `mekoria` PyPI package: models, validators, export reading and writing, connector SDK, CLI. |
| [`core/`](core/) | Store engine, triage core, policy checks and signature verification. |
| [`deploy/`](deploy/) | Docker Compose, image build, signing. |
| [`docs/axiomatic.md`](docs/axiomatic.md) | What the system must do, what we chose for it, and which choice has an effect on what. |
| [`docs/decisions/`](docs/decisions/) | Decision records. |
| [`GLOSSARY.md`](GLOSSARY.md) | The words that are not part of the format. |

## Contributing

Contributions are accepted under the Developer Certificate of Origin, not a
contributor license agreement. See [CONTRIBUTING.md](CONTRIBUTING.md).

To report a vulnerability, see [SECURITY.md](SECURITY.md).

## License

[Apache License 2.0](LICENSE).
