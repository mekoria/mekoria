# Release the Python package

A tag such as `python-v0.1.0` publishes the `mekoria` package to PyPI. The
spec has its own tags, such as `spec-v0.1`, and they publish nothing.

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
   ```

   This changes `pyproject.toml` and `uv.lock`.

2. Tag the commit that `main` has after the merge, and push the tag:

   ```sh
   git switch main
   git pull --ff-only
   git tag -s python-v0.1.0a1 -m "mekoria 0.1.0a1"
   git push origin python-v0.1.0a1
   ```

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

## If a release fails

- **A job failed before the approval.** Nothing was published. If the network
  failed, re-run the failed jobs. If the commit is wrong, use a new version: the
  tag rulesets do not let you move the tag.
- **The upload stopped halfway.** Use **Re-run failed jobs**, which uploads the
  same files. PyPI accepts a file again if its bytes are the same. Do not use
  **Re-run all jobs**, which builds the files again: PyPI refuses a file that
  has a name it knows and other bytes.
- **The release is published, and it is wrong.** Yank it on PyPI, and publish a
  new version.
