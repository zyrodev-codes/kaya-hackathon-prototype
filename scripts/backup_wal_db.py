#!/usr/bin/env python3
"""
Amber Computer — Production-Grade SQLite WAL Online Backup Utility
Track 01: Amber General Intelligence (AGI) — "The Devin for Construction"

Features:
- Zero-lock online atomic backup utilizing SQLite 3 `VACUUM INTO`
- Non-blocking execution while transactions and readers continue uninterrupted
- Cryptographic / PRAGMA integrity check on the resulting snapshot
- Retention rotation policy (retains last N backups, default 14 daily snapshots)
- Structured status logging and exit code contract for supervisor/cron automation
"""

import argparse
import logging
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

# Configure structured logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [amber.backup] %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%SZ",
)
logger = logging.getLogger("amber.backup")


def parse_args():
    parser = argparse.ArgumentParser(
        description="Zero-lock online SQLite WAL backup utility for Amber Computer"
    )
    parser.add_argument(
        "--db-path",
        type=str,
        default=os.getenv("AMBER_DB_PATH", "data/amber_state.db"),
        help="Path to source SQLite database (default: data/amber_state.db or $AMBER_DB_PATH)",
    )
    parser.add_argument(
        "--backup-dir",
        type=str,
        default=os.getenv("AMBER_BACKUP_DIR", "data/backups"),
        help="Directory to store backup snapshots (default: data/backups or $AMBER_BACKUP_DIR)",
    )
    parser.add_argument(
        "--retention-count",
        type=int,
        default=int(os.getenv("AMBER_BACKUP_RETENTION", "14")),
        help="Number of daily backup snapshots to retain (default: 14)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="Database busy timeout in seconds (default: 30.0)",
    )
    return parser.parse_args()


def perform_backup(db_path: Path, backup_dir: Path, timeout: float) -> Path:
    """
    Performs atomic, zero-lock online snapshot using SQLite `VACUUM INTO`.
    """
    if not db_path.exists():
        raise FileNotFoundError(f"Source database not found at: {db_path.resolve()}")

    backup_dir.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    backup_filename = f"amber_backup_{timestamp}.db"
    backup_file_path = backup_dir / backup_filename

    # SQLite VACUUM INTO requires target path as POSIX string with escaped single quotes
    target_posix = str(backup_file_path.resolve()).replace("\\", "/")
    target_escaped = target_posix.replace("'", "''")

    logger.info(f"Initiating online atomic backup from: {db_path.resolve()}")
    logger.info(f"Destination snapshot path: {backup_file_path.resolve()}")

    start_time = time.perf_counter()

    # Connect in read-only URI mode to ensure no writer locks are acquired
    src_posix = str(db_path.resolve()).replace("\\", "/")
    src_uri = f"file:{src_posix}?mode=ro"

    conn = sqlite3.connect(src_uri, uri=True, timeout=timeout)
    try:
        # Check source PRAGMA journal_mode
        cursor = conn.cursor()
        cursor.execute("PRAGMA journal_mode;")
        journal_mode = cursor.fetchone()
        logger.info(f"Source database active journal mode: {journal_mode[0] if journal_mode else 'unknown'}")

        # Execute VACUUM INTO for zero-lock consistent snapshot
        vacuum_sql = f"VACUUM INTO '{target_escaped}';"
        conn.execute(vacuum_sql)
    finally:
        conn.close()

    duration = time.perf_counter() - start_time
    size_bytes = backup_file_path.stat().st_size
    size_mb = size_bytes / (1024 * 1024)

    logger.info(
        f"VACUUM INTO completed in {duration:.2f}s "
        f"(Snapshot size: {size_bytes:,} bytes / {size_mb:.2f} MB)"
    )
    return backup_file_path


def verify_integrity(backup_path: Path, timeout: float = 30.0) -> bool:
    """
    Verifies structural integrity of the backed-up database via PRAGMA integrity_check.
    """
    logger.info(f"Verifying backup integrity on: {backup_path.name}")
    start_time = time.perf_counter()

    conn = sqlite3.connect(str(backup_path.resolve()), timeout=timeout)
    try:
        cursor = conn.cursor()
        cursor.execute("PRAGMA integrity_check;")
        rows = cursor.fetchall()

        if len(rows) == 1 and rows[0][0] == "ok":
            duration = time.perf_counter() - start_time
            logger.info(f"PRAGMA integrity_check PASSED in {duration:.2f}s (Result: ok)")
            return True
        else:
            errors = [r[0] for r in rows]
            logger.error(f"PRAGMA integrity_check FAILED with errors: {errors}")
            return False
    finally:
        conn.close()


def rotate_backups(backup_dir: Path, retention_count: int) -> int:
    """
    Rotates existing snapshots in backup_dir, retaining only the latest `retention_count` files.
    Returns the count of pruned files.
    """
    if retention_count < 1:
        logger.warning(f"Retention count {retention_count} is less than 1; skipping rotation.")
        return 0

    # Match all amber_backup_*.db snapshots
    backup_files = sorted(
        [
            f for f in backup_dir.glob("amber_backup_*.db")
            if f.is_file()
        ],
        key=lambda x: x.stat().st_mtime,
        reverse=True,
    )

    total_backups = len(backup_files)
    logger.info(f"Total backup snapshots found in {backup_dir}: {total_backups} (Retention limit: {retention_count})")

    if total_backups <= retention_count:
        logger.info(f"No backup rotation required ({total_backups} <= {retention_count}).")
        return 0

    to_prune = backup_files[retention_count:]
    pruned_count = 0
    for old_file in to_prune:
        try:
            size_mb = old_file.stat().st_size / (1024 * 1024)
            old_file.unlink()
            pruned_count += 1
            logger.info(f"Pruned expired backup snapshot: {old_file.name} ({size_mb:.2f} MB)")
        except Exception as e:
            logger.warning(f"Failed to prune expired backup snapshot {old_file.name}: {e}")

    logger.info(f"Rotation complete: {pruned_count} expired snapshots pruned.")
    return pruned_count


def main():
    args = parse_args()
    db_path = Path(args.db_path)
    backup_dir = Path(args.backup_dir)

    logger.info("=================================================================")
    logger.info("AMBER COMPUTER // ZERO-LOCK PRODUCTION DATABASE BACKUP UTILITY")
    logger.info("=================================================================")

    try:
        backup_file = perform_backup(db_path, backup_dir, args.timeout)

        # Integrity verification step
        if not verify_integrity(backup_file, args.timeout):
            logger.error("CRITICAL: Backup file failed integrity check! Removing invalid snapshot.")
            if backup_file.exists():
                backup_file.unlink()
            sys.exit(1)

        # Retention rotation
        rotate_backups(backup_dir, args.retention_count)

        logger.info("Backup workflow finished successfully with status: OK")
        sys.exit(0)

    except Exception as e:
        logger.exception(f"CRITICAL: Backup workflow failed with unhandled exception: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
