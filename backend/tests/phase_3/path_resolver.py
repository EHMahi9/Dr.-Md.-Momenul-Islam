"""
Path Resolver Utility for Phase 3 Test Harness.
Provides robust, cross-platform, non-crashing resolution for repository root and bundled fixtures.
Guarantees:
1. Never raises IndexError regardless of directory depth or flat-archive extraction.
2. Supports DR_MOMENUL_REPO_ROOT environment variable.
3. Automatically falls back to local bundled fixtures when repository is not mounted.
"""

import os
from pathlib import Path
from typing import Optional


def resolve_repo_file(subpath: str, fallback_local_name: Optional[str] = None) -> Path:
    """
    Safely resolves a path relative to the Dr. Md. Momenul Islam repository root.
    If repository is not found, falls back to a bundled local fixture in the same directory.
    Never raises IndexError.
    """
    # 1. Configurable via environment variable
    env_root = os.getenv("DR_MOMENUL_REPO_ROOT")
    if env_root:
        candidate = Path(env_root) / subpath
        if candidate.exists():
            return candidate

    # 2. Check parents dynamically up to whatever parents exist
    curr = Path(__file__).resolve().parent
    parents_chain = [curr] + list(curr.parents)
    for p in parents_chain:
        cand1 = p / "Dr. Md. Momenul Islam" / subpath
        if cand1.exists():
            return cand1
        cand2 = p / subpath
        if cand2.exists():
            return cand2

    # 3. Fallback to local fixture in current directory
    if fallback_local_name:
        cand_local = curr / fallback_local_name
        if cand_local.exists():
            return cand_local

    # 4. Safe non-crashing default Path
    return curr / (fallback_local_name or Path(subpath).name)
