#!/usr/bin/env bash
set -euo pipefail

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
python=${PYTHON_BIN:-python3}
"$python" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else "Ubuntu 20.04 自带的 Python 3.8 不能安装当前视觉依赖，请通过 PYTHON_BIN 指定 Python 3.10 或更新版本。")'
"$python" -m venv "$root/.venv-rk3568"
pip_args=(--only-binary=:all:)
if [[ -n ${WHEELHOUSE:-} ]]; then
    pip_args+=(--no-index --find-links "$WHEELHOUSE")
fi
"$root/.venv-rk3568/bin/python" -m pip install "${pip_args[@]}" -r "$root/rk3568/requirements.txt"
"$root/.venv-rk3568/bin/python" -c 'import cv2, mediapipe, serial; print("OpenCV", cv2.__version__, "MediaPipe", mediapipe.__version__)'
