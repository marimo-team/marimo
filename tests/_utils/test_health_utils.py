from __future__ import annotations

from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from marimo._utils import health
from marimo._utils.health import (
    CGROUP_V1_CPU_CFS_PERIOD_US_FILE,
    CGROUP_V1_CPU_CFS_QUOTA_US_FILE,
    CGROUP_V1_CPU_USAGE_FILE,
    CGROUP_V1_MEMORY_LIMIT_FILE,
    CGROUP_V1_MEMORY_USAGE_FILE,
    CGROUP_V2_CPU_MAX_FILE,
    CGROUP_V2_CPU_STAT_FILE,
    CGROUP_V2_MEMORY_CURRENT_FILE,
    CGROUP_V2_MEMORY_MAX_FILE,
    _get_cgroup_allocated_cores,
    _get_versions,
    _has_cgroup_cpu_limit,
    get_cgroup_cpu_percent,
    get_cgroup_mem_stats,
    get_chrome_version,
    get_node_version,
    get_optional_modules_list,
    get_python_version,
    get_required_modules_list,
)


def test_get_node_version_exists():
    get_node_version()


def test_get_required_modules_list():
    assert isinstance(get_required_modules_list(), dict)


def test_get_optional_modules_list():
    assert isinstance(get_optional_modules_list(), dict)


def test_get_required_modules_list_excludes_psutil_when_unavailable() -> None:
    import sys

    original = sys.modules.get("psutil", None)
    sys.modules["psutil"] = None  # type: ignore[assignment]
    try:
        modules = get_required_modules_list()
    finally:
        if original is None:
            del sys.modules["psutil"]
        else:
            sys.modules["psutil"] = original
    assert "psutil" not in modules


def test_get_versions():
    assert isinstance(_get_versions([], False), dict)


def test_get_chrome_version():
    get_chrome_version()


def test_get_python_version():
    assert isinstance(get_python_version(), str)


def test_has_cgroup_cpu_limits():
    """Test that has_cgroup_limits returns a tuple of bools and doesn't crash"""
    has_cgroup_cpu_limit = _has_cgroup_cpu_limit()
    assert isinstance(has_cgroup_cpu_limit, bool)


def test_get_container_resources():
    """Test that get_container_resources returns None or a dict and doesn't crash"""
    cpu_result = get_cgroup_cpu_percent()
    memory_result = get_cgroup_mem_stats()
    assert cpu_result is None or isinstance(cpu_result, float)
    assert memory_result is None or isinstance(memory_result, dict)
    if isinstance(memory_result, dict):
        # If we happen to be in a container, verify structure
        assert "total" in memory_result
        assert "used" in memory_result
        assert "free" in memory_result
        assert "percent" in memory_result


def _mock_cgroup_files(file_contents: dict[str, str]):
    """Return (exists_side_effect, open_side_effect) for mocking cgroup reads."""

    def exists_side_effect(path: str) -> bool:
        return path in file_contents

    original_open = open

    def open_side_effect(path: str, encoding: str = "utf-8"):
        if path in file_contents:

            class FakeFile(StringIO):
                def __enter__(self):
                    return self

                def __exit__(self, *_args: object):
                    pass

            return FakeFile(file_contents[path])
        return original_open(path, encoding=encoding)

    return exists_side_effect, open_side_effect


def test_cgroup_v1_memory_unlimited_returns_none():
    """cgroup v1 with LONG_MAX-4096 sentinel (typical WSL2) should be
    treated as unlimited and return None."""
    exists_fn, open_fn = _mock_cgroup_files(
        {CGROUP_V1_MEMORY_LIMIT_FILE: "9223372036854771712\n"}
    )
    with (
        patch("os.path.exists", side_effect=exists_fn),
        patch("builtins.open", side_effect=open_fn),
    ):
        assert get_cgroup_mem_stats() is None


def test_cgroup_v1_memory_unlimited_long_max_returns_none():
    """cgroup v1 with exact LONG_MAX (2^63-1) should also return None."""
    exists_fn, open_fn = _mock_cgroup_files(
        {CGROUP_V1_MEMORY_LIMIT_FILE: "9223372036854775807\n"}
    )
    with (
        patch("os.path.exists", side_effect=exists_fn),
        patch("builtins.open", side_effect=open_fn),
    ):
        assert get_cgroup_mem_stats() is None


def test_cgroup_v1_memory_with_real_limit():
    """cgroup v1 with a real 2GB limit should return correct stats."""
    exists_fn, open_fn = _mock_cgroup_files(
        {
            CGROUP_V1_MEMORY_LIMIT_FILE: "2147483648\n",
            CGROUP_V1_MEMORY_USAGE_FILE: "1073741824\n",
        }
    )
    with (
        patch("os.path.exists", side_effect=exists_fn),
        patch("builtins.open", side_effect=open_fn),
    ):
        result = get_cgroup_mem_stats()
        assert result is not None
        assert result["total"] == 2147483648
        assert result["used"] == 1073741824
        assert result["available"] == 1073741824
        assert result["percent"] == 50.0


def test_cgroup_v2_memory_unlimited_returns_none():
    """cgroup v2 with 'max' (no limit) should return None."""
    exists_fn, open_fn = _mock_cgroup_files(
        {
            CGROUP_V2_MEMORY_MAX_FILE: "max\n",
            CGROUP_V2_MEMORY_CURRENT_FILE: "1048576\n",
        }
    )
    with (
        patch("os.path.exists", side_effect=exists_fn),
        patch("builtins.open", side_effect=open_fn),
    ):
        assert get_cgroup_mem_stats() is None


def test_cgroup_v2_cpu_unlimited_returns_none(
    monkeypatch: pytest.MonkeyPatch,
):
    """cgroup v2 cpu.max with 'max 100000' has no limit and returns None."""
    monkeypatch.setattr(health, "_LAST_CGROUP_CPU_SAMPLE", None)
    exists_fn, open_fn = _mock_cgroup_files(
        {
            CGROUP_V2_CPU_MAX_FILE: "max 100000\n",
            CGROUP_V2_CPU_STAT_FILE: "usage_usec 5000000\n",
        }
    )
    with (
        patch("os.path.exists", side_effect=exists_fn),
        patch("builtins.open", side_effect=open_fn),
    ):
        assert _has_cgroup_cpu_limit() is False
        assert get_cgroup_cpu_percent() is None


def test_cgroup_v2_cpu_percent(monkeypatch: pytest.MonkeyPatch):
    """cgroup v2 CPU percent computes usage_usec / (delta_usec * cores)."""
    monkeypatch.setattr(health, "_LAST_CGROUP_CPU_SAMPLE", None)
    timestamps = iter([100.0, 101.0])
    monkeypatch.setattr(
        health, "time", SimpleNamespace(time=lambda: next(timestamps))
    )
    files = {
        CGROUP_V2_CPU_MAX_FILE: "200000 100000\n",  # 2.0 cores
        CGROUP_V2_CPU_STAT_FILE: "usage_usec 5000000\nuser_usec 3000000\n",
    }
    exists_fn, open_fn = _mock_cgroup_files(files)
    with (
        patch("os.path.exists", side_effect=exists_fn),
        patch("builtins.open", side_effect=open_fn),
    ):
        assert _has_cgroup_cpu_limit() is True
        # First sample initializes state and returns 0.0.
        assert get_cgroup_cpu_percent() == 0.0
        # 1.0 CPU-second over 1.0 wall-second on 2.0 cores -> 50.0%.
        files[CGROUP_V2_CPU_STAT_FILE] = "usage_usec 6000000\n"
        assert get_cgroup_cpu_percent() == pytest.approx(50.0)


def test_cgroup_v1_cpu_percent(monkeypatch: pytest.MonkeyPatch):
    """cgroup v1 converts cpuacct.usage nanoseconds to microseconds."""
    monkeypatch.setattr(health, "_LAST_CGROUP_CPU_SAMPLE", None)
    timestamps = iter([100.0, 101.0])
    monkeypatch.setattr(
        health, "time", SimpleNamespace(time=lambda: next(timestamps))
    )
    files = {
        CGROUP_V1_CPU_CFS_QUOTA_US_FILE: "200000\n",
        CGROUP_V1_CPU_CFS_PERIOD_US_FILE: "100000\n",
        CGROUP_V1_CPU_USAGE_FILE: "5000000000\n",  # 5.0s in ns
    }
    exists_fn, open_fn = _mock_cgroup_files(files)
    with (
        patch("os.path.exists", side_effect=exists_fn),
        patch("builtins.open", side_effect=open_fn),
    ):
        assert _has_cgroup_cpu_limit() is True
        assert get_cgroup_cpu_percent() == 0.0
        # 1.0 CPU-second (1e9 ns) over 1.0 wall-second on 2.0 cores -> 50.0%.
        files[CGROUP_V1_CPU_USAGE_FILE] = "6000000000\n"
        assert get_cgroup_cpu_percent() == pytest.approx(50.0)


def test_cgroup_v1_cpu_unlimited_returns_none(
    monkeypatch: pytest.MonkeyPatch,
):
    """cgroup v1 with quota -1 has no CPU limit and returns None."""
    monkeypatch.setattr(health, "_LAST_CGROUP_CPU_SAMPLE", None)
    exists_fn, open_fn = _mock_cgroup_files(
        {
            CGROUP_V1_CPU_CFS_QUOTA_US_FILE: "-1\n",
            CGROUP_V1_CPU_CFS_PERIOD_US_FILE: "100000\n",
        }
    )
    with (
        patch("os.path.exists", side_effect=exists_fn),
        patch("builtins.open", side_effect=open_fn),
    ):
        assert _has_cgroup_cpu_limit() is False
        assert get_cgroup_cpu_percent() is None


@pytest.mark.parametrize(
    "cpu_max",
    ["100000 0\n", "100000 -100\n", "100000\n"],
)
def test_cgroup_v2_cpu_invalid_period_returns_none(
    monkeypatch: pytest.MonkeyPatch, cpu_max: str
):
    """Malformed or non-positive periods should not report a usable limit."""
    monkeypatch.setattr(health, "_LAST_CGROUP_CPU_SAMPLE", None)
    exists_fn, open_fn = _mock_cgroup_files(
        {
            CGROUP_V2_CPU_MAX_FILE: cpu_max,
            CGROUP_V2_CPU_STAT_FILE: "usage_usec 5000000\n",
        }
    )
    with (
        patch("os.path.exists", side_effect=exists_fn),
        patch("builtins.open", side_effect=open_fn),
    ):
        assert _get_cgroup_allocated_cores() is None
        assert _has_cgroup_cpu_limit() is False
        assert get_cgroup_cpu_percent() is None


def test_cgroup_v1_cpu_zero_period_returns_none(
    monkeypatch: pytest.MonkeyPatch,
):
    """cgroup v1 with non-positive period should not report a usable limit."""
    monkeypatch.setattr(health, "_LAST_CGROUP_CPU_SAMPLE", None)
    exists_fn, open_fn = _mock_cgroup_files(
        {
            CGROUP_V1_CPU_CFS_QUOTA_US_FILE: "100000\n",
            CGROUP_V1_CPU_CFS_PERIOD_US_FILE: "0\n",
            CGROUP_V1_CPU_USAGE_FILE: "5000000000\n",
        }
    )
    with (
        patch("os.path.exists", side_effect=exists_fn),
        patch("builtins.open", side_effect=open_fn),
    ):
        assert _get_cgroup_allocated_cores() is None
        assert _has_cgroup_cpu_limit() is False
        assert get_cgroup_cpu_percent() is None
