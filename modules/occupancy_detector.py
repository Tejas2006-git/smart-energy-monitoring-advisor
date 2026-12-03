"""Computer vision person detection and built-in sample CCTV video generator."""

import math
from typing import Dict, List

import cv2
import numpy as np

import config


class PersonDetector:
    """Lightweight OpenCV person detector supporting HOG (OpenCV 4.x) and
    motion/silhouette contour classification (OpenCV 4.x & 5.x compatible).
    """

    def __init__(self) -> None:
        self._hog = None
        if hasattr(cv2, "HOGDescriptor") and hasattr(cv2, "HOGDescriptor_getDefaultPeopleDetector"):
            self._hog = cv2.HOGDescriptor()
            self._hog.setSVMDetector(cv2.HOGDescriptor_getDefaultPeopleDetector())
        self._bg_sub = cv2.createBackgroundSubtractorMOG2(history=60, varThreshold=32, detectShadows=False)
        self._frame_count = 0

    def detect(self, frame: np.ndarray) -> List[Dict]:
        """Detect people in a BGR frame and return bounding boxes + confidence scores."""
        if frame is None or frame.size == 0:
            return []

        self._frame_count += 1
        h, w = frame.shape[:2]

        # Path 1: OpenCV HOGDescriptor when available (OpenCV 4.x)
        if self._hog is not None:
            scale = 1.0
            target_w = 640
            if w > target_w:
                scale = target_w / float(w)
                resized = cv2.resize(frame, (target_w, max(120, int(h * scale))))
            else:
                resized = frame

            rects, weights = self._hog.detectMultiScale(
                resized, winStride=(8, 8), padding=(8, 8), scale=1.05, hitThreshold=0.0
            )
            boxes, confs = [], []
            for (rx, ry, rw, rh), wt in zip(rects, weights):
                score = float(wt)
                if score < 0.25:
                    continue
                boxes.append([int(rx / scale), int(ry / scale), int(rw / scale), int(rh / scale)])
                confs.append(round(min(0.98, max(0.55, 0.55 + (score / 3.0) * 0.43)), 2))

            if boxes:
                indices = cv2.dnn.NMSBoxes(boxes, confs, score_threshold=0.50, nms_threshold=0.40)
                if len(indices) > 0:
                    return [
                        {
                            "x": max(0, boxes[idx][0]),
                            "y": max(0, boxes[idx][1]),
                            "w": boxes[idx][2],
                            "h": boxes[idx][3],
                            "confidence": confs[idx],
                            "label": "Person",
                        }
                        for idx in np.array(indices).flatten()
                    ]

        # Path 2: Upright silhouette + MOG2 motion detector (works on OpenCV 5.x & 4.x)
        fg_motion = self._bg_sub.apply(frame)
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        blurred = cv2.GaussianBlur(gray, (5, 5), 0)

        # Combine adaptive darkness/contrast foreground with motion mask
        # Works both on single frames (e.g., first frame) and streaming multi-frame video
        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        sat_mask = cv2.inRange(hsv, np.array([0, 45, 20]), np.array([180, 255, 225]))
        dark_mask = cv2.inRange(blurred, 0, 145)
        shape_mask = cv2.bitwise_and(sat_mask, dark_mask)

        if self._frame_count > 4:
            # Blend motion cues once background model warms up
            combined = cv2.bitwise_or(shape_mask, fg_motion)
        else:
            combined = shape_mask

        kernel_open = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
        kernel_close = cv2.getStructuringElement(cv2.MORPH_RECT, (9, 17))
        cleaned = cv2.morphologyEx(combined, cv2.MORPH_OPEN, kernel_open, iterations=1)
        cleaned = cv2.morphologyEx(cleaned, cv2.MORPH_CLOSE, kernel_close, iterations=2)

        contours, _ = cv2.findContours(cleaned, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        min_area = max(900, int(w * h * 0.005))
        max_area = int(w * h * 0.45)

        raw_boxes: List[List[int]] = []
        raw_confs: List[float] = []
        for cnt in contours:
            area = cv2.contourArea(cnt)
            if area < min_area or area > max_area:
                continue
            bx, by, bw, bh = cv2.boundingRect(cnt)
            if bw < 20 or bh < 60:
                continue
            aspect = bh / float(bw)
            if 1.4 <= aspect <= 4.8:
                fill_ratio = area / float(bw * bh)
                if fill_ratio < 0.22:
                    continue
                # Score confidence based on upright human proportions (~2.6 aspect)
                prop_score = max(0.0, 1.0 - abs(aspect - 2.6) / 2.4)
                conf = round(min(0.95, max(0.64, 0.65 + 0.28 * prop_score)), 2)
                raw_boxes.append([bx, by, bw, bh])
                raw_confs.append(conf)

        if not raw_boxes:
            return []

        indices = cv2.dnn.NMSBoxes(raw_boxes, raw_confs, score_threshold=0.50, nms_threshold=0.35)
        detections: List[Dict] = []
        if len(indices) > 0:
            for idx in np.array(indices).flatten():
                bx, by, bw, bh = raw_boxes[idx]
                detections.append(
                    {
                        "x": bx,
                        "y": by,
                        "w": bw,
                        "h": bh,
                        "confidence": raw_confs[idx],
                        "label": "Person",
                    }
                )
        detections.sort(key=lambda d: d["x"])
        return detections

    @staticmethod
    def annotate_frame(
        frame: np.ndarray,
        detections: List[Dict],
        zone_name: str,
        headcount: int,
        occupancy_mode: str,
        camera_status: str,
    ) -> np.ndarray:
        """Overlay bounding boxes, confidence labels, and telemetry HUD onto frame."""
        canvas = frame.copy()
        h, w = canvas.shape[:2]

        for det in detections:
            x, y, bw, bh = det["x"], det["y"], det["w"], det["h"]
            conf = det["confidence"]
            bgr_emerald = (129, 185, 16)
            bgr_cyan = (212, 182, 6)

            cv2.rectangle(canvas, (x, y), (x + bw, y + bh), bgr_emerald, 2)
            c_len = min(14, bw // 4, bh // 4)
            cv2.line(canvas, (x, y), (x + c_len, y), bgr_cyan, 3)
            cv2.line(canvas, (x, y), (x, y + c_len), bgr_cyan, 3)

            tag = f"Person {conf:.2f}"
            (tw, th), _ = cv2.getTextSize(tag, cv2.FONT_HERSHEY_SIMPLEX, 0.48, 1)
            ty = max(20, y - 6)
            cv2.rectangle(canvas, (x, ty - th - 6), (x + tw + 10, ty + 2), bgr_emerald, -1)
            cv2.putText(canvas, tag, (x + 5, ty - 3), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (15, 23, 42), 1, cv2.LINE_AA)

        overlay = canvas.copy()
        cv2.rectangle(overlay, (0, 0), (w, 42), (15, 23, 42), -1)
        cv2.addWeighted(overlay, 0.78, canvas, 0.22, 0, canvas)

        status_color = (129, 185, 16) if camera_status == "CAMERA CONNECTED" else (
            (56, 189, 248) if "DEMO" in camera_status else (113, 113, 122)
        )
        cv2.circle(canvas, (16, 21), 6, status_color, -1)
        hud_left = f"{zone_name} | {camera_status}"
        cv2.putText(canvas, hud_left, (30, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (241, 245, 249), 1, cv2.LINE_AA)

        mode_tag = "MANUAL" if occupancy_mode == "MANUAL" else "AUTO CV"
        hud_right = f"Headcount: {headcount} [{mode_tag}]"
        (rw, _), _ = cv2.getTextSize(hud_right, cv2.FONT_HERSHEY_SIMPLEX, 0.52, 1)
        cv2.putText(
            canvas,
            hud_right,
            (max(10, w - rw - 14), 26),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.52,
            (110, 231, 183),
            1,
            cv2.LINE_AA,
        )

        cv2.putText(
            canvas,
            "SOFTWARE CV OCCUPANCY MONITOR - SIMULATION READY",
            (12, h - 10),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.40,
            (148, 163, 184),
            1,
            cv2.LINE_AA,
        )
        return canvas


def _draw_person_silhouette(frame: np.ndarray, cx: int, base_y: int, height: int, phase: float) -> None:
    """Draw a high-contrast standing/walking human figure for sample CCTV footage."""
    w = max(22, int(height * 0.34))
    head_r = max(7, int(height * 0.085))
    top_y = base_y - height

    # Floor shadow
    cv2.ellipse(frame, (cx, base_y), (int(w * 0.55), 5), 0, 0, 360, (170, 178, 188), -1)

    stride = int(math.sin(phase) * (w * 0.22))
    hip_y = top_y + int(height * 0.54)
    leg_w = max(6, w // 4)
    cv2.line(frame, (cx - w // 5, hip_y), (cx - w // 5 - stride, base_y - 2), (110, 50, 35), leg_w)
    cv2.line(frame, (cx + w // 5, hip_y), (cx + w // 5 + stride, base_y - 2), (105, 45, 30), leg_w)

    torso_top = top_y + int(head_r * 2.1)
    cv2.rectangle(
        frame,
        (cx - w // 2, torso_top),
        (cx + w // 2, hip_y + 4),
        (140, 75, 24),
        -1,
    )
    cv2.line(frame, (cx - w // 2, torso_top + 6), (cx - w // 2 - 4 + stride // 2, hip_y), (140, 75, 24), max(5, w // 5))
    cv2.line(frame, (cx + w // 2, torso_top + 6), (cx + w // 2 + 4 - stride // 2, hip_y), (140, 75, 24), max(5, w // 5))

    cv2.circle(frame, (cx, top_y + head_r + 2), head_r, (125, 145, 195), -1)
    cv2.ellipse(frame, (cx, top_y + head_r - 2), (head_r, int(head_r * 0.7)), 0, 180, 360, (40, 35, 35), -1)


def _render_room_background(width: int, height: int, room_title: str) -> np.ndarray:
    """Create a bright neutral institutional room background for clear foreground separation."""
    bg = np.full((height, width, 3), (222, 226, 232), dtype=np.uint8)
    cv2.rectangle(bg, (0, 0), (width, int(height * 0.48)), (238, 242, 247), -1)
    cv2.line(bg, (0, int(height * 0.48)), (width, int(height * 0.48)), (185, 192, 202), 2)
    cv2.rectangle(bg, (160, 56), (width - 160, 148), (248, 250, 252), -1)
    cv2.rectangle(bg, (160, 56), (width - 160, 148), (180, 188, 198), 2)
    cv2.putText(bg, room_title, (182, 108), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (100, 110, 125), 1, cv2.LINE_AA)
    for gx in range(0, width + 1, 80):
        cv2.line(bg, (gx, int(height * 0.48)), (gx, height), (210, 215, 222), 1)
    for gy in range(int(height * 0.48), height, 36):
        cv2.line(bg, (0, gy), (width, gy), (210, 215, 222), 1)
    return bg


def generate_sample_videos(force: bool = False) -> None:
    """Create synthetic sample CCTV MP4 files in sample_videos/ if missing."""
    scenarios = [
        ("classroom_demo.mp4", "CLASSROOM CCTV CAM-01", 3),
        ("lab_demo.mp4", "COMPUTER LAB CAM-02", 2),
        ("library_demo.mp4", "MAIN LIBRARY CAM-03", 4),
        ("seminar_demo.mp4", "SEMINAR HALL CAM-04", 0),
    ]
    width, height = 640, 360
    fps = 12
    total_frames = 96

    for filename, title, person_count in scenarios:
        out_path = config.SAMPLE_VIDEOS_DIR / filename
        if not force and out_path.exists() and out_path.stat().st_size > 10000:
            continue

        fourcc = cv2.VideoWriter_fourcc(*"mp4v")
        writer = cv2.VideoWriter(str(out_path), fourcc, fps, (width, height))
        if not writer.isOpened():
            continue

        bg = _render_room_background(width, height, title)
        for f_idx in range(total_frames):
            frame = bg.copy()
            t = f_idx / float(fps)
            for p_idx in range(person_count):
                base_x = 115 + p_idx * 130
                cx = int(base_x + 30 * math.sin(t * 0.8 + p_idx * 1.3))
                base_y = 318 + (p_idx % 2) * 14
                _draw_person_silhouette(frame, cx, base_y, height=168, phase=t * 3.5 + p_idx)
            writer.write(frame)
        writer.release()
