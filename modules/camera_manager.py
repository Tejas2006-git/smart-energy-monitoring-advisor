"""Background camera streaming, MJPEG encoding, and occupancy synchronization."""

from pathlib import Path
import re
import threading
import time
from typing import Dict, List, Optional
from urllib.parse import urlparse

import cv2
import numpy as np

import config
import database as db
from modules.occupancy_detector import PersonDetector, generate_sample_videos


def mask_stream_uri(uri: str) -> str:
    """Redact embedded credentials in RTSP/HTTP URLs before returning to frontend."""
    if not uri:
        return ""
    if uri.startswith(("rtsp://", "http://", "https://")):
        return re.sub(r"://([^:@/]+):([^@/]+)@", r"://\1:****@", uri)
    return uri


def validate_stream_source(source_type: str, source_uri: str) -> tuple[str, str]:
    """Validate camera source configuration and prevent unsafe paths."""
    stype = (source_type or "SAMPLE").upper().strip()
    uri = (source_uri or "").strip()

    if stype == "WEBCAM":
        idx_str = uri if uri else "0"
        if not idx_str.isdigit() or int(idx_str) > 10:
            raise ValueError("Webcam index must be an integer between 0 and 10.")
        return stype, idx_str

    if stype in ("RTSP", "HTTP"):
        parsed = urlparse(uri)
        expected = ("rtsp",) if stype == "RTSP" else ("http", "https")
        if parsed.scheme.lower() not in expected or not parsed.netloc:
            raise ValueError(f"Invalid {stype} stream URL.")
        return stype, uri

    if stype in ("SAMPLE", "UPLOAD"):
        if not uri:
            return "SAMPLE", str(config.SAMPLE_VIDEOS_DIR / "classroom_demo.mp4")
        p = Path(uri)
        if not p.is_absolute():
            base = config.UPLOAD_FOLDER if stype == "UPLOAD" else config.SAMPLE_VIDEOS_DIR
            p = (base / p.name).resolve()
        else:
            p = p.resolve()
        allowed_roots = [config.UPLOAD_FOLDER.resolve(), config.SAMPLE_VIDEOS_DIR.resolve()]
        if not any(root == p or root in p.parents for root in allowed_roots):
            raise ValueError("Video file path must be inside uploads/ or sample_videos/.")
        if p.suffix.lower() not in config.ALLOWED_VIDEO_EXTENSIONS:
            raise ValueError("Unsupported video file extension.")
        return stype, str(p)

    if stype == "OFFLINE":
        return "OFFLINE", ""

    raise ValueError(f"Unsupported camera source_type '{stype}'.")


class _ZoneCameraWorker:
    """Manages capture, CV detection, and latest JPEG frame for a single zone."""

    def __init__(self, zone_id: int, detector: PersonDetector) -> None:
        self.zone_id = zone_id
        self.detector = detector
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._cap: Optional[cv2.VideoCapture] = None
        self._latest_jpeg: Optional[bytes] = None
        self._detections: List[Dict] = []
        self._last_source_sig: str = ""
        self._status: str = "FALLBACK / DEMO MODE"
        self._last_cv_count: int = 0
        self._last_confidence: float = 0.0
        self._last_access_time: float = time.monotonic()

    def touch(self) -> None:
        self._last_access_time = time.monotonic()
        if self._thread is None or not self._thread.is_alive():
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run_loop, name=f"cam-zone-{self.zone_id}", daemon=True
            )
            self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._release_capture()

    def _release_capture(self) -> None:
        if self._cap is not None:
            try:
                self._cap.release()
            except Exception:
                pass
            self._cap = None

    def _render_fallback_frame(self, zone_name: str, status_text: str, occ: int, mode: str) -> np.ndarray:
        frame = np.full((360, 640, 3), (24, 33, 52), dtype=np.uint8)
        # Subtle grid
        for x in range(0, 640, 40):
            cv2.line(frame, (x, 0), (x, 360), (34, 46, 70), 1)
        for y in range(0, 360, 40):
            cv2.line(frame, (0, y), (640, y), (34, 46, 70), 1)

        cv2.putText(
            frame,
            status_text,
            (135, 165),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.78,
            (56, 189, 248) if "FALLBACK" in status_text else (148, 163, 184),
            2,
            cv2.LINE_AA,
        )
        cv2.putText(
            frame,
            "No physical CCTV hardware required - Software Simulation Active",
            (92, 202),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.48,
            (148, 163, 184),
            1,
            cv2.LINE_AA,
        )
        return self.detector.annotate_frame(frame, [], zone_name, occ, mode, status_text)

    def _open_source(self, source_type: str, source_uri: str) -> tuple[Optional[cv2.VideoCapture], str]:
        if source_type == "OFFLINE":
            return None, "STREAM OFFLINE"

        if source_type == "WEBCAM":
            idx = int(source_uri) if source_uri.isdigit() else 0
            cap = cv2.VideoCapture(idx)
            if cap.isOpened():
                return cap, "CAMERA CONNECTED"
            cap.release()
            return None, "FALLBACK / DEMO MODE"

        if source_type in ("RTSP", "HTTP"):
            cap = cv2.VideoCapture(source_uri)
            if cap.isOpened():
                return cap, "CAMERA CONNECTED"
            cap.release()
            return None, "FALLBACK / DEMO MODE"

        # SAMPLE or UPLOAD file
        if source_uri and Path(source_uri).exists():
            cap = cv2.VideoCapture(source_uri)
            if cap.isOpened():
                status = "CAMERA CONNECTED" if source_type == "UPLOAD" else "FALLBACK / DEMO MODE"
                return cap, status
            cap.release()

        return None, "FALLBACK / DEMO MODE"

    def _run_loop(self) -> None:
        frame_idx = 0
        while not self._stop_event.is_set():
            try:
                with db.db_session() as conn:
                    zone = conn.execute("SELECT * FROM zones WHERE id = ?", (self.zone_id,)).fetchone()
                    cam = conn.execute("SELECT * FROM camera_sources WHERE zone_id = ?", (self.zone_id,)).fetchone()
                if not zone or not cam:
                    time.sleep(0.5)
                    continue

                zone_name = zone["name"]
                occ = int(zone["occupancy"])
                occ_mode = zone["occupancy_mode"]
                stype = cam["source_type"]
                suri = cam["source_uri"]
                sig = f"{stype}::{suri}"

                if sig != self._last_source_sig:
                    self._release_capture()
                    self._cap, self._status = self._open_source(stype, suri)
                    self._last_source_sig = sig
                    self._sync_camera_status(self._status)

                frame = None
                if self._cap is not None and self._cap.isOpened():
                    ok, grabbed = self._cap.read()
                    if not ok or grabbed is None:
                        if stype in ("SAMPLE", "UPLOAD"):
                            # Loop video files cleanly
                            self._cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                            ok, grabbed = self._cap.read()
                        if not ok or grabbed is None:
                            self._release_capture()
                            self._status = "FALLBACK / DEMO MODE"
                            self._sync_camera_status(self._status)
                        else:
                            frame = grabbed
                    else:
                        frame = grabbed

                if frame is None:
                    annotated = self._render_fallback_frame(zone_name, self._status, occ, occ_mode)
                    detections = []
                else:
                    # Run person detection every 3rd frame to keep CPU usage very low
                    if frame_idx % 3 == 0:
                        detections = self.detector.detect(frame)
                        self._detections = detections
                        det_count = len(detections)
                        avg_conf = (
                            round(sum(d["confidence"] for d in detections) / det_count, 2)
                            if det_count > 0
                            else 0.0
                        )
                        self._last_cv_count = det_count
                        self._last_confidence = avg_conf
                        self._update_cv_state(det_count, avg_conf, occ_mode)
                    else:
                        detections = self._detections

                    display_count = self._last_cv_count if occ_mode == "AUTO_CV" else occ
                    annotated = self.detector.annotate_frame(
                        frame, detections, zone_name, display_count, occ_mode, self._status
                    )

                ok_jpg, buf = cv2.imencode(".jpg", annotated, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
                if ok_jpg:
                    with self._lock:
                        self._latest_jpeg = buf.tobytes()

                frame_idx += 1
                time.sleep(0.10)  # ~10 FPS smooth MJPEG stream
            except Exception:
                time.sleep(0.5)

        self._release_capture()

    def _sync_camera_status(self, status_text: str) -> None:
        now = db.utc_now_iso()
        with db.db_session() as conn:
            conn.execute(
                "UPDATE camera_sources SET status = ?, updated_at = ? WHERE zone_id = ?",
                (status_text, now, self.zone_id),
            )
            cat = "CAMERA_CONNECTED" if status_text == "CAMERA CONNECTED" else "CAMERA_STATUS"
            conn.execute(
                """
                INSERT INTO automation_events (zone_id, appliance_id, category, severity, description, created_at)
                VALUES (?, NULL, ?, 'INFO', ?, ?)
                """,
                (self.zone_id, cat, f"Camera status for zone #{self.zone_id}: {status_text}.", now),
            )

    def _update_cv_state(self, det_count: int, avg_conf: float, occ_mode: str) -> None:
        now = db.utc_now_iso()
        with db.db_session() as conn:
            conn.execute(
                """
                UPDATE camera_sources
                SET last_detected_count = ?, last_confidence = ?, updated_at = ?
                WHERE zone_id = ?
                """,
                (det_count, avg_conf, now, self.zone_id),
            )
            if occ_mode == "AUTO_CV":
                zone = conn.execute("SELECT name, occupancy FROM zones WHERE id = ?", (self.zone_id,)).fetchone()
                if zone and int(zone["occupancy"]) != det_count:
                    conn.execute(
                        "UPDATE zones SET occupancy = ?, updated_at = ? WHERE id = ?",
                        (det_count, now, self.zone_id),
                    )
                    conn.execute(
                        """
                        INSERT INTO occupancy_history (zone_id, occupancy, source, confidence, recorded_at)
                        VALUES (?, ?, 'AUTO_CV', ?, ?)
                        """,
                        (self.zone_id, det_count, avg_conf or 0.85, now),
                    )
                    ev_cat = "OCCUPANCY_DETECTED" if det_count > 0 else "OCCUPANCY_CLEARED"
                    conn.execute(
                        """
                        INSERT INTO automation_events (zone_id, appliance_id, category, severity, description, created_at)
                        VALUES (?, NULL, ?, 'INFO', ?, ?)
                        """,
                        (
                            self.zone_id,
                            ev_cat,
                            f"CV detected {det_count} person(s) in {zone['name']} (confidence {avg_conf:.2f}).",
                            now,
                        ),
                    )

    def get_latest_jpeg(self) -> bytes:
        self.touch()
        with self._lock:
            if self._latest_jpeg is not None:
                return self._latest_jpeg
        # Return instant placeholder frame on first request before worker completes 1st frame
        blank = self._render_fallback_frame(f"Zone {self.zone_id}", self._status, 0, "AUTO_CV")
        _, buf = cv2.imencode(".jpg", blank)
        return buf.tobytes()


class CameraManager:
    """Coordinates zone camera workers, stream config, and manual/auto occupancy controls."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._detector = PersonDetector()
        self._workers: Dict[int, _ZoneCameraWorker] = {}

    def ensure_sample_videos(self) -> None:
        generate_sample_videos()

    def _get_worker(self, zone_id: int) -> _ZoneCameraWorker:
        with self._lock:
            zid = int(zone_id)
            if zid not in self._workers:
                self._workers[zid] = _ZoneCameraWorker(zid, self._detector)
            return self._workers[zid]

    def process_video_once(self, zone_id: int) -> Dict:
        """Run single-frame CV detection on a zone's configured video (useful for API/tests)."""
        with db.db_session() as conn:
            zone = conn.execute("SELECT * FROM zones WHERE id = ?", (int(zone_id),)).fetchone()
            cam = conn.execute("SELECT * FROM camera_sources WHERE zone_id = ?", (int(zone_id),)).fetchone()
        if not zone or not cam:
            raise ValueError(f"Zone {zone_id} not found.")

        suri = cam["source_uri"]
        stype = cam["source_type"]
        detections: List[Dict] = []
        status_label = cam["status"]

        if stype in ("SAMPLE", "UPLOAD") and suri and Path(suri).exists():
            cap = cv2.VideoCapture(suri)
            ok, frame = cap.read()
            cap.release()
            if ok and frame is not None:
                detections = self._detector.detect(frame)
                status_label = "CAMERA CONNECTED" if stype == "UPLOAD" else "FALLBACK / DEMO MODE"

        worker = self._get_worker(int(zone_id))
        worker._update_cv_state(
            len(detections),
            round(sum(d["confidence"] for d in detections) / len(detections), 2) if detections else 0.0,
            zone["occupancy_mode"],
        )
        return {
            "zone_id": int(zone_id),
            "zone_name": zone["name"],
            "status": status_label,
            "detected_people": len(detections),
            "detections": detections,
        }

    def mjpeg_generator(self, zone_id: int):
        """Yield MJPEG multipart frames for Flask Response."""
        worker = self._get_worker(int(zone_id))
        worker.touch()
        for _ in range(600):  # Automatic stream lease; browser img reconnects seamlessly if needed
            jpg = worker.get_latest_jpeg()
            yield (
                b"--frame\r\n"
                b"Content-Type: image/jpeg\r\n\r\n" + jpg + b"\r\n"
            )
            time.sleep(0.12)

    def configure_camera(
        self,
        zone_id: int,
        source_type: str,
        source_uri: str = "",
        display_label: Optional[str] = None,
        auto_mode: bool = True,
    ) -> Dict:
        """Update a zone's camera source and trigger immediate worker reload."""
        stype, validated_uri = validate_stream_source(source_type, source_uri)
        now = db.utc_now_iso()
        label = (display_label or "").strip() or f"{stype} Camera Feed"

        with db.db_session() as conn:
            zone = conn.execute("SELECT id, name FROM zones WHERE id = ?", (int(zone_id),)).fetchone()
            if not zone:
                raise ValueError(f"Zone {zone_id} does not exist.")

            init_status = (
                "STREAM OFFLINE"
                if stype == "OFFLINE"
                else ("CAMERA CONNECTED" if stype in ("WEBCAM", "UPLOAD", "RTSP", "HTTP") else "FALLBACK / DEMO MODE")
            )
            conn.execute(
                """
                UPDATE camera_sources
                SET source_type = ?, source_uri = ?, display_label = ?, status = ?, updated_at = ?
                WHERE zone_id = ?
                """,
                (stype, validated_uri, label, init_status, now, int(zone_id)),
            )
            if auto_mode and stype != "OFFLINE":
                conn.execute(
                    "UPDATE zones SET occupancy_mode = 'AUTO_CV', updated_at = ? WHERE id = ?",
                    (now, int(zone_id)),
                )

            conn.execute(
                """
                INSERT INTO automation_events (zone_id, appliance_id, category, severity, description, created_at)
                VALUES (?, NULL, 'CAMERA_CONFIG', 'INFO', ?, ?)
                """,
                (int(zone_id), f"Configured {zone['name']} camera source as {stype} ({label}).", now),
            )

        # Wake worker & run immediate single pass for sample/upload so count reflects right away
        if stype in ("SAMPLE", "UPLOAD"):
            self.process_video_once(int(zone_id))
        worker = self._get_worker(int(zone_id))
        worker.touch()
        return self.get_zone_camera(int(zone_id))

    def get_zone_camera(self, zone_id: int) -> Dict:
        with db.db_session() as conn:
            row = conn.execute(
                """
                SELECT cs.*, z.name AS zone_name, z.occupancy, z.occupancy_mode
                FROM camera_sources cs
                JOIN zones z ON z.id = cs.zone_id
                WHERE cs.zone_id = ?
                """,
                (int(zone_id),),
            ).fetchone()
        if not row:
            raise ValueError(f"Camera for zone {zone_id} not found.")
        d = dict(row)
        d["source_uri_masked"] = mask_stream_uri(d.pop("source_uri", ""))
        return d

    def get_live_occupancy(self) -> List[Dict]:
        """Return live occupancy and camera status for all zones (without exposing secrets)."""
        with db.db_session() as conn:
            rows = conn.execute(
                """
                SELECT z.id AS zone_id, z.name AS zone_name, z.code, z.building, z.floor,
                       z.capacity, z.occupancy, z.occupancy_mode, z.grid_mode,
                       cs.source_type, cs.source_uri, cs.display_label, cs.status AS camera_status,
                       cs.last_detected_count, cs.last_confidence, cs.updated_at
                FROM zones z
                LEFT JOIN camera_sources cs ON cs.zone_id = z.id
                ORDER BY z.id
                """
            ).fetchall()

        result = []
        for r in rows:
            d = dict(r)
            d["source_uri_masked"] = mask_stream_uri(d.pop("source_uri", "") or "")
            d["utilization_pct"] = round(
                min(100.0, (d["occupancy"] / max(1, d["capacity"])) * 100.0), 1
            )
            result.append(d)
        return result

    def override_occupancy(self, zone_id: int, action: str = "set", value: Optional[int] = None) -> Dict:
        """Apply manual occupancy controls (+, -, C, A, or explicit count)."""
        act = (action or "set").lower().strip()
        now = db.utc_now_iso()

        with db.db_session() as conn:
            zone = conn.execute("SELECT * FROM zones WHERE id = ?", (int(zone_id),)).fetchone()
            cam = conn.execute("SELECT * FROM camera_sources WHERE zone_id = ?", (int(zone_id),)).fetchone()
            if not zone:
                raise ValueError(f"Zone {zone_id} not found.")

            old_occ = int(zone["occupancy"])
            new_occ = old_occ
            new_mode = "MANUAL"

            if act in ("+", "inc", "increment"):
                new_occ = old_occ + 1
            elif act in ("-", "dec", "decrement"):
                new_occ = max(0, old_occ - 1)
            elif act in ("c", "clear"):
                new_occ = 0
            elif act in ("a", "auto"):
                new_mode = "AUTO_CV"
                new_occ = int(cam["last_detected_count"]) if cam else old_occ
            elif act == "set":
                if value is None:
                    raise ValueError("value is required when action is 'set'.")
                new_occ = max(0, int(value))
            else:
                raise ValueError("Invalid action. Use increment, decrement, clear, auto, or set.")

            conn.execute(
                "UPDATE zones SET occupancy = ?, occupancy_mode = ?, updated_at = ? WHERE id = ?",
                (new_occ, new_mode, now, int(zone_id)),
            )
            conn.execute(
                """
                INSERT INTO occupancy_history (zone_id, occupancy, source, confidence, recorded_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (int(zone_id), new_occ, new_mode, 1.0 if new_mode == "MANUAL" else 0.88, now),
            )

            if new_occ != old_occ:
                ev_cat = "OCCUPANCY_DETECTED" if new_occ > 0 else "OCCUPANCY_CLEARED"
                conn.execute(
                    """
                    INSERT INTO automation_events (zone_id, appliance_id, category, severity, description, created_at)
                    VALUES (?, NULL, ?, 'INFO', ?, ?)
                    """,
                    (
                        int(zone_id),
                        ev_cat,
                        f"{zone['name']} occupancy updated from {old_occ} to {new_occ} ({new_mode}).",
                        now,
                    ),
                )
            elif act in ("a", "auto"):
                conn.execute(
                    """
                    INSERT INTO automation_events (zone_id, appliance_id, category, severity, description, created_at)
                    VALUES (?, NULL, 'OCCUPANCY_MODE', 'INFO', ?, ?)
                    """,
                    (int(zone_id), f"{zone['name']} returned to automatic CV occupancy detection.", now),
                )

        if act in ("a", "auto"):
            self.process_video_once(int(zone_id))

        return next(item for item in self.get_live_occupancy() if item["zone_id"] == int(zone_id))

    def shutdown(self) -> None:
        """Safely stop all camera threads and release OpenCV VideoCapture handles."""
        with self._lock:
            for worker in self._workers.values():
                worker.stop()
            self._workers.clear()


camera_manager = CameraManager()
