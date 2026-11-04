#!/usr/bin/env bash
# Install the exact Linux amd64 acceptance tools; PostgreSQL/Mosquitto are OS packages.
set -euo pipefail
destination="${1:-/tmp/blackstart-observability}"
python - "$destination" <<'PY'
import hashlib
import pathlib
import shutil
import sys
import tarfile
import urllib.request

destination = pathlib.Path(sys.argv[1]).resolve()
destination.mkdir(parents=True, exist_ok=True)
releases = [
    (
        "grafana",
        "https://dl.grafana.com/grafana/release/13.3.0/grafana_13.3.0_40412481033_linux_amd64.tar.gz",
        "cec8f98cc59bc1a1945833b652371a073be678c5c159a9b1695ad63c04fae5a7",
    ),
    (
        "prometheus",
        "https://github.com/prometheus/prometheus/releases/download/v3.13.5/prometheus-3.13.5.linux-amd64.tar.gz",
        "0388822ace519c5a3a8ef556a541ce1b536e21d872f82deded465bd27a5a0699",
    ),
]
for name, url, expected in releases:
    archive = destination / (name + ".tar.gz")
    if not archive.exists() or hashlib.file_digest(archive.open("rb"), "sha256").hexdigest() != expected:
        with urllib.request.urlopen(url, timeout=120) as response, archive.open("wb") as output:
            shutil.copyfileobj(response, output)
    with archive.open("rb") as source:
        actual = hashlib.file_digest(source, "sha256").hexdigest()
    if actual != expected:
        raise SystemExit(f"SHA256 mismatch for {name}: {actual}")
    with tarfile.open(archive) as source:
        top = source.getnames()[0].split("/")[0]
        source.extractall(destination, filter="data")
    target = destination / name
    if target.is_symlink():
        target.unlink()
    if not target.exists():
        target.symlink_to(top, target_is_directory=True)
    print(f"Verified {name}: {target}")
PY
printf 'Set BLACKSTART_GRAFANA_BIN=%s/grafana/bin/grafana\n' "$destination"
printf 'Set BLACKSTART_GRAFANA_HOME=%s/grafana\n' "$destination"
printf 'Set BLACKSTART_PROMETHEUS_BIN=%s/prometheus/prometheus\n' "$destination"
