"""Export the UDDD checkpoint to ONNX for the browser demo.

The site runs the model in the browser, so it needs the same weights the demo video was
rendered with, in a format ONNX Runtime Web can load. One file, static 640x640 input,
single output tensor of shape (1, 4 + classes, 8400) - the standard YOLO detection head.

Usage
-----
    python scripts/uddd_demo/export_onnx.py --weights runs/uddd/weights/best.pt \
        --out site/assets/models/uddd_yolov8s.onnx

Prints the output path, the file size and the class order, so the site agent can wire it
without guessing either.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import onnx
import cv2
from ultralytics import YOLO


def main() -> int:
    repo = Path(__file__).resolve().parents[2]
    ap = argparse.ArgumentParser(description="Export a YOLO checkpoint to ONNX")
    ap.add_argument("--weights", required=True)
    ap.add_argument("--out", default=str(repo / "site" / "assets" / "models" / "uddd_yolov8s.onnx"))
    ap.add_argument("--imgsz", type=int, default=640)
    ap.add_argument("--opset", type=int, default=12)
    ap.add_argument("--no-simplify", action="store_true", help="skip onnxslim graph simplification")
    ap.add_argument("--verify-frame", default=None,
                    help="an image to run through both the checkpoint and the ONNX, to show they agree")
    args = ap.parse_args()

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    model = YOLO(args.weights)
    exported = model.export(
        format="onnx",
        imgsz=args.imgsz,
        opset=args.opset,
        simplify=not args.no_simplify,
        dynamic=False,
        half=False,
    )
    produced = Path(str(exported))
    if produced.resolve() != out_path.resolve():
        out_path.write_bytes(produced.read_bytes())

    # Read the graph back rather than trusting the exporter's summary.
    graph = onnx.load(str(out_path))
    onnx.checker.check_model(graph)
    inputs = [{"name": i.name, "shape": [d.dim_value or d.dim_param for d in i.type.tensor_type.shape.dim]}
              for i in graph.graph.input]
    outputs = [{"name": o.name, "shape": [d.dim_value or d.dim_param for d in o.type.tensor_type.shape.dim]}
               for o in graph.graph.output]

    info = {
        "onnx": str(out_path),
        "megabytes": round(out_path.stat().st_size / 1e6, 1),
        "imgsz": args.imgsz,
        "opset": args.opset,
        "inputs": inputs,
        "outputs": outputs,
        "class_names": {int(k): v for k, v in model.names.items()},
        "source_weights": str(args.weights),
        "licence": "AGPL-3.0 (derived from the AGPL-3.0 yolo8s drowning checkpoint)",
    }
    info["bytes"] = out_path.stat().st_size

    if args.verify_frame:
        # The point of the export is that the browser runs the model that works, so the
        # check is that the graph answers the same as the checkpoint on a real frame.
        import numpy as np

        frame = cv2.imread(args.verify_frame)
        if frame is None:
            raise SystemExit(f"could not read {args.verify_frame}")
        pt_result = YOLO(args.weights).predict(frame, imgsz=args.imgsz, conf=0.25, verbose=False)[0]
        onnx_result = YOLO(str(out_path), task="detect").predict(
            frame, imgsz=args.imgsz, conf=0.25, verbose=False)[0]

        def rows(result):
            if result.boxes is None or len(result.boxes) == 0:
                return []
            return [[round(float(v), 2) for v in box] for box in result.boxes.xyxy.cpu().numpy()]

        pt_boxes, onnx_boxes = rows(pt_result), rows(onnx_result)
        pt_cls = [int(c) for c in pt_result.boxes.cls.cpu().numpy()] if pt_result.boxes is not None and len(pt_result.boxes) else []
        onnx_cls = [int(c) for c in onnx_result.boxes.cls.cpu().numpy()] if onnx_result.boxes is not None and len(onnx_result.boxes) else []
        delta = None
        if pt_boxes and onnx_boxes and len(pt_boxes) == len(onnx_boxes):
            delta = float(np.abs(np.array(pt_boxes) - np.array(onnx_boxes)).max())
        info["verify"] = {
            "frame": args.verify_frame,
            "pt_boxes": pt_boxes,
            "pt_classes": pt_cls,
            "onnx_boxes": onnx_boxes,
            "onnx_classes": onnx_cls,
            "max_box_coordinate_delta_px": delta,
            # Two graphs of the same weights disagree by a pixel or two on a real frame;
            # what matters is the same boxes and the same classes, not bit equality.
            "same_classes": pt_cls == onnx_cls and len(pt_boxes) == len(onnx_boxes),
            "same_boxes_within_2px": delta is not None and delta <= 2.0,
        }

    print(json.dumps(info, indent=2))
    out_path.with_suffix(".json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
