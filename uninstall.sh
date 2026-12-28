#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "$0")/lifecycle.sh"

purge=0
purge_models=0
yes=0
while (($#)); do
    case "$1" in
        --purge) purge=1; shift ;;
        --purge-models) purge_models=1; shift ;;
        --yes) yes=1; shift ;;
        -h|--help)
            echo 'Usage: ./uninstall.sh [--purge | --purge-models] [--yes]'
            echo 'Default: remove services and private runtime; retain local data and models.'
            echo '--purge: permanently delete all local projects, clones, tasks and models.'
            echo '--purge-models: delete private model files and Ollama home, keep project data.'
            exit 0 ;;
        *) die "Unknown option: $1" ;;
    esac
done
check_user
if systemctl --user is-active --quiet root-wasp-update.service; then die "Wait for the running update to finish."; fi
check_unit "$APP_UNIT"
check_unit "$MODEL_UNIT"
if ((purge || purge_models)); then
    if ((purge)); then
        echo "This will permanently delete ALL data in $APP/data (even uncommitted changes to managed repositories)."
    else
        echo "This will permanently delete RootWasp's private Ollama and image models and Ollama home."
    fi
    if ((!yes)); then
        read -r -p "Type DELETE to confirm: " answer || die 'Cancelled.'
        [[ "$answer" == DELETE ]] || die 'Cancelled.'
    fi
fi
for unit in "$APP_UNIT" "$MODEL_UNIT"; do
    if [[ -f "$UNIT_DIR/$unit" ]]; then
        systemctl --user disable --now "$unit"
        rm -- "$UNIT_DIR/$unit"
    fi
done
systemctl --user daemon-reload
rm -rf -- "$STATE"
if ((purge)); then
    rm -rf -- "$APP/data"
elif ((purge_models)); then
    rm -rf -- "$OLLAMA_MODELS_DIR" "$OLLAMA_HOME" "$APP/data/comfyui-models" "$APP/data/image-models"
fi
echo 'RootWasp services and private runtime removed.'
if ((!purge)); then echo "Project data retained: $APP/data"; fi
echo 'The Git checkout, shared system packages and other Ollama installations were not removed.'
