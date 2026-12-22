# Dataframe

The dataframe UI element outputs a visual editor to apply "transforms" to a dataframe, such as filtering rows, applying group-bys and aggregations, and more. The transformed dataframe is shown below the transform editor. The UI output also includes the generated Python used to generate the resulting dataframe, which you can copy paste into a cell. You can programmatically access the resulting dataframe by accessing the element's `.value` attribute.

!!! note "Dataframe library required"

    To use the dataframe UI element, you must have a supported dataframe library installed (e.g., Polars, Pandas, PyArrow, Ibis, DuckDB).

Supported transforms are:

- Filter Rows
- Select Columns
- Rename Column
- Column Conversion
- Sort Column
- Group By
- Aggregate
- Sample Rows
- Shuffle Rows
- Explode Columns
- Expand Dict
- Unique
- Pivot

For Decimal columns, enter the full value in **Filter Rows**. In this example,
`amount == 1.12345678901234567` keeps row A and `amount > 1.12345678901234567`
keeps row B.

```python
from decimal import Decimal

import marimo as mo
import pandas as pd

df = pd.DataFrame({
    "row": ["A", "B"],
    "amount": [Decimal("1.12345678901234567"), Decimal("1.12345678901234568")],
})
mo.ui.dataframe(df)
```

!!! info "Request a Transform"

    Don't see a transform you need? You can [request a new dataframe transform](https://github.com/marimo-team/marimo/issues/new?title=New%20dataframe%20transform:&labels=enhancement&template=feature_request.yaml) on our GitHub repository.

/// marimo-embed
    size: large
    app_width: full


```python
    @app.cell
    def __():
        import pandas as pd
        df = pd.read_csv("https://raw.githubusercontent.com/mwaskom/seaborn-data/master/iris.csv")
        mo.ui.dataframe(df)
        return
```

///

::: marimo.ui.dataframe
