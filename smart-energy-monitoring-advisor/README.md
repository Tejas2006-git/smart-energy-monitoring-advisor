# SMART ENERGY MONITORING & SAVING ADVISOR

**AI-Powered Energy Intelligence, Waste Detection, and Predictive Energy Optimization**

> **100% Software-Based Platform** — No physical sensors, microcontrollers (ESP32/Arduino/Raspberry Pi), smart switches, or paid external APIs are required. All power, energy, cost, and carbon metrics are clearly labeled software simulations and estimates.

---

## Key Innovations

1. **Real-Time Software Energy Monitoring**: Elapsed-time appliance simulator (`Energy (kWh) = Power (W) × Operating Time (h) / 1000`, `Cost (₹) = Energy (kWh) × Tariff`) with ON/STANDBY/OFF switches, configurable wattages, and SQLite persistence.
2. **Standby & Abnormal Waste Detection**: Rule-based detection for empty-room loads, standby phantom drain, computer inactivity, power spikes, after-hours usage, and 7-day historical deviations.
3. **Real-Time Laptop Webcam Person Detection (YOLO)**: Open the **Classroom Camera** section, select a classroom, and click **Start Camera** to grant browser `getUserMedia()` webcam access. Pretrained Ultralytics YOLOv8 (`person` class only) detects visible people, draws bounding boxes, updates `EMPTY`/`OCCUPIED` status, logs real `LAPTOP_WEBCAM` observations, and triggers energy-saving recommendations & wastage alerts.
4. **CCTV & Occupancy Intelligence**: OpenCV person detection (`GET /api/video-feed/<zone_id>` MJPEG) supporting built-in sample CCTV footage, local webcam (`0`), uploaded MP4/AVI videos, RTSP/HTTP streams, automatic fallback mode, and manual `+`/`-`/`C`/`A` controls.
4. **Occupancy-Based Automatic Energy Saving**: Configurable vacancy grace timer (30s / 60s / 120s / custom) that transitions `AUTO` lights/fans/ACs to `POWER_SAVER` while respecting `FORCE_ON` / `FORCE_OFF` manual overrides.
5. **AI Energy Saving Advisor**: Multi-category recommendation engine (`Immediate Savings`, `Standby Waste`, `Occupancy Optimization`, `High Consumption`, `Scheduling Improvements`, `Sustainability Suggestions`) + built-in offline natural-language Q&A assistant.
6. **Campus Digital Twin**: Interactive color-coded floor-plan (`GREEN` Occupied, `BLUE` Power Saver, `YELLOW` Vacancy Grace, `RED` Energy Waste, `GREY` Camera Offline) with live Room Inspector.
7. **Predictive Analytics & Per-Appliance Intelligence**: Moving-average + `scikit-learn` `LinearRegression` 24-hour, 7-day, and 30-day forecasts (`DEMO FORECAST` / `MODEL FORECAST`) + Most Energy-Consuming Appliances ranking.
8. **Carbon Footprint & Sustainability**: `CO2 avoided = Energy saved (kWh) × Configurable emission factor (kg CO2/kWh)` with environmental equivalents.
9. **Normal vs Smart Comparison & What-If Simulator**: Realized savings comparison plus interactive hypothetical What-If policy sliders.
10. **Live Event History & Settings**: Filterable audit log and persistent configuration.

---

## Installation & Execution

### 1. Create Virtual Environment & Install Dependencies
```bash
cd smart-energy-monitoring-advisor
python -m venv .venv

# Windows (PowerShell)
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# macOS / Linux
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Run the Application
```bash
python app.py
```
Open your browser at: **http://127.0.0.1:5000**

The SQLite database (`data/smart_energy.db`) and 4 built-in sample CCTV videos (`sample_videos/*.mp4`) are automatically initialized on first launch.

### 3. Run Automated Tests
```bash
python -m unittest discover -s tests -v
```

---

## Quick Hackathon Demonstration Flow

1. **Overview Dashboard**: Observe the 10 live KPIs, 8 interactive Chart.js charts, and `SIMULATION MODE` indicator.
2. **Appliance Switching**: Open *Appliance Simulator*, toggle a light/fan ON/OFF, edit rated wattage, and watch total power & elapsed kWh update in real time.
3. **Anomaly & AI Advisor**: In *Campus Digital Twin* or *CCTV & Occupancy*, set Classroom 101 occupancy to `0` while lights/fans are ON -> check *Energy Waste Detection* and ask the *AI Saving Advisor* `"Which classroom is wasting the most energy?"`.
4. **Automatic Power Saver**: Set occupancy to `10` (AUTO lights/fans turn ON), then clear occupancy to `0` and watch the vacancy grace timer count down and activate `POWER_SAVER`.
5. **CCTV Person Detection**: Open *CCTV & Occupancy*, select `Classroom 101`, click *Run CV Detection Frame* (or stream live MJPEG) to see bounding boxes, confidence scores, and automatic headcount updates.
6. **Reset Demo**: Click **Reset Demo** in the top bar anytime to restore the initial 5-room state.

---

## REST API Summary

- `GET /api/dashboard` — Aggregated KPIs, digital twin state, alerts, recommendations, carbon, automation
- `GET/POST /api/zones` — List or create campus rooms/zones
- `GET /api/live-occupancy` | `POST /api/occupancy/override` — Live occupancy & `+`/`-`/`C`/`A`/`set` controls
- `GET /api/video-feed/<zone_id>` | `POST /api/camera/configure` | `POST /api/camera/<zone_id>/detect`
- `GET/POST /api/appliances` | `POST /api/appliances/<id>/control` | `DELETE /api/appliances/<id>`
- `GET /api/energy/live` | `GET /api/energy/analytics` | `GET /api/energy/history` | `POST /api/energy/what-if`
- `GET /api/anomalies` | `POST /api/anomalies/analyze`
- `GET /api/recommendations` | `POST /api/recommendations/generate` | `POST /api/advisor/chat`
- `GET /api/predictions` | `GET /api/carbon`
- `GET /api/automation/status` | `POST /api/automation/control` | `POST /api/automation/settings`
- `GET /api/events` | `GET/POST /api/settings`
