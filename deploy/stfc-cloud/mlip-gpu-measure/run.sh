# Runs inside a throwaway container from the live agent image, with the GPU,
# the host network and the goldilocks_home volume (RECORDS.md "MLIP
# Playground's GPU budget"). Writes JSON lines to /measure/out; the host's gpu_sampler.sh records
# the GPU memory, and summarize.py puts the two together.
set -eu
M=/measure
echo "== mlip-cli's environment, from its lockfile"
uv sync --locked --project $M/mlip-cli
echo "== the MACE model"
uv run --no-sync --project $M/mlip-cli python $M/mlip-cli/download_model.py small
echo "== MLIP workers on the GPU (a few minutes)"
$M/mlip-cli/.venv/bin/python $M/tools/measure_mlip.py $M/mlip-cli/worker.py > $M/out/mlip.jsonl
echo "== a throwaway goldilocks-core on :18000, mMACE on the GPU"
REQ=$(/app/.venv/bin/python -c 'from goldilocks_agent.core_server import CORE_PYPI_REQUIREMENT as r; print(r)')
uvx --from "$REQ" goldilocks serve http --host 127.0.0.1 --port 18000 > $M/out/core.log 2>&1 &
pid=$!
ok=0
for i in $(seq 1 180); do
    if curl -sf -m 2 http://127.0.0.1:18000/health >/dev/null; then ok=1; break; fi
    sleep 1
done
[ "$ok" = 1 ] || { echo "core did not answer on :18000"; kill "$pid"; exit 1; }
echo "== goldilocks-core: /explain and a ranking on 200 atoms (up to 20 minutes)"
python3 -I $M/tools/measure_core.py http://127.0.0.1:18000 > $M/out/core.jsonl
kill "$pid"
echo "== MEASURE DONE"
