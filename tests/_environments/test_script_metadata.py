# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import platform
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from marimo._environments import script_metadata
from marimo._environments.uv import UvNotFoundError, is_uv_available
from tests._environments._carrier_worker import enter_carrier

HAS_UV = is_uv_available()

BLOCK_WITH_TOOL_TABLES = """\
# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy"]
#
# [tool.uv.sources]
# numpy = { path = "../numpy" }
#
# [tool.marimo.export]
# lock_kind = "resolved"
# ///
"""


def _read_with_pep723_regex(source: str) -> dict[str, object]:
    # Use the PEP reference regex independently of marimo's permissive reader.
    pattern = (
        r"(?m)^# /// (?P<type>[a-zA-Z0-9-]+)$\s"
        r"(?P<content>(^#(| .*)$\s)+)^# ///$"
    )
    matches = [
        match
        for match in re.finditer(pattern, source.replace("\r\n", "\n"))
        if match.group("type") == "script"
    ]
    assert len(matches) == 1
    content = "".join(
        line[2:] if line.startswith("# ") else line[1:]
        for line in matches[0].group("content").splitlines(keepends=True)
    )
    return tomllib.loads(content)


@pytest.mark.parametrize(
    ("manifest", "expected"),
    [
        (
            "# /// script\n# [tool.pixi.workspace]\n# channels = []\n# ///\n",
            True,
        ),
        (
            "# /// script\n# [tool.marimo.venv]\n# path = '.venv'\n# ///\n",
            False,
        ),
        ("import marimo\n", False),
        ("# /// script\n# [tool.pixi\n# ///\n", False),
    ],
)
def test_declares_pixi(tmp_path: Path, manifest: str, expected: bool) -> None:
    notebook = tmp_path / "notebook.py"
    notebook.write_text(manifest)
    assert script_metadata.declares_pixi(str(notebook)) is expected


def test_loads_returns_none_without_block() -> None:
    assert script_metadata.loads("print('hi')\n") is None


@pytest.mark.parametrize("separator", ["", "\n"])
def test_loads_rejects_multiple_blocks(separator: str) -> None:
    block = "# /// script\n# dependencies = []\n# ///\n"
    with pytest.raises(ValueError, match="Multiple"):
        script_metadata.loads(block + separator + block)


def test_loads_ignores_other_block_types() -> None:
    script = (
        "# /// script\n# dependencies = []\n# ///\n"
        '# /// other\n# value = "other metadata"\n# ///\n'
    )
    assert script_metadata.loads(script) == {"dependencies": []}


def test_dumps_round_trips_tool_tables() -> None:
    project = script_metadata.loads(BLOCK_WITH_TOOL_TABLES)
    assert project is not None
    assert project["tool"]["uv"]["sources"]["numpy"] == {"path": "../numpy"}
    assert script_metadata.loads(script_metadata.dumps(project)) == project


def test_replace_block_keeps_backslashes_literal() -> None:
    code = BLOCK_WITH_TOOL_TABLES + "\nimport marimo\n"
    block = (
        '# /// script\n# dependencies = ["pkg @ file://C:\\\\wheels"]\n# ///'
    )
    replaced = script_metadata.replace_block(code, block)
    assert "C:\\\\wheels" in replaced
    assert "import marimo" in replaced


def test_wrap_block() -> None:
    assert script_metadata.wrap_block('dependencies = ["numpy"]') == (
        '# /// script\n# dependencies = ["numpy"]\n# ///'
    )


@pytest.mark.parametrize(
    "error",
    [
        UvNotFoundError(),
        subprocess.TimeoutExpired(["uv", "add"], timeout=60),
        FileNotFoundError(
            2, "No such file or directory", "/missing/notebooks"
        ),
    ],
)
def test_edit_normalizes_invocation_failures(
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        del args, kwargs
        raise error

    monkeypatch.setattr(script_metadata, "uv", fail)

    with pytest.raises(script_metadata.ScriptMetadataError) as exc_info:
        script_metadata.add_dependencies("notebook.py", ["idna"])

    assert exc_info.value.__cause__ is error
    assert str(error) in str(exc_info.value)


def test_failed_frontmatter_edit_preserves_notebook_and_removes_carrier(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    original = """---
title: Test
pyproject: |
  dependencies = []
---

# Hello
"""
    notebook = tmp_path / "notebook.md"
    notebook.write_text(original)
    error = UvNotFoundError("uv disappeared")

    def fail(*args: object, **kwargs: object) -> None:
        del args, kwargs
        raise error

    monkeypatch.setattr(script_metadata, "uv", fail)

    with pytest.raises(script_metadata.ScriptMetadataError) as exc_info:
        script_metadata.add_dependencies(str(notebook), ["idna"])

    assert exc_info.value.__cause__ is error
    assert str(error) in str(exc_info.value)
    assert notebook.read_text() == original
    assert [path.name for path in tmp_path.iterdir()] == ["notebook.md"]


@pytest.mark.network
@pytest.mark.skipif(not HAS_UV, reason="uv required")
def test_ensure_marimo_adds_marimo(tmp_path: Path) -> None:
    script_path = tmp_path / "test.py"
    script_path.write_text(
        """# /// script
# dependencies = ["numpy"]
# ///
import marimo
"""
    )

    script_metadata.ensure_marimo(str(script_path))

    content = script_path.read_text()
    assert "marimo" in content
    assert "numpy" in content


def test_ensure_noop_when_present(tmp_path: Path) -> None:
    original = """# /// script
# requires-python = ">=3.10"
# dependencies = ["marimo", "numpy"]
# ///
import marimo
"""
    script_path = tmp_path / "test.py"
    script_path.write_text(original)

    script_metadata.ensure_marimo(str(script_path))
    script_metadata.ensure_requires_python(str(script_path))

    assert script_path.read_text() == original


def test_ensure_marimo_noop_for_missing_or_empty_file(
    tmp_path: Path,
) -> None:
    script_metadata.ensure_marimo(str(tmp_path / "missing.py"))
    empty = tmp_path / "empty.py"
    empty.write_text("")
    script_metadata.ensure_marimo(str(empty))
    assert empty.read_text() == ""


@pytest.mark.network
@pytest.mark.skipif(not HAS_UV, reason="uv required")
def test_ensure_adds_when_no_metadata(tmp_path: Path) -> None:
    script_path = tmp_path / "test.py"
    script_path.write_text("import marimo\napp = marimo.App()\n")

    script_metadata.ensure_marimo(str(script_path))
    script_metadata.ensure_requires_python(str(script_path))

    content = script_path.read_text()
    assert "# /// script" in content
    assert "marimo" in content
    assert "requires-python" in content


def test_ensure_requires_python_only_touches_the_header(
    tmp_path: Path,
) -> None:
    """Regression test for #8054.

    The multi-line deps list must not be reformatted, and similar-looking
    text elsewhere in the file (e.g. docstrings) must not be modified.
    """
    original = '''# /// script
# dependencies = [
#     "polars",
#     "marimo>=0.8.0",
# ]
# ///
import marimo

app = marimo.App()

@app.cell
def __():
    """
    Example of PEP 723 metadata:

    # /// script
    # requires-python = ">=3.11"
    # ///
    """
    return ()
'''
    script_path = tmp_path / "test.py"
    script_path.write_text(original)

    script_metadata.ensure_requires_python(str(script_path))

    major, minor = platform.python_version_tuple()[:2]
    expected = original.replace(
        "# /// script\n",
        f'# /// script\n# requires-python = ">={major}.{minor}"\n',
        1,
    )
    assert script_path.read_text() == expected


@pytest.mark.network
@pytest.mark.skipif(not HAS_UV, reason="uv required")
def test_add_and_remove_dependencies(tmp_path: Path) -> None:
    script_path = tmp_path / "test.py"
    script_path.write_text(
        """# /// script
# dependencies = []
# ///
"""
    )

    script_metadata.add_dependencies(str(script_path), ["idna"])
    project = script_metadata.loads(script_path.read_text())
    assert project is not None
    assert any(dep.startswith("idna") for dep in project["dependencies"])

    script_metadata.remove_dependencies(str(script_path), ["idna"])
    project = script_metadata.loads(script_path.read_text())
    assert project is not None
    assert project["dependencies"] == []


@pytest.mark.skipif(not HAS_UV, reason="uv required")
def test_frontmatter_edit_resolves_relative_sources(tmp_path: Path) -> None:
    """Relative `[tool.uv.sources]` paths resolve against the notebook's
    directory: the carrier lives next to the notebook, so uv anchors them
    natively and the round-trip leaves them untouched."""
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "pyproject.toml").write_text(
        '[project]\nname = "mylib"\nversion = "0.1.0"\n'
    )
    notebook = tmp_path / "notebook.md"
    notebook.write_text(
        """---
pyproject: |
  requires-python = ">=3.11"
  dependencies = []

  [tool.uv.sources]
  mylib = { path = "./lib" }
---

# Hello
"""
    )

    script_metadata.add_dependencies(str(notebook), ["mylib"])

    content = notebook.read_text()
    assert "mylib" in content
    assert 'path = "./lib"' in content
    # The carrier is deleted when the edit finishes.
    assert sorted(p.name for p in tmp_path.iterdir()) == ["lib", "notebook.md"]


@pytest.mark.skipif(not HAS_UV, reason="uv required")
@pytest.mark.parametrize(
    ("suffix", "key", "separator"),
    [
        (".md", "pyproject", "\n"),
        (".md", "header", "\n\n\n"),
        (".qmd", "pyproject", "\r\n\r\n"),
        (".qmd", "header", " \n\n"),
    ],
)
def test_frontmatter_edit_preserves_body(
    tmp_path: Path, suffix: str, key: str, separator: str
) -> None:
    from marimo._convert.markdown.to_ir import extract_frontmatter
    from marimo._utils import yaml

    notebook = tmp_path / f"notebook{suffix}"
    metadata = 'dependencies = ["numpy"]'
    if key == "header":
        metadata = script_metadata.wrap_block(metadata)
    header = yaml.marimo_compat_dump(
        {"title": "Test", key: metadata}, sort_keys=False
    )
    body = separator + "    indented code\r\n\r\n# Hello\n\n"
    notebook.write_bytes(f"---\n{header}---{body}".encode())

    script_metadata.remove_dependencies(str(notebook), ["numpy"])

    content = notebook.read_bytes().decode()
    assert content.endswith("---" + body)
    frontmatter, _ = extract_frontmatter(content)
    assert frontmatter["title"] == "Test"
    updated = frontmatter[key]
    if key == "pyproject":
        updated = script_metadata.wrap_block(updated)
    project = script_metadata.loads(updated)
    assert project is not None
    assert project["dependencies"] == []


@pytest.mark.skipif(not HAS_UV, reason="uv required")
def test_edits_accept_relative_notebook_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """uv runs from the notebook's directory, so a relative target with a
    directory component must not be re-resolved against that directory."""
    notebooks = tmp_path / "notebooks"
    notebooks.mkdir()
    (notebooks / "nb.py").write_text(
        """# /// script
# dependencies = ["numpy"]
# ///
""",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    script_metadata.remove_dependencies("notebooks/nb.py", ["numpy"])

    project = script_metadata.loads((notebooks / "nb.py").read_text())
    assert project is not None
    assert project["dependencies"] == []


def test_materialize_python_notebook_is_itself(tmp_path: Path) -> None:
    script = tmp_path / "nb.py"
    script.write_text("# /// script\n# dependencies = []\n# ///\n")

    with script_metadata.materialized_for_environment(
        str(script)
    ) as materialized:
        assert materialized.path == str(script)
        assert materialized.directory == str(tmp_path)
    assert script.exists()


def test_materialize_markdown_carrier_is_adjacent_and_stable(
    tmp_path: Path,
) -> None:
    """The carrier sits next to the notebook under a versioned,
    deterministic name, carries the header verbatim, and is deleted on
    exit."""
    notebook = tmp_path / "notebook.md"
    notebook.write_text(
        """---
pyproject: |
  dependencies = []

  [tool.uv.sources]
  mylib = { path = "./lib" }
---

# Hello
"""
    )

    with script_metadata.materialized_for_environment(str(notebook)) as first:
        assert first.directory == str(tmp_path)
        carrier = Path(first.path)
        assert carrier.parent == tmp_path
        assert carrier.name == ".marimo-v1-notebook.md.py"
        # The header is verbatim: relative paths are uv's to anchor.
        assert 'path = "./lib"' in carrier.read_text()
    assert not carrier.exists()

    with script_metadata.materialized_for_environment(str(notebook)) as second:
        assert second.path == first.path
    assert list(tmp_path.iterdir()) == [notebook]


@pytest.mark.parametrize("separate_process", [False, True])
def test_stable_carrier_lifetime_is_serialized(
    tmp_path: Path, separate_process: bool
) -> None:
    import multiprocessing
    import threading

    notebook = tmp_path / "notebook.md"
    notebook.write_text("---\npyproject: |\n  dependencies = []\n---\n")
    context = (
        multiprocessing.get_context("spawn") if separate_process else threading
    )
    attempting = context.Event()
    entered = context.Event()
    worker_type = context.Process if separate_process else threading.Thread
    temporary_directory = tmp_path / "worker-tmp"
    temporary_directory.mkdir()
    worker = worker_type(
        target=enter_carrier,
        args=(
            str(notebook),
            attempting,
            entered,
            str(temporary_directory) if separate_process else None,
        ),
    )
    try:
        with script_metadata.materialized_for_environment(
            str(notebook)
        ) as materialized:
            worker.start()
            # Allow cold interpreter startup before checking lock contention.
            assert attempting.wait(timeout=60)
            assert not entered.wait(timeout=0.2)
            assert Path(materialized.path).exists()
    finally:
        worker.join(timeout=10)
        if separate_process and worker.is_alive():
            worker.terminate()
            worker.join(timeout=10)
            pytest.fail("Carrier worker did not exit after releasing the lock")
    assert not worker.is_alive()
    assert entered.is_set()
    assert not Path(materialized.path).exists()


def test_old_active_carriers_are_preserved(tmp_path: Path) -> None:
    import os
    import time

    notebook = tmp_path / "notebook.md"
    notebook.write_text("---\npyproject: |\n  dependencies = []\n---\n")
    with script_metadata.materialized_for_environment(
        str(notebook)
    ) as materialized:
        carrier = Path(materialized.path)
        old = time.time() - 3600
        os.utime(carrier, (old, old))
        with script_metadata._carrier(str(notebook), "# editing"):
            assert carrier.exists()


@pytest.mark.timeout(15)
def test_stranded_stable_carrier_is_reclaimed(tmp_path: Path) -> None:
    notebook = tmp_path / "notebook.md"
    notebook.write_text("---\npyproject: |\n  dependencies = []\n---\n")
    worker = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import sys, time\n"
                "from marimo._environments import script_metadata\n"
                "with script_metadata.materialized_for_environment(sys.argv[1]) as target:\n"
                "    print(target.path, flush=True)\n"
                "    time.sleep(60)\n"
            ),
            str(notebook),
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert worker.stdout is not None
        stranded = Path(worker.stdout.readline().strip())
        assert stranded.is_file()
    finally:
        worker.kill()
        worker.wait(timeout=5)
        if worker.stdout is not None:
            worker.stdout.close()
    assert stranded.exists()
    notebook.write_text(
        '---\npyproject: |\n  dependencies = ["requests"]\n---\n'
    )
    with script_metadata.materialized_for_environment(
        str(notebook)
    ) as materialized:
        assert (
            'dependencies = ["requests"]'
            in Path(materialized.path).read_text()
        )
    assert not stranded.exists()


@pytest.mark.parametrize("kind", ["carrier", "lock"])
def test_carrier_symlinks_do_not_modify_target(
    tmp_path: Path,
    kind: str,
) -> None:
    notebook = tmp_path / "notebook.md"
    notebook.write_text("---\npyproject: |\n  dependencies = []\n---\n")
    target = tmp_path / "precious.txt"
    target.write_text("do not touch")
    link = (
        tmp_path / ".marimo-v1-notebook.md.py"
        if kind == "carrier"
        else script_metadata._notebook_lock_path(str(notebook)).with_suffix(
            ".carrier.lock"
        )
    )
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("symlinks unavailable")
    try:
        with pytest.raises(
            script_metadata.ScriptMetadataError, match="symlink"
        ):
            with script_metadata.materialized_for_environment(str(notebook)):
                pytest.fail("must reject the symlink")
        assert target.read_text() == "do not touch"
    finally:
        link.unlink()


@pytest.mark.skipif(
    sys.platform == "win32", reason="requires POSIX permissions"
)
@pytest.mark.parametrize("stable", [False, True])
def test_readonly_notebook_directory_fails_clearly(
    tmp_path: Path, stable: bool
) -> None:
    import os

    notebook = tmp_path / "notebook.md"
    notebook.write_text("---\npyproject: |\n  dependencies = []\n---\n")
    carrier = (
        script_metadata.materialized_for_environment(str(notebook))
        if stable
        else script_metadata._carrier(str(notebook), "# edit")
    )
    os.chmod(tmp_path, 0o500)
    try:
        with pytest.raises(
            script_metadata.ScriptMetadataError, match="directory writable"
        ):
            with carrier:
                pytest.fail("must preserve adjacent path semantics")
    finally:
        os.chmod(tmp_path, 0o700)


@pytest.mark.parametrize("suffix", [".py", ".md", ".qmd"])
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_replace_whole_manifest_preserves_custom_tables_and_notebook(
    tmp_path: Path, suffix: str, newline: str
) -> None:
    path = tmp_path / f"notebook{suffix}"
    original = 'dependencies = ["numpy==0.0.0"]\n'
    replacement = '''# Keep this comment and the user's table order.
notes = """
/// example
"""

[tool.custom]
label = "my experiment"

[tool.uv.sources]
numpy = { path = "../numpy", editable = true }

[tool.pixi.dependencies]
python = ">=3.12"
'''
    body = "\n# Notebook content\nprint('unchanged')\n"
    if suffix == ".py":
        source = script_metadata.wrap_block(original) + "\n" + body
    else:
        source = (
            "---\ntitle: My notebook\npyproject: |\n"
            '  dependencies = ["numpy==0.0.0"]\n---\n' + body
        )
    path.write_bytes(source.replace("\n", newline).encode())
    previous = script_metadata.read_manifest(str(path))
    saved = script_metadata.write_manifest(
        str(path), replacement, previous=previous
    )
    assert saved == replacement
    assert path.read_bytes().endswith(body.replace("\n", newline).encode())
    if suffix != ".py":
        assert "title: My notebook" in path.read_text()


def test_manifest_repair_rejects_stale_edits_but_preserves_new_code(
    tmp_path: Path,
) -> None:
    path = tmp_path / "notebook.py"
    broken = "dependencies = [\n"
    path.write_text(script_metadata.wrap_block(broken) + "\nprint('old')\n")
    previous = script_metadata.read_manifest(str(path))
    path.write_text(path.read_text().replace("print('old')", "print('new')"))
    script_metadata.write_manifest(
        str(path), "[tool.custom]\nvalue = 1\n", previous=previous
    )
    saved = path.read_text()
    with pytest.raises(script_metadata.ManifestConflictError):
        script_metadata.write_manifest(
            str(path), "dependencies = []\n", previous=previous
        )
    with pytest.raises(ValueError):
        script_metadata.write_manifest(str(path), broken, previous=previous)
    with pytest.raises(
        script_metadata.ScriptMetadataError, match="script markers"
    ):
        script_metadata.write_manifest(
            str(path),
            'value = """\n///\n"""\n',
            previous=script_metadata.read_manifest(str(path)),
        )
    assert path.read_text() == saved
    assert saved.endswith("print('new')\n")


def test_manifest_replacement_preserves_crlf_notebook_code(
    tmp_path: Path,
) -> None:
    path = tmp_path / "notebook.py"
    path.write_bytes(
        b'# /// script\r\n# dependencies = []\r\n# ///\r\nprint("keep")\r\n'
    )
    previous = script_metadata.read_manifest(str(path))
    script_metadata.write_manifest(
        str(path), "[tool.custom]\nvalue = 1\n", previous=previous
    )
    assert (
        path.read_bytes()
        == b'# /// script\r\n# [tool.custom]\r\n# value = 1\r\n# ///\r\nprint("keep")\r\n'
    )


@pytest.mark.parametrize("owned_first", [True, False])
def test_script_edits_preserve_marimo_block(
    tmp_path: Path, owned_first: bool
) -> None:
    owned = script_metadata.wrap_block(
        '[display]\nnotebook_width = "full"', block_type="marimo"
    )
    dependency = script_metadata.dumps({"dependencies": ["marimo"]})
    blocks = [owned, dependency] if owned_first else [dependency, owned]
    code = "\n".join(blocks) + "\nprint('hello')\n"
    path = tmp_path / "notebook.py"
    path.write_text(code)
    manifest = script_metadata.read_manifest(str(path))
    script_metadata.write_manifest(
        str(path), 'dependencies = ["marimo", "numpy"]', previous=manifest
    )
    updated = path.read_text()
    assert owned in updated
    assert script_metadata.loads(updated)["dependencies"] == [
        "marimo",
        "numpy",
    ]
    assert "print('hello')" in updated
    assert _read_with_pep723_regex(updated) == {
        "dependencies": ["marimo", "numpy"]
    }
    replaced = script_metadata.replace_block(
        code, script_metadata.dumps({"dependencies": []})
    )
    assert owned in replaced
    assert script_metadata.loads(replaced) == {"dependencies": []}
    assert _read_with_pep723_regex(replaced) == {"dependencies": []}
    assert script_metadata._metadata_block(str(path)).startswith(
        "# /// script\n"
    )


@pytest.mark.parametrize("existing_script", [False, True])
def test_copy_metadata_copies_script_block_only(
    tmp_path: Path, existing_script: bool
) -> None:
    owned = script_metadata.wrap_block(
        '[runtime]\nsql_output = "native"', block_type="marimo"
    )
    source = tmp_path / "source.py"
    target = tmp_path / "target.py"
    source.write_text(
        owned + "\n" + script_metadata.dumps({"dependencies": ["marimo"]})
    )
    target.write_text(
        owned
        + (
            "\n" + script_metadata.dumps({"dependencies": []})
            if existing_script
            else ""
        )
    )
    script_metadata.copy_metadata(str(source), str(target))
    assert target.read_text().count("# /// marimo") == 1
    assert script_metadata.loads(target.read_text()) == {
        "dependencies": ["marimo"]
    }
    assert owned in target.read_text()
    assert _read_with_pep723_regex(target.read_text()) == {
        "dependencies": ["marimo"]
    }


@pytest.mark.parametrize("suffix", [".py", ".md", ".qmd"])
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("existing_script", [False, True])
def test_sandbox_initialization_preserves_owned_block(
    tmp_path: Path, suffix: str, newline: str, existing_script: bool
) -> None:
    owned = script_metadata.wrap_block(
        '[runtime]\nsql_output = "native"', block_type="marimo"
    )
    from marimo._utils import yaml

    path = tmp_path / f"notebook{suffix}"
    header = (
        script_metadata.dumps({"dependencies": []}) + "\n" + owned
        if existing_script
        else owned
    )
    if suffix == ".py":
        source = "#!/usr/bin/env python\n" + header + "\nprint('hello')\n"
    else:
        frontmatter = yaml.marimo_compat_dump(
            {"header": header}, sort_keys=False
        )
        source = f"---\n{frontmatter}---\n\nNotebook body\n"
    path.write_bytes(source.replace("\n", newline).encode())
    script_metadata.ensure_metadata_block(str(path))
    with script_metadata.materialized_for_environment(str(path)) as target:
        content = Path(target.path).read_text()
        assert owned in content
        assert script_metadata.loads(content) == {"dependencies": []}
        assert _read_with_pep723_regex(content) == {"dependencies": []}
    if suffix == ".py":
        assert path.read_bytes().startswith(
            b"#!/usr/bin/env python" + newline.encode()
        )
        assert path.read_bytes().endswith(f"print('hello'){newline}".encode())
    else:
        assert path.read_bytes().endswith(f"Notebook body{newline}".encode())


def test_dependency_rollback_preserves_newer_notebook_settings(
    tmp_path: Path,
) -> None:
    owned = script_metadata.wrap_block(
        '[display]\nnotebook_width = "full"', block_type="marimo"
    )
    path = tmp_path / "notebook.py"
    path.write_text(
        owned + "\n" + script_metadata.dumps({"dependencies": ["marimo"]})
    )

    def fail_to_resolve() -> None:
        with script_metadata.metadata_transaction(str(path)):
            changed = script_metadata.replace_block(
                path.read_text(),
                script_metadata.dumps({"dependencies": ["numpy"]}),
            )
            changed = script_metadata.replace_block(
                changed,
                owned.replace('"full"', '"compact"'),
                block_type="marimo",
            )
            path.write_text(changed)
            raise RuntimeError("Failed to resolve")

    with pytest.raises(RuntimeError, match="Failed to resolve"):
        fail_to_resolve()
    assert script_metadata.loads(path.read_text()) == {
        "dependencies": ["marimo"]
    }
    assert script_metadata.loads(path.read_text(), block_type="marimo") == {
        "display": {"notebook_width": "compact"}
    }


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_manifest_insertion_separates_owned_metadata(
    tmp_path: Path, newline: str
) -> None:
    owned = script_metadata.wrap_block(
        '[runtime]\nsql_output = "auto"', block_type="marimo"
    )
    path = tmp_path / "notebook.py"
    path.write_bytes(
        ("#!/usr/bin/env python\n" + owned + "\nprint('hello')\n")
        .replace("\n", newline)
        .encode()
    )
    script_metadata.write_manifest(
        str(path), "dependencies = []\n", previous=""
    )
    content = path.read_text()
    assert _read_with_pep723_regex(content) == {"dependencies": []}
    assert script_metadata.loads(content, block_type="marimo") == {
        "runtime": {"sql_output": "auto"}
    }


@pytest.mark.skipif(not HAS_UV, reason="uv required")
def test_uv_accepts_sandbox_metadata_alongside_notebook_settings(
    tmp_path: Path,
) -> None:
    path = tmp_path / "notebook.py"
    path.write_text(
        script_metadata.wrap_block(
            '[runtime]\nsql_output = "auto"', block_type="marimo"
        )
        + "\nprint('hello')\n"
    )
    script_metadata.ensure_metadata_block(str(path))
    result = subprocess.run(
        [
            "uv",
            "run",
            "--offline",
            "--no-python-downloads",
            "--python",
            sys.executable,
            str(path),
        ],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        text=True,
    )
    assert result.stdout.strip() == "hello"


@pytest.mark.parametrize("owned_first", [None, False, True])
def test_notebook_setting_edits_separate_metadata_blocks(
    owned_first: bool | None,
) -> None:
    from marimo._config.notebook import update_config_header

    dependency = script_metadata.dumps({"dependencies": []})
    owned = script_metadata.wrap_block(
        '[runtime]\nsql_output = "auto"', block_type="marimo"
    )
    blocks = [dependency]
    if owned_first is not None:
        blocks.insert(0 if owned_first else 1, owned)
    updated = update_config_header(
        "\n".join(blocks), {"runtime": {"sql_output": "native"}}
    )
    assert _read_with_pep723_regex(updated) == {"dependencies": []}
    assert script_metadata.loads(updated, block_type="marimo") == {
        "runtime": {"sql_output": "native"}
    }
