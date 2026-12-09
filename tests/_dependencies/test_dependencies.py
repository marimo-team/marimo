from __future__ import annotations

import sys
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from marimo._dependencies.dependencies import (
    Dependency,
    DependencyManager,
    DependencyRequirement,
    _version_mismatch,
)
from marimo._dependencies.errors import (
    DependencyNotFoundError,
    ManyModulesNotFoundError,
)

if TYPE_CHECKING:
    from pathlib import Path


def test_dependencies() -> None:
    # Only testing 2 random dependencies
    if DependencyManager.altair.has():
        import altair

        assert altair is not None
        DependencyManager.altair.require("for testing")
        assert DependencyManager.altair.imported()
        assert DependencyManager.imported("altair")

    if DependencyManager.pandas.has():
        import pandas

        assert pandas is not None
        DependencyManager.pandas.require("for testing")
        assert DependencyManager.pandas.imported()
        assert DependencyManager.imported("pandas")


def test_without_dependencies() -> None:
    missing = Dependency("missing")
    assert missing is not None
    assert not missing.has()

    with pytest.raises(ModuleNotFoundError) as excinfo:
        missing.require("for testing")

    assert excinfo.value.name == "missing"

    assert "for testing" in str(excinfo.value)


def test_package_name_defaults_to_pkg() -> None:
    """Test that package_name defaults to pkg when not specified."""
    dep = Dependency("some_module")
    assert dep.pkg_name_to_install == "some_module"


def test_package_name_used_in_require() -> None:
    """Test that package_name is used in ModuleNotFoundError."""
    # When package_name differs from pkg, the error should use package_name
    missing = Dependency(
        "missing_module", pkg_name_to_install="missing-package"
    )
    assert not missing.has()

    with pytest.raises(ModuleNotFoundError) as excinfo:
        missing.require("for testing")

    # The error name should be the package_name, not the pkg
    assert excinfo.value.name == "missing-package"


def test_subpackage_cache_invalidation() -> None:
    """Test that subpackage dependencies properly invalidate importlib cache."""
    # Create a dependency for a missing subpackage
    missing_subpackage = Dependency("google.missing_package")

    with patch("importlib.invalidate_caches") as mock_invalidate:
        with pytest.raises(ModuleNotFoundError) as excinfo:
            missing_subpackage.require("for testing subpackage handling")

        # Verify the behavior
        assert excinfo.value.name == "google.missing_package"
        assert "for testing subpackage handling" in str(excinfo.value)

        # Verify that invalidate_caches was called for subpackage
        mock_invalidate.assert_called_once()

        # Verify that the module was removed from sys.modules
        assert "google.missing_package" not in sys.modules


def test_regular_package_no_cache_invalidation() -> None:
    """Test that regular packages (no dot) don't trigger cache invalidation."""

    # Create a dependency for a missing regular package
    missing_package = Dependency("missing_regular_package")

    with patch("importlib.invalidate_caches") as mock_invalidate:
        with pytest.raises(ModuleNotFoundError) as excinfo:
            missing_package.require("for testing regular package")

        # Verify the behavior
        assert excinfo.value.name == "missing_regular_package"
        assert "for testing regular package" in str(excinfo.value)

        # Verify that invalidate_caches was NOT called for regular package
        mock_invalidate.assert_not_called()


@pytest.mark.skipif(
    not DependencyManager.altair.has(),
    reason="altair is not installed",
)
def test_versions():
    assert (
        DependencyManager.altair.require_version(
            min_version="0.0.0", max_version="10.0.0"
        )
        is None
    )

    with pytest.raises(RuntimeError) as excinfo:
        DependencyManager.altair.require_version(min_version="10.0.0")

    version = DependencyManager.altair.get_version()
    assert (
        str(excinfo.value)
        == f"Mismatched version of altair: expected >=10.0.0, got {version}"
    )

    # Override version
    assert (
        DependencyManager.altair.has_at_version(
            min_version="0.0.0", max_version="10.0.0"
        )
        is True
    )
    assert (
        DependencyManager.altair.has_at_version(min_version="10.0.0") is False
    )

    with pytest.raises(RuntimeError) as excinfo:
        DependencyManager.altair.require_at_version(
            why="for testing", min_version="10.0.0"
        )

    assert (
        str(excinfo.value)
        == f"Mismatched version of altair: expected >=10.0.0, got {version}"
    )

    assert (
        DependencyManager.altair.require_at_version(
            why="for testing", min_version="2.0.0"
        )
        is None
    )


def test_has_as_version_when_not_installed():
    missing = Dependency("missing")
    assert missing is not None
    assert missing.has() is False
    assert missing.has_at_version(min_version="2.0.0") is False


@pytest.mark.parametrize(
    ("v", "min_v", "max_v", "expected"),
    [
        ("1.0.0", "0.0.0", "2.0.0", None),
        ("1.0.0", "1.0.0", "2.0.0", None),
        ("1.5.0", None, None, None),
        (
            "1.0.0",
            "2.0.0",
            "3.0.0",
            "Mismatched version of test: expected >=2.0.0, got 1.0.0",
        ),
        (
            "3.0.0",
            "2.0.0",
            "3.0.0",
            "Mismatched version of test: expected <3.0.0, got 3.0.0",
        ),
        (
            None,
            "1.0.0",
            None,
            "Could not determine the installed version of test",
        ),
        (None, None, None, None),
        ("1.2.0-custom-build", "2.0.0", None, None),
    ],
)
def test_version_mismatch(
    v: str | None, min_v: str | None, max_v: str | None, expected: str | None
) -> None:
    assert (
        _version_mismatch(pkg="test", v=v, min_v=min_v, max_v=max_v)
        == expected
    )


def test_require_version_raises_when_version_unknown() -> None:
    dep = Dependency("pkg")

    with (
        patch.object(dep, "get_version", return_value=None),
        pytest.raises(RuntimeError, match="Could not determine"),
    ):
        dep.require_version(min_version="1.0.0")


def test_require_version_without_bounds_ignores_unknown_version() -> None:
    dep = Dependency("pkg")

    with patch.object(dep, "get_version", return_value=None):
        dep.require_version()


def test_get_version_prefers_the_imported_module(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import importlib.machinery
    import importlib.metadata
    import types

    loaded = types.ModuleType("marimo_stale_pkg")
    loaded.__spec__ = importlib.machinery.ModuleSpec("marimo_stale_pkg", None)
    loaded.__version__ = "1.0.0"  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "marimo_stale_pkg", loaded)
    dep = Dependency("marimo_stale_pkg", min_version="2.0.0")

    with patch.object(importlib.metadata, "version", return_value="2.0.0"):
        assert dep.get_version() == "1.0.0"
        assert dep.installed_version() == "2.0.0"
        assert not dep.has_required_version()


def test_installed_version_prefers_the_distribution_name() -> None:
    import importlib.metadata

    versions = {"dist-name": "1.2.3", "import_name": "9.9.9"}

    def fake_version(distribution: str) -> str:
        if distribution in versions:
            return versions[distribution]
        raise importlib.metadata.PackageNotFoundError(distribution)

    dep = Dependency("import_name", pkg_name_to_install="dist-name")
    with patch("importlib.metadata.version", side_effect=fake_version):
        assert dep.installed_version() == "1.2.3"


def test_require_many() -> None:
    """Test that require_many correctly raises ManyModulesNotFoundError."""

    missing1 = Dependency("missing1")
    missing2 = Dependency("missing2")

    # Test with all missing dependencies
    with pytest.raises(ManyModulesNotFoundError) as excinfo:
        DependencyManager.require_many(
            "for testing multiple dependencies",
            missing1,
            missing2,
            source="kernel",
        )

    assert excinfo.value.package_names == ["missing1", "missing2"]
    assert "for testing multiple dependencies" in str(excinfo.value)


def test_missing_packages_returns_unique_install_names() -> None:
    missing1 = Dependency(
        "missing_module1", pkg_name_to_install="missing-package"
    )
    missing2 = Dependency(
        "missing_module2", pkg_name_to_install="missing-package"
    )
    available = Dependency("available")

    with (
        patch.object(missing1, "has", return_value=False),
        patch.object(missing2, "has", return_value=False),
        patch.object(available, "has", return_value=True),
    ):
        assert DependencyManager.missing_packages(
            missing1,
            available,
            missing2,
        ) == ["missing-package"]


def test_missing_packages_supports_grouped_requirement() -> None:
    available = Dependency("available")
    missing = Dependency("missing")
    requirement = DependencyRequirement(
        package="feature[extra]",
        dependencies=(available, missing),
    )

    with (
        patch.object(available, "has", return_value=True),
        patch.object(missing, "has", return_value=False),
    ):
        assert DependencyManager.missing_packages(requirement) == [
            "feature[extra]"
        ]


def test_require_many_uses_package_name() -> None:
    """Test that require_many uses package_name when specified."""
    missing1 = Dependency(
        "missing_module1", pkg_name_to_install="missing-package-1"
    )
    missing2 = Dependency(
        "missing_module2", pkg_name_to_install="missing-package-2"
    )

    with pytest.raises(ManyModulesNotFoundError) as excinfo:
        DependencyManager.require_many(
            "for testing package names",
            missing1,
            missing2,
            source="kernel",
        )

    # Should use package_name, not pkg
    assert excinfo.value.package_names == [
        "missing-package-1",
        "missing-package-2",
    ]

    # Test with some dependencies available (if pandas is installed)
    if DependencyManager.pandas.has():
        with pytest.raises(ManyModulesNotFoundError) as excinfo:
            DependencyManager.require_many(
                "for testing mixed dependencies",
                DependencyManager.pandas,
                missing1,
                source="kernel",
            )

        assert excinfo.value.package_names == ["missing-package-1"]
        assert "for testing mixed dependencies" in str(excinfo.value)

        # Test with all dependencies available
        result = DependencyManager.require_many(
            "for testing available dependencies",
            DependencyManager.pandas,
            source="kernel",
        )
        assert result is None


@pytest.mark.parametrize(
    ("pkg_name_to_install", "expected"),
    [
        ("pkg", "pkg>=2.0.0,<3.0.0"),
        ("pkg[extra]", "pkg[extra]>=2.0.0,<3.0.0"),
        ("pkg>=2.5.0", "pkg>=2.5.0"),
    ],
)
def test_missing_packages_includes_out_of_range_dependency(
    pkg_name_to_install: str, expected: str
) -> None:
    dep = Dependency(
        "pkg",
        min_version="2.0.0",
        max_version="3.0.0",
        pkg_name_to_install=pkg_name_to_install,
    )

    with (
        patch.object(dep, "has", return_value=True),
        patch.object(dep, "get_version", return_value="1.0.0"),
    ):
        assert DependencyManager.missing_packages(dep) == [expected]
    with (
        patch.object(dep, "has", return_value=True),
        patch.object(dep, "get_version", return_value="2.1.0"),
    ):
        assert DependencyManager.missing_packages(dep) == []


def test_missing_packages_installs_without_bounds_when_absent() -> None:
    dep = Dependency("pkg", min_version="2.0.0")

    with patch.object(dep, "has", return_value=False):
        assert DependencyManager.missing_packages(dep) == ["pkg"]


def test_missing_packages_ignores_undetectable_version_without_bounds() -> (
    None
):
    dep = Dependency("pkg")

    with (
        patch.object(dep, "has", return_value=True),
        patch.object(dep, "get_version", return_value=None),
    ):
        assert DependencyManager.missing_packages(dep) == []


def test_missing_packages_checks_grouped_requirement_versions() -> None:
    outdated = Dependency("outdated", min_version="2.0.0")
    requirement = DependencyRequirement(
        package="feature[extra]", dependencies=(outdated,)
    )

    with (
        patch.object(outdated, "has", return_value=True),
        patch.object(outdated, "get_version", return_value="1.0.0"),
    ):
        assert DependencyManager.missing_packages(requirement) == [
            "feature[extra]"
        ]


def test_get_version_uses_distribution_name() -> None:
    import importlib.metadata

    def fake_version(distribution: str) -> str:
        if distribution == "dist-name":
            return "1.2.3"
        raise importlib.metadata.PackageNotFoundError(distribution)

    dep = Dependency("import_name", pkg_name_to_install="dist-name[extra]")
    with patch("importlib.metadata.version", side_effect=fake_version):
        assert dep.get_version() == "1.2.3"


def test_broken_install_is_reported_for_upgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = tmp_path / "marimo_broken_pkg"
    package.mkdir()
    (package / "__init__.py").write_text(
        "from marimo_missing_dependency import thing\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "marimo_broken_pkg", raising=False)

    dep = Dependency("marimo_broken_pkg", min_version="1.0.0")

    assert dep.get_version() is None
    assert DependencyManager.missing_packages(dep) == [
        "marimo_broken_pkg>=1.0.0"
    ]


def test_has_does_not_warn_about_version_mismatch(
    capsys: pytest.CaptureFixture[str],
) -> None:
    dep = Dependency("pkg", min_version="2.0.0")

    with (
        patch("importlib.util.find_spec", return_value=object()),
        patch.object(dep, "get_version", return_value="1.0.0"),
    ):
        assert dep.has()

    assert capsys.readouterr().err == ""


def test_require_warns_about_version_mismatch(
    capsys: pytest.CaptureFixture[str],
) -> None:
    dep = Dependency("pkg", min_version="2.0.0", max_version="3.0.0")

    with (
        patch("importlib.util.find_spec", return_value=object()),
        patch.object(dep, "get_version", return_value="1.0.0"),
    ):
        dep.require("for testing")

    assert capsys.readouterr().err == (
        "pkg >=2.0.0,<3.0.0 is required for testing, but 1.0.0 is installed. "
        "Some features may not work correctly.\n\n"
    )


def test_require_is_silent_within_bounds(
    capsys: pytest.CaptureFixture[str],
) -> None:
    dep = Dependency("pkg", min_version="2.0.0")

    with (
        patch("importlib.util.find_spec", return_value=object()),
        patch.object(dep, "get_version", return_value="2.1.0"),
    ):
        dep.require("for testing")

    assert capsys.readouterr().err == ""


def test_require_raises_dependency_not_found_error() -> None:
    dep = Dependency("missing_module", pkg_name_to_install="missing-package")

    with pytest.raises(DependencyNotFoundError) as excinfo:
        dep.require("for testing")

    assert excinfo.value.name == "missing-package"
