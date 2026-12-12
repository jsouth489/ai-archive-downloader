import pytest

from app.commands import display_command
from app.downloaders import curl_argv, hf_argv, DownloadSpec
from app.paths import is_unc, join_path, resolve_under, sanitize_segment


def test_unc_join_keeps_spaces_and_rejects_traversal(tmp_path):
    base = r"\\GigaNAS\homes\jsouth489\AI Models"
    assert is_unc(base)
    target = join_path(base, "01-llms/Qwen4-35B-A3B")
    assert target == r"\\GigaNAS\homes\jsouth489\AI Models\01-llms\Qwen4-35B-A3B"
    with pytest.raises(ValueError):
        join_path(base, "01-llms/../../Windows/System32")
    with pytest.raises(ValueError):
        resolve_under(str(tmp_path), "../outside")
    assert sanitize_segment('bad:name*') == "bad-name-"


def test_display_commands_quote_the_archive_root():
    base = r"\\GigaNAS\homes\jsouth489\AI Models"
    hf = {
        "method": "hf_snapshot",
        "src": "Qwen/Qwen4-35B-A3B",
        "relpath": "01-llms/Qwen4-35B-A3B",
        "include": [],
        "exclude": [],
        "source_command": None,
    }
    text = display_command(hf, base)
    assert 'hf download Qwen/Qwen4-35B-A3B' in text
    assert r'"$AI\01-llms\Qwen4-35B-A3B"' in text
    assert base in text
    filtered = dict(hf, method="hf_files", include=["*Q4_K_M*", "mmproj*"], src="ggml-org/Qwen4-35B-A3B-GGUF")
    filtered_text = display_command(filtered, base)
    assert "--include '*Q4_K_M*'" in filtered_text
    git = {"method": "git", "src": "anomalyco/opencode", "relpath": "02-coding-security/opencode", "source_command": None}
    assert "https://github.com/anomalyco/opencode.git" in display_command(git, base)


def test_execution_argv_is_a_list_not_a_shell_string():
    spec = DownloadSpec(
        item_id="s01-001",
        method="hf_snapshot",
        dest=r"\\GigaNAS\homes\jsouth489\AI Models\01-llms\Qwen4-35B-A3B",
        is_file=False,
        label="Qwen",
        repo_id="Qwen/Qwen4-35B-A3B",
    )
    argv = hf_argv(spec)
    assert argv[:3] == ["hf", "download", "Qwen/Qwen4-35B-A3B"]
    assert argv[-2:] == ["--local-dir", spec.dest]
    http = DownloadSpec(
        item_id="x",
        method="http",
        dest=r"C:\AI\file.zip",
        is_file=True,
        label="file",
        url="https://example.com/file.zip",
    )
    curl = curl_argv(http, 2_000_000)
    assert "-C" in curl and "-" in curl
    assert "--limit-rate" in curl
