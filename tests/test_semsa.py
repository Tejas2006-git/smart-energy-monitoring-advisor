"""End-to-end automated test suite covering all 8 hackathon demonstration flows and API security."""

from datetime import datetime, timedelta, timezone
import io
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

# Use isolated temporary SQLite DB for tests
_TMP_DIR = tempfile.TemporaryDirectory()
os.environ["SEMSA_DB_PATH"] = str(Path(_TMP_DIR.name) / "test_semsa.db")

import config  # noqa: E402
import database as db  # noqa: E402
from app import create_app  # noqa: E402
from modules import anomaly_detector, appliance_manager  # noqa: E402
from modules.automation_engine import automation_engine  # noqa: E402
from modules.camera_manager import camera_manager, mask_stream_uri  # noqa: E402
from modules.energy_engine import energy_engine  # noqa: E402


class SmartEnergyAdvisorTestSuite(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = create_app(start_worker=False)
        cls.client = cls.app.test_client()

    @classmethod
    def tearDownClass(cls) -> None:
        camera_manager.shutdown()
        _TMP_DIR.cleanup()

    def setUp(self) -> None:
        db.reset_demo_data()
        energy_engine.reset_clock()

    def _turn_all_off(self) -> None:
        apps = appliance_manager.list_appliances()
        for a in apps:
            if a["status"] != "OFF":
                appliance_manager.control_appliance(a["id"], status="OFF")

    # ------------------------------------------------------------------
    # TEST 1: APPLIANCE SWITCHING
    # ------------------------------------------------------------------
    def test_01_appliance_switching(self) -> None:
        self._turn_all_off()
        snap0 = energy_engine.get_live_snapshot()
        self.assertEqual(snap0["total_power_watts"], 0.0)

        apps = snap0["appliances"]
        light = next(a for a in apps if a["appliance_type"] == "Light")
        fan = next(a for a in apps if a["appliance_type"] == "Fan")

        res1 = self.client.post(f"/api/appliances/{light['id']}/control", json={"status": "ON"})
        self.assertEqual(res1.status_code, 200)
        self.assertAlmostEqual(res1.get_json()["live"]["total_power_watts"], light["rated_watts"], places=2)

        res2 = self.client.post(f"/api/appliances/{fan['id']}/control", json={"status": "ON"})
        self.assertEqual(res2.status_code, 200)
        expected_both = light["rated_watts"] + fan["rated_watts"]
        self.assertAlmostEqual(res2.get_json()["live"]["total_power_watts"], expected_both, places=2)

        self.client.post(f"/api/appliances/{light['id']}/control", json={"status": "OFF"})
        res3 = self.client.post(f"/api/appliances/{fan['id']}/control", json={"status": "OFF"})
        self.assertEqual(res3.get_json()["live"]["total_power_watts"], 0.0)

    # ------------------------------------------------------------------
    # TEST 2: ELAPSED-TIME ENERGY CALCULATION & RETENTION
    # ------------------------------------------------------------------
    def test_02_elapsed_time_energy_calculation(self) -> None:
        self._turn_all_off()
        # Use 60x demo speed so 0.4s elapsed simulates 24s clearly
        self.client.post("/api/settings", json={"simulation_speed": 60.0, "electricity_tariff_inr": 10.0})

        ac = next(a for a in appliance_manager.list_appliances() if a["appliance_type"] == "Air Conditioner")
        before_kwh = ac["cumulative_kwh"]

        self.client.post(f"/api/appliances/{ac['id']}/control", json={"status": "ON"})
        time.sleep(0.45)
        snap = energy_engine.get_live_snapshot()
        ac_live = next(a for a in snap["appliances"] if a["id"] == ac["id"])

        delta_kwh = ac_live["cumulative_kwh"] - before_kwh
        self.assertGreater(delta_kwh, 0.005)  # 1500W * (24s/3600) / 1000 ~= 0.01 kWh
        self.assertAlmostEqual(ac_live["estimated_cost_inr"], ac_live["cumulative_kwh"] * 10.0, places=3)

        # Switch OFF and verify accumulated energy is retained while power drops to 0
        res_off = self.client.post(f"/api/appliances/{ac['id']}/control", json={"status": "OFF"})
        off_app = res_off.get_json()["appliance"]
        self.assertEqual(off_app["current_watts"], 0.0)
        self.assertGreaterEqual(off_app["cumulative_kwh"], ac_live["cumulative_kwh"])

    # ------------------------------------------------------------------
    # TEST 3: ANOMALY DETECTION
    # ------------------------------------------------------------------
    def test_03_anomaly_detection(self) -> None:
        cr101 = next(z for z in energy_engine.get_live_snapshot()["zones"] if z["name"] == "Classroom 101")
        # Ensure Light & Fan are ON and occupancy is 0
        self.client.post("/api/occupancy/override", json={"zone_id": cr101["id"], "action": "clear"})
        for a in appliance_manager.list_appliances(zone_id=cr101["id"]):
            if a["appliance_type"] in ("Light", "Fan"):
                appliance_manager.control_appliance(a["id"], status="ON")

        res = self.client.post("/api/anomalies/analyze")
        self.assertEqual(res.status_code, 200)
        anomalies = res.get_json()["anomalies"]
        cr101_alerts = [a for a in anomalies if a["zone_id"] == cr101["id"]]
        self.assertTrue(len(cr101_alerts) >= 1)
        self.assertIn("zero occupants", cr101_alerts[0]["description"].lower())

        recs_res = self.client.post("/api/recommendations/generate")
        self.assertEqual(recs_res.status_code, 200)
        cr101_recs = [r for r in recs_res.get_json()["recommendations"] if r["zone_id"] == cr101["id"]]
        self.assertTrue(len(cr101_recs) >= 1)

    # ------------------------------------------------------------------
    # TEST 4: AUTOMATIC ENERGY SAVING & OVERRIDE PROTECTION
    # ------------------------------------------------------------------
    def test_04_automation_and_override_protection(self) -> None:
        cr101 = next(z for z in energy_engine.get_live_snapshot()["zones"] if z["name"] == "Classroom 101")
        apps = appliance_manager.list_appliances(zone_id=cr101["id"])
        # Turn all OFF first and put one light in FORCE_OFF to verify override protection
        for a in apps:
            appliance_manager.control_appliance(a["id"], status="OFF", control_mode="AUTO")
        forced_light = next(a for a in apps if a["appliance_type"] == "Light")
        appliance_manager.control_appliance(forced_light["id"], control_mode="FORCE_OFF")

        # 1. Set occupancy to 10 -> AUTO lights/fans turn ON, FORCE_OFF stays OFF
        self.client.post("/api/occupancy/override", json={"zone_id": cr101["id"], "action": "set", "value": 10})
        automation_engine.evaluate()
        updated_apps = appliance_manager.list_appliances(zone_id=cr101["id"])
        auto_fans = [a for a in updated_apps if a["appliance_type"] == "Fan" and a["control_mode"] == "AUTO"]
        self.assertTrue(all(a["status"] == "ON" for a in auto_fans))
        forced_check = next(a for a in updated_apps if a["id"] == forced_light["id"])
        self.assertEqual(forced_check["status"], "OFF")

        # 2. Set occupancy to 0 -> vacancy timer starts; after grace expires -> POWER_SAVER & AUTO OFF
        self.client.post("/api/automation/settings", json={"vacancy_grace_seconds": 5, "automation_enabled": True})
        self.client.post("/api/occupancy/override", json={"zone_id": cr101["id"], "action": "clear"})
        automation_engine.evaluate()

        # Simulate elapsed grace period by setting vacancy_started_at 10s in the past
        past_iso = (datetime.now(timezone.utc) - timedelta(seconds=10)).replace(microsecond=0).isoformat()
        with db.db_session() as conn:
            conn.execute("UPDATE zones SET vacancy_started_at = ? WHERE id = ?", (past_iso, cr101["id"]))

        status = automation_engine.evaluate()
        z_state = next(z for z in status["zones"] if z["zone_id"] == cr101["id"])
        self.assertEqual(z_state["grid_mode"], "POWER_SAVER")
        after_apps = appliance_manager.list_appliances(zone_id=cr101["id"])
        self.assertTrue(all(a["status"] == "OFF" for a in after_apps if a["control_mode"] == "AUTO"))

    # ------------------------------------------------------------------
    # TEST 5: CAMERA DETECTION & FALLBACK
    # ------------------------------------------------------------------
    def test_05_camera_detection_and_fallback(self) -> None:
        cr101 = next(z for z in energy_engine.get_live_snapshot()["zones"] if z["name"] == "Classroom 101")
        cfg = self.client.post(
            "/api/camera/configure",
            json={
                "zone_id": cr101["id"],
                "source_type": "SAMPLE",
                "source_uri": "classroom_demo.mp4",
                "auto_mode": True,
            },
        )
        self.assertEqual(cfg.status_code, 200)

        det = self.client.post(f"/api/camera/{cr101['id']}/detect")
        self.assertEqual(det.status_code, 200)
        det_json = det.get_json()
        self.assertEqual(det_json["detected_people"], 3)
        self.assertEqual(len(det_json["detections"]), 3)

        # Verify occupancy synced to 3 in AUTO_CV mode
        occ_res = self.client.get("/api/live-occupancy").get_json()["zones"]
        z_occ = next(z for z in occ_res if z["zone_id"] == cr101["id"])
        self.assertEqual(z_occ["occupancy"], 3)
        self.assertEqual(z_occ["occupancy_mode"], "AUTO_CV")

        # Verify MJPEG frame generator yields valid JPEG frame
        gen = camera_manager.mjpeg_generator(cr101["id"])
        chunk = next(gen)
        self.assertIn(b"Content-Type: image/jpeg", chunk)
        gen.close()

        # Verify RTSP credential masking & unavailable stream fallback
        masked = mask_stream_uri("rtsp://admin:supersecret@192.168.1.50:554/stream1")
        self.assertNotIn("supersecret", masked)
        self.assertIn("****", masked)

    # ------------------------------------------------------------------
    # TEST 6: AI ENERGY ADVISOR
    # ------------------------------------------------------------------
    def test_06_ai_advisor_and_chat(self) -> None:
        chat = self.client.post("/api/advisor/chat", json={"question": "Which classroom is wasting the most energy?"})
        self.assertEqual(chat.status_code, 200)
        body = chat.get_json()
        self.assertIn("wasting the most energy", body["answer"])
        self.assertIn("W", body["answer"])

        chat2 = self.client.post("/api/advisor/chat", json={"question": "How much energy did we save today?"})
        self.assertEqual(chat2.status_code, 200)
        self.assertIn("kWh", chat2.get_json()["answer"])

    # ------------------------------------------------------------------
    # TEST 7: ANALYTICS, FORECASTS, CARBON & WHAT-IF
    # ------------------------------------------------------------------
    def test_07_analytics_predictions_carbon_whatif(self) -> None:
        an = self.client.get("/api/energy/analytics").get_json()
        self.assertEqual(len(an["hourly"]), 24)
        self.assertEqual(len(an["daily_weekly"]), 7)
        self.assertIn("comparison", an)

        pr = self.client.get("/api/predictions").get_json()
        self.assertTrue(pr["is_prediction"])
        self.assertIn("DEMO FORECAST", pr["forecast_label"])
        self.assertEqual(len(pr["hourly_forecast"]), 24)
        self.assertEqual(len(pr["daily_forecast"]), 7)

        cb = self.client.get("/api/carbon").get_json()
        self.assertTrue(cb["is_estimate"])
        self.assertAlmostEqual(
            cb["today_co2_avoided_kg"],
            round(cb["today_energy_saved_kwh"] * cb["emission_factor_kg_per_kwh"], 3),
            places=2,
        )

        wi = self.client.post(
            "/api/energy/what-if",
            json={"lights_off_minutes": 5, "fans_off_minutes": 10, "ac_reduction_pct": 20, "power_saver_unused": True},
        ).get_json()
        self.assertTrue(wi["is_hypothetical"])
        self.assertGreater(wi["projected_monthly_kwh"], 0)

    # ------------------------------------------------------------------
    # TEST 8: DIGITAL TWIN & INPUT VALIDATION
    # ------------------------------------------------------------------
    def test_08_digital_twin_and_security_validation(self) -> None:
        dash = self.client.get("/api/dashboard").get_json()
        twin_cr101 = next(z for z in dash["digital_twin_zones"] if z["name"] == "Classroom 101")
        self.assertEqual(twin_cr101["twin_status"], "WASTE_DETECTED")  # Empty room with lights/fan ON

        # Set occupancy to 15 -> twin becomes OCCUPIED
        self.client.post("/api/occupancy/override", json={"zone_id": twin_cr101["id"], "action": "set", "value": 15})
        dash2 = self.client.get("/api/dashboard").get_json()
        twin2 = next(z for z in dash2["digital_twin_zones"] if z["name"] == "Classroom 101")
        self.assertEqual(twin2["twin_status"], "OCCUPIED")

        # Security/validation checks
        bad_occ = self.client.post("/api/occupancy/override", json={"zone_id": twin_cr101["id"], "action": "set", "value": -5})
        self.assertEqual(bad_occ.status_code, 200)
        self.assertEqual(bad_occ.get_json()["zone"]["occupancy"], 0)  # Never negative

        bad_watt = self.client.post("/api/appliances", json={"zone_id": twin_cr101["id"], "name": "Bad", "appliance_type": "Light", "rated_watts": -100})
        self.assertEqual(bad_watt.status_code, 400)

        bad_upload = self.client.post(
            "/api/camera/configure",
            data={"zone_id": str(twin_cr101["id"]), "video": (io.BytesIO(b"notavideo"), "malware.exe")},
            content_type="multipart/form-data",
        )
        self.assertEqual(bad_upload.status_code, 400)

        # Settings mask API key
        self.client.post("/api/settings", json={"llm_api_key": "sk-secret-demo-key"})
        settings_resp = self.client.get("/api/settings").get_json()["settings"]
        self.assertNotIn("sk-secret-demo-key", str(settings_resp))

    # ------------------------------------------------------------------
    # TEST 9: REAL-TIME WEBCAM YOLO PERSON DETECTION & REPORTING
    # ------------------------------------------------------------------
    def test_09_webcam_yolo_detection_and_reporting(self) -> None:
        import base64
        import cv2
        import numpy as np

        cr101 = next(z for z in energy_engine.get_live_snapshot()["zones"] if z["name"] == "Classroom 101")

        # Ensure Classroom 101 lights/fan are ON
        for a in appliance_manager.list_appliances(zone_id=cr101["id"]):
            if a["appliance_type"] in ("Light", "Fan"):
                appliance_manager.control_appliance(a["id"], status="ON")

        # 1. Send blank empty frame -> YOLO detects 0 people -> EMPTY + wastage alert
        blank = np.full((360, 640, 3), 240, dtype=np.uint8)
        ok, buf = cv2.imencode(".jpg", blank)
        self.assertTrue(ok)
        b64 = "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode("ascii")

        res = self.client.post("/api/webcam/detect", json={"zone_id": cr101["id"], "image": b64})
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertEqual(body["count"], 0)
        self.assertEqual(body["occupancy_status"], "EMPTY")
        self.assertEqual(body["camera_status"], "Connected")
        self.assertEqual(body["detection_source"], "LAPTOP_WEBCAM")
        self.assertTrue(len(body["zone_anomalies"]) >= 1)

        # 2. Invalid frame returns 400 (never fake counts)
        bad_res = self.client.post("/api/webcam/detect", json={"zone_id": cr101["id"], "image": "not-valid-base64!!!"})
        self.assertEqual(bad_res.status_code, 400)

        # 3. Disconnect & verify report stores real webcam observations
        disc = self.client.post("/api/webcam/disconnect", json={"zone_id": cr101["id"], "camera_status": "Disconnected"})
        self.assertEqual(disc.status_code, 200)
        self.assertEqual(disc.get_json()["camera_status"], "Disconnected")

        rep = self.client.get(f"/api/webcam/report?zone_id={cr101['id']}").get_json()
        self.assertTrue(rep["ok"])
        webcam_rows = [r for r in rep["history"] if r["source"] == "LAPTOP_WEBCAM"]
        self.assertTrue(len(webcam_rows) >= 2)
        self.assertIn(webcam_rows[0]["camera_status"], ("Connected", "Disconnected"))

    # ------------------------------------------------------------------
    # TEST 10-13: ADVANCED CLASSROOM CV MONITORING (ZONES, LIGHTS, FANS, REPORTS)
    # ------------------------------------------------------------------
    def test_10_zone_occupancy_classification(self) -> None:
        from modules.cv_classroom_analyzer import ClassroomCVAnalyzer

        self.assertEqual(ClassroomCVAnalyzer.classify_person_zone(350, 10, 400, 100, 480, 640), "Back")
        self.assertEqual(ClassroomCVAnalyzer.classify_person_zone(350, 100, 400, 240, 480, 640), "Middle")
        self.assertEqual(ClassroomCVAnalyzer.classify_person_zone(350, 250, 400, 420, 480, 640), "Front")
        self.assertEqual(ClassroomCVAnalyzer.classify_person_zone(10, 250, 50, 420, 480, 640), "Teacher")

    def test_11_light_status_estimation(self) -> None:
        import numpy as np
        import cv2
        from modules.cv_classroom_analyzer import ClassroomCVAnalyzer

        analyzer = ClassroomCVAnalyzer()

        # 1. Illuminated ceiling light fixture -> ON
        frame_on = np.full((480, 640, 3), 130, dtype=np.uint8)
        cv2.rectangle(frame_on, (200, 40), (440, 75), (255, 255, 255), -1)
        res_on = analyzer.estimate_light_status(99, frame_on)
        self.assertEqual(res_on["status"], "ON")
        self.assertGreater(res_on["confidence"], 0.6)

        # 2. Unlit dark ceiling fixture against light ceiling -> OFF
        frame_off = np.full((480, 640, 3), 175, dtype=np.uint8)
        cv2.rectangle(frame_off, (200, 40), (440, 75), (60, 60, 60), -1)
        res_off = analyzer.estimate_light_status(99, frame_off)
        self.assertEqual(res_off["status"], "OFF")

        # 3. Uniform featureless ceiling -> UNCERTAIN
        frame_unc = np.full((480, 640, 3), 140, dtype=np.uint8)
        res_unc = analyzer.estimate_light_status(99, frame_unc)
        self.assertEqual(res_unc["status"], "UNCERTAIN")

    def test_12_fan_movement_detection(self) -> None:
        import math
        import numpy as np
        import cv2
        from modules.cv_classroom_analyzer import ClassroomCVAnalyzer

        analyzer = ClassroomCVAnalyzer()

        def make_fan_frame(angle_deg: float) -> np.ndarray:
            g = np.full((480, 640), 210, dtype=np.uint8)
            cx, cy, r = 320, 120, 60
            cv2.circle(g, (cx, cy), r, 150, 2)
            cv2.circle(g, (cx, cy), 10, 60, -1)
            for k in range(3):
                ang = math.radians(angle_deg + k * 120)
                ex = int(cx + r * 0.9 * math.cos(ang))
                ey = int(cy + r * 0.9 * math.sin(ang))
                cv2.line(g, (cx, cy), (ex, ey), 50, 8)
            return g

        # Frame 1 -> UNCERTAIN (awaiting consecutive frame)
        g1 = make_fan_frame(0)
        r1 = analyzer.estimate_fan_movement(98, g1)
        self.assertEqual(r1["status"], "UNCERTAIN")

        # Frame 2 identical -> NOT ROTATING
        r2 = analyzer.estimate_fan_movement(98, g1.copy())
        self.assertEqual(r2["status"], "NOT ROTATING")

        # Frame 3 rotated blades -> ROTATING
        g3 = make_fan_frame(45)
        r3 = analyzer.estimate_fan_movement(98, g3)
        self.assertEqual(r3["status"], "ROTATING")

        # Frame with no fan -> UNCERTAIN
        no_fan = np.full((480, 640), 180, dtype=np.uint8)
        r4 = analyzer.estimate_fan_movement(97, no_fan)
        self.assertEqual(r4["status"], "UNCERTAIN")

    def test_13_cv_wastage_and_report_api(self) -> None:
        import base64
        import cv2
        import numpy as np

        cr101 = next(z for z in energy_engine.get_live_snapshot()["zones"] if z["name"] == "Classroom 101")
        # Empty room with illuminated ceiling light fixture
        frame = np.full((480, 640, 3), 135, dtype=np.uint8)
        cv2.rectangle(frame, (180, 35), (460, 75), (255, 255, 255), -1)
        ok, buf = cv2.imencode(".jpg", frame)
        self.assertTrue(ok)
        b64 = "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode("ascii")

        res = self.client.post("/api/webcam/detect", json={"zone_id": cr101["id"], "image": b64})
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertEqual(body["light_estimate"]["status"], "ON")
        self.assertIn("zone_counts", body)
        self.assertTrue(any("EMPTY" in msg and "light" in msg.lower() for msg in body["cv_wastage_alerts"]))

        cv_rep = self.client.get(f"/api/webcam/cv-report?zone_id={cr101['id']}").get_json()
        self.assertTrue(cv_rep["ok"])
        self.assertTrue(len(cv_rep["observations"]) >= 1)
        self.assertEqual(cv_rep["observations"][0]["light_status"], "ON")

    # ------------------------------------------------------------------
    # TEST 14-18: ADVANCED INNOVATION UPGRADE FEATURES
    # ------------------------------------------------------------------
    def test_14_configurable_zones_and_heatmap(self) -> None:
        from modules.cv_classroom_analyzer import ClassroomCVAnalyzer

        cr101 = next(z for z in energy_engine.get_live_snapshot()["zones"] if z["name"] == "Classroom 101")
        cfg_res = self.client.post(
            "/api/webcam/zone-config",
            json={
                "zone_id": cr101["id"],
                "middle_y_min": 0.30,
                "front_y_min": 0.65,
                "teacher_x_max": 0.35,
                "teacher_y_min": 0.50,
                "daylight_threshold": 150.0,
            },
        )
        self.assertEqual(cfg_res.status_code, 200)
        cfg = cfg_res.get_json()["config"]
        self.assertEqual(cfg["middle_y_min"], 0.30)

        # Teacher area vs Front/Middle/Back
        self.assertEqual(ClassroomCVAnalyzer.classify_person_zone(20, 260, 80, 400, 480, 640, cfg), "Teacher")
        self.assertEqual(ClassroomCVAnalyzer.classify_person_zone(400, 260, 460, 400, 480, 640, cfg), "Front")
        self.assertEqual(ClassroomCVAnalyzer.classify_person_zone(400, 120, 460, 240, 480, 640, cfg), "Middle")
        self.assertEqual(ClassroomCVAnalyzer.classify_person_zone(400, 20, 460, 100, 480, 640, cfg), "Back")

        analyzer = ClassroomCVAnalyzer()
        grid = analyzer.update_heatmap(cr101["id"], [{"x1": 400, "y1": 260, "x2": 460, "y2": 400}], 640, 480)
        self.assertEqual(len(grid), 8)
        self.assertEqual(len(grid[0]), 12)
        self.assertGreater(max(max(r) for r in grid), 0.0)

    def test_15_smart_daylight_intelligence(self) -> None:
        import cv2
        import numpy as np
        from modules.cv_classroom_analyzer import ClassroomCVAnalyzer

        analyzer = ClassroomCVAnalyzer()
        cfg = {"window_roi": {"x1": 0.02, "y1": 0.10, "x2": 0.28, "y2": 0.65}, "daylight_threshold": 155.0}

        # Bright natural daylight in window + bright room + artificial light ON -> daylight_waste
        bright_frame = np.full((480, 640, 3), 185, dtype=np.uint8)
        cv2.rectangle(bright_frame, (10, 50), (175, 300), (235, 235, 235), -1)
        res_suff = analyzer.analyze_daylight(88, bright_frame, {"status": "ON", "confidence": 0.85}, cfg)
        self.assertEqual(res_suff["status"], "SUFFICIENT")
        self.assertTrue(res_suff["daylight_waste"])
        self.assertIn("Natural daylight appears sufficient", res_suff["recommendation"])

        # Dark night-time window -> LOW
        dark_frame = np.full((480, 640, 3), 45, dtype=np.uint8)
        res_low = analyzer.analyze_daylight(87, dark_frame, {"status": "ON", "confidence": 0.85}, cfg)
        self.assertEqual(res_low["status"], "LOW")
        self.assertFalse(res_low["daylight_waste"])

    def test_16_timetable_intelligence_and_manual_override(self) -> None:
        cr101 = next(z for z in energy_engine.get_live_snapshot()["zones"] if z["name"] == "Classroom 101")
        # Add an all-day scheduled class for Classroom 101 with 0 occupancy -> SCHEDULE_EMPTY_CLASS
        add_res = self.client.post(
            "/api/timetables",
            json={
                "zone_id": cr101["id"],
                "day_of_week": "ALL",
                "subject": "Test Embedded Systems",
                "start_time": "00:00",
                "end_time": "23:59",
                "is_free_period": False,
                "is_holiday": False,
            },
        )
        self.assertEqual(add_res.status_code, 201)
        entry_id = add_res.get_json()["entry"]["id"]

        self.client.post("/api/occupancy/override", json={"zone_id": cr101["id"], "action": "clear"})
        comp = self.client.get("/api/timetables/compliance").get_json()["compliance"]
        cr_comp = next(c for c in comp if c["zone_id"] == cr101["id"])
        self.assertFalse(cr_comp["compliant"])
        self.assertEqual(cr_comp["alert_type"], "SCHEDULE_EMPTY_CLASS")

        # Apply manual occupancy correction (e.g. camera missed 18 students) -> compliant!
        patch_res = self.client.patch(f"/api/timetables/{entry_id}", json={"manual_occupancy_override": 18})
        self.assertEqual(patch_res.status_code, 200)
        comp2 = self.client.get("/api/timetables/compliance").get_json()["compliance"]
        cr_comp2 = next(c for c in comp2 if c["zone_id"] == cr101["id"])
        self.assertTrue(cr_comp2["compliant"])
        self.assertEqual(cr_comp2["effective_occupancy"], 18)

    def test_17_classroom_efficiency_score(self) -> None:
        eff_res = self.client.get("/api/efficiency")
        self.assertEqual(eff_res.status_code, 200)
        eff = eff_res.get_json()
        self.assertIn("formula_documentation", eff)
        self.assertTrue(0.0 <= eff["campus_average_score"] <= 100.0)
        self.assertIsNotNone(eff["best_performing"])
        self.assertIsNotNone(eff["requires_improvement"])
        self.assertTrue(len(eff["classrooms"]) >= 5)
        for c in eff["classrooms"]:
            self.assertTrue(0.0 <= c["score"] <= 100.0)
            self.assertIn("empty_operation", c["penalties"])

    def test_18_enhanced_what_if_and_command_centre(self) -> None:
        wi = self.client.post(
            "/api/energy/what-if",
            json={
                "vacancy_grace_minutes": 3,
                "fan_hours_per_day": 5.0,
                "lighting_policy": "daylight_dim",
                "schedule_hours_per_day": 7.5,
                "appliance_watts_scale": 1.2,
                "ac_reduction_pct": 25,
                "power_saver_unused": True,
                "save_history": True,
            },
        )
        self.assertEqual(wi.status_code, 200)
        wi_json = wi.get_json()
        self.assertIn("PROJECTED SAVINGS", wi_json["label"])
        self.assertGreater(wi_json["projected_monthly_kwh"], 0)

        hist = self.client.get("/api/energy/what-if/history").get_json()["simulations"]
        self.assertTrue(len(hist) >= 1)

        cc = self.client.get("/api/command-centre?building=Main%20Academic%20Block").get_json()
        self.assertTrue(cc["ok"])
        self.assertTrue(all(c["building"] == "Main Academic Block" for c in cc["classrooms"]))
        self.assertIn("efficiency", cc)
        self.assertIn("projected_savings", cc)
        self.assertIn("total_classrooms", cc["summary"])

    # ------------------------------------------------------------------
    # TEST 19-22: OCCLUSION SAFEGUARD, EVIDENCE PANEL, DURATION & INSUFFICIENT DATA
    # ------------------------------------------------------------------
    def test_19_temporal_occlusion_safeguard(self) -> None:
        from modules.cv_classroom_analyzer import ClassroomCVAnalyzer

        analyzer = ClassroomCVAnalyzer()
        # 2 people detected -> OCCUPIED
        cnt, guard, _ = analyzer._smooth_occupancy(55, 2)
        self.assertEqual(cnt, 2)
        self.assertFalse(guard)

        # Single missed frame -> held at 2 with occlusion_guard=True
        cnt2, guard2, _ = analyzer._smooth_occupancy(55, 0)
        self.assertEqual(cnt2, 2)
        self.assertTrue(guard2)

        # Second missed frame -> still held
        cnt3, guard3, _ = analyzer._smooth_occupancy(55, 0)
        self.assertEqual(cnt3, 2)
        self.assertTrue(guard3)

        # Third consecutive zero frame -> transitions to EMPTY (0)
        cnt4, guard4, _ = analyzer._smooth_occupancy(55, 0)
        self.assertEqual(cnt4, 0)
        self.assertFalse(guard4)

    def test_20_ai_evidence_and_confidence_panel(self) -> None:
        anomalies = self.client.post("/api/anomalies/analyze").get_json()["anomalies"]
        self.assertTrue(len(anomalies) >= 1)
        ev = anomalies[0]["evidence"]
        self.assertIn("[OBSERVED]", ev["observed"])
        self.assertIn("[ESTIMATED]", ev["inferred"])
        self.assertIn("[SIMULATED]", ev["simulated_basis"])
        self.assertTrue(50 <= ev["confidence_pct"] <= 100)
        self.assertTrue(len(ev["confirmation_needed"]) > 10)

    def test_21_operating_duration_and_carbon_estimates(self) -> None:
        self.client.post("/api/settings", json={"electricity_tariff_inr": 10.0, "emission_factor_kg_per_kwh": 0.85})
        ac = next(a for a in appliance_manager.list_appliances() if a["appliance_type"] == "Air Conditioner")
        # 1500 W * 2 hours / 1000 = 3.0 kWh, cost = 3.0 * 10 = Rs 30.0
        res = self.client.post(
            f"/api/appliances/{ac['id']}/control",
            json={"status": "ON", "rated_watts": 1500, "operating_hours": 2.0},
        ).get_json()["appliance"]
        self.assertAlmostEqual(res["cumulative_kwh"], 3.0, places=4)
        self.assertAlmostEqual(res["estimated_cost_inr"], 30.0, places=2)

        cb = self.client.get("/api/carbon").get_json()
        self.assertNotIn("equivalents", cb)
        self.assertEqual(cb["emission_factor_kg_per_kwh"], 0.85)
        self.assertAlmostEqual(
            cb["today_co2_emitted_kg"],
            round(cb["today_energy_consumed_kwh"] * 0.85, 3),
            places=2,
        )

    def test_22_forecast_insufficient_data_guard(self) -> None:
        with db.db_session() as conn:
            conn.execute("DELETE FROM energy_records")
        pr = self.client.get("/api/predictions").get_json()
        self.assertTrue(pr["insufficient_data"])
        self.assertEqual(pr["forecast_label"], "Insufficient historical data")
        self.assertEqual(pr["hourly_forecast"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
