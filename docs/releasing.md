# Release the Python package

A tag such as `python-v0.1.0` publishes the `mekoria` package to PyPI, and then
makes a GitHub release with the same files. The spec has its own tags, such as
`spec-v0.1`, and they publish nothing.

Before the first release, make the settings below. GitHub does not say if one
is missing. If the environment `pypi` does not exist, GitHub creates it without
any protection, and the first tag publishes with no approval.

## Settings on GitHub

A tag runs the workflow files of its own commit, also if that commit is not on
`main`. The checks in the workflow therefore find mistakes, and only these
settings stop a person who can push to the repository.

1. Make the repository public. On the Free, Pro and Team plans, GitHub has
   required reviewers only for public repositories.
2. Add an environment named `pypi`:
   - Add the maintainers as required reviewers.
   - Turn off **Allow administrators to bypass configured protection rules**.
   - Under **Deployment branches and tags**, allow only tags that match
     `python-v*`.
   - Turn on **Prevent self-review** if there are two maintainers or more. With
     one, nobody could approve a release.
3. Add two tag rulesets for `python-v*`. One ruleset is not enough, because its
   bypass list applies to all of its rules:
   - The first restricts creations. Its bypass list has the roles Maintain and
     Repository admin.
   - The second restricts updates and deletions. Its bypass list is empty.
4. Add a branch ruleset for `main` that requires a pull request with passing
   checks, and that blocks force pushes and deletions.
5. Under **Settings**, in the section **Releases**, select **Enable release
   immutability**. Nobody can then change the files of a GitHub release, and
   GitHub signs a list of their hashes. This applies only to later releases.

## Settings on PyPI

PyPI knows the workflow as a
[trusted publisher](https://docs.pypi.org/trusted-publishers/), so there is no
API token to store. Under **Publishing** in the sidebar of your account, add a
pending publisher for GitHub Actions:

| Field | Value |
|---|---|
| PyPI project name | `mekoria` |
| Owner | `mekoria` |
| Repository name | `mekoria` |
| Workflow name | `release.yml` |
| Environment name | `pypi` |

The first release creates the project on PyPI, and the pending publisher then
becomes a normal one. Until that release, the name `mekoria` is not reserved.

## Make a release

1. Set the version in a pull request, and merge it into `main`:

   ```sh
   cd python
   uv version 0.1.0a1
   cd ../core
   uv lock
   ```

   This changes `python/pyproject.toml` and both `uv.lock` files. The one in
   `core/` has the version too, and CI fails if it is another one.

2. Tag the commit that `main` has after the merge, and push the tag:

   ```sh
   git switch main
   git pull --ff-only
   git tag -s python-v0.1.0a1 -m "mekoria 0.1.0a1"
   git push origin python-v0.1.0a1
   ```

   Do not make the release on GitHub's web page. It would be public before CI
   has run, and the workflow could not make its own.

3. Wait for the run of the [`Release`](../.github/workflows/release.yml)
   workflow to ask for approval. Before you approve it, check that:
   - you or another maintainer pushed the tag;
   - the commit of the run is in the history of `main` on GitHub, as the result
     of the pull request from step 1;
   - the jobs `tag` and `ci` are there and passed.

The job `tag` checks that the tag matches the version and that its commit is on
`main`. The job `ci` runs all of CI, builds the package, and installs and runs
the wheel. After the approval, the workflow publishes the files of that build,
each with a signed attestation that names this repository and the workflow.

The job `github-release` then makes the GitHub release. It attaches the same
files and a software bill of materials (SBOM), which
[Syft](https://github.com/anchore/syft) makes in CI. The SBOM lists the Python
packages that a new install had when CI ran, on Linux with Python 3.14. It does
not list the Rust libraries in `pydantic-core`, which has its own SBOM in its
wheel. You can edit the notes of the release afterwards.

With the setting for release immutability, a person who downloaded one of these
files from the GitHub release can check it. The command needs a GitHub account
and `gh auth login`:

```sh
gh release verify-asset python-v<version> mekoria-<version>.tar.gz --repo mekoria/mekoria
```

It cannot check the "Source code" archives. GitHub makes those itself, from the
whole repository, and they are not the source archive on PyPI.

## If a release fails

- **A job failed before the approval.** Nothing was published. If the network
  failed, re-run the failed jobs. If the commit is wrong, use a new version: the
  tag rulesets do not let you move the tag.
- **The upload stopped halfway.** Use **Re-run failed jobs**, which uploads the
  same files. PyPI accepts a file again if its bytes are the same. Do not use
  **Re-run all jobs**, which builds the files again: PyPI refuses a file that
  has a name it knows and other bytes.
- **The package is on PyPI, and the job `github-release` failed.** Use **Re-run
  failed jobs**, which runs only that job again. GitHub allows this for 30 days.
  If the job fails again, make the release by hand from the files of the run,
  which GitHub keeps for 90 days:

  ```sh
  gh run download <run-id> --repo mekoria/mekoria --name package --name sbom --dir release
  gh release create python-v<version> release/*/* --repo mekoria/mekoria \
    --verify-tag --title "mekoria <version>" --generate-notes --prerelease
  ```

  There must be three files in `release`. Leave out `--prerelease` if the
  version is not an alpha, a beta or a release candidate.
- **GitHub refuses the release because an immutable release had the same tag.**
  This version cannot have a GitHub release. The package on PyPI is not
  affected, so do nothing. For the same reason, never delete a published GitHub
  release.
- **The release is published, and it is wrong.** Yank it on PyPI, say so in the
  notes of the GitHub release, and publish a new version.
