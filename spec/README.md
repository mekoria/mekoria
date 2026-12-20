# Mekoria spec

The open format. It defines the record types, the export, the content layer and
the checks a validator makes. Encryption is not specified. The files here are a
draft of version 0.2. The published version is
[0.1](https://github.com/mekoria/mekoria/tree/spec-v0.1/spec).

| File | Contents |
|---|---|
| [`spec.md`](spec.md) | The specification |
| [`schema/`](schema/) | JSON Schema (draft 2020-12) for each record type, for the two export files and for a checkpoint |
| [`context.jsonld`](context.jsonld) | JSON-LD context that maps record fields to W3C PROV |
| [`vocab.ttl`](vocab.ttl) | The Mekoria classes and their PROV superclasses |
| [`examples/`](examples/) | One valid record of each type, the manifest and tree file of an export that holds them, and a whole example export, the golden bag |

The tests in [`../python/tests/`](../python/tests/) whose names start with
`test_spec_` check the schemas, the context and the vocabulary against the
examples. They also compare `spec.md` with the schemas: the fields and the types in
its tables of fields, the values that these tables list, the Events that it shows,
and its rules for file names.

## Versioning

The spec has its own version, separate from software releases.

- Spec versions are tagged `spec-vMAJOR.MINOR`, for example `spec-v0.1`. The
  files under a tag do not change, so a correction gets a new version.
- Before version 1.0, files that follow one version may not conform to the next.
- [CHANGELOG.md](CHANGELOG.md) lists what changed in each spec version.
- Every record carries a `spec_version` field, so a reader knows which version
  of the spec a record follows.
- A software release states which spec versions it reads and writes.
- The schemas of each version are on `mekoria.dev`, at the URLs in their `$id`.
  [`deploy/schemas/`](../deploy/schemas/) puts them there.

This folder moves to its own repository, with its history, when the first of
these happens: the spec reaches 1.0, someone else writes a reader or writer, or
governance moves to a neutral body.
