# Using Python linters and type checkers

marimo's Python format works with Python linters and type checkers such as
Ruff, mypy, ty, and Pyrefly. This guide explains how to run these tools on
saved notebooks, add type annotations, and configure your project for
consistent formatting.

## Configure your project

Run your type checker in the same Python environment as marimo so it can
find the packages that your notebook imports.

The examples below use uv and Pixi with
[marimo installed in a project](package_management/projects.md).
The `pyproject.toml` settings work with any project manager that marimo supports.

=== "Ruff"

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

    ```toml title="pyproject.toml"
    [tool.ruff.lint.per-file-ignores]
    "notebook.py" = ["B018"]
    ```

    Run Ruff on the saved notebook file:

    === "uv"

        ```bash
        uv add --dev ruff
        uv run ruff check notebook.py
        uv run ruff format --check notebook.py
        ```

    === "Pixi"

        ```bash
        pixi add --pypi ruff
        pixi run ruff check notebook.py
        pixi run ruff format --check notebook.py
        ```

=== "mypy"

    By default, mypy skips the body of a cell function without type
    annotations. To check these cells, set `check_untyped_defs` in
    `pyproject.toml` or pass
    [`--check-untyped-defs`](https://mypy.readthedocs.io/en/stable/command_line.html#cmdoption-mypy-check-untyped-defs)
    on the command line.

    ```toml title="pyproject.toml"
    [tool.mypy]
    check_untyped_defs = true
    ```

    === "uv"

        ```bash
        uv add --dev mypy
        uv run mypy --check-untyped-defs notebook.py
        ```

    === "Pixi"

        ```bash
        pixi add --pypi mypy
        pixi run mypy --check-untyped-defs notebook.py
        ```

    mypy still treats unannotated parameters as `Any`. With `mypy --strict`,
    you can also get errors for missing parameter and return annotations
    in cell functions.

=== "ty"

    To check variables that you use across cells, ty reads the type
    annotations on cell parameters. You can [annotate the variables yourself
    or let marimo infer their types](#adding-annotations).

    === "uv"

        ```bash
        uv add --dev ty
        uv run ty check notebook.py
        ```

    === "Pixi"

        ```bash
        pixi add --pypi ty
        pixi run ty check notebook.py
        ```

=== "pyrefly"

    Pyrefly uses generated parameter annotations to check values shared between
    cells. Follow the [annotation guidance below](#adding-annotations) to
    supply these types.

    Use the `default` preset to check argument types. Without a configuration
    file, Pyrefly uses the `basic` preset, which skips these checks.

    === "uv"

        ```bash
        uv add --dev pyrefly
        uv run pyrefly check --preset default notebook.py
        ```

    === "Pixi"

        ```bash
        pixi add --pypi pyrefly
        pixi run pyrefly check --preset default notebook.py
        ```

You can also run these commands in continuous integration (CI).
Type checkers can miss errors for parameters with an unknown type or the
type `Any`, so annotate variables that you use across cells.

## Adding annotations

marimo can be configured to automatically add type annotations to cell
parameters. To enable this, set `infer_types = "jedi"` under
`[tool.marimo.formatting]` in your project's `pyproject.toml`.

The default is `"off"`. With `"jedi"`, marimo infers types each time you save
a notebook or run `marimo check --fix`. Type inference can slow down saves.

For example, suppose you define `temperature = 21.5` in one cell and print
it in another. Here is what changes in the saved file.

```diff
 @app.cell
-def _(temperature):
+def _(temperature: float):
     print(temperature)
```

Review the annotations in the saved file and run your type checker.
If marimo cannot determine a variable's type, it leaves the corresponding
cell parameter unannotated.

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

If you use a type from a package like NumPy or pandas, import the package
in the [setup cell](reusing_functions.md#1-create-a-setup-cell). Python can
then resolve the type in your cell annotations. See the
[NumPy example](editor_features/watching.md#types-and-autocompletion).

### Code cleanliness

marimo saves each regular cell as a function. However, marimo has "[setup cell](reusing_functions.md#1-create-a-setup-cell)", [function cell](reusing_functions.md#2-define-your-function), and [class cell](reusing_functions.md#example) types that can be used to define imports, types, and reusable functions and classes at module level.

For instance:

```python title="Excerpt from notebook.py"
with app.setup:
    # Import Literal in setup so function and cell annotations can use it.
    from typing import Literal


@app.function
def format_temperature(value: float, unit: Literal["C", "F"]) -> str:
    # Literal can be safely used in a function here, and the function is now
    # "module level" meaning it can be imported into other scripts.
    return f"{value:.1f}°{unit}"


@app.cell
def _():
    # This annotation is copied to cells that use unit.
    unit: Literal["C", "F"] = "C"
    return (unit,)


@app.cell
def _(unit: Literal["C", "F"]):
    # Passing "K" here would be a type error.
    format_temperature(21.5, unit)
```

!!! note
    marimo uses `@app.function` for reusable functions and `@app.class_definition`
    for reusable classes.

If you edit the Python file directly, run `marimo check --fix` to update
the parameters of your cell functions.

=== "uv"

    ```bash
    uv run marimo check --fix notebook.py
    ```

=== "Pixi"

    ```bash
    pixi run marimo check --fix notebook.py
    ```

## Type aliases

In Python 3.12 and later, the
[`type` keyword](https://docs.python.org/3/reference/simple_stmts.html#the-type-statement)
enables users to define their own type aliases. To use these aliases in a
[top-level function](reusing_functions.md#overview), you must define them
in the [setup cell](reusing_functions.md#1-create-a-setup-cell).

```python title="Excerpt from notebook.py"
with app.setup:
    from typing import Literal

    type TemperatureUnit = Literal["C", "F"]


@app.function
def format_temperature(value: float, unit: TemperatureUnit) -> str:
    return f"{value:.1f}°{unit}"
```

## Running marimo checks

[marimo's linter](lint_rules/index.md) checks notebook structure, including duplicate definitions
and dependency cycles. Run it alongside your Python linter and type checker:

=== "uv"

    ```bash
    uv run marimo check --strict notebook.py
    ```

=== "Pixi"

    ```bash
    pixi run marimo check --strict notebook.py
    ```

Use `--strict` in CI to make `marimo check` exit with a nonzero status
for warnings as well as errors.

You can choose which rules to run in `pyproject.toml`. This example checks
for notebook errors, runtime risks, and formatting issues while allowing
empty cells.

```toml title="pyproject.toml"
[tool.marimo.lint]
select = ["MB", "MR", "MF"]
ignore = ["MF004"]
```

Use `select` to choose the rules to check and `ignore` to skip specific
rules. Both settings accept rule codes, prefixes, and `"ALL"`. If you omit
`select` or leave it empty, marimo uses the default rules.

See the [lint rule reference](lint_rules/index.md) for details.

## Per-notebook settings

To allow empty cells in only one notebook, move `ignore = ["MF004"]` from
`pyproject.toml` to the [inline script metadata (PEP 723)](https://peps.python.org/pep-0723/)
at the top of that notebook.

```python
# /// script
# [tool.marimo.lint]
# ignore = ["MF004"]
# ///
```

You can also list the notebook's dependencies in this block. If you use
a [sandbox](package_management/sandboxes.md), marimo installs them in a
separate environment. To check the notebook from your project, install
the same packages in your project environment.

!!! tip
    ty can [use uv to install the notebook's dependencies](https://docs.astral.sh/ty/reference/configuration/#script)
    in a separate environment for type checking. Set `script = "uv"` under
    `[tool.ty.project-manager]` in `pyproject.toml`. This integration
    requires uv 0.13.2 or newer and does not support Pixi.
