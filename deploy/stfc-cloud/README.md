# STFC Cloud deployment: workbench.goldilocks.ac.uk

How to run the shared, anonymous website: the steps an operator follows and
the settings it runs with. The measurements behind those settings, and how
to repeat them, are in [RECORDS.md](RECORDS.md). The design is in
`docs/goldilocks-agent-design.md` §19. The repository root's
`docker-compose.yml` is the local version, a different thing.

## What runs where

Checked 2026-11-10.

| What | Where |
|---|---|
| Instance | `goldilocks-workbench` in OpenStack project "Goldilocks" (openstack.stfc.ac.uk); flavor `g-a100-80gb.x1` (one A100 80 GB); image `goldilocks-agent-gpu-20261002` |
| Addresses | private 192.168.100.226, floating 130.246.214.189 |
| DNS | `workbench.goldilocks.ac.uk` is a CNAME to `host-130-246-214-189.nubes.stfc.ac.uk` |
| Web server | nginx 1.18 (Ubuntu package, a host service, not in Docker) terminates TLS with a Let's Encrypt certificate for both names and proxies everything to `127.0.0.1:8080`. The app is served at `/`. |
| Containers | this directory's `docker-compose.yml`: `agent` (`ghcr.io/stfc/goldilocks-agent-web`, the web version CI publishes from main, plus goldilocks-core from PyPI at `core_pin.json`'s version, run by `uvx`, on `127.0.0.1:8080`; mMACE and MLIP Playground on the GPU), `ollama` (qwen3.8:27b on the GPU), `ollama-pull` (one-shot model pull), `vllm` (behind a profile, not used) |
| Checkout | `/home/ubuntu/goldilocks-agent`, `origin` = https://github.com/stfc/goldilocks-agent.git, on `main` |

## Access

OpenStack security groups enforce access, not nginx. The site is public; SSH
is STFC-only.

| Security group | Rule |
|---|---|
| `HTTP` | 80/tcp from 0.0.0.0/0. nginx answers with a redirect to HTTPS, and certbot renews through it. |
| `HTTPS` | 443/tcp from 0.0.0.0/0: the site, open to the internet. |
| `goldilocks-stfc-internal` | 22/tcp and 443/tcp from 130.246.0.0/16, 193.62.112.0/24 (Daresbury), 10.0.0.0/8, 172.16.0.0/12 and 192.168.0.0/16 |

Nothing else is open: the agent listens on loopback. Don't attach `default`:
it opens 22, 8000, 8080, 7777 and ICMP to everyone.

- **Back to STFC-only.** In the dashboard, Compute → Instances →
  `goldilocks-workbench` → Edit Security Groups, remove `HTTPS`, then Save.
  `goldilocks-stfc-internal` still lets STFC ranges in.
- **Letting another range reach SSH** (or 443 while STFC-only): Network →
  Security Groups → `goldilocks-stfc-internal` → Manage Rules → Add Rule,
  Custom TCP Rule, port 22 or 443, with the CIDR. Delete the rule to undo it.
  The team OneDrive has a version with screenshots:
  `stfc cloud deployment/STFC_Cloud_Internal_Access_Goldilocks.docx`.
- **Watching for abuse:**
  `sudo tail -f /var/log/nginx/access.log | grep -v '" 200 \|" 304 '` shows
  the 429s (rate-limited) and 404s (probes). Replies to `/api/chat` stream, so
  their lines appear when each reply ends.

Why the site is set up this way after the 2026-10-09 incident:
[RECORDS.md](RECORDS.md#the-2026-10-09-incident).

## Reaching the VM

From the STFC network or VPN:

```bash
ssh -i ~/.ssh/stfc_goldilocks_core_ed25519 ubuntu@130.246.214.189
```

The key pair is `goldilocks-core` in OpenStack; password login is off.

## Prerequisites on the VM

- **`nvidia-container-toolkit`** as Docker's runtime. The GPU reservations
  fail without it.
- **Docker MTU.** The VM's interface has MTU 1450 and Docker's bridges 1500,
  so long downloads from inside a container get reset (core's first `uvx`
  install, for example). Image pulls are fine: the Docker daemon downloads on
  the host's network. So any one-off container that downloads gets
  `--network host`, as the core upgrade below does, and the compose file
  builds on the host network.

## Redeploying

For a merge that doesn't change `src/goldilocks_agent/core_pin.json` (for one
that does, see [Upgrading goldilocks-core](#upgrading-goldilocks-core)).

1. Run the web build's end-to-end tests locally: `uv run poe e2e-web`
   ([app/e2e/README.md](../../app/e2e/README.md)).
2. Wait for the merge's "Build and publish Docker image" run on main. It
   publishes `ghcr.io/stfc/goldilocks-agent-web:latest` and `:sha-<commit>`;
   the VM doesn't build.
3. On the VM:

    ```bash
    cd ~/goldilocks-agent && git pull --ff-only && cd deploy/stfc-cloud
    docker inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' $(docker compose ps -q agent) | cut -c1-7
    docker compose pull agent
    docker compose up -d --no-deps agent
    ```

    - `git pull` brings this directory's compose file, scripts and nginx
      config. The image comes from GHCR.
    - The `docker inspect` line prints the running build's commit, for a
      rollback.
    - `--no-deps` keeps Ollama running. Without it, compose also recreates
      `ollama` whenever its settings changed, and chat is down while the model
      reloads. When Ollama's settings do change, recreate it on its own:
      `docker compose up -d --no-deps ollama`.
4. [Verify](#verifying).

**Rollback.** Pin the previous build in a `.env` file next to the compose
file (git ignores it), then recreate:

```bash
echo AGENT_IMAGE=ghcr.io/stfc/goldilocks-agent-web:sha-<commit> > .env
docker compose up -d --no-deps agent
```

To follow main again: `rm .env`, then pull and recreate as above.

**Building on the VM instead** (CI is down, or to try a branch):
`docker compose build agent && docker compose up -d --no-deps agent`. It tags
the local build with the same name, and the next pull replaces it.

## Upgrading goldilocks-core

When a merge changes `core_pin.json`, the agent needs the new release's
environment and assets:

- **The environment.** `uvx` installs `goldilocks-core[http]==<version>` from
  PyPI into uv's cache, `~/.cache/uv` in the volume
  `stfc-cloud_goldilocks_home`. Each release keeps its own environment there,
  so the previous one is still there for a rollback.
- **The assets** are in `~/.local/share/goldilocks/assets`, in the same
  volume.

Prepare both next to the live ones, then switch, so the site keeps serving
until the switch. The live container must not install them itself: its
downloads go through Docker's bridge, which resets long ones
([Prerequisites](#prerequisites-on-the-vm)). The scripts are in
`core-upgrade/`. As in [Redeploying](#redeploying), run the end-to-end tests
and wait for CI to publish the merge's image first. The old build's commit
becomes the suffix of its backups, `OLD`.

**Phase A: no downtime.**

```bash
cd ~/goldilocks-agent && git pull --ff-only && cd deploy/stfc-cloud
HOME_VOL=stfc-cloud_goldilocks_home
OLD=$(docker inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' $(docker compose ps -q agent) | cut -c1-7)
docker compose pull agent
IMG=$(docker compose config --format json | python3 -c 'import json, sys; print(json.load(sys.stdin)["services"]["agent"]["image"])')
TORCH=$(docker compose config --format json | python3 -c 'import json, sys; print(json.load(sys.stdin)["services"]["agent"]["environment"]["UV_TORCH_BACKEND"])')
docker run --rm --network host -v $HOME_VOL:/home/goldilocks \
  -v $PWD/core-upgrade/prewarm.sh:/prewarm.sh:ro -v $PWD/core-upgrade/smoke.py:/smoke.py:ro \
  -e GOLDILOCKS_ASSET_ROOT=/home/goldilocks/.local/share/goldilocks/assets-next \
  -e UV_TORCH_BACKEND=$TORCH \
  $IMG sh /prewarm.sh
```

The prewarm:

- copies the assets to `assets-next`;
- installs the release from PyPI into uv's cache, with the requirement string
  the agent itself uses and the compose file's `UV_TORCH_BACKEND`, so the live
  container finds that environment there;
- installs the release's assets into `assets-next`;
- smoke-tests a throwaway core on :18000.

Stop if it doesn't end with `== PREWARM OK`. Nothing live has changed: the
running container keeps the image it started with until it's recreated.

**Phase B: DFT Workbench is down 2–5 minutes, chat a few seconds.**

```bash
docker compose stop agent
docker run --rm --user root -v $HOME_VOL:/h $IMG sh -euc \
  "cd /h/.local/share/goldilocks && mv assets assets-$OLD && mv assets-next assets"
docker compose up -d --no-deps agent
while :; do s=$(curl -s -X POST http://127.0.0.1:8080/api/core-server/ensure); echo "$s"; case "$s" in *'"ready"'*|*'"error"'*) break;; esac; sleep 5; done
python3 core-upgrade/smoke.py http://127.0.0.1:8080 <new version>
python3 core-upgrade/rank_smoke.py http://127.0.0.1:8080
```

**Rollback.** The old build names the old release, whose environment is
still in uv's cache.

```bash
docker compose stop agent
docker run --rm --user root -v $HOME_VOL:/h $IMG sh -euc \
  "cd /h/.local/share/goldilocks && mv assets assets-failed && mv assets-$OLD assets"
echo AGENT_IMAGE=ghcr.io/stfc/goldilocks-agent-web:sha-$OLD > .env
docker compose up -d --no-deps agent
```

**Cleanup**, once the new version has run for a few days:

- remove `assets-$OLD`;
- `docker image prune` drops the images nothing uses any more;
- `docker compose exec agent uv cache prune` drops old releases'
  environments that nothing references from uv's cache.

## Verifying

From the STFC network. goldilocks-core starts only when something asks for
it, such as a visitor opening DFT Workbench, so after the agent is recreated
`/capabilities` answers 503 `core_unavailable` until then. The `ensure` loop
starts it and waits until it is ready:

```bash
curl -sI https://workbench.goldilocks.ac.uk/ | head -1     # HTTP/1.1 200 OK
while :; do s=$(curl -s -X POST https://workbench.goldilocks.ac.uk/api/core-server/ensure); echo "$s"; case "$s" in *'"ready"'*|*'"error"'*) break;; esac; sleep 5; done
curl -s https://workbench.goldilocks.ac.uk/capabilities | python3 -c 'import json,sys; print(json.load(sys.stdin)["core_version"])'
curl -s https://workbench.goldilocks.ac.uk/api/projects
# {"detail":"Not available in the shared deployment (no account system)."}
python3 deploy/stfc-cloud/core-upgrade/smoke.py https://workbench.goldilocks.ac.uk <core version>
```

On the VM, MLIP Playground (a NaCl single point; add `--burst 25` to replay
the 2026-10-09 incident, see [The GPU](#the-gpu)):

```bash
python3 ~/goldilocks-agent/deploy/stfc-cloud/mlip_smoke.py http://127.0.0.1:8080 --burst 0
```

After a change to the agent's memory limit, also check it:

```bash
docker inspect --format '{{.HostConfig.Memory}} {{.HostConfig.MemorySwap}}' \
  "$(docker compose ps -q agent)"
# 34359738368 34359738368
```

## nginx

`nginx-workbench.conf` is the enabled site, `/etc/nginx/sites-available/workbench`
on the VM (linked from `sites-enabled`). It:

- proxies `/` to `127.0.0.1:8080`;
- limits `/api/chat` to 10 requests a minute per client IP (burst 5), without
  buffering so replies stream, with a 600 s timeout;
- limits `/api/mlip/` and `/run` to 6 a minute per client IP (burst 3), with
  600 s timeouts;
- limits submitting an mMACE ranking (`POST /magnetic-orderings/rank`) to 6 a
  minute per client IP (burst 3), since core queues ranking jobs without a
  cap. Polling or cancelling a job isn't limited;
- limits goldilocks-core's `/explain`, `/inspect` and `/magnetic-orderings` to
  30 a minute per client IP (burst 20);
- limits saving a chat's DFT Workbench draft
  (`/api/chat/<id>/dft/draft`) to 60 a minute per client IP (burst 30);
- carries certbot's TLS lines and its port-80 redirect.

Everyone behind one NAT or VPN exit shares a client IP's limits. Raise `rate`
and `burst` before a workshop where many people share an address.

To change it, edit the file here, then on the VM:

```bash
sudo cp ~/goldilocks-agent/deploy/stfc-cloud/nginx-workbench.conf /etc/nginx/sites-available/workbench
sudo nginx -t && sudo systemctl reload nginx
```

## TLS

certbot's nginx plugin renews the Let's Encrypt certificate over HTTP-01 on
port 80, from the `certbot.timer` systemd timer, about 30 days before it
expires. The current certificate runs to 2027-01-05. To check:

```bash
systemctl list-timers | grep certbot
sudo certbot certificates
sudo certbot renew --dry-run
```

## The GPU

The A100 (80 GB) is shared by Ollama (about 37 GiB), goldilocks-core's mMACE
(up to 13.4 GiB at its 200-atom limit) and MLIP Playground (at most its
27 GiB pool). The `agent` service reserves the same GPU as `ollama`. What each
one takes was measured: [mMACE](RECORDS.md#mmace-on-the-gpu),
[MLIP Playground](RECORDS.md#mlip-playgrounds-gpu-budget).

**mMACE** (the is_magnetic model and magnetic-ordering ranking) runs on the
GPU with three settings in `docker-compose.yml`:

| Setting | GPU | CPU |
|---|---|---|
| `UV_TORCH_BACKEND` | `cu129` | `cpu` |
| `GOLDILOCKS_MMACE_DEVICE` | `cuda` | removed |
| the `agent` service's GPU reservation | present | removed |

- **Not `cu130`.** mace loads sphericart-torch's CUDA extension on the GPU,
  which is built for CUDA 12 (`libnvrtc.so.12`). With CUDA 13's torch, mMACE
  failed and `/explain` answered 500. The driver runs both.
- **Without a usable GPU** core falls back to the CPU and logs one warning at
  startup.
- **Don't run the CUDA build on the CPU:** it ranked bcc Fe about 9 times
  slower than the CPU build.

**Switching between GPU and CPU.** Change the three settings, then follow
[Upgrading goldilocks-core](#upgrading-goldilocks-core): its prewarm reads
`UV_TORCH_BACKEND` from the compose file and builds that torch build's
environment. The first switch to the GPU downloads about 3 GB of CUDA
libraries; the assets don't change.

**Before moving to a new torch build**, try it on the GPU in a throwaway
container, because the prewarm's smoke test runs core on the CPU. Run
`goldilocks serve http` on :18000 with `--gpus all`, the backend and
`GOLDILOCKS_MMACE_DEVICE=cuda`, then `smoke.py` and `rank_smoke.py` against
it.

**Checking that mMACE uses the GPU.** While a ranking runs, `nvidia-smi` lists
a second process next to Ollama's, and
`docker compose logs agent | grep -i mmace` shows no
`GOLDILOCKS_MMACE_DEVICE=cuda, but ..., so mMACE runs on the CPU` warning.

**MLIP Playground** runs on the GPU within a budget, set in
`docker-compose.yml`:

| Setting | Value | What it does |
|---|---|---|
| `GOLDILOCKS_AGENT_MLIP_ENABLED` | `1` | Turns MLIP Playground on. |
| `GOLDILOCKS_AGENT_MLIP_DEVICE` | `cuda` | Runs its calculations on the GPU. |
| `GOLDILOCKS_AGENT_MLIP_GPU_POOL_GB` | `27` | The GPU memory its calculations and waiting workers may hold together. |
| `GOLDILOCKS_AGENT_MLIP_MAX_JOBS` | `8` | Calculations at once. |
| `GOLDILOCKS_AGENT_MLIP_STANDBYS` | `2` | Workers waiting with the MACE model loaded. |

- Each calculation reserves GPU memory for its structure and is capped there.
  One that doesn't fit under the pool and the job limit waits up to a minute,
  then gets HTTP 429. Structures are limited to 500 atoms.
- The website refuses MLIP runs without `cuda` and a pool.
- The pool is what Ollama and core leave, less a 2 GiB margin. Measure again
  ([how](RECORDS.md#mlip-playgrounds-gpu-budget)) after changing the MACE
  model, janus-core, torch or Ollama's model.
- Its environment is in the volume `stfc-cloud_mlip_cli_venv`; the MACE model
  is in `stfc-cloud_goldilocks_home`.

**Installing MLIP's environment**, the first time and whenever
`mlip-cli/uv.lock` changes. The server installs it at startup, but from inside
the container, where long downloads get reset
([Prerequisites](#prerequisites-on-the-vm)). So install it on the host network
first, with the image about to go live, before redeploying:

```bash
cd ~/goldilocks-agent && git pull --ff-only && cd deploy/stfc-cloud
docker compose pull agent
IMG=$(docker compose config --format json | python3 -c 'import json, sys; print(json.load(sys.stdin)["services"]["agent"]["image"])')
docker volume create --label com.docker.compose.project=stfc-cloud --label com.docker.compose.volume=mlip_cli_venv stfc-cloud_mlip_cli_venv
docker run --rm --network host -v stfc-cloud_goldilocks_home:/home/goldilocks \
  -v stfc-cloud_mlip_cli_venv:/app/mlip-cli/.venv \
  $IMG uv run --no-sync python -c 'import asyncio; from goldilocks_agent.tools.mlip_playground.environment import install; asyncio.run(install())'
```

It installs `mlip-cli/` from its lockfile into the volume, and the MACE model
into the home volume; packages already in uv's cache aren't downloaded again.
Then [redeploy](#redeploying), and check:

- `docker compose logs agent | grep "MLIP Playground environment ready"`
  finds the line;
- `nvidia-smi` lists the two standby workers, about 0.6 GB each;
- `python3 mlip_smoke.py http://127.0.0.1:8080 --burst 25` ends with
  `MLIP SMOKE OK`. It replays the 2026-10-09 incident: 25 calculations at
  the size limit at once, each answered 200 or 429, never a 5xx. While it
  runs, `nvidia-smi` stays under 80 GB, `docker stats` keeps the agent under
  its 32 GB limit, and chat keeps answering.

## Ollama

The `ollama` service runs the chat model, qwen3.8 27B, pinned in the agent's
`GOLDILOCKS_AGENT_MODEL`.

- `OLLAMA_KEEP_ALIVE: "-1"` keeps the model loaded.
- `OLLAMA_NUM_PARALLEL: "4"` and `OLLAMA_CONTEXT_LENGTH: "65536"` serve four
  chats at once instead of queuing them. The four 65536-token KV caches cost
  what one 262144-token slot did, about 16 GB. This needs Ollama 0.40 or
  newer; 0.34 ignored it
  ([measurements](RECORDS.md#ollama-parallel-slots)).

The image is `ollama/ollama:latest`, so a `docker compose pull ollama` can
bring a different version. Measure again after each pull.

**Roll back to one slot.** Delete `OLLAMA_NUM_PARALLEL` and
`OLLAMA_CONTEXT_LENGTH`, and run `docker compose up -d --no-deps ollama`. That restores one slot with the
model's full context.

The `vllm` service, behind its compose profile, is a parked alternative:
[RECORDS.md](RECORDS.md#vllm-trial-parked).

## Memory limit

The `agent` service runs with `mem_limit: 32g` and `memswap_limit: 32g`:
no swap past the limit.

- **Why a limit.** goldilocks-core's mMACE processes and MLIP Playground's
  workers (1.6–1.9 GB each) run in the agent container, and the is_magnetic
  worker's memory grows with the structure.
  Without a container limit, a large upload could push the VM into a global
  OOM kill, which can take Ollama, and chat with it, down for everyone. Under
  the limit, the kernel kills the largest process inside this container
  instead, and logs `Memory cgroup out of memory`.
- **What happens at the limit.** For an oversized structure the largest
  process is the mMACE worker. Core fails that request with `WorkerDied` and
  starts a new worker on the next call. The agent server and core's main
  process stay up, and Ollama keeps running in its own container.
- **Why 32 GB:** [RECORDS.md](RECORDS.md#memory-limit).

Before relying on the kill, try it once with an oversized structure: that
request should fail, the next `/explain` should succeed, chat should keep
working, and `docker compose logs agent` or `dmesg` should show the cgroup
OOM kill.
