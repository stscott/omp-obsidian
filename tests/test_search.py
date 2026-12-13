import argparse
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta
from io import StringIO
import os
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from omp_obsidian import search
from omp_obsidian.core import state_dir


class SearchTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        for key, path in (("HOME", home), ("XDG_CACHE_HOME", home / "cache"),
                          ("XDG_STATE_HOME", home / "state")):
            if key in os.environ:
                self.addCleanup(os.environ.__setitem__, key, os.environ[key])
            else:
                self.addCleanup(os.environ.pop, key)
            os.environ[key] = str(path)
        self.root = home / "vault"
        self.notes = self.root / "Notes"
        self.notes.mkdir(parents=True)
        self.model = home / "cache" / "omp-obsidian" / "bge-small-en-v1.5"
        self.parser = argparse.ArgumentParser()
        search.register(self.parser.add_subparsers())

    def find(self, *words):
        args = self.parser.parse_args(["find", *words])
        args.vault = self.root
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = args.func(args)
        return status, out.getvalue(), err.getvalue()

    def test_ranked_evidence_across_lines_and_titles(self):
        (self.notes / "A.md").write_text("yellow\nfruit\n")
        (self.notes / "B.md").write_text("tree\nYellow fruit\n")
        (self.notes / "Fruit.md").write_text("tree\nripe\nyellow\n")
        (self.notes / "Missing.md").write_text("fruit\n")
        (self.root / "Archive").mkdir()
        (self.root / "Archive" / "Old.md").write_text("yellow fruit")
        status, out, err = self.find("yellow", "FRUIT")
        self.assertEqual((status, err), (0, ""))
        self.assertEqual(out.splitlines(), ["Notes/Fruit.md:3: yellow", "Notes/B.md:2: Yellow fruit",
                                            "Notes/A.md:1: yellow", "Notes/A.md:2: fruit"])
        self.assertEqual(search.miss_summary(self.root), [])

    def test_control_characters_cannot_forge_citations(self):
        (self.notes / "Résumé\nForged.md").write_text("\x1b[2Kapple\u202e")
        status, out, _ = self.find("--literal", "apple")
        self.assertEqual(status, 0)
        self.assertEqual(out.splitlines(), [r"Notes/Résumé\nForged.md:1: \x1b[2Kapple\u202e"])
        status, out, _ = self.find("--literal", "résumé")
        self.assertEqual(status, 0)
        self.assertEqual(out.splitlines(), [r"Notes/Résumé\nForged.md: [title]"])

    def test_long_line_unicode_and_flag_like_term(self):
        line = "Straße " * 150 + "--files " + "x" * 300 + " ENDPOINT"
        (self.notes / "Flags.md").write_text(line)
        status, out, _ = self.find("--literal", "--", "--files", "endpoint", "STRASSE")
        self.assertEqual(status, 0)
        self.assertIn("Straße", out)
        self.assertIn("--files", out)
        self.assertIn("ENDPOINT", out)
        self.assertLessEqual(len(out.split(": ", 1)[1].strip()), 180)

    def test_private_and_offline_misses(self):
        self.assertEqual(self.find("--private", "--literal", "backup")[0], 1)
        self.assertEqual(self.find("--private", "--semantic", "backup")[0], 1)
        self.assertEqual(search.miss_summary(self.root), [])
        self.assertEqual(self.find("--literal", "backup")[0], 1)
        status, out, err = self.find("backup")
        self.assertEqual((status, out), (1, ""))
        self.assertIn("omp-obsidian model", err)
        self.assertFalse(self.model.exists())
        summary = "\n".join(search.miss_summary(self.root))
        self.assertIn("No results", summary)
        self.assertIn("Semantic search unavailable", summary)

    def test_bounded_counters_do_not_store_terms_or_render_unknown_labels(self):
        query = "backup unique-canary-123"
        search.record(self.root, query, "miss")
        search.record(self.root, query, "miss")
        self.assertIn("Storage and backups: 2", search.miss_summary(self.root)[0])
        path = state_dir(self.root) / "search-counts.sqlite"
        self.assertNotIn(b"unique-canary", path.read_bytes())
        today = date.today()
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        with db:
            db.execute("UPDATE counts SET day = ?", ((today - timedelta(days=14)).isoformat(),))
            db.execute("INSERT INTO counts VALUES (?, 'Other', 'miss', 3)",
                       ((today - timedelta(days=13)).isoformat(),))
            db.execute("INSERT INTO counts VALUES (?, '[[untrusted]]', 'miss', 5)", (today.isoformat(),))
        summary = "\n".join(search.miss_summary(self.root))
        self.assertIn("Other: 3", summary)
        self.assertNotIn("Storage", summary)
        self.assertNotIn("untrusted", summary)
        self.assertEqual(search.miss_summary(self.root.parent / "another-vault"), [])

    def test_invalid_cached_model_is_not_loaded_or_repaired_by_search(self):
        self.model.mkdir(parents=True)
        file = self.model / "tokenizer.json"
        file.write_text("invalid")
        with self.assertRaisesRegex(RuntimeError, "omp-obsidian model"):
            search.semantic(self.root, ["trees"])
        self.assertEqual(file.read_text(), "invalid")

    @unittest.skipUnless(os.environ.get("OMP_OBSIDIAN_TEST_MODEL"), "requires local BGE-small assets")
    def test_offline_rank_abstain_refresh_and_recover(self):
        self.model.mkdir(parents=True)
        for name in ("tokenizer.json", "model_quantized.onnx"):
            shutil.copyfile(Path(os.environ["OMP_OBSIDIAN_TEST_MODEL"]) / name, self.model / name)
        note = self.notes / "Orchard.md"
        body = "Apple trees should be pruned in late winter while still dormant."
        note.write_text("---\nkind: guide\n---\n# Maintenance\n" + body)
        (self.notes / "Travel.md").write_text("Train tickets are sold at the station.")
        question = "When should I prune my apple trees?"
        hits, unrelated = search.semantic(self.root, [question, "How do submarines navigate underwater?"])
        self.assertEqual(hits[0][:3], ("Notes/Orchard.md", 5, body))
        self.assertEqual(unrelated, [])
        note.write_text("# Fruit\n" + body)
        status, out, _ = self.find(question)
        self.assertEqual(status, 0)
        self.assertIn("Notes/Orchard.md:2: [semantic suggestion", out)
        self.assertIn("after a literal miss", search.miss_summary(self.root)[0])
        cached = (state_dir(self.root) / "passages.sqlite").read_bytes()
        self.assertNotIn(question.encode(), cached)
        self.assertNotIn(body.encode(), cached)
        note.write_text("Pears are packed in boxes for shipment.")
        self.assertEqual(search.semantic(self.root, [question]), [[]])
        note = note.rename(self.notes / "Orchard\nForged.md")
        note.write_text("\x1b[2K" + body)
        status, out, _ = self.find("--semantic", question)
        self.assertEqual(status, 0)
        self.assertEqual(len(out.splitlines()), 1)
        self.assertIn(r"Notes/Orchard\nForged.md:1:", out)
        self.assertIn(r"\x1b[2K" + body, out)
        note.write_text("Soil moisture should be measured. " * 4 + body +
                        " New tools should be kept clean." * 4)
        hits, = search.semantic(self.root, [question])
        self.assertIn(body, hits[0][2])
