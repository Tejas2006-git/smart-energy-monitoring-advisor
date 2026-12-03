"""Real-time pretrained YOLO person-detection service for laptop webcam frames."""

import base64
from pathlib import Path
import threading
from typing import Dict, List

import cv2
import numpy as np

import config


class YoloPersonDetector:
    """Thread-safe wrapper around pretrained Ultralytics YOLO (person class only)."""

    def __init__(self, model_name: str = "yolov8n.pt", conf_threshold: float = 0.35) -> None:
        self._model_path = str(config.DATA_DIR / model_name)
        self._model_name = model_name
        self._conf = conf_threshold
        self._lock = threading.Lock()
        self._model = None
        self._load_error: str = ""

    def _ensure_model(self):
        if self._model is not None:
            return self._model
        with self._lock:
            if self._model is not None:
                return self._model
            try:
                from ultralytics import YOLO

                target = self._model_path if Path(self._model_path).exists() else self._model_name
                model = YOLO(target)
                self._model = model
                self._load_error = ""
                return self._model
            except Exception as exc:
                self._load_error = f"YOLO model initialization failed: {exc}"
                raise RuntimeError(self._load_error) from exc

    def warmup(self) -> Dict:
        """Load the YOLO model and run a tiny dummy inference to verify readiness."""
        model = self._ensure_model()
        blank = np.zeros((160, 160, 3), dtype=np.uint8)
        with self._lock:
            model.predict(blank, classes=[0], conf=self._conf, verbose=False)
        return {"ready": True, "model": self._model_name}

    @staticmethod
    def decode_frame(image_b64_or_bytes) -> np.ndarray:
        """Decode base64 data URL or raw image bytes into a BGR numpy array."""
        if isinstance(image_b64_or_bytes, str):
            payload = image_b64_or_bytes.strip()
            if "," in payload:
                payload = payload.split(",", 1)[1]
            if not payload:
                raise ValueError("Empty webcam frame payload.")
            raw = base64.b64decode(payload, validate=True)
        elif isinstance(image_b64_or_bytes, (bytes, bytearray)):
            raw = bytes(image_b64_or_bytes)
        else:
            raise ValueError("Unsupported frame payload type.")

        if len(raw) > 5 * 1024 * 1024:
            raise ValueError("Webcam frame exceeds 5 MB limit.")

        arr = np.frombuffer(raw, dtype=np.uint8)
        frame = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if frame is None or frame.size == 0:
            raise ValueError("Could not decode webcam image frame.")
        return frame

    def detect_objects(self, frame: np.ndarray, classes: List[int] | None = None) -> List[Dict]:
        """Run pretrained YOLO inference for specified COCO classes (e.g. [0, 62, 63])."""
        if frame is None or frame.size == 0:
            raise ValueError("Invalid empty image frame.")

        target_classes = classes if classes is not None else [0, 62, 63]
        class_labels = {0: "Person", 62: "Monitor/TV", 63: "Computer/Laptop"}
        model = self._ensure_model()
        h, w = frame.shape[:2]

        try:
            with self._lock:
                results = model.predict(
                    source=frame,
                    classes=target_classes,
                    conf=self._conf,
                    iou=0.45,
                    imgsz=480,
                    verbose=False,
                )
        except Exception as exc:
            raise RuntimeError(f"YOLO inference failed: {exc}") from exc

        detections: List[Dict] = []
        if results and len(results) > 0 and results[0].boxes is not None:
            boxes = results[0].boxes
            xyxy_list = boxes.xyxy.cpu().numpy()
            conf_list = boxes.conf.cpu().numpy()
            cls_list = boxes.cls.cpu().numpy()

            for xyxy, conf, cls_id in zip(xyxy_list, conf_list, cls_list):
                cid = int(cls_id)
                if cid not in target_classes:
                    continue
                x1, y1, x2, y2 = [int(round(v)) for v in xyxy]
                x1 = max(0, min(w - 1, x1))
                y1 = max(0, min(h - 1, y1))
                x2 = max(x1 + 1, min(w, x2))
                y2 = max(y1 + 1, min(h, y2))
                detections.append(
                    {
                        "class_id": cid,
                        "label": class_labels.get(cid, f"class_{cid}"),
                        "x1": x1,
                        "y1": y1,
                        "x2": x2,
                        "y2": y2,
                        "confidence": round(float(conf), 2),
                    }
                )
        return detections

    def detect_people(self, frame: np.ndarray) -> Dict:
        """Run pretrained YOLO inference for class 0 ('person') only.

        Raises RuntimeError if the model cannot run — never returns dummy counts.
        """
        if frame is None or frame.size == 0:
            raise ValueError("Invalid empty image frame.")

        model = self._ensure_model()
        h, w = frame.shape[:2]

        try:
            with self._lock:
                results = model.predict(
                    source=frame,
                    classes=[0],  # COCO class 0 = person only
                    conf=self._conf,
                    iou=0.45,
                    imgsz=480,
                    verbose=False,
                )
        except Exception as exc:
            raise RuntimeError(f"YOLO inference failed: {exc}") from exc

        detections: List[Dict] = []
        if results and len(results) > 0 and results[0].boxes is not None:
            boxes = results[0].boxes
            xyxy_list = boxes.xyxy.cpu().numpy()
            conf_list = boxes.conf.cpu().numpy()
            cls_list = boxes.cls.cpu().numpy()

            for xyxy, conf, cls_id in zip(xyxy_list, conf_list, cls_list):
                if int(cls_id) != 0:
                    continue
                x1, y1, x2, y2 = [int(round(v)) for v in xyxy]
                x1 = max(0, min(w - 1, x1))
                y1 = max(0, min(h - 1, y1))
                x2 = max(x1 + 1, min(w, x2))
                y2 = max(y1 + 1, min(h, y2))
                detections.append(
                    {
                        "x1": x1,
                        "y1": y1,
                        "x2": x2,
                        "y2": y2,
                        "confidence": round(float(conf), 2),
                        "label": "Person",
                    }
                )

        avg_conf = (
            round(sum(d["confidence"] for d in detections) / len(detections), 2)
            if detections
            else 0.0
        )

        return {
            "count": len(detections),
            "occupancy_status": "OCCUPIED" if len(detections) > 0 else "EMPTY",
            "avg_confidence": avg_conf,
            "frame_width": w,
            "frame_height": h,
            "detections": detections,
            "model": self._model_name,
        }


yolo_detector = YoloPersonDetector()
