"""P1-7: rows that would store the same weights twice."""

from app.overlap import find_groups, pair_key


def _row(item_id, name, src, method="hf_snapshot", include=None, exclude=None, gb=10.0, family="thing", **extra):
    return {
        "id": item_id,
        "name": name,
        "src": src,
        "method": method,
        "include": include or [],
        "exclude": exclude or [],
        "gb": gb,
        "category": "open_weight_model",
        "model_family": family,
        **extra,
    }


def test_two_rows_with_the_same_src_are_duplicates():
    groups = find_groups([_row("c1", "Thing 8B", "org/thing", custom=True), _row("c2", "Thing 8B copy", "org/thing", custom=True)])
    assert [group["kind"] for group in groups] == ["duplicate"]
    assert groups[0]["extra_gb"] == 10.0


def test_snapshot_holds_a_file_row_of_the_same_repo():
    groups = find_groups([
        _row("a", "Thing 8B", "org/thing", gb=30),
        _row("b", "Thing 8B Q4_K_M GGUF", "org/thing", method="hf_files", include=["thing-Q4_K_M.gguf"], gb=5),
    ])
    assert groups[0]["kind"] == "overlap" and "already holds" in groups[0]["reason"]


def test_excluded_files_are_not_an_overlap():
    groups = find_groups([
        _row("a", "Thing 8B (safetensors)", "org/thing", method="hf_files", exclude=["*.gguf"], gb=30),
        _row("b", "Thing 8B Q4_K_M GGUF", "org/thing", method="hf_files", include=["gguf/thing-Q4_K_M.gguf"], gb=5),
    ])
    assert [group["kind"] for group in groups] == ["related"]


def test_safetensors_and_q4_of_the_same_family_are_related_not_duplicate():
    groups = find_groups([
        _row("full", "Thing 8B (BF16 safetensors)", "org/thing", gb=16),
        _row("q4", "Thing 8B Q4_K_M GGUF", "other/thing-gguf", method="hf_files", include=["*Q4_K_M*"], gb=5),
    ])
    assert len(groups) == 1
    assert groups[0]["kind"] == "related"
    assert "different format" in groups[0]["reason"]
    assert groups[0]["extra_gb"] == 0


def test_same_quant_from_two_repos_is_an_overlap():
    groups = find_groups([
        _row("one", "Thing 8B Q4_K_M GGUF", "a/thing-gguf", method="hf_files", include=["*Q4_K_M*"], gb=5.0),
        _row("two", "Thing 8B split Q4_K_M GGUF", "b/thing-gguf", method="hf_files", include=["*Q4_K_M-*"], gb=4.8),
    ])
    assert groups[0]["kind"] == "overlap"


def test_an_uncensored_build_is_not_a_copy():
    groups = find_groups([
        _row("plain", "Thing 8B Q4_K_M GGUF", "a/thing-gguf", method="hf_files", include=["*Q4_K_M*"], gb=5.0),
        _row("free", "Thing 8B abliterated Q4_K_M GGUF", "c/thing-abl", method="hf_files", include=["*Q4_K_M*"], gb=5.0, tags=["uncensored"]),
    ])
    assert groups == []


def test_dismissed_pairs_disappear():
    rows = [_row("c1", "Thing 8B", "org/thing"), _row("c2", "Thing 8B copy", "org/thing")]
    assert find_groups(rows, dismissed=[pair_key("c2", "c1")]) == []


def test_api_lists_and_dismisses_and_backup_round_trips(client):
    body = {"name": "Dup", "suite": 1, "method": "hf_snapshot", "src": "org/dup-model", "snapshot_bytes": 10}
    first = client.post("/api/custom", json=body).json()["item"]
    second = client.post("/api/custom", json=dict(body, name="Dup again", confirm_duplicate=True)).json()["item"]
    groups = client.get("/api/overlap").json()["groups"]
    pair = pair_key(first["id"], second["id"])
    assert any(group["pair"] == pair and group["kind"] == "duplicate" for group in groups)
    assert client.post("/api/overlap/dismiss", json={"a": first["id"], "b": second["id"]}).json()["dismissed"] is True
    assert not any(group["pair"] == pair for group in client.get("/api/overlap").json()["groups"])
    exported = client.get("/api/export").json()
    assert pair in exported["overlap_dismissed"]
    assert client.post("/api/overlap/dismiss", json={"a": first["id"], "b": second["id"], "restore": True}).json()["dismissed"] is False
    client.post("/api/import", json={"overlap_dismissed": exported["overlap_dismissed"]})
    assert not any(group["pair"] == pair for group in client.get("/api/overlap").json()["groups"])
    assert client.post("/api/overlap/dismiss", json={"a": "nope", "b": first["id"]}).status_code == 404
