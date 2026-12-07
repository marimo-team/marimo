# Linting and type checking

marimo's Python format works with Ruff and other Python linters and type
checkers, though some rules flag cell functions or displayed expressions.
This guide explains how to run these tools on saved notebooks, add type
annotations, and configure your project for consistent formatting.

## Configure your project

Using a `pyproject.toml` can ensure marimo uses the same Python environment for
your notebook as your type checker and project. This will ensure your checker
can resolve installed packages, and read configuration options specific to your
project. The commands below outline some configuration options you may consider
when using marimo in your project, and assume an existing [uv project with
marimo installed](package_management/projects.md).

=== "Ruff"

    ```bash
    uv add --dev ruff
    ```

    marimo's default line length is 79, while Ruff's is 88. Set both to your
    project's preferred length to avoid changes caused by mismatched settings:

    ```toml title="pyproject.toml"
    [tool.marimo.formatting]
    line_length = 88

    [tool.ruff]
    line-length = 88
    ```

    If you enable Ruff's [`B018` rule](https://docs.astral.sh/ruff/rules/useless-expression/),
    it can flag a cell's final expression, such as `values`, even though marimo
    displays that expression as the cell output. You can exclude your notebook
    from that rule with a [per-file ignore](https://docs.astral.sh/ruff/configuration/):

    ```toml title="pyproject.toml"
    [tool.ruff.lint.per-file-ignores]
    "notebook.py" = ["B018"]
    ```

    `B018` is not enabled by default. This exception applies to every expression
    in the matching file, so keep the pattern limited to your notebooks.

    Run Ruff's lint and formatting checks separately:

    ```bash
    uv run ruff check notebook.py
    uv run ruff format --check notebook.py
    ```

    To apply formatting, run `uv run ruff format notebook.py`. Use the same
    Ruff version in marimo, your text editor, and CI, then check the diff after
    saving and formatting. Matching line lengths alone does not guarantee that
    every notebook formats identically in both tools.

=== "ty"

    ty uses the annotations in generated cell signatures. For values shared
    between cells, [add variable annotations or enable inference](#adding-annotations)
    so their types are available in the saved file.

    ```bash
    uv add --dev ty
    uv run ty check notebook.py
    ```

=== "pyrefly"

    Pyrefly also uses generated parameter annotations to check values shared
    between cells. Follow the [annotation guidance below](#adding-annotations)
    to supply these types.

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

marimo saves each regular cell as a function. Use a
[setup cell](reusing_functions.md#1-create-a-setup-cell) for shared imports.
A cell that defines a single function or class can be
[saved at module scope](reusing_functions.md#overview) when it depends only
on setup-cell definitions or other definitions at module scope. This lets
type checkers resolve imported types and check your helpers' signatures directly.

For instance, this saved-file excerpt uses a setup cell for the import,
a reusable function, and an annotation for a variable used in another cell:

```python title="Excerpt from notebook.py"
with app.setup:
    from statistics import mean


@app.function
def average(values: list[float]) -> float:
    return mean(values)


@app.cell
def _():
    values: list[float] = [1.0, 2.0, 3.0]
    return (values,)


@app.cell
def _(values: list[float]):
    average(values)
```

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

If you already have a `[tool.marimo.formatting]` section, add the setting there.
The default is `"off"`. Inference runs when marimo saves a notebook, so it
can increase save time. Explicit variable annotations propagate in either mode.

Review inferred annotations in the saved file and run your checker. Inference
can omit types or infer a type that is too narrow for your code.

Add an explicit annotation to the variable where you define it. This
annotation takes precedence over inference and propagates with inference
off. For instance:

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

marimo's linter checks notebook structure, including duplicate definitions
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

ty has a preview [uv integration for scripts](https://docs.astral.sh/ty/reference/configuration/#project-manager)
that resolves dependencies from PEP 723 metadata. For language servers in
the browser, follow the separate
[sandbox setup instructions](editor_features/language_server.md#sandbox-mode-sandbox).
