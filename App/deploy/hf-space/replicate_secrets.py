#!/usr/bin/env python3
"""Replicate Crane Cloud runtime settings into the HF Space, then select its
embedded local Sunflower GGUF TTT model, Pocket TTS and Sunbird CPU ASR.

Run it YOURSELF (it moves your own secrets to your own Space):

    ! python3 App/deploy/hf-space/replicate_secrets.py

Pure standard library — no huggingface_hub needed. Reads the HF write token from
.env (HF_TOKEN) and the Crane Cloud operator credentials from
~/.cranecloud/credentials. Prints only env-var NAMES and the Space build stage —
never any secret value.
"""
import json, os, ssl, urllib.request, urllib.error

REPO = "landwind22/ura-chatbot"
SPACE_URL = "https://landwind22-ura-chatbot.hf.space"
ENV = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".env"))  # App/.env
CC_APP = "b01219c6-9555-41e2-84c3-f15d764fb938"
APPHOST = "ura-chatbot-6318a1b5.renu-01.cranecloud.io"   # valid-cert host (fallback routing)


def env_val(key):
    for line in open(ENV):
        s = line.strip()
        if s.startswith(key + "="):
            return s.split("=", 1)[1].strip().strip('"').strip("'")
    return None


def _req(url, *, headers, data=None, method="GET", timeout=60):
    if not str(url).startswith("https://"):
        raise ValueError("Only https URLs allowed")
    r = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(r, timeout=timeout) as resp:  # nosec B310 # noqa: S310 # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
        return resp.status, resp.read()


def cc(method, path, token=None, body=None):
    """Crane Cloud API. Try api.cranecloud.io directly; if its cert fails to
    verify (some networks route it to the RENU edge), fall back to the valid-cert
    app host and route via the Host header."""
    data = json.dumps(body).encode() if body is not None else None
    h = {}
    if token: h["Authorization"] = f"Bearer {token}"
    if body is not None: h["Content-Type"] = "application/json"
    try:
        s, b = _req(f"https://api.cranecloud.io{path}", headers=h, data=data, method=method)
        return s, json.loads(b)
    except (ssl.SSLError, urllib.error.URLError) as e:
        reason = getattr(e, "reason", None)
        if not isinstance(e, ssl.SSLError) and not isinstance(reason, ssl.SSLError):
            raise
    s, b = _req(f"https://{APPHOST}{path}", headers={**h, "Host": "api.cranecloud.io"},
                data=data, method=method)
    return s, json.loads(b)


def hf_add_secret(repo, token, key, value):
    data = json.dumps({"key": key, "value": value}).encode()
    h = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    try:
        s, _ = _req(f"https://huggingface.co/api/spaces/{repo}/secrets", headers=h, data=data, method="POST")
        return s
    except urllib.error.HTTPError as e:
        return e.code


def main():
    hf_token = env_val("HF_TOKEN")
    if not hf_token:
        raise SystemExit("HF_TOKEN not found in .env")

    cred = json.load(open(os.path.expanduser("~/.cranecloud/credentials")))
    _, d = cc("POST", "/users/login", body=cred)
    tok = (d.get("data") or {}).get("access_token") or d.get("access_token")
    _, d = cc("GET", f"/apps/{CC_APP}", token=tok)
    cc_env = dict(((d.get("data") or {}).get("apps") or {}).get("env_vars") or {})

    merged = dict(cc_env)
    merged["CORS_ORIGINS"] = SPACE_URL    # Space origin for the browser UI
    merged["USE_DOH"] = "false"           # HF has native DNS; skip the DoH shim
    merged["SPEECH_ENABLED"] = "true"     # the Space ships local ASR and TTS bundles
    # TTS weights and voice prompts are baked into the image. Do not inherit a
    # Crane Cloud toggle that could leave this Space on the hosted TTS route.
    merged["POCKET_TTS_ENABLED"] = "true"
    merged["POCKET_TTS_MODEL_DIR"] = "/app/models/sunflower-pocket-tts-multilingual-onnx"
    merged["POCKET_TTS_VARIANT"] = "int8"
    merged["POCKET_TTS_NUM_THREADS"] = "2"
    merged["FLAG_SUNBIRD_FASTER_WHISPER"] = "true"
    merged["SUNBIRD_FASTER_WHISPER_MODEL_DIR"] = "/app/models/faster-whisper-51-african-languages"
    merged["SUNBIRD_FASTER_WHISPER_CPU_THREADS"] = "4"
    # Crane Cloud's remote vLLM/model-tier settings would otherwise override the
    # HF Dockerfile defaults and keep this Space on a hosted TTT model.
    # The local loopback llama-server has no auth; never copy a hosted-provider
    # key from Crane Cloud into this Space.
    merged.pop("VLLM_API_KEY", None)
    merged["LLM_BACKEND"] = "vllm"
    merged["LLM_PRIMARY_BACKEND"] = "local"
    merged["LLM_MODEL"] = "Sunbird/Sunflower-Qwen3.5-9B"
    merged["LLM_MODEL_REVISION"] = (
        "sha256:ab91ba1bdc43f24c768b1269ee48a2ca8e5942e328a7826534a0deae456143fc"
    )
    merged["MODEL_T1"] = "Sunbird/Sunflower-Qwen3.5-9B"
    merged["VLLM_BASE_URL"] = "http://127.0.0.1:18011/v1"
    merged["LLM_CONTEXT_WINDOW"] = "8192"
    merged["LLM_MAX_TOKENS"] = "512"
    merged["LLM_MAX_CONCURRENCY"] = "1"
    merged["VLLM_HTTP_TIMEOUT"] = "120"
    merged["LLM_DEADLINE_SECONDS"] = "120"
    merged["LLM_TOTAL_BUDGET_SECONDS"] = "150"
    merged["REASONER_BASE_URL"] = ""

    ok, fail = [], []
    for k, v in merged.items():
        if v is None:
            continue
        code = hf_add_secret(REPO, hf_token, k, str(v))
        (ok if code in (200, 201, 204) else fail).append(f"{k}({code})" if code not in (200, 201, 204) else k)
    print(f"secrets set OK ({len(ok)}): {sorted(ok)}")
    if fail:
        print(f"FAILED ({len(fail)}): {sorted(fail)}")

    # best-effort runtime stage
    try:
        s, b = _req(f"https://huggingface.co/api/spaces/{REPO}/runtime",
                    headers={"Authorization": f"Bearer {hf_token}"})
        print("space stage:", json.loads(b).get("stage"))
    except Exception:
        pass
    print("Space will rebuild/restart with the new secrets:", SPACE_URL)


if __name__ == "__main__":
    main()
