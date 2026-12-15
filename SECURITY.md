# Security policy

## Reporting a vulnerability

Report vulnerabilities through GitHub's private vulnerability reporting: open
the repository's **Security** tab and choose **Report a vulnerability**. The
report is visible only to the maintainers.

Do not open a public issue or pull request for a vulnerability.

Include what you can of:

- the affected component (`spec/`, `python/`, `core/`, `connectors/`, `deploy/`)
  and its version or commit
- steps to reproduce, or a proof of concept
- what an attacker gains

We confirm receipt, tell you whether we accept the report, and credit you in
the fix's release notes unless you ask us not to.

## Scope

In scope: the code and release artifacts of this repository, including the
`mekoria` package on PyPI and published container images.

A finding counts as a vulnerability here if it breaks one of the project's
guarantees, even when it would be ordinary behavior in other software. Examples:

- the running system contacts a host outside its documented allowlist
- an update is accepted without a valid signature
- a user can read a document they cannot read in the source system
- an export omits or alters records without labelling the gap

## Supported versions

There is no released version yet. From the first release, the latest release
receives security fixes.
