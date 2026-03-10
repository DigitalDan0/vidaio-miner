#!/usr/bin/env bash
set -euo pipefail

cd /workspace/vidaio-subnet
source venv/bin/activate

EXPECTED_HOTKEY="${EXPECTED_HOTKEY:-5EYzoWuDCtZ95mQbveP36rJW4hSHEB9TSbmehqWmTXbQKLef}"
CHAIN_ENDPOINT="${CHAIN_ENDPOINT:-wss://entrypoint-finney.opentensor.ai:443}"
NETUID="${NETUID:-85}"

PASS=1
ok(){ echo "[PASS] $*"; }
bad(){ echo "[FAIL] $*"; PASS=0; }

echo "== PRE-REGISTER SYSTEM CHECK =="

# 1) OS + Vast mapping
. /etc/os-release
if [[ "${VERSION_ID%%.*}" -ge 24 ]]; then ok "Ubuntu ${VERSION_ID}"; else bad "Need Ubuntu 24.04+, got ${VERSION_ID}"; fi
[[ -n "${PUBLIC_IPADDR:-}" ]] && ok "PUBLIC_IPADDR=${PUBLIC_IPADDR}" || bad "PUBLIC_IPADDR missing"
[[ -n "${VAST_TCP_PORT_8384:-}" ]] && ok "VAST_TCP_PORT_8384=${VAST_TCP_PORT_8384}" || bad "VAST_TCP_PORT_8384 missing"

# 2) required binaries
command -v ffmpeg >/dev/null && ok "ffmpeg present" || bad "ffmpeg missing"
command -v video2x >/dev/null && ok "video2x present" || bad "video2x missing"
if video2x --version >/dev/null 2>&1; then ok "video2x runnable"; else bad "video2x not runnable"; fi
command -v btcli >/dev/null && ok "btcli present" || bad "btcli missing"

# 3) .env + storage vars
if [[ -f .env ]]; then ok ".env exists"; else bad ".env missing"; fi
set -a; source .env 2>/dev/null || true; set +a

for k in BUCKET_TYPE BUCKET_NAME BUCKET_COMPATIBLE_ENDPOINT BUCKET_COMPATIBLE_ACCESS_KEY BUCKET_COMPATIBLE_SECRET_KEY; do
  v="${!k:-}"
  if [[ -z "$v" ]]; then
    bad "$k missing"
  elif [[ "$v" == *"YOUR_"* || "$v" == *__* ]]; then
    bad "$k looks like placeholder"
  else
    ok "$k set"
  fi
done

# 4) redis + local services
if redis-cli -h 127.0.0.1 -p 6379 ping | grep -q PONG; then ok "redis PONG"; else bad "redis not reachable"; fi
curl -fsS http://localhost:29115/docs >/dev/null && ok "upscaler endpoint up" || bad "upscaler endpoint down"
curl -fsS http://localhost:29116/docs >/dev/null && ok "compressor endpoint up" || bad "compressor endpoint down"

# 5) pm2 process states
python - <<'PY' || PASS=0
import json, subprocess, sys
required = {"video-upscaler", "video-compressor", "file-deletion-server"}
j = json.loads(subprocess.check_output(["pm2", "jlist"], text=True))
status = {p["name"]: p.get("pm2_env", {}).get("status") for p in j}
bad = [n for n in required if status.get(n) != "online"]
if bad:
    print("[FAIL] PM2 offline/missing:", ", ".join(bad))
    sys.exit(1)
print("[PASS] PM2 required services online")
PY

# 6) storage + redis scheduling functional probe
python - <<'PY' || PASS=0
import asyncio, uuid, sys
from vidaio_subnet_core.utilities.storage_client import storage_client
from services.miner_utilities.redis_utils import schedule_file_deletion

async def run():
    p="/tmp/pre_register_probe.txt"
    open(p,"w").write("ok")
    key=f"pre-reg-{uuid.uuid4()}.txt"
    await storage_client.upload_file(key, p)
    url = await storage_client.get_presigned_url(key)
    if not url:
        print("[FAIL] storage presigned url empty")
        sys.exit(1)
    if not schedule_file_deletion(key):
        print("[FAIL] redis schedule_file_deletion failed")
        sys.exit(1)
    print("[PASS] storage upload+presign+schedule OK")

asyncio.run(run())
PY

# 7) wallet/hotkey local + on-chain registration status
if btcli wallet list --wallet.name default 2>/dev/null | grep -q "$EXPECTED_HOTKEY"; then
  ok "local hotkey matches expected"
else
  bad "expected hotkey not found locally"
fi

python - <<PY || PASS=0
import bittensor as bt
HK="$EXPECTED_HOTKEY"
NETUID=int("$NETUID")
m=bt.Metagraph(netuid=NETUID, network="finney")
m.sync()
if HK in m.hotkeys:
    uid=m.hotkeys.index(HK)
    print(f"[INFO] already registered at UID {uid} (do NOT register again)")
else:
    print("[INFO] not registered (safe to register)")
PY

echo
if [[ "$PASS" -eq 1 ]]; then
  echo "GO: all pre-register checks passed."
  exit 0
else
  echo "NO-GO: fix failures before paying registration."
  exit 1
fi
