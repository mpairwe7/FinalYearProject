# ADR-0072: Embed Sunflower Pocket TTS in CPU and Space Images

## Status

Accepted — 2026-12-15

## Context and Problem Statement

The HF Space used hosted TTS providers for its default speech path. That path
adds network latency and sends narration text to a third party. The Space and
the Compose CPU image have no local model that can speak the five UI locales.
Sunbird publishes `Sunbird/sunflower-pocket-tts-multilingual-onnx`, a
multilingual Pocket TTS export designed to run with sherpa-onnx on CPU. The
model repository requires an accepted Hugging Face access condition before
files can be downloaded.

## Decision Drivers

- Make the same multilingual TTS model available in the immutable HF Space image.
- Keep synthesis offline after the image build.
- Preserve existing voice tiers as fallbacks if the model is disabled or fails.
- Avoid storing the Hugging Face token in an image layer or model bundle.
- Record the resolved model revision and hashes for the bundled files.

## Considered Options

1. Call a hosted inference API. The model has no inference provider, and a
   hosted path would continue sending narration text off the Space.
2. Download at container startup. This makes availability depend on runtime
   egress and credentials, and adds model download time to cold starts.
3. Download during image build with a BuildKit secret and copy the files into
   the image. This makes startup offline and keeps the credential out of the
   resulting artifact.

## Decision Outcome

Use option 3. `App/Dockerfile.cranecloud` downloads the int8 ONNX graphs and
five default voice prompts during the shared Crane Cloud/HF image build.
`App/Dockerfile` and `App/Dockerfile.gpu` support the same bundle for Compose
serving builds. The Compose API enables it and passes `HF_TOKEN` only as a
BuildKit secret. With the Dockerfile frontend pinned at 1.7, each build reads
the mounted secret file at `/run/secrets/hf_token` inside the model-fetching
`RUN` instead of using the newer secret-mount `env=` option. The CI image
workflow does the same and requires the repository secret `HF_TOKEN`; its
account must have accepted the model repository's access conditions.

`app.speech.pocket_tts` runs the embedded files through sherpa-onnx and is the
first batch TTS tier when `POCKET_TTS_ENABLED=true`. It uses one approved
reference voice per UI locale. Failure falls through to the existing chain.
Orpheus remains the low-latency streaming model for GPU receptionist calls.

The build writes `model_manifest.json` with the resolved Hub commit and SHA-256
for each included graph, tokenizer file, and voice prompt. The model is CC BY
4.0; the image includes its attribution. Runtime speech does not need `HF_TOKEN`
or outbound Hugging Face access.

## Consequences

- The image grows by the int8 model bundle and selected voice prompts; CI fails
  if the token is missing, access is not accepted, or any required file is absent.
- Runtime synthesis stays local when Pocket TTS succeeds; cloud TTS remains a
  fallback for model or runtime failures.
- The voice catalogue chooses the first available provider as each locale's
  default. If every provider is unavailable, it keeps the first listed choice
  as a deterministic default while reporting `available: false`.
- Upstream int8 WER/CER evaluation is pending. The deployment uses int8 to keep
  the CPU image smaller; quality evidence remains identified in the model card.
- Rebuilding with `POCKET_TTS_REVISION=main` resolves the then-current commit;
  the resulting image records that immutable revision and artifact digests.
- Hugging Face access and model terms are separate from Sunbird's hosted API
  terms recorded in `App/governance/vendors/sunbird-ai/README.md`.

## Confirmation

The Space image's `/v1/speech/voices` catalogue should list the embedded Pocket
voice as the available default for `en`, `lg`, `sw`, `nyn`, and `ach`. The image
contains `model_manifest.json`, and `/v1/tts` reports
`sunflower_pocket_tts_onnx` when that tier answers. Operators can check build
and fallback details in `App/docs/runbooks/hf-space-pocket-tts.md`.
