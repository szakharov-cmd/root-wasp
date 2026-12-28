#!/usr/bin/env bash
# Shared paths and ownership checks for the Linux installer and uninstaller.
APP="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
STATE="$APP/.rootwasp"
RUNTIME="$STATE/runtime"
OLLAMA_HOME="$APP/data/ollama-home"
OLLAMA_MODELS_DIR="$APP/data/models"
APP_UNIT=root-wasp.service
MODEL_UNIT=root-wasp-ollama.service
MODEL_PORT=11435
APP_PORT=3000

die() { printf 'RootWasp: %s\n' "$*" >&2; exit 1; }

check_user() {
    [[ "$EUID" != 0 ]] || die 'Run as your regular user, without sudo. The installer uses sudo only for missing system packages.'
    [[ "$(uname -s)" == Linux ]] || die 'This installer supports Linux.'
    # Unit directives interpolate paths. Refuse ambiguous characters rather than
    # producing an unsafe systemd configuration.
    case "$APP$UNIT_DIR" in *\"*|*%*|*\\*|*\$*|*$'\n'*|*$'\r'*|*$'\t'*) die 'Use a simpler checkout/configuration path.';; esac
    [[ "$UNIT_DIR" == /* ]] || die 'XDG_CONFIG_HOME must be absolute.'
    for p in "$STATE" "$RUNTIME" "$APP/data" "$OLLAMA_HOME" "$OLLAMA_MODELS_DIR" "$APP/data/comfyui-models" "$APP/data/image-models"; do
        [[ ! -L "$p" ]] || die "Refusing to manage symlink: $p"
    done
    command -v systemctl >/dev/null && systemctl --user show-environment >/dev/null 2>&1 ||
        die 'A working systemd user session is required. Run from your normal Linux desktop session.'
}

check_unit() {
    local unit="$1" file="$UNIT_DIR/$1" fragment
    fragment="$(systemctl --user show -p FragmentPath --value "$unit" 2>/dev/null || true)"
    if [[ -n "$fragment" && "$fragment" != "$file" ]]; then
        die "$unit is installed elsewhere ($fragment); it will not be modified."
    fi
    if [[ ! -e "$file" && ! -L "$file" ]] && systemctl --user is-active --quiet "$unit"; then
        die "$unit is already active without an owned unit file."
    fi
    if [[ -e "$file" || -L "$file" ]]; then
        # Accept the previous quoted directive for recovery from v1's invalid
        # unit file, as well as the correct systemd absolute-path syntax.
        [[ -f "$file" && ! -L "$file" ]] &&
            { grep -Fxq "WorkingDirectory=$APP" "$file" || grep -Fxq "WorkingDirectory=\"$APP\"" "$file"; } ||
            die "$unit does not belong to this checkout; it will not be modified."
    fi
}

