# Stage 3.2-B.4.20 Surgical Corpus External Artifact Dependency

The three large surgical corpus artifacts (~27.9 MB total) are **external, versioned RC dependencies** excluded from Git history and symlinks. A clean checkout must stage regular, read-only (`0444`), checksum-verified copies into `backend/app/data/` from an explicit artifact bundle directory (never via implicit fallback or symlinks into a dirty working tree).

## Artifact Bundle Identity

- **Artifact Version:** `stage-3.2-b.4.20`
- **Source Bundle Path (local immutable store):** `/media/ebhulhasanmahi/D DRIVE/Code/Python/rc-artifacts/stage-3.2-b.4.20`
- **Canonical Checksums (`SURGICAL_CORPUS_CHECKSUMS.sha256`):**
  - `dr_momenul_surgical_corpus_manifest.json` (`15,423,147` bytes) — `8a886b18366c91110a860d9c8c75e5f88cdbfe6dbb3f2f03ee6e75f643ec8c72` (matches `FROZEN_MANIFEST_SHA256`)
  - `dr_momenul_surgical_embeddings.npy` (`12,229,760` bytes) — `bab7702658bb5c87248b991659d987150a280bc944c2e50863786e0098a01bd1` (matches `FROZEN_EMBEDDINGS_SHA256`)
  - `dr_momenul_surgical_embeddings.meta.json` (`244,118` bytes) — `dbb653e5d376c5bf2cfc5255dd955b715c64f27bd9de55a3bd3dc6e2be2c07ff`

## Staging & Verification Procedure (Offline)

1. Stage regular files atomically from an explicit artifact bundle directory (`--source-dir` required, no network calls):
   ```bash
   python3 backend/scripts/stage_rc_corpus_assets.py \
     --source-dir "/media/ebhulhasanmahi/D DRIVE/Code/Python/rc-artifacts/stage-3.2-b.4.20"
   ```
2. Verify already-staged assets without modifying files:
   ```bash
   python3 backend/scripts/stage_rc_corpus_assets.py \
     --source-dir "/media/ebhulhasanmahi/D DRIVE/Code/Python/rc-artifacts/stage-3.2-b.4.20" \
     --verify-only
   ```
3. Expected post-conditions: regular files (no symlinks) with `0444` permissions inside `backend/app/data/`, exact match against both `SURGICAL_CORPUS_CHECKSUMS.sha256` and `app.api.readiness` frozen constants, and `git status -s` clean because materialized binaries are ignored via `.gitignore`.
