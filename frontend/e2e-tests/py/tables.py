# Copyright 2026 Marimo. All rights reserved.

import marimo

__generated_with = "0.25.2"
app = marimo.App()


@app.cell
def _():
    import marimo as mo

    return (mo,)


@app.cell
def _(mo):
    fruit = mo.ui.table(["apple", "pear", "pineapple"])
    mo.vstack([fruit, fruit])
    return (fruit,)


@app.cell
def _(mo, fruit):
    mo.md(f"Selected fruit is {', '.join(fruit.value) or 'none'}")
    return


if __name__ == "__main__":
    app.run()
