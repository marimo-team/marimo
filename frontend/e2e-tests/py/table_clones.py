# Copyright 2026 Marimo. All rights reserved.

import marimo

__generated_with = "0.26.1"
app = marimo.App()


@app.cell
def _():
    import marimo as mo

    fruit = mo.ui.table(["apple", "pear", "peach"])
    form = fruit.form(show_clear_button=True)
    batch = mo.md("{choice}").batch(choice=fruit)
    mo.vstack([form, batch])
    return batch, form, mo


@app.cell
def _(form, mo):
    mo.md(f"Submitted fruit: {', '.join(form.value or []) or 'none'}")
    return


@app.cell
def _(batch, mo):
    mo.md(f"Batch fruit: {', '.join(batch.value['choice']) or 'none'}")
    return


if __name__ == "__main__":
    app.run()
