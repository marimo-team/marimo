# Linting and type checking

marimo's Python format is compliant with Ruff and other Python linters and type
checkers to a degree. This guide explains how to run these tools on saved
notebooks, add type annotations, and configure your project for consistent
formatting.

## Configure your project

Using a `pyproject.toml` can ensure marimo uses the same Python environment for
your notebook as your type checker and project. This will ensure your checker
can resolve installed packages, and read configuration options specific to your
project. The commands below outline some configuration options you may consider
when using marimo in your project, and assume an existing [uv project with
marimo installed](package_management/projects.md).

=== "Ruff"

    To add Ruff to your project:

    ```bash
    uv add --dev ruff
    ```

    Suggested configuration options:

    ```toml title="pyproject.toml"
    # marimo's default line length is 79, while Ruff's is 88
    [tool.marimo.formatting]
    line_length = 88
    ```

    Ruff's [`B018` rule](https://docs.astral.sh/ruff/rules/useless-expression/) may mark a
    cell's final expression, such as `values`, as useless. You can exclude your
    notebook from that rule with a [per-file
    ignore](https://docs.astral.sh/ruff/configuration/):
    Note, `B018` is not enabled by default.

    ```toml title="pyproject.toml"
    [tool.ruff.lint.per-file-ignores]
    "notebook.py" = ["B018"]
    ```

    Run Ruff on the saved notebook file:

    ```bash
    uv run ruff check notebook.py
    uv run ruff format --check notebook.py
    ```

=== "ty"

    ty uses the annotations in generated cell signatures. For values shared
    between cells, [add variable annotations or enable inference](#adding-annotations)
    so their types are available in the saved file.

    ```bash
    uv add --dev ty
    uv run ty check notebook.py
    ```

=== "pyrefly"

    Pyrefly uses generated parameter annotations to check values shared between
    cells. Follow the [annotation guidance below](#adding-annotations) to
    supply these types.

    ```bash
    uv add --dev pyrefly
    uv run pyrefly check notebook.py
    ```

=== "mypy"

    marimo's generated cell functions can lack annotations. By default, mypy
    skips the bodies of those functions. Enable checking for them:

    ```toml title="pyproject.toml"
    [tool.mypy]
    check_untyped_defs = true
    ```

    ```bash
    uv add --dev mypy
    uv run mypy --check-untyped-defs notebook.py
    ```

    [`--check-untyped-defs`](https://mypy.readthedocs.io/en/stable/command_line.html#cmdoption-mypy-check-untyped-defs)
    includes those cell bodies, but unannotated parameters still have type
    `Any`. `mypy --strict` can still report missing parameter or return
    annotations on generated cell functions.

These commands also work as checks in CI. A type checker can still miss
errors when a cell parameter has an unknown type or `Any`, so annotate values
that other cells use.

## Code cleanliness and formatting

marimo saves each regular cell as a function. However, marimo has "[setup cell](reusing_functions.md#1-create-a-setup-cell)", [function cell](reusing_functions.md#2-define-your-function), and [class cell](reusing_functions.md#example) types that can be used to keep your code clean, organized, and more acceptable to linters and type checkers.

For instance, this saved-file excerpt uses a setup cell for the `Literal` import,
a reusable function, and an annotation for a variable used in another cell:

```python title="Excerpt from notebook.py"
with app.setup:
    from typing import Literal


@app.function
def format_temperature(value: float, unit: Literal["C", "F"]) -> str:
    return f"{value:.1f}°{unit}"


@app.cell
def _():
    unit: Literal["C", "F"] = "C"
    return (unit,)


@app.cell
def _(unit: Literal["C", "F"]):
    format_temperature(21.5, unit)
```

!!! note
    marimo uses `@app.function` for reusable functions and `@app.class_definition`
    for reusable classes.

If you edit the saved file directly, regenerate its cell signatures:

```bash
uv run marimo check --fix notebook.py
```

## Adding annotations

marimo can use Jedi to infer type annotations for cell parameters.
Enable this in your project's `pyproject.toml`:

```toml
[tool.marimo.formatting]
infer_types = "jedi"
```

The default is `"off"` since inference runs whenever marimo saves a notebook, and may noticeably
increase save time.

Review inferred annotations in the saved file and run your checker. Inference
can omit types or infer a type that is too narrow for your code.

When the inference is not picked up, add an explicit annotation to the variable
where you define it. This annotation takes precedence over inference and
propagates with inference off. For instance:

```python title="Cell 1"
values: list[float] = [1.0, 2.0, 3.0]
```

Use the variable in another cell:

```python title="Cell 2"
sum(values)
```

marimo saves the second cell with an annotated parameter:

```python title="Cell 2 in the saved Python file"
@app.cell
def _(values: list[float]):
    sum(values)
```

For types from packages such as NumPy or pandas, import the module in the
[setup cell](reusing_functions.md#1-create-a-setup-cell). This makes the type available
at module scope, where Python evaluates the generated signature. See the
[NumPy example](editor_features/watching.md#types-and-autocompletion).

## Running marimo checks

[marimo's linter](lint_rules/index.md) checks notebook structure, including duplicate definitions
and dependency cycles. Run it alongside your Python linter and type checker:

```bash
uv run marimo check --strict notebook.py
```

`--strict` makes warnings return a nonzero exit code, which is useful in CI.
Configure the enabled rules in `pyproject.toml`. For example, to check
notebook errors, runtime risks, and formatting while allowing empty cells:

```toml title="pyproject.toml"
[tool.marimo.lint]
select = ["MB", "MR", "MF"]
ignore = ["MF004"]
```

A nonempty `select` replaces the default rule selection. `ignore` removes
rules from that selection. Both accept complete rule codes or prefixes,
and `"ALL"` matches every rule. Omit `select` to keep the defaults.

For a single command, `--select` replaces the configured selection and
`--ignore` adds to the configured ignores. See the
[lint rule reference](lint_rules/index.md) for rule descriptions.

## Editor diagnostics and sandboxed notebooks

In the browser editor, enable a checker through marimo's
[language server settings](editor_features/language_server.md). Ruff lint
diagnostics are available through pylsp with `python-lsp-ruff`. Formatting
and lint diagnostics have separate settings.

In VS Code, the [marimo extension](editor_features/watching.md) provides the
notebook editor. Check diagnostics in the editor you use, and run the commands
above on the saved file before committing. Editor integrations can analyze
a different representation of the notebook, so their diagnostics can differ
from command-line results.

For [sandboxed notebooks](package_management/sandboxes.md), the notebook's
packages can differ from the packages in your project environment. Configure
your checker to use the notebook's dependencies if it reports missing imports.
Installing a package only in marimo's sandbox does not install it in your
project environment.

!!! tip
    ty has a preview [uv integration for scripts](https://docs.astral.sh/ty/reference/configuration/#project-manager) that resolves dependencies from PEP 723 metadata.

For language servers in the browser, follow the separate
[sandbox setup instructions](editor_features/language_server.md#sandbox-mode-sandbox).
