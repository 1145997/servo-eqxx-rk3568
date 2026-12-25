#!/usr/bin/env bash
set -euo pipefail

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
python="$root/.venv-rk3568/bin/python"
if [[ ! -x "$python" ]]; then
    printf '%s\n' '请先执行 bash rk3568/setup.sh' >&2
    exit 1
fi

camera=${CAMERA_DEVICE:-}
if [[ -z "$camera" ]]; then
    for candidate in /dev/v4l/by-id/*-video-index0 /dev/video*; do
        [[ -e "$candidate" ]] || continue
        props=$(udevadm info --query=property --name "$candidate" 2>/dev/null || true)
        if [[ $props == *ID_VENDOR_ID=1bcf* && $props == *ID_MODEL_ID=0b09* && $props == *:capture:* ]]; then
            camera=$candidate
            break
        fi
    done
fi
camera=${camera:-/dev/video0}

exec "$python" "$root/tools/servo2040_web.py" \
    --host "${BIND_HOST:-0.0.0.0}" --port "${WEB_PORT:-8765}" \
    --camera "$camera" --camera-width 640 --camera-height 480 --camera-fps 30 \
    --draft "${SERVO_DRAFT:-$root/build/servo-calibration-draft.json}" \
    --follow-settings "${FOLLOW_SETTINGS:-$root/build/vision-rules-follow.json}" "$@"
