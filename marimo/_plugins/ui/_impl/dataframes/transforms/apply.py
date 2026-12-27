# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import TYPE_CHECKING, TypeVar, assert_never

from marimo._plugins.ui._impl.dataframes.transforms.handlers import (
    NarwhalsTransformHandler,
    is_pandas_decimal,
)
from marimo._plugins.ui._impl.dataframes.transforms.types import (
    DataFrameType,
    Transform,
    Transformations,
    TransformHandler,
    TransformType,
)
from marimo._plugins.ui._impl.tables.table_manager import FieldTypes
from marimo._plugins.ui._impl.tables.utils import get_table_manager
from marimo._utils.narwhals_utils import can_narwhalify, make_lazy

T = TypeVar("T")


if TYPE_CHECKING:
    import narwhals.stable.v2 as nw
    from narwhals.stable.v2.typing import IntoLazyFrame

    from marimo._utils.narwhals_utils import FrameSchema

    LazyFrame = nw.LazyFrame[IntoLazyFrame]


def _handle(
    df: T, handler: TransformHandler[T], transform: Transform
) -> tuple[T, Transform]:
    if transform.type is TransformType.FILTER_ROWS:
        return handler.handle_filter_rows(df, transform)

    if transform.type is TransformType.COLUMN_CONVERSION:
        result = handler.handle_column_conversion(df, transform)
    elif transform.type is TransformType.RENAME_COLUMN:
        result = handler.handle_rename_column(df, transform)
    elif transform.type is TransformType.SORT_COLUMN:
        result = handler.handle_sort_column(df, transform)
    elif transform.type is TransformType.GROUP_BY:
        result = handler.handle_group_by(df, transform)
    elif transform.type is TransformType.AGGREGATE:
        result = handler.handle_aggregate(df, transform)
    elif transform.type is TransformType.SELECT_COLUMNS:
        result = handler.handle_select_columns(df, transform)
    elif transform.type is TransformType.SHUFFLE_ROWS:
        result = handler.handle_shuffle_rows(df, transform)
    elif transform.type is TransformType.SAMPLE_ROWS:
        result = handler.handle_sample_rows(df, transform)
    elif transform.type is TransformType.EXPLODE_COLUMNS:
        result = handler.handle_explode_columns(df, transform)
    elif transform.type is TransformType.EXPAND_DICT:
        result = handler.handle_expand_dict(df, transform)
    elif transform.type is TransformType.UNIQUE:
        result = handler.handle_unique(df, transform)
    elif transform.type is TransformType.PIVOT:
        result = handler.handle_pivot(df, transform)
    else:
        assert_never(transform.type)
    return result, transform


def apply_transforms_to_df(
    df: DataFrameType, transform: Transform
) -> DataFrameType:
    """Apply a transform to a dataframe using NarwhalsTransformHandler."""
    handler = get_handler_for_dataframe(df)
    lazy_df, undo = make_lazy(df)
    result, _ = _handle(lazy_df, handler, transform)
    return undo(result)


def _apply_transforms(
    df: T, handler: TransformHandler[T], transforms: Transformations
) -> T:
    for transform in transforms.transforms:
        df, _ = _handle(df, handler, transform)
    return df


def get_handler_for_dataframe(
    df: DataFrameType,
) -> NarwhalsTransformHandler:
    """
    Gets the handler for the given dataframe.

    raises ValueError if the dataframe type is not supported.
    """
    if not can_narwhalify(df):
        raise ValueError(
            f"Unsupported dataframe type. Must be Pandas, Polars, Ibis, Pyarrow, or DuckDB. Got: {type(df)}"
        )

    return NarwhalsTransformHandler()


def _column_types(df: LazyFrame) -> FieldTypes:
    fields = get_table_manager(df).get_field_types()
    if df.implementation.is_pandas():
        import pandas as pd

        native = df.to_native()
        assert isinstance(native, pd.DataFrame)
        for i, (name, _) in enumerate(fields):
            if is_pandas_decimal(native.iloc[:, i]):
                fields[i] = (name, ("number", "Decimal"))
    return fields


class TransformsContainer:
    """Cache the last transform sequence, its lazy frame, and step schemas."""

    def __init__(
        self,
        df: LazyFrame,
        handler: NarwhalsTransformHandler,
    ) -> None:
        self._original_df = df
        self._snapshot_df = df
        self._handler = handler
        self._requested_transforms: list[Transform] = []
        self._resolved_transforms: list[Transform] = []
        self._column_types_per_step: list[FieldTypes] = []
        self._filter_schemas: dict[int, FrameSchema] = {}

    @property
    def original_df(self) -> LazyFrame:
        return self._original_df

    @property
    def snapshot_df(self) -> LazyFrame:
        return self._snapshot_df

    @property
    def transforms_for_code(self) -> list[Transform]:
        """Use the filter operands that the dataframe backend compared."""
        return self._resolved_transforms

    @property
    def column_types_per_step(self) -> list[FieldTypes]:
        """Index zero describes the input. Index N follows N transforms."""
        return self._column_types_per_step

    @property
    def filter_schemas(self) -> dict[int, FrameSchema]:
        """Input schemas for PyArrow and DuckDB filters by transform index."""
        return self._filter_schemas

    def apply(self, transformations: Transformations) -> LazyFrame:
        """Reuse the snapshot only if all cached steps are an exact prefix."""
        transforms = transformations.transforms
        # Compare the original UI values, before ISO strings become Python dates.
        cached = len(self._requested_transforms)
        if cached and transforms[:cached] == self._requested_transforms:
            df = self._snapshot_df
            resolved = self._resolved_transforms.copy()
            field_types = self._column_types_per_step.copy()
            filter_schemas = self._filter_schemas.copy()
        else:
            cached = 0
            df = self._original_df
            resolved = []
            field_types = [_column_types(df)]
            filter_schemas = {}

        for index, transform in enumerate(transforms[cached:], start=cached):
            if transform.type == TransformType.FILTER_ROWS and (
                self._original_df.implementation.is_pyarrow()
                or self._original_df.implementation.is_duckdb()
            ):
                filter_schemas[index] = df.collect_schema()
            df, applied = _handle(df, self._handler, transform)
            resolved.append(applied)
            field_types.append(_column_types(df))

        self._snapshot_df = df
        self._requested_transforms = transforms
        self._resolved_transforms = resolved
        self._column_types_per_step = field_types
        self._filter_schemas = filter_schemas
        return df
