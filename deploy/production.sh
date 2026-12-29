#!/usr/bin/env bash
set -Eeuo pipefail
name=mrh-data-cleaner
port=1709
release="${GITHUB_RUN_ID:-manual}-${GITHUB_RUN_ATTEMPT:-1}"
candidate="mrh-data-cleaner:candidate-${release}"
previous="mrh-data-cleaner-rollback-${release}"
label=mrh.data-cleaner
cd "$(dirname "$0")/.."
docker info >/dev/null
if docker container inspect "$previous" >/dev/null 2>&1; then
  echo "Rollback container already exists; refusing to modify it."
  exit 1
fi
old_running=false
if docker container inspect "$name" >/dev/null 2>&1; then
  [[ "$(docker inspect -f '{{index .Config.Labels "mrh.app"}}' "$name")" == "$label" ]] || { echo "Container name belongs to another app."; exit 1; }
  old_running="$(docker inspect -f '{{.State.Running}}' "$name")"
fi
if [[ "$old_running" != true ]] && [[ -n "$(ss -ltnH "sport = :$port")" ]]; then
  echo "Port $port is already occupied; no containers changed."
  exit 1
fi
echo "===== Build candidate image ====="
docker build --tag "$candidate" .
echo "===== Test candidate image ====="
docker run --rm --network none --memory 256m --memory-swap 384m --cpus 0.75 \
  --read-only --tmpfs /tmp:rw,noexec,nosuid,size=32m --cap-drop ALL --security-opt no-new-privileges \
  --entrypoint python "$candidate" -m unittest discover -s tests -v
report_failure() {
  echo "===== Data Cleaner candidate state ====="
  docker inspect -f 'status={{.State.Status}} running={{.State.Running}} oom={{.State.OOMKilled}} exit={{.State.ExitCode}} restarts={{.RestartCount}} health={{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$name" 2>/dev/null || true
  echo "===== Data Cleaner health probe history ====="
  docker inspect -f '{{if .State.Health}}{{range .State.Health.Log}}{{.End}} exit={{.ExitCode}} {{.Output}}{{println}}{{end}}{{end}}' "$name" 2>/dev/null || true
  echo "===== Data Cleaner application logs ====="
  docker logs --tail 60 "$name" 2>&1 || true
  echo "===== Data Cleaner resource usage ====="
  docker stats --no-stream --format '{{.Name}} {{.CPUPerc}} {{.MemUsage}}' "$name" 2>/dev/null || true
  free -m || true
}
rollback() {
  rc=$?
  trap - EXIT
  if (( rc != 0 )); then
    if [[ "$(docker inspect -f '{{index .Config.Labels "mrh.release"}}' "$name" 2>/dev/null || true)" == "$release" ]]; then
      report_failure
      docker rm -f "$name" || true
    fi
    if docker container inspect "$previous" >/dev/null 2>&1; then
      docker rename "$previous" "$name"
      if [[ "$old_running" == true ]]; then docker start "$name"; fi
      echo "Previous Data Cleaner restored."
    fi
  fi
  exit "$rc"
}
trap rollback EXIT
echo "===== Replace Data Cleaner container ====="
if docker container inspect "$name" >/dev/null 2>&1; then
  docker rename "$name" "$previous"
  if [[ "$old_running" == true ]]; then docker stop "$previous"; fi
fi
docker run -d --name "$name" --label "mrh.app=$label" --label "mrh.release=$release" \
  --restart unless-stopped --publish "127.0.0.1:$port:8080" \
  --memory 256m --memory-swap 384m --cpus 0.75 --pids-limit 128 \
  --read-only --tmpfs /tmp:rw,noexec,nosuid,size=32m \
  --security-opt no-new-privileges --cap-drop ALL \
  -e NVIDIA_API_KEY -e NVIDIA_MODEL -e NVIDIA_PUBLIC_AI_ENABLED \
  --log-opt max-size=5m --log-opt max-file=2 "$candidate"
# The shared 1 GB VPS can be slow to start Python/pandas under load.
# Allow cold-start time, but stop on a genuinely exited/OOM/restarting container.
deadline=$((SECONDS + 480))
ready=false
while (( SECONDS < deadline )); do
  state="$(docker inspect -f '{{.State.Status}} {{.State.OOMKilled}} {{.RestartCount}} {{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$name")"
  read -r running oom restarts health <<< "$state"
  elapsed=$((480 - deadline + SECONDS))
  echo "Readiness: elapsed=${elapsed}s state=$running oom=$oom restarts=$restarts health=$health"
  if [[ "$running" != running || "$oom" == true || "$restarts" != 0 ]]; then
    echo "Candidate exited, restarted, or was OOM-killed; rolling back."
    exit 1
  fi
  if [[ "$health" == healthy ]]; then ready=true; break; fi
  sleep 10
done
if [[ "$ready" != true ]]; then
  echo "Candidate did not become healthy within the 480-second startup budget."
  exit 1
fi
python3 - "$port" <<'PY'
import json, sys, time, urllib.request
base = "http://127.0.0.1:" + sys.argv[1]
def check():
    with urllib.request.urlopen(base+"/health",timeout=30) as r:
        assert json.load(r)["status"]=="healthy"
    with urllib.request.urlopen(base+"/",timeout=30) as r:
        assert b"Data Cleaner" in r.read()
    req=urllib.request.Request(base+"/api/preview?format=csv",data=b"name\nAlice\n",headers={"Content-Type":"application/octet-stream"},method="POST")
    with urllib.request.urlopen(req,timeout=30) as r:
        assert json.load(r)["preview"]==[["Alice"]]
for attempt in range(1,4):
    try:
        check()
        break
    except Exception as exc:
        print("HTTP smoke attempt {} failed: {}".format(attempt, type(exc).__name__), flush=True)
        if attempt == 3: raise
        time.sleep(5)
print("Live HTTP smoke test passed.")
PY
docker tag "$candidate" mrh-data-cleaner:latest
trap - EXIT
if docker container inspect "$previous" >/dev/null 2>&1; then docker rm "$previous" || echo "Warning: rollback-container cleanup failed."; fi
docker image rm "$candidate" || echo "Warning: candidate-tag cleanup failed."
echo "Data Cleaner healthy on 127.0.0.1:$port"
