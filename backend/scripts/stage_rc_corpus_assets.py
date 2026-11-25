#!/usr/bin/env python3
"""
Safely stages and verifies external versioned RC surgical corpus assets into backend/app/data/.

Mandatory controls:
- Explicit --source-dir required (zero implicit fallback to primary checkout).
- Strictly offline; no network calls.
- Blocks any path referencing the protected Abbur Book directory before filesystem access.
- Rejects symlinks and non-regular files in both source and destination.
- Verifies SHA-256 hashes against both SURGICAL_CORPUS_CHECKSUMS.sha256 and
  app.api.readiness frozen constants.
- Writes via temporary files, verifies temp hashes, prevents silent overwrites of existing
  files unless --replace-existing is explicitly supplied, atomically places files, and sets
  0444 read-only permissions on materialized destination copies only.
"""

import argparse
import hashlib
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path
from typing import Dict

SCRIPT_PATH = Path(__file__).resolve()
BACKEND_DIR = SCRIPT_PATH.parents[1]
DEFAULT_DEST_DIR = BACKEND_DIR / "app" / "data"
CHECKSUMS_FILE = DEFAULT_DEST_DIR / "SURGICAL_CORPUS_CHECKSUMS.sha256"

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api.readiness import FROZEN_EMBEDDINGS_SHA256, FROZEN_MANIFEST_SHA256

READINESS_EXPECTED: Dict[str, str] = {
    "dr_momenul_surgical_corpus_manifest.json": FROZEN_MANIFEST_SHA256.lower(),
    "dr_momenul_surgical_embeddings.npy": FROZEN_EMBEDDINGS_SHA256.lower(),
}


def assert_not_protected_path(raw_path: str) -> None:
    """Rejects protected Abbur Book paths before any filesystem inspection."""
    normalized = os.path.normpath(os.path.abspath(raw_path)).lower()
    if "abbur book" in raw_path.lower() or "abbur book" in normalized:
        raise PermissionError(f"Refusing protected directory path: {raw_path!r}")


def parse_checksum_manifest(manifest_path: Path) -> Dict[str, str]:
    """Parses SURGICAL_CORPUS_CHECKSUMS.sha256 and validates readiness constants."""
    assert_not_protected_path(str(manifest_path))
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise FileNotFoundError(f"Checksum manifest must be a regular file: {manifest_path}")

    checksums: Dict[str, str] = {}
    for line_no, raw_line in enumerate(manifest_path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) != 2 or len(parts[0]) != 64:
            raise ValueError(f"Malformed checksum line {line_no} in {manifest_path}: {raw_line!r}")
        digest, fname = parts[0].lower(), os.path.basename(parts[1])
        checksums[fname] = digest

    for fname, frozen_hex in READINESS_EXPECTED.items():
        if checksums.get(fname) != frozen_hex:
            raise RuntimeError(
                f"Checksum manifest mismatch for {fname}: manifest={checksums.get(fname)} vs readiness={frozen_hex}"
            )
    if len(checksums) != 3:
        raise RuntimeError(f"Expected exactly 3 surgical corpus checksum entries, found {len(checksums)}")
    return checksums


def sha256_regular_file(file_path: Path) -> str:
    """Rejects symlinks/special files via lstat and computes SHA-256."""
    assert_not_protected_path(str(file_path))
    if os.path.islink(file_path):
        raise ValueError(f"Symlink rejected (regular files only): {file_path}")
    st = os.lstat(file_path)
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"Non-regular file rejected: {file_path}")
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def verify_directory_assets(target_dir: Path, expected: Dict[str, str]) -> None:
    """Verifies all required regular files exist in target_dir and match SHA-256."""
    assert_not_protected_path(str(target_dir))
    if os.path.islink(target_dir) or not target_dir.is_dir():
        raise NotADirectoryError(f"Invalid target directory (must not be symlink): {target_dir}")
    for fname, exp_hex in expected.items():
        fpath = target_dir / fname
        if not os.path.lexists(fpath):
            raise FileNotFoundError(f"Missing required asset: {fpath}")
        got_hex = sha256_regular_file(fpath)
        if got_hex != exp_hex:
            raise ValueError(f"SHA-256 mismatch for {fpath}: got {got_hex}, expected {exp_hex}")


def stage_assets(
    source_dir: Path,
    dest_dir: Path,
    expected: Dict[str, str],
    *,
    replace_existing: bool = False,
) -> Dict[str, str]:
    """Copies, verifies, atomically places, and sets 0444 permissions on materialized assets."""
    assert_not_protected_path(str(source_dir))
    assert_not_protected_path(str(dest_dir))
    if os.path.islink(source_dir) or not source_dir.is_dir():
        raise NotADirectoryError(f"Invalid --source-dir (must be a non-symlink directory): {source_dir}")
    if source_dir.resolve() == dest_dir.resolve():
        raise ValueError("--source-dir and --dest-dir must be distinct directories")

    # 1. Pre-verify all source files & optional SHA256SUMS.txt before touching destination
    verify_directory_assets(source_dir, expected)
    src_sums = source_dir / "SHA256SUMS.txt"
    if os.path.lexists(src_sums):
        if os.path.islink(src_sums) or not src_sums.is_file():
            raise ValueError(f"Bundle SHA256SUMS.txt must be a regular file: {src_sums}")
        for raw_line in src_sums.read_text(encoding="utf-8").splitlines():
            parts = raw_line.strip().split()
            if len(parts) == 2:
                b_hex, b_name = parts[0].lower(), os.path.basename(parts[1])
                if b_name in expected and expected[b_name] != b_hex:
                    raise ValueError(f"Bundle SHA256SUMS.txt mismatch for {b_name}: {b_hex} vs {expected[b_name]}")

    if not dest_dir.exists():
        dest_dir.mkdir(parents=True, exist_ok=True)
    if os.path.islink(dest_dir) or not dest_dir.is_dir():
        raise NotADirectoryError(f"Invalid --dest-dir: {dest_dir}")

    # 2. Refuse silent overwrite or unexpected non-regular destination entries
    for fname in expected:
        dst_path = dest_dir / fname
        if os.path.lexists(dst_path):
            if os.path.islink(dst_path) or not stat.S_ISREG(os.lstat(dst_path).st_mode):
                raise FileExistsError(f"Destination contains unexpected symlink/non-regular entry: {dst_path}")
            if not replace_existing:
                raise FileExistsError(
                    f"Destination asset already exists (pass --replace-existing to replace safely): {dst_path}"
                )

    # 3. Stage via verified temp files inside dest_dir, then atomic os.replace + chmod 0444
    temp_files: Dict[str, Path] = {}
    try:
        for fname, exp_hex in expected.items():
            src_path = source_dir / fname
            fd, tmp_name = tempfile.mkstemp(prefix=f".staging_{fname}_", dir=str(dest_dir))
            os.close(fd)
            tmp_path = Path(tmp_name)
            temp_files[fname] = tmp_path
            with open(src_path, "rb") as rf, open(tmp_path, "wb") as wf:
                shutil.copyfileobj(rf, wf, length=1024 * 1024)
            tmp_hex = sha256_regular_file(tmp_path)
            if tmp_hex != exp_hex:
                raise ValueError(f"Temp copy hash verification failed for {tmp_path}: {tmp_hex} != {exp_hex}")

        for fname in expected:
            dst_path = dest_dir / fname
            tmp_path = temp_files[fname]
            if os.path.lexists(dst_path):
                # Read-only materialized files may require owner write before replace on strict filesystems
                try:
                    os.chmod(dst_path, 0o644)
                except OSError:
                    pass
            os.replace(tmp_path, dst_path)
            temp_files.pop(fname, None)
            os.chmod(dst_path, 0o444)
    finally:
        for leftover in temp_files.values():
            try:
                if leftover.exists():
                    leftover.unlink()
            except OSError:
                pass

    verify_directory_assets(dest_dir, expected)
    return expected


def main() -> int:
    parser = argparse.ArgumentParser(description="Stage & verify external RC surgical corpus assets safely.")
    parser.add_argument(
        "--source-dir",
        required=True,
        help="Explicit directory containing the immutable versioned RC surgical corpus artifact bundle.",
    )
    parser.add_argument(
        "--dest-dir",
        default=str(DEFAULT_DEST_DIR),
        help="Target data directory inside RC checkout (default: backend/app/data).",
    )
    parser.add_argument(
        "--replace-existing",
        action="store_true",
        help="Explicitly allow atomic replacement of already-existing regular destination assets.",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Verify both source bundle and destination regular assets without modifying destination.",
    )
    args = parser.parse_args()

    expected = parse_checksum_manifest(CHECKSUMS_FILE)
    src_dir = Path(args.source_dir)
    dst_dir = Path(args.dest_dir)

    if args.verify_only:
        verify_directory_assets(src_dir, expected)
        verify_directory_assets(dst_dir, expected)
        print(f"VERIFY_OK: source={src_dir} dest={dst_dir} files={sorted(expected.keys())}")
        return 0

    staged = stage_assets(src_dir, dst_dir, expected, replace_existing=args.replace_existing)
    print(f"STAGE_OK: source={src_dir} dest={dst_dir} files={sorted(staged.keys())} perms=0444")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
