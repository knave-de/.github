import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import importlib.util

SPEC = importlib.util.spec_from_file_location(
    "check_dependencies",
    pathlib.Path(__file__).resolve().parent / "check-dependencies.py",
)
check_dependencies = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(check_dependencies)


SHA_A = "42507cb726558ba53f15036d416af41a88d9624c"
SHA_B = "73f070d61f067ce7f3dcc136b0ad7dd1975378ff"


def make_lock(ui_source: str, config_source: str) -> dict:
    return {
        "package": [
            {"name": "knave-welcome", "version": "0.0.1"},
            {"name": "knave-ui", "version": "0.0.1", "source": ui_source},
            {"name": "knave-config", "version": "0.1.0", "source": config_source},
        ]
    }


class DependencyPolicyTests(unittest.TestCase):
    def test_crates_io_ui_and_rev_config_pass_ci_and_nightly_but_fail_stable(self):
        manifest = {
            "package": {"name": "knave-welcome"},
            "dependencies": {
                "knave-ui": "0.0.1",
                "knave-config": {
                    "git": "https://github.com/knave-de/knave.git",
                    "rev": SHA_A,
                },
            },
        }
        lock = make_lock(
            "registry+https://github.com/rust-lang/crates.io-index",
            f"git+https://github.com/knave-de/knave.git?rev={SHA_A}#{SHA_A}",
        )
        self.assertEqual(check_dependencies.validate_manifest(manifest, lock, "ci", "knave-welcome"), [])
        self.assertEqual(check_dependencies.validate_manifest(manifest, lock, "nightly", "knave-welcome"), [])
        stable_errors = check_dependencies.validate_manifest(
            manifest,
            lock,
            "stable",
            "knave-welcome",
            has_remote_stable_tags=lambda _: True,
        )
        self.assertTrue(stable_errors)

    def test_pinned_rev_config_allowed_on_stable_only_before_upstream_tags_exist(self):
        manifest = {
            "package": {"name": "knave-welcome"},
            "dependencies": {
                "knave-ui": "0.0.2",
                "knave-config": {
                    "git": "https://github.com/knave-de/knave.git",
                    "rev": SHA_A,
                },
            },
        }
        lock = make_lock(
            "registry+https://github.com/rust-lang/crates.io-index",
            f"git+https://github.com/knave-de/knave.git?rev={SHA_A}#{SHA_A}",
        )
        self.assertEqual(
            check_dependencies.validate_manifest(
                manifest,
                lock,
                "stable",
                "knave-welcome",
                has_remote_stable_tags=lambda _: False,
            ),
            [],
        )
        self.assertTrue(
            check_dependencies.validate_manifest(
                manifest,
                lock,
                "stable",
                "knave-welcome",
                has_remote_stable_tags=lambda _: True,
            )
        )

    def test_crates_io_ui_and_stable_tag_config_pass_all_channels(self):
        manifest = {
            "package": {"name": "knave-welcome"},
            "dependencies": {
                "knave-ui": "0.0.1",
                "knave-config": {
                    "git": "https://github.com/knave-de/knave.git",
                    "tag": "v0.1.0",
                },
            },
        }
        lock = make_lock(
            "registry+https://github.com/rust-lang/crates.io-index",
            f"git+https://github.com/knave-de/knave.git?tag=v0.1.0#{SHA_A}",
        )
        for channel in ("ci", "nightly", "stable"):
            self.assertEqual(
                check_dependencies.validate_manifest(manifest, lock, channel, "knave-welcome"),
                [],
            )

    def test_git_ui_passes_nightly_and_ci_but_fails_stable(self):
        manifest = {
            "package": {"name": "knave-welcome"},
            "dependencies": {
                "knave-ui": {
                    "git": "https://github.com/knave-de/knave-ui.git",
                    "rev": SHA_B,
                },
                "knave-config": {
                    "git": "https://github.com/knave-de/knave.git",
                    "tag": "v0.1.0",
                },
            },
        }
        lock = make_lock(
            f"git+https://github.com/knave-de/knave-ui.git?rev={SHA_B}#{SHA_B}",
            f"git+https://github.com/knave-de/knave.git?tag=v0.1.0#{SHA_A}",
        )
        self.assertEqual(check_dependencies.validate_manifest(manifest, lock, "ci", "knave-welcome"), [])
        self.assertEqual(check_dependencies.validate_manifest(manifest, lock, "nightly", "knave-welcome"), [])
        self.assertTrue(
            check_dependencies.validate_manifest(
                manifest,
                lock,
                "stable",
                "knave-welcome",
                has_remote_stable_tags=lambda _: False,
            )
        )

    def test_branch_path_short_rev_and_prerelease_ui_are_rejected(self):
        lock = make_lock(
            "registry+https://github.com/rust-lang/crates.io-index",
            f"git+https://github.com/knave-de/knave.git?branch=master#{SHA_A}",
        )
        for bad_dep in (
            {"git": "https://github.com/knave-de/knave.git", "branch": "master"},
            {"path": "../knave/crates/knave-config"},
            {"git": "https://github.com/knave-de/knave.git", "rev": "42507cb7"},
            {"git": "https://github.com/knave-de/knave.git"},
        ):
            manifest = {
                "package": {"name": "knave-welcome"},
                "dependencies": {"knave-ui": "0.0.1", "knave-config": bad_dep},
            }
            for channel in ("ci", "nightly", "stable"):
                self.assertTrue(
                    check_dependencies.validate_manifest(manifest, lock, channel, "knave-welcome")
                )

        prerelease = {
            "package": {"name": "knave-welcome"},
            "dependencies": {
                "knave-ui": "0.0.1-alpha.1",
                "knave-config": {"git": "https://github.com/knave-de/knave.git", "tag": "v0.1.0"},
            },
        }
        lock_ok = make_lock(
            "registry+https://github.com/rust-lang/crates.io-index",
            f"git+https://github.com/knave-de/knave.git?tag=v0.1.0#{SHA_A}",
        )
        self.assertTrue(
            check_dependencies.validate_manifest(prerelease, lock_ok, "stable", "knave-welcome")
        )

    def test_release_graph_is_valid_and_ordered(self):
        graph = check_dependencies.load_graph()
        self.assertEqual(check_dependencies.validate_graph(graph), [])
        order = check_dependencies.release_order(graph)
        self.assertLess(order.index("knave-ui"), order.index("knave"))
        self.assertLess(order.index("knave"), order.index("knave-settings"))
        self.assertLess(order.index("knave"), order.index("xdg-desktop-portal-knave"))
        self.assertEqual(order[-1], "knave-de.github.io")

    def test_release_graph_cycle_is_rejected(self):
        graph = {
            "schema": 1,
            "repositories": [
                {
                    "id": "a",
                    "github": "knave-de/a",
                    "kind": "application",
                    "provides": [
                        {"name": "a-pkg", "kind": "crate", "distribution": "git"}
                    ],
                    "consumes": ["b-pkg"],
                    "tracks": [],
                },
                {
                    "id": "b",
                    "github": "knave-de/b",
                    "kind": "application",
                    "provides": [
                        {"name": "b-pkg", "kind": "crate", "distribution": "git"}
                    ],
                    "consumes": ["a-pkg"],
                    "tracks": [],
                },
            ],
        }
        errors = check_dependencies.validate_graph(graph)
        self.assertTrue(any("cycle" in error for error in errors))

    def test_workspace_internal_path_dependencies_are_allowed_for_owner(self):
        graph = check_dependencies.load_graph()
        manifest = {
            "workspace": {
                "dependencies": {
                    "knave-ui": {"version": "0.0.2", "path": "crates/knave-ui"},
                    "knave-renderer": {"version": "0.0.2", "path": "crates/knave-renderer"},
                }
            }
        }
        ui_errors = check_dependencies.validate_manifest(
            manifest,
            {"package": [{"name": "knave-ui", "version": "0.0.2"}, {"name": "knave-renderer", "version": "0.0.2"}]},
            "ci",
            None,
            graph=graph,
            repository="knave-de/knave-ui",
        )
        self.assertEqual(ui_errors, [])

        knave_manifest = {
            "package": {"name": "knave"},
            "workspace": {
                "dependencies": {
                    "knave-config": {"path": "crates/knave-config"},
                    "knave-ui": "0.0.2",
                }
            },
        }
        knave_errors = check_dependencies.validate_manifest(
            knave_manifest,
            {"package": [{"name": "knave-config", "version": "0.1.0"}, {"name": "knave-ui", "version": "0.0.2", "source": "registry+https://github.com/rust-lang/crates.io-index"}]},
            "ci",
            "knave",
            graph=graph,
            repository="knave-de/knave",
        )
        self.assertEqual(knave_errors, [])

    def test_consumer_path_and_patch_overrides_are_rejected(self):
        manifest = {
            "package": {"name": "knave-files"},
            "dependencies": {
                "knave-app": {"version": "0.0.2", "path": "vendor/knave-app"},
                "knave-ui": "0.0.2",
            },
            "dev-dependencies": {"knave-renderer": "0.0.2"},
            "patch": {
                "crates-io": {
                    "knave-ui": {"path": "vendor/knave-ui"},
                    "knave-renderer": {"path": "vendor/knave-renderer"},
                }
            },
        }
        lock = {
            "package": [
                {"name": "knave-files", "version": "0.0.1"},
                {"name": "knave-app", "version": "0.0.2"},
                {"name": "knave-ui", "version": "0.0.2"},
                {"name": "knave-renderer", "version": "0.0.2"},
            ]
        }
        errors = check_dependencies.validate_manifest(
            manifest, lock, "ci", "knave-files", graph=check_dependencies.load_graph()
        )
        self.assertTrue(any("local path dependencies are forbidden" in error for error in errors))
        self.assertTrue(any("[patch.crates-io]" in error for error in errors))
        self.assertTrue(any("has no external source" in error for error in errors))

    def test_internal_git_pins_must_share_one_coordinated_pin(self):
        manifest = {
            "package": {"name": "knave-settings"},
            "dependencies": {
                "knave-ui": "0.0.2",
                "knave-app": "0.0.2",
                "knave-config": {
                    "git": "https://github.com/knave-de/knave.git",
                    "rev": SHA_A,
                },
                "knave-apps": {
                    "git": "https://github.com/knave-de/knave.git",
                    "rev": SHA_B,
                },
            },
        }
        lock = {
            "package": [
                {"name": "knave-settings", "version": "0.0.1"},
                {"name": "knave-ui", "version": "0.0.2", "source": "registry+https://github.com/rust-lang/crates.io-index"},
                {"name": "knave-app", "version": "0.0.2", "source": "registry+https://github.com/rust-lang/crates.io-index"},
                {
                    "name": "knave-config",
                    "version": "0.1.0",
                    "source": f"git+https://github.com/knave-de/knave.git?rev={SHA_A}#{SHA_A}",
                },
                {
                    "name": "knave-apps",
                    "version": "0.1.0",
                    "source": f"git+https://github.com/knave-de/knave.git?rev={SHA_B}#{SHA_B}",
                },
            ]
        }
        errors = check_dependencies.validate_manifest(
            manifest, lock, "ci", "knave-settings", graph=check_dependencies.load_graph()
        )
        self.assertTrue(any("must share one coordinated pin" in error for error in errors))

    def test_ui_crate_versions_must_align(self):
        manifest = {
            "package": {"name": "knave-welcome"},
            "dependencies": {
                "knave-ui": "0.0.2",
                "knave-app": "0.0.1",
            },
        }
        lock = {
            "package": [
                {"name": "knave-welcome", "version": "0.0.1"},
                {"name": "knave-ui", "version": "0.0.2", "source": "registry+https://github.com/rust-lang/crates.io-index"},
                {"name": "knave-app", "version": "0.0.1", "source": "registry+https://github.com/rust-lang/crates.io-index"},
            ]
        }
        errors = check_dependencies.validate_manifest(
            manifest, lock, "ci", "knave-welcome", graph=check_dependencies.load_graph()
        )
        self.assertTrue(any("must share one release version" in error for error in errors))

    def test_undeclared_and_unknown_knave_dependencies_are_rejected(self):
        manifest = {
            "package": {"name": "knave-notepad"},
            "dependencies": {
                "knave-ui": "0.0.2",
                "knave-config": {
                    "git": "https://github.com/knave-de/knave.git",
                    "rev": SHA_A,
                },
                "knave-unknown": "0.1.0",
            },
        }
        lock = {
            "package": [
                {"name": "knave-notepad", "version": "0.0.1"},
                {"name": "knave-ui", "version": "0.0.2", "source": "registry+https://github.com/rust-lang/crates.io-index"},
                {
                    "name": "knave-config",
                    "version": "0.1.0",
                    "source": f"git+https://github.com/knave-de/knave.git?rev={SHA_A}#{SHA_A}",
                },
            ]
        }
        errors = check_dependencies.validate_manifest(
            manifest, lock, "ci", "knave-notepad", graph=check_dependencies.load_graph()
        )
        self.assertTrue(any("does not declare a dependency" in error for error in errors))
        self.assertTrue(any("not defined in release-graph.toml" in error for error in errors))

    def test_git_lock_query_must_match_requested_tag(self):
        manifest = {
            "package": {"name": "knave-welcome"},
            "dependencies": {
                "knave-ui": "0.0.2",
                "knave-config": {
                    "git": "https://github.com/knave-de/knave.git",
                    "tag": "v0.1.0",
                },
            },
        }
        lock = {
            "package": [
                {"name": "knave-welcome", "version": "0.0.1"},
                {"name": "knave-ui", "version": "0.0.2", "source": "registry+https://github.com/rust-lang/crates.io-index"},
                {
                    "name": "knave-config",
                    "version": "0.1.0",
                    "source": f"git+https://github.com/knave-de/knave.git?rev={SHA_A}#{SHA_A}",
                },
            ]
        }
        errors = check_dependencies.validate_manifest(
            manifest, lock, "ci", "knave-welcome", graph=check_dependencies.load_graph()
        )
        self.assertTrue(any("does not pin git source" in error for error in errors))


if __name__ == "__main__":
    unittest.main()
