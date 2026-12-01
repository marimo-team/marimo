# Testing

## Directory Structure

- **Snapshots**: Store in `snapshots/` directory next to your test file
- **Fixtures**: Store test input files in `fixtures/` directory next to your test file

```
tests/_convert/ipynb/
├── test_ipynb_converter.py
├── snapshots/          # Expected outputs
└── fixtures/           # Test inputs
```

## Snapshot Testing

```python
from tests.mocks import snapshotter

snapshot = snapshotter(__file__)
snapshot("output.py.txt", result)  # Auto-creates/compares snapshot
```

## Kernel Fixtures

Available in `tests/conftest.py`:

- `k` - Default kernel (autorun, relaxed)
- `strict_kernel` - Strict execution mode
- `lazy_kernel` - Lazy execution mode
- `run_mode_kernel` - RUN mode (not EDIT)
- `mocked_kernel` - Full MockedKernel wrapper
- `executing_kernel` - Execution context installed
- `any_kernel` - Parametrized: runs test 3x (k, strict, lazy)
- `execution_kernel` - Parametrized: runs test 2x (k, strict)

## Running Tests

```bash
uv run --python 3.12 --group test pytest tests/path/to/test.py
uv run --python 3.12 --group test-optional pytest tests/path/to/test.py  # with optional deps
```

## Performance regression tests

Use operation counts for stable CI checks. `tests.utils.assert_call_counts`
runs the real functions and restores patches on exit, including after failures.

```python
from tests.utils import assert_call_counts

with assert_call_counts({"marimo._ast.codegen.ast_parse": 0}):
    assert save_notebook() == expected  # Previously validated cells
```

- Patch names where the caller uses them.
- Check output and operation counts at two or more input sizes.
- Cover cache hits, changed inputs, eviction, and exceptions.
- Clear shared caches before each test and in teardown.

For mutable results, use `marimo._utils.memoize.lru_cache_with_copy` with an
explicit capacity. Include every relevant input in the key. Return owned
objects without external mutable aliases. Each call returns a deep copy,
or recomputes the result if copying exceeds the recursion limit. Copy cost grows
with result size. `cache_clear()` releases cached results.

Save regression tests run in the normal backend suite. Run them directly with:

```bash
uv run --group test pytest tests/_ast/test_large_notebook_perf.py -q
```

Run `make test-relay` to check the editor relay across Python and TypeScript.
The encoder and decoder share `tests/fixtures/session-frames.json`. Each case
pairs ordered host events with the frames that carry them on one connection.
When changing the wire format, update both sides and the fixture together.

For queue and runtime hot paths, `tests.performance.assert_call_budget`
checks upper bounds on calls to Python functions or bound methods without
replacing them. For example, a queue with a backlog should create zero
timeout contexts while it drains. Frame and payload tests measure the
serialized output at 4 and 500 cells.
