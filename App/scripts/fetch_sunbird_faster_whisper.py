#!/usr/bin/env python3
"""Download Sunbird's CTranslate2 ASR bundle for a Docker image build.

The Hub repo is gated. The build passes HF_TOKEN as a BuildKit secret; only
the model files, their digest manifest, and attribution are copied to the image.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
from pathlib import Path

from huggingface_hub import HfApi, snapshot_download

REPO_ID = "Sunbird/faster-whisper-51-african-languages"
MODEL_FILES = (
    "config.json",
    "generation_config.json",
    "language_map.json",
    "merges.txt",
    "model.bin",
    "preprocessor_config.json",
    "processor_config.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "vocab.json",
    "vocabulary.json",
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
    parser.add_argument("--revision", default=os.getenv("SUNBIRD_ASR_REVISION", "main"))
    args = parser.parse_args()

    token = os.getenv("HF_TOKEN", "").strip()
    if not token:
        raise SystemExit("HF_TOKEN build secret is required to download the gated ASR model")

    info = HfApi(token=token).model_info(REPO_ID, revision=args.revision)
    revision = info.sha
    if not revision:
        raise SystemExit(f"Hugging Face returned no commit id for {REPO_ID}@{args.revision}")

    args.output.mkdir(parents=True, exist_ok=True)
    snapshot_download(
        repo_id=REPO_ID,
        revision=revision,
        local_dir=args.output,
        allow_patterns=list(MODEL_FILES),
        token=token,
    )

    missing = [name for name in MODEL_FILES if not (args.output / name).is_file()]
    if missing:
        raise SystemExit(f"ASR snapshot is incomplete; missing: {', '.join(missing)}")

    records = []
    for name in MODEL_FILES:
        path = args.output / name
        records.append({"path": name, "size_bytes": path.stat().st_size, "sha256": sha256(path)})
    manifest = {
        "repo_id": REPO_ID,
        "revision": revision,
        "license": "apache-2.0",
        "format": "CTranslate2 Whisper large-v3, downloaded as fp16 and loaded as int8 on CPU",
        "attribution": {
            "creator": "Sunbird AI",
            "source": f"https://huggingface.co/{REPO_ID}",
            "license_name": "Apache License 2.0",
            "license_url": "https://www.apache.org/licenses/LICENSE-2.0",
            "changes": "Bundled the fp16 CTranslate2 export; faster-whisper quantizes it to int8 at load time for CPU inference.",
        },
        "files": records,
    }
    (args.output / "model_manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    (args.output / "NOTICE.md").write_text(
        "# Model attribution\n\n"
        "Sunbird faster-whisper-51-african-languages, a CTranslate2 conversion of "
        "Sunbird/SunflowerASR-51-african-languages.\n\n"
        f"Source: https://huggingface.co/{REPO_ID}\n\n"
        "License: [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0).\n\n"
        "Changes: the fp16 CTranslate2 export is bundled in this image and faster-whisper "
        "loads it as int8 for CPU inference. See `model_manifest.json` for the resolved "
        "source revision and SHA-256 digests.\n",
        encoding="utf-8",
    )
    shutil.rmtree(args.output / ".cache", ignore_errors=True)
    print(f"Embedded {REPO_ID}@{revision} ({len(records)} verified files)")


if __name__ == "__main__":
    main()
