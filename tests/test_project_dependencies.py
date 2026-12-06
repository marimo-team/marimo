from __future__ import annotations

import pytest

from tests.mocks import snapshotter

snapshot = snapshotter(__file__)


def test_required_dependencies(pyproject_text: str) -> None:
    import tomlkit

    pyproject = tomlkit.loads(pyproject_text)
    deps = sorted(pyproject["project"]["dependencies"])
    snapshot("dependencies.txt", "\n".join(deps), keep_version=True)


def test_pyzmq_is_a_required_dependency(pyproject_text: str) -> None:
    """Kernel IPC imports zmq without a runtime check; sandbox code may
    assume it is present wherever marimo is."""
    import tomlkit

    pyproject = tomlkit.loads(pyproject_text)
    deps = pyproject["project"]["dependencies"]
    assert any(str(dep).startswith("pyzmq") for dep in deps)


@pytest.mark.parametrize(
    "extra",
    ["sql", "sandbox", "recommended", "lsp", "mcp"],
)
def test_optional_dependencies(extra: str, pyproject_text: str) -> None:
    import tomlkit

    pyproject = tomlkit.loads(pyproject_text)
    deps = sorted(pyproject["project"]["optional-dependencies"][extra])
    snapshot(
        f"optional-dependencies-{extra}.txt",
        "\n".join(deps),
        keep_version=True,
    )


@pytest.mark.parametrize(
    ("dependency", "extra"),
    [
        ("pydantic_ai", "recommended"),
        ("nbformat", "recommended"),
        ("polars", "sql"),
        ("duckdb", "sql"),
    ],
)
def test_dependency_bounds_match_extra(
    dependency: str, extra: str, pyproject_text: str
) -> None:
    """Missing-package prompts enforce these bounds, so keep them in sync."""
    import tomlkit
    from packaging.requirements import Requirement
    from packaging.specifiers import SpecifierSet
    from packaging.utils import canonicalize_name

    from marimo._dependencies.dependencies import DependencyManager

    dep = getattr(DependencyManager, dependency)
    assert dep.pkg_name_to_install is not None
    distribution = canonicalize_name(Requirement(dep.pkg_name_to_install).name)

    pyproject = tomlkit.loads(pyproject_text)
    requirements = [
        Requirement(str(raw))
        for raw in pyproject["project"]["optional-dependencies"][extra]
    ]
    (requirement,) = [
        req
        for req in requirements
        if canonicalize_name(req.name) == distribution
        and (req.marker is None or req.marker.evaluate())
    ]

    assert SpecifierSet(dep.bounds()) == requirement.specifier
