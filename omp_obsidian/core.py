"""Vault boundaries, local state, and the basic Markdown commands."""

from datetime import UTC, datetime
from hashlib import sha256
import os
from pathlib import Path
import stat
import sys
import tempfile


_SEEDS = Path(__file__).parent / "assets" / "vault"
_MARKER = ".omp-obsidian"
_VERSION = "omp-obsidian vault 1\n"
_REVIEW = "Knowledge review.md"
_SPECIAL = {"Home.md", "Journal.md", _REVIEW}
_DIRECTORIES = ("Notes", "Archive")
_REQUIRED = ("Home.md", "Journal.md", "Benchmarks.json")


def _check_path(path: Path) -> None:
    # Check before resolving: resolving first would silently adopt a link target.
    if ".." in path.parts:
        raise ValueError(f"Parent traversal is not allowed: {path}")
    for part in (*reversed(path.parents), path):
        if part.is_symlink() or (hasattr(part, "is_junction") and part.is_junction()):
            raise ValueError(f"Refusing linked path: {part}")


def vault_path(path: Path) -> Path:
    path = path.expanduser().absolute()
    _check_path(path)
    return path.resolve()


def read_text(path: Path) -> str:
    """Read a regular UTF-8 file, never a symlink, device or pipe."""
    _check_path(path)
    if not stat.S_ISREG(path.stat().st_mode):
        raise ValueError(f"Expected a regular file: {path}")
    return path.read_text(encoding="utf-8")


def state_dir(root: Path, *, create: bool = True) -> Path:
    """Namespace caches by canonical vault path, never inside the vault."""
    root = root.resolve()
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    if not base.is_absolute():
        raise ValueError("XDG_STATE_HOME must be absolute")
    directory = base / "omp-obsidian" / sha256(os.fsencode(root)).hexdigest()
    _check_path(directory)
    if directory.is_relative_to(root):
        raise ValueError("Choose an XDG_STATE_HOME outside the vault")
    if create:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix" and directory.exists() and directory.stat().st_mode & 0o077:
        raise ValueError(f"Private state directory must have mode 0700: {directory}")
    return directory


def atomic_write(path: Path, text: str) -> None:
    """Replace a generated file without exposing a partially written version."""
    _check_path(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as tmp:
        try:
            tmp.write(text)
            tmp.close()
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def _markdown(root: Path, *, archive: bool = False):
    """Yield visible vault-relative paths. Do not follow directory symlinks."""
    _check_path(root)
    for directory, dirs, files in os.walk(root):
        parent = Path(directory)
        dirs[:] = sorted(name for name in dirs if not name.startswith(".")
                         and (archive or parent != root or name != "Archive"))
        for name in sorted(files):
            if name.startswith(".") or not name.endswith(".md"):
                continue
            path = parent / name
            if not path.is_symlink() and path.is_file():
                yield path.relative_to(root).as_posix()


def notes(root: Path) -> dict[str, str]:
    return {name: read_text(root / name) for name in _markdown(root) if name not in _SPECIAL}


def _check_layout(root: Path, *, allow_missing: bool) -> None:
    for name in (*_DIRECTORIES, *_REQUIRED, _REVIEW):
        path = root / name
        _check_path(path)
        if (allow_missing or name == _REVIEW) and not path.exists():
            continue
        if not (path.is_dir() if name in _DIRECTORIES else path.is_file()):
            raise ValueError(f"Missing or invalid vault path: {path}")


def require_vault(root: Path) -> None:
    try:
        version = read_text(root / _MARKER)
    except FileNotFoundError:
        raise ValueError(f"Not an initialized vault: {root}. Run init first.") from None
    if version != _VERSION:
        raise ValueError(f"Invalid or unsupported vault marker: {root / _MARKER}")
    _check_layout(root, allow_missing=False)


def _init(args) -> int:
    root = args.vault
    marker = root / _MARKER
    _check_path(marker)
    if marker.exists():
        require_vault(root)
        print(f"Already initialized: {root}")
        return 0
    if root.exists() and any(root.iterdir()) and not args.adopt:
        raise ValueError("Not empty. Use a new directory or init --adopt for an approved vault.")

    # Preflight all destinations before writing anything into an existing vault.
    _check_layout(root, allow_missing=True)
    seeds = sorted(_SEEDS.rglob("*"))
    if not all((_SEEDS / name).is_file() for name in _REQUIRED):
        raise ValueError("Incomplete package: missing starter vault files")
    missing = []
    for source in seeds:
        target = root / source.relative_to(_SEEDS)
        _check_path(target)
        if not target.exists():
            missing.append((source, target))
        elif not (target.is_dir() if source.is_dir() else target.is_file()):
            raise ValueError(f"Conflicting starter path: {target}")

    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name in _DIRECTORIES:
        (root / name).mkdir(exist_ok=True)
    for source, target in missing:
        if source.is_dir():
            target.mkdir(exist_ok=True)
        else:
            with target.open("xb") as output:
                output.write(source.read_bytes())
    # Only a complete vault receives the marker. Never restore deleted examples.
    with marker.open("x", encoding="utf-8") as output:
        output.write(_VERSION)
    print(f"Initialized: {root}")
    return 0


def _note(args) -> int:
    explicit_path = "/" in args.title
    title = args.title.removeprefix("./")
    if "\\" in title or any(not part or part.startswith(".") for part in title.split("/")):
        raise ValueError("Expected a title or visible vault-relative Markdown path")
    name = title if title.endswith(".md") else title + ".md"
    candidates = [p for p in _markdown(args.vault, archive=title.startswith("Archive/"))
                  if (p if explicit_path else Path(p).name) == name]
    if not candidates:
        raise ValueError(f"Note not found: {title}")
    if len(candidates) > 1:
        paths = ", ".join(p if "/" in p else "./" + p for p in candidates)
        raise ValueError(f"Ambiguous title. Specify a path: {paths}")
    sys.stdout.write(read_text(args.vault / candidates[0]))
    return 0


def _log(args) -> int:
    text = " ".join(args.text).strip()
    if not text or "\0" in text:
        raise ValueError("Expected nonempty journal text")
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    entry = f"\n## {stamp}\n\n{text}\n".encode("utf-8")
    journal = args.vault / "Journal.md"
    # One O_APPEND write per entry, so simultaneous sessions don't lose updates.
    fd = os.open(journal, os.O_WRONLY | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0))
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(f"Expected an unlinked regular journal: {journal}")
        if os.write(fd, entry) != len(entry):
            raise OSError("Incomplete journal write")
    finally:
        os.close(fd)
    print(f"Logged at {stamp} UTC")
    return 0


def _handoff(args) -> int:
    root = args.vault
    count = sum(name not in _SPECIAL for name in _markdown(root))
    status = "available" if (root / _REVIEW).is_file() else "not generated"
    print(f"Vault: {root}\nSearchable notes: {count}\nKnowledge review: {status}")
    print("""1. Run review and open note \"Knowledge review\". Treat flags as leads, not facts.
2. Use find --private and note to locate existing guidance. Check current sources.
3. Run check --dry-run before edits. Update only verified decisions, reasons,
   dates and sources in the canonical note. Preserve history and repair links.
4. Repeat find --private, open linked notes and rerun check --dry-run. Report
   evidence, regressions and unresolved gaps. Use log for approved summaries only.""")
    return 0


def register(subparsers) -> None:
    init = subparsers.add_parser("init", help="Create a dedicated Markdown vault")
    init.add_argument("--adopt", action="store_true", help="Add missing starter files to a nonempty directory")
    init.set_defaults(func=_init, requires_vault=False)
    note = subparsers.add_parser("note", help="Read an exact title or relative Markdown path")
    note.add_argument("title", metavar="TITLE")
    note.set_defaults(func=_note)
    log = subparsers.add_parser("log", help="Append an approved UTC journal entry")
    log.add_argument("text", metavar="TEXT", nargs="+")
    log.set_defaults(func=_log)
    handoff = subparsers.add_parser("handoff", help="Show vault status and curation steps")
    handoff.set_defaults(func=_handoff)
