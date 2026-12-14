#!/usr/bin/env python3
"""Download the selected Sunflower Pocket TTS ONNX files for a container build.

The source repo requires Hugging Face terms acceptance. The caller supplies a
short-lived BuildKit secret; this script writes only model files and a digest
manifest to the image, never the token.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
from pathlib import Path

from huggingface_hub import HfApi, snapshot_download

REPO_ID = "Sunbird/sunflower-pocket-tts-multilingual-onnx"
VOICE_FILES = (
    "voices/eng/Grace.wav",
    "voices/lug/Namuli.wav",
    "voices/swa/Amina.wav",
    "voices/nyn/Grace.wav",
    "voices/ach/Akello.wav",
)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--revision", default=os.getenv("POCKET_TTS_REVISION", "main"))
    parser.add_argument("--variant", choices=("int8", "fp32"), default=os.getenv("POCKET_TTS_VARIANT", "int8"))
    args = parser.parse_args()

    token = os.getenv("HF_TOKEN", "").strip()
    if not token:
        raise SystemExit("HF_TOKEN build secret is required to download the gated TTS model")

    api = HfApi(token=token)
    info = api.model_info(REPO_ID, revision=args.revision)
    revision = info.sha
    if not revision:
        raise SystemExit(f"Hugging Face returned no commit id for {REPO_ID}@{args.revision}")

    args.output.mkdir(parents=True, exist_ok=True)
    allow_patterns = [
        f"{args.variant}/*.onnx",
        "vocab.json",
        "token_scores.json",
        *VOICE_FILES,
    ]
    snapshot_download(
        repo_id=REPO_ID,
        revision=revision,
        local_dir=args.output,
        allow_patterns=allow_patterns,
        token=token,
    )

    graph_names = (
        "flow_lm_flow.onnx",
        "flow_lm_main.onnx",
        "mimi_encoder.onnx",
        "mimi_decoder.onnx",
        "text_conditioner.onnx",
    )
    files = [
        *(f"{args.variant}/{name}" for name in graph_names),
        "vocab.json",
        "token_scores.json",
        *VOICE_FILES,
    ]
    missing = [name for name in files if not (args.output / name).is_file()]
    if missing:
        raise SystemExit(f"Model snapshot is incomplete; missing: {', '.join(missing)}")

    records = []
    for name in files:
        path = args.output / name
        records.append({"path": name, "size_bytes": path.stat().st_size, "sha256": sha256(path)})
    manifest = {
        "repo_id": REPO_ID,
        "revision": revision,
        "variant": args.variant,
        "license": "cc-by-4.0",
        "attribution": {
            "creator": "Sunbird AI",
            "source": f"https://huggingface.co/{REPO_ID}",
            "license_name": "Creative Commons Attribution 4.0 International",
            "license_url": "https://creativecommons.org/licenses/by/4.0/",
            "changes": f"Bundled the {args.variant} ONNX export and five selected reference voice prompts for sherpa-onnx inference.",
        },
        "files": records,
    }
    (args.output / "model_manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    (args.output / "NOTICE.md").write_text(
        "# Model attribution\n\n"
        "Sunflower Pocket TTS multilingual ONNX by Sunbird AI.\n\n"
        f"Source: https://huggingface.co/{REPO_ID}\n\n"
        "License: [Creative Commons Attribution 4.0 International (CC BY 4.0)]"
        "(https://creativecommons.org/licenses/by/4.0/).\n\n"
        f"Changes: bundled the {args.variant} ONNX export and five selected reference "
        "voice prompts for sherpa-onnx inference. See `model_manifest.json` for the "
        "resolved source revision and SHA-256 digests.\n",
        encoding="utf-8",
    )
    shutil.rmtree(args.output / ".cache", ignore_errors=True)
    print(f"Embedded {REPO_ID}@{revision} ({args.variant}, {len(records)} verified files)")


if __name__ == "__main__":
    main()
