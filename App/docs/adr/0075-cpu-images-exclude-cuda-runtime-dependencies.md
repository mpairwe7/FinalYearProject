# ADR-0075: CPU images exclude CUDA runtime dependencies

## Status

Accepted — 2026-12-15

## Context and Problem Statement

The main API image already uses a hashed lock with `torch==2.14.1+cpu`, and the
Crane Cloud/HF base profile excludes Torch, Transformers, sentence-transformers,
and bitsandbytes. The optional EasyOCR sidecar was different: `easyocr` declares
Torch and TorchVision without a CPU build constraint, so a plain `pip install`
could add CUDA runtime wheels to an image that always runs OCR with `gpu=False`.
The Crane Cloud builder also installed `gcc` alongside `build-essential`, which
already provides the compiler.

Docker's current build guidance recommends using separate build stages and
copying only runtime outputs into the shipped image. The Dockerfiles already
follow that pattern for the API and Crane Cloud images; the Space's llama.cpp
compiler and development libraries are also isolated in a builder stage.

## Decision Drivers

- Keep all images designated CPU-only free of CUDA/NVIDIA runtime dependencies.
- Select CPU inference wheels from the official PyTorch CPU index.
- Make a CUDA wheel selection fail during image build instead of silently
  carrying GPU libraries.
- Keep the dedicated GPU deployment's CUDA stack separate.
- Avoid removing CPU native runtime libraries that are required by ONNX,
  CTranslate2, or llama.cpp.

## Considered Options

1. Leave EasyOCR's Torch resolution to PyPI. Rejected: its dependency metadata
   does not constrain CPU versus CUDA builds.
2. Install the matched Torch/TorchVision pair from the official CPU wheel index,
   then install the remaining OCR requirements from PyPI. Selected: this makes
   the compute target explicit while retaining the normal Python index for the
   other packages.
3. Strip CUDA-named files from a CUDA Torch wheel after installation. Rejected:
   deleting libraries from a wheel can leave broken packages and does not
   replace selecting the correct CPU artifact.

## Decision Outcome

`App/backend/Dockerfile.ocr` installs Torch 2.14.1 and TorchVision 0.29.1 from
`https://download.pytorch.org/whl/cpu` before installing the OCR requirements
from PyPI. The build asserts both installed versions are CPU variants and
`torch.version.cuda` is `None`, then runs `pip check`. The OCR service and CPU
API Dockerfiles default `OCR_GPU=false`; operators can still override runtime
configuration explicitly. The requirement file documents that Torch packages
are supplied by the Dockerfile install step.

`App/Dockerfile` continues to use its hash-locked CPU Torch wheel. The Crane
Cloud profile remains Torch-free, while its `libgomp1` package is retained for
native CPU speech/inference libraries. Its redundant explicit `gcc` build
dependency is removed. The HF Space compiles llama.cpp as CPU-only in its
builder stage and copies only the server and shared libraries into the final
image. `App/Dockerfile.gpu` remains the dedicated CUDA image.

## Consequences

- CPU OCR no longer downloads the CUDA-enabled Torch/TorchVision artifacts.
- Torch/TorchVision upgrades must keep the matched version pair and CPU
  assertion in sync with the official PyTorch release instructions.
- CPU native runtimes still need OpenMP support; `libgomp1` is not CUDA and is
  intentionally retained.
- The Python OCR dependency ranges outside Torch/TorchVision remain as declared
  in `requirements-ocr.txt`; this decision does not claim a fully hash-locked
  OCR environment.
- The HF Space image includes the 5.68 GB GGUF and builds llama.cpp; this is a
  CPU image-size/build-time cost, not a CUDA payload.

## Confirmation

- The OCR image build checks `torch.version.cuda is None` and exact CPU wheel
  version prefixes for Torch and TorchVision.
- The CPU API and Crane Cloud dependency locks contain no `nvidia-*` or CUDA
  runtime packages; GPU dependencies remain in `App/Dockerfile.gpu` and GPU
  service overlays.
- The CPU image dependency audit and inspection commands are in
  `App/docs/runbooks/cpu-image-dependencies.md`.
