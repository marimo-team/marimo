# Using Python linters and type checkers

marimo's Python format works with Python linters and type checkers such as Ruff, Ty, and mypy. This guide explains how to run these tools on saved notebooks, add
type annotations, and configure your project for consistent formatting.

## Configure your project

Use the project manager of your choice to run marimo and your type checker in
the same Python environment. The examples below use uv and Pixi and assume an
existing [project with marimo installed](package_management/projects.md).

For example, open your notebook with:

=== "uv"

    ```bash
    uv run marimo edit notebook.py
    ```

=== "Pixi"

    ```bash
    pixi run marimo edit notebook.py
    ```

Run the checker commands from the same project. The `pyproject.toml` settings
below apply with either project manager.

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

=== "ty"

    ty uses annotations on the parameters of generated cell functions. For values
    shared between cells, [add variable annotations or enable inference](#adding-annotations)
    so their types are available in the saved file.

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

    Use the `default` preset to check argument types. Without a checker
    configuration, Pyrefly uses a `basic` preset that does not report these errors.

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

=== "mypy"

    marimo's generated cell functions can lack annotations. By default, mypy
    skips the bodies of those functions. Enable checking for them:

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

    [`--check-untyped-defs`](https://mypy.readthedocs.io/en/stable/command_line.html#cmdoption-mypy-check-untyped-defs)
    includes those cell bodies, but unannotated parameters still have type
    `Any`, which allows operations without checking the parameter's type.
    `mypy --strict` can still report missing parameter or return annotations on
    generated cell functions.

These commands also work as checks in continuous integration (CI). A type
checker can still miss errors when a cell parameter has an unknown type or
`Any`, so annotate values that other cells use.

## Adding annotations

marimo can be configured to automatically add type annotations to cell
parameters. To enable this, set `infer_types = "jedi"` under
`[tool.marimo.formatting]` in your project's `pyproject.toml`.

The default is `"off"`. When enabled, inference runs when marimo saves the
notebook or when you run `marimo check --fix`, and may increase save time.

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
outside the cell functions, where Python evaluates their annotations. See the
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

If you edit the saved file directly, regenerate the cell function parameters:

=== "uv"

    ```bash
    uv run marimo check --fix notebook.py
    ```

=== "Pixi"

    ```bash
    pixi run marimo check --fix notebook.py
    ```

## Advanced typing

These examples require Python 3.12 or newer for the
[`type` statement](https://docs.python.org/3/reference/simple_stmts.html#the-type-statement)
and [type parameter syntax](https://docs.python.org/3/reference/compound_stmts.html#type-parameter-lists).

### Type aliases

Define shared type aliases in the setup cell. For instance, you can use
`TemperatureUnit` in annotations throughout the saved file.

```python title="Excerpt from notebook.py"
with app.setup:
    from typing import Literal

    type TemperatureUnit = Literal["C", "F"]


@app.function
def format_temperature(value: float, unit: TemperatureUnit) -> str:
    return f"{value:.1f}°{unit}"
```

`TemperatureUnit` is an alias for `Literal["C", "F"]`, so a type checker still
flags `"K"` as an invalid unit.

If you define the alias in a regular cell, marimo passes it to other cells as a
function parameter. Type checkers can reject that parameter as a type or
lose the alias's type information. marimo saves `format_temperature` as a
nested function without `@app.function`, so you cannot import it from the
notebook.

### Generic functions and classes

Define each [reusable function or class](reusing_functions.md#overview) in
its own cell. Put imports and shared type aliases in the setup cell.

```python title="Excerpt from notebook.py"
@app.function
def identity[T](value: T) -> T:
    return value


@app.class_definition
class Box[T]:
    def __init__(self, value: T) -> None:
        self.value = value
```

`identity` and `Box` each declare their own type parameter with `[T]`. You do
not need to define `T` in setup or pass it between cells.

Type checkers infer `T` from the argument in each call. `identity(21.5)`
returns a `float`, and `Box("C").value` is a `str`.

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

## Sandboxed notebooks

A [sandboxed notebook](package_management/sandboxes.md) runs in an isolated
Python environment with its own packages. Your checker needs access to those
packages too. Installing a package only in marimo's sandbox does not install it
in your project environment.

!!! tip
    To check a notebook that declares its dependencies in the file, enable ty's
    [uv integration for scripts](https://docs.astral.sh/ty/reference/configuration/#script).
    Set `script = "uv"` under `[tool.ty.project-manager]`; this requires uv
    0.13.2 or newer. This integration does not support Pixi.
