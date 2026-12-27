#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "$0")/lifecycle.sh"

model=auto
noninteractive=0
with_godot=0
while (($#)); do
    case "$1" in
        --non-interactive) noninteractive=1; shift ;;
        --no-model) model=none; shift ;;
        --with-godot) with_godot=1; shift ;;
        --model) (($# >= 2)) || die '--model needs a tag'; model="$2"; shift 2 ;;
        -h|--help)
            echo 'Usage: ./install.sh [--no-model | --model MODEL] [--with-godot]'
            echo 'Installs a private local Ollama runtime and RootWasp user services.'
            exit 0 ;;
        *) die "Unknown option: $1" ;;
    esac
done
if [[ "$model" != auto && "$model" != none ]]; then
    [[ "$model" =~ ^[a-zA-Z0-9_.:/-]{1,160}$ && "$model" != -* && "${model,,}" != *cloud* && "$model" != *://* ]] ||
        die 'Choose a local Ollama model tag.'
fi
check_user
check_unit "$APP_UNIT"
check_unit "$MODEL_UNIT"

# Shared OS prerequisites: install only missing commands using the system manager.
missing=()
for cmd in python3 git curl tar zstd; do
    command -v "$cmd" >/dev/null || missing+=("$cmd")
done
if ! command -v bwrap >/dev/null; then
    if ((noninteractive)); then
        echo "Code sandbox unavailable: run ./install.sh --no-model to install bubblewrap."
    else
        missing+=(bubblewrap)
    fi
fi
ensure_prerequisites() {
    (("${#missing[@]}")) || return 0
    ((noninteractive == 0)) || die "Missing packages: ${missing[*]}. Run ./install.sh in a terminal to install them."
    command -v sudo >/dev/null || die "sudo is required to install missing packages: ${missing[*]}"
    local packages=() c
    if command -v pacman >/dev/null; then
        for c in "${missing[@]}"; do [[ "$c" == python3 ]] && packages+=(python) || packages+=("$c"); done
        sudo pacman -S --needed "${packages[@]}"
    elif command -v apt-get >/dev/null; then
        sudo apt-get update
        sudo apt-get install "${missing[@]}"
    elif command -v dnf >/dev/null; then
        sudo dnf install "${missing[@]}"
    else
        die "Unsupported package manager; install: ${missing[*]}"
    fi
}
ensure_prerequisites
python3 -c 'import sys, sqlite3, ssl; assert sys.version_info >= (3,10), "Python 3.10+ required"' ||
    die 'Python 3.10+ with SQLite and TLS support is required.'
case "$(uname -m)" in
    x86_64) arch=amd64 ;;
    aarch64|arm64) arch=arm64 ;;
    *) die 'Supported architectures: x86_64 and ARM64.' ;;
esac
mkdir -p -- "$STATE" "$APP/data" "$OLLAMA_HOME" "$OLLAMA_MODELS_DIR" "$UNIT_DIR"
chmod 700 "$STATE" "$OLLAMA_HOME" "$OLLAMA_MODELS_DIR"

# A private upstream Ollama distribution; no global installation or shell bootstrap.
# Existing valid runtimes are reused on git pull/reinstall.
tmp=
cleanup() { if [[ -n "$tmp" ]]; then rm -rf -- "$tmp"; fi; }
trap cleanup EXIT
if [[ ! -x "$RUNTIME/bin/ollama" ]]; then
    [[ ! -e "$RUNTIME" ]] || die "Incomplete runtime: remove via ./uninstall.sh, then reinstall."
    tmp="$(mktemp -d "$STATE/download.XXXXXXXX")"
    echo 'Downloading the local Ollama runtime from ollama.com (may take several minutes)...'
    curl --fail --location --show-error --proto '=https' --proto-redir '=https' --retry 2 \
        "https://ollama.com/download/ollama-linux-$arch.tar.zst" -o "$tmp/ollama.tar.zst"
    mkdir "$tmp/unpacked"
    tar --zstd -xf "$tmp/ollama.tar.zst" --no-same-owner --no-same-permissions -C "$tmp/unpacked"
    [[ -x "$tmp/unpacked/bin/ollama" ]] || die 'Ollama archive layout is unexpected.'
    mv -- "$tmp/unpacked" "$RUNTIME"
    cleanup; tmp=
fi

# Optional private Godot 4 editor for game projects; no system-wide writes.
if ((with_godot)) && [[ ! -x "$STATE/godot/godot" ]]; then
    [[ "$arch" == amd64 ]] || die 'Private Godot download is currently x86_64 only; install Godot 4 from your distribution instead.'
    [[ ! -e "$STATE/godot" && ! -L "$STATE/godot" ]] || die 'Incomplete Godot directory; inspect it before reinstalling.'
    tmp="$(mktemp -d "$STATE/godot-download.XXXXXXXX")"
    asset=Godot_v4.5.1-stable_linux.x86_64.zip
    echo 'Downloading pinned Godot 4.5.1 editor (no export templates)...'
    curl --fail --location --show-error --proto '=https' --proto-redir '=https' --retry 2 \
        "https://github.com/godotengine/godot-builds/releases/download/4.5.1-stable/$asset" -o "$tmp/editor.zip"
    python3 - "$tmp" <<'PYGODOT'
import hashlib, pathlib, sys, zipfile
root=pathlib.Path(sys.argv[1]);archive=root/"editor.zip"
with archive.open("rb") as f: digest=hashlib.file_digest(f,"sha256").hexdigest() if hasattr(hashlib,"file_digest") else hashlib.sha256(f.read()).hexdigest()
if digest!="02ec53d1cc7dbb9cc6355393c61b9ab43d1244751a124f10248a4802830788cd":
    raise SystemExit("Godot checksum mismatch; refusing to install")
(root/"godot").mkdir()
with zipfile.ZipFile(archive) as z, z.open("Godot_v4.5.1-stable_linux.x86_64") as src, (root/"godot/godot").open("wb") as out:
    import shutil
    shutil.copyfileobj(src,out)
(root/"godot/godot").chmod(0o755)
PYGODOT
    mv -- "$tmp/godot" "$STATE/godot"
    cleanup;tmp=
fi

# Avoid reusing an unrelated HTTP server or modifying a user's existing Ollama.
# Previously installed services from this checkout can legitimately occupy the ports.
check_port() {
    local port="$1" unit="$2"
    if systemctl --user is-active --quiet "$unit"; then return 0; fi
    python3 - "$port" <<'PY'
import socket, sys
with socket.socket() as s:
    s.bind(("127.0.0.1", int(sys.argv[1])))
PY
}
check_port "$MODEL_PORT" "$MODEL_UNIT" || die "Port $MODEL_PORT is already in use."
check_port "$APP_PORT" "$APP_UNIT" || die "Port $APP_PORT is already in use."

cat > "$UNIT_DIR/$MODEL_UNIT" <<UNIT
[Unit]
Description=RootWasp private Ollama
PartOf=$APP_UNIT

[Service]
Type=simple
WorkingDirectory=$APP
ExecStart="$RUNTIME/bin/ollama" serve
Environment="HOME=$OLLAMA_HOME"
Environment="OLLAMA_MODELS=$OLLAMA_MODELS_DIR"
Environment="OLLAMA_HOST=127.0.0.1:$MODEL_PORT"
Environment=OLLAMA_NO_CLOUD=1
Environment=OLLAMA_NUM_PARALLEL=1
Environment=OLLAMA_MAX_LOADED_MODELS=1
Environment=OLLAMA_FLASH_ATTENTION=1
Environment=OLLAMA_KV_CACHE_TYPE=q8_0
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
UNIT

PY="$(command -v python3)"
cat > "$UNIT_DIR/$APP_UNIT" <<UNIT
[Unit]
Description=RootWasp local server
Requires=$MODEL_UNIT
After=$MODEL_UNIT

[Service]
Type=simple
WorkingDirectory=$APP
ExecStart="$PY" "$APP/server.py"
Environment=STUDIO_PORT=$APP_PORT
Environment=STUDIO_OLLAMA_PORT=$MODEL_PORT
Environment="STUDIO_DATA=$APP/data"
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
UNIT
systemctl --user daemon-reload
systemctl --user enable "$APP_UNIT"
if ! systemctl --user restart "$APP_UNIT"; then
    systemctl --user status "$APP_UNIT" "$MODEL_UNIT" --no-pager >&2 || true
    die "Service startup failed. Existing Ollama runtime and data are preserved."
fi
# Restarting the app propagates to the private Ollama via PartOf=.
systemctl --user is-active --quiet "$APP_UNIT" || die 'RootWasp service failed to start.'
ready=0
for ((i=0;i<60;i++)); do
    if curl --noproxy '*' -fsS --max-time 2 "http://127.0.0.1:$MODEL_PORT/api/version" >/dev/null 2>&1; then ready=1; break; fi
    sleep 1
done
((ready)) && systemctl --user is-active --quiet "$MODEL_UNIT" ||
    die "Private Ollama failed to start. See: journalctl --user -u $MODEL_UNIT -n 50"
ready=0
for ((i=0;i<30;i++)); do
    if curl --noproxy '*' -fsS --max-time 2 "http://127.0.0.1:$APP_PORT/" >/dev/null 2>&1; then ready=1; break; fi
    sleep 1
done
((ready)) || die "RootWasp is not responding. See: journalctl --user -u $APP_UNIT -n 50"

# On first installation choose a modest model; never add a default model over an
# existing collection. Explicit --model can add a model, and --no-model skips.
if [[ "$model" == auto ]]; then
    if [[ -d "$OLLAMA_MODELS_DIR/manifests" ]] && find "$OLLAMA_MODELS_DIR/manifests" -type f -print -quit | grep -q .; then
        model=none
    else
        vram=0
        if command -v nvidia-smi >/dev/null; then
            vram="$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>/dev/null | awk '$1+0>v{v=$1+0} END{print v+0}' || echo 0)"
            [[ "$vram" =~ ^[0-9]+$ ]] || vram=0
        fi
        ram="$(awk '/MemTotal:/{print $2; exit}' /proc/meminfo)"
        if ((vram >= 12000)); then model=qwen3.5:9b-q4_K_M
        elif ((vram >= 6000 || ram >= 12582912)); then model=qwen3:4b
        elif ((ram >= 6291456)); then model=qwen3:1.7b
        else
            model=none
            echo 'Low RAM detected: choose a small model manually from the UI.'
        fi
    fi
fi
echo "RootWasp: http://127.0.0.1:$APP_PORT"
if [[ "$model" != none ]]; then
    echo "Downloading starter model: $model (may require several GB and internet)..."
    if ! HOME="$OLLAMA_HOME" OLLAMA_HOST="127.0.0.1:$MODEL_PORT" OLLAMA_NO_CLOUD=1 \
        "$RUNTIME/bin/ollama" pull "$model"; then
        die 'RootWasp is running, but model download failed. Retry with ./install.sh --model MODEL or use the UI.'
    fi
fi
echo 'Done. Remove services and private runtime with ./uninstall.sh.'
