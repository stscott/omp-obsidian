"""Conservative review leads, never authoritative edits or copied passages."""

import hashlib
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import PurePosixPath

from . import benchmark, search
from .core import atomic_write, notes, read_text

_STOP = set('''a an and are as at be by for from has have in is it of on or that the this to was we were
with now new current currently latest always never not do must should use using used instead only
changed decided decision fixed fix lesson learned confirmed verified found correction corrected
upgraded switched migrated replaced runs requires uses version default'''.split())
_HISTORY = re.compile(r'^(?:superseded|historical|history|obsolete|previously|formerly|old advice|deprecated|archive|evidence|sources?)\b')
_TEMPORARY = re.compile(r'\b(?:currently|as of|for now|temporar(?:y|ily)|pending|awaiting|today|this week|current (?:version|build|default|status)|latest (?:version|build|release))\b')
_CHANGE = re.compile(r'\b(?:correction|supersedes|no longer|switched to|migrated to|upgraded to|changed (?:the )?default|now (?:use|requires?|runs?|uses?))\b')
_SIGNAL = re.compile(r'\b(?:decision|decided|chose|approved|preference|prefers?|new project|workaround|fixed by|lesson|root cause|must|always|never|do not|requires?)\b')
_TENTATIVE = re.compile(r'\b(?:might|could|proposed|plan to|will|consider|maybe|todo)\b')
_VERSION = re.compile(
    r'\b([a-z][\w-]*)\s+'
    r'((?:(?:is|now|at|to|runs|uses?|version|default|requires?|upgraded|migrated|switched)\s+){0,4})'
    r'(v?\d+(?:\.\d+){1,3}|v\d+)\b')
_RULE = re.compile(r"\b(?:(never|do not|don't|must not|should not|no longer|always|must|should) )?(use|run|enable|disable|allow|forbid|install|delete|push|start|stop|avoid|deploy|publish)\s+([^,;.!?]+)")
_OPPOSITES = {'disable': 'enable', 'forbid': 'allow', 'stop': 'start', 'avoid': 'use'}


def _day(text):
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _claims(lines, today=None):
    """Keep original line numbers, ignoring examples, history and undated journal text."""
    skip = 0
    fence = None
    day = None
    for number, raw in lines:
        line = raw.strip().casefold().replace('’', "'")
        if fence:
            if line.startswith(fence) and not line.strip(fence[0]):
                fence = None
            continue
        marker = re.match(r'`{3,}|~{3,}', line)
        if marker:
            fence = marker[0]
            continue
        if line.startswith('>'):
            continue
        depth = len(line) - len(line.lstrip('#'))
        if depth and depth <= skip:
            skip = 0
        if today and depth in (1, 2):
            stamp = re.match(r'^##?\s+(\d{4}-\d\d-\d\d)\b', line)
            day = _day(stamp[1]) if stamp else None
            continue
        if today and (not day or not 0 <= (today - day).days < 14):
            continue
        line = line.strip('# -*\t').replace('**', '').replace('`', '')
        if skip:
            continue
        if _HISTORY.match(line):
            skip = depth
            continue
        for claim in re.split(r'(?<=[.!?;])\s+|, (?:but )?now ', line):
            if claim and not _HISTORY.match(claim) and not claim.endswith('?') and not _TENTATIVE.search(claim):
                yield day, number, claim.split(' instead of ')[0]


def _terms(text):
    return set(re.findall(r'[\w-]+(?:\.\d+)*', text)) - _STOP


def _facts(claim):
    for match in _VERSION.finditer(claim):
        subject, label, version = match.groups()
        if subject not in _STOP and (label or version.startswith('v') or version.count('.') >= 2):
            yield ('version', subject), version.lstrip('v')
    for match in _RULE.finditer(claim):
        modifier, verb, target = match.groups()
        if not modifier and match.start() and not claim[:match.start()].endswith((': ', 'now ')):
            continue
        words = tuple(w for w in re.findall(r'[\w-]+', target) if w not in _STOP)
        if words:
            negative = modifier not in (None, 'always', 'must', 'should')
            yield (_OPPOSITES.get(verb, verb), words), negative ^ (verb in _OPPOSITES)


@dataclass
class _Note:
    name: re.Pattern
    updated: date | None
    terms: set
    facts: dict
    temporary: int | None


def _note(path, text):
    lines = enumerate(text.splitlines(), 1)
    names = [PurePosixPath(path).stem.casefold()]
    updated = None
    if text.startswith('---\n'):
        next(lines)
        for _, line in lines:
            if line.strip() == '---':
                break
            if line.startswith('updated:'):
                updated = _day(line[8:].strip(' \t\'"'))
            aliases = re.fullmatch(r'aliases:\s*\[(.*)\]\s*', line)
            if aliases:
                names.extend(a.strip(' \t\'"').casefold() for a in aliases[1].split(','))
    name = re.compile(r'(?<!\w)(?:' + '|'.join(re.escape(n) for n in names if n) + r')(?!\w)')
    terms = _terms(' '.join(names))
    facts = {}
    temporary = None
    for _, number, claim in _claims(lines):
        terms.update(_terms(claim))
        if not temporary and _TEMPORARY.search(claim):
            temporary = number
        for key, value in _facts(claim):
            facts.setdefault(key, {})[value] = number
    return _Note(name, updated, terms, facts, temporary)


def _match(vault, claim, words, facts):
    best = None
    title = None
    for path, note in vault.items():
        shared = facts.keys() & note.facts.keys()
        overlap = len(words & note.terms)
        named = bool(note.name.search(claim))
        if named or shared or (overlap >= 4 and 2 * overlap >= len(words)):
            score = named, len(shared), overlap
            if best is None or score > best:
                title, best = path, score
    return title


def _pointer(path, number=None):
    # Keep untrusted filenames inside a single Markdown code span.
    safe = ''.join(c if c.isprintable() and c not in '`<>' else f'\\u{ord(c):04x}' for c in path)
    return f'`{safe}:{number}`' if number else f'`{safe}`'


def _leads(journal, texts, today):
    vault = {p: _note(p, t) for p, t in sorted(texts.items())}
    leads = {}
    seen = set()

    def offer(priority, topic, message):
        if topic not in leads or priority < leads[topic][0]:
            leads[topic] = priority, message

    entries = _claims(enumerate(journal.splitlines(), 1), today)
    # Latest correction wins even for multiple entries under the same date.
    for day, number, claim in reversed(sorted(entries, key=lambda row: row[0])):
        changed = _CHANGE.search(claim)
        signal = changed or _SIGNAL.search(claim)
        facts = dict(_facts(claim))
        if not signal and not facts:
            continue
        words = _terms(claim)
        path = _match(vault, claim, words, facts)
        source = _pointer('Journal.md', number)
        if not path:
            if signal and words:
                offer(3, frozenset(words), f'Missing? {source} — no clear topical note.')
            continue
        note = vault[path]
        if note.updated and day < note.updated:
            continue
        if facts and all((path, key) in seen for key in facts):
            continue
        covered = bool(facts)
        for key, value in facts.items():
            if (path, key) in seen:
                continue
            seen.add((path, key))
            known = note.facts.get(key, {})
            if value not in known:
                covered = False
            if len(known) == 1 and value not in known:
                pointer = _pointer(path, next(iter(known.values())))
                reason = 'different versions' if key[0] == 'version' else 'opposite instructions'
                offer(0, path, f'Conflict? {source} and {pointer} — {reason}.')
        if covered:
            continue
        missing = words - note.terms
        if changed and missing:
            offer(1, path, f'Stale? {source} may supersede advice in {_pointer(path)}.')
        elif signal and len(missing) >= 3 and 2 * len(missing) >= len(words):
            offer(2, path, f'Missing? {source} may add a finding to {_pointer(path)}.')

    for path, note in vault.items():
        if note.temporary and note.updated and (today - note.updated).days >= 90:
            offer(4, path, f'Stale? {_pointer(path, note.temporary)} — time-sensitive advice, 90+ days old.')
    return ['- ' + text for _, text in sorted(leads.values(), key=lambda row: row[0])[:10]]


_START = '<!-- omp-obsidian:review '
_END = '<!-- /omp-obsidian:review -->'


def _digest(body):
    return hashlib.sha256(body.encode()).hexdigest()


def _merge(previous, body):
    block = f'{_START}{_digest(body)} -->\n{body}{_END}'
    if previous is None:
        return '# Knowledge review\n\n' + block + '\n'
    prefix, _, rest = previous.partition(_START)
    checksum, _, rest = rest.partition(' -->\n')
    old, _, suffix = rest.partition(_END)
    if (previous.count(_START) != 1 or rest.count(_END) != 1 or _END in prefix
            or checksum != _digest(old)):
        raise ValueError('Knowledge review.md has manual edits or no generated block; move it aside before regenerating.')
    return prefix + block + suffix


def _optional(path):
    try:
        return read_text(path)
    except FileNotFoundError:
        return None


def review(args):
    root = args.vault
    today = datetime.now(timezone.utc).date()
    leads = _leads(_optional(root / 'Journal.md') or '', notes(root), today)
    misses = search.miss_summary(root)
    body = '\n'.join([
        'Leads only. Verify against sources before changing notes. Keep manual comments outside this block.',
        '', '## Recent journal (14 days) and aging notes', '',
        *(leads or ['No leads.']), '', '## Search (14 days)', '',
        *(misses[:10] or ['No recurring issues.']), '', '## Weekly retrieval', '',
        benchmark.review_line(root, today), '',
    ])
    if args.dry_run:
        print(body, end='')
    else:
        path = root / 'Knowledge review.md'
        previous = _optional(path)
        report = _merge(previous, body)
        if previous != report:
            atomic_write(path, report)
        print(f'Knowledge review.md: {len(leads)} note leads.')
    return 0


def register(subparsers):
    for command, func, help_text in (
        ('review', review, 'Review recent journal entries, aging notes and retrieval quality'),
        ('check', benchmark.check, 'Check semantic retrieval against Benchmarks.json'),
    ):
        parser = subparsers.add_parser(command, help=help_text)
        parser.add_argument('--dry-run', action='store_true', help='Print results without publishing them')
        parser.set_defaults(func=func)
