---
title: URA Chatbot
emoji: 🗣️
colorFrom: yellow
colorTo: red
sdk: docker
app_port: 8080
pinned: false
short_description: URA assistant — embedded Sunflower multilingual TTS
---

# URA Chatbot — Hugging Face Docker Space (second pipeline)

A deployment of the URA Chatbot independent of Crane Cloud. It reuses the
**same prebuilt image** that Crane Cloud runs (`landwind/ura-chatbot`, built by
`.github/workflows/ura-chatbot-build-push.yml`), so there is no separate build —
HF pulls the image and runs it. The container bundles FastAPI + Next.js + nginx
under supervisord and listens on port 8080 (`app_port` above).

- **Speech:** `Sunbird/sunflower-pocket-tts-multilingual-onnx` (int8 ONNX,
  bundled in the image and primary for English, Luganda, Swahili, Runyankole,
  and Acholi); Sunbird cloud and edge-tts remain fallbacks.
- **Translation:** Gemini (`gemini_flash`) via the Cloudflare AI Gateway.
- **Config:** supplied as Space **secrets**, mirroring the Crane Cloud app's
  environment (see `App/deploy/hf-space/` and `App/docs/CRANE_CLOUD_DEPLOYMENT.md` §7).

The image build downloads the ONNX graphs and five default voice prompts with a
BuildKit secret named `hf_token`. The GitHub `HF_TOKEN` secret must belong to an
account that accepted the model repository's access conditions. The token is
not saved in the image; the running Space synthesizes offline from
`/app/models/sunflower-pocket-tts-multilingual-onnx`. The embedded
`model_manifest.json` records the resolved Hub commit and file hashes. The
model is licensed CC BY 4.0 and its attribution is included in the image.

`replicate_secrets.py` sets `POCKET_TTS_ENABLED=true` for the Space. If the
embedded tier fails or is disabled, the existing Sunbird/edge-tts chain remains
available. See `App/docs/runbooks/hf-space-pocket-tts.md` for build and runtime
checks.

To roll to a newer image, bump the `FROM` tag in `Dockerfile`.
