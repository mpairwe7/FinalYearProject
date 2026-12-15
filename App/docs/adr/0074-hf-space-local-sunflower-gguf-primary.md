# ADR-0074: Local Sunflower GGUF as the HF Space TTT primary

## Status

Accepted — 2026-12-15

## Context and Problem Statement

The HF Space currently falls through to a hosted TTT chain on CPU deployments.
The supplied `Sunflower-Qwen3.5-9B-Q4_K_M.gguf` is a GGUF artifact, so the
existing Transformers loader cannot load it directly. The Space is a public
Docker Space whose repository is the build context, and its Space secrets can
override Dockerfile environment defaults copied from Crane Cloud.

The model is 5,681,011,936 bytes. Its SHA-256 is
`ab91ba1bdc43f24c768b1269ee48a2ca8e5942e328a7826534a0deae456143fc`. The
upstream Sunflower model card calls the checkpoint a preview and says not to
treat that checkpoint as a production pin. The Space runs CPU Basic hardware,
so memory and generation latency must be bounded. The Space repository has a
1 GB storage limit, while the GGUF is 5.68 GB. The exact artifact is already
available in the public `landwind22/ssra-assist-sunflower-qwen3.5-9b-q4-k-m`
model repository, at commit `d35ef9911900abbdd8890598148cc4bc8638ddc8`.

## Decision Drivers

- Make the supplied GGUF the HF Space's local T1 primary without changing the
  separate Crane Cloud/GPU deployment.
- Keep the application on its existing OpenAI-compatible `vllm` request path.
- Pin the inference runtime source and verify the model artifact during build.
- Keep the local model server bound to loopback and limit context, parallel
  slots, CPU threads, and application concurrency.
- Record the upstream preview status, license, public hosting, and unmeasured
  CPU quality/latency.

## Considered Options

1. Set `LLM_MODEL` to the `.gguf` path and leave the current backend unchanged.
   Rejected: the in-process Transformers loader does not serve GGUF files.
2. Download the model from a separate Hub repository at runtime. Rejected:
   this would make startup depend on Hub access and a runtime credential, and
   would leave the model outside the Space build artifact.
3. Fetch the already hosted GGUF from a separate public HF model repository at
   a pinned commit, verify it with Docker's remote `ADD --checksum`, and run a
   pinned llama.cpp server beside the app. Selected: the Space repo stays under
   its storage quota, the build verifies the exact artifact, and no model
   download token is needed during build or startup.

## Decision Outcome

The Space Dockerfile uses `ADD --checksum=sha256:...` to fetch
`Sunflower-Qwen3.5-9B-Q4_K_M.gguf` from public model repo
`landwind22/ssra-assist-sunflower-qwen3.5-9b-q4-k-m` at commit
`d35ef9911900abbdd8890598148cc4bc8638ddc8`. The model is 5,681,011,936 bytes
and its SHA-256 is
`ab91ba1bdc43f24c768b1269ee48a2ca8e5942e328a7826534a0deae456143fc`. The HF
Space Dockerfile builds llama.cpp from release tag `b13263`, places the GGUF at
`/app/models/sunflower-qwen3.5-9b-q4_k_m/model.gguf`, verifies its SHA-256
again, and writes `model_manifest.json`. A supervised `llama-server` listens only on
`127.0.0.1:18011` and serves the alias `Sunbird/Sunflower-Qwen3.5-9B` with an
8,192-token context and one slot. The app uses its existing OpenAI-compatible
backend with `LLM_BACKEND=vllm`, `VLLM_BASE_URL=http://127.0.0.1:18011/v1`,
and `LLM_PRIMARY_BACKEND=local`. The loopback endpoint does not require a key;
the image and replicated Space settings leave `VLLM_API_KEY` unset so no dummy
credential is baked into the image or stored as a Space secret.

The remote `ADD --checksum` is an intentional, narrow exception to Checkov's
`CKV_DOCKER_4` COPY preference: COPY cannot fetch a remote URL, while Docker's
checksum option verifies the exact public model bytes during the build.

`App/deploy/hf-space/replicate_secrets.py` writes the same model settings after
copying Crane Cloud's environment, so a secrets refresh does not redirect the
Space back to a remote model. Configured cloud generation remains available
as a fallback. The GGUF remains publicly downloadable from its public model
repo. The production GPU image and Crane Cloud model settings are unchanged.

## Consequences

- The Space build downloads 5.68 GB of model data and the final image grows by
  at least that amount; llama.cpp is compiled during each uncached Space build.
- The model remains publicly downloadable from its separate HF model repo; the
  Space's 1 GB source repository does not store a copy.
- The CPU server handles one request at a time and limits context to 8,192
  tokens. Initial live logs observed local generation reaching the configured
  120-second deadline and exhausting the cloud fallback budget. The first
  smoke overlapped a Space restart and recorded seven HTTP 502s. After adding
  readiness polling, two runs received 5/9 and 4/9 responses; 4–5 requests per
  run exceeded the client's 60-second timeout. Their p95 values were
  60.188s and 60.121s, with error rates of 44.44% and 55.56%. Runtime logs
  show generation reached its 120-second deadline before the app logged HTTP
  200, after the client had timed out. The 30-second p95 and 5% error targets
  remain unmet; full latency and answer-quality evaluation are pending.
- The upstream model is a preview checkpoint and has not passed the project's
  release evaluation gates in this quantization. Retrieval, deterministic
  tax calculations, and output guards still apply; this does not establish
  model quality.
- The model repo and Space are public. The model card identifies Apache-2.0
  licensing.
- If the local server fails, the app follows its configured fallback policy;
  if no fallback is enabled, existing extractive/FAQ behavior remains.

## Confirmation

- Build verifies the GGUF's pinned SHA-256 and records it in
  `/app/models/sunflower-qwen3.5-9b-q4_k_m/model_manifest.json`.
- Confirm `llama-server` is supervised, `/health` returns ready at port 18011,
  and `/v1/models` reports the expected alias after the Space build.
- Confirm app generation uses `backend=vllm` and the local model name in logs;
  measure CPU latency and the repository's TTT quality gates before claiming
  production validation.
- HF CLI deployed commit `08b1319c6baf99fb20f9934bc8f6883bdd9c47f2`; `hf spaces
  wait` returned `RUNNING`, and the runtime SHA matched the deployed commit.
  Build logs show the image push and pgvector dense-leg check completed. The
  first live smoke did not complete under its previous 10-minute limit; a
  later run overlapped the next Space restart and recorded 7/9 HTTP 502s. The
  readiness-gated runs avoided restart errors but timed out on 4/9 and 5/9 CPU
  generations at the smoke client's 60-second limit (p95 60.188s and 60.121s;
  error rates 44.44% and 55.56%). The configured 30-second p95 and 5% error
  targets remain unmet.
- Runbook: `App/docs/runbooks/hf-space-local-ttt.md`.
