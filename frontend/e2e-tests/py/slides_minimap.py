import marimo

app = marimo.App()


@app.cell
def _():
    import marimo as mo

    mo.Html(
        '<input id="slide-checkbox" type="checkbox">'
        '<label for="slide-checkbox">Toggle slide checkbox</label>'
    )


if __name__ == "__main__":
    app.run()
