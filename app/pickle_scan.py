"""Static scan of pickle-format weights for code that would run when they are loaded.

Pickle files (.bin, .pt, .pth, .ckpt, .pkl) can import and call any Python function on
load. This module reads the pickle opcodes without ever unpickling, lists every import
the file asks for, and sorts each one into safe (tensor rebuilds, plain containers),
dangerous (os, subprocess, eval and the like) or unknown. It handles the PyTorch zip
format (every .pkl member inside the zip), the older PyTorch format (several pickles
in a row followed by raw tensor data) and plain pickles from protocol 0 to 5.

Large byte payloads are skipped with a seek, so a multi-gigabyte checkpoint is scanned
without being read into memory. The scan uses only the standard library.

    python -m app.pickle_scan /path/to/file-or-folder
"""

from __future__ import annotations

import codecs
import io
import json
import os
import pickletools
import sys
import time
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from app.risk import PICKLE_EXT, SKIP_DIRS, STRICT_PICKLE_EXT

VERDICT_ORDER = {"none": 0, "not_pickle": 1, "clean": 2, "error": 3, "suspicious": 4, "dangerous": 5}
MAX_FILES = 2_000
MAX_OPS = 20_000_000
MAX_SECONDS = 60.0
MAX_STRING = 1 << 20  # longer strings are skipped, not decoded
MAX_PICKLES_PER_FILE = 16

STRING_OPS = frozenset({"SHORT_BINUNICODE", "BINUNICODE", "BINUNICODE8", "UNICODE", "STRING", "BINSTRING", "SHORT_BINSTRING"})
MEMO_PUT = frozenset({"PUT", "BINPUT", "LONG_BINPUT"})
MEMO_GET = frozenset({"GET", "BINGET", "LONG_BINGET"})

# Whole modules that have no business inside model weights.
DANGEROUS_MODULES = frozenset({
    "os", "posix", "nt", "subprocess", "sys", "socket", "shutil", "runpy", "pty", "webbrowser", "importlib",
    "pickle", "_pickle", "cPickle", "dill", "code", "codeop", "commands", "requests", "httpx", "urllib", "urllib2",
    "urllib3", "http", "ftplib", "smtplib", "telnetlib", "ctypes", "cffi", "multiprocessing", "threading", "_thread",
    "signal", "asyncio", "aiohttp", "pip", "setuptools", "distutils", "pydoc", "platform", "tempfile", "glob",
    "marshal", "types", "inspect", "bdb", "pdb", "timeit", "trace", "profile", "cProfile", "sqlite3", "zipimport",
})
DANGEROUS_NAMES = frozenset({
    ("builtins", "eval"), ("builtins", "exec"), ("builtins", "execfile"), ("builtins", "compile"), ("builtins", "open"),
    ("builtins", "__import__"), ("builtins", "getattr"), ("builtins", "setattr"), ("builtins", "delattr"),
    ("builtins", "globals"), ("builtins", "locals"), ("builtins", "vars"), ("builtins", "input"), ("builtins", "breakpoint"),
    ("builtins", "apply"), ("builtins", "memoryview"), ("operator", "attrgetter"), ("operator", "methodcaller"),
    ("operator", "itemgetter"), ("functools", "reduce"), ("torch", "load"), ("torch.serialization", "load"),
    ("numpy", "load"), ("numpy.lib.npyio", "load"), ("numpy.testing._private.utils", "runstring"), ("joblib", "load"),
    ("torch.hub", "load"), ("torch.hub", "load_state_dict_from_url"), ("torch.jit", "load"), ("torch._dynamo", "*"),
})
DANGEROUS_PREFIXES = ("torch.hub", "torch.utils.cpp_extension", "torch._inductor", "tensorflow.python.ops.gen_io_ops")

SAFE_NAMES = frozenset({
    ("collections", "OrderedDict"), ("collections", "defaultdict"), ("collections", "deque"), ("collections", "Counter"),
    ("_codecs", "encode"), ("builtins", "set"), ("builtins", "frozenset"), ("builtins", "slice"), ("builtins", "complex"),
    ("builtins", "bytearray"), ("builtins", "bytes"), ("builtins", "range"), ("builtins", "int"), ("builtins", "float"),
    ("builtins", "str"), ("builtins", "tuple"), ("builtins", "list"), ("builtins", "dict"), ("builtins", "bool"),
    ("datetime", "datetime"), ("datetime", "date"), ("datetime", "time"), ("datetime", "timedelta"), ("datetime", "timezone"),
    ("decimal", "Decimal"), ("fractions", "Fraction"), ("uuid", "UUID"), ("pathlib", "PosixPath"), ("pathlib", "WindowsPath"),
    ("pathlib", "PurePosixPath"), ("pathlib", "PureWindowsPath"),
    ("torch", "Size"), ("torch", "device"), ("torch", "dtype"), ("torch", "strided"), ("torch", "sparse_coo"),
    ("torch", "sparse_csr"), ("torch", "per_tensor_affine"), ("torch", "per_channel_affine"),
    ("torch._tensor", "_rebuild_from_type_v2"), ("torch._tensor", "Tensor"), ("torch", "Tensor"),
    ("torch.nn.parameter", "Parameter"), ("torch.serialization", "_get_layout"), ("torch._utils", "_get_restore_location"),
    ("numpy.core.multiarray", "_reconstruct"), ("numpy.core.multiarray", "scalar"), ("numpy._core.multiarray", "_reconstruct"),
    ("numpy._core.multiarray", "scalar"), ("numpy", "dtype"), ("numpy", "ndarray"), ("numpy.core.numeric", "_frombuffer"),
    ("numpy._core.numeric", "_frombuffer"), ("numpy.random", "__RandomState_ctor"), ("numpy.random._pickle", "__randomstate_ctor"),
})
TORCH_DTYPES = frozenset({
    "float16", "float32", "float64", "bfloat16", "half", "float", "double", "int8", "int16", "int32", "int64", "uint8",
    "uint16", "uint32", "uint64", "bool", "complex32", "complex64", "complex128", "cfloat", "cdouble", "long", "int", "short",
    "qint8", "quint8", "qint32", "quint4x2", "float8_e4m3fn", "float8_e5m2", "float8_e4m3fnuz", "float8_e5m2fnuz",
})
SAFE_PREFIX_NAMES = {"torch._utils": "_rebuild_", "numpy.dtypes": ""}


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def classify(module: str, name: str) -> str:
    """Return safe, dangerous or unknown for one import a pickle asks for."""
    module = (module or "").strip()
    name = (name or "").strip()
    if module == "__builtin__":
        module = "builtins"
    top = module.split(".", 1)[0]
    if "." in name and (module, name) not in SAFE_NAMES:
        # Protocol 4 resolves a dotted name one attribute at a time, so
        # ("posixpath", "os.system") reaches os.system. Only exact safe names pass.
        parts = name.split(".")
        if any(part in DANGEROUS_MODULES or ("builtins", part) in DANGEROUS_NAMES for part in parts):
            return "dangerous"
        if classify(module, parts[0]) == "dangerous":
            return "dangerous"
        return "unknown"
    if (module, name) in DANGEROUS_NAMES or (module, "*") in DANGEROUS_NAMES:
        return "dangerous"
    if top in DANGEROUS_MODULES or module in DANGEROUS_MODULES:
        return "dangerous"
    if any(module == prefix or module.startswith(prefix + ".") for prefix in DANGEROUS_PREFIXES):
        return "dangerous"
    if (module, name) in SAFE_NAMES:
        return "safe"
    if module == "torch" and (name.endswith("Storage") or name in TORCH_DTYPES):
        return "safe"
    if module == "torch.storage" and name in {"TypedStorage", "UntypedStorage", "_load_from_bytes"}:
        return "safe" if name != "_load_from_bytes" else "dangerous"
    prefix = SAFE_PREFIX_NAMES.get(module)
    if prefix is not None and name.startswith(prefix):
        return "safe"
    return "unknown"


class _Budget:
    def __init__(self, max_ops: int, max_seconds: float):
        self.ops = 0
        self.max_ops = max_ops
        self.deadline = time.monotonic() + max_seconds

    def tick(self) -> None:
        self.ops += 1
        if self.ops > self.max_ops:
            raise _Limit("The file has more pickle instructions than the scan allows.")
        if self.ops % 50_000 == 0 and time.monotonic() > self.deadline:
            raise _Limit("The scan took too long.")


class _Limit(Exception):
    pass


class _NotPickle(Exception):
    pass


def _read_exact(stream, count: int) -> bytes:
    data = stream.read(count)
    if len(data) != count:
        raise EOFError("unexpected end of file")
    return data


def _skip(stream, count: int) -> None:
    if count < 0:
        raise ValueError("negative length")
    try:
        stream.seek(count, io.SEEK_CUR)
        return
    except (OSError, io.UnsupportedOperation, AttributeError):
        pass
    remaining = count
    while remaining:
        chunk = stream.read(min(remaining, 1 << 20))
        if not chunk:
            raise EOFError("unexpected end of file")
        remaining -= len(chunk)


def _length(stream, kind: int) -> int:
    if kind == pickletools.TAKEN_FROM_ARGUMENT1:
        return _read_exact(stream, 1)[0]
    if kind == pickletools.TAKEN_FROM_ARGUMENT4:
        return int.from_bytes(_read_exact(stream, 4), "little", signed=True)
    if kind == pickletools.TAKEN_FROM_ARGUMENT4U:
        return int.from_bytes(_read_exact(stream, 4), "little", signed=False)
    if kind == pickletools.TAKEN_FROM_ARGUMENT8U:
        return int.from_bytes(_read_exact(stream, 8), "little", signed=False)
    raise ValueError("unknown length kind")


def _decode(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace")


# Opcodes whose argument is a line of text. They are read the way pickle's own
# Unpickler reads them, so a line the Unpickler accepts (INT 0x10, a STRING with
# bytes that are not ASCII) cannot stop the scan before the imports that follow it.
LINE_OPS = frozenset({"INT", "LONG", "FLOAT", "STRING", "GET", "PUT", "PERSID"})
OPERAND_KEEP = frozenset({"PUT", "BINPUT", "LONG_BINPUT", "MEMOIZE", "FRAME"})
EXT_OPS = frozenset({"EXT1", "EXT2", "EXT4"})


def _line(stream) -> bytes:
    data = stream.readline(MAX_STRING + 2)
    if not data:
        raise EOFError("unexpected end of file")
    return data[:-1] if data.endswith(b"\n") else data


def _line_string(raw: bytes) -> str | None:
    if len(raw) >= 2 and raw[:1] == raw[-1:] and raw[:1] in (b'"', b"'"):
        raw = raw[1:-1]
    try:
        return codecs.escape_decode(raw)[0].decode("latin-1")
    except (ValueError, UnicodeDecodeError):
        return None


def _int(raw) -> int | None:
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _one_pickle(stream, budget: _Budget, imports: list[tuple[str, str]], first: bool) -> bool:
    """Walk one pickle up to STOP. Returns True when STOP was reached."""
    memo: dict[int, str | None] = {}
    # Values the last few opcodes pushed, as STACK_GLOBAL sees them. Anything else
    # (POP, a call, a container) clears it, so STACK_GLOBAL is judged on the two
    # values really on top of the stack and not on older strings.
    operands: list[str | None] = []
    last_value: str | None = None
    while True:
        budget.tick()
        code = stream.read(1)
        if not code:
            if first and budget.ops <= 1:
                raise _NotPickle("empty")
            raise EOFError("the pickle ended before its STOP instruction")
        op = pickletools.code2op.get(code.decode("latin-1"))
        if op is None:
            if first and budget.ops <= 1:
                raise _NotPickle("not a pickle")
            raise ValueError(f"unknown pickle instruction 0x{code[0]:02x}")
        name = op.name
        arg = op.arg
        value = None
        if name in {"GLOBAL", "INST"}:
            module = _line(stream).decode("utf-8", errors="replace")
            attr = _line(stream).decode("utf-8", errors="replace")
            imports.append((module, attr))
            operands.clear()
            last_value = None
            continue
        if name in LINE_OPS:
            raw = _line(stream)
            value = _line_string(raw) if name == "STRING" else (_int(raw) if name in {"GET", "PUT"} else None)
        elif arg is not None:
            n = arg.n
            if n >= 0 or n == pickletools.UP_TO_NEWLINE:
                value = arg.reader(stream)
            else:
                size = _length(stream, n)
                if name in STRING_OPS and 0 <= size <= MAX_STRING:
                    value = _decode(_read_exact(stream, size))
                else:
                    _skip(stream, size)
                    value = None
        if name in STRING_OPS:
            text = value if isinstance(value, str) else (_decode(value) if isinstance(value, bytes | bytearray) else None)
            operands.append(text)
            last_value = text
        elif name in MEMO_PUT:
            if value is not None:
                memo[int(value)] = last_value
        elif name == "MEMOIZE":
            memo[len(memo)] = last_value
        elif name in MEMO_GET:
            got = memo.get(int(value)) if value is not None else None
            operands.append(got)
            last_value = got
        elif name == "STACK_GLOBAL":
            if len(operands) >= 2 and operands[-1] is not None and operands[-2] is not None:
                imports.append((operands[-2], operands[-1]))
            else:
                imports.append(("<unknown>", "<unknown>"))
            operands.clear()
            last_value = None
        elif name in EXT_OPS:
            imports.append(("<extension registry>", str(value)))
            operands.clear()
            last_value = None
        elif name == "STOP":
            return True
        elif name not in OPERAND_KEEP:
            operands.clear()
            last_value = None


def scan_stream(stream, max_ops: int = MAX_OPS, max_seconds: float = MAX_SECONDS) -> dict:
    """Scan one pickle stream (and any pickles that follow it). Returns imports and a verdict."""
    imports: list[tuple[str, str]] = []
    budget = _Budget(max_ops, max_seconds)
    pickles = 0
    error = ""
    first_byte = b""
    try:
        while pickles < MAX_PICKLES_PER_FILE:
            start = stream.tell() if hasattr(stream, "tell") else None
            peek = stream.read(1)
            if not peek:
                if not pickles:
                    raise _NotPickle("empty")
                break
            if not pickles:
                first_byte = peek
            if pickles and pickletools.code2op.get(peek.decode("latin-1")) is None:
                break  # raw tensor data after an old-style PyTorch checkpoint
            if start is not None:
                stream.seek(start)
            else:  # pragma: no cover - every stream used here can seek
                stream = io.BufferedReader(io.BytesIO(peek + stream.read()))
            if not pickles:
                _one_pickle(stream, budget, imports, first=True)
                pickles += 1
                continue
            # A later pickle counts only when it reads through to STOP, because the bytes
            # after an old-style checkpoint are tensor data that can look like opcodes.
            # A dangerous import read before such a failure is still kept.
            found: list[tuple[str, str]] = []
            try:
                _one_pickle(stream, budget, found, first=False)
            except (EOFError, ValueError, KeyError, UnicodeDecodeError):
                imports.extend(entry for entry in found if classify(*entry) == "dangerous")
                break
            imports.extend(found)
            pickles += 1
    except _NotPickle:
        return {"verdict": "not_pickle", "imports": [], "dangerous": [], "unknown": [], "error": ""}
    except _Limit as exc:
        error = str(exc)
    except (EOFError, ValueError, KeyError, UnicodeDecodeError, OSError) as exc:
        if not pickles and not imports and first_byte != b"\x80":
            return {"verdict": "not_pickle", "imports": [], "dangerous": [], "unknown": [], "error": ""}
        if not pickles and not imports:
            return {"verdict": "error", "imports": [], "dangerous": [], "unknown": [], "error": f"Could not read the pickle: {exc}"}
        error = f"Could not read the whole pickle: {exc}"
    return _verdict(imports, error)


def _verdict(imports: list[tuple[str, str]], error: str) -> dict:
    seen = []
    dangerous = []
    unknown = []
    for module, name in imports:
        label = f"{module}.{name}" if name else module
        if label in seen:
            continue
        seen.append(label)
        kind = classify(module, name)
        if kind == "dangerous":
            dangerous.append(label)
        elif kind == "unknown":
            unknown.append(label)
    if dangerous:
        verdict = "dangerous"
    elif unknown:
        verdict = "suspicious"
    elif error:
        verdict = "error"
    else:
        verdict = "clean"
    return {"verdict": verdict, "imports": seen, "dangerous": dangerous, "unknown": unknown, "error": error}


NPY_MAGIC = b"\x93NUMPY"
NOT_PICKLE = {"verdict": "not_pickle", "imports": [], "dangerous": [], "unknown": [], "error": ""}


def _scan_npy(stream, max_seconds: float) -> dict:
    """A NumPy .npy file is a text header, then raw data. Only object arrays hold a pickle."""
    if stream.read(6) != NPY_MAGIC:
        return dict(NOT_PICKLE)
    version = stream.read(2)
    if len(version) != 2:
        return {**NOT_PICKLE, "verdict": "error", "error": "a cut-off NumPy header"}
    width = 2 if version[0] == 1 else 4
    raw = stream.read(width)
    if len(raw) != width:
        return {**NOT_PICKLE, "verdict": "error", "error": "a cut-off NumPy header"}
    size = int.from_bytes(raw, "little")
    if size > 1_000_000:
        return {**NOT_PICKLE, "verdict": "error", "error": "a NumPy header too large to read"}
    header = stream.read(size).decode("latin-1", "replace")
    compact = header.replace(" ", "")
    if "'descr':" not in compact:
        return {**NOT_PICKLE, "verdict": "error", "error": "a NumPy header without a data type"}
    # NumPy writes the keys in order: descr, fortran_order, shape. An object field is written as 'O' or '|O'.
    descr = compact.split("'descr':", 1)[1].split("'fortran_order'", 1)[0]
    if "O'" not in descr:
        return dict(NOT_PICKLE)  # numbers or text only: data, no code
    return scan_stream(stream, max_seconds=max_seconds)


def scan_file(path: str | os.PathLike, max_seconds: float = MAX_SECONDS) -> dict:
    """Scan one file. Zip files (the PyTorch format, .npz) have every pickle member scanned."""
    target = Path(path)
    try:
        with target.open("rb") as handle:
            magic = handle.read(6)
            handle.seek(0)
            if magic[:4] == b"PK\x03\x04":
                return _scan_zip(target, max_seconds)
            if magic == NPY_MAGIC:
                return _scan_npy(handle, max_seconds)
            result = scan_stream(handle, max_seconds=max_seconds)
            if result["verdict"] == "not_pickle" and target.name.lower().endswith(STRICT_PICKLE_EXT):
                # A .joblib or .dill that is not a plain pickle may be compressed, so it is not cleared.
                return {**result, "verdict": "error", "error": "not a plain pickle stream (it may be compressed), so it could not be checked"}
            return result
    except OSError as exc:
        return {"verdict": "error", "imports": [], "dangerous": [], "unknown": [], "error": f"Could not open the file: {exc}"}


MAX_NESTED_ZIP = 256 << 20  # a zip inside a zip is read into memory only up to this size
MAX_ZIP_DEPTH = 2


def _scan_zip(path, max_seconds: float, depth: int = 0) -> dict:
    try:
        archive = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        return {"verdict": "error", "imports": [], "dangerous": [], "unknown": [], "error": f"Could not open the zip: {exc}"}
    imports: list[str] = []
    dangerous: list[str] = []
    unknown: list[str] = []
    errors: list[str] = []
    found = False

    def merge(result: dict, label: str) -> None:
        for key, bucket in (("imports", imports), ("dangerous", dangerous), ("unknown", unknown)):
            for entry in result.get(key) or []:
                if entry not in bucket:
                    bucket.append(entry)
        if result.get("error"):
            errors.append(f"{label}: {result['error']}")

    with archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            lower = info.filename.lower()
            try:
                with archive.open(info) as member:
                    magic = member.read(4)
            except (zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError, ValueError) as exc:
                if lower.endswith(tuple(PICKLE_EXT)):
                    found = True
                    errors.append(f"{info.filename}: could not read it: {exc}")
                continue
            if magic == b"PK\x03\x04":
                # A zip inside the zip can hide a pickle from a scan that looks one level deep.
                found = True
                if depth >= MAX_ZIP_DEPTH or info.file_size > MAX_NESTED_ZIP:
                    errors.append(f"{info.filename}: a zip inside a zip that is too deep or too big to scan")
                    continue
                with archive.open(info) as member:
                    inner = io.BytesIO(member.read(MAX_NESTED_ZIP + 1))
                merge(_scan_zip(inner, max_seconds, depth + 1), info.filename)
                continue
            if not lower.endswith(tuple(PICKLE_EXT)):
                continue
            with archive.open(info) as member:
                if magic == NPY_MAGIC[:4]:
                    result = _scan_npy(member, max_seconds)
                else:
                    result = scan_stream(member, max_seconds=max_seconds)
            if result["verdict"] == "not_pickle":
                if lower.endswith(STRICT_PICKLE_EXT):
                    found = True
                    errors.append(f"{info.filename}: not a pickle")
                continue
            found = True
            merge(result, info.filename)
    if not found:
        return {"verdict": "not_pickle", "imports": [], "dangerous": [], "unknown": [], "error": ""}
    if dangerous:
        verdict = "dangerous"
    elif unknown:
        verdict = "suspicious"
    elif errors:
        verdict = "error"
    else:
        verdict = "clean"
    return {"verdict": verdict, "imports": imports, "dangerous": dangerous, "unknown": unknown, "error": "; ".join(errors)[:500]}


def worst(verdicts) -> str:
    result = "none"
    for verdict in verdicts:
        if VERDICT_ORDER.get(verdict, 0) > VERDICT_ORDER[result]:
            result = verdict
    return result


def pickle_files(root: str | os.PathLike, limit: int = MAX_FILES) -> list[Path]:
    path = Path(root)
    if path.is_file():
        return [path] if path.suffix.lower() in PICKLE_EXT else []
    if not path.is_dir():
        return []
    found: list[Path] = []
    for current, dirs, files in os.walk(path):
        dirs[:] = sorted(name for name in dirs if name not in SKIP_DIRS)
        for name in sorted(files):
            if Path(name).suffix.lower() in PICKLE_EXT:
                found.append(Path(current) / name)
                if len(found) >= limit:
                    return found
    return found


def scan_path(root: str | os.PathLike, base: str | os.PathLike | None = None, max_seconds: float = MAX_SECONDS) -> dict:
    """Scan every pickle-format file under a folder (or one file)."""
    rows = []
    anchor = Path(base) if base else (Path(root) if Path(root).is_dir() else Path(root).parent)
    for path in pickle_files(root):
        result = scan_file(path, max_seconds=max_seconds)
        try:
            rel = path.relative_to(anchor).as_posix()
        except ValueError:
            rel = path.name
        rows.append({"path": rel, **result})
    verdict = worst(row["verdict"] for row in rows)
    return {"verdict": verdict, "files": rows, "scanned_at": _now(), "summary": summary(verdict, rows)}


def scan_item(item: dict, base_dir: str) -> dict:
    """Scan the pickle files of one archived item. Verdict none means it has none."""
    from app.checksums import local_path  # noqa: PLC0415 - avoids an import cycle with the queue

    target = local_path(base_dir, item)
    if target is None or not Path(target).exists():
        return {"verdict": "none", "files": [], "scanned_at": _now(), "summary": "No local files to scan yet."}
    return scan_path(target, base=base_dir)


def summary(verdict: str, rows: list[dict]) -> str:
    count = len(rows)
    if verdict == "none" or not rows:
        return "No pickle-format files."
    if verdict == "dangerous":
        bad = sorted({label for row in rows for label in row.get("dangerous") or []})
        return f"Dangerous: a pickle file imports {', '.join(bad[:4])}. Do not load it."
    if verdict == "suspicious":
        odd = sorted({label for row in rows for label in row.get("unknown") or []})
        return f"Check before loading: {count} pickle file(s) import code the scanner does not know: {', '.join(odd[:4])}."
    if verdict == "error":
        return f"{count} pickle file(s) could not be fully read, so they are not cleared."
    if verdict == "not_pickle":
        return "Files with pickle extensions are not pickles."
    return f"Clean: {count} pickle file(s) only rebuild tensors and plain containers."


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print("usage: python -m app.pickle_scan <file or folder>")
        return 2
    result = scan_path(args[0])
    print(json.dumps(result, indent=2))
    return 1 if result["verdict"] in {"dangerous", "suspicious", "error"} else 0


if __name__ == "__main__":
    raise SystemExit(main())
