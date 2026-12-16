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

CSV and TSV downloads and clipboard copies use the table's locale to choose
their defaults. In locales that use a decimal comma, such as `pt-BR`, CSV uses
semicolons between fields and both formats write floats as `3,14`. Other
locales use commas between CSV fields and write floats as `3.14`. TSV always
uses tabs between fields.

Expand a format to change the **Decimal separator** or the CSV **Delimiter**.
Your choices apply until you close the dialog. If you choose commas for both,
CSV quotes values such as `"3,14"`. The decimal separator does not change
integers or strings. For `Decimal` columns, support depends on the dataframe
library.

::: marimo.ui.table
