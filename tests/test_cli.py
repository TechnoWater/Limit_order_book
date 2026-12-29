"""Tests for the command-line entry points."""

import io
import unittest
from contextlib import redirect_stderr, redirect_stdout

from lob import __version__
from lob.cli import main


class CliTests(unittest.TestCase):
    def test_demo_command_prints_full_walkthrough(self):
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            exit_code = main(["demo"])
        output = buffer.getvalue()

        self.assertEqual(exit_code, 0)
        self.assertIn("1) Seed a two-sided book", output)
        self.assertIn("O00000006: filled (filled 8/8, avg price 10107.50)", output)
        self.assertIn("T00000005:  4 @ 10050", output)
        self.assertIn("O00000005: canceled (10 unfilled)", output)
        self.assertIn(
            "Final book:\n"
            "    asks  10120 x 1 (1)   10150 x 4 (1)\n"
            "    bids  9900 x 5 (1)",
            output,
        )
        self.assertIn("Trade tape (6 executions, oldest first)", output)

    def test_version_flag(self):
        buffer = io.StringIO()
        with redirect_stdout(buffer), self.assertRaises(SystemExit) as ctx:
            main(["--version"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn(f"lob {__version__}", buffer.getvalue())

    def test_serve_rejects_invalid_port(self):
        with (
            redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as ctx,
        ):
            main(["serve", "--port", "0"])
        self.assertEqual(ctx.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
