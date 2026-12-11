import marimo

__generated_with = "0.0.0"
app = marimo.App()


@app.cell
def _():
    import marimo as mo

    return (mo,)


@app.cell
def _(mo):
    # A horizontal nav menu with a nested group. The group's dropdown is
    # portaled out of the cell's overflow container; this exercises the
    # clipping/positioning fix in NavigationMenuPlugin.
    mo.nav_menu(
        {
            "#section1": "Section 1",
            "#section2": "Section 2",
            "Links": {
                "https://marimo.io": "marimo.io",
                "https://github.com/marimo-team/marimo": {
                    "label": "GitHub",
                    "description": "GitHub repository",
                },
            },
        },
        orientation="horizontal",
    )
    return


@app.cell
def _(mo):
    mo.sidebar(
        [
            mo.nav_menu(
                {
                    "#section1": "First page",
                    "Pages": {"#section2": "Second page"},
                    "https://marimo.io": "External page",
                },
                orientation="vertical",
            ),
            mo.ui.text(label="Filter"),
        ]
    )
    return


@app.cell
def _(mo):
    mo.routes(
        {
            "#section1": lambda: mo.md("First page content"),
            "#section2": lambda: mo.md("Second page content"),
            mo.routes.CATCH_ALL: lambda: mo.md("Choose a page"),
        }
    )
    return


if __name__ == "__main__":
    app.run()
