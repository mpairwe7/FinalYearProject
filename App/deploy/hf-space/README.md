---
title: URA Chatbot
emoji: 🗣️
colorFrom: yellow
colorTo: red
sdk: docker
app_port: 8080
pinned: false
short_description: URA assistant — embedded Sunbird CPU speech models
---

# URA Chatbot — Hugging Face Docker Space (second pipeline)

A deployment of the URA Chatbot independent of Crane Cloud. It reuses the
**same prebuilt image** that Crane Cloud runs (`landwind/ura-chatbot`, built by
`.github/workflows/ura-chatbot-build-push.yml`), so there is no separate build —
HF pulls the image and runs it. The container bundles FastAPI + Next.js + nginx
under supervisord and listens on port 8080 (`app_port` above).

- **Speech recognition:** `Sunbird/faster-whisper-51-african-languages` (CPU,
  int8 at runtime, four threads) is the primary ASR model. Whisper-SALT,
  Whisper+LoRA, Sherpa, generic faster-whisper, and the configured cloud paths
  remain fallback tiers where their models or providers are configured.
- **Speech synthesis:** `Sunbird/sunflower-pocket-tts-multilingual-onnx` (int8
  ONNX) is primary for English, Luganda, Swahili, Runyankole, and Acholi;
  Sunbird cloud and edge-tts remain fallbacks.
- **Translation:** Gemini (`gemini_flash`) via the Cloudflare AI Gateway.
- **Config:** supplied as Space **secrets**, mirroring the Crane Cloud app's
  environment (see `App/deploy/hf-space/` and `App/docs/CRANE_CLOUD_DEPLOYMENT.md` §7).

The image build downloads both models with a BuildKit secret named `hf_token`.
The GitHub `HF_TOKEN` secret must belong to an account that accepted access to
both gated repositories. The token is not saved in the image. The image
contains the 3.09 GB CTranslate2 ASR export and the int8 ONNX TTS graphs with
five default voice prompts. Each bundle records its resolved Hub commit and
file hashes. ASR inference runs offline from
`/app/models/faster-whisper-51-african-languages`; its model card requires an
explicit language, and the app's locale aliases are read from the bundled
`language_map.json`. TTS runs offline from
`/app/models/sunflower-pocket-tts-multilingual-onnx`. The ASR model is Apache
2.0; Pocket TTS is CC BY 4.0. Attribution is included with each bundle.

`replicate_secrets.py` sets `SPEECH_ENABLED=true`, `POCKET_TTS_ENABLED=true`,
and `FLAG_SUNBIRD_FASTER_WHISPER=true` for the Space. ASR requests with an
explicit locale use the embedded primary; automatic-language requests and any
local failure use the existing ASR fallback chain. If Pocket TTS fails or is
disabled, the existing Sunbird/edge-tts chain remains available. See
`App/docs/runbooks/hf-space-sunbird-asr.md` and
`App/docs/runbooks/hf-space-pocket-tts.md` for build and runtime checks.

To roll to a newer image, bump the `FROM` tag in `Dockerfile`.
