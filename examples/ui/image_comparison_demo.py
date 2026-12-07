#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "marimo",
# ]
# ///
# Copyright 2026 Marimo. All rights reserved.

import marimo

__generated_with = "0.25.2"
app = marimo.App()


@app.cell(hide_code=True)
def _(mo):
    mo.md("""
    # Image Comparison Demo

    This demo showcases the `mo.image_compare` feature, which allows for side-by-side comparison of images.

    ## Basic Usage - Horizontal Comparison

    The default orientation is horizontal, where you can slide left and right to compare images:
    """)


@app.cell
def _():
    from urllib.parse import quote

    def _scene(sky, ground, sun):
        return "data:image/svg+xml," + quote(
            f'<svg xmlns="http://www.w3.org/2000/svg" width="400" height="300">'
            f'<rect width="400" height="300" fill="{sky}"/>'
            f'<path d="M0 230L130 125L255 230L340 155L400 215V300H0Z" fill="{ground}"/>'
            f'<circle cx="300" cy="80" r="35" fill="{sun}"/>'
            "</svg>"
        )

    before_image_path = _scene("#72b8e6", "#2e7661", "#ffb703")
    after_image_path = _scene("#a9a9a9", "#646464", "#bdbdbd")
    return after_image_path, before_image_path


@app.cell
def _(after_image_path: str, before_image_path: str, mo):
    # Basic horizontal comparison with default settings
    mo.image_compare(before_image=before_image_path, after_image=after_image_path)


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    ## Custom Initial Position

    You can set the initial position of the slider:
    """)


@app.cell
def _(after_image_path: str, before_image_path: str, mo):
    mo.image_compare(
        before_image=before_image_path,
        after_image=after_image_path,
        direction="horizontal",
        value=20,  # Start at 20% position
    )


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    ## Vertical Comparison

    You can also use a vertical comparison slider:
    """)


@app.cell
def _(after_image_path: str, before_image_path: str, mo):
    mo.image_compare(
        before_image=before_image_path,
        after_image=after_image_path,
        direction="vertical",
        value=75,  # Start at 75% position
        height=400,
    )


@app.cell
def _():
    import marimo as mo

    return (mo,)


if __name__ == "__main__":
    app.run()
