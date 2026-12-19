# Release dependency graph and pipeline

[`../release-graph.toml`](../release-graph.toml) is the canonical dependency
graph for the `knave-de` organization. The shared
[`check-dependencies`](../actions/check-dependencies/check-dependencies.py)
action enforces it for every repository that uses the reusable app workflows or
invokes the action directly.

## Dependency graph

```mermaid
flowchart TD
  UI["knave-de/knave-ui<br/>crates.io: knave-ui → knave-renderer → knave-app"]
  CORE["knave-de/knave<br/>git crates: knave-config, knave-apps, knave-desktop-api,<br/>knave-portal-api, knave-capture-protocol, … + knave binary"]
  FILES["knave-de/knave-files"]
  NOTES["knave-de/knave-notepad"]
  SETTINGS["knave-de/knave-settings"]
  WELCOME["knave-de/knave-welcome"]
  PORTAL["knave-de/xdg-desktop-portal-knave"]
  DOCS["knave-de/knave-de.github.io"]

  UI --> CORE
  UI --> FILES
  UI --> NOTES
  UI --> SETTINGS
  UI --> WELCOME
  CORE --> SETTINGS
  CORE --> WELCOME
  CORE --> PORTAL
  UI --> DOCS
  CORE --> DOCS
```

| Repository | Provides | Consumes | Release channel today |
| --- | --- | --- | --- |
| `knave-ui` | `knave-ui`, `knave-renderer`, `knave-app` from crates.io | none | Stable `vX.Y.Z`; repo-local workflow publishes crates.io in dependency order |
| `knave` | `knave` binary and private `knave-*`/`villain` crates from Git | `knave-ui`, `knave-renderer` from crates.io | CI only; private crates are pinned by consumers at one immutable commit |
| `knave-files` | `knave-files` binary | UI crates from crates.io | Shared app CI/nightly/stable workflows; currently blocked by vendored overrides |
| `knave-notepad` | `knave-notepad` binary | `knave-ui`, `knave-renderer` from crates.io | Shared app CI/nightly/stable workflows |
| `knave-settings` | `knave-settings` binary | `knave-ui`, `knave-app` from crates.io; `knave-config`, `knave-apps` from Git | Shared app CI/nightly/stable workflows |
| `knave-welcome` | `knave-welcome` binary | `knave-ui`, `knave-app` from crates.io; `knave-config` from Git | Shared app CI/nightly/stable workflows |
| `xdg-desktop-portal-knave` | portal backend binary | `knave-capture-protocol`, `knave-config`, `knave-desktop-api`, `knave-portal-api` from Git | Repo-local CI; no release automation yet |
| `knave-de.github.io` | documentation site | none at build time; tracks UI and desktop releases | Deploys on `master`; version/asset sync is manual |
| `.github` | shared workflows, actions, graph | none | CI for the policy checker |

## Release order

1. **Release `knave-ui`.** Bump the workspace version and changelog, tag
   `vX.Y.Z`, and let the repository workflow publish in order:
   `knave-ui` → `knave-renderer` → `knave-app`. All three crates share one
   version.
2. **Cut the coordinated Knave core state.** Merge the agreed Knave changes and
   push one immutable `vX.Y.Z` tag on `knave`.
3. **Update consumers.** In each application and portal repository, update all
   `knave-*` Git dependencies to the same tag (or one coordinated 40-character
   commit before a provider has stable tags), and update UI crates to one
   crates.io version.
4. **Release applications and portal.** Tag `vX.Y.Z` only after the stable
   dependency policy passes. Applications use the shared release workflow;
   the portal release needs its own packaging workflow before tagging.
5. **Sync documentation.** Update `knave-de.github.io` version strings,
   screenshots, and crate links after the UI/core releases, then publish.
6. **Nightlies** for applications run from `master` through the shared nightly
   workflow and do not replace tagged releases.

## Dependency policy (`check-dependencies.py`)

The action validates manifests and lockfiles against `release-graph.toml` and
the selected channel (`ci`, `nightly`, or `stable`):

- Every Knave package used by a repository must be declared in that repository's
  `consumes` list in `release-graph.toml`; unknown `knave-*` packages fail.
- Crates distributed on crates.io must resolve from the crates.io index. In
  stable releases, versions must be non-prerelease and all crates from one
  release unit (such as the UI crates) must share one version.
- Private Git crates must name the owning repository URL and pin either a full
  40-character `rev` or an immutable `tag`. All private crates from the same
  repository must resolve to one coordinated `tag`/`rev` and commit. Moving
  `branch` dependencies, local `path` dependencies, `[patch]` overrides of Knave
  packages, and short SHAs are rejected.
- In stable releases, Git-pinned internal crates require a `vX.Y.Z` tag. While
  a provider repository has no remote `vX.Y.Z` tag, a coordinated full commit
  `rev` is accepted as a bootstrap exception and prints a note.
- Workspace-internal path dependencies are allowed only when the target package
  is provided by the same repository in the release graph. Consumers may not
  vendor or path-patch another repository's Knave packages.
- `Cargo.lock` must contain the matching git query and commit SHA, or the
  crates.io source for registry dependencies.

Validate the graph and policy tests locally:

```sh
python3 -B actions/check-dependencies/check-dependencies.py --validate-graph
python3 -B -m unittest actions/check-dependencies/test_check_dependencies.py
```

Run the policy against a repository checkout:

```sh
python3 -B actions/check-dependencies/check-dependencies.py \
  --channel stable \
  --repository knave-de/knave-settings
```

The reusable workflows `app-ci.yml`, `app-nightly.yml`, and `app-release.yml`
pass `ci`, `nightly`, and `stable` respectively. Other repositories should
invoke `knave-de/.github/actions/check-dependencies@master` in CI so the graph
stays authoritative.

## Changing the graph

Update `release-graph.toml` in a focused `.github` pull request, run both
commands above, and update this document when edges, distributions, or release
order change. Because consumer workflows reference `knave-de/.github` at
`master`, merge the graph/policy change before merging consumer dependency
changes that rely on a new edge or rule.

## Current blockers (2026-12-19)

- `knave-files` vendors patched `knave-app`, `knave-ui`, and `knave-renderer`
  copies and uses local path dependencies plus `[patch.crates-io]`. Its CI
  fails the policy until the pending `knave-ui` work is released and the vendor
  copies are removed.
- `knave-ui` has pending PRs (#37–#41) whose changes are being vendored by
  `knave-files`; releasing them together unblocks the vendor removal.
- `knave` has no remote `vX.Y.Z` tags yet (its local `v0.0.1` tag has not been
  pushed), so consumers currently use the bootstrap pinned-rev exception. Some
  consumer feature branches pin a commit from unmerged Knave PR #165; those pins
  must target a released/tagged commit before a stable release.
- `knave` itself uses `knave-ui`/`knave-renderer` 0.0.1 while consumers use
  0.0.2. The next coordinated bump should align it with a published UI release.
- `xdg-desktop-portal-knave` has no release/nightly workflow or packaging
  script; it is covered by CI policy only.
