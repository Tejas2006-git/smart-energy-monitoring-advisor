"""Application configuration for Smart Energy Monitoring & Saving Advisor."""

from pathlib import Path
import os

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
UPLOAD_FOLDER = BASE_DIR / "uploads"
SAMPLE_VIDEOS_DIR = BASE_DIR / "sample_videos"
STATIC_DIR = BASE_DIR / "static"
TEMPLATES_DIR = BASE_DIR / "templates"

for _dir in (DATA_DIR, UPLOAD_FOLDER, SAMPLE_VIDEOS_DIR):
    _dir.mkdir(parents=True, exist_ok=True)

DATABASE_PATH = Path(os.environ.get("SEMSA_DB_PATH", str(DATA_DIR / "smart_energy.db")))
SECRET_KEY = os.environ.get("SEMSA_SECRET_KEY", "semsa-software-simulation-local-key")

ALLOWED_VIDEO_EXTENSIONS = {".mp4", ".avi", ".mov", ".mkv", ".webm"}
MAX_CONTENT_LENGTH_BYTES = 100 * 1024 * 1024  # 100 MB

APPLIANCE_TYPES = {
    "Light": {"default_watts": 40.0, "standby_watts": 0.0, "auto_controllable": True, "icon": "lightbulb"},
    "Fan": {"default_watts": 75.0, "standby_watts": 0.0, "auto_controllable": True, "icon": "fan"},
    "Computer": {"default_watts": 150.0, "standby_watts": 15.0, "auto_controllable": False, "icon": "desktop"},
    "Air Conditioner": {"default_watts": 1500.0, "standby_watts": 10.0, "auto_controllable": True, "icon": "snowflake"},
    "Projector": {"default_watts": 250.0, "standby_watts": 12.0, "auto_controllable": True, "icon": "video"},
    "Refrigerator": {"default_watts": 180.0, "standby_watts": 5.0, "auto_controllable": False, "icon": "box"},
    "Television": {"default_watts": 100.0, "standby_watts": 8.0, "auto_controllable": False, "icon": "tv"},
    "Other": {"default_watts": 100.0, "standby_watts": 5.0, "auto_controllable": False, "icon": "plug"},
}

DEFAULT_SETTINGS = {
    "electricity_tariff_inr": "8.0",
    "emission_factor_kg_per_kwh": "0.82",
    "vacancy_grace_seconds": "30",
    "simulation_running": "true",
    "simulation_speed": "1.0",
    "automation_enabled": "true",
    "schedule_start_hour": "8",
    "schedule_end_hour": "18",
    "currency_symbol": "₹",
    "institution_name": "National Institute of Smart Campus Energy",
    "llm_enabled": "false",
    "llm_api_key": "",
    "llm_model": "gpt-4o-mini",
    "inactivity_minutes_threshold": "15",
}

DEMO_ZONES = [
    {
        "name": "Classroom 101",
        "code": "CR-101",
        "building": "Main Academic Block",
        "floor": 1,
        "zone_type": "Classroom",
        "capacity": 60,
        "area_sqft": 900,
        "occupancy": 0,
        "occupancy_mode": "MANUAL",
        "baseline_watts": 650.0,
        "grid_x": 0,
        "grid_y": 0,
        "sample_video": "classroom_demo.mp4",
    },
    {
        "name": "Classroom 102",
        "code": "CR-102",
        "building": "Main Academic Block",
        "floor": 1,
        "zone_type": "Classroom",
        "capacity": 60,
        "area_sqft": 900,
        "occupancy": 24,
        "occupancy_mode": "MANUAL",
        "baseline_watts": 1850.0,
        "grid_x": 1,
        "grid_y": 0,
        "sample_video": "classroom_demo.mp4",
    },
    {
        "name": "Computer Laboratory",
        "code": "LAB-201",
        "building": "Tech & Innovation Wing",
        "floor": 2,
        "zone_type": "Laboratory",
        "capacity": 40,
        "area_sqft": 1200,
        "occupancy": 12,
        "occupancy_mode": "MANUAL",
        "baseline_watts": 3200.0,
        "grid_x": 0,
        "grid_y": 1,
        "sample_video": "lab_demo.mp4",
    },
    {
        "name": "Main Library",
        "code": "LIB-101",
        "building": "Knowledge Center",
        "floor": 1,
        "zone_type": "Library",
        "capacity": 120,
        "area_sqft": 2400,
        "occupancy": 35,
        "occupancy_mode": "MANUAL",
        "baseline_watts": 2800.0,
        "grid_x": 1,
        "grid_y": 1,
        "sample_video": "library_demo.mp4",
    },
    {
        "name": "Seminar Hall",
        "code": "SEM-202",
        "building": "Main Academic Block",
        "floor": 2,
        "zone_type": "Seminar Hall",
        "capacity": 200,
        "area_sqft": 2800,
        "occupancy": 0,
        "occupancy_mode": "MANUAL",
        "baseline_watts": 4200.0,
        "grid_x": 2,
        "grid_y": 0,
        "sample_video": "seminar_demo.mp4",
    },
]

# Preconfigured demo appliances mapped by zone name
# Note: Classroom 101 starts with occupancy=0 and lights/fans ON (in FORCE_ON or AUTO grace)
# so anomaly detection and saving advisor immediately showcase live actionable insights,
# while Computer Lab showcases standby waste + active workstations.
DEMO_APPLIANCES = {
    "Classroom 101": [
        {"name": "LED Tube Bank A", "appliance_type": "Light", "rated_watts": 40.0, "standby_watts": 0.0, "status": "ON", "control_mode": "AUTO"},
        {"name": "LED Tube Bank B", "appliance_type": "Light", "rated_watts": 40.0, "standby_watts": 0.0, "status": "ON", "control_mode": "AUTO"},
        {"name": "Ceiling Fan 1", "appliance_type": "Fan", "rated_watts": 75.0, "standby_watts": 0.0, "status": "ON", "control_mode": "AUTO"},
        {"name": "Ceiling Fan 2", "appliance_type": "Fan", "rated_watts": 75.0, "standby_watts": 0.0, "status": "OFF", "control_mode": "AUTO"},
        {"name": "Smart Projector", "appliance_type": "Projector", "rated_watts": 250.0, "standby_watts": 12.0, "status": "OFF", "control_mode": "AUTO"},
    ],
    "Classroom 102": [
        {"name": "LED Panel Grid 1", "appliance_type": "Light", "rated_watts": 40.0, "standby_watts": 0.0, "status": "ON", "control_mode": "AUTO"},
        {"name": "LED Panel Grid 2", "appliance_type": "Light", "rated_watts": 40.0, "standby_watts": 0.0, "status": "ON", "control_mode": "AUTO"},
        {"name": "Ceiling Fan 1", "appliance_type": "Fan", "rated_watts": 75.0, "standby_watts": 0.0, "status": "ON", "control_mode": "AUTO"},
        {"name": "Ceiling Fan 2", "appliance_type": "Fan", "rated_watts": 75.0, "standby_watts": 0.0, "status": "ON", "control_mode": "AUTO"},
        {"name": "Split AC Unit 1", "appliance_type": "Air Conditioner", "rated_watts": 1500.0, "standby_watts": 10.0, "status": "ON", "control_mode": "AUTO"},
    ],
    "Computer Laboratory": [
        {"name": "Lab Bay Lights", "appliance_type": "Light", "rated_watts": 40.0, "standby_watts": 0.0, "status": "ON", "control_mode": "AUTO"},
        {"name": "Lab Cooling Fan", "appliance_type": "Fan", "rated_watts": 75.0, "standby_watts": 0.0, "status": "ON", "control_mode": "AUTO"},
        {"name": "Workstation Cluster A", "appliance_type": "Computer", "rated_watts": 150.0, "standby_watts": 15.0, "status": "ON", "control_mode": "FORCE_ON"},
        {"name": "Workstation Cluster B", "appliance_type": "Computer", "rated_watts": 150.0, "standby_watts": 15.0, "status": "STANDBY", "control_mode": "AUTO"},
        {"name": "Workstation Cluster C", "appliance_type": "Computer", "rated_watts": 150.0, "standby_watts": 15.0, "status": "STANDBY", "control_mode": "AUTO"},
        {"name": "Lab Precision AC", "appliance_type": "Air Conditioner", "rated_watts": 1500.0, "standby_watts": 10.0, "status": "ON", "control_mode": "AUTO"},
    ],
    "Main Library": [
        {"name": "Reading Hall Lights", "appliance_type": "Light", "rated_watts": 40.0, "standby_watts": 0.0, "status": "ON", "control_mode": "AUTO"},
        {"name": "Stack Wing Lights", "appliance_type": "Light", "rated_watts": 40.0, "standby_watts": 0.0, "status": "ON", "control_mode": "AUTO"},
        {"name": "Hall Circulation Fan", "appliance_type": "Fan", "rated_watts": 75.0, "standby_watts": 0.0, "status": "ON", "control_mode": "AUTO"},
        {"name": "Catalog Kiosk PC", "appliance_type": "Computer", "rated_watts": 150.0, "standby_watts": 15.0, "status": "ON", "control_mode": "FORCE_ON"},
        {"name": "Staff Room Fridge", "appliance_type": "Refrigerator", "rated_watts": 180.0, "standby_watts": 5.0, "status": "ON", "control_mode": "FORCE_ON"},
        {"name": "Library HVAC Unit", "appliance_type": "Air Conditioner", "rated_watts": 1500.0, "standby_watts": 10.0, "status": "ON", "control_mode": "AUTO"},
    ],
    "Seminar Hall": [
        {"name": "Stage Spotlights", "appliance_type": "Light", "rated_watts": 40.0, "standby_watts": 0.0, "status": "OFF", "control_mode": "AUTO"},
        {"name": "Auditorium Fan Bank", "appliance_type": "Fan", "rated_watts": 75.0, "standby_watts": 0.0, "status": "OFF", "control_mode": "AUTO"},
        {"name": "Hall Central AC", "appliance_type": "Air Conditioner", "rated_watts": 1500.0, "standby_watts": 10.0, "status": "STANDBY", "control_mode": "AUTO"},
        {"name": "4K Stage Projector", "appliance_type": "Projector", "rated_watts": 250.0, "standby_watts": 12.0, "status": "OFF", "control_mode": "AUTO"},
        {"name": "Lobby Display TV", "appliance_type": "Television", "rated_watts": 100.0, "standby_watts": 8.0, "status": "ON", "control_mode": "FORCE_ON"},
    ],
}
