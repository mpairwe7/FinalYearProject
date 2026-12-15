# Runbook: Sunbird faster-whisper ASR in CPU images

The HF Space and the Compose CPU API image embed
`Sunbird/faster-whisper-51-african-languages`, a 51-language CTranslate2
Whisper export. The image includes the roughly 3.09 GB fp16 model bundle;
`faster-whisper` loads it for CPU int8 inference with four threads. The model
is the first ASR tier when `FLAG_SUNBIRD_FASTER_WHISPER=true`. Whisper-SALT,
Whisper+LoRA, Sherpa, generic faster-whisper, and configured cloud recognizers
remain later fallbacks.

## Build access

The ASR repository is gated. The Hugging Face account behind `HF_TOKEN` must
have accepted its access conditions, as well as the Pocket TTS repository's
conditions used by the same image. GitHub Actions reads `HF_TOKEN` as a
BuildKit secret; local Docker builds use the same secret mechanism. The token
is not stored in the image. Compose downloads both speech bundles when it
builds the `api` service:

The generic backend and Crane Cloud dependency sets pin
`huggingface-hub==1.31.0` and cap `fsspec` at 2026.6.0. The cap matches
`datasets==5.0.1` in the root requirements so CI and image builds can share
the lock constraints. Speech inference uses baked files and does not need a
Hub token.

```bash
cd App
read -rsp "Hugging Face token: " HF_TOKEN
printf '\n'
export HF_TOKEN
docker compose build api
unset HF_TOKEN
```

For the shared Crane Cloud/HF Space image, from the repository root:

```bash
docker buildx build \
  --secret id=hf_token,env=HF_TOKEN \
  -f App/Dockerfile.cranecloud \
  -t landwind/ura-chatbot:cranecloud .
```

`SUNBIRD_ASR_REVISION` selects a Hub branch, tag, or commit and defaults to
`main`. The downloader resolves it to an immutable commit, verifies required
files, and writes `model_manifest.json` with SHA-256 digests and the Apache-2.0
attribution. The fetched model is loaded from disk at runtime, with
`local_files_only=true`.

## Language and fallback behavior

The model card advises passing an explicit language because automatic language
detection is unreliable with its customized Whisper language tokens. The
speech service translates the five app locale codes through the bundled
`language_map.json` (`en`, `lg`, `sw`, `nyn`, `ach`). If the request uses
`auto`, an unsupported code, or the primary returns no transcript or fails, the
service continues through its existing ASR backends. It does not send a guessed
language to this model.

The Hub card also notes a feature-normalization difference from its reference
pipeline. This integration does not claim parity with the published WER; use
the configured ASR fallbacks if the primary errors. Review speech quality on
the deployment's own language and audio set before treating model output as
validated.

## Roll out and troubleshoot

`App/deploy/hf-space/replicate_secrets.py` sets `SPEECH_ENABLED=true`,
`FLAG_SUNBIRD_FASTER_WHISPER=true`, the baked model directory, and four CPU
threads in the Space settings. The image sets the ASR defaults too, so
inference does not depend on a runtime Hugging Face download.

| Symptom | Check |
|---|---|
| Image build returns gated-repo or 401/403 errors | Confirm the HF token account accepted access to both gated Sunbird model repos and the GitHub `HF_TOKEN` secret is current. |
| ASR falls through before loading the primary | Check `FLAG_SUNBIRD_FASTER_WHISPER`, the files under `/app/models/faster-whisper-51-african-languages`, and `model_manifest.json`; review the API log for the loader error. |
| ASR falls through for an explicit locale | Confirm the locale appears in `language_map.json`; aliases absent from that file are deliberately handled by later recognizers. |
| Automatic-language ASR uses another backend | Expected behavior: the model card advises explicit language hints, so `auto` skips this tier. |
| CPU inference is slow | Confirm `SUNBIRD_FASTER_WHISPER_CPU_THREADS=4` and check CPU quota and contention; the model is CPU-only in these images. |

The embedded CTranslate2 export is Apache-2.0. Its `NOTICE.md` and manifest
ship with the model files; Hugging Face access conditions are separate from
the license.
