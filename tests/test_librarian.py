import io
import json
import os
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

from omp_obsidian import benchmark, librarian, search
from omp_obsidian.core import state_dir


class VaultTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(home), XDG_STATE_HOME=str(home / 'state')))
        self.root = home / 'vault'
        (self.root / 'Notes').mkdir(parents=True)
        self.args = Namespace(vault=self.root, dry_run=False)
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.errors = self.enterContext(redirect_stderr(io.StringIO()))

    def write(self, name, body):
        path = self.root / name
        path.write_text(body, encoding='utf-8')
        return path


class ReviewTests(VaultTest):
    def test_current_claims_only_and_exact_references(self):
        journal = '''Decision: undated example
## 2025-01-01
Decision: expired example
## 2025-02-30
Decision: impossible date
## 2025-03-19 11:11:11
Decision: future example
## 2025-03-18
> Decision: quote
```
Decision: sample
```
Maybe use another tool.
Widget upgraded to v4.0.
Decision: encrypt all records.
Decision: encrypt all records.
'''
        notes = {'Notes/Settings.md': '''---
aliases: [Widget]
updated: 2024-12-01
---
Widget version v3.0.
## History
Widget version v4.0.''',
                 'Notes/Plan.md': '---\nupdated: 2024-12-18\n---\nTemporary workaround.',
                 'Notes/Rules.md': '---\nupdated: 2024-01-01\n---\n## Sources\nTemporary.'}
        lines = librarian._leads(journal, notes, date(2025, 3, 18))
        self.assertEqual(len(lines), 3)
        self.assertIn('Conflict?', lines[0])
        self.assertIn('Journal.md:14', lines[0])
        self.assertIn('Notes/Settings.md:5', lines[0])
        self.assertIn('Missing? `Journal.md:16`', lines[1])
        self.assertIn('Stale? `Notes/Plan.md:4`', lines[2])

    def test_newer_correction_resolves_conflict(self):
        journal = '## 2025-01-01\nNever enable telemetry.\n'
        notes = {'Notes/Privacy.md': 'Always enable telemetry.'}
        day = date(2025, 1, 1)
        self.assertIn('opposite instructions', librarian._leads(journal, notes, day)[0])
        self.assertFalse(librarian._leads(journal + 'Always enable telemetry.', notes, day))
        notes['Notes/Privacy.md'] = '---\nupdated: 2025-01-02\n---\nAlways enable telemetry.'
        self.assertFalse(librarian._leads(journal, notes, date(2025, 1, 2)))

    def test_publication_is_bounded_private_and_preserves_manual_text(self):
        day = datetime.now(timezone.utc).date()
        entries = ''.join(f'Decision: unique{i} confidential detail.\n' for i in range(30))
        journal = self.write('Journal.md', f'## {day}\n{entries}')
        path = self.root / 'Knowledge review.md'
        self.args.dry_run = True
        librarian.review(self.args)
        self.assertFalse(path.exists())
        self.args.dry_run = False
        librarian.review(self.args)
        text = path.read_text(encoding='utf-8')
        self.assertEqual(text.count('Missing?'), 10)
        self.assertNotIn('confidential', text)
        os.utime(path, (123456, 123456))
        librarian.review(self.args)
        self.assertEqual(path.stat().st_mtime, 123456)
        path.write_text(text + 'Personal annotation.\n', encoding='utf-8')
        journal.write_text('', encoding='utf-8')
        librarian.review(self.args)
        text = path.read_text(encoding='utf-8')
        self.assertIn('Personal annotation.', text)
        self.assertNotIn('Missing?', text)
        for edited in ('My own review.', text.replace('No leads.', 'My edit.')):
            path.write_text(edited, encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'manual edits'):
                librarian.review(self.args)
            self.assertEqual(path.read_text(encoding='utf-8'), edited)

    def test_filename_cannot_break_review_line_or_code_span(self):
        notes = {'Notes/Plan`\n# Fake\x1b.md': '---\nupdated: 2024-01-01\n---\nTemporary workaround.'}
        lead, = librarian._leads('', notes, date(2025, 1, 2))
        self.assertTrue(lead.isprintable())
        self.assertIn(r'`Notes/Plan\u0060\u000a# Fake\u001b.md:4`', lead)

    def test_matching_version_is_not_stale_after_correction(self):
        notes = {'Notes/Engine.md': 'Engine version v3.0.'}
        journal = '## 2025-01-02\nCorrection: Engine migrated to v3.0.'
        self.assertFalse(librarian._leads(journal, notes, date(2025, 1, 2)))


class BenchmarkTests(VaultTest):
    def setUp(self):
        super().setUp()
        self.name = 'Notes/Colors.md'
        self.note = self.write(self.name, '# Colors\nUse blue [42].\n')
        self.positive = dict(query='Which hue?', path=self.name, evidence='BLUE [42]')
        self.negative = dict(query='Are frogs mammals?', negative=True)
        self.write('Benchmarks.json', json.dumps([self.positive, self.negative]))
        self.hit = (self.name, 2, 'Use blue [42].', 0.9)
        self.other = ('Notes/Other.md', 2, 'Use blue [42].', 0.95)
        self.state = state_dir(self.root, create=False) / 'benchmark.json'

    def run_check(self, results):
        with patch.object(search, 'semantic', return_value=results):
            return benchmark.check(self.args)

    def test_review_renders_only_bounded_status_and_miss_counts(self):
        self.args.dry_run = True
        self.assertEqual(self.run_check([[self.hit], []]), 0)
        self.assertFalse(self.state.exists())
        self.args.dry_run = False
        self.assertEqual(self.run_check([[], []]), 1)
        search.record(self.root, 'confidential miss', 'miss')
        librarian.review(self.args)
        report = (self.root / 'Knowledge review.md').read_text(encoding='utf-8')
        self.assertIn('regressed', report)
        self.assertIn('top 3 0/1', report)
        self.assertNotIn('No recurring issues.', report)
        self.assertNotIn('confidential', report)
        self.assertNotIn(self.positive['query'], report)
        self.assertIn('Stale report', benchmark.review_line(self.root, date.max))

    def test_rank_loss_is_sticky_even_after_reorder_and_dry_run(self):
        self.assertEqual(self.run_check([[self.hit], []]), 0)
        original = self.state.read_bytes()
        self.assertNotIn(b'Which hue', original)
        self.assertNotIn(b'BLUE', original)
        self.write('Benchmarks.json', json.dumps([self.negative, self.positive]))
        self.args.dry_run = True
        self.assertEqual(self.run_check([[], [self.other, self.hit]]), 1)
        self.assertEqual(self.state.read_bytes(), original)
        self.args.dry_run = False
        for _ in range(2):
            self.assertEqual(self.run_check([[], [self.other, self.hit]]), 1)
        self.assertIn('rank 1 fell to 2', self.errors.getvalue())
        self.assertIn('regressed', benchmark.review_line(self.root, date.today()))
        self.assertEqual(self.run_check([[], [self.hit]]), 0)

    def test_found_any_counts_evidence_below_top_three_without_relaxing_gate(self):
        others = [(f'Notes/Draft{i}.md', 1, 'Draft', 0.95) for i in range(4)]
        self.assertEqual(self.run_check([[*others, self.hit], []]), 1)
        summary = benchmark.review_line(self.root, date.today())
        self.assertIn('top 3 0/1, correct found anywhere 1/1', summary)
        self.assertEqual(self.run_check([[*others, self.other], []]), 1)
        self.assertIn('correct found anywhere 0/1', benchmark.review_line(self.root, date.today()))

    def test_legacy_report_does_not_invent_unmeasured_counts(self):
        day = date.today()
        latest = dict(status='ok', total=4, top1=3, top3=3, negatives=1, rejected=1)
        state_dir(self.root)
        self.state.write_text(json.dumps(dict(date=day.isoformat(), latest=latest, baseline={})))
        summary = benchmark.review_line(self.root, day)
        self.assertIn('top 3 3/4', summary)
        self.assertNotIn('found anywhere', summary)

    def test_wrong_passage_ahead_or_alone_fails_but_later_only_counts(self):
        self.write('Notes/Draft.md', '# Old plan\nUse green [9].\n')
        wrong = ('Notes/Draft.md', 2, 'Use green [9].', 0.92)
        case = dict(self.positive, wrong='GREEN   [9]')
        self.write('Benchmarks.json', json.dumps([case]))
        for hits in ([wrong], [self.other, wrong, self.hit]):
            self.assertEqual(self.run_check([hits]), 1)
            self.assertIn('Wrong ahead 1/1', benchmark.review_line(self.root, date.today()))
        self.assertIn('wrong passage at rank 2', self.errors.getvalue())
        self.assertEqual(self.run_check([[self.hit, wrong]]), 0)
        librarian.review(self.args)
        report = (self.root / 'Knowledge review.md').read_text(encoding='utf-8')
        self.assertIn('Wrong ahead 0/1, wrong found anywhere 1/1', report)
        for text in (self.state.read_text(), report, self.errors.getvalue()):
            self.assertNotIn('green', text.casefold())

    def test_adding_wrong_preserves_original_rank_and_checks_returned_window(self):
        self.assertEqual(self.run_check([[self.hit], []]), 0)
        self.write('Notes/Other.md', '# Draft\nUse blue [42].' + ' Later.' * 100 + ' Use red.\n')
        self.write('Benchmarks.json', json.dumps([dict(self.positive, wrong='Use red')]))
        self.assertEqual(self.run_check([[self.other, self.hit]]), 1)
        self.assertIn('rank 1 fell to 2', self.errors.getvalue())
        self.assertIn('wrong found anywhere 0/1', self.output.getvalue())

    def test_wrong_requires_a_distinct_searchable_passage_on_a_positive_case(self):
        for wrong in ('', 123, 'blue  [42]', 'Use blue', 'missing'):
            with self.subTest(wrong=wrong):
                self.write('Benchmarks.json', json.dumps([dict(self.positive, wrong=wrong)]))
                self.assertEqual(self.run_check([[self.hit]]), 2)
        self.assertIn('wrong passage absent', self.errors.getvalue())
        self.write('Benchmarks.json', json.dumps([self.positive, dict(self.negative, wrong='blue')]))
        self.assertEqual(self.run_check([[self.hit], []]), 2)

    def test_evidence_must_be_in_returned_window_of_long_line(self):
        prefix = 'Unrelated material. ' * 15
        self.note.write_text('# Colors\n' + prefix + 'Use blue\t  [42].\n', encoding='utf-8')
        early = (self.name, 2, prefix[:180], 0.98)
        self.assertEqual(self.run_check([[early], []]), 1)
        self.assertEqual(self.run_check([[self.hit], []]), 0)

    def test_line_evidence_moves_and_negative_must_abstain(self):
        self.note.write_text('Blue only\nDecoy\nUse blue [42].\n', encoding='utf-8')
        moved = (self.name, 3, 'Use blue [42].', 0.9)
        self.assertEqual(self.run_check([[self.hit], []]), 1)
        self.assertEqual(self.run_check([[moved], [self.hit]]), 1)
        self.assertEqual(self.run_check([[moved], []]), 0)
        self.note.unlink()
        self.assertEqual(self.run_check([[moved], []]), 1)
        self.assertIn('supporting line absent', self.errors.getvalue())

    def test_invalid_file_and_unavailable_model_do_not_lower_baseline(self):
        self.assertEqual(self.run_check([[self.hit], []]), 0)
        for invalid in ('[\n}', '[]', '[{"query":"invalid"}]'):
            self.write('Benchmarks.json', invalid)
            self.assertEqual(benchmark.check(self.args), 2)
        self.assertIn('Benchmarks.json:2:1', self.errors.getvalue())
        self.assertIn('case 1', self.errors.getvalue())
        self.write('Benchmarks.json', json.dumps([self.positive, self.negative]))
        with patch.object(search, 'semantic', side_effect=RuntimeError('private data')):
            self.assertEqual(benchmark.check(self.args), 2)
        self.assertNotIn('private data', self.errors.getvalue())
        self.assertIn('unavailable', benchmark.review_line(self.root, date.today()))
        self.assertEqual(self.run_check([[self.other, self.hit], []]), 1)
