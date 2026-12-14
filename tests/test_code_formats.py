"""More file kinds that can run code: NumPy object arrays, joblib and dill, Keras, and repo code."""

import json
import zipfile

from app.pickle_scan import scan_file, scan_path
from app.risk import format_of, is_remote_code_file, item_risk, matches, scan_formats

EVIL_PROTO0 = b"cos\nsystem\n(S'echo pwned'\ntR."


def _npy(descr: str, payload: bytes) -> bytes:
    header = "{'descr': " + descr + ", 'fortran_order': False, 'shape': (2,), }"
    header = header + " " * (63 - len(header) % 64) + "\n"
    return b"\x93NUMPY\x01\x00" + len(header).to_bytes(2, "little") + header.encode("latin-1") + payload


def test_new_pickle_and_code_formats_are_named():
    for name in ("a.joblib", "a.dill", "a.npy", "a.npz"):
        assert format_of(name) == "pickle"
    for name in ("m.keras", "m.h5", "m.hdf5"):
        assert format_of(name) == "keras"
    assert is_remote_code_file("modeling_custom.py") and is_remote_code_file("sub/configuration_x.py")
    assert not is_remote_code_file("setup.py") and not is_remote_code_file("modeling_notes.txt")


def test_a_numeric_npy_is_data_and_an_object_npy_is_scanned(tmp_path):
    plain = tmp_path / "plain.npy"
    plain.write_bytes(_npy("'<f4'", b"\x00" * 8))
    assert scan_file(plain)["verdict"] == "not_pickle"
    evil = tmp_path / "evil.npy"
    evil.write_bytes(_npy("'|O'", EVIL_PROTO0))
    assert scan_file(evil)["verdict"] == "dangerous"
    cut = tmp_path / "cut.npy"
    cut.write_bytes(b"\x93NUMPY\x01")
    assert scan_file(cut)["verdict"] == "error"


def test_an_npz_member_with_an_object_array_is_found(tmp_path):
    bundle = tmp_path / "arrays.npz"
    with zipfile.ZipFile(bundle, "w") as archive:
        archive.writestr("ok.npy", _npy("'<i8'", b"\x00" * 16))
        archive.writestr("bad.npy", _npy("'|O'", EVIL_PROTO0))
    assert scan_file(bundle)["verdict"] == "dangerous"
    clean = tmp_path / "clean.npz"
    with zipfile.ZipFile(clean, "w") as archive:
        archive.writestr("ok.npy", _npy("'<i8'", b"\x00" * 16))
    assert scan_file(clean)["verdict"] in {"not_pickle", "clean"}


def test_a_joblib_that_is_not_a_plain_pickle_is_not_cleared(tmp_path):
    packed = tmp_path / "model.joblib"
    packed.write_bytes(b"\x78\x9c" + b"\x00" * 30)  # a zlib-compressed joblib
    assert scan_file(packed)["verdict"] == "error"
    evil = tmp_path / "model.dill"
    evil.write_bytes(EVIL_PROTO0)
    assert scan_path(tmp_path)["verdict"] == "dangerous"


def test_repo_code_and_keras_files_get_labels(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "config.json").write_text(json.dumps({"auto_map": {"AutoModel": "modeling_x.Model"}}), encoding="utf-8")
    (repo / "model.safetensors").write_bytes(b"x")
    counts = scan_formats(repo)
    assert counts["remote_code"] == 1
    risk = item_risk({"id": "r"}, {"local_formats": counts})
    assert risk["remote_code"] and "remote_code" in risk["labels"]
    assert risk["formats"] == ["safetensors"]
    assert not matches(risk, "safe_formats")
    keras = item_risk({"id": "k"}, {"local_formats": {"keras": 1}})
    assert "keras_code" in keras["labels"] and not matches(keras, "safe_formats")
    plain = item_risk({"id": "p"}, {"local_formats": {"safetensors": 2, "other": 3}})
    assert matches(plain, "safe_formats") and not plain["remote_code"]
