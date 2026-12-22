# Shared CI/CD Workflows

Reusable GitHub Actions workflows for multi-language security auditing, container builds, and registry pushes.

## Structure

```
.github/workflows/     Reusable workflows (called by app repos)
scripts/               check-vulns.py, check-secrets.sh, check-hygiene-diff.sh, weekly-health-report.py
examples/              Drop-in caller for app repos (app-ci.yml)
runner/                Self-hosted GitHub Actions runner setup (ARC)
```

## Security & Quality Checks

Auto-detects project language or specify explicitly. Supports comma-separated values for monorepos (e.g. `go,node`).

| Language | Lint | Format / Typecheck | Tests |
|----------|------|--------------------|-------|
| Node.js | `npm run lint` (if configured) | `npm run typecheck` (if configured) | `npm test` (if non-stub) |
| Go | `go mod verify`, `go vet ./...` | - | `go test ./...`, `go test -race ./...` |
| Python (uv) | `ruff check .` | `ruff format --check .` | `pytest` |

Vulnerability scanning is not part of this job; `vuln-check.yml` does it.

### Python pipeline (uv-based)

Reads tool config from `pyproject.toml` (`[tool.ruff]`, `[tool.pytest]`).
Installs `--group dev` dependencies so all dev tools are available.

Pipeline order:
1. `uv sync --frozen --group dev` (falls back to `uv sync --group dev` or `requirements.txt`)
2. `ruff check .` - lint (blocking when `strict-lint: true`, default)
3. `ruff format --check .` - formatting (blocking when `strict-lint: true`, default)
4. `pytest` - tests (fails if `tests/` or `test/` exists and `pytest` is missing)

## Shared Workflows

### `build-and-push.yml`

Full pipeline: language detection -> lint -> test -> Docker build -> push to registry.

**Inputs:**

| Input | Required | Default | Description |
|-------|----------|---------|-------------|
| `runner-label` | yes | - | Self-hosted runner label (ARC scale set name) |
| `image-name` | yes | - | Docker image name |
| `language` | no | `auto` | `node`, `go`, `python`, or comma-separated |
| `dockerfile` | no | `./Dockerfile` | Dockerfile path |
| `context` | no | `.` | Docker build context |
| `registry` | no | `localhost:5000` | Container registry (use IP for DinD) |
| `audit-level` | no | `high` | Deprecated, accepted and ignored |
| `platforms` | no | empty | Comma-separated target platforms (empty = single-arch) |
| `skip-audit` | no | `false` | Skip the lint and test job |
| `strict-lint` | no | `true` | Fail audit on Python ruff lint/format errors |
| `node-working-directory` | no | `.` | Working dir for Node.js (monorepo support) |
| `go-working-directory` | no | `.` | Working dir for Go, i.e. where `go.mod` lives (multi-image repo support) |

### `vuln-check.yml`
The pull request gate for known vulnerabilities. Runs `scripts/check-vulns.py`
from this repository's main branch against the caller's checkout. It blocks
on high or critical advisories in dependencies that ship: `npm audit
--omit=dev` for each `package-lock.json`, the uv project without its dev
group, hashed requirements locks as written (other requirements files are
resolved first), and Go code reachable per `govulncheck`. Dev and test
findings are printed, not blocking, unless `all-deps: true`. pip-audit and
govulncheck carry no severity, so the script looks each advisory up in OSV
and GitHub's advisory database; a finding with no known severity blocks.

```yaml
  vuln-check:
    uses: munhiny/berty-cicd/.github/workflows/vuln-check.yml@main
    with:
      runner-label: arc-runner-my-app
```

Accepted risks go in `.vuln-ignore` at the repository root, one per line,
with an expiry after which the line stops applying:

```
GHSA-xxxx-xxxx-xxxx 2026-12-31 parser not reachable from the server; upgrade blocked on upstream
```

Run it locally from any repository:

```bash
python3 <path-to-berty-cicd>/scripts/check-vulns.py          # exit 0 clean, 1 blocking, 2 could not run
python3 <path-to-berty-cicd>/scripts/test_check_vulns.py     # its offline tests
```

### `sync-image-sha.yml`

Post-build: opens (or updates) a pull request against a GitOps repo that
bumps a manifest's image tag to the commit SHA that was just built and
pushed. Intended to run as a job in the same workflow as
`build-and-push.yml`, after the build succeeds.

Only the newest image of an app waits to deploy: when it opens a pull request
it closes any older open bump pull request for the same app (branch
`k8s/bump-<first image name>-<12-char sha>`). In munhiny/berty-k8s a bump
pull request that changes nothing but image tags merges itself once its CI
is green (`.github/workflows/auto-merge-image-bumps.yml` there), so a merge
to an app's main deploys the new image without a manual step.

**Inputs:**

| Input | Required | Default | Description |
|-------|----------|---------|-------------|
| `runner-label` | yes | - | Self-hosted runner label (ARC scale set name) |
| `gitops-repo` | yes | - | GitOps repo to open the pull request against, e.g. `owner/repo` |
| `manifest-path` | yes | - | Path within the GitOps repo to the manifest, e.g. `apps/my-app/app.yaml` |
| `image-name` | yes | - | Image name as it appears in the manifest, e.g. `my-app`; several names separated by spaces are pinned to the same SHA in one pull request (e.g. `my-app-backend my-app-frontend`) |
| `registry-host` | yes | - | Registry host prefix as written in the manifest, e.g. `registry.local:5000` |
| `image-sha` | no | `github.sha` | Full 40-character commit SHA to pin the manifest to |

**Secrets:**

| Secret | Required | Description |
|--------|----------|--------------|
| `gitops-token` | no | Fine-grained PAT for the GitOps repo. If empty, the sync is skipped with a warning annotation instead of failing the run. |

**Activating the sync (one-time, per caller repo):**

1. Create a fine-grained personal access token scoped to the GitOps repo
   only, with permissions: Contents (read and write), Pull requests
   (read and write).
2. In the caller repo (not the GitOps repo), add the token as a repository
   secret, e.g. `K8S_SYNC_TOKEN` (Settings > Secrets and variables >
   Actions > New repository secret).
3. Pass it through in the caller workflow as shown below. Until the
   secret exists, every run emits a `::warning::` annotation and exits 0
   without touching the GitOps repo - the sync job is safe to wire in
   ahead of time.

**Behavior notes:**

- The branch name is content-addressed (`k8s/bump-<first-image-name>-<first-12-chars-of-sha>`),
  so re-running the sync for the same commit updates the existing pull
  request instead of opening a duplicate.
- If the manifest is already pinned to the target SHA, the job exits
  successfully with a `::notice::` annotation and opens no pull request -
  this is the expected steady state when a build re-runs without a code
  change.
- The job never merges the pull request it opens; that still goes through
  the GitOps repo's normal branch protection and review.

Example caller job (add alongside the `build` job in the same workflow):

```yaml
jobs:
  build:
    uses: <owner>/cicd/.github/workflows/build-and-push.yml@main
    with:
      runner-label: arc-runner-my-app
      image-name: my-app
      registry: ${{ vars.REGISTRY }}

  sync:
    needs: build
    if: github.ref == 'refs/heads/main'
    uses: <owner>/cicd/.github/workflows/sync-image-sha.yml@main
    with:
      runner-label: arc-runner-my-app
      gitops-repo: <owner>/k8s
      manifest-path: apps/my-app/app.yaml
      image-name: my-app
      registry-host: registry.local:5000
    secrets:
      gitops-token: ${{ secrets.K8S_SYNC_TOKEN }}
```

### `code-health.yml`

Pull-request blocking code health gate. Runs pinned `scripts/check-secrets.sh`,
shared `scripts/check-hygiene-diff.sh` (plain ASCII and no disallowed internal
references), `shellcheck -S warning` on tracked `*.sh` files, `hadolint` on
tracked `*Dockerfile*` files (when `hadolint` or `docker` is available), and
language checks (Python: `ruff`, McCabe complexity `max-cc`, `mypy` if
configured, `vulture` with optional `.github/dead-code-baseline.txt`; Go:
`gofmt -l`, `go vet`, `go test -race`; Node: `npm run lint`, `tsc --noEmit`,
`npm test`).

**Inputs:**

| Input | Required | Default | Description |
|-------|----------|---------|-------------|
| `runner-label` | yes | - | Self-hosted runner label (ARC scale set name) |
| `language` | no | `auto` | `python`, `go`, `node`, or comma-separated |
| `secrets-profile` | no | `code` | `code` or `network` profile for `check-secrets.sh` |
| `dead-code` | no | `true` | Run `vulture` dead-code check on Python repos |
| `max-cc` | no | `15` | Max Python McCabe cyclomatic complexity (`0` disables) |
| `cicd-ref` | no | `main` | Ref of `munhiny/berty-cicd` to fetch shared scripts from |

### `weekly-health.yml`

Scheduled weekly repository health audit. Runs `scripts/weekly-health-report.py`
to scan for files > 800 LOC, Python functions with AST CC > 15, `.vuln-ignore`
entries expired or expiring within 14 days, remaining entries in
`.github/dead-code-baseline.txt`, floating Docker `:latest` tags, unpinned
GitHub Action tags (`@v4`/`@v5`), and workflow jobs missing `timeout-minutes`.
Writes a Markdown summary to `$GITHUB_STEP_SUMMARY` and optionally maintains a
single rolling `[weekly-health]` issue when `open-issue: true`.

**Inputs:**

| Input | Required | Default | Description |
|-------|----------|---------|-------------|
| `runner-label` | yes | - | Self-hosted runner label (ARC scale set name) |
| `cicd-ref` | no | `main` | Ref of `munhiny/berty-cicd` to fetch the script from |
| `max-loc` | no | `800` | Large-file line count threshold |
| `max-cc` | no | `15` | Python cyclomatic complexity threshold |
| `expiring-days` | no | `14` | `.vuln-ignore` expiry warning window in days |
| `open-issue` | no | `false` | Open/update a rolling `[weekly-health]` issue on findings |

## Usage

### `app-ci.yml`

One call for an app repository: build, vulnerability check and image sync.
The jobs are `build` (build-and-push.yml), `vuln` (vuln-check.yml) and `sync`
(sync-image-sha.yml, only on a push to main, after `build`). The runner is
`arc-runner-<app>` unless `runner-label` is set.

```yaml
jobs:
  ci:
    uses: munhiny/berty-cicd/.github/workflows/app-ci.yml@main
    with:
      app: my-app
      manifest-path: apps/my-app/app.yaml
    secrets:
      k8s-sync-token: ${{ secrets.K8S_SYNC_TOKEN }}
```

**Inputs:**

| Input | Required | Default | Description |
|-------|----------|---------|-------------|
| `app` | yes | - | Image name as in the manifest; names the runner `arc-runner-<app>` |
| `manifest-path` | yes | - | Manifest path in the GitOps repo holding the image line |
| `runner-label` | no | `arc-runner-<app>` | ARC scale set, when the repository and image names differ |
| `language` | no | `auto` | `node`, `go`, `python`, or comma-separated |
| `context` | no | `.` | Docker build context |
| `dockerfile` | no | `./Dockerfile` | Dockerfile path |
| `node-working-directory` | no | `.` | Working dir for Node.js |
| `go-working-directory` | no | `.` | Working dir for Go |
| `platforms` | no | empty | Comma-separated build platforms; empty is single-arch |
| `registry` | no | `vars.REGISTRY` | Registry the build pushes to |
| `registry-host` | no | `registry.local:5000` | Registry host as written in the manifest |
| `gitops-repo` | no | `munhiny/berty-k8s` | GitOps repository for the bump pull request |
| `audit-level`, `skip-audit`, `strict-lint` | no | `high`, `false`, `true` | Passed through to build-and-push.yml |

**Secrets:** `k8s-sync-token` (optional) is passed to sync-image-sha.yml as
`gitops-token`; unset, the sync is skipped with a warning. The wrapper does
not fit a repository with its own test jobs gating the build, or one that
builds several images; those keep calling the three workflows directly (see
the sections above). `examples/app-ci.yml` is the caller to copy.

**Nested local references:** `app-ci.yml` references `./.github/workflows/build-and-push.yml`,
`./.github/workflows/vuln-check.yml`, and `./.github/workflows/sync-image-sha.yml` locally.
When another repository calls `app-ci.yml@<ref>`, GitHub Actions resolves those local
nested references to `berty-cicd` at the exact same `<ref>` commit (verified by
`munhiny/berty-api` run `51090191501`, where `referenced_workflows` showed all three
nested workflows resolved from `berty-cicd@3723472a`). The `v1` release step relies on
this so a caller run against a candidate commit tests that commit's nested workflows too.

## Scripts

- `scripts/check-vulns.py [--root DIR] [--all-deps] [--check-expiring-days N]`:
  the vulnerability gate (see `vuln-check.yml`). `--check-expiring-days N`
  warns on `.vuln-ignore` entries expiring within `N` days without failing a
  clean run (`0` = off).
- `scripts/check-secrets.sh [--profile code|network] <base-ref>`: scans files
  changed since `<base-ref>` for secret assignments and private key blocks
  (the `network` profile adds MAC addresses and `psk=`). Exit 0 clean, 1
  violations, 2 misuse. Run by CI and from the workstation.
- `scripts/check-hygiene-diff.sh <base-ref>`: checks changed text files since
  `<base-ref>` for non-ASCII bytes and disallowed internal references.
- `scripts/weekly-health-report.py`: stdlib Python audit used by
  `weekly-health.yml`.
- `scripts/release-tag.sh`: moves the `v1` release tag on `origin` to a
  verified commit on `origin/main` (requires green `ci.yml` at that exact
  commit, and a green caller workflow run under the same owner whose
  `referenced_workflows` executed every workflow from this repo at that exact
  commit; records `previous: <sha>` in the tag message and pushes with
  `--force-with-lease`). Supports `--dry-run` and `--rollback <sha>` (only to
  an ancestor of the current tag).

This repository's own CI (`.github/workflows/ci.yml`) runs `ruff check`,
`ruff format --check`, `vulture`, offline unit tests for `check-vulns.py`,
`check-secrets.sh`, `check-hygiene-diff.sh`, `weekly-health-report.py`, and
`release-tag.sh`, `shellcheck -S warning scripts/*.sh`, and the
secrets/hygiene diff gates.
`.github/workflows/weekly.yml` runs the weekly health audit on Monday 06:00 AEST.

## Release Tag (`v1`)

Caller repositories pin reusable workflows to `@v1` instead of `@main` so a
change on `main` does not roll out to every repository until it has been tested
against a real caller. Move `v1` only through `scripts/release-tag.sh`:

```bash
# Dry-run first against a green caller run that executed the target commit:
GH_TOKEN=$(gh auth token --user munhiny) \
  scripts/release-tag.sh --caller-repo munhiny/berty-api --caller-run <RUN_ID> --dry-run

# Move v1 to origin/main (or pass --sha <40-char-sha>):
GH_TOKEN=$(gh auth token --user munhiny) \
  scripts/release-tag.sh --caller-repo munhiny/berty-api --caller-run <RUN_ID>

# Roll back v1 to an earlier commit on origin/main with green CI:
GH_TOKEN=$(gh auth token --user munhiny) \
  scripts/release-tag.sh --rollback <40-char-sha>
```

## Self-hosted Runner

See `runner/README.md` for deploying GitHub Actions runners on Kubernetes via ARC (Actions Runner Controller).
