"""Flask backend application and REST API for Smart Energy Monitoring & Saving Advisor."""

import atexit
import json
from pathlib import Path
import threading
import time
from typing import Optional

from flask import Flask, Response, jsonify, render_template, request
from flask_cors import CORS
from werkzeug.utils import secure_filename

import config
import database as db
from modules import (
    anomaly_detector,
    appliance_manager,
    carbon_calculator,
    efficiency_scorer,
    prediction_engine,
    recommendation_engine,
    timetable_manager,
)
from modules.automation_engine import automation_engine
from modules.camera_manager import camera_manager
from modules.energy_engine import energy_engine
from modules.yolo_detector import yolo_detector
from modules.cv_classroom_analyzer import cv_classroom_analyzer

_BG_THREAD: Optional[threading.Thread] = None
_BG_STOP = threading.Event()
_BG_LOCK = threading.Lock()


def _background_loop() -> None:
    """Periodic 1-second simulation tick, automation evaluation, and anomaly check."""
    cycle = 0
    while not _BG_STOP.is_set():
        try:
            energy_engine.tick()
            automation_engine.evaluate()
            if cycle % 3 == 0:
                anomaly_detector.analyze_anomalies()
            cycle += 1
        except Exception:
            pass
        _BG_STOP.wait(1.0)


def start_background_worker() -> None:
    """Start the background simulation/automation thread if not already running."""
    global _BG_THREAD
    with _BG_LOCK:
        if _BG_THREAD is not None and _BG_THREAD.is_alive():
            return
        _BG_STOP.clear()
        _BG_THREAD = threading.Thread(target=_background_loop, name="semsa-sim-loop", daemon=True)
        _BG_THREAD.start()


def stop_background_worker() -> None:
    """Gracefully stop background simulation and camera threads."""
    _BG_STOP.set()
    if _BG_THREAD is not None and _BG_THREAD.is_alive():
        _BG_THREAD.join(timeout=2.0)
    camera_manager.shutdown()


def create_app(start_worker: bool = True) -> Flask:
    """Application factory initializing DB, sample videos, routes, and worker."""
    app = Flask(
        __name__,
        template_folder=str(config.TEMPLATES_DIR),
        static_folder=str(config.STATIC_DIR),
    )
    app.config["SECRET_KEY"] = config.SECRET_KEY
    app.config["MAX_CONTENT_LENGTH"] = config.MAX_CONTENT_LENGTH_BYTES
    CORS(app)

    db.init_db()
    camera_manager.ensure_sample_videos()
    anomaly_detector.analyze_anomalies()
    recommendation_engine.generate_recommendations()

    if start_worker:
        start_background_worker()

    def _error(message: str, code: int = 400):
        return jsonify({"ok": False, "error": message}), code

    # ------------------------------------------------------------------
    # Frontend entry point
    # ------------------------------------------------------------------
    @app.route("/")
    def index():
        return render_template("index.html", appliance_types=list(config.APPLIANCE_TYPES.keys()))

    @app.route("/api/health")
    def health():
        return jsonify({"ok": True, "status": "healthy", "simulation_mode": True})

    # ------------------------------------------------------------------
    # Dashboard aggregate endpoint
    # ------------------------------------------------------------------
    @app.route("/api/dashboard", methods=["GET"])
    def api_dashboard():
        live = energy_engine.get_live_snapshot()
        anomalies = anomaly_detector.analyze_anomalies()
        recs = recommendation_engine.get_recommendations()
        carbon = carbon_calculator.get_carbon_summary()
        auto_status = automation_engine.get_status()
        occupancy = camera_manager.get_live_occupancy()

        # Enrich zones with digital twin status color
        anomalous_zones = {a["zone_id"] for a in anomalies}
        occ_by_zone = {o["zone_id"]: o for o in occupancy}
        auto_by_zone = {z["zone_id"]: z for z in auto_status["zones"]}

        digital_twin_zones = []
        for z in live["zones"]:
            zid = z["id"]
            cam_info = occ_by_zone.get(zid, {})
            auto_info = auto_by_zone.get(zid, {})
            cam_status = cam_info.get("camera_status", "FALLBACK / DEMO MODE")

            if zid in anomalous_zones:
                twin_status = "WASTE_DETECTED"  # RED
            elif cam_status == "STREAM OFFLINE" and z["occupancy_mode"] == "AUTO_CV":
                twin_status = "CAMERA_OFFLINE"  # GREY
            elif auto_info.get("vacancy_timer_active"):
                twin_status = "GRACE_PERIOD"  # YELLOW
            elif z["grid_mode"] == "POWER_SAVER":
                twin_status = "POWER_SAVER"  # BLUE
            elif z["occupancy"] > 0:
                twin_status = "OCCUPIED"  # GREEN
            else:
                twin_status = "POWER_SAVER"

            digital_twin_zones.append(
                {
                    **z,
                    "twin_status": twin_status,
                    "camera_status": cam_status,
                    "vacancy_timer_active": auto_info.get("vacancy_timer_active", False),
                    "vacancy_remaining_seconds": auto_info.get("vacancy_remaining_seconds", 0),
                    "utilization_pct": cam_info.get("utilization_pct", 0.0),
                }
            )

        return jsonify(
            {
                "ok": True,
                "simulation_mode": True,
                "kpis": {
                    "total_zones": live["total_zones"],
                    "total_appliances": live["total_appliances"],
                    "active_appliances": live["active_appliances"],
                    "standby_appliances": live["standby_appliances"],
                    "total_power_watts": live["total_power_watts"],
                    "today_energy_kwh": live["today_energy_kwh"],
                    "today_cost_inr": live["today_cost_inr"],
                    "today_saved_kwh": live["today_saved_kwh"],
                    "today_money_saved_inr": live["today_money_saved_inr"],
                    "detected_anomalies": len(anomalies),
                    "co2_avoided_kg": carbon["today_co2_avoided_kg"],
                },
                "live": live,
                "digital_twin_zones": digital_twin_zones,
                "anomalies": anomalies[:8],
                "recommendations": recs[:6],
                "carbon": carbon,
                "automation": auto_status,
            }
        )

    # ------------------------------------------------------------------
    # Zones
    # ------------------------------------------------------------------
    @app.route("/api/zones", methods=["GET", "POST"])
    def api_zones():
        if request.method == "GET":
            live = energy_engine.get_live_snapshot()
            return jsonify({"ok": True, "zones": live["zones"]})

        data = request.get_json(silent=True) or {}
        name = (data.get("name") or "").strip()
        building = (data.get("building") or "Main Academic Block").strip()
        zone_type = (data.get("zone_type") or "Classroom").strip()
        code = (data.get("code") or f"RM-{int(time.time()) % 1000}").strip()
        try:
            floor = int(data.get("floor", 1))
            capacity = max(1, int(data.get("capacity", 40)))
            baseline_watts = max(50.0, float(data.get("baseline_watts", 600.0)))
        except (TypeError, ValueError):
            return _error("Invalid numeric value for floor, capacity, or baseline_watts.")

        if not name or len(name) > 80:
            return _error("Zone name must be between 1 and 80 characters.")

        now = db.utc_now_iso()
        try:
            with db.db_session() as conn:
                cur = conn.execute(
                    """
                    INSERT INTO zones (
                        name, code, building, floor, zone_type, capacity, area_sqft,
                        occupancy, occupancy_mode, grid_mode, vacancy_started_at,
                        baseline_watts, grid_x, grid_y, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 900.0, 0, 'MANUAL', 'POWER_SAVER', ?, ?, 0, 2, ?, ?)
                    """,
                    (name, code, building, floor, zone_type, capacity, now, baseline_watts, now, now),
                )
                zid = cur.lastrowid
                conn.execute(
                    """
                    INSERT INTO camera_sources (
                        zone_id, source_type, source_uri, display_label, status,
                        detection_enabled, last_detected_count, last_confidence, updated_at
                    ) VALUES (?, 'SAMPLE', ?, ?, 'FALLBACK / DEMO MODE', 1, 0, 0.0, ?)
                    """,
                    (zid, str(config.SAMPLE_VIDEOS_DIR / "classroom_demo.mp4"), f"Sample CCTV ({code})", now),
                )
                conn.execute(
                    """
                    INSERT INTO automation_events (zone_id, appliance_id, category, severity, description, created_at)
                    VALUES (?, NULL, 'ZONE', 'INFO', ?, ?)
                    """,
                    (zid, f"Added campus zone {name} ({building}, Floor {floor}).", now),
                )
        except Exception as exc:
            return _error(f"Could not create zone: {exc}", 400)

        live = energy_engine.get_live_snapshot()
        created = next((z for z in live["zones"] if z["id"] == zid), None)
        return jsonify({"ok": True, "zone": created}), 201

    # ------------------------------------------------------------------
    # Occupancy & Camera Intelligence
    # ------------------------------------------------------------------
    @app.route("/api/live-occupancy", methods=["GET"])
    def api_live_occupancy():
        return jsonify({"ok": True, "zones": camera_manager.get_live_occupancy()})

    @app.route("/api/occupancy/override", methods=["POST"])
    def api_occupancy_override():
        data = request.get_json(silent=True) or {}
        zone_id = data.get("zone_id")
        action = data.get("action", "set")
        value = data.get("value")
        if zone_id is None:
            return _error("zone_id is required.")
        try:
            updated = camera_manager.override_occupancy(int(zone_id), action=str(action), value=value)
            automation_engine.evaluate()
            anomaly_detector.analyze_anomalies()
            return jsonify({"ok": True, "zone": updated})
        except (TypeError, ValueError) as exc:
            return _error(str(exc), 400)

    @app.route("/api/video-feed/<int:zone_id>", methods=["GET"])
    def api_video_feed(zone_id: int):
        return Response(
            camera_manager.mjpeg_generator(zone_id),
            mimetype="multipart/x-mixed-replace; boundary=frame",
        )

    @app.route("/api/camera/configure", methods=["POST"])
    def api_camera_configure():
        if request.content_type and "multipart/form-data" in request.content_type:
            zone_id = request.form.get("zone_id")
            if not zone_id:
                return _error("zone_id is required.")
            file = request.files.get("video")
            if not file or not file.filename:
                return _error("Video file is required.")
            safe_name = secure_filename(file.filename)
            ext = Path(safe_name).suffix.lower()
            if ext not in config.ALLOWED_VIDEO_EXTENSIONS:
                return _error(
                    f"Unsupported video format '{ext}'. Allowed: {', '.join(sorted(config.ALLOWED_VIDEO_EXTENSIONS))}."
                )
            save_path = (config.UPLOAD_FOLDER / f"zone_{int(zone_id)}_{safe_name}").resolve()
            file.save(str(save_path))
            try:
                cam = camera_manager.configure_camera(
                    int(zone_id),
                    source_type="UPLOAD",
                    source_uri=str(save_path),
                    display_label=f"Uploaded: {safe_name}",
                    auto_mode=True,
                )
                return jsonify({"ok": True, "camera": cam})
            except ValueError as exc:
                return _error(str(exc), 400)

        data = request.get_json(silent=True) or {}
        zone_id = data.get("zone_id")
        if zone_id is None:
            return _error("zone_id is required.")
        try:
            cam = camera_manager.configure_camera(
                int(zone_id),
                source_type=data.get("source_type", "SAMPLE"),
                source_uri=data.get("source_uri", ""),
                display_label=data.get("display_label"),
                auto_mode=bool(data.get("auto_mode", True)),
            )
            return jsonify({"ok": True, "camera": cam})
        except (TypeError, ValueError) as exc:
            return _error(str(exc), 400)

    @app.route("/api/camera/<int:zone_id>/detect", methods=["POST"])
    def api_camera_detect(zone_id: int):
        try:
            res = camera_manager.process_video_once(zone_id)
            automation_engine.evaluate()
            return jsonify({"ok": True, **res})
        except ValueError as exc:
            return _error(str(exc), 404)

    # ------------------------------------------------------------------
    # Real-Time Laptop Webcam YOLO Person Detection
    # ------------------------------------------------------------------
    _webcam_last_log: dict[int, tuple[float, int]] = {}

    @app.route("/api/webcam/detect", methods=["POST"])
    def api_webcam_detect():
        if request.content_type and "multipart/form-data" in request.content_type:
            zone_id_raw = request.form.get("zone_id")
            file = request.files.get("frame")
            if not zone_id_raw or not file:
                return _error("zone_id and frame are required.")
            zone_id = int(zone_id_raw)
            frame_payload = file.read()
        else:
            data = request.get_json(silent=True) or {}
            if data.get("zone_id") is None or not data.get("image"):
                return _error("zone_id and image are required.")
            zone_id = int(data["zone_id"])
            frame_payload = data["image"]

        try:
            frame = yolo_detector.decode_frame(frame_payload)
            det = cv_classroom_analyzer.analyze_frame(zone_id, frame)
        except ValueError as exc:
            return _error(str(exc), 400)
        except RuntimeError as exc:
            now = db.utc_now_iso()
            with db.db_session() as conn:
                conn.execute(
                    "UPDATE camera_sources SET status = 'Error', updated_at = ? WHERE zone_id = ?",
                    (now, zone_id),
                )
            return _error(str(exc), 503)

        count = int(det["count"])
        occ_status = det["occupancy_status"]
        avg_conf = float(det["avg_confidence"])
        zone_counts = det["zone_counts"]
        light_est = det["light_estimate"]
        daylight_est = det["daylight_estimate"]
        fan_est = det["fan_estimate"]
        other_apps = det["other_appliances"]
        cv_wastage_alerts = det["cv_wastage_alerts"]
        now_iso = db.utc_now_iso()
        local_ts = db.local_now().strftime("%Y-%m-%d %H:%M:%S")

        with db.db_session() as conn:
            zone = conn.execute("SELECT * FROM zones WHERE id = ?", (zone_id,)).fetchone()
            if not zone:
                return _error(f"Classroom/Zone {zone_id} not found.", 404)
            old_occ = int(zone["occupancy"])

            conn.execute(
                "UPDATE zones SET occupancy = ?, occupancy_mode = 'WEBCAM_YOLO', updated_at = ? WHERE id = ?",
                (count, now_iso, zone_id),
            )
            conn.execute(
                """
                UPDATE camera_sources
                SET source_type = 'LAPTOP_WEBCAM', source_uri = 'browser://getUserMedia',
                    display_label = 'Laptop Built-in Webcam (YOLO)', status = 'Connected',
                    last_detected_count = ?, last_confidence = ?, updated_at = ?
                WHERE zone_id = ?
                """,
                (count, avg_conf, now_iso, zone_id),
            )

            # Record occupancy_history & cv_observations whenever count changes or every 2 seconds
            prev_ts, prev_cnt = _webcam_last_log.get(zone_id, (0.0, -1))
            now_mono = time.monotonic()
            if count != prev_cnt or (now_mono - prev_ts) >= 2.0:
                conn.execute(
                    """
                    INSERT INTO occupancy_history (zone_id, occupancy, source, camera_status, confidence, recorded_at)
                    VALUES (?, ?, 'LAPTOP_WEBCAM', 'Connected', ?, ?)
                    """,
                    (zone_id, count, avg_conf or 1.0, now_iso),
                )
                conn.execute(
                    """
                    INSERT INTO cv_observations (
                        zone_id, total_people, front_count, middle_count, back_count, teacher_count,
                        light_status, light_confidence, fan_status, fan_confidence,
                        daylight_status, daylight_confidence, daylight_brightness,
                        detected_appliances_json, cv_wastage_alert, camera_status,
                        detection_confidence, recorded_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Connected', ?, ?)
                    """,
                    (
                        zone_id,
                        count,
                        zone_counts["front"],
                        zone_counts["middle"],
                        zone_counts["back"],
                        zone_counts.get("teacher", 0),
                        light_est["status"],
                        light_est["confidence"],
                        fan_est["status"],
                        fan_est["confidence"],
                        daylight_est["status"],
                        daylight_est["confidence"],
                        daylight_est["window_brightness"],
                        json.dumps(other_apps),
                        " | ".join(cv_wastage_alerts),
                        avg_conf,
                        now_iso,
                    ),
                )
                _webcam_last_log[zone_id] = (now_mono, count)

            if count != old_occ:
                ev_cat = "OCCUPANCY_DETECTED" if count > 0 else "OCCUPANCY_CLEARED"
                conn.execute(
                    """
                    INSERT INTO automation_events (zone_id, appliance_id, category, severity, description, created_at)
                    VALUES (?, NULL, ?, 'INFO', ?, ?)
                    """,
                    (
                        zone_id,
                        ev_cat,
                        (
                            f"Laptop Webcam YOLO detected {count} person(s) in {zone['name']} "
                            f"(Front:{zone_counts['front']}, Middle:{zone_counts['middle']}, "
                            f"Back:{zone_counts['back']}, Teacher:{zone_counts.get('teacher', 0)})."
                        ),
                        now_iso,
                    ),
                )

        auto_status = automation_engine.evaluate()
        anomalies = anomaly_detector.analyze_anomalies()
        recs = recommendation_engine.generate_recommendations()
        zone_auto = next((z for z in auto_status["zones"] if z["zone_id"] == zone_id), {})
        zone_apps = appliance_manager.list_appliances(zone_id=zone_id)

        return jsonify(
            {
                "ok": True,
                "zone_id": zone_id,
                "zone_name": zone["name"],
                "count": count,
                "raw_frame_count": det.get("raw_frame_count", count),
                "occlusion_guard_active": det.get("occlusion_guard_active", False),
                "state_duration_seconds": det.get("state_duration_seconds", 0.0),
                "occupancy_status": occ_status,
                "zone_counts": zone_counts,
                "zone_occupied": det["zone_occupied"],
                "heatmap_grid": det["heatmap_grid"],
                "zone_config": det["zone_config"],
                "light_estimate": light_est,
                "daylight_estimate": daylight_est,
                "fan_estimate": fan_est,
                "other_appliances": other_apps,
                "cv_wastage_alerts": cv_wastage_alerts,
                "camera_status": "Connected",
                "detection_source": "LAPTOP_WEBCAM",
                "timestamp": local_ts,
                "iso_timestamp": now_iso,
                "avg_confidence": avg_conf,
                "frame_width": det["frame_width"],
                "frame_height": det["frame_height"],
                "detections": det["detections"],
                "model": det["model"],
                "automation": zone_auto,
                "zone_appliances": zone_apps,
                "zone_anomalies": [a for a in anomalies if a["zone_id"] == zone_id],
                "zone_recommendations": [r for r in recs if r["zone_id"] == zone_id],
            }
        )

    @app.route("/api/webcam/disconnect", methods=["POST"])
    def api_webcam_disconnect():
        data = request.get_json(silent=True) or {}
        zone_id = data.get("zone_id")
        if zone_id is None:
            return _error("zone_id is required.")
        status = str(data.get("camera_status") or "Disconnected").strip()
        if status not in ("Disconnected", "Error"):
            status = "Disconnected"
        err_msg = str(data.get("error_message") or "").strip()[:240]
        now_iso = db.utc_now_iso()

        with db.db_session() as conn:
            zone = conn.execute("SELECT id, name, occupancy FROM zones WHERE id = ?", (int(zone_id),)).fetchone()
            if not zone:
                return _error(f"Classroom/Zone {zone_id} not found.", 404)
            conn.execute(
                "UPDATE camera_sources SET status = ?, updated_at = ? WHERE zone_id = ?",
                (status, now_iso, int(zone_id)),
            )
            conn.execute(
                """
                INSERT INTO occupancy_history (zone_id, occupancy, source, camera_status, confidence, recorded_at)
                VALUES (?, ?, 'LAPTOP_WEBCAM', ?, 0.0, ?)
                """,
                (int(zone_id), int(zone["occupancy"]), status, now_iso),
            )
            desc = (
                f"Laptop webcam {status.lower()} for {zone['name']}"
                + (f": {err_msg}" if err_msg else ".")
            )
            conn.execute(
                """
                INSERT INTO automation_events (zone_id, appliance_id, category, severity, description, created_at)
                VALUES (?, NULL, 'CAMERA_STATUS', ?, ?, ?)
                """,
                (int(zone_id), "HIGH" if status == "Error" else "INFO", desc, now_iso),
            )

        cv_classroom_analyzer.reset_zone_state(int(zone_id))
        return jsonify({"ok": True, "zone_id": int(zone_id), "camera_status": status})

    @app.route("/api/webcam/report", methods=["GET"])
    def api_webcam_report():
        zone_id = request.args.get("zone_id", type=int)
        limit = max(1, min(200, request.args.get("limit", default=40, type=int)))
        with db.db_session() as conn:
            if zone_id:
                history_rows = conn.execute(
                    """
                    SELECT oh.*, z.name AS zone_name
                    FROM occupancy_history oh
                    JOIN zones z ON z.id = oh.zone_id
                    WHERE oh.zone_id = ?
                    ORDER BY oh.id DESC
                    LIMIT ?
                    """,
                    (zone_id, limit),
                ).fetchall()
            else:
                history_rows = conn.execute(
                    """
                    SELECT oh.*, z.name AS zone_name
                    FROM occupancy_history oh
                    JOIN zones z ON z.id = oh.zone_id
                    ORDER BY oh.id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()

            summary_rows = conn.execute(
                """
                SELECT z.id AS zone_id, z.name AS zone_name, z.occupancy AS current_occupancy,
                       z.occupancy_mode, COALESCE(cs.status, 'Disconnected') AS camera_status,
                       COUNT(CASE WHEN oh.source = 'LAPTOP_WEBCAM' THEN 1 END) AS webcam_readings,
                       COALESCE(MAX(CASE WHEN oh.source = 'LAPTOP_WEBCAM' THEN oh.occupancy END), 0) AS peak_webcam_count,
                       COALESCE(ROUND(AVG(CASE WHEN oh.source = 'LAPTOP_WEBCAM' THEN oh.occupancy END), 1), 0.0) AS avg_webcam_count
                FROM zones z
                LEFT JOIN camera_sources cs ON cs.zone_id = z.id
                LEFT JOIN occupancy_history oh ON oh.zone_id = z.id
                GROUP BY z.id
                ORDER BY z.id
                """
            ).fetchall()

        return jsonify(
            {
                "ok": True,
                "history": [dict(r) for r in history_rows],
                "summary": [dict(r) for r in summary_rows],
            }
        )

    @app.route("/api/webcam/cv-report", methods=["GET"])
    def api_webcam_cv_report():
        zone_id = request.args.get("zone_id", type=int)
        limit = max(1, min(200, request.args.get("limit", default=40, type=int)))
        with db.db_session() as conn:
            if zone_id:
                obs_rows = conn.execute(
                    """
                    SELECT cv.*, z.name AS zone_name
                    FROM cv_observations cv
                    JOIN zones z ON z.id = cv.zone_id
                    WHERE cv.zone_id = ?
                    ORDER BY cv.id DESC
                    LIMIT ?
                    """,
                    (zone_id, limit),
                ).fetchall()
            else:
                obs_rows = conn.execute(
                    """
                    SELECT cv.*, z.name AS zone_name
                    FROM cv_observations cv
                    JOIN zones z ON z.id = cv.zone_id
                    ORDER BY cv.id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()

        observations = []
        for r in obs_rows:
            d = dict(r)
            try:
                d["detected_appliances"] = json.loads(d.pop("detected_appliances_json", "[]"))
            except Exception:
                d["detected_appliances"] = []
            observations.append(d)

        return jsonify({"ok": True, "observations": observations})

    @app.route("/api/webcam/zone-config", methods=["GET", "POST"])
    def api_webcam_zone_config():
        if request.method == "GET":
            zone_id = request.args.get("zone_id", default=1, type=int)
            return jsonify(
                {
                    "ok": True,
                    "config": cv_classroom_analyzer.get_zone_config(zone_id),
                    "heatmap_grid": cv_classroom_analyzer.get_heatmap(zone_id),
                }
            )
        data = request.get_json(silent=True) or {}
        if data.get("zone_id") is None:
            return _error("zone_id is required.")
        try:
            cfg = cv_classroom_analyzer.update_zone_config(int(data["zone_id"]), data)
            return jsonify({"ok": True, "config": cfg})
        except (TypeError, ValueError) as exc:
            return _error(str(exc), 400)

    # ------------------------------------------------------------------
    # Timetable Intelligence
    # ------------------------------------------------------------------
    @app.route("/api/timetables", methods=["GET", "POST"])
    def api_timetables():
        if request.method == "GET":
            zone_id = request.args.get("zone_id", type=int)
            return jsonify(
                {
                    "ok": True,
                    "timetables": timetable_manager.list_timetables(zone_id=zone_id),
                    "compliance": timetable_manager.evaluate_all_schedules(),
                }
            )
        data = request.get_json(silent=True) or {}
        try:
            created = timetable_manager.add_timetable_entry(
                zone_id=int(data["zone_id"]),
                subject=data.get("subject", ""),
                start_time=data.get("start_time", ""),
                end_time=data.get("end_time", ""),
                day_of_week=data.get("day_of_week", "ALL"),
                is_free_period=bool(data.get("is_free_period", False)),
                is_holiday=bool(data.get("is_holiday", False)),
                manual_occupancy_override=data.get("manual_occupancy_override"),
                notes=data.get("notes", ""),
            )
            anomaly_detector.analyze_anomalies()
            return jsonify({"ok": True, "entry": created}), 201
        except KeyError:
            return _error("zone_id, subject, start_time, and end_time are required.")
        except (TypeError, ValueError) as exc:
            return _error(str(exc), 400)

    @app.route("/api/timetables/<int:entry_id>", methods=["PATCH", "DELETE"])
    def api_timetable_item(entry_id: int):
        if request.method == "DELETE":
            ok = timetable_manager.delete_timetable_entry(entry_id)
            if not ok:
                return _error(f"Timetable entry {entry_id} not found.", 404)
            anomaly_detector.analyze_anomalies()
            return jsonify({"ok": True, "deleted_id": entry_id})

        data = request.get_json(silent=True) or {}
        try:
            updated = timetable_manager.update_timetable_entry(entry_id, data)
            anomaly_detector.analyze_anomalies()
            return jsonify({"ok": True, "entry": updated})
        except (TypeError, ValueError) as exc:
            code = 404 if "not found" in str(exc).lower() else 400
            return _error(str(exc), code)

    @app.route("/api/timetables/compliance", methods=["GET"])
    def api_timetable_compliance():
        return jsonify({"ok": True, "compliance": timetable_manager.evaluate_all_schedules()})

    # ------------------------------------------------------------------
    # Classroom Energy Efficiency Score
    # ------------------------------------------------------------------
    @app.route("/api/efficiency", methods=["GET"])
    def api_efficiency():
        return jsonify({"ok": True, **efficiency_scorer.compute_efficiency_scores(persist=True)})

    # ------------------------------------------------------------------
    # Advanced Campus Command Centre
    # ------------------------------------------------------------------
    @app.route("/api/command-centre", methods=["GET"])
    def api_command_centre():
        zone_id = request.args.get("zone_id", type=int)
        building = request.args.get("building") or None
        date_str = request.args.get("date") or None
        severity = request.args.get("severity") or None

        live = energy_engine.get_live_snapshot()
        anomalies = anomaly_detector.get_anomalies(
            status="ACTIVE", zone_id=zone_id, building=building, severity=severity, date_str=date_str
        )
        eff = efficiency_scorer.compute_efficiency_scores(persist=False)
        compliance = timetable_manager.evaluate_all_schedules()
        recs = recommendation_engine.get_recommendations()
        what_if = energy_engine.compute_what_if(save_history=False)

        with db.db_session() as conn:
            cv_rows = conn.execute(
                """
                SELECT cv.*, z.name AS zone_name, z.building
                FROM cv_observations cv
                JOIN zones z ON z.id = cv.zone_id
                INNER JOIN (
                    SELECT zone_id, MAX(id) AS max_id
                    FROM cv_observations
                    GROUP BY zone_id
                ) latest ON latest.max_id = cv.id
                """
            ).fetchall()

        cv_by_zone = {r["zone_id"]: dict(r) for r in cv_rows}
        comp_by_zone = {c["zone_id"]: c for c in compliance}
        eff_by_zone = {c["zone_id"]: c for c in eff["classrooms"]}

        classrooms = []
        for z in live["zones"]:
            zid = z["id"]
            if zone_id and zid != zone_id:
                continue
            if building and z["building"] != building:
                continue
            cv = cv_by_zone.get(zid, {})
            sc = comp_by_zone.get(zid, {})
            ef = eff_by_zone.get(zid, {})
            classrooms.append(
                {
                    "zone_id": zid,
                    "zone_name": z["name"],
                    "code": z["code"],
                    "building": z["building"],
                    "occupancy": z["occupancy"],
                    "occupancy_mode": z["occupancy_mode"],
                    "grid_mode": z["grid_mode"],
                    "power_watts": z["power_watts"],
                    "heatmap_grid": cv_classroom_analyzer.get_heatmap(zid),
                    "zone_counts": {
                        "front": cv.get("front_count", 0),
                        "middle": cv.get("middle_count", 0),
                        "back": cv.get("back_count", 0),
                        "teacher": cv.get("teacher_count", 0),
                    },
                    "light_status": cv.get("light_status", "UNCERTAIN"),
                    "fan_status": cv.get("fan_status", "UNCERTAIN"),
                    "daylight_status": cv.get("daylight_status", "UNCERTAIN"),
                    "schedule_status": sc.get("schedule_status", "NO_SCHEDULE"),
                    "schedule_compliant": sc.get("compliant", True),
                    "efficiency_score": ef.get("score", 100.0),
                    "efficiency_grade": ef.get("grade", "A"),
                }
            )

        filtered_recs = [
            r
            for r in recs
            if (not zone_id or r.get("zone_id") == zone_id)
            and (not building or any(c["zone_id"] == r.get("zone_id") for c in classrooms))
        ]

        waste_totals: dict[str, float] = {}
        for a in anomalies:
            waste_totals[a["zone_name"]] = waste_totals.get(a["zone_name"], 0.0) + float(a.get("estimated_wasted_cost") or 0.0)
        highest_waste_zone = max(waste_totals.items(), key=lambda x: x[1])[0] if waste_totals else "None"
        carbon = carbon_calculator.get_carbon_summary()

        return jsonify(
            {
                "ok": True,
                "filters": {"zone_id": zone_id, "building": building, "date": date_str, "severity": severity},
                "summary": {
                    "total_classrooms": len(classrooms),
                    "current_occupancy": sum(c["occupancy"] for c in classrooms),
                    "active_alerts": len(anomalies),
                    "estimated_daily_kwh": live["today_energy_kwh"],
                    "estimated_daily_cost_inr": live["today_cost_inr"],
                    "today_co2_emitted_kg": carbon["today_co2_emitted_kg"],
                    "today_co2_avoided_kg": carbon["today_co2_avoided_kg"],
                    "highest_wastage_zone": highest_waste_zone,
                    "best_performing_classroom": eff["best_performing"]["zone_name"] if eff.get("best_performing") else "--",
                },
                "classrooms": classrooms,
                "alerts": anomalies,
                "efficiency": eff,
                "recommendations": filtered_recs[:8],
                "projected_savings": what_if,
            }
        )

    # ------------------------------------------------------------------
    # Appliances
    # ------------------------------------------------------------------
    @app.route("/api/appliances", methods=["GET", "POST"])
    def api_appliances():
        if request.method == "GET":
            zone_id = request.args.get("zone_id", type=int)
            app_type = request.args.get("appliance_type")
            return jsonify(
                {
                    "ok": True,
                    "simulation_mode": True,
                    "appliance_catalog": config.APPLIANCE_TYPES,
                    "appliances": appliance_manager.list_appliances(zone_id=zone_id, appliance_type=app_type),
                }
            )

        data = request.get_json(silent=True) or {}
        try:
            created = appliance_manager.add_appliance(
                zone_id=int(data["zone_id"]),
                name=data.get("name", ""),
                appliance_type=data.get("appliance_type", "Other"),
                rated_watts=data.get("rated_watts"),
                standby_watts=data.get("standby_watts"),
                control_mode=data.get("control_mode", "AUTO"),
                status=data.get("status", "OFF"),
            )
            anomaly_detector.analyze_anomalies()
            return jsonify({"ok": True, "appliance": created}), 201
        except KeyError:
            return _error("zone_id, name, and appliance_type are required.")
        except (TypeError, ValueError) as exc:
            return _error(str(exc), 400)

    @app.route("/api/appliances/<int:appliance_id>/control", methods=["POST"])
    def api_control_appliance(appliance_id: int):
        data = request.get_json(silent=True) or {}
        try:
            updated = appliance_manager.control_appliance(
                appliance_id=appliance_id,
                status=data.get("status"),
                control_mode=data.get("control_mode"),
                rated_watts=data.get("rated_watts"),
                standby_watts=data.get("standby_watts"),
                operating_hours=data.get("operating_hours"),
                name=data.get("name"),
                triggered_by="USER",
            )
            anomaly_detector.analyze_anomalies()
            return jsonify({"ok": True, "appliance": updated, "live": energy_engine.get_live_snapshot()})
        except (TypeError, ValueError) as exc:
            code = 404 if "not found" in str(exc).lower() else 400
            return _error(str(exc), code)

    @app.route("/api/appliances/<int:appliance_id>", methods=["DELETE"])
    def api_delete_appliance(appliance_id: int):
        removed = appliance_manager.remove_appliance(appliance_id)
        if not removed:
            return _error(f"Appliance {appliance_id} not found.", 404)
        anomaly_detector.analyze_anomalies()
        return jsonify({"ok": True, "deleted_id": appliance_id})

    # ------------------------------------------------------------------
    # Energy telemetry, analytics & what-if
    # ------------------------------------------------------------------
    @app.route("/api/energy/live", methods=["GET"])
    def api_energy_live():
        return jsonify({"ok": True, **energy_engine.get_live_snapshot()})

    @app.route("/api/energy/analytics", methods=["GET"])
    def api_energy_analytics():
        zone_id = request.args.get("zone_id", type=int)
        appliance_type = request.args.get("appliance_type") or None
        date_str = request.args.get("date") or None
        return jsonify(
            {
                "ok": True,
                **energy_engine.get_energy_analytics(
                    zone_id=zone_id, appliance_type=appliance_type, date_str=date_str
                ),
            }
        )

    @app.route("/api/energy/history", methods=["GET"])
    def api_energy_history():
        zone_id = request.args.get("zone_id", type=int)
        limit = request.args.get("limit", default=100, type=int)
        return jsonify({"ok": True, "records": energy_engine.get_energy_history(zone_id=zone_id, limit=limit)})

    @app.route("/api/energy/what-if", methods=["POST"])
    def api_energy_what_if():
        data = request.get_json(silent=True) or {}
        try:
            res = energy_engine.compute_what_if(
                lights_off_minutes=float(data.get("lights_off_minutes", 5)),
                fans_off_minutes=float(data.get("fans_off_minutes", 10)),
                ac_reduction_pct=float(data.get("ac_reduction_pct", 20)),
                power_saver_unused=bool(data.get("power_saver_unused", True)),
                vacancy_grace_minutes=data.get("vacancy_grace_minutes"),
                fan_hours_per_day=float(data.get("fan_hours_per_day", 6.0)),
                lighting_policy=str(data.get("lighting_policy", "auto_off")),
                schedule_hours_per_day=float(data.get("schedule_hours_per_day", 8.0)),
                appliance_watts_scale=float(data.get("appliance_watts_scale", 1.0)),
                save_history=bool(data.get("save_history", False)),
            )
            return jsonify({"ok": True, **res})
        except (TypeError, ValueError) as exc:
            return _error(str(exc), 400)

    @app.route("/api/energy/what-if/history", methods=["GET"])
    def api_energy_what_if_history():
        with db.db_session() as conn:
            rows = [
                dict(r)
                for r in conn.execute("SELECT * FROM what_if_simulations ORDER BY id DESC LIMIT 25").fetchall()
            ]
        return jsonify({"ok": True, "simulations": rows})

    # ------------------------------------------------------------------
    # Anomaly detection
    # ------------------------------------------------------------------
    @app.route("/api/anomalies", methods=["GET"])
    def api_anomalies():
        status = (request.args.get("status") or "ACTIVE").upper()
        zone_id = request.args.get("zone_id", type=int)
        building = request.args.get("building") or None
        severity = request.args.get("severity") or None
        date_str = request.args.get("date") or None
        return jsonify(
            {
                "ok": True,
                "anomalies": anomaly_detector.get_anomalies(
                    status=status,
                    zone_id=zone_id,
                    building=building,
                    severity=severity,
                    date_str=date_str,
                ),
            }
        )

    @app.route("/api/anomalies/analyze", methods=["POST"])
    def api_anomalies_analyze():
        items = anomaly_detector.analyze_anomalies()
        return jsonify({"ok": True, "anomalies": items, "count": len(items)})

    # ------------------------------------------------------------------
    # AI Saving Advisor & Recommendations
    # ------------------------------------------------------------------
    @app.route("/api/recommendations", methods=["GET"])
    def api_recommendations():
        return jsonify({"ok": True, "recommendations": recommendation_engine.get_recommendations()})

    @app.route("/api/recommendations/generate", methods=["POST"])
    def api_recommendations_generate():
        recs = recommendation_engine.generate_recommendations()
        return jsonify({"ok": True, "recommendations": recs, "count": len(recs)})

    @app.route("/api/advisor/chat", methods=["POST"])
    def api_advisor_chat():
        data = request.get_json(silent=True) or {}
        try:
            res = recommendation_engine.answer_question(data.get("question", ""))
            return jsonify({"ok": True, **res})
        except ValueError as exc:
            return _error(str(exc), 400)

    # ------------------------------------------------------------------
    # Predictive analytics & Carbon footprint
    # ------------------------------------------------------------------
    @app.route("/api/predictions", methods=["GET"])
    def api_predictions():
        return jsonify({"ok": True, **prediction_engine.generate_predictions()})

    @app.route("/api/carbon", methods=["GET"])
    def api_carbon():
        return jsonify({"ok": True, **carbon_calculator.get_carbon_summary()})

    # ------------------------------------------------------------------
    # Automation control & settings
    # ------------------------------------------------------------------
    @app.route("/api/automation/status", methods=["GET"])
    def api_automation_status():
        return jsonify({"ok": True, **automation_engine.get_status()})

    @app.route("/api/automation/control", methods=["POST"])
    def api_automation_control():
        data = request.get_json(silent=True) or {}
        action = (data.get("action") or "").lower().strip()
        now = db.utc_now_iso()

        if action == "start_simulation":
            energy_engine.reset_clock()
            db.update_settings({"simulation_running": "true"})
            with db.db_session() as conn:
                conn.execute(
                    "INSERT INTO automation_events (zone_id, appliance_id, category, severity, description, created_at) VALUES (NULL, NULL, 'SIMULATION', 'INFO', 'Simulation started.', ?)",
                    (now,),
                )
            return jsonify({"ok": True, "simulation_running": True, "automation": automation_engine.get_status()})

        if action == "pause_simulation":
            energy_engine.tick()
            db.update_settings({"simulation_running": "false"})
            with db.db_session() as conn:
                conn.execute(
                    "INSERT INTO automation_events (zone_id, appliance_id, category, severity, description, created_at) VALUES (NULL, NULL, 'SIMULATION', 'INFO', 'Simulation paused.', ?)",
                    (now,),
                )
            return jsonify({"ok": True, "simulation_running": False, "automation": automation_engine.get_status()})

        if action == "reset_demo":
            camera_manager.shutdown()
            db.reset_demo_data()
            energy_engine.reset_clock()
            anomaly_detector.analyze_anomalies()
            recommendation_engine.generate_recommendations()
            return jsonify({"ok": True, "message": "Demo environment reset to initial state.", "live": energy_engine.get_live_snapshot()})

        if action == "run_cycle":
            status = automation_engine.evaluate()
            anomaly_detector.analyze_anomalies()
            return jsonify({"ok": True, "automation": status})

        if action == "power_saver_zone":
            zone_id = data.get("zone_id")
            if zone_id is None:
                return _error("zone_id is required for power_saver_zone.")
            apps = appliance_manager.list_appliances(zone_id=int(zone_id))
            turned_off = 0
            for a in apps:
                if a["status"] != "OFF" and a["appliance_type"] != "Refrigerator":
                    appliance_manager.control_appliance(a["id"], status="OFF", triggered_by="AUTOMATION")
                    turned_off += 1
            with db.db_session() as conn:
                conn.execute(
                    "UPDATE zones SET grid_mode = 'POWER_SAVER', updated_at = ? WHERE id = ?",
                    (now, int(zone_id)),
                )
                conn.execute(
                    "INSERT INTO automation_events (zone_id, appliance_id, category, severity, description, created_at) VALUES (?, NULL, 'POWER_SAVER', 'INFO', ?, ?)",
                    (int(zone_id), f"Manual Power Saver triggered for zone #{zone_id} ({turned_off} load(s) switched OFF).", now),
                )
            anomaly_detector.analyze_anomalies()
            return jsonify({"ok": True, "turned_off": turned_off, "automation": automation_engine.get_status()})

        if action == "power_saver_all_empty":
            live = energy_engine.get_live_snapshot()
            turned_off = 0
            for z in live["zones"]:
                if z["occupancy"] == 0:
                    for a in live["appliances"]:
                        if a["zone_id"] == z["id"] and a["status"] != "OFF" and a["appliance_type"] != "Refrigerator":
                            appliance_manager.control_appliance(a["id"], status="OFF", triggered_by="AUTOMATION")
                            turned_off += 1
                    with db.db_session() as conn:
                        conn.execute(
                            "UPDATE zones SET grid_mode = 'POWER_SAVER', updated_at = ? WHERE id = ?",
                            (now, z["id"]),
                        )
            anomaly_detector.analyze_anomalies()
            return jsonify({"ok": True, "turned_off": turned_off, "automation": automation_engine.get_status()})

        return _error(f"Unsupported automation control action '{action}'.")

    @app.route("/api/automation/settings", methods=["POST"])
    def api_automation_settings():
        data = request.get_json(silent=True) or {}
        updates = {}
        if "automation_enabled" in data:
            updates["automation_enabled"] = "true" if bool(data["automation_enabled"]) else "false"
        if "vacancy_grace_seconds" in data:
            try:
                sec = int(float(data["vacancy_grace_seconds"]))
                if sec < 5 or sec > 3600:
                    return _error("vacancy_grace_seconds must be between 5 and 3600.")
                updates["vacancy_grace_seconds"] = str(sec)
            except (TypeError, ValueError):
                return _error("Invalid vacancy_grace_seconds.")
        if not updates:
            return _error("No valid automation settings provided.")
        saved = db.update_settings(updates)
        return jsonify({"ok": True, "settings": saved, "automation": automation_engine.get_status()})

    # ------------------------------------------------------------------
    # Event History
    # ------------------------------------------------------------------
    @app.route("/api/events", methods=["GET"])
    def api_events():
        zone_id = request.args.get("zone_id", type=int)
        category = request.args.get("category") or None
        severity = request.args.get("severity") or None
        date_str = request.args.get("date") or None
        limit = max(1, min(300, request.args.get("limit", default=80, type=int)))

        where = ["1=1"]
        params = []
        if zone_id:
            where.append("ae.zone_id = ?")
            params.append(zone_id)
        if category:
            where.append("ae.category = ?")
            params.append(category.upper())
        if severity:
            where.append("ae.severity = ?")
            params.append(severity.upper())
        if date_str:
            where.append("substr(ae.created_at, 1, 10) = ?")
            params.append(date_str)

        params.append(limit)
        sql = f"""
            SELECT ae.*, COALESCE(z.name, 'Campus-Wide') AS zone_name, a.name AS appliance_name
            FROM automation_events ae
            LEFT JOIN zones z ON z.id = ae.zone_id
            LEFT JOIN appliances a ON a.id = ae.appliance_id
            WHERE {' AND '.join(where)}
            ORDER BY ae.id DESC
            LIMIT ?
        """
        with db.db_session() as conn:
            rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
        return jsonify({"ok": True, "events": rows})

    # ------------------------------------------------------------------
    # Application Settings
    # ------------------------------------------------------------------
    @app.route("/api/settings", methods=["GET", "POST"])
    def api_settings():
        if request.method == "GET":
            return jsonify({"ok": True, "settings": db.get_all_settings(mask_secrets=True)})

        data = request.get_json(silent=True) or {}
        updates = {}
        numeric_bounds = {
            "electricity_tariff_inr": (0.1, 100.0),
            "emission_factor_kg_per_kwh": (0.05, 5.0),
            "vacancy_grace_seconds": (5.0, 3600.0),
            "simulation_speed": (0.1, 120.0),
            "schedule_start_hour": (0.0, 23.0),
            "schedule_end_hour": (1.0, 24.0),
            "inactivity_minutes_threshold": (1.0, 240.0),
        }
        for key, (lo, hi) in numeric_bounds.items():
            if key in data:
                try:
                    val = float(data[key])
                    if val < lo or val > hi:
                        return _error(f"{key} must be between {lo} and {hi}.")
                    updates[key] = str(int(val) if key in ("vacancy_grace_seconds", "schedule_start_hour", "schedule_end_hour") else val)
                except (TypeError, ValueError):
                    return _error(f"Invalid numeric value for {key}.")

        for bkey in ("simulation_running", "automation_enabled", "llm_enabled"):
            if bkey in data:
                updates[bkey] = "true" if str(data[bkey]).lower() in ("true", "1", "yes") else "false"

        if "institution_name" in data and str(data["institution_name"]).strip():
            updates["institution_name"] = str(data["institution_name"]).strip()[:120]
        if "llm_model" in data and str(data["llm_model"]).strip():
            updates["llm_model"] = str(data["llm_model"]).strip()[:60]
        if "llm_api_key" in data and str(data["llm_api_key"]).strip() and "••" not in str(data["llm_api_key"]):
            updates["llm_api_key"] = str(data["llm_api_key"]).strip()

        if not updates:
            return _error("No valid settings fields provided.")

        saved = db.update_settings(updates)
        return jsonify({"ok": True, "settings": saved})

    atexit.register(stop_background_worker)
    return app


if __name__ == "__main__":
    application = create_app(start_worker=True)
    application.run(host="127.0.0.1", port=5000, debug=False, threaded=True)
