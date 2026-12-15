# Runbook: local Sunflower GGUF TTT in the HF Space

The HF Space serves `Sunbird/Sunflower-Qwen3.5-9B` locally through llama.cpp.
The GGUF is already stored in the public model repo
`landwind22/ssra-assist-sunflower-qwen3.5-9b-q4-k-m`; the Space build fetches
the pinned revision with a SHA-256-checked Docker `ADD`. This avoids the Space
repo's 1 GB source storage limit. The server is loopback-only at
`127.0.0.1:18011`; FastAPI reaches it through the existing OpenAI-compatible
`LLM_BACKEND=vllm` client. Sunbird AI and Workers AI remain configured fallback
tiers where enabled and reachable.

## Artifact and build

The artifact is Apache-2.0 under the upstream model card and is publicly
downloadable from the model repo. It is 5,681,011,936 bytes with SHA-256
`ab91ba1bdc43f24c768b1269ee48a2ca8e5942e328a7826534a0deae456143fc`.
The source repo revision is
`d35ef9911900abbdd8890598148cc4bc8638ddc8`. Docker verifies the remote SHA-256
at download time, and the Dockerfile verifies it again before creating the
model manifest. Update the pinned source revision and expected hash in the
Dockerfile, secret replication script, model card, and AIBOM manifest together
when replacing the file.

To upload a replacement from the machine holding the file:

```bash
hf upload landwind22/ssra-assist-sunflower-qwen3.5-9b-q4-k-m \
  /path/to/Sunflower-Qwen3.5-9B-Q4_K_M.gguf \
  Sunflower-Qwen3.5-9B-Q4_K_M.gguf \
  --repo-type model \
  --commit-message "Add Sunflower Qwen3.5 GGUF"
```

After uploading a replacement, update the model repo commit, hash, and size in
`App/deploy/hf-space/Dockerfile`, this runbook, the model card, and the AIBOM.
The Space build compiles llama.cpp from release tag `b13263` and fetches the
artifact at the pinned commit. Roll the updated Dockerfile through the existing
HF Space workflow so the local Dockerfile and the Space repo stay aligned.

## Runtime settings

The Dockerfile and `replicate_secrets.py` set:

| Setting | Value |
|---|---|
| `LLM_BACKEND` | `vllm` |
| `LLM_PRIMARY_BACKEND` | `local` |
| `LLM_MODEL` / `MODEL_T1` | `Sunbird/Sunflower-Qwen3.5-9B` |
| `VLLM_BASE_URL` | `http://127.0.0.1:18011/v1` |
| Server context / `LLM_CONTEXT_WINDOW` | `8192` tokens |
| Server parallel slots / `LLM_MAX_CONCURRENCY` | `1` |
| `LLM_MODEL_REVISION` | `sha256:<GGUF SHA-256>` |

The upstream model card marks the checkpoint as a preview. The HF Space's CPU
latency and this quantization's answer quality have not been evaluated against
the repository's release gates. Keep answer evaluation and the standard RAG
guards in place.

## PR smoke result and timing

The PR smoke sends one English question per topic cluster against the public
Space. It waits up to 15 minutes for both `/health` and `/ready` to return 200,
so a deployment restart is not counted as a chat failure. The first rollout
overlapped the Space restart and recorded seven HTTP 502 responses. Two later
readiness-gated runs avoided restart errors but received 5/9 and 4/9 responses;
4–5 requests per run exceeded the client's 60-second timeout. Their p95 values
were 60.188s and 60.121s, with error rates of 44.44% and 55.56%. Runtime logs
show local generation reaching the configured `LLM_DEADLINE_SECONDS=120`
before the app logged HTTP 200, after the smoke client had timed out. The
65-minute workflow allows readiness and the full retry budget, but its
30-second p95 and 5% error targets remain unmet.
The smoke report is published even when those NFR targets fail, so inspect its
NFR row before claiming performance acceptance. Full latency and
response-quality acceptance remain pending.

## Confirm and troubleshoot

After the Space reaches `RUNNING`, check these from Space logs or Dev Mode:

```bash
supervisorctl status llama-server
curl -fsS http://127.0.0.1:18011/health
curl -fsS http://127.0.0.1:18011/v1/models
cat /app/models/sunflower-qwen3.5-9b-q4_k_m/model_manifest.json
```

| Symptom | Check |
|---|---|
| Space build cannot fetch the GGUF | Confirm the public model repo contains the file at the pinned commit and that the `ADD` URL matches its exact filename. |
| Build fails SHA verification | The uploaded artifact differs from the recorded file; recompute SHA-256 and review/update all model records. |
| `llama-server` exits on startup | Check supervisor logs for an unsupported CLI option or model loader error; keep runtime tag `b13263` paired with this GGUF. |
| `/health` is not ready | Wait for the 5.68 GB model to load, then inspect the llama-server log for memory or GGUF errors. |
| App uses a remote model | Re-run `App/deploy/hf-space/replicate_secrets.py` and confirm `LLM_PRIMARY_BACKEND=local`, `LLM_BACKEND=vllm`, and the loopback URL are Space secrets. |
| Requests time out or the Space runs out of memory | Keep one slot and the 8,192-token context. Initial CPU logs reached the 120-second generation deadline; increase Space hardware before increasing context or concurrency, then rerun the latency and quality gates. |

The local server binds to loopback and exposes no public endpoint. Do not bind
it to `0.0.0.0`; nginx exposes only the app's port 8080.
