#!/bin/sh
# Runs on the VM host (RECORDS.md "MLIP Playground's GPU budget"): every half second, one
# CSV line per GPU process -- epoch time, host pid, process name, GPU memory
# (MiB), host RSS (KiB) -- until killed.
while :; do
    t=$(date +%s.%N)
    nvidia-smi --query-compute-apps=pid,process_name,used_memory \
        --format=csv,noheader,nounits |
    while IFS=, read -r pid name mem; do
        pid=$(echo "$pid" | tr -d ' ')
        rss=$(ps -o rss= -p "$pid" 2>/dev/null | tr -d ' ')
        echo "$t,$pid,$(echo "$name" | tr -d ' '),$(echo "$mem" | tr -d ' '),${rss:-0}"
    done
    sleep 0.5
done
