# Table

/// marimo-embed
    size: large

```python
    @app.cell
    def __():
        table = mo.ui.table(data=office_characters, pagination=True)
        return

    @app.cell
    def __():
        mo.vstack([table, table.value])
        return

    @app.cell
    def __():
        office_characters = [
            {"first_name": "Michael", "last_name": "Scott"},
            {"first_name": "Jim", "last_name": "Halpert"},
            {"first_name": "Pam", "last_name": "Beesly"},
            {"first_name": "Dwight", "last_name": "Schrute"},
            {"first_name": "Angela", "last_name": "Martin"},
            {"first_name": "Kevin", "last_name": "Malone"},
            {"first_name": "Oscar", "last_name": "Martinez"},
            {"first_name": "Stanley", "last_name": "Hudson"},
            {"first_name": "Phyllis", "last_name": "Vance"},
            {"first_name": "Meredith", "last_name": "Palmer"},
            {"first_name": "Creed", "last_name": "Bratton"},
            {"first_name": "Ryan", "last_name": "Howard"},
            {"first_name": "Kelly", "last_name": "Kapoor"},
            {"first_name": "Toby", "last_name": "Flenderson"},
            {"first_name": "Darryl", "last_name": "Philbin"},
            {"first_name": "Erin", "last_name": "Hannon"},
            {"first_name": "Andy", "last_name": "Bernard"},
            {"first_name": "Jan", "last_name": "Levinson"},
            {"first_name": "David", "last_name": "Wallace"},
            {"first_name": "Holly", "last_name": "Flax"},
        ]
        return
```

///

## Exporting data

Use **Export** to download table data or copy it to the clipboard.

For CSV and TSV, expand the format options to choose **Point** (default) or
**Comma** as the **Decimal separator**. This setting applies to downloads and
clipboard copies. It changes floats, such as `3.14` to `3,14`, without changing
integers or strings. For `Decimal` columns, support depends on the dataframe
library.

For Excel in a comma-decimal locale, choose the **Semicolon** delimiter for CSV
or use TSV. With a comma CSV delimiter, the export quotes values such as
`"3,14"`.

## GeoPolars geometry

With GeoPolars installed, pass a Polars frame directly to `mo.ui.table` or
`mo.ui.dataframe`. The widgets recognize geometry from the column type.
Selected rows keep their native Polars values.

```python
import geopolars as geo
import marimo as mo
import polars as pl

sites = pl.DataFrame({"location": ["POINT (-122.47 37.77)"]}).with_columns(
    geo.from_wkt("location", geo.PointXY, crs="EPSG:4326")
)
mo.ui.table(sites)
```

The preview shortens long geometries. CSV, TSV and JSON exports include
full well-known text (WKT) for supported shapes. They encode well-known
binary (WKB) columns as hexadecimal text. For bounding boxes, use ordinary
Parquet. Other tools can read the values in this file without recognizing
them as geometry.

For GeoJSON or GeoParquet, install GeoPandas and PyArrow and pass
`geopandas.GeoDataFrame.from_arrow(sites)` to the widget. A plain
`sites.to_arrow()` keeps the native geometry layout, which these exports
do not support.

::: marimo.ui.table
