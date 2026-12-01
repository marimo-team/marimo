from __future__ import annotations

from tests.mocks import snapshotter
from tests.utils import explore_module, modules_imported_by

snapshot = snapshotter(__file__)

# Packages that `import marimo` must leave unloaded; add to this when
# deferring another import.
LAZY_PACKAGES = ("marimo._lint",)


def test_api():
    import marimo as mo

    results = explore_module(mo)
    assert len(results) > 0
    snapshot("api.txt", "\n".join(results))


def test_import_marimo_defers_lazy_packages() -> None:
    modules = modules_imported_by("import marimo")
    assert "marimo._runtime.runtime" in modules
    assert sorted(m for m in modules if m.startswith(LAZY_PACKAGES)) == []
