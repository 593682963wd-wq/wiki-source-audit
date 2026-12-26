"""用临时知识库验证覆盖统计、边界及命令行输出。"""

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import wiki_source_audit as tool

TODAY = date(2030, 4, 10)
CLI = Path(tool.__file__).with_name("wiki_source_audit.py")


class AuditTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.raw = self.root / "raw"
        self.wiki = self.root / "wiki"
        self.raw.mkdir()
        self.wiki.mkdir()

    def note(self, header: str, name: str = "note.md") -> None:
        path = self.wiki / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"---\n{header}\n---\nBODY_MARKER\n", encoding="utf-8")

    def run_cli(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-B", str(CLI), *args],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )

    def test_clean_sample_and_due_boundary(self) -> None:
        root = str(CLI.parent / "example")
        result = self.run_cli(root, "--today", TODAY.isoformat(), "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["issues"], [])
        self.assertEqual(report["referenced"], 2)
        self.assertEqual(report["articles"], 1)
        overdue = self.run_cli(root, "--today", "2030-04-11")
        self.assertEqual(overdue.returncode, 1)
        self.assertIn("wiki/chamber.md (review_due)", overdue.stdout)
        self.assertNotIn(root, overdue.stdout)

    def test_distinct_sources_and_missing_articles(self) -> None:
        (self.raw / "data").mkdir()
        (self.raw / "data/温度.MD").write_bytes(b"\xff")
        (self.raw / "extra.md").touch()
        (self.raw / "other.txt").touch()
        self.note("sources: [raw/data/温度.MD, raw/data/温度.MD]", "sub/one.md")
        self.note('sources: raw/data/温度.MD\nnext_review: "2030-04-09"', "two.md")
        (self.wiki / "plain.md").write_text("# No metadata", encoding="utf-8")
        result = tool.audit(self.root, TODAY, [])
        self.assertEqual((result["sources"], result["referenced"]), (2, 1))
        self.assertEqual(result["articles"], 3)
        self.assertEqual(
            result["issues"],
            [
                {"path": "wiki/plain.md", "code": "no_sources"},
                {"path": "wiki/two.md", "code": "overdue", "field": "next_review"},
                {"path": "raw/extra.md", "code": "unreferenced"},
            ],
        )

    def test_invalid_dates_and_mixed_sources(self) -> None:
        (self.raw / "x.md").touch()
        self.note(
            "sources: [raw/x.md, null, [raw/x.md], {id: 5}]\n"
            "review_due: 2030-02-30\nnext_review: 20300410"
        )
        report = tool.audit(self.root, TODAY, [])
        self.assertEqual(report["referenced"], 1)
        self.assertEqual(
            [item["code"] for item in report["issues"]],
            ["invalid_source"] * 3 + ["invalid_date"] * 2,
        )

    def test_exclusions_and_invalid_references(self) -> None:
        for folder in ("Private", "受限", ".hidden", "skip"):
            (self.raw / folder).mkdir()
            (self.raw / folder / "HIDDEN_MARKER.md").touch()
        self.note("sources: []", "draft/HIDDEN_MARKER.md")
        self.note(
            "sources:\n"
            "  - raw/skip/HIDDEN_MARKER.md\n"
            "  - raw/../outside.md\n"
            "  - raw/missing.md\n"
            "  - /ROOT_MARKER/file.md\n"
            "  - 'Q:\\OUTSIDE_MARKER\\note.md'\n"
            "  - raw/Private/HIDDEN_MARKER.md"
        )
        report = tool.audit(self.root, TODAY, ["raw/skip/", "wiki/draft"])
        self.assertEqual(report["skipped"], 5)
        self.assertEqual(report["articles"], 1)
        self.assertEqual(report["sources"], 0)
        self.assertEqual(
            [item["code"] for item in report["issues"]],
            ["invalid_source"] * 6 + ["no_sources"],
        )
        self.assertNotIn("MARKER", json.dumps(report))

    def test_unsafe_entries(self) -> None:
        outside = self.root / "HIDDEN_MARKER.md"
        outside.write_text("---\nreview_due: 2001-01-01\n---\n", encoding="utf-8")
        (self.wiki / "link.md").symlink_to(outside)
        (self.raw / "link.md").symlink_to(outside)
        (self.wiki / "loop").symlink_to(self.root, target_is_directory=True)
        os.link(outside, self.wiki / "hard.md")
        os.mkfifo(self.wiki / "pipe.md")
        (self.wiki / "bad\nname.md").touch()
        self.note("sources: raw/link.md")
        report = tool.audit(self.root, TODAY, [])
        self.assertEqual(report["skipped"], 6)
        self.assertEqual((report["articles"], report["sources"]), (1, 0))
        self.assertEqual(report["issues"][0]["code"], "invalid_source")

    def test_root_and_required_directories_cannot_be_links(self) -> None:
        alias = self.root / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(OSError):
            tool.audit(alias, TODAY, [])
        self.raw.rmdir()
        self.raw.symlink_to(self.wiki, target_is_directory=True)
        with self.assertRaises(OSError):
            tool.audit(self.root, TODAY, [])

    def test_malformed_yaml_does_not_expose_parser_details(self) -> None:
        for index, header in enumerate(
            [
                "sources: [ERROR_MARKER",
                "sources: !!python/tuple [ERROR_MARKER]",
                "sources: &x [ERROR_MARKER]\nother: *x",
                "sources: []\nsources: ERROR_MARKER",
                "sources: " + "[" * 40 + "]" * 40,
                "- ERROR_MARKER",
            ]
        ):
            self.note(header, f"{index}.md")
        for mode in ([], ["--json"]):
            result = self.run_cli(str(self.root), *mode)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertEqual(result.stderr, "")
            self.assertNotIn("MARKER", result.stdout)
            self.assertNotIn(str(self.root), result.stdout)
            if mode:
                self.assertEqual(
                    [i["code"] for i in json.loads(result.stdout)["issues"]],
                    ["invalid_header"] * 6,
                )

    def test_bounded_read_and_no_body_parsing(self) -> None:
        data = b"\xef\xbb\xbf---\r\nsources: []\r\n---\r\n"
        stream = io.BytesIO(data + b"\xff" * 100000)
        self.assertEqual(tool.read_header(stream), {"sources": []})
        self.assertEqual(stream.tell(), len(data))
        stream = io.BytesIO(b"---\n" + b"x" * 100000)
        with self.assertRaises(ValueError):
            tool.read_header(stream)
        self.assertLessEqual(stream.tell(), tool.HEADER_LIMIT + 1)
        for data in (b"---\nabc", b"---\n\xff\n---\n"):
            with self.assertRaises(ValueError):
                tool.read_header(io.BytesIO(data))

    def test_article_read_failure_is_local(self) -> None:
        self.note("sources: []")
        with patch.object(tool, "article_header", side_effect=OSError("ERROR_MARKER")):
            report = tool.audit(self.root, TODAY, [])
        self.assertEqual(
            report["issues"], [{"path": "wiki/note.md", "code": "unreadable"}]
        )

    def test_fatal_input_errors_are_sanitized(self) -> None:
        for args in (
            [str(self.root / "ERROR_MARKER")],
            [str(self.root), "--exclude", "../ERROR_MARKER"],
            [str(self.root), "--today", "ERROR_MARKER"],
            [str(self.root), "--ERROR_MARKER"],
        ):
            result = self.run_cli(*args)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.stdout, "")
            self.assertNotIn("ERROR_MARKER", result.stderr)
            self.assertNotIn(str(self.root), result.stderr)


if __name__ == "__main__":
    unittest.main()
