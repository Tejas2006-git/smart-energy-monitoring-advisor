"""Advanced classroom computer-vision analyzer:
- Configurable 4-zone occupancy counting (Front, Middle, Back, Teacher)
- Spatial occupancy heatmap accumulator (privacy-preserving; no facial storage)
- Smart Daylight Intelligence (window ROI brightness + artificial light cross-check)
- Visible light status estimation (ON / OFF / UNCERTAIN)
- Ceiling fan movement detection (ROTATING / NOT ROTATING / UNCERTAIN)
- Other visible appliances (Computers, Monitors/TV)
"""

from collections import deque
import json
import threading
import time
from typing import Dict, List, Optional

import cv2
import numpy as np

import database as db
from modules.yolo_detector import yolo_detector

HEATMAP_ROWS = 8
HEATMAP_COLS = 12


class ClassroomCVAnalyzer:
    """Thread-safe temporal and spatial computer vision analyzer per classroom zone."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._prev_gray: Dict[int, np.ndarray] = {}
        self._light_history: Dict[int, deque] = {}
        self._daylight_history: Dict[int, deque] = {}
        self._heatmaps: Dict[int, np.ndarray] = {}
        self._occ_window: Dict[int, deque] = {}
        self._last_nonzero_occ: Dict[int, int] = {}
        self._state_since: Dict[int, tuple[str, float]] = {}

    def reset_zone_state(self, zone_id: int) -> None:
        with self._lock:
            self._prev_gray.pop(zone_id, None)
            self._light_history.pop(zone_id, None)
            self._daylight_history.pop(zone_id, None)
            self._heatmaps.pop(zone_id, None)
            self._occ_window.pop(zone_id, None)
            self._last_nonzero_occ.pop(zone_id, None)
            self._state_since.pop(zone_id, None)

    def _smooth_occupancy(self, zone_id: int, raw_count: int) -> tuple[int, bool, float]:
        """Prevent single missed-detection flicker from falsely triggering EMPTY state.

        Requires 3 consecutive zero-person frames before transitioning from OCCUPIED -> EMPTY.
        Returns (smoothed_count, occlusion_guard_active, state_duration_seconds).
        """
        now_mono = time.monotonic()
        with self._lock:
            win = self._occ_window.setdefault(zone_id, deque(maxlen=5))
            win.append(raw_count)
            occlusion_guard = False

            if raw_count > 0:
                self._last_nonzero_occ[zone_id] = raw_count
                smoothed = raw_count
            else:
                prev_nonzero = self._last_nonzero_occ.get(zone_id, 0)
                recent = list(win)
                # Hold prior occupied count briefly if fewer than 3 consecutive zero frames
                if prev_nonzero > 0 and len(recent) >= 2 and not all(v == 0 for v in recent[-3:]):
                    smoothed = prev_nonzero
                    occlusion_guard = True
                else:
                    self._last_nonzero_occ[zone_id] = 0
                    smoothed = 0

            status = "OCCUPIED" if smoothed > 0 else "EMPTY"
            prev_state = self._state_since.get(zone_id)
            if prev_state is None or prev_state[0] != status:
                self._state_since[zone_id] = (status, now_mono)
                duration_sec = 0.0
            else:
                duration_sec = max(0.0, now_mono - prev_state[1])

            return smoothed, occlusion_guard, round(duration_sec, 1)

    @staticmethod
    def get_zone_config(zone_id: int) -> Dict:
        """Load configurable zone boundaries, window ROI, and light ROI."""
        with db.db_session() as conn:
            row = conn.execute(
                "SELECT * FROM zone_cv_configs WHERE zone_id = ?", (int(zone_id),)
            ).fetchone()
        if not row:
            return {
                "zone_id": int(zone_id),
                "middle_y_min": 0.33,
                "front_y_min": 0.66,
                "teacher_x_min": 0.0,
                "teacher_x_max": 0.30,
                "teacher_y_min": 0.55,
                "teacher_y_max": 1.0,
                "window_roi": {"x1": 0.02, "y1": 0.10, "x2": 0.28, "y2": 0.65},
                "light_roi": {"x1": 0.05, "y1": 0.0, "x2": 0.95, "y2": 0.42},
                "daylight_threshold": 155.0,
            }
        d = dict(row)
        d["window_roi"] = json.loads(d.pop("window_roi_json", '{"x1":0.02,"y1":0.10,"x2":0.28,"y2":0.65}'))
        d["light_roi"] = json.loads(d.pop("light_roi_json", '{"x1":0.05,"y1":0.0,"x2":0.95,"y2":0.42}'))
        return d

    @staticmethod
    def update_zone_config(zone_id: int, updates: Dict) -> Dict:
        """Validate and persist configurable classroom CV zone and ROI boundaries."""
        cur = ClassroomCVAnalyzer.get_zone_config(zone_id)
        middle_y = float(updates.get("middle_y_min", cur["middle_y_min"]))
        front_y = float(updates.get("front_y_min", cur["front_y_min"]))
        if not (0.10 <= middle_y < front_y <= 0.90):
            raise ValueError("Zone Y thresholds must satisfy 0.10 <= middle_y_min < front_y_min <= 0.90.")

        tx1 = float(updates.get("teacher_x_min", cur["teacher_x_min"]))
        tx2 = float(updates.get("teacher_x_max", cur["teacher_x_max"]))
        ty1 = float(updates.get("teacher_y_min", cur["teacher_y_min"]))
        ty2 = float(updates.get("teacher_y_max", cur["teacher_y_max"]))
        if not (0.0 <= tx1 < tx2 <= 1.0 and 0.0 <= ty1 < ty2 <= 1.0):
            raise ValueError("Teacher area coordinates must be valid normalized bounds within [0, 1].")

        def _clean_roi(roi_dict: Dict, fallback: Dict) -> Dict:
            r = roi_dict or fallback
            x1 = max(0.0, min(0.95, float(r.get("x1", fallback["x1"]))))
            y1 = max(0.0, min(0.95, float(r.get("y1", fallback["y1"]))))
            x2 = max(x1 + 0.05, min(1.0, float(r.get("x2", fallback["x2"]))))
            y2 = max(y1 + 0.05, min(1.0, float(r.get("y2", fallback["y2"]))))
            return {"x1": round(x1, 3), "y1": round(y1, 3), "x2": round(x2, 3), "y2": round(y2, 3)}

        win_roi = _clean_roi(updates.get("window_roi"), cur["window_roi"])
        light_roi = _clean_roi(updates.get("light_roi"), cur["light_roi"])
        daylight_thresh = max(60.0, min(240.0, float(updates.get("daylight_threshold", cur["daylight_threshold"]))))
        now = db.utc_now_iso()

        with db.db_session() as conn:
            zone = conn.execute("SELECT id FROM zones WHERE id = ?", (int(zone_id),)).fetchone()
            if not zone:
                raise ValueError(f"Zone {zone_id} does not exist.")
            conn.execute(
                """
                INSERT OR REPLACE INTO zone_cv_configs (
                    zone_id, middle_y_min, front_y_min, teacher_x_min, teacher_x_max,
                    teacher_y_min, teacher_y_max, window_roi_json, light_roi_json,
                    daylight_threshold, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(zone_id),
                    round(middle_y, 3),
                    round(front_y, 3),
                    round(tx1, 3),
                    round(tx2, 3),
                    round(ty1, 3),
                    round(ty2, 3),
                    json.dumps(win_roi),
                    json.dumps(light_roi),
                    daylight_thresh,
                    now,
                ),
            )
        return ClassroomCVAnalyzer.get_zone_config(zone_id)

    @staticmethod
    def classify_person_zone(
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        frame_h: int,
        frame_w: int = 640,
        cfg: Optional[Dict] = None,
    ) -> str:
        """Assign detected person bounding box to Teacher, Front, Middle, or Back zone.

        Note: Only uses bounding-box spatial coordinates; does not identify individuals.
        """
        c = cfg or {}
        cx_norm = ((x1 + x2) / 2.0) / float(max(1, frame_w))
        y_norm = y2 / float(max(1, frame_h))

        tx1 = float(c.get("teacher_x_min", 0.0))
        tx2 = float(c.get("teacher_x_max", 0.30))
        ty1 = float(c.get("teacher_y_min", 0.55))
        ty2 = float(c.get("teacher_y_max", 1.0))
        if tx1 <= cx_norm <= tx2 and ty1 <= y_norm <= ty2:
            return "Teacher"

        front_y_min = float(c.get("front_y_min", 0.66))
        middle_y_min = float(c.get("middle_y_min", 0.33))
        if y_norm >= front_y_min:
            return "Front"
        if y_norm >= middle_y_min:
            return "Middle"
        return "Back"

    def update_heatmap(self, zone_id: int, people: List[Dict], frame_w: int, frame_h: int) -> List[List[float]]:
        """Update and return normalized 8x12 spatial occupancy heatmap."""
        with self._lock:
            grid = self._heatmaps.get(zone_id)
            if grid is None:
                grid = np.zeros((HEATMAP_ROWS, HEATMAP_COLS), dtype=float)
            # Exponential decay so vacant zones cool down smoothly
            grid *= 0.88
            for p in people:
                cx = ((p["x1"] + p["x2"]) / 2.0) / float(max(1, frame_w))
                cy = p["y2"] / float(max(1, frame_h))
                col = max(0, min(HEATMAP_COLS - 1, int(cx * HEATMAP_COLS)))
                row = max(0, min(HEATMAP_ROWS - 1, int(cy * HEATMAP_ROWS)))
                grid[row, col] = min(10.0, grid[row, col] + 1.5)
            self._heatmaps[zone_id] = grid
            max_val = float(np.max(grid))
            norm = (grid / max_val) if max_val > 0.05 else grid
            return [[round(float(v), 2) for v in r] for r in norm]

    def get_heatmap(self, zone_id: int) -> List[List[float]]:
        with self._lock:
            grid = self._heatmaps.get(zone_id)
            if grid is None:
                return [[0.0] * HEATMAP_COLS for _ in range(HEATMAP_ROWS)]
            max_val = float(np.max(grid))
            norm = (grid / max_val) if max_val > 0.05 else grid
            return [[round(float(v), 2) for v in r] for r in norm]

    def estimate_light_status(self, zone_id: int, frame: np.ndarray, cfg: Optional[Dict] = None) -> Dict:
        """Identify visible ceiling light fixtures and estimate ON / OFF / UNCERTAIN."""
        h, w = frame.shape[:2]
        l_roi = (cfg or {}).get("light_roi", {"x1": 0.0, "y1": 0.0, "x2": 1.0, "y2": 0.42})
        rx1 = max(0, int(w * float(l_roi.get("x1", 0.0))))
        ry1 = max(0, int(h * float(l_roi.get("y1", 0.0))))
        rx2 = min(w, max(rx1 + 40, int(w * float(l_roi.get("x2", 1.0)))))
        ry2 = min(h, max(ry1 + 40, int(h * float(l_roi.get("y2", 0.42)))))

        ceiling = frame[ry1:ry2, rx1:rx2]
        cw = max(1, rx2 - rx1)
        ch = max(1, ry2 - ry1)
        hsv = cv2.cvtColor(ceiling, cv2.COLOR_BGR2HSV)
        v_chan = hsv[:, :, 2]
        ceiling_median = float(np.median(v_chan))

        bright_mask = cv2.inRange(v_chan, 220, 255)
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (7, 5))
        bright_mask = cv2.morphologyEx(bright_mask, cv2.MORPH_CLOSE, kernel)
        b_contours, _ = cv2.findContours(bright_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        min_area = max(160, int(cw * ch * 0.002))
        max_area = int(cw * ch * 0.35)

        on_fixtures: List[Dict] = []
        for cnt in b_contours:
            area = cv2.contourArea(cnt)
            if area < min_area or area > max_area:
                continue
            bx, by, bw, bh = cv2.boundingRect(cnt)
            roi_v = v_chan[by : by + bh, bx : bx + bw]
            mean_v = float(np.mean(roi_v))
            contrast = mean_v - ceiling_median
            if mean_v >= 225 and contrast >= 40:
                conf = round(min(0.95, max(0.65, 0.62 + (contrast / 180.0) * 0.33)), 2)
                on_fixtures.append(
                    {
                        "x1": rx1 + bx,
                        "y1": ry1 + by,
                        "x2": rx1 + bx + bw,
                        "y2": ry1 + by + bh,
                        "state": "ON",
                        "confidence": conf,
                    }
                )

        off_fixtures: List[Dict] = []
        if not on_fixtures and ceiling_median >= 90:
            dark_thresh = max(20, int(ceiling_median - 38))
            dark_mask = cv2.inRange(v_chan, 0, dark_thresh)
            dark_mask = cv2.morphologyEx(dark_mask, cv2.MORPH_CLOSE, kernel)
            d_contours, _ = cv2.findContours(dark_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            for cnt in d_contours:
                area = cv2.contourArea(cnt)
                if area < min_area or area > max_area:
                    continue
                bx, by, bw, bh = cv2.boundingRect(cnt)
                aspect = max(bw / float(max(1, bh)), bh / float(max(1, bw)))
                if aspect >= 1.5 or (bw >= 24 and bh >= 16):
                    roi_v = v_chan[by : by + bh, bx : bx + bw]
                    mean_v = float(np.mean(roi_v))
                    contrast = ceiling_median - mean_v
                    if contrast >= 35:
                        conf = round(min(0.86, max(0.60, 0.58 + (contrast / 160.0) * 0.28)), 2)
                        off_fixtures.append(
                            {
                                "x1": rx1 + bx,
                                "y1": ry1 + by,
                                "x2": rx1 + bx + bw,
                                "y2": ry1 + by + bh,
                                "state": "OFF",
                                "confidence": conf,
                            }
                        )

        with self._lock:
            hist = self._light_history.setdefault(zone_id, deque(maxlen=6))
            if on_fixtures:
                hist.append("ON")
                status = "ON"
                fixtures = on_fixtures[:5]
                confidence = round(sum(f["confidence"] for f in fixtures) / len(fixtures), 2)
                reason = f"Detected {len(fixtures)} bright fixture(s) (+{round(240 - ceiling_median)} luminance above ceiling)."
            elif off_fixtures:
                hist.append("OFF")
                status = "OFF"
                fixtures = off_fixtures[:5]
                confidence = round(sum(f["confidence"] for f in fixtures) / len(fixtures), 2)
                reason = f"Detected {len(fixtures)} unlit ceiling fixture(s) darker than surrounding ceiling."
            else:
                hist.append("UNCERTAIN")
                status = "UNCERTAIN"
                fixtures = []
                confidence = 0.0
                reason = "No distinct ceiling light fixture reliably visible in light ROI."

        return {
            "status": status,
            "confidence": confidence,
            "fixtures": fixtures,
            "reason": reason,
            "disclaimer": "Visual appearance estimate only — not a confirmed electrical reading.",
        }

    def analyze_daylight(
        self, zone_id: int, frame: np.ndarray, light_estimate: Dict, cfg: Optional[Dict] = None
    ) -> Dict:
        """Estimate natural daylight availability in configured window ROI and cross-check lights."""
        h, w = frame.shape[:2]
        c = cfg or {}
        w_roi = c.get("window_roi", {"x1": 0.02, "y1": 0.10, "x2": 0.28, "y2": 0.65})
        thresh = float(c.get("daylight_threshold", 155.0))

        wx1 = max(0, int(w * float(w_roi.get("x1", 0.02))))
        wy1 = max(0, int(h * float(w_roi.get("y1", 0.10))))
        wx2 = min(w, max(wx1 + 20, int(w * float(w_roi.get("x2", 0.28)))))
        wy2 = min(h, max(wy1 + 20, int(h * float(w_roi.get("y2", 0.65)))))

        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        win_v = hsv[wy1:wy2, wx1:wx2, 2]
        win_mean = float(np.mean(win_v))
        win_std = float(np.std(win_v))
        ambient_mean = float(np.mean(hsv[:, :, 2]))

        with self._lock:
            dhist = self._daylight_history.setdefault(zone_id, deque(maxlen=8))
            dhist.append(win_mean)
            smoothed_win = float(np.mean(dhist))
            fluctuation = float(np.std(dhist)) if len(dhist) >= 3 else 0.0

        # If camera exposure/clouds fluctuate wildly, reduce confidence or mark UNCERTAIN
        if fluctuation > 32.0:
            status = "UNCERTAIN"
            conf = 0.35
            reason = f"Rapid brightness fluctuation (±{fluctuation:.0f}) due to weather or camera auto-exposure."
        elif smoothed_win >= thresh and ambient_mean >= (thresh * 0.68):
            status = "SUFFICIENT"
            conf = round(min(0.92, 0.68 + ((smoothed_win - thresh) / 100.0) * 0.24), 2)
            reason = f"Window region brightness ({smoothed_win:.0f}/255) & ambient ({ambient_mean:.0f}/255) indicate strong natural light."
        elif smoothed_win >= (thresh * 0.62):
            status = "MODERATE"
            conf = 0.65
            reason = f"Moderate natural brightness ({smoothed_win:.0f}/255) observed in window region."
        elif win_std < 3.0 and smoothed_win < 25.0:
            status = "UNCERTAIN"
            conf = 0.20
            reason = "Window region too dark or obstructed to assess daylight reliably."
        else:
            status = "LOW"
            conf = 0.78
            reason = f"Low natural brightness ({smoothed_win:.0f}/255) in window region; artificial lighting may be needed."

        daylight_waste = status == "SUFFICIENT" and light_estimate.get("status") == "ON"
        recommendation = (
            "Natural daylight appears sufficient in window region while artificial light(s) appear ON. Consider dimming or switching OFF unnecessary lights."
            if daylight_waste
            else ""
        )

        return {
            "status": status,
            "confidence": conf,
            "window_brightness": round(smoothed_win, 1),
            "ambient_brightness": round(ambient_mean, 1),
            "threshold": thresh,
            "window_roi_px": {"x1": wx1, "y1": wy1, "x2": wx2, "y2": wy2},
            "daylight_waste": daylight_waste,
            "recommendation": recommendation,
            "reason": reason,
            "disclaimer": "Relative camera brightness estimate only — not a calibrated lux measurement.",
        }

    def estimate_fan_movement(self, zone_id: int, gray: np.ndarray) -> Dict:
        """Detect ceiling fan candidate regions and analyze consecutive-frame rotation."""
        h, w = gray.shape[:2]
        ceil_h = max(50, int(h * 0.52))
        ceil_gray = gray[:ceil_h, :]
        blurred = cv2.GaussianBlur(ceil_gray, (7, 7), 1.5)

        with self._lock:
            prev = self._prev_gray.get(zone_id)
            self._prev_gray[zone_id] = gray.copy()

        circles = cv2.HoughCircles(
            blurred,
            cv2.HOUGH_GRADIENT,
            dp=1.2,
            minDist=max(40, w // 5),
            param1=80,
            param2=28,
            minRadius=max(18, int(min(w, h) * 0.045)),
            maxRadius=max(45, int(min(w, h) * 0.22)),
        )

        fan_rois: List[tuple[int, int, int, int]] = []
        if circles is not None:
            for cx, cy, r in np.round(circles[0, :]).astype(int)[:3]:
                x1 = max(0, cx - r)
                y1 = max(0, cy - r)
                x2 = min(w, cx + r)
                y2 = min(ceil_h, cy + r)
                if (x2 - x1) >= 24 and (y2 - y1) >= 24:
                    fan_rois.append((x1, y1, x2, y2))

        if not fan_rois:
            return {
                "status": "UNCERTAIN",
                "confidence": 0.0,
                "fans": [],
                "reason": "No ceiling fan fixture reliably detected in upper camera view.",
                "disclaimer": "Visual motion estimate only — does not confirm electrical ON/OFF status.",
            }

        if prev is None or prev.shape != gray.shape:
            return {
                "status": "UNCERTAIN",
                "confidence": 0.45,
                "fans": [{"x1": x1, "y1": y1, "x2": x2, "y2": y2, "state": "UNCERTAIN"} for x1, y1, x2, y2 in fan_rois],
                "reason": "Ceiling fan candidate detected; awaiting consecutive frame for motion analysis.",
                "disclaimer": "Visual motion estimate only — does not confirm electrical ON/OFF status.",
            }

        diff = cv2.absdiff(prev[:ceil_h, :], ceil_gray)
        global_median_diff = float(np.median(diff))

        if global_median_diff > 18.0:
            return {
                "status": "UNCERTAIN",
                "confidence": 0.0,
                "fans": [{"x1": x1, "y1": y1, "x2": x2, "y2": y2, "state": "UNCERTAIN"} for x1, y1, x2, y2 in fan_rois],
                "reason": "High global camera motion detected; fan rotation cannot be isolated reliably.",
                "disclaimer": "Visual motion estimate only — does not confirm electrical ON/OFF status.",
            }

        fan_results: List[Dict] = []
        rotating_found = False
        for x1, y1, x2, y2 in fan_rois:
            roi_diff = diff[y1:y2, x1:x2]
            mean_diff = float(np.mean(roi_diff))
            motion_ratio = float(np.mean(roi_diff > 16))
            if mean_diff >= 6.0 and motion_ratio >= 0.08:
                state = "ROTATING"
                conf = round(min(0.93, max(0.68, 0.65 + motion_ratio * 0.55)), 2)
                rotating_found = True
            else:
                state = "NOT ROTATING"
                conf = round(min(0.88, max(0.68, 0.85 - motion_ratio * 0.8)), 2)
            fan_results.append({"x1": int(x1), "y1": int(y1), "x2": int(x2), "y2": int(y2), "state": state, "confidence": conf})

        overall_status = "ROTATING" if rotating_found else "NOT ROTATING"
        overall_conf = round(sum(f["confidence"] for f in fan_results) / len(fan_results), 2)
        return {
            "status": overall_status,
            "confidence": overall_conf,
            "fans": fan_results,
            "reason": (
                f"Consecutive-frame motion detected in {sum(1 for f in fan_results if f['state']=='ROTATING')} fan ROI(s)."
                if rotating_found
                else f"Detected {len(fan_results)} stationary fan ROI(s) across consecutive frames."
            ),
            "disclaimer": "Visual motion estimate only — does not confirm electrical ON/OFF status.",
        }

    @staticmethod
    def analyze_other_appliances(frame: np.ndarray, yolo_objects: List[Dict]) -> List[Dict]:
        """Extract visible computers/monitors from YOLO and report honest visual status."""
        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        appliances: List[Dict] = []

        for obj in yolo_objects:
            if obj["class_id"] not in (62, 63):
                continue
            x1, y1, x2, y2 = obj["x1"], obj["y1"], obj["x2"], obj["y2"]
            roi_v = hsv[y1:y2, x1:x2, 2]
            if roi_v.size > 0:
                mean_v = float(np.mean(roi_v))
                std_v = float(np.std(roi_v))
                visual_state = "Screen Illuminated (Visual)" if (mean_v >= 115 and std_v >= 22) else "Detected (Status Uncertain)"
            else:
                visual_state = "Detected (Status Uncertain)"

            appliances.append(
                {
                    "category": obj["label"],
                    "x1": x1,
                    "y1": y1,
                    "x2": x2,
                    "y2": y2,
                    "confidence": obj["confidence"],
                    "visual_status": visual_state,
                }
            )
        return appliances

    def analyze_frame(self, zone_id: int, frame: np.ndarray) -> Dict:
        """Run full classroom CV pipeline on one webcam frame."""
        h, w = frame.shape[:2]
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        cfg = self.get_zone_config(zone_id)

        # Single fast YOLO pass for Person (0), Monitor/TV (62), Laptop (63)
        yolo_objs = yolo_detector.detect_objects(frame, classes=[0, 62, 63])

        people: List[Dict] = []
        zone_counts = {"front": 0, "middle": 0, "back": 0, "teacher": 0}
        for obj in yolo_objs:
            if obj["class_id"] != 0:
                continue
            z_label = self.classify_person_zone(obj["x1"], obj["y1"], obj["x2"], obj["y2"], h, w, cfg)
            zone_counts[z_label.lower()] += 1
            people.append(
                {
                    "x1": obj["x1"],
                    "y1": obj["y1"],
                    "x2": obj["x2"],
                    "y2": obj["y2"],
                    "confidence": obj["confidence"],
                    "label": "Person",
                    "zone": z_label,
                }
            )

        avg_person_conf = (
            round(sum(p["confidence"] for p in people) / len(people), 2) if people else 0.0
        )

        heatmap_grid = self.update_heatmap(zone_id, people, w, h)
        light_est = self.estimate_light_status(zone_id, frame, cfg)
        daylight_est = self.analyze_daylight(zone_id, frame, light_est, cfg)
        fan_est = self.estimate_fan_movement(zone_id, gray)
        other_apps = self.analyze_other_appliances(frame, yolo_objs)

        raw_people = len(people)
        smoothed_people, occlusion_guard, state_duration_sec = self._smooth_occupancy(zone_id, raw_people)
        occupancy_status = "OCCUPIED" if smoothed_people > 0 else "EMPTY"

        cv_wastage_alerts: List[str] = []
        if smoothed_people == 0 and light_est["status"] == "ON":
            cv_wastage_alerts.append(
                "Possible energy wastage detected: Classroom appears EMPTY while visible ceiling light(s) appear ON (Visual Estimate)."
            )
        if smoothed_people == 0 and fan_est["status"] == "ROTATING":
            cv_wastage_alerts.append(
                "Possible energy wastage detected: Classroom appears EMPTY while visible ceiling fan appears ROTATING (Visual Motion Estimate)."
            )
        if daylight_est["daylight_waste"]:
            cv_wastage_alerts.append(
                "Daylight saving opportunity: Natural window brightness appears SUFFICIENT while visible light(s) appear ON."
            )

        return {
            "count": smoothed_people,
            "raw_frame_count": raw_people,
            "occlusion_guard_active": occlusion_guard,
            "state_duration_seconds": state_duration_sec,
            "occupancy_status": occupancy_status,
            "avg_confidence": avg_person_conf,
            "frame_width": w,
            "frame_height": h,
            "detections": people,
            "zone_counts": zone_counts,
            "zone_occupied": {k: (v > 0) for k, v in zone_counts.items()},
            "heatmap_grid": heatmap_grid,
            "zone_config": cfg,
            "light_estimate": light_est,
            "daylight_estimate": daylight_est,
            "fan_estimate": fan_est,
            "other_appliances": other_apps,
            "cv_wastage_alerts": cv_wastage_alerts,
            "model": yolo_detector._model_name,
        }


cv_classroom_analyzer = ClassroomCVAnalyzer()
