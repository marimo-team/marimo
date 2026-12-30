# Copyright 2026 Marimo. All rights reserved.
# uv run --extra sql marimo edit marimo/_smoke_tests/sql/parse_errors.py

import marimo

__generated_with = "0.26.1"
app = marimo.App(width="medium")


@app.cell
def _():
    import duckdb
    import marimo as mo

    quantity = 3
    return duckdb, mo, quantity


@app.cell(hide_code=True)
def _(duckdb, mo):
    mo.md(f"""
    # SQL editor smoke test · DuckDB {duckdb.__version__}

    Run all cells once. Make each edit without running the cell, pause for
    linting, then undo it. The underline should disappear after each undo.

    **Error position.** Insert `oops` after `INTEGER` inside the cast.
    Only `oops` should be underlined, even after the emoji and Python field.
    """)


@app.cell
def _(mo, quantity):
    _df = mo.sql(
        f"""
        SELECT '🦆' AS icon, {quantity} AS units, TRY_CAST('42' AS INTEGER) AS answer,
               {{'label': 'duck'}} AS info
        """
    )


@app.cell(hide_code=True)
def _(mo):
    mo.md("""
    **Multiple statements.** Delete the value after `SET units =`.
    The underline should land on the semicolon. After undoing, run the cell
    again and check that it still returns 3.
    """)


@app.cell
def _(mo, quantity):
    _df = mo.sql(
        f"""
        CREATE OR REPLACE TEMP TABLE validation_items AS SELECT 1 AS units;
        UPDATE validation_items SET units = {quantity};
        SELECT * FROM validation_items;
        """
    )


@app.cell(hide_code=True)
def _(mo):
    mo.md("""
    **DuckDB version.** Replace `[42]` with `{{}}` in the SQL editor.
    DuckDB 2 accepts the empty struct. DuckDB 1 should flag the closing brace.

    **Editor tools.** Shorten the last `duck_values` to `duck_v` and accept
    the completion. Cmd-click or Ctrl-click the name to jump to its definition.
    """)


@app.cell
def _(mo):
    _df = mo.sql(
        f"""
        WITH duck_values AS (SELECT [42] AS items)
        SELECT TRY_CAST(items AS INTEGER[]) IS NOT NULL AS parsed
        FROM duck_values
        """
    )


if __name__ == "__main__":
    app.run()
