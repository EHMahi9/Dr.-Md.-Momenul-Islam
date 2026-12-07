# Stage 3.2-B.4.20 RC — ML Dependency Pinning & Vulnerability Assessment (`#1D` / `#1F`)

> **Scope & Status:** Formal RC dependency audit record for Petition `#1D` (accepted at commit `b4e31bb`) and Petition `#1F` security sign-off. Documents the exact tested dependency versions, verified model weight formats and revisions, runtime loader protections, and CVE reachability/deferral disposition under `docs/11-testing-strategy.md` §24.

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

Upgrade candidates `tokenizers==0.23.1`, `0.23.2`, and `0.23.3` failed strict resolution against `backend/requirements.txt` (`ResolutionImpossible`: `transformers==4.49.0` requires `tokenizers>=0.21,<0.22`) and failed at `import sentence_transformers` even with unpinned `transformers>=5.0.0` + `torch==2.5.1` (`PyTorch >= 2.6 is required`, `NameError: name 'nn' is not defined`).

---

## 2. Verified Model Revisions, Weight Formats, and Loader Hardening

The RC neural retrieval runtime (`FrozenDualAnchorRetrievalService` in `backend/app/services/retrieval_service.py`) loads strictly two CPU-only models from the offline HuggingFace cache (`HF_HUB_OFFLINE=1` supported via `local_files_only=True`):

| Model Role | Model ID | Verified Local Snapshot Revision | Weight File & Format | `modules.json` Check | SHA-256 Digest (`model.safetensors`) |
|---|---|---|---|---|---|
| Dense Bi-Encoder | `intfloat/multilingual-e5-small` | `614241f62253c4eeff9890bdc4f31cfecc418b3` | `model.safetensors` **only** (0 `.bin`/`.pt`/`.pth`/`.pkl` files) | Built-in `sentence_transformers.models.{Transformer,Pooling,Normalize}` only | `1a55775f53449dac10a2bcbc312469fac40b96d53198c407081a831f81c98477` |
| Cross-Encoder Reranker | `BAAI/bge-reranker-v2-m3` | `953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e` | `model.safetensors` **only** (0 `.bin`/`.pt`/`.pth`/`.pkl` files) | Standard `XLMRobertaForSequenceClassification` (0 `.py` files) | `d9e3e081faff1eefb84019509b2f5558fd74c1a05a2c7db22f74174fcedb5286` |

### Code-Level Runtime Controls Implemented in `FrozenDualAnchorRetrievalService`
1. **Safetensors-Only Enforcement:** `model_kwargs={"use_safetensors": True}` (`SentenceTransformer`) and `automodel_args={"use_safetensors": True}` (`CrossEncoder`) are explicitly passed so `torch.load` pickle deserialization is blocked at loader configuration level.
2. **Pre-Load Snapshot Integrity Gate (`_verify_hf_snapshot_safety`):** Before loading either model, scans the resolved local snapshot directory and fails closed (`RuntimeError`) if any `.py` file or pickle weight file (`.bin`, `.pt`, `.pth`, `.pkl`, `.pickle`, `.ckpt`) is present, if `model.safetensors` is missing, or if `modules.json` declares any class outside `sentence_transformers.models.*`.
3. **Remote-Code & Revision Controls:** Explicitly passes `trust_remote_code=False`, pins `revision` to the verified cached snapshot revision when resolved locally, and sets `local_files_only=True` when `HF_HUB_OFFLINE=1`.
4. **Operational Cache Protection:** Offline model cache lives in read-only host/container storage outside application request write paths; end-user queries are never treated as model identifiers or file paths.

---

## 3. Deduplicated `pip-audit` Advisory Triage (`#1D` Baseline `0.21.4` Stack)

Across the complete baseline environment (`pip-audit`), `tokenizers==0.21.4` has **0 advisories**, while 61 raw advisory entries deduplicate to **45 unique advisories** across three packages:

| Package (`Version`) | Raw Hits / Unique IDs | Key Advisories / Fix Versions | Reachability in RC Runtime & Mitigation / Deferral Disposition |
|---|---|---|---|
| `sentence-transformers` (`3.4.1`) | 1 / **1** (`PYSEC-2026-4164` / `CVE-2026-68770`, fix `5.6.0`) | `import_module_class` local-path `trust_remote_code=False` bypass via `modules.json` / `modeling_*.py` | **Mitigated for RC:** RC loads only fixed config model IDs from verified cache (`modules.json` contains built-in classes only; `_verify_hf_snapshot_safety` fails closed on any `.py` file or non-`sentence_transformers.models.*` class). Deferring upgrade to `5.6.0+` because it requires coordinated `transformers >= 5.x` + `torch >= 2.6`. |
| `transformers` (`4.49.0`) | 37 / **24** (8 RCE conversion advisories `CVE-2025-14920..14930`, 16 ReDoS/utility advisories starting `4.50.0`+) | Untrusted checkpoint converters (`Perceiver`, `Transformer-XL`, `megatron_gpt2`, `SEW`, `SEW-D`, `HuBERT`, `X-CLIP`, `GLM4`); ReDoS in `testing_utils`, `DonutProcessor`, `MarianTokenizer`, `AdamWeightDecay`, `image_utils` | **Unreachable in RC runtime (Documented Deferral):** RC never exposes model-conversion, training/optimizer, image/audio/vision processors, or `testing_utils` to untrusted inputs; only static CPU inference on `BertModel` (`e5-small`) and `XLMRobertaForSequenceClassification` (`bge-reranker-v2-m3`) via safetensors + verified local snapshots. Upgrade deferred to post-RC coordinated ML stack bump (`transformers>=5.x`). |
| `torch` (`2.5.1`) | 23 / **20** (includes checkpoint RCE `GHSA-53q9-r3pm-6pq6` fix `2.6.0` & `GHSA-63cw-57p8-fm3p` fix `2.10.0`; JIT/FX/Inductor/profiler/RNN DoS & memory issues) | `torch.load` (`weights_only=True`) pickle bypasses; `torch.jit.script`, `torch.compile`/Inductor, `nn.utils.rnn`, `mkldnn_max_pool2d`, `linalg.lu`, `ctc_loss` | **Unreachable / Mitigated in RC runtime (Documented Deferral):** Neither loaded model ships pickle checkpoints (`.safetensors` only enforced by `_verify_hf_snapshot_safety` + `use_safetensors=True`); application runs eager CPU inference only without `torch.compile`, Inductor, JIT user scripts, or untrusted checkpoint loading. Coordinated `torch>=2.10.0` + `transformers` + `sentence-transformers` upgrade with full 25-query & 20-cycle parity re-validation is tracked post-RC. |
