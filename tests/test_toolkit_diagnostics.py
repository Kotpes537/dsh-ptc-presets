import subprocess
import unittest

from toolkit.diagnostics import ImportFailure, check_import


class ImportChecks(unittest.TestCase):
    def test_skipped_even_on_success(self):
        for message in ("skipping profile bundle", "Skipping  profile BUNDLE",
                        "\x1b[31mSkipping\x1b[0m profile bundle: DSH Files"):
            for streams in [(message, ""), ("", message)]:
                with self.subTest(streams=streams), self.assertRaises(ImportFailure):
                    check_import(subprocess.CompletedProcess([], 0, *streams))

    def test_error_and_missing_logs(self):
        for code, stdout, stderr in [(1, "", ""), (0, None, ""), (0, "", None)]:
            with self.subTest(code=code), self.assertRaises(ImportFailure):
                check_import(subprocess.CompletedProcess([], code, stdout, stderr))

    def test_success(self):
        check_import(subprocess.CompletedProcess([], 0, "Imported profile bundle", ""))
