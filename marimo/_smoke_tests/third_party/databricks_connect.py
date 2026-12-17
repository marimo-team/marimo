import marimo

__generated_with = "0.25.2"
app = marimo.App(width="medium")


@app.cell
def _():
    import marimo as mo


@app.cell
def _():
    from databricks.connect import DatabricksSession

    spark = DatabricksSession.builder.serverless().getOrCreate()
    return (spark,)


@app.cell
def _(spark):
    df_taxi = spark.read.table("samples.nyctaxi.trips")
    type(df_taxi)
    return (df_taxi,)


@app.cell
def _(df_taxi):
    import narwhals.stable.v2 as nw

    print(nw.dependencies.is_pyspark_connect_dataframe(df_taxi))


@app.cell
def _(df_taxi):
    df_taxi


if __name__ == "__main__":
    app.run()
