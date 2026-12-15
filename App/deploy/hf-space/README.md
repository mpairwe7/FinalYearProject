---
title: URA Chatbot
emoji: 🗣️
colorFrom: yellow
colorTo: red
sdk: docker
app_port: 8080
pinned: false
short_description: URA assistant — local Sunflower TTT and CPU speech models
---

# URA Chatbot — Hugging Face Docker Space (second pipeline)

A deployment of the URA Chatbot independent of Crane Cloud. It layers the
Space-specific CPU services on the shared `landwind/ura-chatbot` image built by
`.github/workflows/ura-chatbot-build-push.yml`. The HF Space build also compiles
the pinned llama.cpp server and fetches the GGUF from its existing public model
repo using a pinned revision and SHA-256. The container bundles FastAPI + Next.js + nginx under supervisord and
listens on port 8080 (`app_port` above).

- **TTT:** `Sunbird/Sunflower-Qwen3.5-9B` GGUF Q4_K_M (5.68 GB) is served
  locally by llama.cpp as the primary generator for all supported locales.
  The build checks SHA-256
  `ab91ba1bdc43f24c768b1269ee48a2ca8e5942e328a7826534a0deae456143fc`.
  It is fetched from the separate public model repo
  [`landwind22/ssra-assist-sunflower-qwen3.5-9b-q4-k-m`](https://huggingface.co/landwind22/ssra-assist-sunflower-qwen3.5-9b-q4-k-m)
  at a pinned commit using Docker's remote `ADD --checksum`; it remains publicly
  downloadable. The Sunbird API and Workers AI remain fallback tiers when
  configured and reachable.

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

The shared base image contains the 3.09 GB CTranslate2 ASR export and the int8
ONNX TTS graphs with five default voice prompts. Each bundle records its
resolved Hub commit and file hashes. The Space layer builds llama.cpp from
release tag `b13263`, fetches the pinned GGUF with a SHA-256 checksum, and
bakes it into the image. No HF token is required, and the Space repository's
1 GB storage quota is not used for the GGUF. ASR inference runs offline from
`/app/models/faster-whisper-51-african-languages`; its model card requires an
explicit language, and the app's locale aliases are read from the bundled
`language_map.json`. TTS runs offline from
`/app/models/sunflower-pocket-tts-multilingual-onnx`. The ASR model is Apache
2.0; Pocket TTS is CC BY 4.0; the Sunflower model is Apache 2.0. Attribution
and the GGUF hash are included with the model manifest.

The HF Space uses CPU Basic hardware. The TTT server is limited to one request
at a time and an 8,192-token context to bound memory. CPU latency and model
quality on this Space have not yet been measured against the repository's
release gates. Sunflower-Qwen3.5-9B is a preview checkpoint; see the upstream
model card before treating it as a validated production model.

`replicate_secrets.py` sets `SPEECH_ENABLED=true`, `POCKET_TTS_ENABLED=true`,
`FLAG_SUNBIRD_FASTER_WHISPER=true`, and the local GGUF TTT endpoint settings
for the Space. ASR requests with an
explicit locale use the embedded primary; automatic-language requests and any
local failure use the existing ASR fallback chain. If Pocket TTS fails or is
disabled, the existing Sunbird/edge-tts chain remains available. See
`App/docs/runbooks/hf-space-sunbird-asr.md` and
`App/docs/runbooks/hf-space-pocket-tts.md` for speech build and runtime checks,
and `App/docs/runbooks/hf-space-local-ttt.md` for the local model server.

To roll to a newer image, bump the `FROM` tag in `Dockerfile`.
