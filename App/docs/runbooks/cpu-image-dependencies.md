# Runbook: CPU Docker image dependencies

The CPU deployment profiles select CPU inference artifacts and keep compilers
out of the final runtime image. The GPU stack has its own
`App/Dockerfile.gpu` and GPU Compose overlays.

## Image profiles

| Image | Inference dependencies | CUDA policy |
|---|---|---|
| `App/Dockerfile` API | Hash-locked `torch==2.14.1+cpu`; CPU speech and ONNX runtimes | No CUDA or NVIDIA packages in the lock |
| `App/Dockerfile.cranecloud` and HF base | No Torch/Transformers stack; CPU CTranslate2 and ONNX speech libraries | No CUDA or NVIDIA packages in the lock |
| `App/backend/Dockerfile.ocr` | EasyOCR with Torch 2.14.1 and TorchVision 0.29.1 from PyTorch's CPU index; `OCR_GPU=false` | Build fails if `torch.version.cuda` is set or either CPU wheel version differs |
| `App/deploy/hf-space/Dockerfile` overlay | llama.cpp `b13263`, built with the CPU backend; `libgomp1` in runtime | No CUDA backend; compiler/toolchain stays in the builder stage |
| `App/Dockerfile.gpu` | CUDA-matched Torch/TorchAudio and GPU speech stack | GPU-only profile |

Keep `libgomp1` where CPU inference libraries use GNU OpenMP. It is a CPU
runtime library, not a CUDA dependency. Do not remove native shared libraries
by filename from a CUDA wheel; select the CPU wheel at install time instead.

The HF Space overlay targets a shared base that removes pip from its runtime
virtual environment. It mounts the repository-pinned `uv` binary only during
the overlay's dependency-install steps, then leaves no installer in the final
image. Keep those installs pointed at `/opt/venv/bin/python` so the packages
land in the application's runtime environment.

## OCR image build check

Build the OCR sidecar from the `App` directory:

```bash
docker build -f backend/Dockerfile.ocr -t ura-ocr:cpu .
```

The Dockerfile installs the CPU Torch/TorchVision pair before
`requirements-ocr.txt`, then checks that CUDA is absent and package dependencies
are consistent. Inspect the built image with:

```bash
docker run --rm ura-ocr:cpu python -c 'import torch, torchvision; print(torch.__version__, torchvision.__version__, torch.version.cuda); assert torch.version.cuda is None'
```

Expected versions begin with `2.14.1+cpu` and `0.29.1+cpu`; the CUDA field is
`None`.

## CPU lock audit

From the repository root, inspect the locked CPU profiles for NVIDIA package
names and review the GPU profile separately:

```bash
rg -n -i 'nvidia-|cuda|cudnn|cublas|nvrtc' \
  App/backend/requirements.lock.txt \
  App/backend/requirements-cranecloud.lock.txt
```

The CPU lock uses `torch==2.14.1+cpu`; the Crane Cloud lock omits Torch. A
matching search in `App/backend/requirements.txt` is not an image audit because
the GPU-specific profile is defined separately in `App/Dockerfile.gpu`.

## Updating package versions

When changing Torch in the OCR image, update the Torch/TorchVision pair from
PyTorch's CPU installation instructions, update the build assertion, then
rebuild the image. Keep the generic API lock, Crane Cloud lock, and GPU image
on their own reviewed dependency paths. See [ADR-0075](../adr/0075-cpu-images-exclude-cuda-runtime-dependencies.md).
