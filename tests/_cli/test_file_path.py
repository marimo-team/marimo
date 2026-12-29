# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import tempfile
import urllib.error
from pathlib import Path
from textwrap import dedent
from unittest.mock import Mock, patch

import click
import pytest

from marimo._cli.files.file_path import (
    FileContentReader,
    GenericURLReader,
    GistSourceReader,
    GitHubIssueReader,
    GitHubSourceReader,
    LocalFileReader,
    StaticNotebookReader,
    _create_tmp_file_from_content,
    get_gist_src_url,
    get_github_src_url,
    is_gist_src,
    is_github_src,
    validate_name,
)
from marimo._output.utils import uri_encode_component
from marimo._utils.requests import Response
from tests.mocks import EDGE_CASE_FILENAMES

temp_dir = tempfile.TemporaryDirectory()


def test_validate_name_with_python_file() -> None:
    full_path = __file__
    assert validate_name(
        full_path, allow_new_file=False, allow_directory=False
    )[0].endswith("test_file_path.py")


def test_validate_name_with_non_python_file() -> None:
    with pytest.raises(click.ClickException):
        validate_name(
            "example.txt", allow_new_file=False, allow_directory=False
        )
    with pytest.raises(click.ClickException):
        validate_name(
            "example.txt", allow_new_file=True, allow_directory=False
        )


def test_validate_name_with_nonexistent_file() -> None:
    with pytest.raises(click.ClickException):
        validate_name(
            "nonexistent.py", allow_new_file=False, allow_directory=False
        )
    assert (
        "nonexistent.py"
        == validate_name(
            "nonexistent.py", allow_new_file=True, allow_directory=False
        )[0]
    )


def test_validate_name_with_directory_false() -> None:
    with pytest.raises(click.ClickException):
        validate_name(".", allow_new_file=False, allow_directory=False)
    with pytest.raises(click.ClickException):
        validate_name(".", allow_new_file=True, allow_directory=False)


def test_validate_name_with_directory_true() -> None:
    assert (
        "."
        == validate_name(".", allow_new_file=False, allow_directory=True)[0]
    )
    assert (
        "." == validate_name(".", allow_new_file=True, allow_directory=True)[0]
    )


def test_github_issue_reader() -> None:
    reader = GitHubIssueReader()
    valid_url = "https://github.com/marimo-team/marimo/issues/1"
    invalid_url = "https://github.com/marimo-team/marimo/pull/1"

    assert reader.can_read(valid_url) is True
    assert reader.can_read(invalid_url) is False

    with patch("marimo._utils.requests.get") as mock_get:
        mock_get.return_value = Response(
            200,
            b'{"body": "Some content.```python\\nprint(\'Hello, world!\')```"}',
            {},
        )

        content, filename = reader.read(valid_url)
        assert content.strip() == "print('Hello, world!')"
        assert filename == "issue_1.py"


def test_is_github_src_with_valid_url() -> None:
    valid_url = "https://github.com/marimo-team/marimo/blob/main/example.py"
    assert is_github_src(valid_url, ext=".py") is True

    invalid_url = "https://github.com/marimo-team/marimo/blob/main/example.txt"
    assert is_github_src(invalid_url, ext=".py") is False


@pytest.mark.parametrize(
    ("url", "raw_path"),
    [
        ("github.com/org/repo/raw/main/nb.py", "org/repo/main/nb.py"),
        ("github.com/org/repo/blob/main/nb.py", "org/repo/main/nb.py"),
        (
            "raw.githubusercontent.com/org/repo/main/nb.py?token=test",
            "org/repo/main/nb.py?token=test",
        ),
        (
            "raw.githubusercontent.com/org/repo/main/blob/nb.py",
            "org/repo/main/blob/nb.py",
        ),
        (
            "github.com/blob/raw/blob/main/raw/nb.py",
            "blob/raw/main/raw/nb.py",
        ),
    ],
)
def test_get_github_src_url(url: str, raw_path: str) -> None:
    assert get_github_src_url(f"https://{url}") == (
        f"https://raw.githubusercontent.com/{raw_path}"
    )


def test_github_source_reader() -> None:
    reader = GitHubSourceReader()
    valid_url = "https://github.com/marimo-team/marimo/blob/main/example.py"
    invalid_url = "https://github.com/marimo-team/marimo/blob/main/example.txt"

    assert reader.can_read(valid_url) is True
    assert reader.can_read(invalid_url) is False

    with patch("marimo._utils.requests.get") as mock_get:
        mock_get.return_value = Response(
            200,
            b"print('Hello, world!')",
            {},
        )

        content, filename = reader.read(valid_url + "?token=test#L1")
        assert mock_get.call_args.args[0] == (
            "https://raw.githubusercontent.com/marimo-team/marimo/main/example.py?token=test"
        )
        assert content == "print('Hello, world!')"
        assert filename == "example.py"


def test_local_file_reader(tmp_path: Path) -> None:
    reader = LocalFileReader()
    local_file = tmp_path / "local_file.py"
    local_file.write_text("print('Hello, world!')")
    assert reader.can_read(str(local_file)) is True
    assert reader.can_read("https://example.com/file.py") is False

    content, filename = reader.read(str(local_file))
    assert content == "print('Hello, world!')"
    assert filename == "local_file.py"


def test_generic_url_reader() -> None:
    reader = GenericURLReader()
    assert reader.can_read("https://example.com/file.py") is True
    assert reader.can_read("local_file.py") is False

    with patch("marimo._utils.requests.get") as mock_get:
        mock_get.return_value = Response(
            200,
            b"print('Hello, world!')",
            {},
        )

        content, filename = reader.read("https://example.com/file.py")
        assert content == "print('Hello, world!')"
        assert filename == "file.py"


def test_file_content_reader() -> None:
    reader = FileContentReader()

    with (
        patch.object(LocalFileReader, "read") as mock_local_read,
        patch.object(GitHubIssueReader, "read") as mock_github_issue_read,
        patch.object(GitHubSourceReader, "read") as mock_github_source_read,
        patch.object(GistSourceReader, "read") as mock_gist_source_read,
        patch.object(GenericURLReader, "read") as mock_generic_url_read,
    ):
        mock_local_read.return_value = ("local content", "local.py")
        mock_github_issue_read.return_value = ("issue content", "issue.py")
        mock_github_source_read.return_value = ("github content", "github.py")
        mock_gist_source_read.return_value = ("gist content", "gist.py")
        mock_generic_url_read.return_value = ("url content", "url.py")

        assert reader.read_file("local.py") == ("local content", "local.py")
        assert reader.read_file(
            "https://github.com/marimo-team/marimo/issues/1"
        ) == ("issue content", "issue.py")
        assert reader.read_file(
            "https://github.com/marimo-team/marimo/blob/main/example.py"
        ) == ("github content", "github.py")
        assert reader.read_file(
            "https://gist.github.com/marimo-team/gist_id/example.py"
        ) == ("gist content", "gist.py")
        assert reader.read_file("https://example.com/file.py") == (
            "url content",
            "url.py",
        )

    with pytest.raises((FileNotFoundError, OSError)):
        reader.read_file("invalid://example.com")


def test_find_python_code_in_github_issue_multiple_codes() -> None:
    body = """
    some text.
    ```python
    print("First block of Python code")
    ```
    some more text.
    ```python
    print("Second block of Python code")
    ```
    """
    expected = '\n    print("First block of Python code")\n    '
    actual = GitHubIssueReader._find_python_code_in_github_issue(body)
    assert actual == expected

    body = """
    some text without any code blocks.
    """
    try:
        GitHubIssueReader._find_python_code_in_github_issue(body)
        raise AssertionError("Expected a ValueError")
    except ValueError:
        # ValueError if there are no code blocks
        pass

    body = """
    some text.
    ```python
    print("Only one block of Python code")
    ```
    """
    expected = '\n    print("Only one block of Python code")\n    '
    actual = GitHubIssueReader._find_python_code_in_github_issue(body)
    assert actual == expected


@pytest.mark.parametrize("code", ['\r\nprint("```")\r\n', '\r\nx = """\r\n'])
def test_github_issue_ignores_following_log(code: str) -> None:
    body = f"```python{code}```  \r\nError:\r\n```text\r\nTraceback\r\n```"

    assert GitHubIssueReader._find_python_code_in_github_issue(body) == code


@pytest.mark.parametrize("fence", ["```", "````"])
def test_github_issue_preserves_fences_in_markdown_cell(fence: str) -> None:
    code = '\nmo.md("""\n```python\nx = 1\n```\n""")\n'
    body = f"{fence}python{code}{fence}\n\n```sh\nmarimo edit\n```"

    assert GitHubIssueReader._find_python_code_in_github_issue(body) == code


@pytest.mark.parametrize(
    "statement", ['print("```")', 'mo.md("""\n```python\nx = 1\n```\n""")']
)
def test_github_issue_indented_fence_after_python_suite(
    statement: str,
) -> None:
    code = f"\nif True:\n    {statement}\n  "
    body = f"```python{code}```"

    assert GitHubIssueReader._find_python_code_in_github_issue(body) == code


@pytest.mark.parametrize(
    ("body_prefix", "code"),
    [
        ("", '\nmo.md("""\n```sh\nls\n```\n""")\nx =\n'),
        ("", '\nmo.md("""\n```sh\nls\n```\n""")\nx = """\n'),
        ("", '\nmo.md(f"""\n```sh\nls\n```\n""")\nx = """\n'),
        ("- Example:\n  ", '\n  mo.md("""\n  ```sh\n  ls\n  ```\n  """)\n  '),
    ],
)
def test_github_issue_preserves_markdown_without_parsing_python(
    body_prefix: str, code: str
) -> None:
    body = f"{body_prefix}```python{code}```"

    assert GitHubIssueReader._find_python_code_in_github_issue(body) == code


@pytest.mark.parametrize("line", ['x = """', 'x = f"""'])
def test_github_issue_ignores_traceback_repeating_unclosed_string(
    line: str,
) -> None:
    code = f"\n{line}\n"
    body = f"""```python{code}```
```python
  File "example.py", line 2
    {line}
        ^
SyntaxError: unterminated triple-quoted string literal (detected at line 2)
```"""

    assert GitHubIssueReader._find_python_code_in_github_issue(body) == code


def test_validate_name_with_invalid_extension():
    with pytest.raises(click.ClickException):
        validate_name(
            "file.invalid", allow_new_file=True, allow_directory=False
        )


def test_validate_name_with_markdown_file():
    assert (
        validate_name("file.md", allow_new_file=True, allow_directory=False)[0]
        == "file.md"
    )


def test_validate_name_with_markdown_file_remote() -> None:
    markdown_tutorial = "https://github.com/marimo-team/marimo/blob/main/marimo/_tutorials/markdown_format.md"
    with patch("marimo._utils.requests.get") as mock_get:
        mock_get.return_value = Response(
            200,
            b"# Markdown tutorial\n",
            {},
        )
        assert validate_name(
            markdown_tutorial, allow_new_file=True, allow_directory=False
        )[0].endswith("markdown_format.md")


def test_validate_name_with_jupyter_notebook():
    with pytest.raises(click.ClickException) as excinfo:
        validate_name(
            "notebook.ipynb", allow_new_file=True, allow_directory=False
        )
    assert "Convert notebook.ipynb to a marimo notebook" in str(excinfo.value)


def test_generic_url_reader_with_query_params():
    reader = GenericURLReader()
    url = "https://example.com/file.py?param=value"
    assert reader.can_read(url) is True
    with patch("marimo._utils.requests.get") as mock_get:
        mock_get.return_value = Response(
            200,
            b"print('Hello, world!')",
            {},
        )
        content, filename = reader.read(url)
        assert content == "print('Hello, world!')"
        assert filename == "file.py"


def test_static_notebook_reader_url_formats():
    reader = StaticNotebookReader()
    urls = [
        "https://static.marimo.app/static/example",
        "https://static.marimo.app/static/example/",
        "https://static.marimo.app/static/example.html",
    ]
    for url in urls:
        with patch.object(
            StaticNotebookReader, "_is_static_marimo_notebook_url"
        ) as mock_is_static:
            mock_is_static.return_value = (
                True,
                "<marimo-code hidden=''>print('Hello')</marimo-code><marimo-filename hidden=''>test.py</marimo-filename>",
            )
            assert reader.can_read(url) is True
            content, filename = reader.read(url)
            assert content == "print('Hello')"
            assert filename == "test.py"


def test_github_issue_reader_nonexistent_issue():
    reader = GitHubIssueReader()
    url = "https://github.com/marimo-team/marimo/issues/999999"
    with patch("marimo._utils.requests.get") as mock_get:
        mock_get.side_effect = urllib.error.HTTPError(
            url,
            404,
            "Not Found",
            {},  # ignore
            None,
        )
        with pytest.raises(urllib.error.HTTPError):
            reader.read(url)


def test_github_source_reader_different_extensions():
    reader = GitHubSourceReader()
    urls = [
        "https://github.com/marimo-team/marimo/blob/main/example.py",
        "https://github.com/marimo-team/marimo/blob/main/README.md",
    ]
    for url in urls:
        assert reader.can_read(url) is True
        with patch("marimo._utils.requests.get") as mock_get:
            mock_get.return_value = Response(
                200,
                b"content",
                {},
            )
            content, filename = reader.read(url)
            assert content == "content"
            assert filename in ["example.py", "README.md"]


def test_local_file_reader_with_spaces(tmp_path: Path):
    reader = LocalFileReader()
    filename = "file with spaces.py"
    file_path = tmp_path / filename
    file_path.write_text("print('Hello, world!')")

    assert reader.can_read(str(file_path)) is True

    content, read_filename = reader.read(str(file_path))
    assert content == "print('Hello, world!')"
    assert read_filename == filename


def test_validate_name_with_relative_and_absolute_paths():
    cwd = Path.cwd()
    rel_file = cwd / "temp_relative_file.py"
    abs_file = cwd / "temp_absolute_file.py"
    try:
        # Create relative path
        rel_file.touch()
        relative_path = str(rel_file.relative_to(cwd))

        # Create absolute path
        abs_file.touch()
        absolute_path = str(abs_file)

        assert (
            validate_name(
                relative_path, allow_new_file=False, allow_directory=False
            )[0]
            == relative_path
        )
        assert (
            validate_name(
                absolute_path, allow_new_file=False, allow_directory=False
            )[0]
            == absolute_path
        )
    finally:
        Path.unlink(rel_file)
        Path.unlink(abs_file)


@pytest.mark.parametrize(
    "filename",
    EDGE_CASE_FILENAMES,
)
def test_validate_name_with_edge_case_filenames(tmp_path: Path, filename: str):
    """Test file path validation with unicode, spaces, and special characters."""
    file_path = tmp_path / filename
    file_path.write_text("# test content")

    # Should validate existing files correctly
    result_path, temp_dir = validate_name(
        str(file_path), allow_new_file=False, allow_directory=False
    )
    assert result_path == str(file_path)
    assert temp_dir is None  # Local file, no temp dir needed

    # Should allow new files with problematic names
    new_filename = f"new_{filename}"
    new_path = tmp_path / new_filename
    result_path, temp_dir = validate_name(
        str(new_path), allow_new_file=True, allow_directory=False
    )
    assert result_path == str(new_path)
    assert temp_dir is None


@pytest.mark.parametrize(
    "filename",
    EDGE_CASE_FILENAMES,
)
def test_local_file_reader_with_edge_case_filenames(
    tmp_path: Path, filename: str
):
    """Test LocalFileReader with unicode and spaces in filenames."""
    reader = LocalFileReader()
    file_path = tmp_path / filename
    test_content = f"# Test content for {filename}\nprint('hello')"
    file_path.write_text(test_content, encoding="utf-8")

    assert reader.can_read(str(file_path)) is True

    content, read_filename = reader.read(str(file_path))
    assert content == test_content
    assert read_filename == filename


@pytest.mark.parametrize(
    ("url", "expected_filename"),
    [
        (
            f"https://example.com/{uri_encode_component(name)}",
            uri_encode_component(name),
        )
        for name in EDGE_CASE_FILENAMES
    ],
)
def test_generic_url_reader_with_edge_case_filenames(
    url: str, expected_filename: str
):
    """Test GenericURLReader with unicode and spaces in URLs."""
    reader = GenericURLReader()
    assert reader.can_read(url) is True

    with patch("marimo._utils.requests.get") as mock_get:
        mock_get.return_value = Response(
            200,
            b"print('Hello, world!')",
            {},
        )
        content, filename = reader.read(url)
        assert content == "print('Hello, world!')"
        assert filename == expected_filename


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://gist.github.com/user/12345", True),
        ("https://gist.githubusercontent.com/user/123/raw/file.py", True),
        ("https://github.com/marimo-team/marimo", False),
    ],
)
def test_is_gist_src(url: str, expected: bool) -> None:
    assert is_gist_src(url) == expected


def test_get_gist_src_url_success():
    mock_response = Mock()
    mock_response.json.return_value = {
        "files": {
            "config.txt": {
                "filename": "config.txt",
                "raw_url": "https://gist.githubusercontent.com/user/id/raw/rev/config.txt",
            },
            "notebook.py": {
                "filename": "notebook.py",
                "raw_url": "https://gist.githubusercontent.com/user/id/raw/rev/notebook.py",
            },
        }
    }
    mock_response.raise_for_status = Mock()

    with patch("marimo._utils.requests.get", return_value=mock_response):
        url = "https://gist.github.com/user/id"
        expected_raw_url = (
            "https://gist.githubusercontent.com/user/id/raw/rev/notebook.py"
        )
        assert get_gist_src_url(url) == expected_raw_url


def test_get_gist_src_url_without_user():
    raw_url = "https://gist.githubusercontent.com/user/id/raw/rev/notebook.py"
    mock_response = Mock()
    mock_response.json.return_value = {
        "files": {"notebook.py": {"raw_url": raw_url}}
    }
    mock_response.raise_for_status = Mock()

    with patch(
        "marimo._utils.requests.get", return_value=mock_response
    ) as mock_get:
        assert get_gist_src_url("https://gist.github.com/12345") == raw_url
    assert mock_get.call_args.args[0] == "https://api.github.com/gists/12345"


def test_get_gist_src_url_no_files_found():
    mock_response = Mock()
    mock_response.json.return_value = {"files": {}}
    mock_response.raise_for_status = Mock()

    with patch("marimo._utils.requests.get", return_value=mock_response):
        with pytest.raises(ValueError, match="No files found in the Gist"):
            get_gist_src_url("https://gist.github.com/user/id")


def test_get_gist_src_url_no_matching_files():
    mock_response = Mock()
    mock_response.json.return_value = {
        "files": {
            "config.txt": {
                "filename": "config.txt",
                "raw_url": "https://gist.githubusercontent.com/user/id/raw/rev/config.txt",
            }
        }
    }
    mock_response.raise_for_status = Mock()

    with patch("marimo._utils.requests.get", return_value=mock_response):
        with pytest.raises(
            ValueError, match="No python or markdown files found in the Gist"
        ):
            get_gist_src_url("https://gist.github.com/user/id")


def test_gist_source_reader() -> None:
    reader = GistSourceReader()
    valid_url = "https://gist.github.com/user/12345"
    invalid_url = "https://github.com/marimo-team/marimo"

    assert reader.can_read(valid_url) is True
    assert reader.can_read(invalid_url) is False

    expected_raw_url = (
        "https://gist.githubusercontent.com/user/id/raw/rev/notebook.py"
    )
    expected_content = "print('Hello from Gist')"

    mock_api_response = Mock()
    mock_api_response.json.return_value = {
        "files": {
            "notebook.py": {
                "filename": "notebook.py",
                "raw_url": expected_raw_url,
            },
        }
    }
    mock_api_response.raise_for_status = Mock()

    mock_content_response = Response(
        200,
        expected_content.encode("utf-8"),
        {},
    )

    with patch("marimo._utils.requests.get") as mock_get:
        mock_get.side_effect = [mock_api_response, mock_content_response]

        content, filename = reader.read(valid_url)
        assert content == expected_content
        assert filename == "notebook.py"

        # Verify that requests.get was called with the correct URLs
        # First call is to the gist API
        # Second call is to the raw content URL
        assert mock_get.call_count == 2
        api_call_args, _ = mock_get.call_args_list[0]
        assert "https://api.github.com/gists/12345" in api_call_args[0]
        content_call_args, _ = mock_get.call_args_list[1]
        assert content_call_args[0] == expected_raw_url


@pytest.mark.parametrize("infer_suffix", [False, True])
@pytest.mark.parametrize(
    "entry", ["file", "directory", "symlink", "dangling-symlink", "hardlink"]
)
@pytest.mark.parametrize("filename", ["notebook.py", "../notebook.py"])
def test_temporary_filename_already_exists(
    tmp_path: Path, infer_suffix: bool, entry: str, filename: str
) -> None:
    original = tmp_path / "original.py"
    original.write_text("original", encoding="utf-8")
    missing = tmp_path / "missing.py"
    temp_directory = tempfile.TemporaryDirectory(dir=tmp_path)
    with temp_directory as directory:
        destination = Path(directory) / "notebook.py"
        if entry == "file":
            destination.write_text("original", encoding="utf-8")
        elif entry == "directory":
            destination.mkdir()
        elif entry == "symlink":
            destination.symlink_to(original)
        elif entry == "dangling-symlink":
            destination.symlink_to(missing)
        else:
            destination.hardlink_to(original)

        with pytest.raises(click.ClickException, match="already exists"):
            _create_tmp_file_from_content(
                "new content",
                filename,
                temp_directory,
                infer_suffix=infer_suffix,
            )

        assert original.read_text(encoding="utf-8") == "original"
        assert not missing.exists()
        if entry in ("file", "symlink", "hardlink"):
            assert destination.read_text(encoding="utf-8") == "original"
        elif entry == "directory":
            assert destination.is_dir()
        else:
            assert destination.is_symlink()


@pytest.mark.parametrize(
    ("name", "content", "expected"),
    [
        ("example", "print('hello')", "example.py"),
        ("example.txt", "__generated_with = '0.1.0'", "example.py"),
        ("example.txt", "marimo-version: 0.1.0", "example.md"),
        ("example.txt", "__generated_with marimo-version", "example.py"),
        ("example.py", "marimo-version: 0.1.0", "example.py"),
        ("example.md", "__generated_with = '0.1.0'", "example.md"),
        ("example.qmd", "print('hello')", "example.qmd"),
        ("", "marimo-version: 0.1.0", "notebook.md"),
        ("file:name", "marimo-version: 0.1.0", "notebook.md"),
        ("../example.md", "marimo-version: 0.1.0", "notebook.md"),
        ("", "__generated_with marimo-version", "notebook.py"),
        ("file:name", "print('hello')", "notebook.py"),
        pytest.param(
            "a" * 252,
            "print('hello')",
            "a" * 252 + ".py",
            id="suffix-at-limit",
        ),
        pytest.param(
            "a" * 255, "print('hello')", "notebook.py", id="suffix-over-limit"
        ),
        pytest.param(
            "a" * 253 + ".x",
            "marimo-version: 0.1.0",
            "notebook.md",
            id="replacement-suffix-over-limit",
        ),
        pytest.param(
            "é" * 127,
            "marimo-version: 0.1.0",
            "notebook.md",
            id="unicode-suffix-over-limit",
        ),
        pytest.param(
            "a" * 256,
            "marimo-version: 0.1.0",
            "notebook.md",
            id="long-markdown-name",
        ),
    ],
)
def test_temporary_filename_suffix(
    name: str, content: str, expected: str
) -> None:
    temp_directory = tempfile.TemporaryDirectory()
    with temp_directory as directory:
        result = _create_tmp_file_from_content(
            content, name, temp_directory, infer_suffix=True
        )
        assert Path(result) == Path(directory) / expected
        assert Path(result).read_text(encoding="utf-8") == content
        with pytest.raises(click.ClickException, match="already exists"):
            _create_tmp_file_from_content(
                content + "\nnew content",
                name,
                temp_directory,
                infer_suffix=True,
            )
        assert Path(result).read_text(encoding="utf-8") == content


def test_temporary_filename_created_before_open() -> None:
    temp_directory = tempfile.TemporaryDirectory()
    with temp_directory as directory:
        destination = Path(directory) / "notebook.py"

        def create_file(path: Path) -> bool:
            path.write_text("original", encoding="utf-8")
            return False

        with (
            patch("marimo._cli.files.file_path.os.path.lexists", create_file),
            pytest.raises(click.ClickException, match="already exists"),
        ):
            _create_tmp_file_from_content(
                "new content", "notebook.py", temp_directory
            )
        assert destination.read_text(encoding="utf-8") == "original"


class TestStaticNotebooks:
    VALID_HTML_CONTENT = dedent("""\
        <html>
            <marimo-code hidden=''>
                import marimo as mo
            </marimo-code>
        </html>""")
    VALID_HTML_CONTENT_WITH_FILENAME = dedent("""\
        <html>
            <marimo-code hidden=''>
                import marimo as mo
            </marimo-code>
            <marimo-filename hidden=''>
                custom.py
            </marimo-filename>
        </html>""")
    INVALID_HTML_CONTENT = """<html><body>no code</body></html>"""
    PYTHON_CODE = "import marimo as mo"

    @pytest.mark.parametrize("remote", [False, True], ids=["local", "remote"])
    @pytest.mark.parametrize(
        ("filename", "expected"),
        [
            (name, name)
            for name in [
                "custom.py",
                "custom.md",
                "custom.qmd",
                "test file.py",
                " café 测试 🚀.py",
                ".notebook.py",
                "a..b.py",
                "CONSOLE.py",
                "COM10.py",
                "%2e%2e%2fexample.py",
            ]
        ]
        + [
            (name, "notebook.py")
            for name in [
                None,
                "",
                " ",
                ".",
                "..",
                "...",
                "./custom.py",
                "../existing.py",
                "../../existing.py",
                "folder/../existing.py",
                "folder/custom.py",
                "folder//custom.py",
                "custom.py/",
                "/existing.py",
                "//server/share/custom.py",
                r"..\existing.py",
                r"folder\custom.py",
                r"folder/..\existing.py",
                r"\existing.py",
                r"C:\existing.py",
                "C:/existing.py",
                "C:existing.py",
                r"\\server\share\custom.py",
                r"\\?\C:\existing.py",
                r"\\.\NUL",
                "custom.py:stream",
                "custom.py.",
                "custom.py ",
                "custom?.py",
                "custom*.py",
                "custom|name.py",
                'custom"name.py',
                "custom<name>.py",
                "NUL",
                "nul.py",
                "CON.py",
                "PRN.md",
                "AUX.qmd",
                "CONIN$.py",
                "CONOUT$.py",
                "COM1.py",
                "LPT9.py",
                "COM¹.py",
                "LPT².py",
                "NUL .py",
                "a" * 256 + ".py",
                "é" * 128 + ".py",
                *[
                    f"custom{chr(char)}.py"
                    for char in [0, 1, 9, 10, 13, 31, 127, 159]
                ],
            ]
        ],
    )
    def test_imported_filename(
        self, tmp_path: Path, remote: bool, filename: str | None, expected: str
    ) -> None:
        existing = tmp_path / "existing.py"
        existing.write_text("original", encoding="utf-8")
        if filename is None:
            filename = str(existing)
        html = (
            f"<marimo-code hidden>{uri_encode_component(self.PYTHON_CODE)}</marimo-code>"
            f"<marimo-filename hidden>{uri_encode_component(filename)}</marimo-filename>"
        )
        source = tmp_path / "source.html"
        source.write_text(html, encoding="utf-8")
        temp_directory = tempfile.TemporaryDirectory(dir=tmp_path)
        with (
            temp_directory as directory,
            patch(
                "marimo._cli.files.file_path.TemporaryDirectory",
                return_value=temp_directory,
            ),
            patch("marimo._utils.requests.get") as mock_get,
        ):
            mock_get.return_value = Response(200, html.encode("utf-8"), {})
            path, _ = validate_name(
                "https://example.com/source.html" if remote else str(source),
                allow_new_file=False,
                allow_directory=False,
            )
            assert Path(path) == Path(directory) / expected
            assert Path(path).read_text(encoding="utf-8") == self.PYTHON_CODE
            assert existing.read_text(encoding="utf-8") == "original"

    @patch("marimo._utils.requests.get")
    @patch("marimo._cli.files.file_path.Path.read_text")
    def test_static_notebook_reader(self, mock_read_text, mock_get):
        reader = StaticNotebookReader()
        default_filename = reader.DEFAULT_FILENAME

        # Test local file
        mock_read_text.return_value = self.VALID_HTML_CONTENT_WITH_FILENAME
        assert reader.can_read("test.html") is True
        content, filename = reader.read("test.html")
        assert content == self.PYTHON_CODE
        assert filename == "custom.py"

        # Test local file, invalid content
        mock_read_text.return_value = self.INVALID_HTML_CONTENT
        assert reader.can_read("test.html") is False

        # Test remote file
        mock_get.return_value = Response(
            200, self.VALID_HTML_CONTENT.encode("utf-8"), {}
        )
        assert reader.can_read("http://example.com/notebook.html") is True
        content, filename = reader.read("http://example.com/notebook.html")
        assert content == self.PYTHON_CODE
        assert filename == default_filename

        # Test remote file, invalid content
        mock_get.return_value = Response(
            200, self.INVALID_HTML_CONTENT.encode("utf-8"), {}
        )
        assert reader.can_read("http://example.com/notebook.html") is False

        # Test non-html URL that is a static notebook
        mock_get.return_value = Response(
            200, self.VALID_HTML_CONTENT.encode("utf-8"), {}
        )
        assert reader.can_read("https://static.marimo.app/static/foo") is True
        content, filename = reader.read("https://static.marimo.app/static/foo")
        assert content == self.PYTHON_CODE
        assert filename == default_filename

    def test_validate_local_static_notebook(self, tmp_path):
        with patch(
            "marimo._cli.files.file_path.Path.read_text"
        ) as mock_read_text:
            mock_read_text.return_value = self.VALID_HTML_CONTENT_WITH_FILENAME
            html_file = tmp_path / "notebook.html"
            html_file.touch()

            path, temp_dir_obj = validate_name(
                str(html_file), allow_new_file=False, allow_directory=False
            )

        assert temp_dir_obj is not None
        assert Path(path).name == "custom.py"
        assert Path(path).read_text() == self.PYTHON_CODE
        temp_dir_obj.cleanup()

    @patch("marimo._cli.files.file_path.Path.read_text")
    def test_validate_local_html_not_notebook(self, mock_read_text, tmp_path):
        mock_read_text.return_value = self.INVALID_HTML_CONTENT
        html_file = tmp_path / "notebook.html"
        html_file.touch()

        with pytest.raises(click.ClickException) as excinfo:
            validate_name(
                str(html_file), allow_new_file=False, allow_directory=False
            )
        assert "Invalid HTML file" in str(excinfo.value)

    @patch("marimo._utils.requests.get")
    def test_validate_remote_static_notebook(self, mock_get):
        mock_response = Response(
            200, self.VALID_HTML_CONTENT.encode("utf-8"), {}
        )
        mock_get.return_value = mock_response

        path, temp_dir_obj = validate_name(
            "https://example.com/notebook.html",
            allow_new_file=False,
            allow_directory=False,
        )
        assert temp_dir_obj is not None
        assert Path(path).name == StaticNotebookReader().DEFAULT_FILENAME
        assert Path(path).read_text() == self.PYTHON_CODE
        temp_dir_obj.cleanup()

    @patch("marimo._utils.requests.get")
    def test_validate_remote_static_marimo_url(self, mock_get):
        mock_response = Response(
            200, self.VALID_HTML_CONTENT.encode("utf-8"), {}
        )
        mock_get.return_value = mock_response

        path, temp_dir_obj = validate_name(
            "https://static.marimo.app/static/123",
            allow_new_file=False,
            allow_directory=False,
        )
        assert temp_dir_obj is not None
        assert Path(path).name == StaticNotebookReader().DEFAULT_FILENAME
        assert Path(path).read_text() == self.PYTHON_CODE
        temp_dir_obj.cleanup()
