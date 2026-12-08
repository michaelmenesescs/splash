import os
import tempfile
import unittest
from pathlib import Path

from install.tui import logs


class TailTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "server.log"

    def tail(self, count=3):
        tail = logs.Tail(self.path)
        self.addCleanup(tail.close)
        return tail, tail.start(count)

    def texts(self, lines):
        return [(line.number, line.text) for line in lines]

    def test_the_last_lines_numbered_from_the_files_first(self):
        self.path.write_text("".join(f"line {n}\n" for n in range(1, 101)))
        _, lines = self.tail(3)
        self.assertEqual(
            self.texts(lines), [(98, "line 98"), (99, "line 99"), (100, "line 100")]
        )

    def test_the_last_lines_of_a_file_larger_than_a_block(self):
        line = "x" * 1000
        self.path.write_text("".join(f"{n} {line}\n" for n in range(1, 301)))
        _, lines = self.tail(150)
        self.assertEqual(len(lines), 150)
        self.assertEqual(lines[0].number, 151)
        self.assertTrue(lines[0].text.startswith("151 "))

    def test_appended_lines_follow_and_a_partial_line_waits(self):
        self.path.write_text("one\n")
        tail, _ = self.tail()
        with self.path.open("a") as log:
            log.write("two\nthr")
        self.assertEqual(self.texts(tail.poll()), [(2, "two")])
        self.assertEqual(tail.pending(), "thr")
        with self.path.open("a") as log:
            log.write("ee\n")
        self.assertEqual(self.texts(tail.poll()), [(3, "three")])
        self.assertEqual(tail.poll(), [])

    def test_truncation_is_said_and_read_from_the_start(self):
        self.path.write_text("one\ntwo\nthree\n")
        tail, _ = self.tail()
        self.path.write_text("new\n")
        lines = tail.poll()
        self.assertIsNone(lines[0].number)
        self.assertIn("truncated", lines[0].text)
        self.assertEqual(self.texts(lines[1:]), [(1, "new")])

    def test_a_replaced_file_is_read_to_its_end_then_the_new_one(self):
        self.path.write_text("one\n")
        tail, _ = self.tail()
        with self.path.open("a") as log:
            log.write("two\n")
        os.replace(self.path, self.path.with_name("server.log.1"))
        self.path.write_text("fresh\n")
        lines = tail.poll()
        self.assertEqual(lines[0].text, "two")
        self.assertIsNone(lines[1].number)
        self.assertIn("replaced", lines[1].text)
        self.assertEqual(self.texts(lines[2:]), [(1, "fresh")])

    def test_invalid_utf8_reads_as_replacement_characters(self):
        self.path.write_bytes(b"ok\n\xff\xfe broken \xc3\n")
        _, lines = self.tail()
        self.assertEqual(lines[1].text, "�� broken �")

    def test_a_missing_file_is_waited_for(self):
        tail, lines = self.tail()
        self.assertIsNone(lines[0].number)
        self.assertIn("does not exist yet", lines[0].text)
        self.assertEqual(tail.poll(), [])
        self.path.write_text("here\n")
        lines = tail.poll()
        self.assertIn("appeared", lines[0].text)
        self.assertEqual(self.texts(lines[1:]), [(1, "here")])


if __name__ == "__main__":
    unittest.main()
