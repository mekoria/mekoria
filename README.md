# Mekoria

Mekoria records which version of a document a team sent, and why. It runs in
the customer's own environment and stores what it captures in an open format.

**Status:** pre-release. The repository holds the project layout and rules. The
spec and the `mekoria` Python package are in progress, and nothing here is
ready for use yet.

## They exploit it. We can't.

A vendor that hosts your data can read it, lock you out of it, make leaving
expensive and change the software under you. Mekoria is built so that we
cannot do any of the four, and so that you can check this yourself.

| Guarantee | What it means |
|---|---|
| **Read** | Your records and files are in an open, documented format: JSON Lines with JSON Schema for records, OCFL for content. Each stored file is encrypted under its own key, and you read files outside Mekoria through an export; the cipher is not specified yet (spec section 7.5). The tools that read and validate the format are open source and work without our system. |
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
| [`connectors/`](connectors/) | Open connectors: email, file server, git. |
| [`deploy/`](deploy/) | Docker Compose, image build, signing. |
| [`docs/decisions/`](docs/decisions/) | Decision records. |

## Contributing

Contributions are accepted under the Developer Certificate of Origin, not a
contributor license agreement. See [CONTRIBUTING.md](CONTRIBUTING.md).

To report a vulnerability, see [SECURITY.md](SECURITY.md).

## License

[Apache License 2.0](LICENSE).
