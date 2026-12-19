# A llama.cpp server as a second local model source

NOVA talks to Ollama by default. It can also use a [llama.cpp](https://github.com/ggml-org/llama.cpp) server
(`llama-server`, which is also what [ramalama](https://github.com/containers/ramalama) starts in a container).
Use it for a model Ollama cannot load yet, or when you want llama.cpp's own switches (context size, which
tensors stay on disk, speculative decoding).

## Set it up

On Linux with Podman, NOVA can start the server itself, as a Podman Quadlet user service with the context
window and thread count chosen from your hardware:

```bash
nova llamacpp install --model ~/models/qwen4/UD-IQ2_XXS/Qwen4-35B-A3B-UD-IQ2_XXS-00001-of-00002.gguf --alias qwen4
```

Keep the model in a folder of its own, because the container gets that whole folder read-only. For a split model name the first part. `--dry-run` only prints the unit; `--ctx`, `--port` (default 8092) and
`--image` override the choices; `nova llamacpp uninstall` stops and removes the service. The first start pulls
the image, so give it a few minutes (`systemctl --user status nova-llamacpp`). NOVA does not write
`nova.toml`: the command prints the lines to add.

Any other `llama-server` works too; NOVA only needs its address. In `~/.config/nova/nova.toml`:

```toml
[llamacpp]
url = "http://127.0.0.1:8092"

[brain]
boot = "llamacpp:qwen4"   # optional: make it the brain NOVA starts on
```

Restart NOVA. The server's model shows in the brain switch as `llamacpp:<model>` and in the opencode run
models as `llamacpp/<model>`. The model name is the one the server reports at `/v1/models`: give the server a
short `--alias`, since a name with spaces is not offered. For opencode runs, NOVA reads the context window the
server was started with (`/props`) and tells opencode, so opencode compacts before the server would cut the
conversation.

With `boot = "llamacpp:<model>"`, the memory pass (`local/ollama`) and "Claude Code on a local model" use that
server and model too. Choose `llamacpp/<model>` in the run form to use it for one run. Claude Code needs a 64k
window: its first prompt is about 38,800 tokens, so a server started with less is too small (the installer
picks 65536 when the GPU memory allows it). NOVA sets `ENABLE_TOOL_SEARCH=false` for these runs, because Qwen4's
chat template rejects the `tool_reference` parts Claude Code sends otherwise.

Ollama stays the default and keeps working next to the server: with `[llamacpp] url` unset nothing changes, and
with it set, Ollama models are still offered everywhere.

## Tested: Qwen4-35B-A3B on a 16 GB integrated GPU (2026-12-18)

Machine: Ryzen 7 8745HS, Radeon 780M with 16 GB set aside for it in the BIOS, 16 GB left for the system, Fedora 45.

```bash
hf download unsloth/Qwen4-35B-A3B-GGUF --include "UD-IQ2_XXS/*" --local-dir ~/models/qwen4   # 23 GB

podman run -d --name qwen4 --device /dev/dri --security-opt=label=disable --cap-drop=all \
  --security-opt=no-new-privileges -p 127.0.0.1:8092:8092 -v ~/models/qwen4/UD-IQ2_XXS:/mnt/models:ro \
  ghcr.io/ggml-org/llama.cpp:server-vulkan --host 0.0.0.0 --port 8092 \
  -m /mnt/models/Qwen4-35B-A3B-UD-IQ2_XXS-00001-of-00002.gguf --alias qwen4 \
  -ngl 999 -fa on --jinja -c 32768 -np 1 --no-webui --threads 8
```

What was measured, against `qwen3.5:9b` (Q4_K_M) on the same machine:

| | qwen3.5:9b | Qwen4-35B-A3B UD-IQ2_XXS |
|---|---|---|
| Generation, Ollama 0.40.12 (ROCm) | 13.8 tokens/s | does not load |
| Generation, llama.cpp (Vulkan) | 14.4 tokens/s | 26 tokens/s |
| Prompt reading, llama.cpp (Vulkan) | about 320 tokens/s | 250 to 310 tokens/s |
| 13 small tool-call, logic and code tasks, thinking off | 10 passed, 142 s | 10 passed, 67 s |
| The same tasks, thinking on | 8 passed, 1043 s | 11 passed, 183 s |
| opencode run fixing two bugs until the tests pass | done, 407 s (`ollama/qwen3.5-agent`) | done, 193 s |
| Claude Code run fixing the same two bugs | not run | done, 170 s (64k window; first prompt 38,800 tokens, 126 s to read) |

Notes from the test:

- Qwen4 needs llama.cpp build b12969 or newer. The llama.cpp inside ramalama 0.26 (`quay.io/ramalama/ramalama:0.26`)
  and inside Ollama 0.40.12 is older and stops with `unknown pre-tokenizer type: 'qwen4'`; the upstream
  `ghcr.io/ggml-org/llama.cpp:server-vulkan` image loads it.
- The download is two files: 11.9 GB of weights, which go to the GPU, and an 11.5 GB lookup table that llama.cpp
  reads from disk on demand. Loaded with a 32k window it took about 10.5 GB of GPU memory and 3 GB of system memory.
- The same model on the same GPU is no faster through ramalama than through Ollama (14.4 against 13.8 tokens/s):
  the gain comes from the model, not from the server.
- 13 tasks and one agent task are a small sample, and a 2-bit quant is the lowest that fits this GPU. Treat the
  quality rows as "not worse", not as a ranking.
