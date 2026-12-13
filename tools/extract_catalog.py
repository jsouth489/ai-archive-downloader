"""Build data/catalog.json from the verified archive source.

The source is the live-verified master list (Hugging Face repo ids, GitHub
repos, release asset URLs, and Kiwix ZIM URLs). This script copies those
values. It does not invent or rename slugs.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


# Packs are bite-sized groups. Frontier weights each get their own pack.
# Names must match the source item names exactly.
PACKS: list[dict] = [
    {"title": "Qwen4-35B-A3B full weights", "suite": 1, "giant": True, "names": ["Qwen4-35B-A3B (BF16 safetensors)"]},
    {"title": "Qwen4-35B-A3B FP8, GGUF and abliterated", "suite": 1, "giant": False, "names": ["Qwen4-35B-A3B FP8", "Qwen4-35B-A3B Q4_K_M GGUF + vision projector", "Qwen4-35B-A3B abliterated Q4_K_M (community)"]},
    {"title": "Qwen3.8-27B dense fallback", "suite": 1, "giant": False, "names": ["Qwen3.8-27B"]},
    {"title": "Gemma 4 31B weights and GGUF", "suite": 1, "giant": False, "names": ["Gemma 4 31B instruct", "Gemma 4 31B Q4_K_M GGUF"]},
    {"title": "Gemma 4 smaller and MoE", "suite": 1, "giant": False, "names": ["Gemma 4 26B-A4B MoE", "Gemma 4 12B (mid tier)", "Gemma 4 E4B (laptop tier)", "Gemma 4 E2B (tiny tier)"]},
    {"title": "gpt-oss-120b weights and GGUF", "suite": 1, "giant": False, "names": ["gpt-oss-120b", "gpt-oss-120b GGUF"]},
    {"title": "gpt-oss-20b weights and GGUF", "suite": 1, "giant": False, "names": ["gpt-oss-20b", "gpt-oss-20b GGUF"]},
    {"title": "DeepSeek V4.1 Flash (1017 build)", "suite": 1, "giant": True, "names": ["DeepSeek V4.1 Flash (1017 build)"]},
    {"title": "DeepSeek V4 Flash (0731)", "suite": 1, "giant": True, "names": ["DeepSeek V4 Flash (0731)"]},
    {"title": "DeepSeek V4 Pro (0813)", "suite": 1, "giant": True, "names": ["DeepSeek V4 Pro (0813)"]},
    {"title": "DeepSeek V4 Pro (June original)", "suite": 1, "giant": True, "names": ["DeepSeek V4 Pro (June original)"]},
    {"title": "Kimi K3.1 Pro", "suite": 1, "giant": True, "names": ["Kimi K3.1 Pro"]},
    {"title": "GLM-5.3", "suite": 1, "giant": True, "names": ["GLM-5.3"]},
    {"title": "GLM-5.3-Flash", "suite": 1, "giant": True, "names": ["GLM-5.3-Flash"]},
    {"title": "GLM-5.3-Flash GGUF", "suite": 1, "giant": False, "names": ["GLM-5.3-Flash UD-Q2_K_XL GGUF"]},
    {"title": "Qwen3-Coder-Next weights", "suite": 2, "giant": True, "names": ["Qwen3-Coder-Next"]},
    {"title": "Qwen3-Coder-Next GGUF", "suite": 2, "giant": False, "names": ["Qwen3-Coder-Next Q4_K_M GGUF"]},
    {"title": "Devstral Small 2 and Foundation-Sec", "suite": 2, "giant": False, "names": ["Devstral Small 2 (24B)", "Foundation-Sec-8B-Reasoning", "Foundation-Sec-8B-Instruct"]},
    {"title": "Devstral 2 (123B)", "suite": 2, "giant": True, "names": ["Devstral 2 (123B)"]},
    {"title": "Nanbeige4.3-33B weights and GGUF", "suite": 2, "giant": False, "names": ["Nanbeige4.3-33B", "Nanbeige4.3-33B Q4_K_M GGUF"]},
    {"title": "MiMo-V2.6-Flash-RL", "suite": 2, "giant": True, "names": ["MiMo-V2.6-Flash-RL"]},
    {"title": "MiMo-V2.6-Pro-RL", "suite": 2, "giant": True, "names": ["MiMo-V2.6-Pro-RL"]},
    {"title": "Coding harnesses, source and Windows binaries", "suite": 2, "giant": False, "names": ["OpenCode source", "OpenCode v2.5.1 Windows x64", "OpenCode v2.5.1 Linux x64", "Aider source", "Cline source", "Cline v4.1.28 .vsix", "Roo Code source (archived)", "Roo Code v3.54.0 .vsix", "Continue source", "Continue v1.3.40 Windows x64 .vsix", "Kilo Code source", "OpenHands source", "goose source", "Qwen Code source"]},
    {"title": "Perplexity decider v1.3 and v1.1", "suite": 3, "giant": False, "names": ["pplx-decider v1.3 (27B)", "pplx-decider v1.1 (27B)"]},
    {"title": "Perplexity decider v1.2, flash and Mini 9B", "suite": 3, "giant": False, "names": ["pplx-decider v1.2 (27B)", "pplx-decider-flash v1.3 (4.5B)", "AutoTrust Decider Mini 9B"]},
    {"title": "AutoTrust Vision 27B and GEV-26B", "suite": 3, "giant": False, "names": ["AutoTrust Decider Pro Vision 27B v1.1", "GEV-26B-Decide"]},
    {"title": "GEV-26B NVFP4 and Decider Pro 35B", "suite": 3, "giant": False, "names": ["GEV-26B-Decide NVFP4", "AutoTrust Decider Pro 35B"]},
    {"title": "Jev serving code (AnyJev, CLM, jevos, decision head)", "suite": 3, "giant": False, "names": ["AnyJev (serving code)", "CLM (serving code)", "jevos (CPU decider)", "jevos v5 Q4_K_M weights", "jev-decision-head (head weights and patches)"]},
    {"title": "OCR and document parsers", "suite": 4, "giant": False, "names": ["PaddleOCR-VL-1.8", "PaddleOCR-VL-1.8 GGUF", "PaddleOCR toolkit source", "OCRia-nano", "DeepSeek-OCR-2", "GLM-OCR", "olmOCR-2-7B-1025", "olmOCR-2-7B-1025 FP8", "olmocr toolkit source"]},
    {"title": "Embeddings and rerankers", "suite": 5, "giant": False, "names": ["bge-m3", "bge-reranker-v2-m3", "Qwen3-Embedding-8B", "Qwen3-Embedding-4B", "Qwen3-Embedding-0.6B", "Qwen3-Reranker-8B", "Qwen3-Reranker-4B", "Qwen3-Reranker-0.6B", "Qwen3-VL-Embedding-8B", "nomic-embed-text-v1.5", "nomic-embed-text-v2-moe", "EmbeddingGemma 2"]},
    {"title": "Speech and music core", "suite": 6, "giant": False, "names": ["Whisper large-v3-turbo", "Qwen3-ASR-1.7B", "Parakeet TDT 0.6B v3", "Kokoro-82M", "Qwen3-TTS 1.7B Base", "VoxCPM2", "ACE-Step 1.5 (music)"]},
    {"title": "Speech optional models", "suite": 6, "giant": False, "names": ["Whisper large-v3", "whisper.cpp ggml models", "Qwen3-TTS 1.7B CustomVoice", "Qwen3-TTS 1.7B VoiceDesign", "ACE Music V1 Flash"]},
    {"title": "ACE-Step 1.5 ComfyUI bundle", "suite": 6, "giant": False, "names": ["ACE-Step 1.5 ComfyUI bundle"]},
    {"title": "ComfyUI app and custom nodes", "suite": 7, "giant": False, "names": ["ComfyUI source", "ComfyUI v0.48.0 portable (NVIDIA)", "ComfyUI v0.48.0 portable (NVIDIA cu126)", "ComfyUI-Manager", "ComfyUI-GGUF", "ComfyUI-KJNodes"]},
    {"title": "FLUX.2 klein 4B checkpoint, text encoder and VAE", "suite": 7, "giant": False, "names": ["FLUX.2 klein 4B diffusion model", "FLUX.2 klein 4B text encoder (qwen_3_4b)", "FLUX.2 klein 4B VAE"]},
    {"title": "FLUX.2 klein 4B canonical repo", "suite": 7, "giant": False, "names": ["FLUX.2 klein 4B canonical repo"]},
    {"title": "Z-Image-Turbo checkpoint, text encoder and VAE", "suite": 7, "giant": False, "names": ["Z-Image-Turbo diffusion model", "Z-Image-Turbo text encoder (qwen_3_4b)", "Z-Image-Turbo VAE (ae)"]},
    {"title": "Z-Image-Turbo canonical repo", "suite": 7, "giant": False, "names": ["Z-Image-Turbo canonical repo"]},
    {"title": "Qwen-Image-Edit-2511 checkpoint, text encoder and VAE", "suite": 7, "giant": False, "names": ["Qwen-Image-Edit-2511 diffusion model (bf16)", "Qwen-Image-Edit-2511 text encoder (qwen_2.5_vl_7b)", "Qwen-Image-Edit-2511 VAE (qwen_image_vae)"]},
    {"title": "Qwen-Image-Edit-2511 canonical repo", "suite": 7, "giant": False, "names": ["Qwen-Image-Edit-2511 canonical repo"]},
    {"title": "MOSS-Image ComfyUI bundle", "suite": 7, "giant": False, "names": ["MOSS-Image ComfyUI bundle"]},
    {"title": "MOSS-Image-SFT canonical repo", "suite": 7, "giant": False, "names": ["MOSS-Image-SFT canonical repo"]},
    {"title": "Wan 2.2 T2V A14B", "suite": 8, "giant": True, "names": ["Wan 2.2 T2V A14B"]},
    {"title": "Wan 2.2 I2V A14B", "suite": 8, "giant": True, "names": ["Wan 2.2 I2V A14B"]},
    {"title": "Wan 2.2 TI2V 5B", "suite": 8, "giant": False, "names": ["Wan 2.2 TI2V 5B (low VRAM)"]},
    {"title": "Wan 2.2 14B ComfyUI bundle and speed LoRAs", "suite": 8, "giant": False, "names": ["Wan 2.2 ComfyUI bundle (14B fp8, encoder, VAE)", "Wan 2.2 lightx2v 4-step LoRAs"]},
    {"title": "Wan 2.2 5B ComfyUI bundle", "suite": 8, "giant": False, "names": ["Wan 2.2 5B ComfyUI bundle (model, encoder, VAE)"]},
    {"title": "LTX-2.5 (gated, includes encoders and VAEs)", "suite": 8, "giant": True, "names": ["LTX-2.5 (video with synced audio)"]},
    {"title": "MiniMax H3", "suite": 8, "giant": True, "names": ["MiniMax H3"]},
    {"title": "MiniMax H3 ComfyUI pruned fp8 bundle", "suite": 8, "giant": False, "names": ["MiniMax H3 ComfyUI pruned fp8 bundle"]},
    {"title": "HunyuanVideo 1.5", "suite": 8, "giant": True, "names": ["HunyuanVideo 1.5"]},
    {"title": "HunyuanVideo 1.5 ComfyUI fp16 bundle", "suite": 8, "giant": False, "names": ["HunyuanVideo 1.5 ComfyUI fp16 bundle"]},
    {"title": "Video custom nodes", "suite": 8, "giant": False, "names": ["ComfyUI-WanVideoWrapper", "ComfyUI-VideoHelperSuite", "ComfyUI-LTXVideo"]},
    {"title": "llama.cpp source and prebuilt binaries", "suite": 9, "giant": False, "names": ["llama.cpp source", "llama.cpp b13171 Windows CUDA 13.5 x64", "llama.cpp CUDA 13.5 runtime DLLs", "llama.cpp b13171 Windows CUDA 12.4 x64", "llama.cpp CUDA 12.4 runtime DLLs", "llama.cpp b13171 Windows Vulkan x64", "llama.cpp b13171 Windows CPU x64", "llama.cpp b13171 Ubuntu x64", "llama.cpp b13171 Ubuntu Vulkan x64", "llama.cpp b13171 macOS arm64"]},
    {"title": "Ollama source and installers", "suite": 9, "giant": False, "names": ["Ollama source", "Ollama v0.40.22 Windows installer", "Ollama v0.40.22 Linux amd64"]},
    {"title": "vLLM source and Docker image", "suite": 9, "giant": False, "names": ["vLLM source", "vLLM Docker image (vllm/vllm-openai)"]},
    {"title": "SGLang source and Docker image", "suite": 9, "giant": False, "names": ["SGLang source", "SGLang Docker image (lmsysorg/sglang)"]},
    {"title": "whisper.cpp source and Windows binary", "suite": 9, "giant": False, "names": ["whisper.cpp source", "whisper.cpp Windows CUDA 12.4 x64"]},
    {"title": "Open WebUI source and Docker image", "suite": 9, "giant": False, "names": ["Open WebUI source", "Open WebUI Docker image"]},
    {"title": "Fine-tuning toolkits", "suite": 9, "giant": False, "names": ["Unsloth source", "LLaMA-Factory source"]},
    {"title": "Wikipedia English with pictures", "suite": 10, "giant": True, "names": ["Wikipedia English, all, with pictures (2026-08)"]},
    {"title": "Wikipedia English text only", "suite": 10, "giant": False, "names": ["Wikipedia English, all, no pictures (2026-06)"]},
    {"title": "Stack Overflow ZIM", "suite": 10, "giant": False, "names": ["Stack Overflow (2026-07)"]},
    {"title": "Smaller Kiwix references and Kiwix source", "suite": 10, "giant": False, "names": ["Information Security Stack Exchange (2026-10)", "MDN Web Docs (2026-11)", "DevDocs Python (2026-10)", "DevDocs JavaScript (2026-10)", "DevDocs HTML (2026-10)", "Kiwix Desktop source", "kiwix-tools source (kiwix-serve)"]},
    {"title": "Python wheel cache, core stack", "suite": 10, "giant": False, "names": ["Python wheel cache, core stack"]},
    {"title": "Python wheel cache, apps", "suite": 10, "giant": False, "names": ["Python wheel cache, apps"]},
    {"title": "Verified Windows installers", "suite": 10, "giant": False, "names": ["Git for Windows 2.56.1.windows.2", "CMake v4.5.1", "7-Zip installer"]},
]

COMPANION_GROUPS = {
    "flux2-klein-4b": [
        "FLUX.2 klein 4B diffusion model",
        "FLUX.2 klein 4B text encoder (qwen_3_4b)",
        "FLUX.2 klein 4B VAE",
    ],
    "z-image-turbo": [
        "Z-Image-Turbo diffusion model",
        "Z-Image-Turbo text encoder (qwen_3_4b)",
        "Z-Image-Turbo VAE (ae)",
    ],
    "qwen-image-edit-2511": [
        "Qwen-Image-Edit-2511 diffusion model (bf16)",
        "Qwen-Image-Edit-2511 text encoder (qwen_2.5_vl_7b)",
        "Qwen-Image-Edit-2511 VAE (qwen_image_vae)",
    ],
}

BUNDLES_COMPANIONS = {
    "MOSS-Image ComfyUI bundle",
    "Wan 2.2 ComfyUI bundle (14B fp8, encoder, VAE)",
    "Wan 2.2 5B ComfyUI bundle (model, encoder, VAE)",
    "LTX-2.5 (video with synced audio)",
    "MiniMax H3 ComfyUI pruned fp8 bundle",
    "HunyuanVideo 1.5 ComfyUI fp16 bundle",
}

SUITE_WARNINGS = {
    "3": (
        "Most community GGUF files of Jev-class models drop the custom decision head, "
        "so they chat like the plain base model instead of returning calibrated decisions. "
        "Archive the original safetensors plus their serving code (AnyJev, CLM, jevos). "
        "Treat any GGUF as a convenience copy only, and test it against the original on a few yes/no questions before relying on it."
    ),
    "7": (
        "A diffusion checkpoint alone will not load. Each model below has separate rows for its text encoder and VAE "
        "(CLIP, T5, Qwen or Gemma encoders depending on the model). Check all three before you call a model archived."
    ),
}

UNVERIFIED = [
    ["JEV-27B-VL", "No such slug under autotrust. The model card titled AutoTrust-JEV-27B v1.1 lives at autotrust/AutoTrust-Decider-Pro-Vision-27B-v1.1."],
    ["JEV-9B", "No exact slug found. autotrust/AutoTrust-Decider-Mini-9B is the 9B tier but the mapping is inferred."],
    ["OCRia-nano-1.5", "Only llamaindex/OCRia-nano exists; the 1.5 version tag and the 55 MB figure are not shown on the repo."],
    ["jevos weights", "No Hugging Face slug found. Source is feder-cr/jev on GitHub and the 619 MB size comes from its wiki."],
    ["CLM weights", "Only the GitHub repo Contrastive-LM/CLM was verified. No Hugging Face weights slug."],
    ["Kimi K3.1 Pro GGUF", "No home-sized GGUF was verified; unsloth/Kimi-K3.1-Pro-GGUF returned an access error."],
    ["Roo Code", "Repo archived in May 2026. The vsix is the last release, so mirror it."],
    ["Estimated sizes", "LM Studio, CUDA, GPU driver, Python, Git, CMake, 7-Zip, Visual Studio layout, Docker image tars, pip wheel caches and jevos are estimates."],
    ["LM Studio, CUDA, drivers", "No machine-readable listing was checked; confirm current versions on the vendor pages."],
]


class ParseError(ValueError):
    pass


class Parser:
    def __init__(self, text: str):
        self.text = text
        self.n = len(text)
        self.i = 0

    def peek(self) -> str:
        return self.text[self.i] if self.i < self.n else ""

    def skip_ws(self) -> None:
        while self.peek() in " \t\r\n":
            self.i += 1

    def parse_value(self):
        self.skip_ws()
        c = self.peek()
        if c == '"':
            return self.parse_string('"')
        if c == "'":
            return self.parse_string("'")
        if c == "`":
            return self.parse_string("`")
        if c == "[":
            return self.parse_array()
        if c == "{":
            return self.parse_object()
        if c in "-0123456789":
            return self.parse_number()
        if self.text.startswith("true", self.i):
            self.i += 4
            return True
        if self.text.startswith("false", self.i):
            self.i += 5
            return False
        if self.text.startswith("null", self.i):
            self.i += 4
            return None
        ident = self.parse_ident()
        if ident:
            self.skip_ws()
            if self.peek() == "(":
                args = self.parse_args()
                return self.eval_call(ident, args)
            raise ParseError(f"bare identifier {ident} at {self.i}")
        raise ParseError(f"unexpected {c!r} at {self.i}")

    def parse_ident(self) -> str:
        start = self.i
        if not (self.peek().isalpha() or self.peek() == "_"):
            return ""
        self.i += 1
        while self.peek().isalnum() or self.peek() == "_":
            self.i += 1
        return self.text[start:self.i]

    def parse_string(self, quote: str) -> str:
        self.i += 1
        out = []
        while self.i < self.n:
            c = self.text[self.i]
            if c == "\\":
                nxt = self.text[self.i + 1]
                mapping = {"n": "\n", "r": "\r", "t": "\t", "\\": "\\", "'": "'", '"': '"', "`": "`"}
                out.append(mapping.get(nxt, nxt))
                self.i += 2
                continue
            if c == quote:
                self.i += 1
                return "".join(out)
            out.append(c)
            self.i += 1
        raise ParseError("unterminated string")

    def parse_number(self):
        start = self.i
        if self.peek() == "-":
            self.i += 1
        while self.peek().isdigit():
            self.i += 1
        if self.peek() == ".":
            self.i += 1
            while self.peek().isdigit():
                self.i += 1
        token = self.text[start:self.i]
        return float(token) if "." in token else int(token)

    def parse_array(self) -> list:
        self.i += 1
        items = []
        while True:
            self.skip_ws()
            if self.peek() == "]":
                self.i += 1
                return items
            items.append(self.parse_value())
            self.skip_ws()
            if self.peek() == ",":
                self.i += 1

    def parse_object(self) -> dict:
        self.i += 1
        obj = {}
        while True:
            self.skip_ws()
            if self.peek() == "}":
                self.i += 1
                return obj
            if self.peek() in "\"'":
                key = self.parse_string(self.peek())
            else:
                key = self.parse_ident()
                if not key:
                    raise ParseError(f"expected key at {self.i}")
            self.skip_ws()
            if self.peek() != ":":
                raise ParseError(f"expected colon at {self.i}")
            self.i += 1
            obj[key] = self.parse_value()
            self.skip_ws()
            if self.peek() == ",":
                self.i += 1

    def parse_args(self) -> list:
        if self.peek() != "(":
            raise ParseError("expected (")
        self.i += 1
        args = []
        while True:
            self.skip_ws()
            if self.peek() == ")":
                self.i += 1
                return args
            args.append(self.parse_value())
            self.skip_ws()
            if self.peek() == ",":
                self.i += 1

    def eval_call(self, name: str, args: list):
        if name == "I":
            return {"__item__": args}
        if name == "R":
            slug, tag, asset, folder = args
            url = f"https://github.com/{slug}/releases/download/{tag}/{asset}"
            rel = str(folder).replace("\\", "/") + "/" + asset
            cmd = 'curl.exe -L --create-dirs -o "$AI\\' + str(folder) + "\\" + asset + '" ' + url
            return {"type": "curl", "url": url, "relpath": rel, "command": cmd, "slug": slug, "tag": tag, "asset": asset}
        if name == "KX":
            filename, path = args
            url = f"https://download.kiwix.org/zim/{path}/{filename}"
            rel = f"10-glue/kiwix/{filename}"
            cmd = f'curl.exe -L -C - --create-dirs -o "$AI\\10-glue\\kiwix\\{filename}" {url}'
            return {"type": "kiwix", "url": url, "relpath": rel, "command": cmd}
        raise ParseError(f"unknown call {name}")


def extract_array(text: str, marker: str) -> str:
    start = text.find(marker)
    if start < 0:
        raise ParseError(f"missing {marker}")
    equals = text.find("=", start)
    bracket = text.find("[", equals if equals >= 0 else start)
    depth = 0
    i = bracket
    in_str = None
    while i < len(text):
        c = text[i]
        if in_str:
            if c == "\\":
                i += 2
                continue
            if c == in_str:
                in_str = None
            i += 1
            continue
        if c in "\"'`":
            in_str = c
            i += 1
            continue
        if c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
            if depth == 0:
                return text[bracket : i + 1]
        i += 1
    raise ParseError(f"unclosed array for {marker}")


def parse_dirs(text: str) -> list[str]:
    m = re.search(r"const DIRS = (\[[\s\S]*?\]);", text)
    if not m:
        raise ParseError("DIRS missing")
    return Parser(m.group(1)).parse_value()


# The source page names one person's NAS. The catalog stores a placeholder, and the
# app fills in the folder the user chose when it serves the text.
ARCHIVE_PLACEHOLDER = "{archive}"
_SOURCE_ROOT = re.compile(r"\\\\[^\\\s\"]+\\[^\"\n]*?AI Models")


def _neutral_root(value: str) -> str:
    return _SOURCE_ROOT.sub(lambda _m: ARCHIVE_PLACEHOLDER, value)


def parse_setup(text: str) -> str:
    m = re.search(r"const SETUP = String\.raw`([\s\S]*?)`;", text)
    if not m:
        raise ParseError("SETUP missing")
    return _neutral_root(m.group(1))


def parse_tree(text: str) -> str:
    m = re.search(r"const TREE = String\.raw`([\s\S]*?)`;", text)
    if not m:
        raise ParseError("TREE missing")
    return _neutral_root(m.group(1))


def _bytes_est(gb: float) -> int:
    return int(round(float(gb) * 1_000_000_000))


def _parse_docker(cmd: str) -> dict:
    pull = re.search(r"docker pull\s+(\S+)", cmd)
    save = re.search(r'-o "\$AI\\([^"]+)"', cmd)
    if not pull or not save:
        raise ParseError(f"cannot parse docker command: {cmd}")
    rel = save.group(1).replace("\\", "/")
    return {"image": pull.group(1), "relpath": rel, "command": cmd}


def _parse_pip(cmd: str) -> dict:
    match = re.search(r"^pip download\s+(.+?)\s+-d\s+\"\$AI\\([^\"]+)\"", cmd.strip(), re.S)
    if not match:
        raise ParseError(f"cannot parse pip command: {cmd}")
    packages = match.group(1).split()
    rel = match.group(2).replace("\\", "/")
    return {"packages": packages, "relpath": rel, "command": cmd.strip()}


def classify(kind: str, extras: dict) -> str:
    cmd = extras.get("cmd")
    if isinstance(cmd, dict) and cmd.get("type") in {"curl", "kiwix"}:
        return "http"
    if isinstance(cmd, str):
        stripped = cmd.strip()
        if stripped.startswith("docker "):
            return "docker"
        if stripped.startswith("pip "):
            return "pip"
        if stripped.startswith("vs_BuildTools"):
            return "manual"
    if kind == "hf":
        return "hf_files" if extras.get("inc") else "hf_snapshot"
    if kind == "gh":
        return "git"
    return "manual"


def build_item(raw_args: list, dirs: list[str], index_in_suite: int) -> dict:
    suite, name, src, kind, lic, gb, tier, note = raw_args[:8]
    extras = raw_args[8] if len(raw_args) > 8 else {}
    if not isinstance(extras, dict):
        raise ParseError(f"extras not object for {name}")
    method = classify(kind, extras)
    include = list(extras.get("inc") or [])
    exclude = list(extras.get("exc") or [])
    leaf = extras.get("leaf")
    cmd = extras.get("cmd")
    download_url = None
    relpath = None
    source_command = None
    packages = []
    docker_image = None
    helper_command = None
    if isinstance(cmd, dict):
        download_url = cmd["url"]
        relpath = cmd["relpath"]
        source_command = cmd["command"]
    elif isinstance(cmd, str) and method == "docker":
        parsed = _parse_docker(cmd)
        docker_image = parsed["image"]
        relpath = parsed["relpath"]
        source_command = parsed["command"]
    elif isinstance(cmd, str) and method == "pip":
        parsed = _parse_pip(cmd)
        packages = parsed["packages"]
        relpath = parsed["relpath"]
        source_command = parsed["command"]
    elif isinstance(cmd, str) and method == "manual":
        helper_command = cmd.strip()
        save = re.search(r"\$AI\\([^\"]+)", cmd)
        if save:
            relpath = save.group(1).replace("\\", "/")
    if method in {"hf_snapshot", "hf_files", "git"} and relpath is None:
        if not leaf:
            leaf = str(src).rstrip("/").split("/")[-1]
        relpath = f"{dirs[int(suite)]}/{leaf}"
    companion_group = None
    for gid, names in COMPANION_GROUPS.items():
        if name in names:
            companion_group = gid
            break
    item_id = f"s{int(suite):02d}-{index_in_suite:03d}"
    return {
        "id": item_id,
        "catalog_key": f"{int(suite)}:{name}",
        "suite": int(suite),
        "name": name,
        "src": src,
        "kind": kind,
        "license": lic,
        "gb": gb,
        "size_bytes_est": _bytes_est(gb),
        "tier": tier,
        "note": note,
        "include": include,
        "exclude": exclude,
        "leaf": leaf,
        "relpath": relpath,
        "download_url": download_url,
        "method": method,
        "started": False,  # nothing ships as started; real progress lives in the archive state
        "estimated": bool(extras.get("est")),
        "gated": "gated" in note.lower(),
        "companion_group": companion_group,
        "bundles_companions": name in BUNDLES_COMPANIONS,
        "packages": packages,
        "docker_image": docker_image,
        "helper_command": helper_command,
        "source_command": source_command,
        "custom": False,
    }


def _set_bytes(item: dict, nbytes: int, estimated: bool = False) -> None:
    item["size_bytes_est"] = int(nbytes)
    item["gb"] = round(nbytes / 1_000_000_000, 4)
    item["estimated"] = estimated


def _http_item(item: dict, url: str, relpath: str, nbytes: int, latest_repo: str, latest_asset: str, note: str) -> None:
    asset = url.rstrip("/").split("/")[-1]
    folder = relpath.rsplit("/", 1)[0].replace("/", "\\")
    _set_bytes(item, nbytes, False)
    item["method"] = "http"
    item["kind"] = "web"
    item["download_url"] = url
    item["relpath"] = relpath
    item["source_command"] = f'curl.exe -L -C - --create-dirs -o "$AI\\{folder}\\{asset}" {url}'
    item["latest_repo"] = latest_repo
    item["latest_asset"] = latest_asset
    item["note"] = note


def apply_verified_resolutions(items: list[dict]) -> list[dict]:
    """Apply sizes and URLs checked against Hugging Face and GitHub on 12 Dec 2026.

    The source list stays the starting point. These overrides only fill gaps the
    source marked unverified, using values read from the public APIs.
    """
    by_name = {item["name"]: item for item in items}
    vision = by_name["AutoTrust Decider Pro Vision 27B v1.1"]
    _set_bytes(vision, 54727025450)
    vision["note"] = (
        "Verified slug for the model card titled AutoTrust-JEV-27B v1.1. "
        "There is no autotrust repo named JEV-27B-VL. "
        "Hugging Face usedStorage on 12 Dec 2026 is 54727025450 bytes."
    )
    mini = by_name["AutoTrust Decider Mini 9B"]
    _set_bytes(mini, 18441925141)
    mini["note"] = (
        "Verified 9B AutoTrust decider. No repo named JEV-9B was returned by the Hugging Face API. "
        "usedStorage on 12 Dec 2026 is 18441925141 bytes."
    )
    ocria = by_name["OCRia-nano"]
    _set_bytes(ocria, 135220927)
    ocria["note"] = (
        "Verified slug llamaindex/OCRia-nano. There is no OCRia-nano-1.5 repo. "
        "usedStorage on 12 Dec 2026 is 135220927 bytes. "
        "llamaindex/OCRia-1 is a separate larger model (10380452104 bytes), not a 1.5 tag on this repo."
    )
    jevos = by_name["jevos (CPU decider)"]
    _set_bytes(jevos, 18007 * 1024)
    jevos["note"] = (
        "Verified source repo feder-cr/jev (MIT, git size 18439168 bytes). "
        "The 619289312 byte Q4_K_M weight file is the separate jevos v5 release asset, not a Hugging Face repo."
    )
    clm = by_name["CLM (serving code)"]
    _set_bytes(clm, 911 * 1024)
    clm["note"] = (
        "Verified source is Contrastive-LM/CLM (Apache-2.0). "
        "No Hugging Face weights repo and no GitHub release assets were found on 12 Dec 2026. "
        "Git reports 932864 bytes."
    )
    kimi = by_name["Kimi K3.1 Pro"]
    kimi["note"] = (
        "2.8T parameters, 1M context, top open model on benchmarks. Read its LICENSE file. "
        "Checked 12 Dec 2026: unsloth/Kimi-K3.1-Pro-GGUF still returns HTTP 401. "
        "Public GGUF repos are multi-terabyte sharded community dumps, not a verified home-sized quant, "
        "so this archive keeps the official moonshotai/Kimi-K3.1-Pro safetensors."
    )
    roo = by_name["Roo Code v3.54.0 .vsix"]
    _set_bytes(roo, 30837353)
    roo["note"] = (
        "Final published release of the archived RooCodeInc/Roo-Code repo (v3.54.0, 15 May 2026). "
        "Asset roo-cline-3.54.0.vsix is 30837353 bytes."
    )
    roo["latest_repo"] = "RooCodeInc/Roo-Code"
    roo["latest_asset"] = "roo-vsix"
    _http_item(
        by_name["Git for Windows 2.56.1.windows.2"],
        "https://github.com/git-for-windows/git/releases/download/v2.56.1.windows.2/Git-2.56.1.2-64-bit.exe",
        "10-glue/installers/Git-2.56.1.2-64-bit.exe",
        75244576,
        "git-for-windows/git",
        "git-windows-x64-exe",
        "Verified stable release v2.56.1.windows.2. Asset Git-2.56.1.2-64-bit.exe is 75244576 bytes.",
    )
    _http_item(
        by_name["CMake v4.5.1"],
        "https://github.com/Kitware/CMake/releases/download/v4.5.1/cmake-4.5.1-windows-x86_64.msi",
        "10-glue/installers/cmake-4.5.1-windows-x86_64.msi",
        40579072,
        "Kitware/CMake",
        "cmake-windows-x64-msi",
        "Verified Windows x64 installer cmake-4.5.1-windows-x86_64.msi is 40579072 bytes.",
    )
    _http_item(
        by_name["7-Zip installer"],
        "https://github.com/ip7z/7zip/releases/download/26.06/7z2606-x64.exe",
        "10-glue/installers/7z2606-x64.exe",
        1659704,
        "ip7z/7zip",
        "7zip-windows-x64-exe",
        "Verified Windows x64 installer from the official ip7z/7zip release 26.06. Asset 7z2606-x64.exe is 1659704 bytes.",
    )
    weights = {
        "id": "s03-014",
        "catalog_key": "3:jevos v5 Q4_K_M weights",
        "suite": 3,
        "name": "jevos v5 Q4_K_M weights",
        "src": "https://github.com/feder-cr/jev/releases/tag/jevos-v5",
        "kind": "web",
        "license": "MIT",
        "gb": round(619289312 / 1_000_000_000, 4),
        "size_bytes_est": 619289312,
        "tier": "core",
        "note": "Verified release asset jevos-v5-q4_k_m.gguf from feder-cr/jev tag jevos-v5. 619289312 bytes. This is the model the project wiki described as about 619 MB.",
        "include": [],
        "exclude": [],
        "leaf": None,
        "relpath": "03-decision-jev/jevos/jevos-v5-q4_k_m.gguf",
        "download_url": "https://github.com/feder-cr/jev/releases/download/jevos-v5/jevos-v5-q4_k_m.gguf",
        "method": "http",
        "started": False,
        "estimated": False,
        "gated": False,
        "companion_group": None,
        "bundles_companions": False,
        "packages": [],
        "docker_image": None,
        "helper_command": None,
        "source_command": 'curl.exe -L -C - --create-dirs -o "$AI\\03-decision-jev\\jevos\\jevos-v5-q4_k_m.gguf" https://github.com/feder-cr/jev/releases/download/jevos-v5/jevos-v5-q4_k_m.gguf',
        "custom": False,
        "latest_repo": "feder-cr/jev",
    }
    items.append(weights)
    return items


def extract(text: str) -> dict:
    dirs = parse_dirs(text)
    suites_raw = Parser(extract_array(text, "const SUITES")).parse_value()
    items_raw = Parser(extract_array(text, "const ITEMS")).parse_value()
    counts: dict[int, int] = {}
    items = []
    for entry in items_raw:
        if not isinstance(entry, dict) or "__item__" not in entry:
            raise ParseError("expected I() item")
        args = entry["__item__"]
        suite = int(args[0])
        counts[suite] = counts.get(suite, 0) + 1
        items.append(build_item(args, dirs, counts[suite]))
    if len(items) != 171:
        raise ParseError(f"expected 171 items, parsed {len(items)}")
    items = apply_verified_resolutions(items)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from app.categories import assign_category, assign_taxonomy

    for item in items:
        item["category"] = assign_category(item)
        item.update(assign_taxonomy(item))
    by_name = {item["name"]: item for item in items}
    if len(by_name) != len(items):
        raise ParseError("duplicate item names")
    packs = []
    assigned = set()
    for number, pack in enumerate(PACKS, start=1):
        ids = []
        for name in pack["names"]:
            if name not in by_name:
                raise ParseError(f"pack name not in catalog: {name}")
            if name in assigned:
                raise ParseError(f"item in two packs: {name}")
            assigned.add(name)
            ids.append(by_name[name]["id"])
        gb = round(sum(by_name[n]["gb"] for n in pack["names"]), 4)
        packs.append(
            {
                "id": f"p{number:02d}",
                "number": number,
                "title": pack["title"],
                "suite": pack["suite"],
                "giant": pack["giant"],
                "custom": False,
                "item_ids": ids,
                "gb": gb,
            }
        )
    downloadable_names = {item["name"] for item in items if item["method"] != "manual"}
    missing = sorted(downloadable_names - assigned)
    extra_manual = sorted(assigned - downloadable_names)
    if missing or extra_manual:
        raise ParseError(f"pack assignment mismatch missing={missing} manual_in_pack={extra_manual}")
    suites = []
    for suite in suites_raw:
        suites.append(
            {
                "n": suite["n"],
                "short": suite["short"],
                "title": suite["title"],
                "intro": suite["intro"],
                "dir": dirs[suite["n"]],
                "warning": SUITE_WARNINGS.get(str(suite["n"])),
            }
        )
    return {
        "version": "2026-12-12",
        "verified_on": "2026-12-12",
        "title": "Offline AI Capability Archive",
        "dirs": dirs,
        "suites": suites,
        "warnings": SUITE_WARNINGS,
        "items": items,
        "packs": packs,
        "unverified": [],
        "setup_powershell": parse_setup(text),
        "folder_tree": parse_tree(text),
        "item_count": len(items),
    }


def main(argv: list[str]) -> int:
    source = Path(argv[1] if len(argv) > 1 else "/agent/uploads/ai-archive-catalog_8039.txt")
    dest = Path(argv[2] if len(argv) > 2 else ROOT / "data" / "catalog.json")
    text = source.read_text(encoding="utf-8")
    # The upload is wrapped in a canvas transcript. Parse the script body inside it.
    catalog = extract(text)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(catalog, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    methods: dict[str, int] = {}
    for item in catalog["items"]:
        methods[item["method"]] = methods.get(item["method"], 0) + 1
    print(f"wrote {dest} items={catalog['item_count']} packs={len(catalog['packs'])} methods={methods}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv))
    except ParseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
