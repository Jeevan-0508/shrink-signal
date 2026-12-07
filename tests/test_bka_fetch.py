import importlib.util
import io
import os
import socket
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
from unittest import mock


HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODULE_PATH = os.path.join(HERE, "tools", "3_bka_fetch.py")
SPEC = importlib.util.spec_from_file_location("bka_fetch", MODULE_PATH)
bka_fetch = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bka_fetch)


class Response:
    def __init__(self, body, status=200):
        self.body = body
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size=-1):
        return self.body if size < 0 else self.body[:size]


class BkaFetchTests(unittest.TestCase):
    def test_retry_classification_only_allows_transient_failures(self):
        transient = [
            socket.timeout("timed out"),
            ConnectionResetError("connection reset"),
            urllib.error.HTTPError("url", 408, "timeout", {}, None),
            urllib.error.HTTPError("url", 429, "rate limited", {}, None),
            urllib.error.HTTPError("url", 503, "unavailable", {}, None),
            urllib.error.URLError(socket.timeout("timed out")),
        ]
        permanent = [
            urllib.error.HTTPError("url", 400, "bad request", {}, None),
            urllib.error.HTTPError("url", 404, "not found", {}, None),
            urllib.error.HTTPError("url", 403, "forbidden", {}, None),
            urllib.error.URLError("bad hostname"),
        ]

        for error in transient:
            with self.subTest(error=error):
                self.assertTrue(bka_fetch._is_retryable(error))
        for error in permanent:
            with self.subTest(error=error):
                self.assertFalse(bka_fetch._is_retryable(error))

    def test_transient_failure_is_bounded_and_actionable(self):
        with mock.patch.object(
            bka_fetch.urllib.request, "urlopen", side_effect=TimeoutError("timed out")
        ) as urlopen, mock.patch.object(bka_fetch.time, "sleep") as sleep:
            with self.assertRaisesRegex(RuntimeError, r"after 3 attempts: timed out"):
                bka_fetch._fetch("https://example.test/workbook.xlsx", timeout=7)

        self.assertEqual(urlopen.call_count, 3)
        self.assertEqual(sleep.call_count, 2)

    def test_permanent_http_error_is_not_retried(self):
        error = urllib.error.HTTPError("url", 404, "Not Found", {}, None)
        with mock.patch.object(bka_fetch.urllib.request, "urlopen", side_effect=error) as urlopen:
            with self.assertRaisesRegex(RuntimeError, r"after 1 attempt: HTTP 404 Not Found"):
                bka_fetch._fetch("https://example.test/missing.xlsx", timeout=7)

        self.assertEqual(urlopen.call_count, 1)

    def test_failed_second_download_leaves_existing_pair_unchanged(self):
        with tempfile.TemporaryDirectory() as raw:
            old_contents = {}
            for name, _ in bka_fetch.FILES:
                old_contents[name] = (name + " old").encode()
                with open(os.path.join(raw, name), "wb") as f:
                    f.write(old_contents[name])

            responses = [Response(b"PK national new")]
            responses.extend([TimeoutError("timed out")] * bka_fetch.MAX_ATTEMPTS)
            with mock.patch.object(bka_fetch, "RAW", raw), \
                    mock.patch.object(bka_fetch, "latest_year", return_value=bka_fetch.PINNED_YEAR), \
                    mock.patch.object(bka_fetch.urllib.request, "urlopen", side_effect=responses), \
                    mock.patch.object(bka_fetch.time, "sleep"), \
                    redirect_stdout(io.StringIO()):
                with self.assertRaisesRegex(RuntimeError, "existing raw workbooks were left unchanged"):
                    bka_fetch.main()

            for name, contents in old_contents.items():
                with open(os.path.join(raw, name), "rb") as f:
                    self.assertEqual(f.read(), contents)

    def test_successful_refresh_publishes_both_files(self):
        with tempfile.TemporaryDirectory() as raw:
            responses = [Response(b"PK national new"), Response(b"PK laender new")]
            with mock.patch.object(bka_fetch, "RAW", raw), \
                    mock.patch.object(bka_fetch, "latest_year", return_value=bka_fetch.PINNED_YEAR), \
                    mock.patch.object(bka_fetch.urllib.request, "urlopen", side_effect=responses), \
                    redirect_stdout(io.StringIO()):
                bka_fetch.main()

            for name, expected in (
                (bka_fetch.FILES[0][0], b"PK national new"),
                (bka_fetch.FILES[1][0], b"PK laender new"),
            ):
                with self.subTest(name=name), open(os.path.join(raw, name), "rb") as f:
                    self.assertEqual(f.read(), expected)


if __name__ == "__main__":
    unittest.main()
