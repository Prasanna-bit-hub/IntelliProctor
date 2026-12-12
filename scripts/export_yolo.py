"""Export the YOLOv8n weights to the ONNX model the browser runs.

    pip install -r requirements-ml.txt
    python scripts/export_yolo.py

Writes intelliproctor/static/models/yolov8n-320.onnx (input 1x3x320x320, output 1x84x2100:
cx, cy, w, h + 80 COCO class scores per anchor; NMS happens in the browser).
"""

import shutil
from pathlib import Path

from ultralytics import YOLO

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "models" / "yolov8n.pt"
TARGET = ROOT / "intelliproctor" / "static" / "models" / "yolov8n-320.onnx"


def main() -> None:
    exported = YOLO(str(SOURCE)).export(format="onnx", imgsz=320, opset=17, simplify=True,
                                        dynamic=False)
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(exported, TARGET)
    print(f"wrote {TARGET} ({TARGET.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
