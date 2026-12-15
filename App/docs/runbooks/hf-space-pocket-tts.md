# Runbook: Sunflower Pocket TTS in the HF Space image

The HF Space uses `Sunbird/sunflower-pocket-tts-multilingual-onnx` as its first
batch TTS tier. The int8 ONNX graphs and five default voice prompts are baked
into `landwind/ura-chatbot`; the running app does not download model files.
The same image also embeds the 3.09 GB Sunbird faster-whisper ASR model; see
the [ASR runbook](hf-space-sunbird-asr.md). Orpheus, Sunbird cloud TTS, and
edge-tts remain fallback tiers.

## Build access

The model repos are gated by Hugging Face access conditions. Accept the terms
for both Pocket TTS and faster-whisper ASR with the account used for the build,
then store its read token as the GitHub Actions secret `HF_TOKEN`. The Crane
Cloud image workflow uses it only as a BuildKit secret. Do not pass it with
`--build-arg` or put it in the image's runtime variables. The built image
contains no token or Hub cache.

For local Compose builds, make the accepted account's token available in the
shell as `HF_TOKEN` (Compose uses it for the build secret):

```bash
cd App
read -rsp "Hugging Face token: " HF_TOKEN
printf '\n'
export HF_TOKEN
docker compose build api
unset HF_TOKEN
```

The Compose file mounts that value as the `hf_token` build secret. `App/.env`
can still hold `HF_TOKEN` for the application's existing runtime features; it
is also used by `replicate_secrets.py` when updating Space settings. The `api`
target embeds both speech models; utility services such as the corpus indexer
do not need the build secret.

The OWASP ZAP CI smoke build sets `FETCH_POCKET_TTS=false` and
`FETCH_SUNBIRD_ASR=false`: speech is disabled during that scan, so the job
does not download gated multi-GB bundles or need `HF_TOKEN`. Normal Compose
builds keep both fetches enabled by default; the environment overrides are
available for other builds that only need the API without speech.

For a direct shared Space-image build from the repository root, export
`HF_TOKEN` in the shell first; `--secret` reads that host variable without
adding it to Docker build args:

```bash
docker buildx build \
  --secret id=hf_token,env=HF_TOKEN \
  -f App/Dockerfile.cranecloud \
  -t landwind/ura-chatbot:cranecloud .
```

`POCKET_TTS_REVISION` selects a Hub branch, tag, or commit for the TTS build. It
defaults to `main`; the downloader resolves that ref to a commit and writes the
commit and SHA-256 of every copied file to
`/app/models/sunflower-pocket-tts-multilingual-onnx/model_manifest.json`.
`POCKET_TTS_VARIANT` defaults to `int8` (146 MB of ONNX graphs). Set it to
`fp32` at build time to bake the larger FP32 graphs instead. The model card's
int8 WER/CER evaluation is pending, so track that limitation in deployment
reviews.

## Roll out and confirm

After the image is pushed and the HF Space is rolled to its new image, ensure
`POCKET_TTS_ENABLED=true` is present in Space secrets. Running
`App/deploy/hf-space/replicate_secrets.py` sets this switch alongside the other
runtime settings. `SPEECH_ENABLED=true` must also remain set for the Space's
speech routes to run.

Check `GET /v1/speech/voices`. With a complete embedded bundle it lists one
`sunflower_pocket_tts` choice per supported UI locale (`en`, `lg`, `sw`, `nyn`,
`ach`) and marks it as the default when available. Then call `POST /v1/tts` with
a short phrase in each locale. A successful local response reports
`backend: "sunflower_pocket_tts_onnx"` and a voice such as `pocket:lg:Namuli`.
When no provider is available for a locale, the catalogue retains its first
choice as a deterministic default and marks it unavailable.

## Troubleshoot

| Symptom | Check |
|---|---|
| Image build returns gated-repo or 401/403 errors | Confirm `HF_TOKEN` is a GitHub Actions secret and its Hugging Face account accepted both gated speech model repositories' conditions. |
| Build says a graph or voice file is missing | Check the selected Hub revision still contains the five graph files, tokenizer files, and the five prompt paths in `App/scripts/fetch_pocket_tts_onnx.py`. The build fails rather than shipping a partial bundle. |
| Voice catalogue omits Pocket TTS or marks it unavailable | Check `POCKET_TTS_ENABLED`, `POCKET_TTS_MODEL_DIR`, the selected `POCKET_TTS_VARIANT`, and the manifest/files inside the image. |
| `/v1/tts` reports another backend | Read the API log for `Sunflower Pocket TTS unavailable` or timeout messages; the service continues through the existing fallback chain. |
| Voice sounds clipped or repeats | Keep individual synthesis requests short. The ONNX export caps generation at `POCKET_TTS_MAX_FRAMES` (default 375); the upstream model card notes occasional early stops or repeated prompt audio. |

The model is CC BY 4.0. Its attribution ships with the image; the Hub access
condition and its model license are separate from Sunbird's hosted API terms in
the vendor record.
