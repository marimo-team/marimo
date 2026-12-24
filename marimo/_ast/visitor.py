# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import ast
import sys
from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass, field
from enum import Enum
from functools import lru_cache
from typing import TYPE_CHECKING, Literal, Union, get_args
from uuid import uuid4

from marimo import _loggers
from marimo._ast.errors import ImportStarError, LazyImportError
from marimo._ast.sql_visitor import (
    POLARS_ENGINE,
    SQLDefs,
    SQLKind,
    SQLRef,
    find_polars_sql_table_names,
    find_sql_defs,
    find_sql_refs,
    normalize_sql_f_string,
    sql_identifier_key,
)
from marimo._ast.variables import is_local
from marimo._dependencies.dependencies import DependencyManager
from marimo._sql.error_utils import log_sql_error
from marimo._utils.strings import standardize_annotation_quotes

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

LOGGER = _loggers.marimo_logger()


Name = str


Language = Literal["python", "sql"]


class LexicalScope(str, Enum):
    MODULE = "module"
    FUNCTION = "function"
    CLASS = "class"
    COMPREHENSION = "comprehension"
    ANNOTATION = "annotation"


def is_lazy_import(node: ast.AST) -> bool:
    """Return whether the node is a lazy import statement."""
    return isinstance(node, (ast.Import, ast.ImportFrom)) and bool(
        getattr(node, "is_lazy", 0)
    )


@dataclass
class ImportData:
    # full module name
    # e.g., a.b.c.
    module: str
    # variable name
    definition: str
    # fully qualified import symbol:
    # import a.b => symbol == None
    # from a.b import c => symbol == a.b.c
    imported_symbol: str | None = None
    import_level: int | None = None
    is_lazy: bool = False

    def __post_init__(self) -> None:
        self.namespace = self.module.split(".")[0]


@dataclass
class AnnotationData:
    # How the annotation is set
    repr: str
    # Which references are related to the annotation.
    refs: set[Name] = field(default_factory=set)


@dataclass
class VariableData:
    # "table", "view", "schema", and "catalog" are SQL variables, not Python.
    kind: (
        Literal[
            "function", "method", "class", "import", "variable", "temporary"
        ]
        | SQLKind
    ) = "variable"

    # If kind == function or class, it may be dependent on externally defined
    # variables.
    #
    # NB: This is populated by `ScopedVisitor.ref_stack`. Ref stack holds the
    # references required for the current context, it's more general than a
    # "block", since it covers all variable level interactions.
    # e.g.
    # >> x = foo + bar
    # x has the required refs foo and bar, and ref_stack holds that context
    # while traversing the tree.
    required_refs: set[Name] = field(default_factory=set)

    # A reference needed for function/ class definition
    unbounded_refs: set[Name] = field(default_factory=set)

    # References used for annotation (typing)
    annotation_data: AnnotationData | None = None

    # For kind == import
    import_data: ImportData | None = None

    # Only applicable for SQL kinds (table, view, schema, catalog)
    sql_ref: SQLRef | None = None
    # DETACH needs the original identifier, not its quoted binding key.
    catalog_name: str | None = None

    def binding_name(self, name: Name) -> Name:
        return self.sql_ref.qualified_name if self.sql_ref else name

    @property
    def language(self) -> Language:
        return (
            "sql"
            if (
                self.kind == "table"
                or self.kind == "schema"
                or self.kind == "view"
                or self.kind == "catalog"
            )
            else "python"
        )


def _defers_ref_resolution(datum: VariableData) -> bool:
    """Whether a definition resolves its references lazily, at call time.

    Functions, lambdas, and classes (via their methods) read the names they
    reference from the enclosing scope when they are *called*, not when they
    are defined — i.e. they bind those names late. This is true regardless of
    whether the definition actually captures anything: a function that
    references nothing simply has empty `required_refs`. Contrast with eager
    definitions like `y = _x + 1`, which read `_x` at definition time.
    """
    return datum.kind in ("function", "method", "class") or (
        "_lambda" in datum.required_refs
    )


def get_closure_refs(
    variable_data: dict[Name, list[VariableData]],
) -> set[Name]:
    """Return the names that functions, lambdas, and classes close over.

    Because closures resolve their references at call time, the names they
    depend on must stay in scope even when they would otherwise be considered
    temporary. References are followed transitively through closures: if a
    closure references a private helper that is itself a closure, that helper's
    references are included too.
    """
    refs: set[Name] = set()
    # Seed the search with every reference made by a late-binding definition;
    # these are the names that must survive so the definitions stay callable.
    frontier: set[Name] = {
        ref
        for data in variable_data.values()
        for datum in data
        if _defers_ref_resolution(datum)
        for ref in datum.required_refs
    }
    while frontier:
        ref = frontier.pop()
        if ref in refs:
            continue
        refs.add(ref)
        # Only late-binding definitions defer resolution to call time, so only
        # their references need to be retained transitively.
        for datum in variable_data.get(ref, []):
            if _defers_ref_resolution(datum):
                frontier |= datum.required_refs - refs
    return refs


@dataclass
class Block:
    """A scope in which names are declared."""

    # Defined names
    defs: set[Name] = field(default_factory=set)
    # Names defined with the global keyword
    global_names: set[Name] = field(default_factory=set)
    # Map from defined names to metadata about their variables
    variable_data: dict[Name, list[VariableData]] = field(
        default_factory=lambda: defaultdict(list)
    )
    scope_kind: LexicalScope = LexicalScope.MODULE
    # Names made local by `except ... as` or `del`, which are not definitions
    local_names: set[Name] = field(default_factory=set)
    # Mangled loads in nested scopes that a later definition in this block
    # captures, with the scopes between each load and this block.
    forward_locals: dict[Name, list[tuple[ast.Name, list[Block]]]] = field(
        default_factory=lambda: defaultdict(list), compare=False, repr=False
    )

    def is_defined(self, name: str) -> bool:
        return name in self.defs


@dataclass
class ObscuredScope:
    """The scope in which a name is hidden."""

    # Variable id if this block hides a name
    obscured: str | None = None


@dataclass
class RefData:
    """Metadata about variables referenced but not defined by a cell."""

    # Whether the ref was deleted
    deleted: bool
    # Block in which this ref was referenced
    block: Block
    # Ancestors of the block in which this ref was used
    parent_blocks: list[Block]
    # Only applicable for SQL cells
    sql_ref: SQLRef | None = None


NamedNode = Union[
    ast.Name,
    ast.ClassDef,
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.arg,
    ast.Global,
    "ast.MatchAs",  # type: ignore
    "ast.MatchMapping",  # type: ignore
    "ast.MatchStar",  # type: ignore
    "ast.TypeVar",  # type: ignore
    "ast.ParamSpec",  # type: ignore
    "ast.TypeVarTuple",  # type: ignore
]


# Cache SQL refs to avoid parsing the same SQL statement multiple times
# since this can be called for each SQL cell on save.
@lru_cache(maxsize=200)
def find_sql_refs_cached(
    sql_statement: str, default_catalog: str
) -> set[SQLRef]:
    # Match the normalization of CREATE targets while preserving quoted parts.
    return {
        SQLRef.from_parts(ref.parts, default_catalog=default_catalog)
        for ref in find_sql_refs(sql_statement)
    }


def _uses_polars_engine(call: ast.Call) -> bool:
    return any(
        keyword.arg == "engine"
        and isinstance(keyword.value, ast.Constant)
        and keyword.value.value == POLARS_ENGINE
        for keyword in call.keywords
    )


class ScopedVisitor(ast.NodeVisitor):
    def __init__(
        self,
        mangle_prefix: str | None = None,
        ignore_local: bool = False,
        on_def: Callable[[NamedNode, str, list[Block]], None] | None = None,
        on_ref: Callable[[NamedNode], None] | None = None,
        allow_lazy_imports: bool = True,
    ) -> None:
        self.block_stack: list[Block] = [Block()]
        # NB. Lazy imports are invalid in cells saved as function bodies.
        self.allow_lazy_imports = allow_lazy_imports
        # Names to be loaded into a variable required_refs
        self.ref_stack: list[set[Name]] = [set()]
        self.obscured_scope_stack: list[ObscuredScope] = []
        # Mapping from referenced names to their metadata
        # Each referenced name may be defined multiple blocks;
        # ie, self._refs maps each name to RefData for each block it was
        # defined in
        self._refs: dict[Name, list[RefData]] = {}
        # Function (node, name, block stack) -> None
        self._on_def = on_def if on_def is not None else lambda *_: None
        # Function (node) -> None
        self._on_ref = on_ref if on_ref is not None else lambda *_: None
        # Unique prefix used to mangle cell-local variable names
        self.id = (
            str(uuid4()).replace("-", "_")
            if mangle_prefix is None
            else mangle_prefix
        )
        self._ignore_local = ignore_local
        self.language: Language = "python"

    def is_local(self, name: str) -> bool:
        return not self._ignore_local and is_local(name)

    def _mangle(self, name: str) -> str:
        return f"_{self.id}{name}"

    @property
    def defs(self) -> set[Name]:
        """Get all global defs."""
        return self.block_stack[0].defs

    @property
    def variable_data(self) -> dict[Name, list[VariableData]]:
        """Get data accompanying globals."""
        return self.block_stack[0].variable_data

    @property
    def refs(self) -> set[Name]:
        """Names referenced but not defined."""
        return set(self._refs.keys())

    @property
    def sql_refs(self) -> dict[Name, SQLRef]:
        """Names and their SQLRefs"""
        refs = {}
        for name, ref_data in self._refs.items():
            # Take the last ref data because it's the most recent ref?
            sql_ref = ref_data[-1].sql_ref
            if sql_ref is not None:
                refs[name] = sql_ref
        return refs

    @property
    def deleted_refs(self) -> set[Name]:
        """Referenced names that were deleted with `del`."""

        # This incorrectly treats `del` on unbound locals as deleted refs,
        # but correctly treats `del` on a `global` ref as a deleted ref.
        #
        # For example,
        #
        #   def f():
        #     del x
        #
        # In this code, `x` is technically an (unbound) local. But marimo treats
        # any variable that has been seen but not defined in a parent block as
        # a reference, causing it to think that this code deletes a reference.
        #
        # In practice, `del` on an unbound local is illegal (at runtime) anyway,
        # so marking it as a deleted ref is in practice a big deal. For 100%
        # correctness we would prune unbound locals from refs, not here but
        # when variables added as defs and refs.
        return {
            name
            for name in self._refs
            if any(ref.deleted for ref in self._refs[name])
        }

    def _if_local_then_mangle(
        self, name: str, ignore_scope: bool = False
    ) -> str:
        """Mangle local variable name declared at top-level scope."""
        if self.is_local(name) and (
            len(self.block_stack) == 1 or ignore_scope
        ):
            return self._mangle(name)
        else:
            return name

    def _get_alias_name(
        self, node: ast.alias, import_node: ast.ImportFrom | None = None
    ) -> str:
        """Get the string name of an imported alias.

        Mangles the "as" name if it's a local variable.

        NB: We disallow `import *` because Python only allows
        star imports at module-level, but we store cells as functions.
        """
        if node.asname is None:
            # Imported name without an "as" clause. Examples:
            #   import [a.b.c] - we define a
            #   from foo import [a] - we define a
            #   from foo import [*] - we don't define anything
            #
            # Note:
            # Don't mangle - user has no control over package name
            basename = node.name.split(".")[0]
            if basename == "*":
                # Use the ImportFrom node's line number for consistency
                line_num = (
                    import_node.lineno
                    if import_node and hasattr(import_node, "lineno")
                    else node.lineno
                    if hasattr(node, "lineno")
                    else None
                )
                line = f"line {line_num}" if line_num else "line ..."
                raise ImportStarError(
                    f"{line} SyntaxError: Importing symbols with `import *` "
                    "is not allowed in marimo."
                )
            return basename
        else:
            node.asname = self._if_local_then_mangle(node.asname)
            return node.asname

    def _visible_blocks(self) -> Iterator[Block]:
        """Yield scopes from inner to outer, skipping enclosing classes."""
        class_visible = True
        for block in reversed(self.block_stack):
            if block.scope_kind is not LexicalScope.CLASS or class_visible:
                yield block
            # Annotation scopes can access an immediately enclosing class.
            if block.scope_kind is not LexicalScope.ANNOTATION:
                class_visible = False

    def _is_defined(self, identifier: str) -> bool:
        """Check if `identifier` is defined in a visible scope."""
        return any(
            block.is_defined(identifier) for block in self._visible_blocks()
        )

    def _add_ref(
        self,
        node: NamedNode | None,
        name: Name,
        *,
        deleted: bool,
        sql_ref: SQLRef | None = None,
    ) -> None:
        """Register a referenced name."""
        if name not in self._refs:
            self._refs[name] = []

        # Register the ref if it doesn't already exist
        current_block = self.block_stack[-1]
        parents = list(self._visible_blocks())[1:]
        found_ref: RefData | None = None

        for ref in self._refs[name]:
            if ref.block == current_block:
                found_ref = ref

        if found_ref is not None and deleted:
            # The ref may have already existed, but perhaps it
            # wasn't deleted
            found_ref.deleted = True
        elif found_ref is not None and sql_ref is not None:
            # For the same resolved name, the shorthand also retains the
            # possible catalog alias (USE db; FROM db.s.t; FROM s.t).
            if sql_ref.catalog is None and found_ref.sql_ref is not None:
                found_ref.sql_ref = sql_ref
        elif found_ref is None:
            # The reference does not yet exist in the current block, so
            # we add it.
            self._refs[name].append(
                RefData(
                    deleted=deleted,
                    parent_blocks=parents,
                    block=current_block,
                    sql_ref=sql_ref,
                )
            )

        self.ref_stack[-1].add(name)
        if node is not None:
            self._on_ref(node)

    def _remove_ref(self, name: Name, block: Block) -> None:
        """Remove references of name with block among its parents."""
        refs = []
        for ref in self._refs[name]:
            if block not in ref.parent_blocks:
                refs.append(ref)
        self._refs[name] = refs
        if not self._refs[name]:
            del self._refs[name]

    def _define_in_block(
        self, name: Name, variable_data: VariableData, block_idx: int
    ) -> None:
        """Define a name in a given block."""

        block = self.block_stack[block_idx]
        block.defs.add(name)
        block.variable_data[name].append(variable_data)
        # If `name` is added to the top-level block, it is also evicted from
        # any captured refs (if present) --- this handles cases where a name is
        # encountered and captured before it is declared, such as in
        #
        # ```
        # def f():
        #   print(x)
        # x = 0
        # ```
        if (
            variable_data.kind != "method"
            and name in self._refs
            and any(block in ref.parent_blocks for ref in self._refs[name])
        ):
            # `name` was used as a capture, not a reference
            self._remove_ref(name, block)
        if variable_data.kind in get_args(SQLKind):
            # SQL definitions do not bind Python names.
            return
        for node, scopes in block.forward_locals.pop(name, []):
            for scope in scopes:
                # `global` applies to the whole function, wherever it appears.
                if node.id in scope.global_names:
                    break
                # A class body that binds the name reads it from the class
                # namespace or globals.
                if scope.scope_kind is LexicalScope.CLASS and (
                    scope.is_defined(name) or name in scope.local_names
                ):
                    break
                if scope is block:
                    node.id = name
                    break

    def _define(
        self, node: NamedNode | None, name: Name, variable_data: VariableData
    ) -> None:
        """Define a name in the current block.

        Names created with the global keyword are added to the top-level
        (global scope) block.
        """
        block_idx = 0 if name in self.block_stack[-1].global_names else -1
        self._define_in_block(name, variable_data, block_idx=block_idx)
        if node is not None:
            self._on_def(node, name, self.block_stack)

    def _push_block(self, scope_kind: LexicalScope) -> None:
        """Push a block onto the block stack."""
        self.block_stack.append(Block(scope_kind=scope_kind))

    def _pop_block(self) -> None:
        """Pop a block from the block stack."""
        self.block_stack.pop()

    def _push_obscured_scope(self, obscured: str | None) -> None:
        """Push scope onto the stack."""
        self.obscured_scope_stack.append(ObscuredScope(obscured=obscured))

    def _pop_obscured_scope(self) -> None:
        """Pop scope from the stack."""
        self.obscured_scope_stack.pop()

    def generic_visit(self, node: ast.AST) -> ast.AST:
        """Visits the children of node and manages the block stack.

        Note: visit calls visit_ClassName, or generic_visit() if the former
        doesn't exist. That means that _this method should never call
        visit on `node`_, as this could lead to unbounded recursion.
        (Calling visit on `node`'s children is fine.) In summary:
        call super().generic_visit on `node` and `visit()` on node's children.
        """
        if isinstance(node, ast.ClassDef):
            for decorator in node.decorator_list:
                self.visit(decorator)
            type_params = getattr(node, "type_params", [])
            if type_params:
                self._push_block(LexicalScope.ANNOTATION)
                for type_param in type_params:
                    self.visit(type_param)
            for base in node.bases:
                self.visit(base)
            for keyword in node.keywords:
                self.visit(keyword)
            self._push_block(LexicalScope.CLASS)
            for statement in node.body:
                self.visit(statement)
            self._pop_block()
            if type_params:
                self._pop_block()
        elif isinstance(
            node, (ast.AsyncFunctionDef, ast.FunctionDef, ast.Lambda)
        ):
            # Parameters are not in scope in decorators, defaults, or annotations.
            if not isinstance(node, ast.Lambda):
                for decorator in node.decorator_list:
                    self.visit(decorator)
            for default in (*node.args.defaults, *node.args.kw_defaults):
                if default is not None:
                    self.visit(default)

            # Annotations can capture names defined later, including the
            # function itself when annotations are deferred.
            if not isinstance(node, ast.Lambda):
                self._push_block(LexicalScope.ANNOTATION)
                for type_param in getattr(node, "type_params", []):
                    self.visit(type_param)
            for arg in (
                *node.args.posonlyargs,
                *node.args.args,
                node.args.vararg,
                *node.args.kwonlyargs,
                node.args.kwarg,
            ):
                if arg is not None and arg.annotation is not None:
                    self.visit(arg.annotation)
            if not isinstance(node, ast.Lambda) and node.returns is not None:
                self.visit(node.returns)

            self._push_block(LexicalScope.FUNCTION)
            self.visit(node.args)
            if isinstance(node, ast.Lambda):
                self.visit(node.body)
            else:
                for statement in node.body:
                    self.visit(statement)
            self._pop_block()
            if not isinstance(node, ast.Lambda):
                self._pop_block()
        elif isinstance(
            node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)
        ):
            # The first iterable can access the enclosing class namespace.
            first = node.generators[0]
            has_class_scope = any(
                block.scope_kind is LexicalScope.CLASS
                for block in self._visible_blocks()
            )
            if has_class_scope:
                self.visit(first.iter)
            self._push_block(LexicalScope.COMPREHENSION)
            if not has_class_scope:
                self.visit(first.iter)
            self.visit(first.target)
            for condition in first.ifs:
                self.visit(condition)
            for generator in node.generators[1:]:
                self.visit(generator)
            if isinstance(node, ast.DictComp):
                self.visit(node.value)
                self.visit(node.key)
            else:
                self.visit(node.elt)
            self._pop_block()
        elif isinstance(node, (ast.Try, ast.TryStar)):
            # "Try" nodes have "handlers" that introduce exception context
            # variables that are tied to the try block, and don't exist beyond
            # it.
            for stmt in node.body:
                self.visit(stmt)
            for handler in node.handlers:
                if handler.name is not None:
                    self.block_stack[-1].local_names.add(handler.name)
                self._push_obscured_scope(obscured=handler.name)
                self.visit(handler)
                self._pop_obscured_scope()
            for stmt in node.orelse:
                self.visit(stmt)
            for stmt in node.finalbody:
                self.visit(stmt)
        elif sys.version_info >= (3, 12) and isinstance(node, ast.TypeAlias):
            self.visit(node.name)
            self._push_block(LexicalScope.ANNOTATION)
            for t in node.type_params:
                self.visit(t)
            self.visit(node.value)
            self._pop_block()
        else:
            # Other nodes that don't introduce a new scope
            super().generic_visit(node)
        return node

    def _visit_and_get_refs(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
    ) -> tuple[set[Name], set[Name]]:
        """Create a ref scope for the variable to be declared (e.g. function,
        class), visit the children the node, propagate the refs to the higher
        scope and then return the body refs and unbounded refs."""

        self.ref_stack.append(set())

        mock = deepcopy(node)
        unbounded_refs = set()
        if isinstance(mock, (ast.ClassDef)):
            # The Class ast is surprising loose, and anything can be defined
            # inside. Python runs the ClassDef body on definition and anything
            # defined in the scope gets added to the class.
            mock_module = ast.Module(body=mock.body, type_ignores=[])
            mock_visitor = ScopedVisitor(self.id)
            mock_visitor.visit(mock_module)
            # The unbounded defs are carried from the recursive visitor
            # excluding all references found in exclusively in scope.
            ignore_refs = set()
            class_def: set[Name] = set()
            for var in mock_visitor.variable_data:
                for data in mock_visitor.variable_data[var]:
                    if data.kind in ("function", "method", "class"):
                        unbounded_refs |= data.unbounded_refs - class_def
                        ignore_refs |= data.required_refs
                        # class def is captured because the following is valid:
                        # >>> class C:
                        # >>>     A = 1
                        # >>>     B = A + 1
                        # >>>     @property
                        # >>>     def prop(self): ...
                        # >>>     @prop.setter
                        # >>>     def prop(self, value): ...
                        #
                        # - even though these variables only live in scope of
                        # the class definition.
                        # Thus, if it has been declared, it's not "unbounded"
                        class_def.add(var)
                    else:
                        # For non-function/non-class variables (e.g., class attributes),
                        # exclude references to variables already defined in class scope
                        # Also exclude self-references (e.g., TypeAlias can reference itself)
                        unbounded_refs |= (
                            data.required_refs - class_def - {var}
                        )
                        # Add the variable to class_def so that later references
                        # to it don't create unbounded refs
                        class_def.add(var)
            unbounded_refs |= mock_visitor.refs - ignore_refs
            unbounded_refs -= {
                param.name for param in getattr(node, "type_params", [])
            }

        # Handle function/class refs that are evaluated in the outer scope
        # Remove the body, which keeps signature and non-scoped parts.
        mock.body.clear()
        self.generic_visit(mock)
        # Collect the unbounded refs
        unbounded_refs |= set(self.ref_stack[-1])

        # Process the function body
        if (
            isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef))
            and self.block_stack[-1].scope_kind is not LexicalScope.CLASS
        ):
            # A function body can refer to the function's binding in the
            # enclosing scope. Register the name before visiting the body so
            # a nested private function's self-references are not mistaken
            # for cell-local references. Class namespaces are excluded because
            # methods do not resolve bare names through their class. Variable
            # metadata is attached after the body has been visited and its
            # references are known.
            self.block_stack[-1].defs.add(node.name)
        self.generic_visit(node)
        refs = self.ref_stack.pop()
        # The scope a level up from the one just investigated also is dependent
        # on these refs. Consider the case:
        # >> def foo():
        # >>   def bar(): <- current scope
        # >>     print(x)
        #
        # the variable `foo` needs to be aware that it may require the ref `x`
        # during execution.
        self.ref_stack[-1].update(refs)

        # Return both sets of refs
        return refs, unbounded_refs

    # ClassDef and FunctionDef nodes don't have ast.Name nodes as children
    def visit_ClassDef(self, node: ast.ClassDef) -> ast.ClassDef:
        node.name = self._if_local_then_mangle(node.name)
        refs, unbounded_refs = self._visit_and_get_refs(node)
        self._define(
            node,
            node.name,
            VariableData(
                kind="class", required_refs=refs, unbounded_refs=unbounded_refs
            ),
        )
        return node

    def visit_AsyncFunctionDef(
        self, node: ast.AsyncFunctionDef
    ) -> ast.AsyncFunctionDef:
        node.name = self._if_local_then_mangle(node.name)
        refs, unbounded_refs = self._visit_and_get_refs(node)
        self._define(
            node,
            node.name,
            VariableData(
                kind=(
                    "method"
                    if self.block_stack[-1].scope_kind is LexicalScope.CLASS
                    else "function"
                ),
                required_refs=refs,
                unbounded_refs=unbounded_refs,
            ),
        )
        return node

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.FunctionDef:
        node.name = self._if_local_then_mangle(node.name)
        refs, unbounded_refs = self._visit_and_get_refs(node)
        self._define(
            node,
            node.name,
            VariableData(
                kind=(
                    "method"
                    if self.block_stack[-1].scope_kind is LexicalScope.CLASS
                    else "function"
                ),
                required_refs=refs,
                unbounded_refs=unbounded_refs,
            ),
        )
        return node

    def visit_Call(self, node: ast.Call) -> ast.Call:
        # If the call name is sql and has one argument, and the argument is
        # a string literal, then it's likely to be a SQL query.
        # It must also come from the `mo` or `duckdb` module.
        #
        # This check is brittle, since we can't detect at parse time whether
        # 'mo'/'marimo' actually refer to the marimo library, but it gets
        # the job done.
        valid_sql_calls = [
            "marimo.sql",
            "mo.sql",
            "duckdb.execute",
            "duckdb.sql",
        ]
        if (
            isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and f"{node.func.value.id}.{node.func.attr}" in valid_sql_calls
            and len(node.args) == 1
        ):
            self.language = "sql"
            first_arg = node.args[0]
            sql: str | None = None
            if isinstance(first_arg, ast.Constant):
                sql = first_arg.value
            elif isinstance(first_arg, ast.JoinedStr):
                sql = normalize_sql_f_string(first_arg)

            if isinstance(sql, str) and sql and _uses_polars_engine(node):
                # Polars SQL only reads notebook frames and defines nothing.
                for name in find_polars_sql_table_names(sql):
                    self._add_ref(None, name, deleted=False)
            elif (
                isinstance(sql, str)
                and DependencyManager.duckdb.has_at_version(
                    min_version="1.0.0"
                )
                and sql
            ):
                import duckdb  # type: ignore[import-not-found,import-untyped,unused-ignore]

                # TODO: Handle other SQL languages
                # TODO: Get the engine so we can differentiate tables in diff engines

                # Add all tables in the query to the ref scope
                try:
                    # TODO: This function raises a CatalogError on CREATE VIEW
                    # statements that reference tables that are not yet
                    # defined, such
                    #
                    # as CREATE OR REPLACE VIEW my_view as SELECT * from my_df
                    #
                    # This breaks dependency parsing.
                    statements = duckdb.extract_statements(sql)
                except (duckdb.ProgrammingError, duckdb.IOException):
                    # The user's sql query may have a syntax error,
                    # or duckdb failed for an unknown reason.
                    #
                    # Don't bail out, and instead fall through to use sqlglot
                    # for ref extraction on the full SQL string. This handles
                    # cases where f-string placeholders produce SQL that
                    # duckdb rejects but sqlglot can still parse.
                    statements = []
                except BaseException as e:
                    # We catch base exceptions because we don't want to
                    # fail due to bugs in duckdb -- users code should
                    # be saveable no matter what
                    log_sql_error(
                        LOGGER.warning,
                        message=f"Unexpected duckdb error {e}",
                        exception=e,
                        node=node,
                        rule_code="MF005",
                        sql_content=sql,
                    )
                    statements = []

                # Try to process each statement individually
                # For some SQL types (e.g., PIVOT with certain clauses),
                # DuckDB's statement.query may fail, so we fall back to processing the full SQL
                statement_queries: list[str] = []
                use_full_sql = False
                for statement in statements:
                    try:
                        statement_sql = statement.query
                        # Skip empty statements
                        if statement_sql.strip():
                            statement_queries.append(statement_sql)
                    except (IndexError, BaseException):
                        # Fallback to full SQL if we can't extract any individual statement
                        use_full_sql = True
                        break

                # If we couldn't extract individual statements, process the full SQL once
                if use_full_sql or not statement_queries:
                    statement_queries = [sql]

                # Only relations can satisfy a later FROM in the same SQL block.
                defined_relations: set[str] = set()
                default_catalog = "memory"

                has_sqlglot = DependencyManager.sqlglot.has()

                for statement_sql in statement_queries:
                    # Parse the refs and defs of each statement
                    # Add all tables/dbs created in the query to the defs
                    try:
                        sql_defs = find_sql_defs(
                            statement_sql, default_catalog=default_catalog
                        )
                    except duckdb.ProgrammingError:
                        sql_defs = SQLDefs()
                    except BaseException as e:
                        log_sql_error(
                            LOGGER.warning,
                            message=f"Unexpected duckdb error {e}",
                            exception=e,
                            node=node,
                            rule_code="MF005",
                            sql_content=statement_sql,
                            context="sql_defs_extraction",
                        )
                        sql_defs = SQLDefs()

                    if sql_defs.use_catalog is not None:
                        default_catalog = sql_defs.use_catalog

                    for _table in sql_defs.tables:
                        self._define(
                            None,
                            _table.table,
                            VariableData("table", sql_ref=_table),
                        )
                        defined_relations.add(_table.qualified_name)
                    for _view in sql_defs.views:
                        self._define(
                            None,
                            _view.table,
                            VariableData("view", sql_ref=_view),
                        )
                        defined_relations.add(_view.qualified_name)
                    for _schema in sql_defs.schemas:
                        self._define(None, _schema, VariableData("schema"))
                    for _catalog in sql_defs.catalogs:
                        key = sql_identifier_key(_catalog)
                        self._define(
                            None,
                            key,
                            VariableData("catalog", catalog_name=_catalog),
                        )

                    if has_sqlglot:
                        sql_refs = find_sql_refs_cached(
                            statement_sql, default_catalog
                        )

                        for ref in sql_refs:
                            name = ref.qualified_name
                            if name in defined_relations:
                                continue
                            self._add_ref(
                                None, name, deleted=False, sql_ref=ref
                            )

        # Visit arguments, keyword args, etc.
        self.generic_visit(node)
        return node

    def visit_Lambda(self, node: ast.Lambda) -> ast.Lambda:
        # Inject the dummy name `_lambda` into ref scope to denote there's a
        # callable that might require additional refs.
        self.ref_stack[-1].add("_lambda")
        self.generic_visit(node)
        return node

    def visit_arg(self, node: ast.arg) -> ast.arg:
        node.arg = self._if_local_then_mangle(node.arg)
        self._define(node, node.arg, VariableData(kind="variable"))
        return node

    def visit_arguments(self, node: ast.arguments) -> ast.arguments:
        for arg in node.posonlyargs:
            self.visit(arg)
        for arg in node.args:
            self.visit(arg)
        for arg in node.kwonlyargs:
            self.visit(arg)
        if node.vararg is not None:
            self.visit(node.vararg)
        if node.kwarg is not None:
            self.visit(node.kwarg)
        return node

    def visit_Assign(self, node: ast.Assign) -> ast.Assign:
        # Visit the value first, to handle cases like
        #
        # class A:
        #   x = x
        #
        # Handling value first is required to register `x` as a ref.
        self.ref_stack.append(set())
        self.visit(node.value)
        for target in node.targets:
            self.visit(target)
        refs = self.ref_stack.pop()
        self.ref_stack[-1].update(refs)
        return node

    def visit_AugAssign(self, node: ast.AugAssign) -> ast.AugAssign:
        # Augmented assign (has op)
        # e.g., x += 1
        self.ref_stack.append(set())
        self.visit(node.value)
        self.visit(node.target)
        refs = self.ref_stack.pop()
        self.ref_stack[-1].update(refs)
        return node

    def visit_AnnAssign(self, node: ast.AnnAssign) -> ast.AnnAssign:
        # Annotated assign
        # e.g., x: int = 0
        #       ^   ^    ^
        #      tar ann  val?
        self.ref_stack.append(set())
        if node.value is not None:
            self.visit(node.value)

        # Hold on to the annotation references in particular
        self.ref_stack.append(set())
        self.visit(node.annotation)
        annotation_refs = self.ref_stack.pop()
        self.ref_stack[-1].update(annotation_refs)
        # But only if we are in global scope is it relevant.
        # annotation data
        record_annotation = False
        name = ""
        # Also possible for "var[subscript]:type"
        # but we do not care about those.
        if isinstance(node.target, ast.Name):
            name = node.target.id
            record_annotation = (
                len(self.block_stack) == 1 and name not in self.variable_data
            )
        self.visit(node.target)

        # Visit must have inserted the variable, attach the annotation data to
        # it.
        if record_annotation and name in self.variable_data:
            annotation = ast.unparse(node.annotation)
            # It's also possible for multiline types/ strings
            annotation = annotation.replace("\n", "").strip()
            # Standardize quotes to use double quotes consistently
            annotation = standardize_annotation_quotes(annotation)

            self.variable_data[name][0].annotation_data = AnnotationData(
                annotation, annotation_refs
            )

        refs = self.ref_stack.pop()
        self.ref_stack[-1].update(refs)
        return node

    def visit_comprehension(
        self, node: ast.comprehension
    ) -> ast.comprehension:
        # process potential refs before defs, to handle patterns like
        #
        # [ ... for x in x]
        #
        # In defining scoping, Python parses iter first, then target, then ifs
        self.visit(node.iter)
        self.visit(node.target)
        for _if in node.ifs:
            self.visit(_if)
        return node

    def visit_NamedExpr(self, node: ast.NamedExpr) -> ast.NamedExpr:
        self.visit(node.value)
        current_scope = self.block_stack[-1].scope_kind
        if current_scope in (
            LexicalScope.COMPREHENSION,
            LexicalScope.ANNOTATION,
        ) and isinstance(node.target, ast.Name):
            for block_idx, block in reversed(
                list(enumerate(self.block_stack))
            ):
                # Annotation and comprehension scopes do not own walrus bindings.
                if block.scope_kind not in (
                    LexicalScope.COMPREHENSION,
                    LexicalScope.ANNOTATION,
                ):
                    node.target.id = self._if_local_then_mangle(
                        node.target.id,
                        ignore_scope=(block == self.block_stack[0]),
                    )
                    self._define_in_block(
                        node.target.id,
                        VariableData(kind="variable"),
                        block_idx=block_idx,
                    )
                    break
        else:
            # NB: only visit the target — value was already visited above.
            # Calling generic_visit here would re-visit value, causing names
            # inside it to be mangled twice (issue #9274).
            self.visit(node.target)
        return node

    def visit_Name(self, node: ast.Name) -> ast.Name:
        # NB: AugAssign has a Store ctx; this means that mutating a var
        # will create a def, which we can catch as an error later if
        # that var was defined by another cell
        #
        # NB: Only mangle loaded or deleted names if they are local
        # and found to be referring to a top-level variable. This prevents
        # us from mangling references to variables names conforming to local
        # spec but declared in a nested scope.
        #
        # NB: we don't implement visit_Attribute because refs and defs
        # are not tracked at the attribute level. The default behavior
        # with our implemented visitors does the right thing (foo.bar[.*]
        # generates a ref to foo if foo has not been def'd).
        #
        # NB: Nodes like "Try" nodes introduce variable names that do not exist
        # beyond their inner scope. We traverse blocks to see if the name is
        # "obscured" in this way.

        for scope in self.obscured_scope_stack:
            if node.id == scope.obscured:
                self.generic_visit(node)
                return node

        if isinstance(node.ctx, ast.Store):
            node.id = self._if_local_then_mangle(node.id)
            self._define(
                node,
                node.id,
                VariableData(
                    kind="variable", required_refs=self.ref_stack[-1]
                ),
            )
        elif (
            isinstance(node.ctx, ast.Load)
            and not self._is_defined(node.id)
            and not self.is_local(node.id)
        ):
            self._add_ref(node, node.id, deleted=False)
        elif (
            isinstance(node.ctx, ast.Del)
            and not self._is_defined(node.id)
            and not self.is_local(node.id)
        ):
            self._add_ref(node, node.id, deleted=True)
        elif self.is_local(node.id):
            if isinstance(node.ctx, ast.Del):
                self.block_stack[-1].local_names.add(node.id)
            mangled_name = self._if_local_then_mangle(
                node.id, ignore_scope=True
            )
            for block in self._visible_blocks():
                if block == self.block_stack[0]:
                    # A local (underscore-prefixed) reference resolves
                    # against the top-level block. Leave it raw only when
                    # the raw name is a top-level definition, which happens
                    # solely for no-alias underscore imports (`from pkg
                    # import _c` — the user has no control over the
                    # package's symbol name, so it is deliberately not
                    # mangled). Everything else is mangled: names whose
                    # mangled def exists, forward references (e.g. the body
                    # of a recursive underscore-prefixed function, visited
                    # before its name is registered), and references to
                    # names this cell never defines — the latter guarantees
                    # one cell's raw import can never leak into another
                    # cell through the shared globals.
                    if block.is_defined(mangled_name) or not block.is_defined(
                        node.id
                    ):
                        # A free name resolves to an enclosing function's
                        # binding even when that binding comes later in the
                        # source, so a later definition can still unmangle it.
                        if self.block_stack[-1].scope_kind in (
                            LexicalScope.FUNCTION,
                            LexicalScope.COMPREHENSION,
                            LexicalScope.CLASS,
                        ):
                            scopes = [
                                enclosing
                                for enclosing in self._visible_blocks()
                                if enclosing.scope_kind
                                in (LexicalScope.FUNCTION, LexicalScope.CLASS)
                            ]
                            for enclosing in scopes:
                                if (
                                    enclosing.scope_kind
                                    is LexicalScope.FUNCTION
                                ):
                                    enclosing.forward_locals[node.id].append(
                                        (node, scopes)
                                    )
                        node.id = mangled_name
                elif block.is_defined(node.id):
                    break
        else:
            # Not a reference; ast.Load, ast.Del on a variable that's already
            # defined; invoke the callback
            if node is not None:
                self._on_def(node, node.id, self.block_stack)

        # Handle refs on the block scope level, or capture cell level
        # references.
        # Only add to ref_stack if the variable is not defined in any
        # non-module ancestor block. This prevents function parameters from
        # being incorrectly marked as refs when used in nested scopes like
        # list comprehensions, while still capturing module-level references.
        if (
            isinstance(node.ctx, ast.Load)
            and self._is_defined(node.id)
            and node.id not in self.ref_stack[-1]
            and (
                # Skip the module block so module-level vars
                # are still tracked as refs, but function params aren't
                not any(
                    node.id in block.defs
                    for block in self._visible_blocks()
                    if block is not self.block_stack[0]
                )
                or len(self.block_stack) == 1
            )
        ):
            self.ref_stack[-1].add(node.id)

        self.generic_visit(node)
        return node

    def visit_Global(self, node: ast.Global) -> ast.Global:
        node.names = [
            self._if_local_then_mangle(name, ignore_scope=True)
            for name in node.names
        ]
        for name in node.names:
            self.block_stack[-1].global_names.add(name)
            # We only add a reference if the name is not
            # already defined at the global scope
            if not self.block_stack[0].is_defined(name):
                self._add_ref(node, name, deleted=False)
        return node

    def _check_lazy_import(self, node: ast.Import | ast.ImportFrom) -> bool:
        is_lazy = is_lazy_import(node)
        if is_lazy and not self.allow_lazy_imports:
            error = LazyImportError(
                "`lazy import` is only allowed in the setup cell."
            )
            error.lineno = node.lineno
            error.offset = node.col_offset + 1
            raise error
        return is_lazy

    def visit_Import(self, node: ast.Import) -> ast.Import:
        is_lazy = self._check_lazy_import(node)
        for alias_node in node.names:
            variable_name = self._get_alias_name(alias_node)
            self._define(
                None,
                variable_name,
                VariableData(
                    kind="import",
                    import_data=ImportData(
                        module=alias_node.name,
                        definition=variable_name,
                        imported_symbol=None,
                        is_lazy=is_lazy,
                    ),
                ),
            )
        return node

    def visit_ImportFrom(self, node: ast.ImportFrom) -> ast.ImportFrom:
        is_lazy = self._check_lazy_import(node)
        module = node.module if node.module is not None else ""
        # we don't recurse into the alias nodes, since we define the
        # aliases here
        for alias_node in node.names:
            variable_name = self._get_alias_name(alias_node, import_node=node)
            original_name = alias_node.name
            self._define(
                None,
                variable_name,
                VariableData(
                    kind="import",
                    import_data=ImportData(
                        module=module,
                        definition=variable_name,
                        imported_symbol=module + "." + original_name,
                        import_level=node.level,
                        is_lazy=is_lazy,
                    ),
                ),
            )
        return node

    # Match statements were introduced in Python 3.10
    #
    # Top-level match statements are awkward in marimo --- at parse-time,
    # we have to register all names in every case/pattern as globals (since
    # we don't know the value of the match subject), even though only a
    # subset of the names will be bound at runtime. For this reason, in
    # marimo, match statements should really only be used in local scopes.
    def visit_MatchAs(self, node: ast.MatchAs) -> ast.MatchAs:
        if node.name is not None:
            node.name = self._if_local_then_mangle(node.name)
            self._define(
                node,
                node.name,
                VariableData(kind="variable"),
            )
        if node.pattern is not None:
            # pattern may contain additional MatchAs statements in it
            self.visit(node.pattern)
        return node

    def visit_MatchMapping(self, node: ast.MatchMapping) -> ast.MatchMapping:
        if node.rest is not None:
            node.rest = self._if_local_then_mangle(node.rest)
            self._define(
                node,
                node.rest,
                VariableData(kind="variable"),
            )
        for key in node.keys:
            self.visit(key)
        for pattern in node.patterns:
            self.visit(pattern)
        return node

    def visit_MatchStar(self, node: ast.MatchStar) -> ast.MatchStar:
        if node.name is not None:
            node.name = self._if_local_then_mangle(node.name)
            self._define(
                node,
                node.name,
                VariableData(kind="variable"),
            )
        return node

    if sys.version_info >= (3, 12):

        def visit_TypeVar(self, node: ast.TypeVar) -> ast.TypeVar:
            # node.name is a str, not an ast.Name node
            self._define(
                node,
                node.name,
                VariableData(
                    kind="variable", required_refs=self.ref_stack[-1]
                ),
            )
            if isinstance(node.bound, tuple):
                for name in node.bound:
                    self.visit(name)
            elif node.bound is not None:
                self.visit(node.bound)
            if sys.version_info >= (3, 13) and node.default_value is not None:
                self.visit(node.default_value)
            return node

        def visit_ParamSpec(self, node: ast.ParamSpec) -> ast.ParamSpec:
            # node.name is a str, not an ast.Name node
            self._define(
                node,
                node.name,
                VariableData(
                    kind="variable", required_refs=self.ref_stack[-1]
                ),
            )
            if sys.version_info >= (3, 13) and node.default_value is not None:
                self.visit(node.default_value)
            return node

        def visit_TypeVarTuple(
            self, node: ast.TypeVarTuple
        ) -> ast.TypeVarTuple:
            # node.name is a str, not an ast.Name node
            self._define(
                node,
                node.name,
                VariableData(
                    kind="variable", required_refs=self.ref_stack[-1]
                ),
            )
            if sys.version_info >= (3, 13) and node.default_value is not None:
                self.visit(node.default_value)
            return node
