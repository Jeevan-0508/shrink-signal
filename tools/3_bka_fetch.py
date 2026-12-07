"""Pulls the two BKA tables the Germany panel is built on.

    python tools/3_bka_fetch.py

The Bundeskriminalamt publishes the Polizeiliche Kriminalstatistik a year
earlier than Eurostat publishes its harmonised series, and it publishes two
things Eurostat has no field for at all: a shoplifting category and a clearance
rate. Both arrive as xlsx, one national time series and one Bundesland table.

BKA's own reuse condition is that the source, the reporting year AND the file
version are cited, so the version line inside each workbook is carried into
data/germany.json rather than being read once and forgotten.

Writes data/raw/bka/*.xlsx, which 4_germany.py folds into data/germany.json.
The raw files are kept out of git; the built dataset is the artefact.
"""
import datetime
import errno
import hashlib
import os
import shutil
import socket
import tempfile
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW = os.path.join(HERE, "data", "raw", "bka")
# BKA files the tables under the reporting year and publishes a new edition each
# March. The edition this project was built against is pinned as a floor, and the
# newer ones are discovered, so a monthly refresh moves on by itself instead of
# quietly serving a year-old panel. The version suffix BKA puts on its own links
# is left off, because the download serves the current version without it.
PINNED_YEAR = 2025

BASE = ("https://www.bka.de/SharedDocs/Downloads/DE/Publikationen/"
        "PolizeilicheKriminalstatistik/%d")

# A desktop user agent is required; the default urllib one is refused.
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"
MAX_ATTEMPTS = 3
RETRY_BACKOFF_SECONDS = 1

FILES = [
    ("ZR-Bund-Faelle.xlsx",
     "Interpretation/Faelle/T01-ZR-Bund-F%C3%A4lle_xls.xlsx?__blob=publicationFile"),
    ("LA-F-02-HZ.xlsx",
     "Land/Faelle/LA-F-02-T01-Laender-Faelle-HZ_xls.xlsx?__blob=publicationFile"),
]


def _is_retryable(exc):
    """Whether *exc* is a bounded, clearly transient fetch failure."""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in (408, 429) or 500 <= exc.code <= 599

    if isinstance(exc, urllib.error.URLError):
        exc = exc.reason

    if isinstance(exc, (TimeoutError, socket.timeout, ConnectionResetError)):
        return True
    return isinstance(exc, OSError) and getattr(exc, "errno", None) in (
        errno.ETIMEDOUT,
        errno.ECONNRESET,
    )


def _describe_error(exc):
    if isinstance(exc, urllib.error.HTTPError):
        return "HTTP %s %s" % (exc.code, exc.reason or "error")
    return str(exc) or exc.__class__.__name__


def _fetch(url, timeout, read_size=None):
    """Fetch a URL with retries limited to transient failures."""
    last_error = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read() if read_size is None else r.read(read_size)
                return getattr(r, "status", None), body
        except (urllib.error.HTTPError, urllib.error.URLError, OSError) as exc:
            last_error = exc
            if not _is_retryable(exc) or attempt == MAX_ATTEMPTS:
                raise RuntimeError(
                    "BKA request failed for %s after %d attempt%s: %s"
                    % (url, attempt, "" if attempt == 1 else "s",
                       _describe_error(exc))
                ) from exc
            time.sleep(RETRY_BACKOFF_SECONDS * attempt)

    raise AssertionError("unreachable; last error was %r" % (last_error,))


def serves(year):
    """Whether BKA is already serving the national time series for this edition."""
    try:
        status, body = _fetch((BASE % year) + "/" + FILES[0][1], timeout=60, read_size=2)
        return status == 200 and body[:2] == b"PK"
    except RuntimeError:
        return False


def latest_year():
    """The newest edition BKA actually serves, never older than the pinned one.

    Probing upwards rather than trusting the calendar means the March gap, when
    the new edition is announced before the tables appear, does not break the
    refresh; and a temporary 404 upstream cannot silently downgrade the panel.
    """
    year = PINNED_YEAR
    while year < datetime.date.today().year and serves(year + 1):
        year += 1
    return year


def main():
    os.makedirs(RAW, exist_ok=True)
    year = latest_year()
    print("PKS edition %d%s" % (year, "" if year == PINNED_YEAR else " (newer than the pinned %d)" % PINNED_YEAR))
    stage_dir = tempfile.mkdtemp(prefix=".bka-refresh-", dir=RAW)
    try:
        staged = []
        for name, path in FILES:
            url = (BASE % year) + "/" + path
            _, body = _fetch(url, timeout=180)
            staged_path = os.path.join(stage_dir, name)
            with open(staged_path, "wb") as f:
                f.write(body)
            staged.append((name, staged_path, len(body), hashlib.sha256(body).hexdigest()[:16]))

        _publish(staged, stage_dir)
        for name, _, size, digest in staged:
            print("%-22s %9d bytes  sha256 %s" % (name, size, digest))
    except Exception as exc:
        raise RuntimeError(
            "BKA refresh failed; existing raw workbooks were left unchanged: %s"
            % exc
        ) from exc
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)


def _publish(staged, stage_dir):
    """Replace both workbooks together, rolling back if publication fails."""
    backups = []
    published = []
    try:
        for name, staged_path, _, _ in staged:
            destination = os.path.join(RAW, name)
            backup = os.path.join(stage_dir, name + ".previous")
            if os.path.exists(destination):
                os.replace(destination, backup)
                backups.append((destination, backup))
            os.replace(staged_path, destination)
            published.append(destination)
    except Exception:
        for destination in reversed(published):
            try:
                os.unlink(destination)
            except OSError:
                pass
        for destination, backup in reversed(backups):
            if os.path.exists(backup):
                os.replace(backup, destination)
        raise
    else:
        for _, backup in backups:
            try:
                os.unlink(backup)
            except OSError:
                pass


if __name__ == "__main__":
    main()
