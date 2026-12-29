# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import abc
import datetime
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import Annotated, Any, Generic, Literal, TypeVar

import narwhals.stable.v2 as nw
from narwhals.stable.v2.typing import IntoDataFrame, IntoLazyFrame

from marimo._plugins.ui._contracts.model import Description
from marimo._plugins.ui._impl.tables.table_manager import regex_literal

# Could be a DataFrame from pandas, polars, pyarrow, DataFrameProtocol, etc.
DataFrameType = IntoDataFrame | IntoLazyFrame

ColumnId = str
ColumnIds = list[ColumnId]
NumpyDataType = str
Operator = Literal[
    "==",
    "!=",
    "<",
    ">",
    "<=",
    ">=",
    "is_true",
    "is_false",
    "is_null",
    "is_not_null",
    "equals",
    "does_not_equal",
    "contains",
    "regex",
    "starts_with",
    "ends_with",
    "in",
    "not_in",
    "between",
    "is_empty",
]
Aggregation = Literal[
    "count",
    "sum",
    "mean",
    "median",
    "min",
    "max",
]
UniqueKeep = Literal["first", "last", "none", "any"]


class TransformType(Enum):
    AGGREGATE = "aggregate"
    COLUMN_CONVERSION = "column_conversion"
    FILTER_ROWS = "filter_rows"
    GROUP_BY = "group_by"
    RENAME_COLUMN = "rename_column"
    SELECT_COLUMNS = "select_columns"
    SORT_COLUMN = "sort_column"
    SHUFFLE_ROWS = "shuffle_rows"
    SAMPLE_ROWS = "sample_rows"
    EXPLODE_COLUMNS = "explode_columns"
    EXPAND_DICT = "expand_dict"
    UNIQUE = "unique"
    PIVOT = "pivot"


RangeBound = int | float | Decimal | str | datetime.date | datetime.time


def ibis_decimal_literal(value: Decimal) -> tuple[str, str]:
    # Ibis defaults to scale 3. The column scale can also round a filter bound.
    scale = max(0, -int(value.as_tuple().exponent))
    precision = max(0, value.adjusted() + 1) + scale
    # Use fixed-point text for Decimal256 and smaller. Do not expand an
    # arbitrary exponent from user input into a string of zeros.
    text = format(value, "f") if precision <= 76 else str(value)
    return text, f"decimal({precision}, {scale})"


@dataclass(frozen=True)
class RangeValue:
    min: RangeBound
    max: RangeBound


_INVERSE_COMPARISON: dict[Operator, Operator] = {
    "==": "!=",
    "!=": "==",
    "equals": "does_not_equal",
    "does_not_equal": "equals",
    "in": "not_in",
    "not_in": "in",
    ">": "<=",
    "<": ">=",
    ">=": "<",
    "<=": ">",
}


@dataclass(frozen=True)
class FilterCondition:
    """A comparison against one column."""

    column_id: Annotated[ColumnId, Description("Name of the column to test.")]
    operator: Annotated[
        Operator,
        Description(
            "Comparison to apply. Choose an operator supported by the column type."
        ),
    ]
    type: Annotated[
        Literal["condition"],
        Description("Marks a single comparison."),
    ] = "condition"
    value: Annotated[
        Any | None,
        Description(
            "Use a list for 'in' or 'not_in', an object with min and max for 'between', "
            "or a scalar for other comparisons. Omit for tests such as 'is_null'."
        ),
    ] = None
    negate: Annotated[
        bool, Description("Invert the comparison. Defaults to false.")
    ] = False

    @property
    def comparison_operator(self) -> Operator:
        # For NaN, ~(x > v) and x <= v can select different rows.
        if self.negate:
            return _INVERSE_COMPARISON.get(self.operator, self.operator)
        return self.operator

    def __hash__(self) -> int:
        return hash(
            (self.type, self.column_id, self.operator, self.value, self.negate)
        )

    def __post_init__(self) -> None:
        if self.operator == "between" and isinstance(self.value, dict):
            if "min" not in self.value or "max" not in self.value:
                raise ValueError(
                    "value must be a dict with 'min' and 'max' keys for 'between' operator"
                )

            object.__setattr__(
                self,
                "value",
                RangeValue(
                    min=self.value["min"],
                    max=self.value["max"],
                ),
            )
        if self.operator == "in" or self.operator == "not_in":
            if isinstance(self.value, list):
                # Hack to convert to tuple for frozen dataclass
                # Only tuples can be hashed
                object.__setattr__(self, "value", tuple(self.value))
            elif isinstance(self.value, tuple):
                pass
            else:
                raise ValueError(
                    "value must be a list or tuple for 'in' or 'not_in' operator"
                )


@dataclass(frozen=True)
class FilterGroup:
    """A logical combination of conditions and nested groups."""

    children: Annotated[
        tuple[FilterCondition | FilterGroup, ...],
        Description(
            "Conditions or nested groups to combine. An empty group adds no filter."
        ),
    ]
    type: Annotated[
        Literal["group"],
        Description("Marks a group of filters."),
    ] = "group"
    operator: Annotated[
        Literal["and", "or"],
        Description(
            "By default all children must match. Use 'or' to accept any match."
        ),
    ] = "and"
    negate: Annotated[
        bool, Description("Invert the combined result. Defaults to false.")
    ] = False

    def __post_init__(self) -> None:
        if isinstance(self.children, list):
            object.__setattr__(self, "children", tuple(self.children))


DTYPE_OPERATORS: dict[str, frozenset[Operator]] = {
    "number": frozenset(
        {
            "==",
            "!=",
            "<",
            ">",
            "<=",
            ">=",
            "is_null",
            "is_not_null",
            "in",
            "not_in",
            "between",
        }
    ),
    "boolean": frozenset({"is_true", "is_false", "is_null", "is_not_null"}),
    "str": frozenset(
        {
            "equals",
            "does_not_equal",
            "contains",
            "regex",
            "starts_with",
            "ends_with",
            "is_null",
            "is_not_null",
            "in",
            "not_in",
            "is_empty",
        }
    ),
    "temporal": frozenset(
        {"==", "!=", "<", ">", "<=", ">=", "is_null", "is_not_null", "between"}
    ),
}


def split_membership_values(values: object) -> tuple[list[object], bool]:
    if not isinstance(values, (list, tuple)):
        raise TypeError("Membership filters require a list or tuple")
    # A NULL in a SQL IN list makes non-matches unknown.
    non_null = [v for v in values if v is not None]
    return non_null, len(non_null) != len(values)


def temporal_filter_type(
    dtype: nw.dtypes.DType | None,
) -> type[datetime.date | datetime.time] | None:
    if dtype == nw.Datetime:
        return datetime.datetime
    if dtype == nw.Date:
        return datetime.date
    if dtype == nw.Time:
        return datetime.time
    return None


def conditions_to_filter_group(
    conditions: list[FilterCondition],
) -> FilterGroup:
    return FilterGroup(
        type="group",
        operator="and",
        children=tuple(conditions),
        negate=False,
    )


def validate_operator_for_dtype(operator: Operator, dtype: str) -> bool:
    allowed = DTYPE_OPERATORS.get(dtype, frozenset())
    if not allowed:
        # unknown data type, allow all operators
        return True
    return operator in allowed


@dataclass
class ColumnConversionTransform:
    type: Literal[TransformType.COLUMN_CONVERSION]
    column_id: ColumnId
    data_type: NumpyDataType
    errors: Literal["ignore", "raise"]

    @property
    def narwhals_dtype(self) -> nw.dtypes.DType:
        data_type_str = self.data_type.replace("_", "").lower()

        dtype_map: dict[str, type[nw.dtypes.DType]] = {
            "int8": nw.Int8,
            "int16": nw.Int16,
            "int32": nw.Int32,
            "int64": nw.Int64,
            "uint8": nw.UInt8,
            "uint16": nw.UInt16,
            "uint32": nw.UInt32,
            "uint64": nw.UInt64,
            "float32": nw.Float32,
            "float64": nw.Float64,
            "bool": nw.Boolean,
            "str": nw.String,
            "string": nw.String,
            "datetime64": nw.Datetime,
            "date": nw.Date,
        }

        narwhals_dtype = dtype_map.get(data_type_str)
        if narwhals_dtype is None:
            raise ValueError(f"Unsupported dtype: {self.data_type}")
        return narwhals_dtype()

    @property
    def polars_selector(self) -> str:
        name = self.column_id
        if (
            name == "*"
            or (name.startswith("^") and name.endswith("$"))
            or (self.errors == "ignore" and self.narwhals_dtype == nw.Boolean)
        ):
            return f"^{regex_literal(name)}$"
        return name


@dataclass
class RenameColumnTransform:
    type: Literal[TransformType.RENAME_COLUMN]
    column_id: ColumnId
    new_column_id: ColumnId


@dataclass
class SortColumnTransform:
    type: Literal[TransformType.SORT_COLUMN]
    column_id: ColumnId
    ascending: bool
    na_position: Literal["first", "last"]


@dataclass
class FilterRowsTransform:
    type: Literal[TransformType.FILTER_ROWS]
    operation: Literal["keep_rows", "remove_rows"]
    where: FilterGroup


@dataclass
class GroupByTransform:
    type: Literal[TransformType.GROUP_BY]
    column_ids: ColumnIds
    drop_na: bool
    aggregation: Aggregation
    aggregation_column_ids: ColumnIds


@dataclass
class AggregateTransform:
    type: Literal[TransformType.AGGREGATE]
    column_ids: ColumnIds
    aggregations: list[Aggregation]


@dataclass
class SelectColumnsTransform:
    type: Literal[TransformType.SELECT_COLUMNS]
    column_ids: ColumnIds


@dataclass
class ShuffleRowsTransform:
    type: Literal[TransformType.SHUFFLE_ROWS]
    seed: int


@dataclass
class SampleRowsTransform:
    type: Literal[TransformType.SAMPLE_ROWS]
    n: int
    replace: bool
    seed: int


@dataclass
class ExplodeColumnsTransform:
    type: Literal[TransformType.EXPLODE_COLUMNS]
    column_ids: ColumnIds


@dataclass
class ExpandDictTransform:
    type: Literal[TransformType.EXPAND_DICT]
    column_id: ColumnId


@dataclass
class UniqueTransform:
    type: Literal[TransformType.UNIQUE]
    column_ids: ColumnIds
    keep: UniqueKeep


@dataclass
class PivotTransform:
    type: Literal[TransformType.PIVOT]
    column_ids: ColumnIds
    index_column_ids: ColumnIds
    value_column_ids: ColumnIds
    aggregation: Aggregation


Transform = (
    AggregateTransform
    | ColumnConversionTransform
    | FilterRowsTransform
    | PivotTransform
    | GroupByTransform
    | RenameColumnTransform
    | SelectColumnsTransform
    | SortColumnTransform
    | ShuffleRowsTransform
    | SampleRowsTransform
    | ExplodeColumnsTransform
    | ExpandDictTransform
    | UniqueTransform
)


@dataclass
class Transformations:
    transforms: list[Transform]


def normalize_transforms_payload(value: dict[str, Any]) -> dict[str, Any]:
    """Coerce the legacy flat-list `where` shape into a FilterGroup dict.

    The DataFramePlugin frontend can still emit a `filter_rows` transform whose
    `where` is a bare list of conditions (e.g. on `.form()` submit) instead of
    a FilterGroup. Normalize it before parsing so `FilterRowsTransform.where`
    stays a FilterGroup for all downstream consumers.
    """
    transforms = value.get("transforms")
    if not isinstance(transforms, list):
        return value
    for transform in transforms:
        if (
            isinstance(transform, dict)
            and transform.get("type") == "filter_rows"
            and isinstance(transform.get("where"), list)
        ):
            transform["where"] = {
                "type": "group",
                "operator": "and",
                "children": transform["where"],
                "negate": False,
            }
    return value


T = TypeVar("T")


class TransformHandler(abc.ABC, Generic[T]):
    @staticmethod
    @abc.abstractmethod
    def handle_column_conversion(
        df: T, transform: ColumnConversionTransform
    ) -> T:
        raise NotImplementedError

    @staticmethod
    @abc.abstractmethod
    def handle_rename_column(df: T, transform: RenameColumnTransform) -> T:
        raise NotImplementedError

    @staticmethod
    @abc.abstractmethod
    def handle_sort_column(df: T, transform: SortColumnTransform) -> T:
        raise NotImplementedError

    @staticmethod
    @abc.abstractmethod
    def handle_filter_rows(
        df: T, transform: FilterRowsTransform
    ) -> tuple[T, FilterRowsTransform]:
        """Return the filtered frame and the filter with resolved operands."""
        raise NotImplementedError

    @staticmethod
    @abc.abstractmethod
    def handle_group_by(df: T, transform: GroupByTransform) -> T:
        raise NotImplementedError

    @staticmethod
    @abc.abstractmethod
    def handle_aggregate(df: T, transform: AggregateTransform) -> T:
        raise NotImplementedError

    @staticmethod
    @abc.abstractmethod
    def handle_select_columns(df: T, transform: SelectColumnsTransform) -> T:
        raise NotImplementedError

    @staticmethod
    @abc.abstractmethod
    def handle_shuffle_rows(df: T, transform: ShuffleRowsTransform) -> T:
        raise NotImplementedError

    @staticmethod
    @abc.abstractmethod
    def handle_sample_rows(df: T, transform: SampleRowsTransform) -> T:
        raise NotImplementedError

    @staticmethod
    @abc.abstractmethod
    def handle_explode_columns(df: T, transform: ExplodeColumnsTransform) -> T:
        raise NotImplementedError

    @staticmethod
    @abc.abstractmethod
    def handle_expand_dict(df: T, transform: ExpandDictTransform) -> T:
        raise NotImplementedError

    @staticmethod
    @abc.abstractmethod
    def handle_unique(df: T, transform: UniqueTransform) -> T:
        raise NotImplementedError

    @staticmethod
    @abc.abstractmethod
    def handle_pivot(df: T, transform: PivotTransform) -> T:
        raise NotImplementedError

    @staticmethod
    def as_python_code(
        df: T, df_name: str, columns: list[str], transforms: list[Transform]
    ) -> str | None:
        del df_name, transforms, columns, df
        return None

    @staticmethod
    def as_sql_code(transformed_df: T) -> str | None:
        del transformed_df
        return None
