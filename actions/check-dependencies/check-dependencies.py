#!/usr/bin/env python3
"""Enforce Knave dependency graph and pinning rules for CI and releases."""

from __future__ import annotations

import argparse
from collections.abc import Callable
import os
import pathlib
import re
import subprocess
import sys
import tomllib

DEFAULT_GRAPH_PATH = pathlib.Path(__file__).resolve().parents[2] / "release-graph.toml"
HEX_40_RE = re.compile(r"^[0-9a-f]{40}$")
STABLE_TAG_RE = re.compile(r"^v[0-9]+\.[0-9]+\.[0-9]+$")
STABLE_VERSION_RE = re.compile(r"^[0-9]+(?:\.[0-9]+){0,2}$")
GRAPH_DISTRIBUTIONS = frozenset({"crates.io", "git", "github-release"})
KNAVE_PACKAGE_PREFIXES = ("knave-",)
KNAVE_PACKAGE_NAMES = frozenset({"knave", "villain"})


def is_knave_package(dep_name: str, spec: object) -> bool:
    pkg = spec.get("package", dep_name) if isinstance(spec, dict) else dep_name
    if not isinstance(pkg, str):
        return False
    return pkg in KNAVE_PACKAGE_NAMES or pkg.startswith(KNAVE_PACKAGE_PREFIXES)


def load_graph(path: pathlib.Path = DEFAULT_GRAPH_PATH) -> dict:
    with pathlib.Path(path).open("rb") as f:
        return tomllib.load(f)


def graph_indexes(graph: dict) -> tuple[dict[str, dict], dict[str, tuple[dict, dict]]]:
    repositories: dict[str, dict] = {}
    providers: dict[str, tuple[dict, dict]] = {}
    for repo in graph.get("repositories", []):
        if not isinstance(repo, dict):
            continue
        repo_id = repo.get("id")
        if isinstance(repo_id, str):
            repositories[repo_id] = repo
        for pkg in repo.get("provides", []):
            if isinstance(pkg, dict) and isinstance(pkg.get("name"), str):
                providers[pkg["name"]] = (repo, pkg)
    return repositories, providers


def validate_graph(graph: dict) -> list[str]:
    errors: list[str] = []
    if graph.get("schema") != 1:
        errors.append("release graph schema must be 1")

    raw_repositories = graph.get("repositories", [])
    if not isinstance(raw_repositories, list):
        return errors + ["repositories must be an array of tables"]

    repositories: dict[str, dict] = {}
    providers: dict[str, tuple[dict, dict]] = {}
    github_owners: dict[str, str] = {}

    for repo in raw_repositories:
        if not isinstance(repo, dict):
            errors.append("repository entry must be a table")
            continue
        repo_id = repo.get("id")
        if not isinstance(repo_id, str) or not repo_id:
            errors.append("repository is missing a string id")
            continue
        if repo_id in repositories:
            errors.append(f"duplicate repository id {repo_id!r}")
            continue
        repositories[repo_id] = repo

        github = repo.get("github")
        if not isinstance(github, str) or github.count("/") != 1:
            errors.append(f"{repo_id}: github must be an owner/name string")
        elif github in github_owners:
            errors.append(
                f"{repo_id}: duplicate github repository {github!r} (also {github_owners[github]})"
            )
        else:
            github_owners[github] = repo_id
        if not isinstance(repo.get("kind"), str) or not repo.get("kind"):
            errors.append(f"{repo_id}: kind must be a non-empty string")

        provides = repo.get("provides", [])
        if not isinstance(provides, list):
            errors.append(f"{repo_id}: provides must be an array of tables")
            continue
        seen_packages: set[str] = set()
        for pkg in provides:
            if not isinstance(pkg, dict):
                errors.append(f"{repo_id}: provides entry must be a table")
                continue
            name = pkg.get("name")
            if not isinstance(name, str) or not name:
                errors.append(f"{repo_id}: provides entry is missing a package name")
                continue
            if name in seen_packages:
                errors.append(f"{repo_id}: duplicate package {name!r}")
            seen_packages.add(name)
            if name in providers:
                errors.append(
                    f"package {name!r} is provided by multiple repositories or repeated within {repo_id!r}"
                )
            else:
                providers[name] = (repo, pkg)
            if pkg.get("distribution") not in GRAPH_DISTRIBUTIONS:
                errors.append(
                    f"{repo_id}/{name}: distribution must be one of {sorted(GRAPH_DISTRIBUTIONS)}"
                )
            if pkg.get("kind") not in ("crate", "binary"):
                errors.append(f"{repo_id}/{name}: kind must be crate or binary")

    for repo_id, repo in repositories.items():
        for pkg in repo.get("provides", []) if isinstance(repo.get("provides", []), list) else []:
            if not isinstance(pkg, dict) or not isinstance(pkg.get("name"), str):
                continue
            required_list = pkg.get("requires", [])
            if not isinstance(required_list, list):
                errors.append(f"{repo_id}/{pkg['name']}: requires must be an array of package names")
                continue
            for required in required_list:
                provider = providers.get(required)
                if provider is None:
                    errors.append(
                        f"{repo_id}/{pkg['name']}: required package {required!r} is not in the graph"
                    )
                elif provider[0].get("id") != repo_id:
                    errors.append(
                        f"{repo_id}/{pkg['name']}: required package {required!r} belongs to {provider[0].get('id')!r}"
                    )

        consumes = repo.get("consumes", [])
        if not isinstance(consumes, list):
            errors.append(f"{repo_id}: consumes must be an array of package names")
        else:
            for consumed in consumes:
                provider = providers.get(consumed)
                if provider is None:
                    errors.append(
                        f"{repo_id}: consumed package {consumed!r} is not provided by any repository"
                    )
                elif provider[0].get("id") == repo_id:
                    errors.append(f"{repo_id}: cannot list its own package {consumed!r} as consumed")

        tracked_list = repo.get("tracks", [])
        if not isinstance(tracked_list, list):
            errors.append(f"{repo_id}: tracks must be an array of repository ids")
        else:
            for tracked in tracked_list:
                if tracked not in repositories:
                    errors.append(f"{repo_id}: tracked repository {tracked!r} is not in the graph")
                elif tracked == repo_id:
                    errors.append(f"{repo_id}: cannot track itself")

    if not errors:
        try:
            release_order(graph)
        except ValueError as exc:
            errors.append(str(exc))
    return errors


def release_order(graph: dict) -> list[str]:
    repositories, providers = graph_indexes(graph)
    order_index = {repo_id: index for index, repo_id in enumerate(repositories)}
    dependencies: dict[str, set[str]] = {}
    for repo_id, repo in repositories.items():
        deps: set[str] = set()
        for package in repo.get("consumes", []):
            provider = providers.get(package)
            if provider is not None:
                deps.add(provider[0]["id"])
        for tracked in repo.get("tracks", []):
            if tracked in repositories:
                deps.add(tracked)
        deps.discard(repo_id)
        dependencies[repo_id] = deps

    ordered: list[str] = []
    remaining = {repo_id: set(deps) for repo_id, deps in dependencies.items()}
    while remaining:
        ready = [
            repo_id
            for repo_id in sorted(remaining, key=order_index.__getitem__)
            if not remaining[repo_id]
        ]
        if not ready:
            cycle = ", ".join(sorted(remaining))
            raise ValueError(f"release graph contains a cycle involving: {cycle}")
        ordered.extend(ready)
        ready_set = set(ready)
        for repo_id in ready:
            del remaining[repo_id]
        for deps in remaining.values():
            deps.difference_update(ready_set)
    return ordered


def resolve_repository(graph: dict, manifest: dict, repository: str | None) -> dict | None:
    repositories, _ = graph_indexes(graph)
    if repository:
        key = repository.strip().lower()
        for repo_id, repo in repositories.items():
            github = str(repo.get("github", "")).lower()
            if key == repo_id.lower() or key == github:
                return repo
        if "/" in key:
            owner, name = key.split("/", 1)
            for repo in repositories.values():
                github = str(repo.get("github", "")).lower()
                if github == f"{owner}/{name}":
                    return repo
        return None

    root_name = manifest.get("package", {}).get("name")
    if isinstance(root_name, str):
        for repo in repositories.values():
            for pkg in repo.get("provides", []):
                if isinstance(pkg, dict) and pkg.get("name") == root_name:
                    return repo
    return None


def normalize_git_base(url: str) -> str:
    base = url.split("?", 1)[0].split("#", 1)[0].rstrip("/")
    if base.endswith(".git"):
        base = base[:-4]
    if base.startswith("git@github.com:"):
        base = "https://github.com/" + base[len("git@github.com:") :]
    elif base.startswith("ssh://git@github.com/"):
        base = "https://github.com/" + base[len("ssh://git@github.com/") :]
    return base.lower()


def parse_git_lock_source(source: object) -> tuple[str, dict[str, str], str] | None:
    if not isinstance(source, str) or not source.startswith("git+"):
        return None
    rest = source[4:]
    if "#" in rest:
        location, sha = rest.rsplit("#", 1)
    else:
        location, sha = rest, ""
    base, _, query = location.partition("?")
    params: dict[str, str] = {}
    for item in query.split("&"):
        if "=" in item:
            key, value = item.split("=", 1)
            params[key] = value
    return normalize_git_base(base), params, sha


def provider_git_url(repo: dict) -> str:
    return f"https://github.com/{repo['github']}"


def collect_dependencies(manifest: dict) -> list[tuple[str, str, object]]:
    deps: list[tuple[str, str, object]] = []
    for section in ("dependencies", "dev-dependencies", "build-dependencies"):
        for name, spec in manifest.get(section, {}).items():
            deps.append((section, name, spec))

    target_table = manifest.get("target", {})
    if isinstance(target_table, dict):
        for target_cfg, sections in target_table.items():
            if not isinstance(sections, dict):
                continue
            for section in ("dependencies", "dev-dependencies", "build-dependencies"):
                for name, spec in sections.get(section, {}).items():
                    deps.append((f"target.{target_cfg}.{section}", name, spec))

    ws_deps = manifest.get("workspace", {}).get("dependencies", {})
    if isinstance(ws_deps, dict):
        for name, spec in ws_deps.items():
            deps.append(("workspace.dependencies", name, spec))
    return deps


def find_locked_packages(lock_data: dict, package_name: str) -> list[dict]:
    return [
        pkg
        for pkg in lock_data.get("package", [])
        if isinstance(pkg, dict) and pkg.get("name") == package_name
    ]


def remote_has_stable_tags(git_url: str) -> bool:
    """Return True if git_url advertises any vX.Y.Z tag; fail closed on errors."""
    try:
        proc = subprocess.run(
            ["git", "ls-remote", "--tags", "--refs", git_url, "refs/tags/v*"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return True
    if proc.returncode != 0:
        return True
    for line in proc.stdout.splitlines():
        parts = line.split("\t", 1)
        if len(parts) != 2:
            continue
        ref = parts[1].strip()
        if ref.startswith("refs/tags/") and STABLE_TAG_RE.fullmatch(ref[len("refs/tags/") :]):
            return True
    return False


def is_internal_workspace_path(path_value: object, manifest_dir: pathlib.Path | None, pkg_name: str) -> bool:
    if not isinstance(path_value, str) or not path_value:
        return False
    if manifest_dir is not None:
        candidate = (manifest_dir / path_value).resolve()
        cargo_manifest = candidate / "Cargo.toml"
        if cargo_manifest.is_file():
            try:
                with cargo_manifest.open("rb") as f:
                    member = tomllib.load(f)
                return member.get("package", {}).get("name") == pkg_name
            except (OSError, tomllib.TOMLDecodeError):
                return False
        return candidate.name == pkg_name
    parts = pathlib.PurePosixPath(path_value).parts
    return pkg_name in parts


def parse_dependency_spec(spec: object) -> dict | None:
    if isinstance(spec, str):
        return {"version": spec}
    if isinstance(spec, dict):
        return dict(spec)
    return None


def validate_git_pin(
    section: str,
    pkg_name: str,
    spec: dict,
    provider_repo: dict,
    lock_data: dict,
    channel: str,
    check_remote_tags: Callable[[str], bool],
) -> tuple[list[str], tuple[str, str, str] | None]:
    errors: list[str] = []
    expected_base = normalize_git_base(provider_git_url(provider_repo))
    git_url = spec.get("git")
    if not isinstance(git_url, str) or normalize_git_base(git_url) != expected_base:
        errors.append(
            f"[{section}] {pkg_name}: git dependencies must use {provider_git_url(provider_repo)!r} (got {git_url!r})"
        )
        return errors, None
    if "branch" in spec:
        errors.append(f"[{section}] {pkg_name}: moving branch dependencies are forbidden")

    rev = spec.get("rev")
    tag = spec.get("tag")
    if rev is not None and tag is not None:
        errors.append(f"[{section}] {pkg_name}: specify either tag or rev, not both")
        return errors, None
    if rev is None and tag is None:
        errors.append(f"[{section}] {pkg_name}: git dependency must specify rev or tag")
        return errors, None
    if rev is not None and (not isinstance(rev, str) or not HEX_40_RE.fullmatch(rev)):
        errors.append(f"[{section}] {pkg_name}: rev {rev!r} must be a full 40-char lowercase SHA")
        return errors, None
    if tag is not None and (not isinstance(tag, str) or not tag.strip()):
        errors.append(f"[{section}] {pkg_name}: tag must not be empty")
        return errors, None

    if channel == "stable":
        if tag is not None:
            if not STABLE_TAG_RE.fullmatch(tag):
                errors.append(
                    f"[{section}] {pkg_name}: stable release requires an immutable vX.Y.Z Git tag (got tag={tag!r}, rev={rev!r})"
                )
                return errors, None
        elif rev is not None:
            if check_remote_tags(str(git_url)):
                errors.append(
                    f"[{section}] {pkg_name}: stable release requires an immutable vX.Y.Z Git tag (got tag={tag!r}, rev={rev!r})"
                )
                return errors, None
            print(
                f"note: [{section}] {pkg_name}: allowing pinned rev {rev} because {git_url} has no vX.Y.Z tags yet"
            )

    locked = find_locked_packages(lock_data, pkg_name)
    if not locked:
        return errors + [f"[{section}] {pkg_name}: missing entry in Cargo.lock"], None

    matched_sha: str | None = None
    for entry in locked:
        parsed = parse_git_lock_source(entry.get("source"))
        if parsed is None:
            continue
        base, params, sha = parsed
        if base != expected_base or not HEX_40_RE.fullmatch(sha):
            continue
        if rev is not None and (sha != rev or params.get("rev") != rev):
            continue
        if tag is not None and params.get("tag") != tag:
            continue
        matched_sha = sha
        break

    if matched_sha is None:
        expected_pin = f"tag {tag!r}" if tag is not None else f"rev {rev!r}"
        errors.append(
            f"[{section}] {pkg_name}: Cargo.lock does not pin git source {git_url!r} to the requested {expected_pin}"
        )
        return errors, None

    if tag is not None:
        pin = ("tag", str(tag), matched_sha)
    else:
        pin = ("rev", str(rev), matched_sha)
    return errors, (provider_repo["id"], pkg_name, pin)


def validate_registry_version(
    section: str,
    pkg_name: str,
    spec: dict,
    lock_data: dict,
    channel: str,
) -> tuple[list[str], str | None]:
    errors: list[str] = []
    version = spec.get("version")
    if not isinstance(version, str) or not version.strip():
        return [f"[{section}] {pkg_name}: registry dependency must specify a version"], None
    if channel == "stable" and (
        "-" in version or "*" in version or not STABLE_VERSION_RE.fullmatch(version)
    ):
        return (
            [
                f"[{section}] {pkg_name}: stable release requires an official non-prerelease version, got {version!r}"
            ],
            None,
        )
    locked = find_locked_packages(lock_data, pkg_name)
    if not locked:
        return errors + [f"[{section}] {pkg_name}: missing entry in Cargo.lock"], None
    if not any(
        isinstance(entry.get("source"), str)
        and entry["source"].startswith("registry+https://github.com/rust-lang/crates.io-index")
        for entry in locked
    ):
        errors.append(f"[{section}] {pkg_name}: Cargo.lock does not resolve {pkg_name} from crates.io")
    return errors, version


def validate_manifest(
    manifest: dict,
    lock_data: dict,
    channel: str,
    root_package_name: str | None = None,
    has_remote_stable_tags: Callable[[str], bool] = remote_has_stable_tags,
    graph: dict | None = None,
    repository: str | None = None,
    manifest_dir: pathlib.Path | None = None,
) -> list[str]:
    errors: list[str] = []
    if graph is None:
        try:
            graph = load_graph()
        except (OSError, tomllib.TOMLDecodeError) as exc:
            return [f"unable to load release graph: {exc}"]
    graph_errors = validate_graph(graph)
    if graph_errors:
        return [f"invalid release graph: {error}" for error in graph_errors]

    repo = resolve_repository(graph, manifest, repository)
    if repo is None:
        target = repository or root_package_name or manifest.get("package", {}).get("name")
        return [f"repository {target!r} is not defined in release-graph.toml"]

    repositories, providers = graph_indexes(graph)
    repo_packages = {
        pkg["name"] for pkg in repo.get("provides", []) if isinstance(pkg, dict) and isinstance(pkg.get("name"), str)
    }
    consumes = set(repo.get("consumes", []))

    stable_tag_cache: dict[str, bool] = {}

    def check_remote(url: str) -> bool:
        key = normalize_git_base(url)
        if key not in stable_tag_cache:
            stable_tag_cache[key] = has_remote_stable_tags(url)
        return stable_tag_cache[key]

    patch_table = manifest.get("patch")
    for patch_source, table in (
        patch_table.items() if isinstance(patch_table, dict) else []
    ):
        if not isinstance(table, dict):
            continue
        for name, spec in table.items():
            pkg_name = spec.get("package", name) if isinstance(spec, dict) else name
            if isinstance(pkg_name, str) and (
                pkg_name in providers or is_knave_package(pkg_name, spec)
            ):
                errors.append(
                    f"[patch.{patch_source}] {pkg_name}: overriding Knave packages is forbidden; use a published release or coordinated git pin"
                )

    provider_pins: dict[str, dict[str, tuple[str, str, str]]] = {}
    registry_versions: dict[str, dict[str, str]] = {}

    for section, dep_name, spec in collect_dependencies(manifest):
        spec_dict = parse_dependency_spec(spec)
        if spec_dict is None:
            if is_knave_package(dep_name, spec):
                errors.append(f"[{section}] {dep_name}: unsupported dependency format")
            continue

        pkg_name = spec_dict.get("package", dep_name)
        if not isinstance(pkg_name, str):
            errors.append(f"[{section}] {dep_name}: package name must be a string")
            continue
        provider_info = providers.get(pkg_name)
        if provider_info is None:
            if is_knave_package(dep_name, spec_dict) or is_knave_package(pkg_name, spec_dict):
                errors.append(f"[{section}] {pkg_name}: package is not defined in release-graph.toml")
            continue

        provider_repo, provider_pkg = provider_info
        provider_id = provider_repo["id"]
        expected_distribution = provider_pkg.get("distribution")
        is_owner = provider_id == repo["id"]

        if spec_dict.get("workspace") is True:
            # Workspace members resolve their pin from [workspace.dependencies].
            continue

        if is_owner:
            if "path" in spec_dict:
                if not is_internal_workspace_path(spec_dict["path"], manifest_dir, pkg_name):
                    errors.append(
                        f"[{section}] {pkg_name}: path dependency does not resolve to an internal workspace package"
                    )
                continue
            errors.append(
                f"[{section}] {pkg_name}: packages provided by {repo['id']!r} must use an internal workspace path dependency"
            )
            continue

        if pkg_name not in consumes:
            errors.append(
                f"[{section}] {pkg_name}: {repo['id']!r} does not declare a dependency on {provider_id!r} in release-graph.toml"
            )
            continue

        if "path" in spec_dict:
            errors.append(f"[{section}] {pkg_name}: local path dependencies are forbidden")
            continue

        if "git" in spec_dict:
            pin_errors, pin = validate_git_pin(
                section,
                pkg_name,
                spec_dict,
                provider_repo,
                lock_data,
                channel,
                check_remote,
            )
            errors.extend(pin_errors)
            if expected_distribution == "crates.io" and channel == "stable":
                errors.append(f"[{section}] {pkg_name}: stable release requires crates.io version, not git")
                continue
            if expected_distribution not in ("crates.io", "git"):
                errors.append(
                    f"[{section}] {pkg_name}: {expected_distribution!r} packages cannot be consumed as Cargo git dependencies"
                )
                continue
            if pin is not None:
                pin_provider, pin_pkg, pin_value = pin
                provider_pins.setdefault(pin_provider, {})[pin_pkg] = pin_value
            continue

        if expected_distribution == "git":
            errors.append(
                f"[{section}] {pkg_name}: {provider_id!r} packages must use a git dependency pinned to a tag or rev"
            )
            continue
        if expected_distribution != "crates.io":
            errors.append(
                f"[{section}] {pkg_name}: {expected_distribution!r} packages cannot be consumed as Cargo dependencies"
            )
            continue

        version_errors, version = validate_registry_version(
            section, pkg_name, spec_dict, lock_data, channel
        )
        errors.extend(version_errors)
        if version is not None:
            registry_versions.setdefault(provider_id, {})[pkg_name] = version

    for provider_id, pins in provider_pins.items():
        pin_values = {(kind, value) for kind, value, _ in pins.values()}
        shas = {sha for _, _, sha in pins.values()}
        if len(pin_values) > 1:
            detail = ", ".join(
                f"{pkg}={kind}:{value}" for pkg, (kind, value, _) in sorted(pins.items())
            )
            errors.append(
                f"Cargo dependencies on {provider_id!r} must share one coordinated pin: {detail}"
            )
        elif len(shas) > 1:
            detail = ", ".join(
                f"{pkg}={sha}" for pkg, (_, _, sha) in sorted(pins.items())
            )
            errors.append(
                f"Cargo.lock resolves {provider_id!r} dependencies to different commits: {detail}"
            )

    for provider_id, versions in registry_versions.items():
        if len(set(versions.values())) > 1:
            detail = ", ".join(
                f"{pkg}={version}" for pkg, version in sorted(versions.items())
            )
            errors.append(
                f"Cargo dependencies on {provider_id!r} must share one release version: {detail}"
            )

    for entry in lock_data.get("package", []):
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if not isinstance(name, str) or name == root_package_name:
            continue
        if name in providers:
            if "source" not in entry and name not in repo_packages:
                errors.append(
                    f"Cargo.lock package {name!r} has no external source (path dependencies are forbidden)"
                )
        elif is_knave_package(name, {}):
            errors.append(f"Cargo.lock package {name!r} is not defined in release-graph.toml")

    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--channel",
        choices=("ci", "nightly", "stable"),
        help="Release/check channel rules to enforce",
    )
    parser.add_argument(
        "--manifest",
        type=pathlib.Path,
        default=pathlib.Path("Cargo.toml"),
        help="Path to Cargo.toml",
    )
    parser.add_argument(
        "--lockfile",
        type=pathlib.Path,
        default=pathlib.Path("Cargo.lock"),
        help="Path to Cargo.lock",
    )
    parser.add_argument(
        "--graph",
        type=pathlib.Path,
        default=DEFAULT_GRAPH_PATH,
        help="Path to release-graph.toml",
    )
    parser.add_argument(
        "--repository",
        default=None,
        help="Repository in owner/name form (defaults to GITHUB_REPOSITORY or package name)",
    )
    parser.add_argument(
        "--validate-graph",
        action="store_true",
        help="Validate release-graph.toml and print the release order",
    )
    args = parser.parse_args(argv)

    try:
        graph = load_graph(args.graph)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        print(f"error: unable to read release graph {args.graph}: {exc}", file=sys.stderr)
        return 1

    if args.validate_graph:
        graph_errors = validate_graph(graph)
        if graph_errors:
            for error in graph_errors:
                print(f"error: {error}", file=sys.stderr)
            return 1
        print("Release graph is valid.")
        print("Release order: " + " -> ".join(release_order(graph)))
        return 0

    if args.channel is None:
        parser.error("--channel is required unless --validate-graph is used")

    graph_errors = validate_graph(graph)
    if graph_errors:
        for error in graph_errors:
            print(f"error: {error}", file=sys.stderr)
        return 1

    with args.manifest.open("rb") as f:
        manifest = tomllib.load(f)
    with args.lockfile.open("rb") as f:
        lock_data = tomllib.load(f)

    root_name = manifest.get("package", {}).get("name")
    repository = args.repository or os.environ.get("GITHUB_REPOSITORY")
    errors = validate_manifest(
        manifest,
        lock_data,
        args.channel,
        root_name,
        graph=graph,
        repository=repository,
        manifest_dir=args.manifest.parent,
    )
    if errors:
        for error in errors:
            print(f"error: {error}", file=sys.stderr)
        return 1

    print(f"Dependency policy passed ({args.channel} channel).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
