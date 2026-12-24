# Contributing

## Sign your commits (DCO)

Every commit must carry a `Signed-off-by` line that matches the commit author:

```
Signed-off-by: Your Name <you@example.com>
```

`git commit -s` adds it. By signing off you certify the
[Developer Certificate of Origin 1.1](https://developercertificate.org/): you
wrote the change or have the right to submit it under the project's license.

The `DCO` workflow checks every commit in a pull request, merge commits
included, and fails if a sign-off is missing. `git merge --signoff` signs a
merge commit. GitHub's **Update branch** button makes a merge commit with no
sign-off, so update a pull request by rebasing instead. To add a sign-off to
commits you already made:

```sh
git rebase --signoff main
git push --force-with-lease
```

There is no contributor license agreement. You keep the copyright on your
contribution and license it under Apache 2.0, like the rest of the repository.
[docs/decisions/0001-open-core.md](docs/decisions/0001-open-core.md) gives the
reason.

## Python package

The package lives in `python/` and uses [uv](https://docs.astral.sh/uv/).

```sh
cd python
uv sync
uv run ruff check
uv run ruff format --check
uv run ty check
uv run pytest
```

The package opens no network connection itself: the mail connector uses one that the
caller opened. A test fails if the code it runs uses a socket, and CI also runs the
installed package under `strace`, which sees native code and other processes too.

[docs/releasing.md](docs/releasing.md) says how maintainers publish the package
to PyPI.

## Core

The store lives in `core/`, and has the same commands. Its tests also need the
programs of PostgreSQL: see [core/README.md](core/README.md#develop).

## Spec changes

The spec in `spec/` has its own version and changelog. A change to the format
updates `spec/CHANGELOG.md` in the same pull request.

## Security

Report vulnerabilities privately. See [SECURITY.md](SECURITY.md).
