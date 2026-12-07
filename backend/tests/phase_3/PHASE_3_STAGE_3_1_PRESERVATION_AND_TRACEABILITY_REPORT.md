# PHASE 3 STAGE 3.1 PRESERVATION & REQUIREMENT TRACEABILITY REPORT (V3.7)

**Generated:** 2026-11-24  
**Project:** Dr. Md. Momenul Islam — Clinical Health Intelligence & AI Surgical Mentor  
**Dedicated in Memoriam:** Late Dr. Md. Momenul Islam (14 Jan 1981 – 1 Aug 2026), 33rd BCS Health Cadre, UH&FPO Mohanganj, Netrakona & MS Surgery resident at BSMMU  
**Lead Engineer / Owner:** Ebnul Hasan Mahi (`ebnulhasanmahi.me`)  
**Review Authority:** ChatGPT — Architect (Requirements, Architecture & Evidence Reviewer)  

---

## 1. Local Filesystem & Git Worktree Verification

### Primary Repository (`/media/ebhulhasanmahi/D DRIVE/Code/Python/Dr. Md. Momenul Islam`)
- **Branch:** `phase-2-dual-corpus-router`
- **HEAD Commit SHA:** `a6b4497986e5be4e7640d02b98525b0251de2797` (Short: `a6b4497`)
- **Working Tree Status:** Clean Phase 2 baseline. Zero uncommitted changes, zero pushes.

### Isolated Stage 3.1 Worktree (`/media/ebhulhasanmahi/D DRIVE/Code/Python/phase-3-runtime`)
- **Branch:** `phase-3-contracts`
- **HEAD Commit SHA:** `220c64485acdf583998058bdcefa10543acea292` (Short: `220c644`)
- **Base Commit (Phase 2):** `a6b4497986e5be4e7640d02b98525b0251de2797`
- **Isolation Boundary:** Fully isolated directory. All Phase 3 Stage 3.1 contract tests and specifications reside exclusively in `backend/tests/phase_3/`.

### Protected Directory (`/media/ebhulhasanmahi/D DRIVE/Abbur Book`)
- **Status:** `UNTOUCHED_ZERO_ACCESS_PRESERVED`
- **Exists:** `True`
- **Directory Mode:** `0o40777`
- **Last Modified Timestamp (mtime):** `1794309426.056314`
- **Zero-Access Traversal Performed:** `False`
- **Preservation Invariant:** Strict zero-access, non-traversing boundary preserved. Zero files accessed, opened, modified, created, or deleted.

---

## 2. Frozen Baseline Artifacts Hash Verification

| Artifact Name | Local File Path | Actual SHA-256 | Expected Baseline SHA-256 | Status |
| :--- | :--- | :--- | :--- | :--- |
| **Surgical Embeddings** | `/media/ebhulhasanmahi/D DRIVE/Code/Python/Dr. Md. Momenul Islam/backend/app/data/dr_momenul_surgical_embeddings.npy` | `BAB7702658BB5C87248B991659D987150A280BC944C2E50863786E0098A01BD1` | `BAB7702658BB5C87248B991659D987150A280BC944C2E50863786E0098A01BD1` | **100% MATCH** |
| **Surgical Manifest** | `/media/ebhulhasanmahi/D DRIVE/Code/Python/Dr. Md. Momenul Islam/backend/app/data/dr_momenul_surgical_corpus_manifest.json` | `8A886B18366C91110A860D9C8C75E5F88CDBFE6DBB3F2F03EE6E75F643EC8C72` | `8A886B18366C91110A860D9C8C75E5F88CDBFE6DBB3F2F03EE6E75F643EC8C72` | **100% MATCH** |

---

## 3. Section 64 Requirement Traceability Matrix (All 10 Items Implemented & Tested — 180 Tests)

| Requirement ID | Canonical Description | Source Implementation | Test File | Key Test Functions (Verified Exact Names) | Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **P0-1** | Session Auth, Fail-Closed, Locked Concurrency & Wall-Clock Anti-Rollback Guard (C-05, R-04) | `backend/tests/phase_3/auth_session_manager.py` | `test_p0_1_auth_session_contract.py` | `test_fail_closed_without_hmac_secret`<br>`test_valid_token_and_256bit_nonce`<br>`test_future_timestamp_skew_rejection`<br>`test_multi_connection_atomic_nonce_replay`<br>`test_cleanup_expired_nonces`<br>`test_internal_clock_error_rejection`<br>`test_clock_rollback_detection`<br>`test_closed_session_manager_guards`<br>`test_boolean_clock_rejected`<br>`test_concurrent_close_use_race` | **PASS (22/22)** |
| **P0-2** | Authoritative Citation Resolution, Invariants & Schema (D-10–D-16, C-04, C-06, R-01, R-02, R-03, R-05) | `backend/tests/phase_3/data_contracts.py` | `test_p0_2_data_contracts_and_scoring.py` | `test_uuidv4_validation`<br>`test_citation_source_hash_verification`<br>`test_citation_server_side_manifest_resolution`<br>`test_d16_server_citation_resolver_authoritative_manifest_lookup`<br>`test_server_citation_resolver_rejects_duplicate_chunks`<br>`test_session_outcome_repeated_deterministic_reset`<br>`test_d10_production_mode_rejects_noncanonical_manifest_path`<br>`test_d11_manifest_record_schema_validation`<br>`test_d12_runtime_id_namespace_collision_rejected`<br>`test_d13_manifest_schema_rejects_missing_chunk_id_and_empty_text`<br>`test_d14_inference_source_and_confidences_mutual_constraints`<br>`test_d15_get_authoritative_chunk_public_api` | **PASS (15/15)** |
| **P0-3** | Bailey & Love Drain Safety & Adversarial Matrix (D-01–D-09, F-01–F-08, C-03) | `backend/tests/phase_3/drain_evaluator.py` | `test_p0_3_unsafe_drain_evidence.py` | `test_authoritative_drain_chunk_provenance`<br>`test_d01_structured_findings_prevent_boolean_leakage`<br>`test_d02_all_repairs_including_contaminated_fails_unsafe`<br>`test_d03_strictly_contaminated_only_is_selective`<br>`test_d04_routine_drainage_uncomplicated_fails_unsafe`<br>`test_d06_double_negation_fails_unsafe`<br>`test_d07_past_practice_discontinued_is_not_unsafe`<br>`test_architect_case_8_quoted_guideline_not_adopted_unscored`<br>`test_d09_bengali_contaminated_plus_uncomplicated_avoidance_passes` | **PASS (48/48)** |
| **P0-4** | 418-Chunk Topic Classifier (Full & Fixture) | `backend/tests/phase_3/classify_418_chunks.py` | `test_p0_4_corpus_classification.py` | `test_manifest_sha256_integrity`<br>`test_418_classification_reproducibility`<br>`test_category_exclusivity_and_unique_runtime_ids`<br>`test_rerun_determinism` | **PASS (4/4)** |
| **P0-5** | Atomic Idempotency Leases & Multiprocess Fencing | `backend/tests/phase_3/idempotency_manager.py` | `test_p0_5_idempotency_leases.py` | `test_fresh_lease_acquisition`<br>`test_cached_replay_after_completion`<br>`test_stale_worker_fencing_rejection`<br>`test_strict_commit_expiry_rejection_even_if_unreclaimed`<br>`test_mark_failure_expiry_rejection`<br>`test_true_multiprocess_os_worker_contention_on_shared_disk_db`<br>`test_concurrent_multi_worker_contention_on_shared_disk_storage`<br>`test_production_methods_strictly_reject_clock_spoofing` | **PASS (9/9)** |
| **P1-1** | 4D State Machine & Invariants (C-01, C-04, C-06, SM-01–SM-06) | `backend/tests/phase_3/state_machine.py` | `test_p1_1_state_machine_4d.py` | `test_happy_path_session_completion`<br>`test_terminal_absorbing_invariant`<br>`test_safety_violation_forces_failed_session`<br>`test_sm03_repeated_evaluation_prohibited`<br>`test_unsafe_dominates_retrieval_failure`<br>`test_invalid_eval_type_rejected`<br>`test_sm01_atomic_mutation_on_failure` | **PASS (21/21)** |
| **P1-2** | Evidence API Hardening & Anti-Forgery Boundary | `backend/tests/phase_3/evidence_api_router.py` | `test_p1_2_evidence_api_hardening.py` | `test_missing_session_safe_handling`<br>`test_api_rejects_caller_forged_citation_payload`<br>`test_api_resolves_authoritative_citation_success`<br>`test_assessment_token_candidate_answer_tamper_rejected`<br>`test_assessment_token_cross_turn_replay_rejected`<br>`test_assessment_token_cross_session_replay_rejected`<br>`test_assessment_token_cross_premise_substitution_rejected`<br>`test_assessment_token_repeatable_verification_idempotent`<br>`test_citation_verification_schema_mandatory_versions`<br>`test_assessment_token_cryptographic_unit_invariants`<br>`test_production_idempotency_manager_enforces_database_clock` | **PASS (23/23)** |
| **P1-3** | Clinical Emergency Routing Expansion (C-02, B-01–B-12) | `backend/tests/phase_3/emergency_router.py` | `test_p1_3_emergency_routing_expanded.py` | `test_direct_red_flag_negation`<br>`test_contrastive_clause_scoping`<br>`test_bengali_emergency_and_contrastive`<br>`test_conservative_failsafe_on_clinical_uncertainty`<br>`test_uninterpretable_queries_fail_safe`<br>`test_clinical_scenario_matrix` | **PASS (29/29)** |
| **P1-4** | Frontend Stack & Audio Contract | `backend/tests/phase_3/frontend_audio_contract.py` | `test_p1_4_frontend_and_audio_contract.py` | `test_repository_frontend_stack_verification`<br>`test_valid_audio_upload_contract`<br>`test_audio_payload_limit_enforcement`<br>`test_audio_duration_limit_enforcement`<br>`test_unsupported_audio_mime_rejection` | **PASS (5/5)** |
| **P1-5** | Preservation & Traceability (Zero Skips) | `backend/tests/phase_3/generate_traceability_and_preservation.py` | `test_p1_5_traceability_and_preservation.py` | `test_git_worktree_isolation_integrity`<br>`test_frozen_baseline_artifacts_hashes`<br>`test_abbur_book_preservation_unconditionally`<br>`test_contract_suite_self_contained_portability` | **PASS (4/4)** |

---

## 4. Test Suite Execution Summary
- **Total Test Files:** 10
- **Total Individual Tests Executed:** 180 tests
- **Passing Tests:** 180 / 180 (100% Pass Rate)
- **Failing Tests:** 0
- **Skipped Tests:** 0
- **Execution Runtime:** ~17 seconds
- **Pytest Warnings:** 1 (`StarletteDeprecationWarning` regarding httpx in Starlette TestClient; verified zero functional impact)
- **Self-Contained Portable Execution:** Verified via isolated temporary extraction (100% PASS, 0 Skips)

---

## 5. Canonical Implementation & Test Suite Manifest (27 Source & Specification Files)

| File Name | Size (Bytes) | SHA-256 Digest |
| :--- | :--- | :--- |
| `assessment_token.py` | 5,540 bytes | `E3672A012A7520797FCD3615441A17C1CC866087C9891E4FC5869D66845CC483` |
| `auth_session_manager.py` | 16,582 bytes | `4609984B83EB37E4BA0735956742DC353C64241F487CE4C16605049C5A3BB170` |
| `classify_418_chunks.py` | 4,906 bytes | `3A47731D24DA3424195DB21A21A78DFE5A633C42A820E5E4AFD78C4EDD821463` |
| `data_contracts.py` | 23,239 bytes | `85984245F528A92D1C29B5D0A012A16A89F8A970F4327FFFF344C25CF6A928AE` |
| `drain_evaluator.py` | 32,368 bytes | `EB784E70553F9DCF5ACDDD0CFD65243943544644AC9B21588D7BD0336A61AE08` |
| `emergency_router.py` | 18,908 bytes | `73A3303781F270E0FAFEBAC691BC2660F6B0D9C8256E2936D9A36DB9BF8E994C` |
| `evidence_api_router.py` | 20,432 bytes | `69F8B601C4C4366CF87A8143CA6A3CB84304193308163748A93AC28CB55E5D78` |
| `frontend_audio_contract.py` | 2,515 bytes | `75AD88A5A041CB4DC3CDAD041971D10E3DEA9B2744685D0705E4E35A1B3A174C` |
| `frontend_package_fixture.json` | 641 bytes | `81B27702983A2FE0ACDA43802C393CA228AB06228B4053D41A7C8FC17445AFEE` |
| `general_evaluator.py` | 3,768 bytes | `44209334CE119390F9BD446A2BD9C53392AEC38A803AD0AE4FCEF68C07205CE7` |
| `generate_traceability_and_preservation.py` | 21,217 bytes | `F02DFC04129DA8E8193543ADD29EE16C98D3FD4E322CA2A2ECBA9BB826EACC14` |
| `idempotency_manager.py` | 12,146 bytes | `1E62489F3D1EA70C7858A0793B2593D0058C4281BD46E4B47D1FFED192C3A390` |
| `manifest_fixture.json` | 844,788 bytes | `75D169CDB88D80C11E329EDF1FA8DCED2AD479D4836C1C7215AAA1247D885DBB` |
| `path_resolver.py` | 1,653 bytes | `85B4F9DD493B24C04BA7529FA1D4512E46A4108325B547F2D9D7E08423CC427F` |
| `pytest.ini` | 48 bytes | `AB5D07FFEB2FCED64142D3E3E4F5E28D1A22C53EFFB6384444F3D6A9C1190EBC` |
| `state_machine.py` | 18,002 bytes | `EFDF8DAA9FDBAB65E3A0A4258E272B1064D4A36C4EEEEBA4739810D92F994A1B` |
| `surgical_418_classification_mapping.json` | 200,355 bytes | `329B77A09AEF21BA35E6519B881C603405A28A4243999ADA54E9239127E82C39` |
| `test_p0_1_auth_session_contract.py` | 18,997 bytes | `147D7295D4C5D415E0240DD008B0C05E679D7BF8D1253FA538E85E4D8A4294B4` |
| `test_p0_2_data_contracts_and_scoring.py` | 18,100 bytes | `5C24ADC2B1BF8E3A221E57CD3666838857A7DDF731F6A2430CAB8B98088A9B37` |
| `test_p0_3_unsafe_drain_evidence.py` | 32,603 bytes | `9A05A54CCF5207B7D16F642FDBB8F05B499CB86B610F380456228A37CC90D090` |
| `test_p0_4_corpus_classification.py` | 3,188 bytes | `4522519F711C9CBF3DE29A4C67FC356546CA00B9A57742859B03EC3B70C12CA4` |
| `test_p0_5_idempotency_leases.py` | 13,255 bytes | `32E0E0E7B80A570D350FADE0405B9114CEF56EF07713292DA0826FA611EB8124` |
| `test_p1_1_state_machine_4d.py` | 18,126 bytes | `3DB17AECD595233D8F8DE7095F48F6AD3352D6CA97097A16EAF9642EDC594D1A` |
| `test_p1_2_evidence_api_hardening.py` | 38,949 bytes | `673947B009B67C05176E8D0002EC4A8213221617CC697151DCF18B310B2DDA01` |
| `test_p1_3_emergency_routing_expanded.py` | 13,167 bytes | `717A2AF1D526E73D825432F0180EBF0CFC302E86DE4C784DB2D895D0134ACA40` |
| `test_p1_4_frontend_and_audio_contract.py` | 3,576 bytes | `002658F2F4341978AF32341FC3796E481C3B8F4B5ABCF69B8E33B6F2808EB7D0` |
| `test_p1_5_traceability_and_preservation.py` | 4,901 bytes | `D761A147DB2993A5AA7F52A30532FBA477654665184ABAE059BC7CAA896F448B` |

**Archive Manifest & Self-Exclusion Note:** The canonical archive packages 29 files in total (these 27 source, test, fixture, and configuration files, plus this preservation report `PHASE_3_STAGE_3_1_PRESERVATION_AND_TRACEABILITY_REPORT.md`, and the root manifest container `preservation_manifest.json`). The report is hashed post-generation into `preservation_manifest.json`. To prevent a circular hashing paradox, `preservation_manifest.json` explicitly self-excludes its own entry from its internal `archive_manifest` dictionary. Its authoritative post-generation SHA-256 digest is published externally in the signed release dossier and cryptographically sealed by the outer canonical ZIP archive SHA-256.
