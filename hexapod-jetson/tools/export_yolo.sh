#!/bin/bash
# Génère le moteur TensorRT YOLOv8n utilisé par la détection embarquée.
#
# _Dernière mise à jour : 2026-08-16_
#
# POURQUOI CE SCRIPT
#   Un fichier .engine TensorRT n'est PAS portable : il est compilé pour un GPU
#   et une version de TensorRT donnés. Il n'est donc pas versionné (cf.
#   .gitignore) et doit être régénéré sur chaque machine — d'où ce script.
#
# CHAÎNE
#   yolov8n.pt  --(ultralytics)-->  yolov8n.onnx  --(trtexec --fp16)-->  .engine
#
#   L'export ONNX exige ultralytics + torch (~5 Go). Pour ne pas alourdir le
#   Python système (qui fait tourner la GUI) ni risquer de le casser (Ubuntu
#   24.04 le protège, PEP 668), tout ça vit dans une venv DÉDIÉE À L'EXPORT.
#   À l'exécution, la GUI n'a besoin ni d'ultralytics ni de torch : seulement
#   de TensorRT + numpy + cv2. La venv peut être supprimée après coup.
#
# USAGE
#   ./tools/export_yolo.sh            # yolo11s (défaut retenu), 640x640, FP16
#   MODEL=yolov8s IMGSZ=480 ./tools/export_yolo.sh

set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODELS_DIR="$PROJECT_DIR/models"
VENV="${VENV:-$HOME/.venvs/yolo-export}"
MODEL="${MODEL:-yolo11s}"
IMGSZ="${IMGSZ:-640}"
TRTEXEC="${TRTEXEC:-/usr/src/tensorrt/bin/trtexec}"

mkdir -p "$MODELS_DIR"

if [[ ! -x "$VENV/bin/python" ]]; then
    echo "ERREUR : venv d'export absente ($VENV)."
    echo "  python3 -m venv $VENV"
    echo "  curl -sS https://bootstrap.pypa.io/get-pip.py | $VENV/bin/python -"
    echo "  $VENV/bin/pip install ultralytics onnx onnxslim"
    exit 1
fi

echo ">>> [1/2] Export ONNX ($MODEL, imgsz=$IMGSZ)..."
cd "$MODELS_DIR"
# opset 12 : bien supporté par TensorRT 10. simplify=True nettoie le graphe
# (onnxslim), ce qui évite des couches parasites côté TensorRT.
"$VENV/bin/python" - <<EOF
from ultralytics import YOLO
YOLO("${MODEL}.pt").export(format="onnx", imgsz=${IMGSZ}, opset=12, simplify=True)
EOF

ONNX="$MODELS_DIR/${MODEL}.onnx"
ENGINE="$MODELS_DIR/${MODEL}_fp16.engine"
[[ -f "$ONNX" ]] || { echo "ERREUR : $ONNX non généré"; exit 1; }

echo ">>> [2/2] Compilation du moteur TensorRT FP16..."
# FP16 : ~2x plus rapide que FP32 sur l'Ampere de l'Orin, perte de précision
# négligeable pour de la détection.
"$TRTEXEC" --onnx="$ONNX" --saveEngine="$ENGINE" --fp16 >/dev/null 2>&1 \
    || { echo "ERREUR : trtexec a échoué (relancer sans '>/dev/null' pour le détail)"; exit 1; }

echo ""
echo "OK :"
ls -lh "$ONNX" "$ENGINE"
