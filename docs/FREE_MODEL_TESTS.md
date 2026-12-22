# Free-tier model tests on 21 December 2026

Use the launcher from the repository root with a trusted local command. It sets Butler routing, task execution and Forge worker/reviewer settings for one child process. It disables the broken startup probe and remote Forge operations. No automatic fallback or .env edits. Use synthetic inputs and an isolated test workspace because of the open owner-memory issue in [gaps.md](../gaps.md).

```powershell
.venv\Scripts\python.exe scripts/free_models.py --butler mini --task lite --forge super -- .venv\Scripts\python.exe -m uvicorn agency.butler.server:create_app --factory --host 127.0.0.1 --port 8015
```

For an NVIDIA-only run use `--butler nano --task lightning --forge super`. For Google use a rotated key and confirm the project tier first. The launcher reads NVIDIA_API_KEY and GOOGLE_API_KEY from .env. Both use the OpenAI-compatible protocol with explicit provider hosts. The Forge reviewer runs only on paths that request review.

## Successful chat and tool probes

Each ID answered 17 + 6 with 23 and emitted a structured lookup call for order R17. Times show a single successful request in seconds per column, including successes on retry. They do not estimate sustained throughput. Roles are trial suggestions. Only the combinations below ran through Butler.

| Selector | Host | Model ID | Chat | Tool | Trial role |
|---|---|---|---:|---:|---|
| small | nv | `thinkingmachines/inkling-2-small` | 5.66 | 10.23 | Task, tool retry needed |
| qwen | nv | `qwen/qwen4-35b-a3b` | 60.64 | 62.25 | Slow batch only |
| nano | nv | `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning` | 2.52 | 3.44 | Butler comparison |
| lightning | nv | `nvidia/nemotron-3.5-lightning-30b-a3b` | 5.47 | 1.55 | Task comparison |
| super | nv | `nvidia/nemotron-3.5-super-vl-120b-a12b` | 2.17 | 2.45 | Forge review |
| mini | nv | `thinkingmachines/inkling-2-mini` | 9.05 | 1.36 | Butler |
| laguna | nv | `poolside/laguna-xs-2.1` | 16.94 | 26.61 | Batch coding trials |
| lite | google | `gemini-3.5-flash-lite` | 1.03 | 1.25 | Butler or task |
| flash | google | `gemini-3-flash-preview` | 1.39 | 1.55 | Task comparison |
| latest | google | `gemini-flash-lite-latest` | 0.97 | 1.11 | Butler alias check |
| robotics | google | `gemini-robotics-er-2-preview` | 1.78 | 1.84 | Specialist experiments |

NVIDIA developer access is for [prototyping](https://docs.api.nvidia.com/nim/docs/product). [Google pricing](https://aistudio.google.com/docs/pricing) varies by project tier. The latest alias can change target and may duplicate a pinned model. No billing records were checked. A separate native Gemini 2.5 Flash probe returned HTTP 200 but current free pricing and tool behavior were unverified, so it is excluded.

## Live Butler results

Each row used a fresh loopback server. The shop refunded two of fourteen KES 125 bags. The ledger contained paid A at 630, void B and two identical paid C rows at 320. The coding case asked for a restocking function with whole packs and a zero floor.

| Butler / task | Net revenue | Reconcile by ID | Restock |
|---|---|---|---|
| lite / flash | 1500 in 17.28s | 1270 in 15.09s | 15.17s |
| mini / lite | 1500 in 8.16s | 1270 in 57.33s | 5.98s |
| nano / lightning | 1500 in 88.98s | 1270 in 58.14s | 36.83s |

All three flagged C and B. All counted C twice without asking which rule applied. With explicit unique-ID wording, latest / lite returned 950 in 22.66s. The independent Forge review adapter with super returned `REJECT 950` for the proposed 1270 with an explicit count-once rule. This was a separate review call. Each restock function passed four local checks after extracting the code. The runtime footer still breaks strict formats.

## Other candidates

[TokenRouter pricing](https://api.tokenrouter.com/api/pricing) identified two zero-rate IDs among 181. Both configured credentials were checked. NVIDIA returned 33 catalog entries. Embeddings and NVCLIP were excluded. Google tests focused on free-tier text candidates and configured aliases. Media, search and embeddings were outside the chat test. Local Ollama did not respond. Failures below apply to this chat interface and time window only.

| Source | ID | Observed outcomes |
|---|---|---|
| forge | `deepseek/deepseek-v4.1-flash-1214-free` | ReadTimeout, 429 |
| forge | `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free` | 403 |
| google | `gemini-2.5-flash-lite` | 404 |
| google | `gemini-3.1-flash-lite` | 503, 503 |
| google | `gemini-3.1-flash-lite-preview` | 503, 503 |
| google | `gemini-3.6-flash` | 503, 503 |
| google | `gemini-3.8-flash` | 503, 503 |
| google | `gemini-4-helium` | 503, 503 |
| google | `gemini-4-hydrogen` | 503, 503 |
| google | `gemini-helium` | 503, 503 |
| google | `gemma-4-26b-a4b-it` | 503, 503 |
| google | `gemma-4-31b-it` | 503, 503 |
| nv | `bigcode/starcoder2-15b` | 404 |
| nv | `fastino/gliner2-pii` | ReadTimeout |
| nv | `google/gemma-3-12b-it` | 404 |
| nv | `google/gemma-3-4b-it` | 404 |
| nv | `minimaxai/minimax-m3.1-flash` | ReadTimeout, ReadTimeout |
| nv | `moonshotai/kimi-k3.1-pro` | ReadTimeout, ReadTimeout |
| nv | `nvidia/ai-synthetic-video-detector` | 404 |
| nv | `nvidia/cosmos-reason2-8b` | 404 |
| nv | `nvidia/ising-calibration-1.5-31b` | 400 |
| nv | `nvidia/llama-3.1-nemoguard-8b-topic-control` | 404 |
| nv | `nvidia/llama-3.1-nemotron-safety-guard-8b-v3` | 404 |
| nv | `nvidia/nemotron-3-ultra-550b-a55b` | 400, 400 |
| nv | `nvidia/nemotron-3.5-bolt-e4b` | ReadTimeout, ReadTimeout |
| nv | `nvidia/nemotron-3.5-decision-8b` | 404 |
| nv | `nvidia/riva-translate-4b-instruct-v2` | ReadTimeout |
| nv | `perplexity-ai/pplx-decider-v1.3` | 404 |
| nv | `stepfun-ai/step-5-preview` | ReadTimeout, ReadTimeout |
| nv | `z-ai/glm-5.3-flash` | ReadTimeout, ReadTimeout |
| router | `deepseek/deepseek-v4.1-flash-1214-free` | ReadTimeout, 429 |
| router | `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free` | 403 |
