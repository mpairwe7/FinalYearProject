# ADR-0073: Sunbird faster-whisper as the primary ASR in CPU images

## Status

Accepted — 2026-12-15

## Context and Problem Statement

The HF Space and Compose CPU serving image need an offline ASR primary that
covers the supported Ugandan locales. The generic faster-whisper backend
downloads a small base model at runtime and does not provide the requested
African-language coverage. Sunbird publishes
`Sunbird/faster-whisper-51-african-languages` as a gated CTranslate2 export
with an explicit language map. Its `model.bin` is approximately 3.09 GB, and
its model card advises explicit language selection because the exported model
uses customized Whisper language tokens. The card also reports a
feature-normalization difference from its reference pipeline.

## Decision Drivers

- Make the HF Space and Compose CPU image recognize speech offline after build.
- Use CPU inference with int8 compute and four threads.
- Keep existing ASR backends available as fallback tiers.
- Do not guess a language for a model whose card warns against auto-detection.
- Keep the gated-model token out of image layers and runtime inference.
- Record the resolved Hub revision, file hashes, license, and attribution.

## Considered Options

1. Download from Hugging Face at container startup. This requires runtime Hub
   access and credentials and adds a multi-gigabyte download to startup.
2. Keep the current generic faster-whisper base model first. It remains a
   useful fallback but does not provide the required African-language model.
3. Download the Sunbird CTranslate2 export during image build using a BuildKit
   secret and load it locally with faster-whisper. This makes runtime
   recognition offline while preserving the existing fallback chain.

## Decision Outcome

Use option 3. `App/scripts/fetch_sunbird_faster_whisper.py` downloads the
gated repository, checks the required snapshot files, and writes a manifest
with the resolved commit and SHA-256 digests plus Apache-2.0 attribution.
`App/Dockerfile.cranecloud` includes the model in the shared Crane Cloud/HF
Space image. `App/Dockerfile` and the Compose API build can include it for
local CPU serving. All builds pass `HF_TOKEN` only through the BuildKit secret
`hf_token`; with the Dockerfile frontend pinned at 1.7, the build reads its
mounted file at `/run/secrets/hf_token` inside the model-fetching `RUN`. The
credential never enters an image layer.

The generic and Crane Cloud dependency sets pin `huggingface-hub==1.31.0` and
cap `fsspec` at 2026.6.0 to keep their locks compatible with the root
application requirements. The image build uses Hub to download the gated
artifacts; inference reads the baked model files locally.

When the `sunbird_faster_whisper` registry flag is on, the ASR chain tries the
embedded model first using `WhisperModel(model_dir, device="cpu",
compute_type="int8", cpu_threads=4, local_files_only=True)`. The service maps
app locale codes through the bundled `language_map.json`. `auto`, unsupported
languages, empty output, and model errors continue through the existing ASR
chain. The HF Space and Compose CPU image enable this flag. The GPU deployment
keeps its current Whisper-SALT primary.

## Consequences

- CPU and HF Space images grow by the approximately 3.09 GB fp16 CTranslate2
  model bundle; it is loaded with int8 compute at runtime. Compose builds need
  additional disk and download time.
- A build token whose Hugging Face account has not accepted the repo's access
  conditions cannot produce the model-baked images.
- Automatic language detection does not use this primary. Those requests keep
  flowing to existing detection-capable backends.
- Published model quality uses a different feature-normalization path. This
  integration does not claim its WER; deployment quality must be reviewed on
  representative speech.
- If the primary is disabled, unsupported, empty, or unavailable, the prior
  recognizers and cloud fallback policy remain in service.

## Confirmation

The image contains the model files, `NOTICE.md`, and `model_manifest.json`.
That manifest identifies the source commit and file hashes. With an explicit
supported locale and the flag enabled, a successful transcription reports
backend `sunbird_faster_whisper_int8_cpu`; fallback requests retain their
existing backend identifiers. Build and runtime checks are in
`App/docs/runbooks/hf-space-sunbird-asr.md`.
