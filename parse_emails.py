"""
parse_emails.py - Step 2: turn ~500k raw Enron email files into one clean file.

Reads every file under data/maildir/, pulls out clean fields, removes duplicate
emails (the same email often appears in several folders, each copy with its own
Message-ID), and writes one email per line to data/emails.jsonl.

Usage:
    python parse_emails.py              # parse everything
    python parse_emails.py --limit 1000 # quick test on the first 1,000 files
"""

import argparse
import hashlib
import json
import re
import time
from email import message_from_binary_file
from email.utils import parsedate_to_datetime
from pathlib import Path

MAILDIR = Path("data/maildir")
OUTPUT_FILE = Path("data/emails.jsonl")
PROGRESS_EVERY = 50_000  # print a progress line every N files


def clean_header(value):
    """Turn a header into one tidy line (headers can wrap across lines)."""
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def parse_date(value):
    """Convert an email date header to ISO format, or None if it's broken."""
    try:
        return parsedate_to_datetime(value).isoformat()
    except (TypeError, ValueError, IndexError):
        return None


def get_body(message):
    """Return the plain-text body of an email as a string."""
    if message.is_multipart():
        for part in message.walk():
            if part.get_content_type() == "text/plain":
                message = part
                break
        else:
            return ""

    payload = message.get_payload(decode=True)
    if payload is None:
        return ""
    charset = message.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except LookupError:  # unknown charset name in the header
        return payload.decode("latin-1", errors="replace")


def parse_file(path):
    """Parse one raw email file into a dict of clean fields."""
    with open(path, "rb") as f:
        message = message_from_binary_file(f)

    return {
        "message_id": clean_header(message["Message-ID"]),
        "owner": path.relative_to(MAILDIR).parts[0],  # e.g. "allen-p"
        "folder": str(path.parent.relative_to(MAILDIR)),
        "date": parse_date(message["Date"]),
        "from": clean_header(message["From"]),
        "to": clean_header(message["To"]),
        "cc": clean_header(message["Cc"]),
        "subject": clean_header(message["Subject"]),
        "body": get_body(message).strip(),
    }


def content_key(email_data):
    """Fingerprint an email by its content, so copies in different folders match.

    Enron gives every copy its own Message-ID, so we can't use that to find
    duplicates. Instead we hash the fields that stay the same across copies.
    """
    parts = [email_data[field] or "" for field in
             ("date", "from", "to", "cc", "subject", "body")]
    return hashlib.sha1("\x1f".join(parts).encode("utf-8")).hexdigest()


def iter_email_files(limit=None):
    """Yield every email file path under MAILDIR, in a stable order."""
    count = 0
    for path in sorted(MAILDIR.rglob("*")):
        if path.is_file() and not path.name.startswith("."):
            yield path
            count += 1
            if limit and count >= limit:
                return


def main():
    parser = argparse.ArgumentParser(description="Parse Enron emails to JSONL.")
    parser.add_argument("--limit", type=int, help="only parse the first N files")
    args = parser.parse_args()

    if not MAILDIR.exists():
        print(f"Can't find {MAILDIR}. Run this from the email-search folder.")
        return

    print(f"Reading emails from {MAILDIR} ...")
    start = time.perf_counter()

    files_seen = 0
    written = 0
    duplicates = 0
    failed = 0
    seen_keys = set()

    with open(OUTPUT_FILE, "w", encoding="utf-8") as out:
        for path in iter_email_files(args.limit):
            files_seen += 1
            if files_seen % PROGRESS_EVERY == 0:
                elapsed = time.perf_counter() - start
                print(f"  {files_seen:,} files read ({elapsed:.0f}s)")

            try:
                email_data = parse_file(path)
            except Exception as error:  # one broken file shouldn't stop the run
                failed += 1
                if failed <= 5:
                    print(f"  Skipped {path}: {error}")
                continue

            key = content_key(email_data)
            if key in seen_keys:
                duplicates += 1
                continue
            seen_keys.add(key)

            email_data["id"] = written + 1  # simple numeric id: 1, 2, 3, ...
            out.write(json.dumps(email_data, ensure_ascii=False) + "\n")
            written += 1

    elapsed = time.perf_counter() - start
    size_mb = OUTPUT_FILE.stat().st_size / 1_000_000

    print("\nDone.")
    print(f"  Files read:        {files_seen:,}")
    print(f"  Unique emails:     {written:,}")
    print(f"  Duplicates skipped:{duplicates:>8,}")
    print(f"  Failed to parse:   {failed:,}")
    print(f"  Output:            {OUTPUT_FILE} ({size_mb:.0f} MB)")
    print(f"  Total time:        {elapsed:.1f}s "
          f"({files_seen / elapsed:,.0f} files/sec)")


if __name__ == "__main__":
    main()