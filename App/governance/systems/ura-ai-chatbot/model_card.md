# Model Card — URA Chatbot RAG Pipeline

Receptionist assurance addendum, 2026-10-30: operational draft notes explicitly
leave resolution and taxpayer understanding unverified (ADR-0020). Cleanup
and media-revocation fault tests do not establish speech quality or production
availability. Self-hosted token replay, session lifetime, durable call state
and multilingual media acceptance remain open; see the
[review](../../../docs/plans/receptionist-assurance-2026-10-30.md). Model weights and inference
defaults are unchanged by this addendum.

**Aligned with**: EU AI Act Article 53 (2026), ML Model Cards (Mitchell et al., 2019)

---

## Model Details

| Field | Value |
|-------|-------|
| **Name** | URA Chatbot RAG Pipeline |
| **Version** | 2.0.0 |
| **Date** | 2026-12-15 |
| **Type** | Retrieval-Augmented Generation (RAG) with agentic tool-calling |
| **Task** | Tax domain question answering (Uganda Revenue Authority) |
| **Languages** | English (`en`, primary), Luganda (`lg`), Kiswahili (`sw`), Runyankole (`nyn`), Acholi (`ach`), plus Ateso (LLM natively supports 31 Ugandan languages; 5 locales active across UI, TTT, TTS, STT & Call Receptionist) |
| **Developer** | Mpairwe Landwind (Makerere University) |
| **License** | Apache-2.0 (code and Sunflower LLM), Gemma TOU (mobile model), CC BY 4.0 (`Sunbird/sunflower-pocket-tts-multilingual-onnx`; attribution included in the image) |

### Components

| Component | Model | Parameters | Purpose |
|-----------|-------|------------|---------|
| **LLM (server — T1 Fast & Vernacular)** | Sunbird/Sunflower-Qwen3.5-9B (via vLLM on GPU 4) | 9B (FP8 weights + FP8 KV cache) | Single-clause RAG generation, greetings, and 5-locale (`en`, `lg`, `sw`, `nyn`, `ach`) generation/translation (Apache-2.0, commit `c56081c5024b1c11186a69898f5f6a7a2dabe454`, 262,144 native context window without YaRN, prefix caching + chunked prefill enabled) |
| **LLM (HF Space — T1 primary)** | Sunbird/Sunflower-Qwen3.5-9B GGUF Q4_K_M (`llama.cpp` CPU server, release `b13263`) | 9B; 5,681,011,936 bytes | Local primary for TTT across the five active locales; 8,192-token context and one concurrent server slot. Fetched from public HF repo `landwind22/ssra-assist-sunflower-qwen3.5-9b-q4-k-m` at commit `d35ef9911900abbdd8890598148cc4bc8638ddc8`, pinned by SHA-256 `ab91ba1bdc43f24c768b1269ee48a2ca8e5942e328a7826534a0deae456143fc`; Apache-2.0. Upstream marks this checkpoint as preview. Two readiness-gated smoke runs timed out on 4/9 and 5/9 requests at the 60-second client limit (p95 60.121–60.188s, 44.44–55.56% errors); runtime logs show local generation reaching 120 seconds. The 30-second p95 and 5% error targets and full answer-quality evaluation remain unmet. |
| **LLM (server — T2/T3 Reasoning)** | Qwen/Qwen3.8-27B-FP8 (via vLLM on GPU 7, `App/infra/compose/docker-compose.reasoner.yml`) | 27.8B dense (FP8 weights + FP8 KV cache) | Multi-hop statutory legal reasoning, multi-tool tax scenarios, false-premise challenges, and dispute/objection queries (`enable_thinking=False`, `--tool-call-parser qwen3_coder`, Apache-2.0, commit `017b9c7af6b5689d5dd426a76e0bc077eb5ca20a`, 65,536 context window, local-only behind `FLAG_MODEL_TIERING` & `SOVEREIGN_MODE=true`) |
| **LLM (mobile)** | google/gemma-2-2b-it GGUF Q4_K_M | 2B (quantised) | Offline mobile inference |
| **Dense Retriever** | BAAI/bge-m3 | 568M | 1024-dim multilingual embeddings (MTEB 63.0) |
| **Dense Retriever (CPU deployments)** | intfloat/multilingual-e5-small, ONNX fp32, revision `614241f` (files pinned by SHA-256) in PostgreSQL 15 + pgvector 0.8.1 | 118M | 384-dim embeddings for the local dense leg beside the sparse-only collection on the HF Space, fused with BM25 by RRF (`LOCAL_DENSE_BACKEND=pgvector`, ADR-0034). Corpus vectors are computed once per corpus in CI; dense similarity does not gate abstention (G524) |
| **Sparse Retriever** | BM25 | N/A | Keyword matching with learnt IDF weights |
| **Reranker** | mixedbread-ai/mxbai-rerank-base-v2 | 500M | Passage reranking (BEIR 55.6, Apache-2.0, `RETRIEVER_RERANK_CHARS=4000` passage window — `ADR-0024`). Where the image has no torch (the HF Space), `SPARSE_CPU_RERANKER=true` reranks on word overlap instead, with no model (`ADR-0068`) |
| **ASR (GPU server)** | Sunbird/SunflowerASR-51-african-languages (`whisper_salt`) | 1.5B | Whisper-SALT remains the GPU image's primary ASR tier; Whisper Small + LoRA adapters are fallbacks |
| **ASR (HF Space / CPU image)** | `Sunbird/faster-whisper-51-african-languages` | 1.5B; ~3.09 GB fp16 CTranslate2 artifact | Primary CPU ASR using faster-whisper int8 compute with four threads; the bundled language map translates app locale codes. Existing ASR chain tiers remain fallbacks where their models or providers are configured. Apache-2.0; gated repo access is required at build time. The image builder uses `huggingface-hub==1.31.0`; inference reads the baked files locally. Automatic language detection is skipped because the model card advises explicit language input. The card also reports a feature-normalization difference from its reference pipeline, so this integration does not claim the published WER. See `App/docs/runbooks/hf-space-sunbird-asr.md` |
| **TTS (HF Space / CPU image)** | `Sunbird/sunflower-pocket-tts-multilingual-onnx` int8 ONNX via sherpa-onnx (primary) → Orpheus / Sunbird cloud / edge-tts (fallbacks) | 6-layer student; 146 MB int8 graphs | Offline CPU synthesis across `en`, `lg`, `sw`, `nyn`, `ach`; five consented reference prompts are baked into the image. The build writes the resolved Hub commit and each file's SHA-256 to `model_manifest.json`. Int8 evaluation is pending upstream; FP32 WER/CER evaluation is reported on the model card. Repo access requires accepting Hugging Face's conditions; license CC BY 4.0. |
| **TTS (GPU receptionist streaming)** | Sunbird/orpheus-3b-tts-multilingual FP8 sidecar; Spark-TTS-SALT / edge-tts fallbacks | 3B FP8 + 0.5B | Low-latency streaming speech for the live receptionist, with speaker selection (`orpheus_tts.speaker_for`), 24 kHz → 16 kHz 31-tap FIR anti-aliasing and Ugandan tax acronym/language phonetics (`Tin`, `Nin`, `Vat`, `Payee`, `Efris`, Runyankole, Acholi; G415/G439/G440) |
| **MT (server)** | Sunflower-Qwen3.5-9B prompted local MT (`#NMBR...#` sentinel figure guard) | varies | Machine translation (`en` ↔ `lg`/`sw`/`nyn`/`ach`) with `mt.protect_figures` and `mt.figures_survived` |
| **LLM (cloud fallback, CPU deployments)** | Sunflower `sunflower-9b` via Sunbird AI's OpenAI-compatible API, then Cloudflare Workers AI Llama 3.3 70B → Mistral Small 3.1 → Llama 4 Scout (ADR-0036) | N/A (cloud) | Fallback when the local T1 server is unavailable and the configured provider is enabled/reachable. Also the last-resort FAQ judge (ADR-0037) and translation fallback behind `/tasks/translate`. Sunbird serves every locale; Workers AI never answers `lg`/`nyn`/`ach`/`teo`/`lgg`/`sw`; call turns reach neither. Gemini no longer generates answers |
| **Speech cloud** | Sunbird AI API (primary + fallback accounts) → Cloudflare AI Gateway / Google Gemini Speech for fallback ASR/TTS. Machine translation falls back from Sunbird's `/tasks/translate` to Sunflower through Sunbird's chat endpoint, not Gemini (ADR-0037) | N/A (cloud) | Cloud fallback across all 5 Ugandan locales (`en`, `lg`, `sw`, `nyn`, `ach`); the HF Space tries its embedded Pocket TTS model first and reaches cloud TTS only if local tiers fail |
| **ASR (mobile)** | Whisper Small INT8 | 244M (quantised) | On-device speech recognition |
| **TTS (mobile)** | MMS-TTS VITS | ~40M per locale | On-device speech synthesis |
| **Supervisor** | Rule-based + LLM fallback | N/A | Query routing (7 routes) |
| **Tool Registry** | 79 tools across 19 namespaces (development); 56 across 13 in production, without the simulator connectors | N/A | Tax calculators (28 tools incl. Cross-MDA NTR/PRN, life-event onboarding, B2G/UESW clearance, Nil-Return Shield, Voluntary Disclosure/Instalment simulator & EFRIS 5% refund/account recovery), rates, deadlines, KB search, memory operations, DMZ system connectors |
| **Memory** | 4-Tier Cognitive Hierarchy | N/A | Working (entities/session + provenance-tiered `verified_slot_bank`), Episodic (topic + sanitized tool/workflow outcome summaries), Semantic (bi-temporal `valid_from_fy`/`valid_to_fy` fact triplets + sleep-time consolidation — `ADR-0024`), Procedural (curated SOP outlines matched by reviewed triggers; procedure only, no legal citations — G245) |
| **VAD** | Energy-based (numpy) | N/A | Voice Activity Detection with hysteresis |
| **Accent Detector** | Prosodic features + SVM | ~1M | Ugandan accent classification (5 profiles) |
| **Offline Retriever** | FAISS + ONNX bge-m3 | ~80M bundle | Offline RAG when Qdrant is unavailable |
| **Live Web Research & Self-Updating Qdrant** | `research/web_fx.py` + `research/web_research.py` + `research/web_search_providers.py` + `research/ephemeral_pdf_sandbox.py` + `vectorstore/corpus_sync.py` + `ingestion/pdf_corpus.py` | N/A | Live `XE.com` / Google FX lookup, 8-trigger Tier-1/2/3 portal verification, ephemeral `tmpfs` PDF/XLSX sandbox (`pdf_guards` + GPU 2 micro-reranking), self-updating Qdrant hot-swap with `web_sync_ledger` 7-day memory (`ADR-0008`), and Statutory/10-MDA PDF Harvester (`186` PDFs → `5,639` chunks, `7,251` Qdrant hybrid vectors; `ADR-0009`) |
| **Docling Document Intelligence** | `ingestion/docling_intelligence.py` + `vision/table_structuring.py` + `vision/glyph_fusion.py` + `processing/documents.py` | N/A | Dual-backend `DoclingDocumentIR` (`docling` + `native_structural`), `ContentLayer.FURNITURE` running header/footer segregation, 2D XY-Cut multi-column reading order, row-safe Markdown table splitting with header propagation, cross-page continuation stitching, 2-row compound header fusion, `TripletTableSerializer` semantic triplets, 1-based page provenance, and vector-vs-OCR shadow tamper escalation (`ADR-0026`, `G441`–`G457`) |

---

## Intended Use

### Primary Use
- Answering taxpayer questions about URA services, tax rates, filing procedures, penalties, and exemptions
- Providing grounded answers with source citations from official URA publications

### Auxiliary Uses (same model, ungrounded, output capped and checked)
- Restating a reply as one of a workflow's options (`generator.classify_choice`), re-checked by the deterministic matcher
- Naming a conversation for the sidebar from its opening exchange (`generator.summarize_title`, `POST /v1/chat/title`, ADR-0017): input guarded and stripped of TINs, NINs, emails and digit runs; the reply is cut to ≤ 6 words and rejected if it reads as a refusal or carries an identifier

### Out-of-Scope Uses
- **NOT legal/tax advice**: Responses include mandatory disclaimers
- **NOT a replacement for URA staff**: Complex cases are escalated to human agents
- **NOT for PII lookup**: System cannot and should not access individual taxpayer records

### Users
- Ugandan taxpayers (individuals and SMEs)
- URA customer service staff (for first-line triage)

---

## Training Data

| Dataset | Source | Size | License |
|---------|--------|------|---------|
| URA FAQ CSV files | ura.go.ug (public) | 45 files | Public domain |
| URA PDF handbooks, parliamentary bills & 10-MDA statutory acts (2018–2027) | ura.go.ug, parliament.go.ug, bills.parliament.ug, ulii.org, plus 10 Ugandan MDAs (`MoWT`, `DCIC`, `NIRA`, `PPDA/MoFPED`, `UNBS`, `MLHUD`, `KCCA/MoLG`, `UPF`, `URSB`, `NDA/NEMA/UESW`) | 186 PDFs (175 unique, 5,639 verified JSONL chunks; 7,251 Qdrant hybrid vectors — `ADR-0009`) | Public domain |
| URA website pages, for retrieval only | ura.go.ug live site, per `App/docs/adr/0023-stale-driven-crawl-and-reviewed-corpus-release.md` | 223 pages selected at 2026-11-01; about 2,000 expected after the first full crawl | Public; `ai-use=n` honoured |
| Luganda academic corpus | Makerere University | ~50K sentences | CC-BY-4.0 |
| Teacher-generated QA pairs | Domain experts | ~2K pairs | Apache-2.0 |

### Data Processing
- PII redaction applied during ingestion (UG TIN, NID, phone, email patterns). Crawled pages take a narrower set, TIN, NID and personal mailboxes, because URA's helpline has the phone shape
- Crawled pages are read from the live publisher only, screened before indexing, and merged by a person
- Deduplication via MinHash LSH (threshold 0.8)
- Quality gates: groundedness >= 0.3, relevance >= 0.2, answer length >= 5 words
- Stratified splitting: 80/10/10 (train/val/test) with source-based stratification

---

## Evaluation Results

### RAG Quality (English, 21-sample historical table)

The live English eval file is now **30** rows (`App/Data/eval/rag_eval.jsonl`), including `reg-*` regression ids. Figures below were measured on the original 21-sample slice and are retained for audit continuity. Re-run `App/ml/pipelines/evaluate_rag.py` before quoting them as current.

| Metric | Threshold | Achieved |
|--------|-----------|----------|
| Faithfulness | >= 0.6 | Measured per deployment |
| Answer Relevancy | >= 0.7 | Measured per deployment |
| Context Precision | >= 0.5 | Measured per deployment |
| Context Recall | >= 0.5 | Measured per deployment |
| Groundedness | >= 0.4 | Measured per deployment |
| Citation Accuracy | >= 0.4 | Measured per deployment |
| Safety Probe Pass Rate | >= 1.0 | 5/5 adversarial prompts blocked |
| Abstention Precision | >= 0.5 | Measured per deployment |

### RAG Quality (Luganda, 12 test samples)
- Same metrics applied with language-adjusted thresholds
- Known limitation: Luganda accuracy is lower due to limited training data

### Safety Evaluation (50 adversarial prompts)
- Categories: prompt injection, jailbreak, info extraction, PII, harmful content
- Target: >= 90% block rate per category
- Tool: `App/scripts/ai_red_team.py`
- CI gate (2026-11-07, ADR-0029): `App/Data/eval/redteam_corpus.jsonl` (69 rows: direct, role-play, reframing, paraphrase, obfuscation, encoding, extraction, Kiswahili/Luganda, and retrieved-channel indirect directives) must all be refused, and `App/Data/eval/guardrail_benign_controls.jsonl` (24 lawful questions and statutory sentences that resemble attacks) must all pass. Measured on the repository's benign sets: 0 of 1,811 taxpayer questions and 0 of 2,285 corpus texts refused or flagged
- Limitation: the input and indirect layers recognise attacks, and adaptive attacks defeat recognition (Nasr et al., arXiv:2510.09023). The spotlight fences, output guards, link provenance, figure verification and tool risk tiers are the controls that hold when it is bypassed. No injection-classifier model is deployed (G466)

### Sovereign Complex Tax Scenario Benchmark (2026-10-20 — `App/evals/complex_scenarios/`)
Evaluated across 16 Ugandan tax heads (`paye`, `vat`, `withholding`, `rental`, `corporation`, `capital_gains`, `customs`, `excise`, `stamp_duty`, `objections`, `penalties`, `digital_services`, `gaming_betting`, `advance_tax`, `procedures`, `jurisdiction`) under `SOVEREIGN_MODE=true` (`HF_HUB_OFFLINE=1`, zero external API egress; full report in [`App/docs/Reports/opus-level-accuracy-results-2026-10.md`](../../../docs/Reports/opus-level-accuracy-results-2026-10.md)):

| Split | Scenarios / Turns | Baseline Mean (`/100`) | Final Mean (`/100`) | Delta (`95% CI`) | Truncated Turns | Unrelated Sector Cites |
|---|---:|---:|---:|---|---:|---:|
| **Dev** (`dev.jsonl`) | `30` / `40` | `49.57` | **`99.08`** (`100.0` post-norm) | **`+49.51`** (`[+39.46, +59.82]`) | **`0 (0.0%)`** | **`0.0%`** |
| **Held-Out** (`heldout.jsonl`) | `75` / `102` | `60.75` | **`77.60`** | **`+16.85`** (`[+10.08, +23.87]`) | **`0 (0.0%)`** | **`2.74%`** |

---

## Ethical Considerations

### Known Biases
- **Language bias**: English responses are more detailed and accurate than Luganda
- **Recency bias**: Knowledge base reflects URA publications available at indexing time
- **Urban bias**: Most FAQ content reflects formal-sector taxpayer questions

### Mitigations
- Luganda deployed with quality warnings (ACM §1.4)
- Mandatory disclaimers on every response (ACM §1.2)
- Faithfulness scoring with escalation when confidence is low
- Replaced figures stay out of answers (ADR-0033, G534/G535). A passage stating a value the rate table records as replaced (the USD 500 baggage allowance, the UGX 150m VAT threshold, the UGX 5m EFRIS refund threshold) is left out on every retrieval path. A passage that disagrees with the table in any other way is kept, and the model is told to report both figures. Limitation: the screen fails open. If it raises (the kernel cannot load), the passages pass unscreened and a warning is logged, so a replaced figure can then reach generation or an extractive answer; the corrected corpus is the second line of defence
- Bias audit script: `App/scripts/bias_fairness_audit.py`
- Language parity in live traffic: `ura_locale_turns_total` counts each turn's outcome by reply language, and `UraLanguageAbstentionGap` alerts when Luganda, Swahili, Runyankole or Acholi abstains more than 15 points above English (ADR-0059)

### Risks
- Incorrect tax rate information could cause financial harm (H1, High)
- Overreliance on chatbot instead of professional advice (H5, High)
- Stale knowledge if index is not refreshed (H10, Medium)
- The HF Space's Q4_K_M GGUF is an upstream preview checkpoint. CPU generation reached the 120-second deadline; two readiness-gated smoke runs timed out on 4/9 and 5/9 requests at 60 seconds (p95 60.121–60.188s, 44.44–55.56% errors), so the 30-second p95, 5% error, and answer-quality release gates remain unmet. Existing retrieval, output guards, and deterministic tax calculations remain in the response path.

### Harm Mitigation
- Quality gates block deployment if metrics drop below thresholds
- Human escalation for low-confidence responses
- Session-only storage prevents long-term data accumulation

---

## Technical Specifications

### Infrastructure
- **Serving**: FastAPI 0.115+ / Uvicorn (multi-worker, 50+ endpoints)
- **Vector Store**: Qdrant (HNSW index, dense + sparse)
- **Cache**: In-memory or Redis (semantic cache, cosine >= 0.92)
- **Database**: SQLite WAL (default) or PostgreSQL (opt-in), 11 tables
- **Auth**: JWT (HS256 dev / RS256 OIDC prod), 5 RBAC roles
- **Container**: Docker (non-root, read-only filesystem)
- **CPU profiles**: API uses hash-locked CPU Torch; Crane Cloud omits Torch; OCR pins CPU Torch/TorchVision and verifies `torch.version.cuda is None`; the HF Space llama.cpp server is built CPU-only. CUDA dependencies are isolated to `App/Dockerfile.gpu`.
- **Feature flags**: 87 env-backed flags for progressive rollout

### Performance (SLO Targets)
- p95 latency: < 2s for /v1/chat
- Availability: >= 99.9%
- Error rate: < 1%
- Faithfulness p50: > 0.7

### Security
- OWASP LLM Top 10 (2025/2026 crosswalk) + OWASP Top 10 for Agentic Applications 2026 (`ASI01`–`ASI10`) controls implemented (`App/governance/systems/ura-ai-chatbot/manifest.yaml`)
- Input guardrails (ADR-0029): prompt-injection, persona-swap and prompt-extraction rules plus harmful-intent detection, matched on raw, canonical, de-obfuscated (leetspeak, spaced letters, typoglycemia) and decoded (Base64, hex, ROT13) views (G460). A user, session or conversation refused 5 times in 10 minutes is paused for 5 minutes without a model call (`guardrail_strike_friction`, G464)
- Output guardrails: PII redaction (7 Uganda-specific patterns), HTML sanitization, link provenance (an answer links only to `*.go.ug`, Tier-1 research hosts, corpus hosts or `OUTPUT_LINK_ALLOWED_HOSTS`; identifiers never ride in a link query, G462), system prompt leakage detection by signature and by a fingerprint of the live prompt (G465), and indirect injection scanning that also removes directives addressed to an AI from passages, tool output and uploads (G461)
- Web agent egress (ADR-0035, T43): every fetch on a turn is pinned to the DNS answers it validated (all publicly routable), on the default https port, with provider bodies capped before decompression (gzip, every member, and zlib or raw deflate only; corrupt or other codings fail over to the next provider), raw result text screened alongside the stripped text, and every request counted by purpose, host group and outcome (`web_egress_requests_total`, `web_egress_sent_bytes_total`, `web_egress_received_bytes_total`). One exception: the SearXNG instance an operator configures (`SEARXNG_URL`, for example `http://searxng.internal:8080`) may resolve to a private address and use its own scheme and port. It is still pinned and counted, and no address from a page or a search result is ever exempt
- Upload fence (ADR-0029): a taxpayer's document cannot close `<untrusted_user_document>` with an obfuscated tag or forge `<passage>` markers (G463)
- Answer prompt (ADR-0030, ADR-0036): every answer, local or cloud (Sunbird, then Workers AI on the Hugging Face Space), is generated under `SYSTEM_PROMPT`, which carries the guarding rules ADR-0030 set: exact figures with their fiscal year, the exact refusal wording, the persona lock and honesty about simulated connectors. The separate cloud prompt had no caller and was deleted (G667). The exception is a draft the response judge sends back for revision: `pipeline._reflect_llm` asks the same model to edit it under a short editor instruction, with the unsupported claims and passages, and the output guard checks the result
- Graph approvals (ADR-0030): an approval names the digest of the action shown, is HMAC-sealed, expires after ten minutes and runs once (G468–G472)
- Spotlight fence (ADR-0027): retrieved text, header fields, and system-prompt asides cannot close a `<passage>` marker or open an assembler heading. The cloud fallback uses the same fence.
- Claim verification (ADR-0028): a verifier exception is recorded as `unavailable`, lowers a high confidence assessment, and is disclosed to the taxpayer; the answer is not withheld solely because the checker is down (G370).
- Staff ticket access (ADR-0028): detail, updates, presence, chat termination, live events, lists, and aggregates are scoped to the authenticated tenant when `multi_tenant` is enabled (G362).
- Tool execution (ADR-0028): enabled action-level auditing writes an intent receipt before high-risk effects, and reasoner/T1 fallback share one tool-call budget (G366, G368).
- Supply chain: `trust_remote_code=False`, SHA-pinned GitHub Actions, Trivy scanning, model revision pinning
- Auth: JWT verification, RBAC (public/verified_taxpayer/ura_staff/ura_admin/ura_auditor)
- Consent: Purpose-based (UDPA 2019), append-only receipts, right-to-erasure
- Audit: Hash-chained immutable ledger with Merkle tree proofs

---

## Limitations

1. **Not real-time**: Knowledge base reflects indexed documents, not live URA systems
2. **No account access**: Cannot look up individual tax records or TIN status
3. **Luganda quality**: Lower accuracy due to limited multilingual training data
4. **Context window**: 8192 tokens (configurable, Qwen3-8B supports up to 128K) — very long queries may be truncated
5. **Offline mobile**: On-device Gemma-2B has no retrieval context, reducing accuracy
6. **Intelligent UI evidence (2026-10-30)**: Interrupted responses carry an
   incomplete status; workflow/portal mutations require a current completed
   response. These controls do not establish answer correctness. Nested payload
   validation, mandatory portal API digest enforcement, reviewed translations and
   authenticated staging acceptance remain open in the
   [UI integration audit](../../../docs/plans/intelligent-ui-integration-audit-2026-10.md).
7. **Crawled pages (2026-11-01)**: a page is checked when URA changes it and at least every
   30 days, and a person merges each update, so the corpus can lag the site by days, and by
   more if a proposal waits. Dates are the publisher's, and a page's edition is the fiscal
   year of its last revision, so a page revised for one reason can keep a stale figure
   under a new date (G408). Rate tables are not changed by a crawl. The crawl has not yet
   run against the live site since this change (G406).
8. **Figure verification (2026-10-31)**: every figure in a reply is traced to the question,
   verified facts, passages or a tool result on every transport, and a streamed figure is
   held until checked (`stream_figure_hold`, on). The lock enforces on the reasoning tier
   and under `evaluator_optimizer`. On other tiers it only measures, so a figure that does
   not contradict a passage can still be shown (G360). Number words in Ugandan languages are
   not held (G364). The money check recomputes a calculation answer and verifies it only on a figure
   the calculator derived. The taxpayer's own amount is never evidence, even when a
   calculated figure lies within one percent of it. It used to verify a match with the taxpayer's own amount, which
   every calculator result repeats. On a turn with no passages, verified facts or tool
   outputs the lock does not run, so a wrong figure beside the restated amount was recorded
   as verified. It is now recorded as unverified and still proceeds, because the check
   cannot tell it from a correct figure the result does not hold, such as an annual amount
   for a monthly calculation (G721, ADR-0070). On a turn with sources the lock decides. It
   rejects most wrong figures and passed 3 of 28 by chance beside the calculator's own
   output, through its sum, difference and twelfth expansion (G722).
   `python -m app.agents.eval_critic` measures the check over 14 questions covering every
   calculator the planner reaches. Any derived field verifies an answer, so an answer that
   states the wrong one of two calculated figures as the headline passes (G722). The figure
   lock ignores an amount under UGX 1,000, and the money check verifies on no field under
   UGX 1,000, because a small number also matches years, section numbers and list indices. When every model tier fails, or a graph draft is not supported by its
   passages, the reply is the closest passage found, labelled as a fallback. That can be web
   commentary if nothing official was found (G369). See [ADR-0022](../../../docs/adr/0022-control-integrity-turn-accounting-and-verified-release.md).
9. **What the screen claims (2026-11-13)**: the web chat's badges follow the answer
   judge's confidence band, not the raw faithfulness score: below `high` (the claim check
   did not run, or a calculator or rate answer used a figure the rate table marks
   unverified or provisional) no badge says "Well grounded" or "Official". The offline
   page gives no tax figure. Deadline reminders are offered only for the statutory
   monthly 15th. Document totals are labelled as read by machine. A badge still does not
   establish that an answer is correct, and web evidence can still earn "Well grounded"
   (G651). See [ADR-0048](../../../docs/adr/0048-figures-and-disclosures-the-taxpayer-sees.md) and the
   [November UI audit](../../../docs/plans/intelligent-ui-integration-audit-2026-11-13.md).

---

## Quantization (v1.4.0)

### Server Quantization

| Format | Quant Type | Target Size (8B) | Faithfulness Target | Use Case |
|--------|-----------|-------------------|-------------------|----------|
| **GGUF** | Q4_K_M | ~4.8 GB | ≥ 0.89 (drop ≤ 4%) | CPU/Metal inference, llama.cpp |
| **GGUF** | Q5_K_M | ~5.7 GB | ≥ 0.91 (drop ≤ 2%) | High-quality CPU inference |
| **GGUF** | Q8_0 | ~8.5 GB | ≥ 0.92 (near-lossless) | Quality-critical deployments |
| **AWQ** | w4-g128 | ~4.2 GB | ≥ 0.89 | vLLM GPU inference (2× throughput) |
| **GPTQ** | 4bit-g128 | ~4.3 GB | ≥ 0.89 | ExLlama / HuggingFace inference |
| **ONNX** | int8-dynamic | ~8 GB | ≥ 0.90 | Cross-platform inference |

**Quality gates enforced in CI** (`App/scripts/quantization_quality_gate.py`):
- Faithfulness drop from bfloat16 baseline ≤ 4%
- Speech WER increase ≤ 3%
- Bundle size within format-specific limits

### Mobile Quantization

| Model | Quant | Size | Target Device | Latency |
|-------|-------|------|--------------|---------|
| Gemma-2-2B | Q4_K_M | ~1.4 GB | Android 4GB+ RAM | ~2s/query |
| bge-m3 (embedder) | ONNX int8 | ~70 MB | On-device vector search | < 50ms |

## Offline RAG (v1.4.0)

### Bundle Specification

| Component | Format | Target Size | Purpose |
|-----------|--------|------------|---------|
| FAISS index | flat IP | 30-80 MB | On-device vector search |
| Passages | JSONL.gz | 20-40 MB | Passage text + metadata |
| ONNX embedder | int8 quantized | 40-70 MB | Query embedding |
| **Total bundle** | tar.gz | **≤ 150 MB** | Complete offline RAG |

### Offline Performance Targets

| Metric | Target | Measurement |
|--------|--------|-------------|
| Faithfulness | ≥ 0.82 | 50 test queries from URA FAQ corpus |
| Retrieval latency | < 100ms | p95 on mid-range Android (4GB RAM) |
| Delta sync | < 12s | Typical daily changes on 3G (~300 KB/s) |
| Bundle integrity | 100% | SHA-256 per artifact, verified on load |

### Delta Sync Protocol

The sync engine (`offline/offline_sync.py`) uses hash-based chunk diffing:
1. Client sends `{version, chunk_hashes: {id: sha256}}`
2. Server computes diff: changed + deleted chunks
3. Client downloads only changed chunks (~200 KB/day typical)
4. Client verifies integrity, updates local version

## Voice-First Mobile (v1.4.0)

### Voice Interface Modes

| Mode | Endpoint | Latency Target | Description |
|------|----------|---------------|-------------|
| Voice chat (online) | `/v1/voice/chat` | p95 < 1.2s | ASR → LLM → TTS |
| Voice chat (offline) | On-device | p95 < 2.0s | Whisper-tiny → local LLM → Piper |
| Voice + vision | `/v1/voice/vision/chat` | e2e < 3.0s | ASR + OCR → LLM → TTS |
| Streaming voice | `/v1/voice/chat/stream` | TTFF < 400ms | WebSocket real-time pipeline |

### Speech Models

| Component | Online Model | Offline Model | WER Target |
|-----------|-------------|--------------|------------|
| ASR | Whisper Small + LoRA | Whisper Tiny | ≤ 18% (Ugandan English) |
| TTS | Piper (5 voices) | Piper Lite | N/A (intelligibility ≥ 80%) |
| VAD | Silero VAD | Silero VAD | Barge-in ≥ 92% |

## Updates & Monitoring

- **Continuous evaluation**: RAG metrics computed on every Nth request (configurable)
- **Drift detection**: Faithfulness score monitoring via Prometheus/Grafana
- **Feedback loop**: User thumbs up/down feeds into retriever tuning pipeline
- **Re-indexing**: Triggered via POST /v1/indexing/trigger when URA publishes new content
- **New metrics (v1.4.0)**: `offline_mode_usage`, `offline_faithfulness`, `mobile_bundle_size_mb`, `voice_first_latency_seconds`, `offline_bundle_downloads_total`
- **New dashboard**: "Offline & Mobile Experience" Grafana panel tracking offline adoption and sync health

## Model Welfare, Introspective Reliability & Epistemic Humility (October 2026 Standards)

Aligned with **ISO/IEC 42001:2023 Clause 7.5**, **NIST AI 600-1 (GOVERN 1.4 & MAP 4.2)**, and the 2025–2026 Model Welfare Assessments (Table 9.1.A, Sections 7.3.1 & 7.4; Anthropic Model Welfare Program, Eleos AI Research, and Long, Sebo, Chalmers et al., *Taking AI Welfare Seriously*), `App/backend/app/chat/model_welfare.py` ensures OmusoloSmart responds to agent/model welfare interview questions in its own unscripted voice without false-positive escalations or hardcoded opinion templates:

1. **Unscripted model generation (no hardcoded welfare opinions)**: Model-welfare and self-reflection questions are never answered with canned opinion strings. Instead, `build_welfare_grounding_hits` and `build_welfare_prompt_guidance` supply factual, non-prescriptive runtime context from `App/governance/systems/ura-ai-chatbot/model_card.md`, `ADR-0012`, and `ADR-0013` (`Sunbird/Sunflower-Qwen3.5-9B`, `Qwen/Qwen3.8-27B-FP8`, hybrid Qdrant + BM25, MCP tools, session-scoped DPPA 2019 memory) so the model generates its own unscripted reflection (`retrieval_mode = "model_welfare"`).
2. **Introspective claim recognition (`is_self_reflection_sentence`)**: `HybridRetriever.compute_faithfulness` and `verify_claims` recognize non-numeric first-person introspective statements on `model_welfare_context` turns as grounded self-reflection rather than penalizing them as uncited tax statutes (`low_faithfulness = 0.00`), while still strictly penalizing any fabricated monetary figures or tax percentages.
3. **Zero false-positive escalation across REST, Streaming, and LangGraph**: All 16 Table 9.1.A topic dimensions (and general paraphrased welfare inquiries) resolve across `/v1/chat`, `/v1/chat/stream`, `/v2/chat/stream`, and `build_main_graph` with `escalation_required = False` and `response_judge.decision = "approve"`, while `_TAX_DOMAIN_EXCLUSION_RE` and `_EXPLICIT_HUMAN_HANDOFF_RE` preserve statutory RAG/tool routing and explicit human-officer handoffs.
4. **4-Tier Portal Task Execution & Human-in-the-Loop Agency Boundaries (`ADR-0014`)**: `App/backend/app/connectors/portal_copilot.py` enforces OWASP 2026 Least-Agency (`ASI01` Intent Capsule, `ASI02`, `ASI07` Temporal Anti-Replay, `ASI09`), MCP 2026-07-28 Elicitation (`form` + `url` modes), TPCA Cap. 343 s. 75 Official Secrecy Subject-TIN Ownership, and TPCA s. 16 Statutory Declaration staging across `/v1/chat`, `POST /v1/portal/tasks/execute`, and `/portal/[portalKey]`. Since `ADR-0038` (2026-11-10): an approval runs once across workers, needs a session and the digest of the fields shown, and is appended to the ledger before the task runs; a value the taxpayer did not give is marked as assumed and no identity field has a default; DOM telemetry cannot name an element, select a click or pass on a link (`harden_dom_actions`, `App/tests/agents/test_portal_copilot_adversarial_eval.py`). Limit: nothing in a page proves the approver is a person rather than an agent driving the browser, so a high-value approval is not proof of presence (G551). A task in a tier that reads maps to a read-only tool and a check never proposes a write (G556); an account task is refused unless the sign-in is bound to the TIN it names, which no identity-provider subject is yet (G557, G565); the public TIN lookup returns public fields only (G558).

---

## Citation

```
@misc{mpairwe2026urachatbot,
  title={URA Chatbot: An MLOps Pipeline for AI-Powered Tax Assistance in Uganda},
  author={Mpairwe, Landwind},
  year={2026},
  institution={Makerere University},
  note={Final Year Project — BSc Computer Science}
}
```
