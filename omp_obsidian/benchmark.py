"""Score the ordinary semantic search against local, line-specific evidence."""

import hashlib
import json
import sys
from datetime import date, datetime, timezone
from pathlib import PurePosixPath

from . import search
from .core import atomic_write, notes, read_text, state_dir

_MAX_CASES = 200


def _cases(root):
    try:
        data = json.loads(read_text(root / 'Benchmarks.json'))
    except FileNotFoundError:
        raise ValueError('Benchmarks.json not found; add at least one positive case.') from None
    except json.JSONDecodeError as exc:
        raise ValueError(f'Benchmarks.json:{exc.lineno}:{exc.colno}: {exc.msg}') from None
    except (UnicodeError, RecursionError):
        raise ValueError('Benchmarks.json: expected a UTF-8 JSON array.') from None
    if not isinstance(data, list) or not 1 <= len(data) <= _MAX_CASES:
        raise ValueError(f'Benchmarks.json: expected an array of 1 to {_MAX_CASES} cases.')
    seen = set()
    for number, case in enumerate(data, 1):
        label = f'Benchmarks.json case {number}: '
        if not isinstance(case, dict) or not (
            case.keys() in ({'query', 'path', 'evidence'}, {'query', 'path', 'evidence', 'wrong'}) or
            (case.keys() == {'query', 'negative'} and case['negative'] is True)
        ):
            raise ValueError(label + 'expected query, path and evidence (optional wrong), '
                             'or query and negative: true.')
        for key, value in case.items():
            if key == 'negative':
                continue
            if not isinstance(value, str) or not value.strip() or not value.isprintable():
                raise ValueError(label + f'{key} must be a non-empty single-line string.')
        if 'path' in case:
            path = PurePosixPath(case['path'])
            if (path.is_absolute() or '..' in path.parts or '\\' in case['path'] or
                    str(path) != case['path'] or path.suffix.lower() != '.md'):
                raise ValueError(label + 'expected a vault-relative Markdown path using /.')
            if 'wrong' in case and _normalize(case['wrong']) == _normalize(case['evidence']):
                raise ValueError(label + 'wrong must be distinct from evidence.')
        query = case['query'].strip().casefold()
        if query in seen:
            raise ValueError(label + 'duplicate query.')
        seen.add(query)
    if not any('path' in case for case in data):
        raise ValueError('Benchmarks.json: include at least one positive case.')
    return data


def _normalize(text):
    return ' '.join(text.split()).casefold()


def _wrong_rank(vault, target, lines, phrase, hits, number):
    if any(phrase in vault[target][n - 1] for n in lines):
        raise ValueError(f'Benchmarks.json case {number}: wrong must be on a separate line.')
    if not any(phrase in line for body in vault.values() for line in body):
        raise ValueError(f'Benchmarks.json case {number}: wrong passage absent from searchable notes.')
    for rank, (path, n, snippet, _) in enumerate(hits[:5], 1):
        body = vault.get(path, ())
        if 1 <= n <= len(body) and phrase in body[n - 1] and phrase in _normalize(snippet):
            return rank
    return None


def _measure(root, cases, baseline):
    # The retriever receives only queries. Never open a path supplied by a hit.
    results = search.semantic(root, [case['query'] for case in cases])
    vault = {path: [_normalize(line) for line in body.splitlines()]
             for path, body in notes(root).items()}
    ranks = {}
    failures = []
    outside_top3 = []
    negatives = false_hits = 0
    annotated = wrong_ahead = wrong_any = 0
    for number, (case, hits) in enumerate(zip(cases, results, strict=True), 1):
        if case.get('negative'):
            negatives += 1
            if hits:
                false_hits += 1
                failures.append(f'Case {number}: unrelated query returned results.')
            continue
        target = case['path']
        phrase = _normalize(case['evidence'])
        lines = {n for n, line in enumerate(vault.get(target, ()), 1) if phrase in line}
        # One long source line can produce multiple independently ranked passages.
        rank = next((i for i, (path, line, snippet, _) in enumerate(hits[:5], 1)
                     if path == target and line in lines and phrase in _normalize(snippet)), None)
        if 'wrong' in case:
            annotated += 1
            wrong = _wrong_rank(vault, target, lines, _normalize(case['wrong']), hits, number)
            if wrong is not None:
                wrong_any += 1
                if rank is None or wrong < rank:
                    wrong_ahead += 1
                    failures.append(f'Case {number}: wrong passage at rank {wrong} ahead of '
                                    f'evidence ({rank or "outside top 5"}).')
        # Neither reordering nor annotating a case should reset its existing baseline.
        identity = {k: case[k] for k in ('query', 'path', 'evidence')}
        key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        ranks[key] = rank
        previous = baseline.get(key)
        if rank is None or rank > 3:
            outside_top3.append(str(number))
        if not lines:
            failures.append(f'Case {number}: supporting line absent from searchable notes.')
        elif previous and (rank is None or rank > previous):
            failures.append(f'Case {number}: rank {previous} fell to {rank or "outside top 5"}.')
    top3 = sum(r is not None and r <= 3 for r in ranks.values())
    if top3 * 10 < 7 * len(ranks):
        failures.append('Fewer than 70% of positive cases have evidence in the top 3. '
                        'Inspect cases: ' + ', '.join(outside_top3) + '.')
    report = dict(status='regressed' if failures else 'ok', total=len(ranks),
                  top1=sum(r == 1 for r in ranks.values()), top3=top3,
                  found_any=sum(r is not None for r in ranks.values()),
                  annotated=annotated, wrong_ahead=wrong_ahead, wrong_any=wrong_any,
                  negatives=negatives, rejected=negatives - false_hits)
    return report, ranks, failures


def _load(path):
    try:
        state = json.loads(read_text(path))
    except FileNotFoundError:
        return {}
    except (ValueError, RecursionError):
        raise ValueError('Unreadable benchmark state; preserving existing baseline.') from None
    baseline = state.get('baseline') if isinstance(state, dict) else None
    if not isinstance(baseline, dict) or any(
        rank is not None and (type(rank) is not int or not 1 <= rank <= 5)
        for rank in baseline.values()
    ):
        raise ValueError('Invalid benchmark baseline; refusing to replace it.')
    return state


def _summary(report):
    status = report['status']
    counts = ('total', 'top1', 'top3', 'rejected', 'negatives')
    # Older reports may not include these counts.
    if 'found_any' in report:
        counts += ('found_any',)
    if 'annotated' in report:
        counts += ('annotated', 'wrong_ahead', 'wrong_any')
    if status not in ('ok', 'regressed') or not all(
        type(report.get(k)) is int and 0 <= report[k] <= _MAX_CASES
        for k in counts
    ):
        return 'Semantic benchmark unavailable. Run `omp-obsidian check --dry-run`.'
    text = (f"Semantic benchmark {status}: top 1 {report['top1']}/{report['total']}, "
            f"top 3 {report['top3']}/{report['total']}, ")
    if 'found_any' in report:
        text += f"correct found anywhere {report['found_any']}/{report['total']}, "
    text += f"unrelated rejected {report['rejected']}/{report['negatives']}."
    if report.get('annotated'):
        text += (f" Wrong ahead {report['wrong_ahead']}/{report['annotated']}, "
                 f"wrong found anywhere {report['wrong_any']}/{report['annotated']}.")
    if status == 'regressed':
        text += ' Inspect `omp-obsidian check --dry-run`.'
    return text


def review_line(root, today):
    try:
        state = _load(state_dir(root, create=False) / 'benchmark.json')
        if not state:
            return 'No benchmark recorded. Run `omp-obsidian check` weekly.'
        age = (today - date.fromisoformat(state['date'])).days
        summary = _summary(state['latest'])
        return ('Stale report. ' if age > 9 else '') + summary
    except (KeyError, TypeError, ValueError, OSError):
        return 'Unreadable benchmark report. Inspect `omp-obsidian check --dry-run`.'


def check(args):
    root = args.vault
    path = state_dir(root, create=not args.dry_run) / 'benchmark.json'
    baseline = _load(path).get('baseline', {})
    try:
        cases = _cases(root)
        report, ranks, failures = _measure(root, cases, baseline)
    except (ImportError, RuntimeError, OSError, ValueError) as exc:
        report = {'status': 'unavailable'}
        # Model errors can include private input. Show only our schema diagnostics.
        if isinstance(exc, ValueError) and str(exc).startswith('Benchmarks.json'):
            print(exc, file=sys.stderr)
        else:
            print('Cannot measure retrieval. Check local semantic setup and vault access.', file=sys.stderr)
        code = 2
    else:
        for failure in failures:
            print(failure, file=sys.stderr)
        code = int(bool(failures))
        if not failures:
            baseline.update(ranks)
    print(_summary(report))
    if not args.dry_run:
        state = dict(date=datetime.now(timezone.utc).date().isoformat(), latest=report, baseline=baseline)
        atomic_write(path, json.dumps(state, sort_keys=True) + '\n')
    return code
