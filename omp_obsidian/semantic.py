"""CPU-only BGE-small passage retrieval. Only install_model accesses the network."""
from contextlib import closing
import hashlib
import os
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile

from .core import notes, state_dir


# Xenova's quantized ONNX export of BAAI/bge-small-en-v1.5.
_REVISION = "ea104dacec62c0de699686887e3f920caeb4f3e3"
_BASE = f"https://huggingface.co/Xenova/bge-small-en-v1.5/resolve/{_REVISION}"
_FILES = {
    "tokenizer.json": "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66",
    "onnx/model_quantized.onnx": "6c9c6101a956d62dfb5e7190c538226c0c5bb9cb27b651234b6df063ee7dbfe4",
}
_CACHE_KEY = f"{_REVISION}:cls:independent:1\0".encode()
_INSTRUCTION = "Represent this sentence for searching relevant passages: "


def _model_dir():
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    if not cache.is_absolute():
        raise ValueError("XDG_CACHE_HOME must be absolute")
    folder = cache / "omp-obsidian" / "bge-small-en-v1.5"
    if folder.is_symlink() or folder.parent.is_symlink():
        raise ValueError("Refusing a symlinked model directory")
    return folder


def _verified(path, digest):
    if path.is_symlink() or not path.is_file():
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == digest


def install_model() -> Path:
    """Fetch only missing or invalid assets. Publish only after digest verification."""
    from http.client import HTTPException
    from urllib.request import HTTPRedirectHandler, build_opener

    class SecureRedirect(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            if not newurl.startswith("https://"):
                raise ValueError("Refusing a non-HTTPS model redirect")
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    folder = _model_dir()
    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    for remote, expected in _FILES.items():
        target = folder / Path(remote).name
        if _verified(target, expected):
            continue
        with NamedTemporaryFile(dir=folder, delete=False) as tmp:
            part = Path(tmp.name)
            try:
                digest = hashlib.sha256()
                with build_opener(SecureRedirect).open(f"{_BASE}/{remote}", timeout=60) as response:
                    while chunk := response.read(256 * 1024):
                        if tmp.tell() + len(chunk) > 40 * 1024 * 1024:
                            raise ValueError(f"Unexpected model file size: {target.name}")
                        digest.update(chunk)
                        tmp.write(chunk)
                if digest.hexdigest() != expected:
                    raise ValueError(f"Model checksum mismatch: {target.name}")
                tmp.close()
                part.replace(target)
            except HTTPException as error:
                raise ValueError(f"Incomplete model download: {target.name}") from error
            finally:
                part.unlink(missing_ok=True)
    return folder


def _windows(line):
    # Overlap word boundaries so the end of a long paragraph is searchable too.
    start = 0
    while len(line) - start > 180:
        stop = line.rfind(" ", start + 130, start + 180)
        if stop < 0:
            stop = start + 180
        yield start, stop
        overlap = line.find(" ", stop - 40, stop)
        start = overlap + 1 if overlap >= 0 else stop
        if line[start] == " ":
            start += 1
    if start < len(line):
        yield start, len(line)


def _passages(root, review_lines=None):
    documents = (review_lines.items() if review_lines is not None else
                 ((path, text.splitlines()) for path, text in notes(root).items()))
    for path, lines in documents:
        title = Path(path).stem
        frontmatter = False
        for number, raw in enumerate(lines, 1):
            line = " ".join(raw.split())
            if number == 1 and line == "---":
                frontmatter = True
                continue
            if frontmatter:
                frontmatter = line != "---"
                continue
            if not line or line.startswith("#") or re.fullmatch(r"[-| :]+", line):
                continue
            for start, stop in _windows(line):
                body = re.sub(r"[\[\]*`|]", "", line[start:stop])
                yield (path, number, line, start, stop), f"{title}. {body}"


def _encoder():
    folder = _model_dir()
    for remote, expected in _FILES.items():
        if not _verified(folder / Path(remote).name, expected):
            raise RuntimeError("Semantic model missing or invalid. Run `omp-obsidian model`.")

    import numpy as np
    import onnxruntime as ort
    from onnxruntime.capi import _pybind_state as errors
    from tokenizers import Tokenizer

    # ONNX's native exceptions don't inherit from Python's RuntimeError.
    failures = (errors.Fail, errors.EngineError, errors.EPFail, errors.RuntimeException,
                errors.NoSuchFile, errors.InvalidGraph, errors.InvalidProtobuf)
    ort.disable_telemetry_events()
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    try:
        model = ort.InferenceSession(str(folder / "model_quantized.onnx"), options,
                                     providers=["CPUExecutionProvider"])
    except failures as error:
        raise RuntimeError("Could not load the local ONNX model on CPU.") from error
    tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
    tokenizer.enable_truncation(max_length=512)

    def encode(text):
        # Isolate inputs: the dynamic int8 ranges depend on the rest of a batch.
        ids = np.asarray([tokenizer.encode(text).ids], dtype=np.int64)
        inputs = {"input_ids": ids, "token_type_ids": np.zeros_like(ids),
                  "attention_mask": np.ones_like(ids)}
        try:
            cls = model.run(["last_hidden_state"], inputs)[0][0, 0, :]
        except failures as error:
            raise RuntimeError("Local ONNX inference failed.") from error
        return cls / np.linalg.norm(cls)

    return encode


def _vectors(root, texts, encode):
    """Persist only document digests and vectors. Rebuild citations on every scan."""
    import numpy as np

    path = state_dir(root) / "passages.sqlite"
    if path.is_symlink():
        raise ValueError("Unsafe passage cache file")
    keys = [hashlib.sha256(_CACHE_KEY + text.encode()).digest() for text in texts]
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE IF NOT EXISTS passages (key BLOB PRIMARY KEY, vector BLOB NOT NULL)")
        cached = dict(db.execute("SELECT key, vector FROM passages"))
        missing = {key: text for key, text in zip(keys, texts) if key not in cached}
        stale = cached.keys() - set(keys)
        # Don't hold a write lock during inference.
        added = {key: encode(text).tobytes() for key, text in missing.items()}
        if stale or added:
            with db:
                db.executemany("DELETE FROM passages WHERE key = ?", ((key,) for key in stale))
                db.executemany("INSERT OR REPLACE INTO passages VALUES (?, ?)", added.items())
            cached.update(added)
    data = b"".join(cached[key] for key in keys)
    return np.frombuffer(data, dtype=np.float32).reshape(len(keys), 384)


def semantic(root: Path, queries: list[str], *,
             review_lines: dict[str, list[str]] | None = None) -> list[list[tuple[str, int, str, float]]]:
    """Ordinary search can abstain. Evidence review takes three leads from its exact snapshot."""
    review = review_lines is not None
    limit = 3 if review else 5
    if not queries:
        return []
    try:
        encode = _encoder()
        sources, texts = [], []
        for source, text in _passages(root, review_lines):
            sources.append(source)
            texts.append(text)
        vectors = _vectors(root, texts, encode)
    except ImportError as error:
        raise RuntimeError("Semantic search requires the `omp-obsidian[semantic]` extra.") from error
    except (OSError, ValueError, sqlite3.Error) as error:
        raise RuntimeError("Semantic search unavailable. Check the vault, local model and cache.") from error

    results = []
    for query in queries:
        hits = []
        if sources and query.strip():
            scores = vectors @ encode(_INSTRUCTION + query)
            # Very short queries have higher spurious similarity than questions.
            cutoff = 0.67 if len(query.split(maxsplit=3)) < 4 else 0.63
            seen = set()
            for i in (-scores).argsort(kind="stable"):
                score = float(scores[i])
                if len(hits) == limit or (not review and score < cutoff):
                    break
                path, number, line, start, stop = sources[i]
                if path not in seen:
                    seen.add(path)
                    # Show neighboring context when the best window cuts through a fact.
                    snippet = line[max(0, start - 180):stop + 180].strip()
                    hits.append((path, number, snippet, score))
                    if not review:
                        cutoff = max(cutoff, score - 0.07)
        results.append(hits)
    return results
