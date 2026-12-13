import io
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from omp_obsidian.__main__ import main
from omp_obsidian.core import atomic_write, notes, read_text, state_dir


class VaultTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.root = self.home / "vault"
        env = patch.dict(os.environ, HOME=str(self.home), OMP_OBSIDIAN_VAULT=str(self.root),
                         XDG_STATE_HOME=str(self.home / "state"))
        env.start()
        self.addCleanup(env.stop)

    def cli(self, *args, success=True):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(list(args))
        if success:
            self.assertEqual(code, 0, err.getvalue())
            return out.getvalue()
        self.assertNotEqual(code, 0, out.getvalue())
        self.assertEqual(out.getvalue(), "")
        return err.getvalue()

    def test_vault_selection(self):
        del os.environ["OMP_OBSIDIAN_VAULT"]
        self.cli("init")
        default = self.home / "Documents" / "OMP Knowledge"
        self.assertTrue((default / "Home.md").is_file())
        os.environ["OMP_OBSIDIAN_VAULT"] = str(default)
        self.cli("--vault", str(self.root), "init")
        self.cli("--vault", str(self.root), "log", "Separate vault")
        self.assertNotIn("Separate vault", self.cli("note", "Journal"))
        self.assertIn("Separate vault", read_text(self.root / "Journal.md"))

    def test_adoption_is_explicit_and_never_overwrites(self):
        self.root.mkdir()
        home = self.root / "Home.md"
        home.write_text("original", encoding="utf-8")
        self.cli("init", success=False)
        self.assertEqual(list(self.root.iterdir()), [home])
        self.cli("init", "--adopt")
        self.assertEqual(self.cli("note", "Home"), "original")
        example = next((self.root / "Notes").rglob("*.md"))
        example.unlink()
        self.cli("init")
        self.assertFalse(example.exists())
        self.assertEqual(read_text(home), "original")

    def test_incomplete_or_corrupt_vault_is_not_reseeded(self):
        self.cli("init")
        journal = self.root / "Journal.md"
        journal.unlink()
        self.cli("init", "--adopt", success=False)
        self.cli("log", "new entry", success=False)
        self.assertFalse(journal.exists())
        journal.touch()
        marker = self.root / ".omp-obsidian"
        marker.write_text("future-format", encoding="utf-8")
        self.cli("init", success=False)
        self.cli("log", "new entry", success=False)
        self.assertEqual(read_text(marker), "future-format")
        self.assertEqual(read_text(journal), "")

    def test_adoption_preflights_all_paths(self):
        self.root.mkdir()
        conflict = self.root / "Notes"
        conflict.touch()
        self.cli("init", "--adopt", success=False)
        self.assertEqual(list(self.root.iterdir()), [conflict])

    def test_exact_note_and_ambiguous_title(self):
        self.cli("init")
        note = self.root / "Notes" / "Topic name.md"
        note.write_text("current", encoding="utf-8")
        archive = self.root / "Archive" / note.name
        archive.write_text("old", encoding="utf-8")
        self.assertEqual(self.cli("note", "Topic name"), "current")
        self.assertEqual(self.cli("note", "Archive/Topic name.md"), "old")
        self.cli("note", "Topic", success=False)
        self.cli("note", "topic name", success=False)
        duplicate = self.root / "sub" / note.name
        duplicate.parent.mkdir()
        duplicate.write_text("other", encoding="utf-8")
        self.assertIn("sub/Topic name.md", self.cli("note", "Topic name", success=False))
        self.assertEqual(self.cli("note", "Notes/Topic name"), "current")
        (self.root / note.name).write_text("root note", encoding="utf-8")
        self.assertIn("./Topic name.md", self.cli("note", "Topic name", success=False))
        self.assertEqual(self.cli("note", "./Topic name.md"), "root note")

    def test_search_boundary_and_direct_review(self):
        self.cli("init")
        before = notes(self.root)
        for name in ("Archive/Old.md", ".local/Hidden.md", ".secret.md", "Knowledge review.md",
                     "Nested/New.md", "Nested/Not markdown.txt"):
            path = self.root / name
            path.parent.mkdir(exist_ok=True)
            path.write_text("details", encoding="utf-8")
        self.assertEqual(notes(self.root), {**before, "Nested/New.md": "details"})
        self.assertTrue({"Home.md", "Journal.md", "Knowledge review.md"}.isdisjoint(before))
        self.assertEqual(self.cli("note", "Knowledge review"), "details")
        for title in (".secret", ".local/Hidden", "../Journal", "/Home", "Notes/../Home", "..\\Home",
                      "./../Journal", "./.secret", ".//Home"):
            with self.subTest(title=title):
                self.cli("note", title, success=False)

    def test_symlinks_are_neither_read_nor_written_through(self):
        outside = self.home / "outside"
        outside.mkdir()
        secret = outside / "Private.md"
        secret.write_text("untouched", encoding="utf-8")
        self.root.symlink_to(outside, target_is_directory=True)
        self.cli("--vault", str(self.root / "inside"), "init", success=False)
        self.assertFalse((outside / "inside").exists())
        self.root.unlink()
        self.cli("init")
        linked = self.root / "Linked"
        linked.symlink_to(outside, target_is_directory=True)
        (self.root / "Alias.md").symlink_to(secret)
        self.cli("note", "Alias", success=False)
        self.cli("note", "Linked/Private", success=False)
        self.assertNotIn("untouched", notes(self.root).values())
        with self.assertRaises(ValueError):
            atomic_write(linked / secret.name, "replacement")
        journal = self.root / "Journal.md"
        journal.unlink()
        journal.symlink_to(secret)
        self.cli("log", "private", success=False)
        self.assertEqual(read_text(secret), "untouched")

    def test_journal_append_and_read_only_handoff(self):
        self.cli("init")
        start = self.cli("note", "Journal")
        self.cli("log", "First", "entry")
        self.cli("log", "Second entry")
        self.cli("log", "   ", success=False)
        journal = self.cli("note", "Journal")
        self.assertTrue(journal.startswith(start))
        entries = re.findall(r"^## \d{4}-\d\d-\d\d \d\d:\d\d:\d\d\n\n(.+)$", journal[len(start):], re.M)
        self.assertEqual(entries, ["First entry", "Second entry"])
        self.assertIn("not generated", self.cli("handoff"))
        self.assertFalse((self.root / "Knowledge review.md").exists())
        self.assertEqual(self.cli("note", "Journal"), journal)

    def test_state_is_private_per_vault_and_outside_it(self):
        self.cli("init")
        state = state_dir(self.root, create=False)
        self.assertFalse(state.exists())
        self.assertEqual(state_dir(self.root), state)
        self.assertNotEqual(state_dir(self.home / "other"), state)
        self.assertFalse(state.is_relative_to(self.root))
        if os.name == "posix":
            self.assertEqual(state.stat().st_mode & 0o777, 0o700)
        os.environ["XDG_STATE_HOME"] = str(self.root / "state")
        with self.assertRaises(ValueError):
            state_dir(self.root)
        self.assertFalse((self.root / "state").exists())

    def test_failed_atomic_write_keeps_prior_content(self):
        target = self.home / "record"
        atomic_write(target, "prior")
        with self.assertRaises(UnicodeEncodeError):
            atomic_write(target, "invalid\ud800")
        self.assertEqual(read_text(target), "prior")
        self.assertEqual(list(self.home.iterdir()), [target])
