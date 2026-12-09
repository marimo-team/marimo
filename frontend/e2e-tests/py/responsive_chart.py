import marimo

app = marimo.App()


@app.cell
def _():
    import json

    class Chart:
        def _mime_(self):
            spec = {
                "width": "container",
                "height": 100,
                "mark": "point",
                "data": {"values": [{}]},
            }
            return "application/vnd.vegalite.v6+json", json.dumps(spec)

    Chart()
    return


if __name__ == "__main__":
    app.run()
