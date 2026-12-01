# Records: what the website's settings are based on

The measurements and events behind [README.md](README.md)'s settings, newest
reasoning first within each section. Each measurement says how to repeat it.
Add a new result next to the old one, with its date, rather than replacing
it.

## The 2026-10-09 incident

The site was public briefly on 2026-10-09. Within about an hour, 25 POSTs to
`/api/mlip/*` from one address ran the VM out of memory. On Martin Summers'
advice, the `HTTPS` security group was detached and 443 limited to STFC
ranges. Before the site reopened to the internet on 2026-11-11:

- MLIP Playground became local-only; its routes 404 on the website;
- the `agent` container got a 32 GB memory limit;
- mMACE got a 200-atom limit;
- nginx rate-limits chat, `/run`, ranking submissions and core's analysis
  routes.

MLIP Playground came back to the website with #160: on the GPU, where each
calculation reserves and is capped at its share of a fixed pool, with at most
eight at once and a 500-atom limit. `mlip_smoke.py --burst 25` replays the
incident.

## mMACE on the GPU

mMACE moved from the CPU to the A100 on 2026-11-11.

**2026-11-10, first measurements on the A100** (goldilocks-ml 0.3.3):

- Rankings came out identical to the CPU's.
- A ranking added about 1 GB of GPU memory, and a 128-atom cell 5.3 GB.
- While a ranking ran, each chat decoded about 18% slower.
- With core 0.3.2 the CPU ranked bcc Fe in 24.6 s. On the GPU, a ranking that
  started a fresh worker spent about 19 s of it starting the worker,
  including CUDA init.

**2026-11-11, core 0.3.3 with cu129.** Since core 0.3.3 a ranking runs on a
standby worker warmed ahead of it (mace imported, the checkpoint loaded, CUDA
initialised), so it skips that start. The cost is one more resident process,
two while a job runs, each holding a CUDA context and the model.

- A bcc Fe ranking took 18 s and recommended fm.
- The two mMACE processes held about 0.6 and 0.8 GB of GPU memory.
- For a cell this small the GPU isn't faster than the CPU. It takes the work
  off the CPU, and pays off for large cells: a 128-atom relaxation took 33 s.
- `cu130` failed: see [README.md](README.md#the-gpu).

## MLIP Playground's GPU budget

Measured to size MLIP Playground's GPU settings before it is turned on for
the website (#160).

**2026-12-01** (core 0.3.3; torch 2.14 with CUDA 13 for MLIP, which the
driver runs):

- **MLIP's worker:**
  - A waiting worker holds 592 MiB.
  - A job peaks at 595 MiB + 0.951 MiB per atom + 0.0477 MiB per atom pair
    within 6 Å, to within 1.5% for rock salt and fcc Cu of 8–512 atoms. Every
    calculation type peaks as a single point of the cell it evaluates.
  - 500-atom fcc Cu peaks at 2.9 GiB.
  - Host RSS is 1.6–1.9 GB per worker.
  - A job capped at 1.5 GiB failed alone while another ran.
- **goldilocks-core:**
  - 5.4 GiB during a 200-atom `/explain`.
  - 13.4 GiB during a ranking of 200-atom bcc Fe (8 candidates, 21 s),
    because is_magnetic's worker keeps its cache from the `/explain`.
  - Its GPU processes' RSS peaked at 4.9 GB.
- **Ollama:** 36.9 GiB.
- **What this leaves:**
  - a pool of 80 − 36.9 − 13.4 − 2 (margin) ≈ 27 GiB;
  - at the 32 GB container limit, RAM for 12 jobs next to core, the agent and
    two standbys.
- **Settings chosen:** `GOLDILOCKS_AGENT_MLIP_GPU_POOL_GB=27`,
  `GOLDILOCKS_AGENT_MLIP_MAX_JOBS=8`, `GOLDILOCKS_AGENT_MLIP_STANDBYS=2`.
  Eight 500-atom jobs fit the pool at the worst case, with RAM to spare. More
  concurrent jobs would mostly slow each other, and chats, on the one GPU.
  The per-atom and per-pair constants are in
  `src/goldilocks_agent/tools/mlip_playground/limits.py`.

**How to repeat it.** `mlip-gpu-measure/` measures:

- the peak GPU memory of MLIP's real worker over structures up to 500 atoms
  and every calculation type;
- a waiting worker's footprint, and a worker's host RSS;
- that a job past its cap fails alone;
- goldilocks-core's peak at its 200-atom limit: an `/explain` and a ranking
  on a throwaway core at :18000.

It runs in a throwaway container next to the live one and changes nothing
live. Run it when the site is quiet: a new GPU process from the live site
during the run counts as the measurement's. The first run puts mlip-cli's
CUDA torch (a few GB) into uv's cache and the MACE model into `~/.cache/mace`,
both in `stfc-cloud_goldilocks_home`.

It works in a throwaway worktree, because it installs mlip-cli's
environment into the `mlip-cli/` it is given:

```bash
cd ~/goldilocks-agent && git pull --ff-only && git worktree add /tmp/mlip-measure HEAD
cd /tmp/mlip-measure/deploy/stfc-cloud/mlip-gpu-measure && mkdir -p out
sh gpu_sampler.sh > out/samples.csv & SAMPLER=$!
IMG=$(docker inspect --format '{{.Config.Image}}' $(docker compose -f ~/goldilocks-agent/deploy/stfc-cloud/docker-compose.yml ps -q agent))
docker run --rm --gpus all --network host \
  -v stfc-cloud_goldilocks_home:/home/goldilocks \
  -v /tmp/mlip-measure/mlip-cli:/measure/mlip-cli \
  -v $PWD:/measure/tools:ro -v $PWD/out:/measure/out \
  -e UV_TORCH_BACKEND=cu129 -e GOLDILOCKS_MMACE_DEVICE=cuda \
  $IMG sh /measure/tools/run.sh
kill $SAMPLER
python3 summarize.py out
```

It should end with `== MEASURE DONE` before `summarize.py`, which prints the
results, the constants for `limits.py`, the pool, and how many jobs the
container's RAM allows. Afterwards:
`cd ~ && git -C ~/goldilocks-agent worktree remove --force /tmp/mlip-measure`.

## Ollama parallel slots

Four parallel slots were chosen on 2026-11-09 (#86) instead of moving to vLLM
(#68).

**2026-11-10, on the VM.** Ollama 0.34.4 ignored the setting: every request
used slot 0, and chats queued as before. After `docker compose pull ollama`
brought 0.40.16, four slots served four chats at once.

| Chats at once | Last finished, 0.34.4 | Last finished, 0.40.16 | Aggregate, 0.34.4 → 0.40.16 | Each chat while decoding, 0.40.16 |
|---|---|---|---|---|
| 1 | 9.3 s | 9.1 s | 32 → 33 tok/s | 54 tok/s |
| 2 | 18.9 s | 13.5 s | 32 → 45 tok/s | 36-50 tok/s |
| 4 | 38.5 s | 23.7 s | 31 → 51 tok/s | 17-38 tok/s |
| 8 | 76.5 s | 49.0 s | 31 → 49 tok/s | 15-37 tok/s |

- **One chat is as fast as before.** With 0.34.4 every chat decoded at about
  54 tok/s, but one at a time.
- **Concurrent chats share the GPU instead of queuing.** The last of four
  finishes in 24 s instead of 39 s; each streams more slowly while the others
  decode.
- **Four slots are about what the GPU gives.** The aggregate rate levels off
  at about 50 tok/s for four and for eight chats. More slots would slow each
  chat further without finishing a burst sooner.
- **GPU memory** is about what one 262144-token slot took: 37.8 of 80 GB, the
  model 100% on the GPU (`ollama ps`).

**How to repeat it.** `ollama_concurrency_bench.py` sends 1, 2, 4 and 8 chats
at once, each with the agent's system prompt and about 4k tokens of attached
structure, and prints when the last one finished, the aggregate token rate,
and each chat's rate while decoding. It imports the agent's system prompt, so
it runs in the `agent` container (`uv run --no-sync`, because the image's
system `python` has none of the agent's packages).

```bash
cd ~/goldilocks-agent/deploy/stfc-cloud
docker compose exec -T agent uv run --no-sync python - < ollama_concurrency_bench.py | tee ~/ollama-bench-before.txt
# change the ollama service (settings, or `docker compose pull ollama` for a newer image), then
# recreate only Ollama; chat is down while the model reloads (10-55 s)
docker compose up -d --no-deps ollama
docker compose exec -T agent uv run --no-sync python - < ollama_concurrency_bench.py | tee ~/ollama-bench-after.txt
docker compose exec ollama ollama --version
docker compose logs ollama | grep -oE "slot +release: id +[0-9]+" | sed -E "s/ +/ /g" | sort | uniq -c    # requests per slot; ids 0-3 when parallel works
nvidia-smi --query-gpu=memory.used --format=csv
```

Parallel slots work when the 2- and 4-chat "last finished" times drop well
below the 1-chat time multiplied by the number of chats.

## Memory limit

The 32 GB limit dates from 2026-11-09 (#70). Measured then:

| What | Memory |
|---|---|
| Agent server (uvicorn) | 1.1 GB |
| Idle goldilocks-core (main process + is_magnetic worker + enumlib worker) | about 3.4 GB |
| Whole container while a ranking runs | about 4.4 GB |
| VM RAM | 98 GB, of which Ollama uses about 19 GB |

The is_magnetic worker's memory grew by about 45 MB per atom (11.8 GB for a
250-atom cell). 32 GB is about 7 times the busy steady state, still fits a
structure of roughly 600 atoms through that worker, and leaves most of the
VM's RAM to Ollama and the OS. It can come down now that mMACE's 200-atom
limit (junwen94/goldilocks-core#259) and the gradient-free embedding
(stfc/goldilocks-ml#140) are deployed; measure first.

## vLLM trial (parked)

Not in use: on 2026-11-09 Junwen chose Ollama's parallel slots over vLLM. The
`vllm` service stays in the compose file, behind its `vllm` profile (so
`docker compose up -d` never starts it), in case bursts outgrow Ollama's
slots. It serves the same chat model for a load test while Ollama keeps
serving the site.

**Choices, 2026-11-09:**

- Checkpoint `RedHatAI/Qwen3.8-27B-INT4`: W4A16, which runs on Marlin kernels
  on the A100, with the vision tower left unquantized. It is the same 4-bit
  class as Ollama's Q4_K_M, and its ~19.5 GB of weights fit beside Ollama's
  ~36 GB. The FP8 checkpoint (~31 GB) would leave only ~5 GB for the KV cache.
- KV cache: only 16 of the model's 64 layers use full attention; the rest are
  linear attention with a fixed-size state. That makes about 64 KB per token,
  so a typical 5k-token chat holds about 330 MB.
- `vllm/vllm-openai:v0.32.0`, the CUDA 13.0 build. The VM's driver (595)
  supports CUDA 13.2.
- Flags from vLLM's Qwen3.8-27B recipe, plus thinking off for every request
  (`--default-chat-template-kwargs`).
- The A100 is not among the recipe's verified hardware, so step 2 below is the
  first real check that it loads and answers.

**1. Start it** (the first run downloads ~20 GB of weights):

```bash
cd ~/goldilocks-agent && git pull
cd deploy/stfc-cloud
docker compose --profile vllm up -d vllm   # runs vllm-download first, then vLLM
docker compose logs -f vllm                # wait for "Application startup complete"
nvidia-smi --query-gpu=memory.used,memory.total --format=csv
# expect Ollama ~36 GB + vLLM ~38 GB, under 80 GB
```

**2. Smoke test:** a plain answer with no reasoning, then a tool call.

```bash
curl -s http://127.0.0.1:8001/v1/chat/completions -H 'Content-Type: application/json' -d '{
  "model": "qwen3.8-27b", "temperature": 0.7, "top_p": 0.8,
  "messages": [{"role": "user", "content": "In one sentence, what is DFT?"}]
}' | python3 -m json.tool
# choices[0].message.content is filled; reasoning_content is empty or absent

curl -s http://127.0.0.1:8001/v1/chat/completions -H 'Content-Type: application/json' -d '{
  "model": "qwen3.8-27b", "temperature": 0.7, "top_p": 0.8,
  "messages": [{"role": "user", "content": "Find GaAs in the materials databases."}],
  "tools": [{"type": "function", "function": {"name": "find_in_databases",
    "description": "Search materials databases by formula.",
    "parameters": {"type": "object", "properties": {"formula": {"type": "string"}},
                   "required": ["formula"]}}}]
}' | python3 -m json.tool
# choices[0].message.tool_calls[0].function: find_in_databases, {"formula": "GaAs"}
```

**3. Load test** with 1, 2, 4 and 8 concurrent chats. Prompts are 4096 tokens,
the production median, and outputs are 512 tokens. This shares the GPU with
the site's Ollama, so run it when nobody is chatting.

```bash
for c in 1 2 4 8; do
  docker compose exec vllm vllm bench serve \
    --backend openai-chat --endpoint /v1/chat/completions \
    --base-url http://127.0.0.1:8000 --model qwen3.8-27b \
    --tokenizer RedHatAI/Qwen3.8-27B-INT4 \
    --dataset-name random --random-input-len 4096 --random-output-len 512 --ignore-eos \
    --num-prompts $((c * 8)) --max-concurrency $c \
    --percentile-metrics ttft,tpot,e2el --metric-percentiles 50,95 \
    | tee ~/vllm-bench-c$c.txt
done
```

The gate from #68:

- **One user is at least as fast as Ollama today**: 61 tok/s, so TPOT p50 at
  `c=1` is 16.4 ms or less.
- **4 users don't queue**: TTFT p95 at `c=4` stays within twice that at `c=1`.

Tool-call correctness and image attach run separately, through
`tests/eval/tool_choice.py` over an SSH tunnel to `127.0.0.1:8001`.

**4. Stop it** to free the GPU. The weights stay in the `hf_cache` volume.

```bash
docker compose --profile vllm stop vllm
```

**Cutting over**, if it ever happens: the agent gets
`GOLDILOCKS_AGENT_MODEL=hosted_vllm/qwen3.8-27b` and
`VLLM_API_BASE=http://vllm:8000/v1`. `resolve_model()` already gives that
model qwen's non-thinking sampling.

## History

- **2026-11-11: the first pull from GHCR.** Builds before then were made on
  the VM, tagged `goldilocks-agent-stfc-cloud:*`, and carry no commit label.
  To roll back to one, pin it:
  `echo AGENT_IMAGE=goldilocks-agent-stfc-cloud:latest > .env`.
- **2026-11-11: core moved from checkout mode to PyPI** (core 0.3.1 to 0.3.2).
  Until then the image carried core's source and ran it from the volume
  `stfc-cloud_goldilocks_core_venv` (design doc §19.8). What that left
  behind can go: `docker volume rm stfc-cloud_goldilocks_core_venv stfc-cloud_goldilocks_core_venv_prev stfc-cloud_goldilocks_core_venv_v030`,
  `assets-v031`, and the local images `goldilocks-agent-stfc-cloud:*`.
- **2026-11-10: the compose file's port binding was committed.** Checkouts
  from before then carry a local `127.0.0.1:8080:8080` edit to
  `docker-compose.yml`. If `git pull` refuses, run
  `git checkout -- docker-compose.yml` first.
- **2026-11-06: core v0.3.0** was rolled out with a one-off kit
  (`upgrade-core-v0.3.0/`, removed since; it is in git history).
