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
docker build --tag "$candidate" .
docker run --rm --network none --memory 256m --memory-swap 384m --cpus 0.75 \
  --read-only --tmpfs /tmp:rw,noexec,nosuid,size=32m --cap-drop ALL --security-opt no-new-privileges \
  --entrypoint python "$candidate" -m unittest discover -s tests -v
rollback() {
  rc=$?
  trap - EXIT
  if (( rc != 0 )); then
    if [[ "$(docker inspect -f '{{index .Config.Labels "mrh.release"}}' "$name" 2>/dev/null || true)" == "$release" ]]; then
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
for i in {1..30}; do
  if [[ "$(docker inspect -f '{{.State.Health.Status}}' "$name")" == healthy ]]; then break; fi
  sleep 3
done
test "$(docker inspect -f '{{.State.Health.Status}}' "$name")" = healthy
python3 - "$port" <<'PY'
import json, sys, urllib.request
base = "http://127.0.0.1:" + sys.argv[1]
with urllib.request.urlopen(base+"/health",timeout=10) as r:
    assert json.load(r)["status"]=="healthy"
with urllib.request.urlopen(base+"/",timeout=10) as r:
    assert b"Data Cleaner" in r.read()
req=urllib.request.Request(base+"/api/preview?format=csv",data=b"name\nAlice\n",headers={"Content-Type":"application/octet-stream"},method="POST")
with urllib.request.urlopen(req,timeout=10) as r:
    assert json.load(r)["preview"]==[["Alice"]]
print("Live HTTP smoke test passed.")
PY
docker tag "$candidate" mrh-data-cleaner:latest
trap - EXIT
if docker container inspect "$previous" >/dev/null 2>&1; then docker rm "$previous"; fi
docker image rm "$candidate"
echo "Data Cleaner healthy on 127.0.0.1:$port"
