import json
import re

from app.catalog import filter_items
from app.categories import (
    QUANTIZER_MAKERS,
    QUANTIZER_ORGS,
    WEIGHT_CATEGORIES,
    assign_taxonomy,
    model_family,
    repo_org,
)
from app.main import ROOT

CATALOG = ROOT / "data" / "catalog.json"
INDEX = ROOT / "static" / "index.html"

EXPECTED = {
    "Qwen4-35B-A3B (BF16 safetensors)": ("Qwen", "Qwen4", "open_weight_models", "open_weight_model"),
    "Qwen4-35B-A3B FP8": ("Qwen", "Qwen4", "open_weight_models", "open_weight_model"),
    "Qwen4-35B-A3B Q4_K_M GGUF + vision projector": ("Qwen", "Qwen4", "open_weight_models", "open_weight_model"),
    "Qwen4-35B-A3B abliterated Q4_K_M (community)": ("Qwen", "Qwen4", "open_weight_models", "open_weight_model"),
    "Qwen3.8-27B": ("Qwen", "Qwen3", "open_weight_models", "open_weight_model"),
    "Gemma 4 31B instruct": ("Google Gemma", "Gemma 4", "open_weight_models", "open_weight_model"),
    "Gemma 4 31B Q4_K_M GGUF": ("Google Gemma", "Gemma 4", "open_weight_models", "open_weight_model"),
    "Gemma 4 26B-A4B MoE": ("Google Gemma", "Gemma 4", "open_weight_models", "open_weight_model"),
    "Gemma 4 12B (mid tier)": ("Google Gemma", "Gemma 4", "open_weight_models", "open_weight_model"),
    "Gemma 4 E4B (laptop tier)": ("Google Gemma", "Gemma 4", "open_weight_models", "open_weight_model"),
    "Gemma 4 E2B (tiny tier)": ("Google Gemma", "Gemma 4", "open_weight_models", "open_weight_model"),
    "gpt-oss-120b": ("OpenAI", "gpt-oss", "open_weight_models", "open_weight_model"),
    "gpt-oss-20b": ("OpenAI", "gpt-oss", "open_weight_models", "open_weight_model"),
    "gpt-oss-120b GGUF": ("OpenAI", "gpt-oss", "open_weight_models", "open_weight_model"),
    "gpt-oss-20b GGUF": ("OpenAI", "gpt-oss", "open_weight_models", "open_weight_model"),
    "DeepSeek V4.1 Flash (1017 build)": ("DeepSeek", "DeepSeek V4", "open_weight_models", "open_weight_model"),
    "DeepSeek V4 Flash (0731)": ("DeepSeek", "DeepSeek V4", "open_weight_models", "open_weight_model"),
    "DeepSeek V4 Pro (0813)": ("DeepSeek", "DeepSeek V4", "open_weight_models", "open_weight_model"),
    "DeepSeek V4 Pro (June original)": ("DeepSeek", "DeepSeek V4", "open_weight_models", "open_weight_model"),
    "Kimi K3.1 Pro": ("Moonshot Kimi", "Kimi K3", "open_weight_models", "open_weight_model"),
    "GLM-5.3": ("Z.ai", "GLM-5", "open_weight_models", "open_weight_model"),
    "GLM-5.3-Flash": ("Z.ai", "GLM-5", "open_weight_models", "open_weight_model"),
    "GLM-5.3-Flash UD-Q2_K_XL GGUF": ("Z.ai", "GLM-5", "open_weight_models", "open_weight_model"),
    "Qwen3-Coder-Next": ("Qwen", "Qwen3", "open_weight_models", "open_weight_model"),
    "Qwen3-Coder-Next Q4_K_M GGUF": ("Qwen", "Qwen3", "open_weight_models", "open_weight_model"),
    "Devstral Small 2 (24B)": ("Mistral", "Devstral", "open_weight_models", "open_weight_model"),
    "Devstral 2 (123B)": ("Mistral", "Devstral", "open_weight_models", "open_weight_model"),
    "Nanbeige4.3-33B": ("Nanbeige", "Nanbeige", "open_weight_models", "open_weight_model"),
    "Nanbeige4.3-33B Q4_K_M GGUF": ("Nanbeige", "Nanbeige", "open_weight_models", "open_weight_model"),
    "MiMo-V2.6-Flash-RL": ("Xiaomi MiMo", "MiMo", "open_weight_models", "open_weight_model"),
    "MiMo-V2.6-Pro-RL": ("Xiaomi MiMo", "MiMo", "open_weight_models", "open_weight_model"),
    "Foundation-Sec-8B-Reasoning": ("Foundation Sec", "Foundation-Sec", "open_weight_models", "open_weight_model"),
    "Foundation-Sec-8B-Instruct": ("Foundation Sec", "Foundation-Sec", "open_weight_models", "open_weight_model"),
    "OpenCode source": ("OpenCode", "OpenCode", "projects_harnesses", "harness_runtime"),
    "OpenCode v2.5.1 Windows x64": ("OpenCode", "OpenCode", "installers", "installers_tools"),
    "OpenCode v2.5.1 Linux x64": ("OpenCode", "OpenCode", "installers", "installers_tools"),
    "Aider source": ("Aider", "Aider", "projects_harnesses", "harness_runtime"),
    "Cline source": ("Cline", "Cline", "projects_harnesses", "harness_runtime"),
    "Cline v4.1.28 .vsix": ("Cline", "Cline", "installers", "installers_tools"),
    "Roo Code source (archived)": ("Roo Code", "Roo Code", "projects_harnesses", "harness_runtime"),
    "Roo Code v3.54.0 .vsix": ("Roo Code", "Roo Code", "installers", "installers_tools"),
    "Continue source": ("Continue", "Continue", "projects_harnesses", "harness_runtime"),
    "Continue v1.3.40 Windows x64 .vsix": ("Continue", "Continue", "installers", "installers_tools"),
    "Kilo Code source": ("Kilo Code", "Kilo Code", "projects_harnesses", "harness_runtime"),
    "OpenHands source": ("OpenHands", "OpenHands", "projects_harnesses", "harness_runtime"),
    "goose source": ("goose", "goose", "projects_harnesses", "harness_runtime"),
    "Qwen Code source": ("Qwen", "Qwen Code", "projects_harnesses", "harness_runtime"),
    "pplx-decider v1.3 (27B)": ("Perplexity", "pplx-decider", "decision_models", "open_weight_model"),
    "pplx-decider v1.1 (27B)": ("Perplexity", "pplx-decider", "decision_models", "open_weight_model"),
    "pplx-decider v1.2 (27B)": ("Perplexity", "pplx-decider", "decision_models", "open_weight_model"),
    "pplx-decider-flash v1.3 (4.5B)": ("Perplexity", "pplx-decider", "decision_models", "open_weight_model"),
    "AutoTrust Decider Pro Vision 27B v1.1": ("AutoTrust", "AutoTrust Decider", "decision_models", "open_weight_model"),
    "AutoTrust Decider Mini 9B": ("AutoTrust", "AutoTrust Decider", "decision_models", "open_weight_model"),
    "GEV-26B-Decide": ("AutoTrust", "GEV-26B", "decision_models", "open_weight_model"),
    "GEV-26B-Decide NVFP4": ("AutoTrust", "GEV-26B", "decision_models", "open_weight_model"),
    "AutoTrust Decider Pro 35B": ("AutoTrust", "AutoTrust Decider", "decision_models", "open_weight_model"),
    "AnyJev (serving code)": ("Nokia", "AnyJev", "decision_models", "harness_runtime"),
    "CLM (serving code)": ("CLM", "CLM", "decision_models", "harness_runtime"),
    "jevos (CPU decider)": ("jevos", "jevos", "decision_models", "harness_runtime"),
    "jev-decision-head (head weights and patches)": ("jevos", "jevos", "decision_models", "harness_runtime"),
    "PaddleOCR-VL-1.8": ("PaddlePaddle", "PaddleOCR", "open_weight_models", "open_weight_model"),
    "PaddleOCR-VL-1.8 GGUF": ("PaddlePaddle", "PaddleOCR", "open_weight_models", "open_weight_model"),
    "PaddleOCR toolkit source": ("PaddlePaddle", "PaddleOCR toolkit", "projects_harnesses", "harness_runtime"),
    "OCRia-nano": ("LlamaIndex", "OCRia", "open_weight_models", "open_weight_model"),
    "DeepSeek-OCR-2": ("DeepSeek", "DeepSeek-OCR", "open_weight_models", "open_weight_model"),
    "GLM-OCR": ("Z.ai", "GLM-OCR", "open_weight_models", "open_weight_model"),
    "olmOCR-2-7B-1025": ("Allen AI", "olmOCR", "open_weight_models", "open_weight_model"),
    "olmOCR-2-7B-1025 FP8": ("Allen AI", "olmOCR", "open_weight_models", "open_weight_model"),
    "olmocr toolkit source": ("Allen AI", "olmOCR toolkit", "projects_harnesses", "harness_runtime"),
    "bge-m3": ("BAAI", "bge", "open_weight_models", "open_weight_model"),
    "bge-reranker-v2-m3": ("BAAI", "bge", "open_weight_models", "open_weight_model"),
    "Qwen3-Embedding-8B": ("Qwen", "Qwen3", "open_weight_models", "open_weight_model"),
    "Qwen3-Embedding-4B": ("Qwen", "Qwen3", "open_weight_models", "open_weight_model"),
    "Qwen3-Embedding-0.6B": ("Qwen", "Qwen3", "open_weight_models", "open_weight_model"),
    "Qwen3-Reranker-8B": ("Qwen", "Qwen3", "open_weight_models", "open_weight_model"),
    "Qwen3-Reranker-4B": ("Qwen", "Qwen3", "open_weight_models", "open_weight_model"),
    "Qwen3-Reranker-0.6B": ("Qwen", "Qwen3", "open_weight_models", "open_weight_model"),
    "Qwen3-VL-Embedding-8B": ("Qwen", "Qwen3", "open_weight_models", "open_weight_model"),
    "nomic-embed-text-v1.5": ("Nomic", "nomic-embed", "open_weight_models", "open_weight_model"),
    "nomic-embed-text-v2-moe": ("Nomic", "nomic-embed", "open_weight_models", "open_weight_model"),
    "EmbeddingGemma 2": ("Google Gemma", "EmbeddingGemma", "open_weight_models", "open_weight_model"),
    "Whisper large-v3-turbo": ("OpenAI", "Whisper", "open_weight_models", "open_weight_model"),
    "Whisper large-v3": ("OpenAI", "Whisper", "open_weight_models", "open_weight_model"),
    "whisper.cpp ggml models": ("OpenAI", "Whisper", "open_weight_models", "open_weight_model"),
    "Qwen3-ASR-1.7B": ("Qwen", "Qwen3", "open_weight_models", "open_weight_model"),
    "Parakeet TDT 0.6B v3": ("NVIDIA", "Parakeet", "open_weight_models", "open_weight_model"),
    "Kokoro-82M": ("hexgrad", "Kokoro", "open_weight_models", "open_weight_model"),
    "Qwen3-TTS 1.7B Base": ("Qwen", "Qwen3", "open_weight_models", "open_weight_model"),
    "Qwen3-TTS 1.7B CustomVoice": ("Qwen", "Qwen3", "open_weight_models", "open_weight_model"),
    "Qwen3-TTS 1.7B VoiceDesign": ("Qwen", "Qwen3", "open_weight_models", "open_weight_model"),
    "VoxCPM2": ("OpenBMB", "VoxCPM", "open_weight_models", "open_weight_model"),
    "ACE-Step 1.5 (music)": ("ACE Music", "ACE-Step", "open_weight_models", "open_weight_model"),
    "ACE Music V1 Flash": ("ACE Music", "ACE Music", "open_weight_models", "open_weight_model"),
    "ACE-Step 1.5 ComfyUI bundle": ("ACE Music", "ACE-Step", "open_weight_models", "open_weight_model"),
    "ComfyUI source": ("ComfyUI", "ComfyUI", "projects_harnesses", "harness_runtime"),
    "ComfyUI v0.48.0 portable (NVIDIA)": ("ComfyUI", "ComfyUI", "projects_harnesses", "interface_ui"),
    "ComfyUI v0.48.0 portable (NVIDIA cu126)": ("ComfyUI", "ComfyUI", "projects_harnesses", "interface_ui"),
    "ComfyUI-Manager": ("ComfyUI", "ComfyUI", "projects_harnesses", "harness_runtime"),
    "ComfyUI-GGUF": ("ComfyUI", "ComfyUI", "projects_harnesses", "harness_runtime"),
    "ComfyUI-KJNodes": ("ComfyUI", "ComfyUI", "projects_harnesses", "harness_runtime"),
    "FLUX.2 klein 4B diffusion model": ("Black Forest Labs", "FLUX.2", "open_weight_models", "open_weight_model"),
    "FLUX.2 klein 4B text encoder (qwen_3_4b)": ("Black Forest Labs", "FLUX.2", "configs_companions", "encoders_vaes"),
    "FLUX.2 klein 4B VAE": ("Black Forest Labs", "FLUX.2", "configs_companions", "encoders_vaes"),
    "FLUX.2 klein 4B canonical repo": ("Black Forest Labs", "FLUX.2", "open_weight_models", "open_weight_model"),
    "Z-Image-Turbo diffusion model": ("Alibaba Wan", "Z-Image", "open_weight_models", "open_weight_model"),
    "Z-Image-Turbo text encoder (qwen_3_4b)": ("Alibaba Wan", "Z-Image", "configs_companions", "encoders_vaes"),
    "Z-Image-Turbo VAE (ae)": ("Alibaba Wan", "Z-Image", "configs_companions", "encoders_vaes"),
    "Z-Image-Turbo canonical repo": ("Alibaba Wan", "Z-Image", "open_weight_models", "open_weight_model"),
    "Qwen-Image-Edit-2511 diffusion model (bf16)": ("Qwen", "Qwen-Image", "open_weight_models", "open_weight_model"),
    "Qwen-Image-Edit-2511 text encoder (qwen_2.5_vl_7b)": ("Qwen", "Qwen-Image", "configs_companions", "encoders_vaes"),
    "Qwen-Image-Edit-2511 VAE (qwen_image_vae)": ("Qwen", "Qwen-Image", "configs_companions", "encoders_vaes"),
    "Qwen-Image-Edit-2511 canonical repo": ("Qwen", "Qwen-Image", "open_weight_models", "open_weight_model"),
    "MOSS-Image ComfyUI bundle": ("OpenMOSS", "MOSS-Image", "open_weight_models", "open_weight_model"),
    "MOSS-Image-SFT canonical repo": ("OpenMOSS", "MOSS-Image", "open_weight_models", "open_weight_model"),
    "Wan 2.2 T2V A14B": ("Alibaba Wan", "Wan 2.2", "open_weight_models", "open_weight_model"),
    "Wan 2.2 I2V A14B": ("Alibaba Wan", "Wan 2.2", "open_weight_models", "open_weight_model"),
    "Wan 2.2 TI2V 5B (low VRAM)": ("Alibaba Wan", "Wan 2.2", "open_weight_models", "open_weight_model"),
    "Wan 2.2 ComfyUI bundle (14B fp8, encoder, VAE)": ("Alibaba Wan", "Wan 2.2", "open_weight_models", "open_weight_model"),
    "Wan 2.2 5B ComfyUI bundle (model, encoder, VAE)": ("Alibaba Wan", "Wan 2.2", "open_weight_models", "open_weight_model"),
    "Wan 2.2 lightx2v 4-step LoRAs": ("Alibaba Wan", "Wan 2.2", "open_weight_models", "open_weight_model"),
    "LTX-2.5 (video with synced audio)": ("Lightricks", "LTX-2.5", "open_weight_models", "open_weight_model"),
    "MiniMax H3": ("MiniMax", "MiniMax H3", "open_weight_models", "open_weight_model"),
    "MiniMax H3 ComfyUI pruned fp8 bundle": ("MiniMax", "MiniMax H3", "open_weight_models", "open_weight_model"),
    "HunyuanVideo 1.5": ("Tencent", "HunyuanVideo", "open_weight_models", "open_weight_model"),
    "HunyuanVideo 1.5 ComfyUI fp16 bundle": ("Tencent", "HunyuanVideo", "open_weight_models", "open_weight_model"),
    "ComfyUI-WanVideoWrapper": ("Alibaba Wan", "Wan 2.2", "projects_harnesses", "harness_runtime"),
    "ComfyUI-VideoHelperSuite": ("Video Helper Suite", "ComfyUI", "projects_harnesses", "harness_runtime"),
    "ComfyUI-LTXVideo": ("Lightricks", "LTX-2.5", "projects_harnesses", "harness_runtime"),
    "llama.cpp source": ("llama.cpp", "llama.cpp", "projects_harnesses", "harness_runtime"),
    "llama.cpp b13171 Windows CUDA 13.5 x64": ("llama.cpp", "llama.cpp", "installers", "installers_tools"),
    "llama.cpp CUDA 13.5 runtime DLLs": ("llama.cpp", "llama.cpp", "installers", "installers_tools"),
    "llama.cpp b13171 Windows CUDA 12.4 x64": ("llama.cpp", "llama.cpp", "installers", "installers_tools"),
    "llama.cpp CUDA 12.4 runtime DLLs": ("llama.cpp", "llama.cpp", "installers", "installers_tools"),
    "llama.cpp b13171 Windows Vulkan x64": ("llama.cpp", "llama.cpp", "installers", "installers_tools"),
    "llama.cpp b13171 Windows CPU x64": ("llama.cpp", "llama.cpp", "installers", "installers_tools"),
    "llama.cpp b13171 Ubuntu x64": ("llama.cpp", "llama.cpp", "installers", "installers_tools"),
    "llama.cpp b13171 Ubuntu Vulkan x64": ("llama.cpp", "llama.cpp", "installers", "installers_tools"),
    "llama.cpp b13171 macOS arm64": ("llama.cpp", "llama.cpp", "installers", "installers_tools"),
    "Ollama source": ("Ollama", "Ollama", "projects_harnesses", "harness_runtime"),
    "Ollama v0.40.22 Windows installer": ("Ollama", "Ollama", "installers", "installers_tools"),
    "Ollama v0.40.22 Linux amd64": ("Ollama", "Ollama", "installers", "installers_tools"),
    "vLLM source": ("vLLM", "vLLM", "projects_harnesses", "harness_runtime"),
    "vLLM Docker image (vllm/vllm-openai)": ("vLLM", "vLLM", "projects_harnesses", "harness_runtime"),
    "SGLang source": ("SGLang", "SGLang", "projects_harnesses", "harness_runtime"),
    "SGLang Docker image (lmsysorg/sglang)": ("SGLang", "SGLang", "projects_harnesses", "harness_runtime"),
    "whisper.cpp source": ("llama.cpp", "whisper.cpp", "projects_harnesses", "harness_runtime"),
    "whisper.cpp Windows CUDA 12.4 x64": ("llama.cpp", "whisper.cpp", "installers", "installers_tools"),
    "LM Studio installers (Windows, Linux, macOS)": ("LM Studio", "LM Studio", "projects_harnesses", "interface_ui"),
    "Open WebUI source": ("Open WebUI", "Open WebUI", "projects_harnesses", "interface_ui"),
    "Open WebUI Docker image": ("Open WebUI", "Open WebUI", "projects_harnesses", "interface_ui"),
    "Unsloth source": ("Unsloth", "Unsloth", "projects_harnesses", "harness_runtime"),
    "LLaMA-Factory source": ("LLaMA-Factory", "LLaMA-Factory", "projects_harnesses", "harness_runtime"),
    "NVIDIA CUDA Toolkit 13.5.0 (Windows local installer)": ("NVIDIA", "CUDA", "installers", "installers_tools"),
    "NVIDIA GPU driver (current Windows release)": ("NVIDIA", "NVIDIA driver", "installers", "installers_tools"),
    "Python 3.14.11 and 3.15.3 installers": ("Python", "Python", "installers", "installers_tools"),
    "Git for Windows 2.56.1.windows.2": ("Git", "Git", "installers", "installers_tools"),
    "CMake v4.5.1": ("CMake", "CMake", "installers", "installers_tools"),
    "Visual Studio Build Tools 2026 offline layout": ("Microsoft", "Visual Studio", "installers", "installers_tools"),
    "7-Zip installer": ("7-Zip", "7-Zip", "installers", "installers_tools"),
    "Python wheel cache, core stack": ("Python", "Python", "installers", "installers_tools"),
    "Python wheel cache, apps": ("Python", "Python", "installers", "installers_tools"),
    "Kiwix Desktop source": ("Kiwix", "Kiwix", "projects_harnesses", "interface_ui"),
    "kiwix-tools source (kiwix-serve)": ("Kiwix", "Kiwix", "projects_harnesses", "harness_runtime"),
    "Wikipedia English, all, with pictures (2026-08)": ("Kiwix", "Wikipedia", "knowledge", "knowledge_datasets"),
    "Wikipedia English, all, no pictures (2026-06)": ("Kiwix", "Wikipedia", "knowledge", "knowledge_datasets"),
    "Stack Overflow (2026-07)": ("Kiwix", "Stack Overflow", "knowledge", "knowledge_datasets"),
    "Information Security Stack Exchange (2026-10)": ("Kiwix", "Stack Exchange", "knowledge", "knowledge_datasets"),
    "MDN Web Docs (2026-11)": ("Kiwix", "MDN", "knowledge", "knowledge_datasets"),
    "DevDocs Python (2026-10)": ("Kiwix", "DevDocs", "knowledge", "knowledge_datasets"),
    "DevDocs JavaScript (2026-10)": ("Kiwix", "DevDocs", "knowledge", "knowledge_datasets"),
    "DevDocs HTML (2026-10)": ("Kiwix", "DevDocs", "knowledge", "knowledge_datasets"),
    "jevos v5 Q4_K_M weights": ("jevos", "jevos", "decision_models", "open_weight_model"),
}


VARIANTS = [
    ("Gemma 3 12B", "google/gemma-3-12b-it", "Google Gemma", "Gemma 3"),
    ("gemma-4 GGUF", "unsloth/gemma-4-it-GGUF", "Google Gemma", "Gemma 4"),
    ("Qwen2.5-7B", "Qwen/Qwen2.5-7B", "Qwen", "Qwen2.5"),
    ("Qwen2.5 GGUF", "bartowski/Qwen2.5-7B-GGUF", "Qwen", "Qwen2.5"),
    ("Qwen3-8B GGUF", "unsloth/Qwen3-8B-GGUF", "Qwen", "Qwen3"),
    ("DeepSeek-R1", "deepseek-ai/DeepSeek-R1", "DeepSeek", "DeepSeek R1"),
    ("DeepSeek-V3", "deepseek-ai/DeepSeek-V3", "DeepSeek", "DeepSeek V3"),
    ("DeepSeek-V4-Flash GGUF", "unsloth/DeepSeek-V4-Flash-GGUF", "DeepSeek", "DeepSeek V4"),
    ("Wan2.1-T2V", "Wan-AI/Wan2.1-T2V-14B", "Alibaba Wan", "Wan 2.1"),
    ("Wan2.2 GGUF", "city96/Wan2.2-T2V-GGUF", "Alibaba Wan", "Wan 2.2"),
    ("Llama-3.3-70B GGUF", "unsloth/Llama-3.3-70B-GGUF", "Meta Llama", "Llama 3"),
    ("Llama-4-Scout", "meta-llama/Llama-4-Scout", "Meta Llama", "Llama 4"),
    ("Mistral-7B", "mistralai/Mistral-7B-Instruct", "Mistral", "Mistral"),
    ("Pixtral-12B", "mistralai/Pixtral-12B", "Mistral", "Pixtral"),
    ("Devstral GGUF", "mradermacher/Devstral-GGUF", "Mistral", "Devstral"),
    ("Phi-4", "microsoft/phi-4", "Microsoft", "Phi-4"),
    ("Phi-4 GGUF", "bartowski/phi-4-GGUF", "Microsoft", "Phi-4"),
    ("LTX-2", "Lightricks/LTX-2", "Lightricks", "LTX-2"),
    ("LTX-2.5 GGUF", "city96/LTX-2.5-GGUF", "Lightricks", "LTX-2.5"),
    ("whisper large v3 ggml", "ggerganov/whisper.cpp", "OpenAI", "Whisper"),
    ("Kokoro GGUF", "bartowski/Kokoro-82M-GGUF", "hexgrad", "Kokoro"),
]


def _catalog():
    return json.loads(CATALOG.read_text(encoding="utf-8"))


def _items():
    return _catalog()["items"]


def _reviewed_name(name):
    """The weekly refresh moves release versions, so look names up as they were reviewed."""
    for project, version in (("llama.cpp", "b13171"), ("Ollama", "v0.40.22"), ("ComfyUI", "v0.48.0")):
        name = re.sub(rf"^{re.escape(project)} [bv]\d[\w.]* ", f"{project} {version} ", name)
    return name


def test_every_catalog_item_has_the_reviewed_mapping():
    items = _items()
    assert len(items) == 289
    assert len(EXPECTED) == 172
    for item in items:
        if item["suite"] == 12:
            assert "cyber-security" in item["tags"], item["name"]
        elif item["suite"] != 11:
            assert EXPECTED[_reviewed_name(item["name"])] == (item["maker"], item["model_family"], item["section"], item["category"])
        else:
            assert "uncensored" in item["tags"], item["name"]
        fresh = assign_taxonomy(item)
        assert fresh["maker"] == item["maker"]
        assert fresh["model_family"] == item["model_family"]
        assert fresh["section"] == item["section"]
        assert fresh["related_makers"] == item["related_makers"]
        assert fresh["related_models"] == item["related_models"]
        assert item["maker"] != "Other"
        assert item["model_family"] != "Other"
        org = repo_org(item.get("src") or "").lower()
        if item["category"] in WEIGHT_CATEGORIES and org in QUANTIZER_ORGS:
            assert item["maker"] not in QUANTIZER_MAKERS, item["name"]


def test_dropdown_facets_have_no_empty_options_and_filters_combine():
    items = _items()
    makers = {item["maker"] for item in items}
    families = set()
    sections = set()
    for item in items:
        families.add(item["model_family"])
        families.update(item.get("related_models") or [])
        sections.add(item["section"])
    assert "custom" not in sections
    for maker in makers:
        matched = filter_items(items, {}, maker=maker)
        assert matched, maker
        visible_families = set()
        for item in matched:
            visible_families.add(item["model_family"])
            visible_families.update(item.get("related_models") or [])
        for family in visible_families:
            assert filter_items(matched, {}, model=family), (maker, family)
    for family in families:
        assert filter_items(items, {}, model=family), family
    for section in sections:
        assert filter_items(items, {}, section=section), section
    assert len(filter_items(items, {})) == 289
    assert filter_items(items, {}, maker="DeepSeek", model="FLUX.2") == []

    qwen = [item["name"] for item in filter_items(items, {}, maker="Qwen")]
    assert "Qwen4-35B-A3B (BF16 safetensors)" in qwen
    assert "Qwen4-35B-A3B Q4_K_M GGUF + vision projector" in qwen
    assert "Qwen-Image-Edit-2511 VAE (qwen_image_vae)" in qwen
    assert "FLUX.2 klein 4B text encoder (qwen_3_4b)" in qwen
    assert not any(name.startswith("llama.cpp") for name in qwen)
    assert "ComfyUI source" not in qwen
    assert "Unsloth source" not in qwen

    qwen3 = [item["name"] for item in filter_items(items, {}, model="Qwen3")]
    assert "Qwen3-Coder-Next" in qwen3
    assert "Qwen3-Coder-Next Q4_K_M GGUF" in qwen3
    assert "FLUX.2 klein 4B text encoder (qwen_3_4b)" in qwen3
    assert not any("Qwen4" in name for name in qwen3)

    flux = [item["name"] for item in filter_items(items, {}, model="FLUX.2")]
    assert flux == [
        "FLUX.2 klein 4B canonical repo",
        "FLUX.2 klein 4B diffusion model",
        "FLUX.2 klein 4B text encoder (qwen_3_4b)",
        "FLUX.2 klein 4B VAE",
    ]
    both = filter_items(items, {}, maker="Qwen", model="Qwen4")
    assert [item["name"] for item in both if item["suite"] != 11] == [
        "Qwen4-35B-A3B (BF16 safetensors)",
        "Qwen4-35B-A3B abliterated Q4_K_M (community)",
        "Qwen4-35B-A3B FP8",
        "Qwen4-35B-A3B Q4_K_M GGUF + vision projector",
    ]
    assert all("uncensored" in item["tags"] for item in both if item["suite"] == 11)
    assert "OBLITERATUS Qwen4-35B-A3B (safetensors)" in [item["name"] for item in both]
    assert [item["name"] for item in filter_items(items, {}, q="bartowski")] == ["Nanbeige4.3-33B Q4_K_M GGUF"]
    unsloth = [item["name"] for item in filter_items(items, {}, q="unsloth")]
    assert "Gemma 4 31B Q4_K_M GGUF" in unsloth
    assert "Unsloth source" in unsloth
    assert any(item["name"] == "Qwen-Image-Edit-2511 text encoder (qwen_2.5_vl_7b)" for item in filter_items(items, {}, model="Qwen2.5"))


def test_hyphen_and_version_spellings_do_not_fall_through():
    for name, src, maker, family in VARIANTS:
        item = {"name": name, "src": src, "category": "open_weight_model", "method": "hf_snapshot", "suite": 1}
        got = assign_taxonomy(item)
        assert (got["maker"], got["model_family"]) == (maker, family), name
        assert got["maker"] not in QUANTIZER_MAKERS
    assert model_family("gemma 4 31B", "Google Gemma") == "Gemma 4"
    assert model_family("LTX-2.5", "Lightricks") == "LTX-2.5"
    assert model_family("LTX-2", "Lightricks") == "LTX-2"


def test_static_assets_are_cache_busted_at_v7():
    html = INDEX.read_text(encoding="utf-8")
    assert 'styles.css?v=19' in html
    assert 'app.js?v=19' in html
    assert "\u2014" not in html
    assert "\u2013" not in html


def test_api_maker_model_and_section_filters(client):
    qwen = client.get("/api/items", params={"maker": "Qwen", "model": "Qwen4"}).json()
    assert qwen["count"] == 14
    assert all(item["model_family"] == "Qwen4" for item in qwen["items"])
    flux = client.get("/api/items", params={"model": "FLUX.2", "section": "configs_companions"}).json()
    assert flux["count"] == 2
    assert {item["category"] for item in flux["items"]} == {"encoders_vaes"}
    by_id = {row["id"]: row for row in client.get("/api/items").json()["items"]}
    packs = client.get("/api/packs", params={"maker": "Black Forest Labs"}).json()["packs"]
    assert packs
    for pack in packs:
        assert any(
            by_id[item_id]["maker"] == "Black Forest Labs" or "Black Forest Labs" in (by_id[item_id].get("related_makers") or [])
            for item_id in pack["item_ids"]
            if item_id in by_id
        )
    empty = client.get("/api/items", params={"maker": "DeepSeek", "model": "FLUX.2"}).json()
    assert empty["count"] == 0
