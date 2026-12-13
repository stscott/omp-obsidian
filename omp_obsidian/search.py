"""Literal note search, offline semantic fallback and coarse local miss counts."""
from collections import Counter
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
import re
import sqlite3
import sys

from .core import notes, state_dir
from .semantic import install_model, semantic


# Only these labels (never words, identifiers, paths or query hashes) go to disk.
_TOPICS = {
    "Storage and backups": {"backup", "backups", "restore", "disk", "storage", "snapshot"},
    "Development": {"build", "code", "debug", "deploy", "test", "tests", "release"},
    "Hardware": {"cpu", "gpu", "graphics", "memory", "cooling", "thermal"},
    "Workflow": {"agent", "agents", "handoff", "knowledge", "vault", "notes", "search"},
    "Other": set(),
}
_OUTCOMES = {
    "miss": "No results in the chosen search mode",
    "recovered": "Semantic suggestions after a literal miss",
    "unavailable": "Semantic search unavailable",
}


def _counts(root, event=None):
    path = state_dir(root, create=event is not None) / "search-counts.sqlite"
    if path.is_symlink():
        raise ValueError("Unsafe search count file")
    if event is None and not path.exists():
        return []
    today = date.today()
    period = ((today - timedelta(days=13)).isoformat(), today.isoformat())
    if event is None:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            return db.execute("SELECT topic, outcome, n FROM counts WHERE day BETWEEN ? AND ?",
                              period).fetchall()
    with closing(sqlite3.connect(path, timeout=1)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS counts (
            day TEXT, topic TEXT, outcome TEXT, n INTEGER,
            PRIMARY KEY(day, topic, outcome))""")
        db.execute("DELETE FROM counts WHERE day NOT BETWEEN ? AND ?", period)
        db.execute("""INSERT INTO counts VALUES (?, ?, ?, 1)
                      ON CONFLICT DO UPDATE SET n = n + 1""", (today.isoformat(), *event))


def record(root: Path, query: str, outcome: str) -> None:
    """A busy or unavailable counter store must not break a lookup."""
    if outcome not in _OUTCOMES:
        raise ValueError("Invalid search outcome")
    words = set(re.findall(r"[a-z]+", query.casefold()))
    topic = next((name for name, terms in _TOPICS.items() if not terms.isdisjoint(words)), "Other")
    try:
        _counts(root, (topic, outcome))
    except (OSError, ValueError, sqlite3.Error):
        return


def miss_summary(root: Path) -> list[str]:
    """Render the last 14 calendar days, without interpreting model outages as gaps."""
    groups = {key: Counter() for key in _OUTCOMES}
    try:
        for topic, outcome, n in _counts(root):
            if topic in _TOPICS and outcome in groups and type(n) is int and n > 0:
                groups[outcome][topic] += n
    except (OSError, ValueError, sqlite3.Error):
        return ["- Search counts unavailable. Check local state permissions."]
    lines = []
    for outcome, counts in groups.items():
        if counts:
            detail = "; ".join(f"{topic}: {n}" for topic, n in sorted(counts.items()))
            lines.append(f"- {_OUTCOMES[outcome]} ({counts.total()}): {detail}.")
    return lines


def _snippet(line, hits, width=180):
    line = " ".join(line.split())
    if len(line) <= width:
        return line
    folded = line.casefold()
    spans = []
    for term in hits:
        start = folded.index(term)
        spans.append((start, start + len(term)))
    if len(folded) != len(line):
        # A folded character can occupy several positions (e.g. ß -> ss).
        offsets = [i for i, char in enumerate(line) for _ in char.casefold()]
        spans = [(offsets[a], offsets[b - 1] + 1) for a, b in spans]
    room = width - sum(b - a for a, b in spans) - len(spans) - 1
    pad = max(0, room // (2 * len(spans)))
    pieces = []
    end = 0
    for a, b in sorted(spans):
        start = max(0, a - pad)
        if start > end:
            pieces.append("…")
        stop = min(len(line), b + pad)
        pieces.append(line[max(start, end):stop])
        end = max(end, stop)
    if end < len(line):
        pieces.append("…")
    text = "".join(pieces)
    return text if len(text) <= width else text[:width - 1] + "…"


def _literal(root, terms):
    results = []
    for path, text in notes(root).items():
        title = Path(path).stem
        folded = title.casefold()
        title_hits = {term for term in terms if term in folded}
        # Keep the densest evidence for each term, even across separate lines.
        best = {}
        for number, line in enumerate(text.splitlines(), 1):
            folded = line.casefold()
            hits = {term for term in terms if term in folded}
            for term in hits:
                if term not in best or len(hits) > len(best[term][2]):
                    best[term] = (number, line, hits)
            if hits == terms:
                break
        missing = terms - title_hits
        if not missing.issubset(best):
            continue
        snippets = []
        density = 0
        for number, line, hits in sorted(best.values(), key=lambda row: (-len(row[2]), row[0])):
            if snippets and missing.isdisjoint(hits):
                continue
            density = max(density, len(hits))
            snippets.append(f"{path}:{number}: {_snippet(line, hits)}")
            missing.difference_update(hits)
            if not missing:
                break
        if not snippets:
            snippets.append(f"{path}: [title]")
        results.append((-len(title_hits), -density, path.casefold(), snippets))
    return sorted(results)


def _display(citation):
    """Keep one citation per line, even for control characters in filenames."""
    if citation.isprintable() and "\\" not in citation:
        return citation
    return "".join(c if c.isprintable() and c != "\\" else ascii(c)[1:-1] for c in citation)


def _find(args):
    query = " ".join(args.words).strip()
    if not query:
        raise ValueError("Enter a non-empty search term")
    if not args.semantic:
        results = _literal(args.vault, set(query.casefold().split()))
        if results:
            for *_, snippets in results:
                for citation in snippets:
                    print(_display(citation))
            return 0

    outcome = "miss"
    if not args.literal:
        try:
            suggestions = semantic(args.vault, [query])[0]
        except RuntimeError as error:
            print(error, file=sys.stderr)
            outcome = "unavailable"
        else:
            if suggestions:
                for path, line, snippet, score in suggestions:
                    print(_display(f"{path}:{line}: [semantic suggestion {score:.3f}] {snippet}"))
                if not args.private and not args.semantic:
                    record(args.vault, query, "recovered")
                return 0
    if outcome == "miss":
        print("No matching notes", file=sys.stderr)
    if not args.private:
        record(args.vault, query, outcome)
    return 1


def _model(args):
    print(f"Verified local model: {install_model()}")
    return 0


def register(subparsers):
    find = subparsers.add_parser("find", help="Search current notes, literal first, then offline suggestions")
    find.add_argument("--private", action="store_true", help="Skip local miss counting")
    mode = find.add_mutually_exclusive_group()
    mode.add_argument("--literal", action="store_true", help="Require every term in one note")
    mode.add_argument("--semantic", action="store_true", help="Only show offline semantic suggestions")
    find.add_argument("words", metavar="WORD", nargs="+")
    find.set_defaults(func=_find)
    model = subparsers.add_parser("model", help="Download and verify the pinned BGE-small model")
    model.set_defaults(func=_model, requires_vault=False)
