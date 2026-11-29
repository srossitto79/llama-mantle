#!/bin/bash
set -euo pipefail
# Strata's reasoning-loop recovery is off by default. Seed "recover" into the
# run config in strata-data, keeping any value already there. Sampling is not
# seeded: since 0.2.23 the server applies the model card's own sampling per
# mode, and a `sampling` block here would replace it with thinking-mode values. Strata rewrites the run config
# when its settings change (e.g. GPU), so run this again after that.
# Needs no GPU and can run while Strata is stopped.
# Usage: seed-run-config.sh [volume ...]   (default: strata-data; also strata-hy4-flash after its first start)
for volume in "${@:-strata-data}"; do
echo "== $volume"
docker run --rm -i -v "$volume":/data \
    --entrypoint /opt/strata/terminal/python/bin/python3 \
    "${STRATA_IMAGE:-ghcr.io/niko1221/strata:0.2.23-cuda13}" - <<'PYEOF'
import json
import pathlib

configs = sorted(pathlib.Path("/data/install").glob("strata-*.json"))
if not configs:
    raise SystemExit("No run config in strata-data yet; start Strata once first.")
for path in configs:
    config = json.loads(path.read_text())
    seeded = []
    # Low-bit quants repeat whole reasoning passages more often; "recover"
    # continues with the low-effort instruction once a loop is detected.
    if not config.get("reasoning_loop_recovery"):
        config["reasoning_loop_recovery"] = "recover"
        seeded.append("reasoning_loop_recovery")
    if not seeded:
        print(f"{path.name}: already set, left unchanged")
        continue
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(config, indent=2) + "\n")
    temporary.replace(path)
    print(f"{path.name}: seeded {', '.join(seeded)}")
PYEOF
done
