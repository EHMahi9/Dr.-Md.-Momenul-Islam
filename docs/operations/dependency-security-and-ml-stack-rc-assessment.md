# Stage 3.2-B.4.20 RC — ML Dependency Pinning & Vulnerability Assessment (`#1D` / `#1F`)

> **Scope & Status:** Formal RC dependency audit record for Petition `#1D` (accepted at commit `b4e31bb`) and Petition `#1F` security sign-off. Documents exact tested dependency versions, pinned approved model snapshot revisions and SHA-256 digests of every load-affecting file, runtime loader controls, and full call-path reconciliation across all 45 deduplicated `pip-audit` advisories under `docs/11-testing-strategy.md` §24.

---

## 1. Exact Tested RC Dependency Stack (`#1D` Baseline)

`backend/requirements.txt` specifies version ranges for several ML dependencies. The verified RC baseline resolved and tested across 20 real load/retrieve/teardown cycles (`total_wall=702.036s`, steady post-teardown RSS `1244.75–1249.73 MiB`) and 25 multilingual/clinical/ambiguous/OOC/emergency queries is:

| Package | Requirement Spec (`backend/requirements.txt`) | Exact Tested Version | `pip check` | `tokenizers` Bench Result |
|---|---|---|---|---|
| `torch` | `torch==2.5.1` | `2.5.1` | Clean | Passed (`EXIT=0`) |
| `sentence-transformers` | `sentence-transformers>=2.2.0,<4.0.0` | `3.4.1` | Clean | Passed (`EXIT=0`) |
| `transformers` | `transformers>=4.40.0,<4.50.0` | `4.49.0` | Clean | Passed (`EXIT=0`) |
| `huggingface-hub` | `huggingface-hub>=0.20.0,<1.0.0` | `0.36.2` | Clean | Passed (`EXIT=0`) |
| `tokenizers` | transitive (`transformers` pin) | `0.21.4` | Clean | **0 CVEs**, Passed (`EXIT=0`) |
| `numpy` | `numpy>=2.0.0,<2.3.0` | `2.2.6` | Clean | Passed (`EXIT=0`) |
| `alembic` | `alembic==1.20.1` | `1.20.1` | Clean | Clean |

Upgrade candidates `tokenizers==0.23.1`, `0.23.2`, and `0.23.3` failed strict resolution against `backend/requirements.txt` (`ResolutionImpossible`: `transformers==4.49.0` requires `tokenizers>=0.21,<0.22`) and crashed on `import sentence_transformers` even with unpinned `transformers>=5.0.0` + `torch==2.5.1` (`PyTorch >= 2.6 is required`, `NameError: name 'nn' is not defined`).

---

## 2. Pinned Approved Model Revisions, Verified Weight Formats, and Loader Hardening

The RC neural retrieval runtime (`FrozenDualAnchorRetrievalService` in `backend/app/services/retrieval_service.py`) loads strictly two CPU-only models from exact pinned local cache revisions (`APPROVED_HF_MODEL_SPECS`). Remote fallback is blocked (`local_files_only=True`, `trust_remote_code=False`), and every load-affecting file's SHA-256 digest is verified before loading:

### `intfloat/multilingual-e5-small` — Pinned Revision `614241f622f53c4eeff9890bdc4f31cfecc418b3`
| File | SHA-256 Digest | Format / Security Role |
|---|---|---|
| `model.safetensors` | `1a55775f53449dac10a2bcbc312469fac40b96d53198c407081a831f81c98477` | Safetensors weights only (0 `.bin`/`.pt`/`.pth`/`.pkl`) |
| `config.json` | `69137736cab8b8903a07fe8afaafdda25aac55415a12a55d1bffa9f581abf959` | Model architecture (`BertModel`), no remote/attn injection |
| `modules.json` | `c6e29747481e8b5dd2b58401966aeac910de39092f90cda9a704b1545f902b04` | Built-in `sentence_transformers.models.{Transformer,Pooling,Normalize}` only |
| `1_Pooling/config.json` | `987f7a67a38fa564c849bb5d277c52ab9088a84368fc0be31a354125aebb12a0` | Pooling config |
| `README.md` | `0038de97aee16258cecbad7ffda4b4febd6953e747a00e0ddbc8e6ed241e9c1c` | Snapshot card (closed allowlist) |
| `sentence_bert_config.json` | `948201d8329907aae938fa62f9ceeed53f5694dacc2b87b9f3b78b37ee986529` | Sequence length / casing config |
| `tokenizer.json` | `0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39` | Fast tokenizer definition |
| `tokenizer_config.json` | `a1d6bc8734a6f635dc158508bef000f8e2e5a759c7d92f984b2c86e5ff53425b` | Tokenizer behavior config |
| `special_tokens_map.json` | `d05497f1da52c5e09554c0cd874037a083e1dc1b9cfd48034d1c717f1afc07a7` | Special tokens mapping |
| `sentencepiece.bpe.model` | `cfc8146abe2a0488e9e2a0c56de7952f7c11ab059eca145a0a727afce0db2865` | Vocabulary binary |

### `BAAI/bge-reranker-v2-m3` — Pinned Revision `953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e`
| File | SHA-256 Digest | Format / Security Role |
|---|---|---|
| `model.safetensors` | `d9e3e081faff1eefb84019509b2f5558fd74c1a05a2c7db22f74174fcedb5286` | Safetensors weights only (0 `.bin`/`.pt`/`.pth`/`.pkl`) |
| `config.json` | `13dcd6c31d9fec9d1d8e158702072f62d7fa7d312a64b9fe057bec9a08cfe41a` | Model architecture (`XLMRobertaForSequenceClassification`) |
| `tokenizer.json` | `69564b696052886ed0ac63fa393e928384e0f8caada38c1f4864a9bfbf379c15` | Fast tokenizer definition |
| `tokenizer_config.json` | `7e4c1cc848840aeccdd763458c18dd525eb0f795c992e00ebe9c28554e7db2d4` | Tokenizer behavior config |
| `special_tokens_map.json` | `8c785abebea9ae3257b61681b4e6fd8365ceafde980c21970d001e834cf10835` | Special tokens mapping |
| `sentencepiece.bpe.model` | `cfc8146abe2a0488e9e2a0c56de7952f7c11ab059eca145a0a727afce0db2865` | Vocabulary binary |

### Runtime Integrity & Corpus Binding Controls
1. **Verified Local Snapshot Path Resolution (`_resolve_approved_snapshot_dir`):** Only approved model identifiers resolve, and only to their exact pinned `snapshots/<approved_revision>` cache folder. Missing snapshots fail closed (`RuntimeError`) rather than downloading remote models (even if `HF_HUB_OFFLINE` is unset).
2. **Pre-Load Tamper & Pickle Check (`_verify_hf_snapshot_safety`):** Fails closed if any `.py` file or pickle checkpoint (`.bin`, `.pt`, `.pth`, `.pkl`, `.pickle`, `.ckpt`) exists in the snapshot, verifies `modules.json` contains built-in `sentence_transformers.models.*` classes only, and asserts exact SHA-256 parity on every load-affecting file above.
3. **Safetensors & Local-Only Loader Arguments:** Passes `snap_dir`, `local_files_only=True`, `trust_remote_code=False`, and `model_kwargs={"use_safetensors": True}` / `automodel_args={"use_safetensors": True}` directly into `SentenceTransformer` and `CrossEncoder`.
4. **Approved Corpus Binding:** `FrozenDualAnchorRetrievalService` enforces `FROZEN_NHS_CORPUS_MANIFEST_SHA256` (`44d0602f730d6460e6fefa431bd5c09005b48ce92b47d02832532e5868d4aa58`) at load time, and `GET /api/v1/ready` + `GET /api/health` verify the same digest.

---

## 3. Complete Call-Path Reconciliation of All 45 Deduplicated `pip-audit` Advisories

Across `freeze_0.21.4.txt`, `tokenizers==0.21.4` has **0 advisories**, while 61 raw entries deduplicate to **45 unique advisories** across three packages:

### 3.1 `sentence-transformers==3.4.1` (1 Unique Advisory)
- **`PYSEC-2026-4164` (`CVE-2026-68770`, `GHSA-jhr6-gm9c-rqjv`, fix `5.6.0`):** `import_module_class` local-path `trust_remote_code=False` bypass when loading arbitrary local directories containing custom `modules.json` / `modeling_*.py`.
  - **Call-Path Analysis & RC Control:** RC passes only verified cache snapshot directories pinned via `APPROVED_HF_MODEL_SPECS` after `_verify_hf_snapshot_safety` confirms zero `.py` files and exact `modules.json` digest (`built-in sentence_transformers.models.*` only). Upgrade to `5.6.0+` deferred post-RC because it pulls `transformers>=5.x` + `torch>=2.6`.

### 3.2 `transformers==4.49.0` (24 Unique Advisories — Complete Groups)
| Advisory Subgroup (IDs) | Affected Component / Call Path | Reachability & Mitigation / Deferral Disposition |
|---|---|---|
| **Checkpoint Conversion RCEs (8):** `CVE-2025-14920` (Perceiver), `CVE-2025-14921` (Transformer-XL), `CVE-2025-14924` (megatron_gpt2), `CVE-2025-14926` (SEW), `CVE-2025-14927` (SEW-D), `CVE-2025-14928` (HuBERT), `CVE-2025-14929` (X-CLIP), `CVE-2025-14930` (GLM4) | Legacy model weight/config conversion scripts for unused architectures | **Unreachable (Deferred):** RC loads only static `BertModel` (`e5-small`) and `XLMRobertaForSequenceClassification` (`bge-reranker-v2-m3`); no conversion scripts or untrusted models ever run. |
| **Config/Kernel/Hub Loader & Serialization Advisories (5):** `CVE-2026-4372` / `GHSA-29pf-2h5f-8g72` (`_attn_implementation_internal` in `AutoModelForCausalLM.from_pretrained`, fix `5.3.0`), `CVE-2026-5241` / `GHSA-fgcw-684q-jj6r` (`LightGlueConfig` nested `trust_remote_code`), `CVE-2026-1839` / `GHSA-69w3-r845-3855` (`Trainer._load_rng_state` `rng_state.pth`, fix `5.0.0`), `CVE-2026-9856` / `GHSA-xrqw-3rrv-vx5w` (`PreTrainedTokenizerBase`/`ProcessorMixin.save_pretrained` `chat_template` path traversal, fix `5.10.0`), `CVE-2026-80047` / `GHSA-x9r9-c232-4q39` (`GenerativePreTrainedModel.load_custom_generate` remote cache write) | `AutoModelForCausalLM`, `LightGlue`, `Trainer`, `save_pretrained()`, `GenerativePreTrainedModel.load_custom_generate()`, and untrusted `config.json` / `tokenizer_config.json` | **Unreachable / Controlled (Deferred):** RC never instantiates `AutoModelForCausalLM`, `LightGlue`, `Trainer`, or `GenerativePreTrainedModel`, and never calls `save_pretrained()` or `load_custom_generate()`. In addition, `_verify_hf_snapshot_safety` cryptographically locks `config.json` and `tokenizer_config.json` digests (`69137736...`, `13dcd6c3...`, `a1d6bc87...`, `7e4c1cc8...`) and forces `local_files_only=True`, preventing remote writes or altered configs from reaching model initialization. |
| **ReDoS & Image Utilities (11):** `CVE-2025-2099` (`testing_utils`), `CVE-2025-1194` (`tokenization_gpt_neox_japanese`), `CVE-2025-3262`, `CVE-2025-3263`, `CVE-2025-3264`, `CVE-2025-3777` (`image_utils.py`), `CVE-2025-3933` (`DonutProcessor`), `CVE-2025-5197`, `CVE-2025-6051` (`EnglishNormalizer`), `CVE-2025-6638` (`MarianTokenizer`), `CVE-2025-6921` (`AdamWeightDecay`) | Unused testing/training/vision/legacy-tokenizer modules or dynamic module remote fetch | **Unreachable (Deferred):** None of these classes/functions exist in the runtime request or loader paths (`dynamic_module_utils` remote fetch disabled via `local_files_only=True` + SHA-256 locked snapshots). |

### 3.3 `torch==2.5.1` (20 Unique Advisories)
- **Checkpoint `torch.load` Pickle Bypasses (`GHSA-53q9-r3pm-6pq6` / `CVE-2025-32434` fix `2.6.0`; `GHSA-63cw-57p8-fm3p` / `CVE-2026-24747` fix `2.10.0`):**
  - **Call-Path Analysis & RC Control:** Both approved snapshots contain `model.safetensors` exclusively with zero pickle files; `FrozenDualAnchorRetrievalService` enforces `use_safetensors=True` and refuses any snapshot containing `.bin`/`.pt`/`.pth`/`.pkl`/`.ckpt` files before model initialization, eliminating `torch.load` pickle deserialization from the RC runtime path.
- **Training / Compiler / Profiler / Unreachable Ops (18 remaining CVEs: `CVE-2025-2149`, `2953`, `2998`, `2999`, `3000`, `3001`, `3730`, `46148`, `55551..55560`, `CVE-2026-4538`, etc.):**
  - Affect `torch.jit.script`, `torch.compile`/Inductor, `profiler`, `ctc_loss`, `lstm_cell`, `linalg.lu`, `mkldnn_max_pool2d`, `pt2` export loader, or quantized ops — none are invoked by eager CPU `SentenceTransformer`/`CrossEncoder` inference on locked models, and arbitrary tensors/graphs are never accepted from user input.
  - Coordinated post-RC upgrade to `torch>=2.10.0` + `transformers>=5.10.0` + `sentence-transformers>=5.6.0` (plus full 20-cycle stability and 25-query parity re-verification) is tracked for post-RC hardening.
