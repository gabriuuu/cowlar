import http.server
import socketserver
import urllib.parse
import urllib.request
import json
import sqlite3
import os
import sys
import math
import random
import queue
import threading
import time
from datetime import datetime, timezone, timedelta
from database import get_db, init_db, now_iso
from mqtt_manager import TTNMqttManager, save_config
from firebase_manager import FirebaseManager

if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

PORT = int(os.environ.get("PORT", 8000))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

def get_static_dir():
    # 1. Buscar carpeta static estándar
    cand1 = os.path.join(BASE_DIR, "static")
    if os.path.exists(os.path.join(cand1, "index.html")):
        return cand1
    # 2. Buscar si index.html quedó suelto en la raíz del repositorio
    if os.path.exists(os.path.join(BASE_DIR, "index.html")):
        return BASE_DIR
    # 3. Buscar en el directorio de trabajo actual (CWD)
    cand3 = os.path.join(os.getcwd(), "static")
    if os.path.exists(os.path.join(cand3, "index.html")):
        return cand3
    if os.path.exists(os.path.join(os.getcwd(), "index.html")):
        return os.getcwd()
    return cand1

STATIC_DIR = get_static_dir()

# Variables globales para gestores y tiempo real (SSE)
mqtt_mgr = None
firebase_mgr = FirebaseManager()
_sse_clients = []
_sse_lock = threading.Lock()


def broadcast_sse_event(event_name, data):
    """Empuja eventos en tiempo real al navegador/celular del vaquero vía SSE."""
    payload = f"event: {event_name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode("utf-8")
    with _sse_lock:
        dead = []
        for q in _sse_clients:
            try:
                q.put_nowait(payload)
            except Exception:
                dead.append(q)
        for q in dead:
            _sse_clients.remove(q)


def fire_outbound_webhook(event_payload):
    """Si existe un webhook saliente configurado, notifica asíncronamente eventos específicos."""
    url = os.environ.get("COWLAR_OUTBOUND_WEBHOOK_URL", "").strip()
    if not url and firebase_mgr:
        url = (firebase_mgr.config.get("outbound_webhook_url") or "").strip()
    if not url:
        return

    def _send():
        try:
            req = urllib.request.Request(
                url,
                data=json.dumps(event_payload, ensure_ascii=False).encode("utf-8"),
                method="POST"
            )
            req.add_header("Content-Type", "application/json; charset=utf-8")
            with urllib.request.urlopen(req, timeout=5):
                pass
        except Exception as e:
            print(f"[Webhook Saliente] Error enviando notificación: {e}")

    threading.Thread(target=_send, daemon=True).start()


def point_in_polygon(lat, lng, polygon):
    """Algoritmo Ray-Casting para verificar si una coordenada está dentro de un polígono editable."""
    if not polygon or len(polygon) < 3:
        return True
    inside = False
    n = len(polygon)
    j = n - 1
    for i in range(n):
        yi, xi = float(polygon[i][0]), float(polygon[i][1])
        yj, xj = float(polygon[j][0]), float(polygon[j][1])
        intersect = ((yi > lat) != (yj > lat)) and (
            lng < (xj - xi) * (lat - yi) / ((yj - yi) if (yj - yi) != 0 else 1e-12) + xi
        )
        if intersect:
            inside = not inside
        j = i
    return inside


def hydrate_from_firebase():
    """Restaura estado reciente desde Firebase si la base local arrancó vacía (ej. reinicio en la nube)."""
    snap = firebase_mgr.pull_snapshot()
    if not snap:
        return
    try:
        conn = get_db()
        cur = conn.cursor()
        for c in snap.get("collars", []):
            cid = c.get("collar_id")
            if not cid:
                continue
            cur.execute("""
            INSERT INTO collars (collar_id, cow_name, status, last_seen, last_lat, last_lng, battery_pct, battery_v)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(collar_id) DO UPDATE SET
                status = excluded.status,
                last_seen = excluded.last_seen,
                last_lat = excluded.last_lat,
                last_lng = excluded.last_lng,
                battery_pct = excluded.battery_pct,
                battery_v = excluded.battery_v
            """, (
                cid,
                c.get("cow_name", f"Vaca {cid}"),
                c.get("status", "Pastando"),
                c.get("last_seen", now_iso()),
                c.get("last_lat"),
                c.get("last_lng"),
                c.get("battery_pct", 90),
                c.get("battery_v", 4.0)
            ))
        geo = snap.get("geofence")
        if geo and geo.get("polygon"):
            cur.execute("""
            UPDATE geofences
            SET center_lat = ?, center_lng = ?, radius_meters = ?, paddock_size_meters = ?, polygon_json = ?
            WHERE is_active = 1
            """, (
                float(geo.get("center_lat", -0.3245)),
                float(geo.get("center_lng", -78.4520)),
                float(geo.get("radius_meters", 70.0)),
                float(geo.get("paddock_size_meters", 100.0)),
                json.dumps(geo.get("polygon"))
            ))
        conn.commit()
        conn.close()
        print("[Firebase] Datos restaurados correctamente al iniciar el servidor.")
    except Exception as e:
        print(f"[Firebase] Error hidratando SQLite: {e}")

# Haversine distance in meters
def haversine_distance(lat1, lon1, lat2, lon2):
    R = 6371000  # radius of Earth in meters
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)
    a = (math.sin(delta_phi / 2.0) ** 2 +
         math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2.0) ** 2)
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return R * c

# Behavior Classifier based on MPU-6050 Accelerometer
def classify_activity(pitch, roll, motion):
    if motion > 1.8:
        return "Agitado"
    elif motion > 0.65:
        return "Caminando"
    elif pitch <= -22.0:
        return "Pastando"
    elif -18.0 < pitch < 15.0 and 0.08 <= motion <= 0.35:
        return "Rumia"
    else:
        return "Reposo"

def ingest_telemetry_payload(payload):
    """
    Función unificada que procesa paquetes de telemetría provenientes de:
    - Cliente MQTT en vivo (The Things Network)
    - Webhook HTTP (JSON POST)
    - Banco de pruebas / Simulador
    """
    # 1. Extraer ID del collar / vaca
    collar_id = "COW-01"
    if "end_device_ids" in payload:
        collar_id = payload["end_device_ids"].get("device_id", "COW-01").upper()
        if "01" in collar_id: collar_id = "COW-01"
        elif "02" in collar_id: collar_id = "COW-02"
        elif "03" in collar_id: collar_id = "COW-03"
    elif "collar_id" in payload:
        collar_id = str(payload["collar_id"]).upper()

    # 2. Extraer telemetría (decoded_payload o campos directos)
    data = {}
    if "uplink_message" in payload and "decoded_payload" in payload["uplink_message"]:
        data = payload["uplink_message"]["decoded_payload"]
    elif "decoded_payload" in payload:
        data = payload["decoded_payload"]
    else:
        data = payload

    # 3. Metadatos de Radio LoRaWAN y Gateway
    rssi = -80
    snr = 9.0
    gateway_id = "heltec-htm7603-hacienda"
    if "uplink_message" in payload and "rx_metadata" in payload["uplink_message"]:
        rx_list = payload["uplink_message"]["rx_metadata"]
        if rx_list and len(rx_list) > 0:
            first_rx = rx_list[0]
            rssi = first_rx.get("rssi", -80)
            snr = first_rx.get("snr", 9.0)
            if "gateway_ids" in first_rx:
                gateway_id = first_rx["gateway_ids"].get("gateway_id", gateway_id)
    elif "rssi" in data:
        rssi = int(data.get("rssi", -80))
        snr = float(data.get("snr", 9.0))
        gateway_id = data.get("gateway_id", gateway_id)

    # 4. Valores GPS
    def _num(d, keys, default):
        for k in keys:
            if k in d and d[k] is not None:
                return float(d[k])
        return float(default)

    lat = _num(data, ["lat", "latitude"], -0.3245)
    lng = _num(data, ["lng", "lon", "longitude"], -78.4520)
    alt = _num(data, ["alt", "altitude"], 2650.0)
    speed = _num(data, ["speed", "speed_kmh"], 0.0)
    sats = int(_num(data, ["sats", "satellites"], 8))
    hdop = _num(data, ["hdop"], 1.2)

    # 5. Acelerómetro ADXL345 / MPU-6050 y Comportamiento
    pitch = _num(data, ["pitch"], -30.0)
    roll = _num(data, ["roll"], 2.0)
    motion = _num(data, ["motion", "motion_index"], 0.3)
    activity = data.get("activity") or classify_activity(pitch, roll, motion)

    # 6. Batería Li-Ion
    batt_v = _num(data, ["batt_v", "battery_v"], 3.95)
    batt_pct = int(data.get("batt_pct") if data.get("batt_pct") is not None else (
        data.get("battery_pct") if data.get("battery_pct") is not None else max(0, min(100, (batt_v - 3.2) / (4.15 - 3.2) * 100))
    ))

    timestamp = now_iso()

    # 7. Verificación de Geocerca (Ray-Casting sobre polígono editable + franjas de distancia)
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT status, cow_name FROM collars WHERE collar_id = ?", (collar_id,))
    prev_cow = cur.fetchone()
    prev_status = prev_cow["status"] if prev_cow else None
    cow_name = prev_cow["cow_name"] if prev_cow and prev_cow["cow_name"] else f"Vaca {collar_id}"

    cur.execute("SELECT center_lat, center_lng, radius_meters, polygon_json FROM geofences WHERE is_active = 1 LIMIT 1")
    geo = cur.fetchone()
    is_violation = 0
    dist_center = 0.0
    alert_band = "normal"
    if geo:
        dist_center = haversine_distance(lat, lng, geo["center_lat"], geo["center_lng"])
        poly = None
        if geo["polygon_json"]:
            try:
                poly = json.loads(geo["polygon_json"])
            except Exception:
                poly = None
        if poly and len(poly) >= 3:
            if not point_in_polygon(lat, lng, poly):
                is_violation = 1
        elif dist_center > geo["radius_meters"]:
            is_violation = 1

        if is_violation:
            extra_m = max(0.0, dist_center - float(geo["radius_meters"] or 70.0))
            alert_band = "critico_robo" if extra_m >= 50.0 else "advertencia_borde"

    # 8. Guardar en Base de Datos Local
    cur.execute("""
    INSERT INTO telemetry (
        collar_id, timestamp, latitude, longitude, altitude, speed_kmh,
        satellites, hdop, pitch, roll, motion_index, activity,
        battery_v, battery_pct, rssi, snr, gateway_id,
        is_geofence_violation, raw_json
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        collar_id, timestamp, lat, lng, alt, speed,
        sats, hdop, pitch, roll, motion, activity,
        batt_v, batt_pct, rssi, snr, gateway_id,
        is_violation, json.dumps(payload)
    ))

    final_status = "Alerta: Fuera de Zona" if is_violation else activity
    cur.execute("""
    INSERT INTO collars (collar_id, cow_name, status, last_seen, last_lat, last_lng, battery_pct, battery_v)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT(collar_id) DO UPDATE SET
        status = excluded.status,
        last_seen = excluded.last_seen,
        last_lat = excluded.last_lat,
        last_lng = excluded.last_lng,
        battery_pct = excluded.battery_pct,
        battery_v = excluded.battery_v
    """, (collar_id, cow_name, final_status, timestamp, lat, lng, batt_pct, batt_v))

    # 9. Crear Alertas por Franjas de Riesgo
    generated_alerts = []
    if is_violation:
        if alert_band == "critico_robo":
            msg = f"¡URGENTE (Nivel Crítico)! {cow_name} ({collar_id}) está muy lejos del potrero ({round(dist_center, 1)} m). Posible robo o fuga."
            lvl = "danger"
        else:
            msg = f"¡ALERTA DE CERCO! {cow_name} ({collar_id}) cruzó el límite del potrero ({round(dist_center, 1)} m del centro)."
            lvl = "danger"
        cur.execute("""
        INSERT INTO alerts (collar_id, alert_type, level, message, timestamp)
        VALUES (?, 'GEOFENCE', ?, ?, ?)
        """, (collar_id, lvl, msg, timestamp))
        generated_alerts.append({
            "id": cur.lastrowid, "collar_id": collar_id, "cow_name": cow_name,
            "alert_type": "GEOFENCE", "level": lvl, "band": alert_band,
            "message": msg, "timestamp": timestamp, "lat": lat, "lng": lng,
            "maps_url": f"https://www.google.com/maps?q={lat},{lng}"
        })

    if batt_pct < 20:
        msg = f"Batería crítica en collar {collar_id} ({batt_pct}% - {batt_v:.2f}V). Recargar pronto."
        cur.execute("""
        INSERT INTO alerts (collar_id, alert_type, level, message, timestamp)
        VALUES (?, 'BATTERY_LOW', 'warning', ?, ?)
        """, (collar_id, msg, timestamp))
        generated_alerts.append({
            "id": cur.lastrowid, "collar_id": collar_id, "cow_name": cow_name,
            "alert_type": "BATTERY_LOW", "level": "warning", "band": "bateria_critica",
            "message": msg, "timestamp": timestamp, "lat": lat, "lng": lng,
            "maps_url": f"https://www.google.com/maps?q={lat},{lng}"
        })

    if motion > 2.0 or activity == "Agitado":
        msg = f"Agitación brusca detectada en {cow_name} ({collar_id}) — Posible celo, parto o susto."
        cur.execute("""
        INSERT INTO alerts (collar_id, alert_type, level, message, timestamp)
        VALUES (?, 'HIGH_ACCEL', 'warning', ?, ?)
        """, (collar_id, msg, timestamp))
        generated_alerts.append({
            "id": cur.lastrowid, "collar_id": collar_id, "cow_name": cow_name,
            "alert_type": "HIGH_ACCEL", "level": "warning", "band": "agitacion_celo",
            "message": msg, "timestamp": timestamp, "lat": lat, "lng": lng,
            "maps_url": f"https://www.google.com/maps?q={lat},{lng}"
        })

    conn.commit()
    conn.close()

    # 10. Sincronizar con Firebase (Estado + Telemetría + Eventos de Comportamiento)
    maps_url = f"https://www.google.com/maps?q={lat},{lng}"
    collar_doc = {
        "collar_id": collar_id, "cow_name": cow_name, "status": final_status,
        "activity": activity, "last_seen": timestamp, "last_lat": lat, "last_lng": lng,
        "battery_pct": batt_pct, "battery_v": batt_v, "pitch": pitch, "roll": roll,
        "motion_index": motion, "rssi": rssi, "snr": snr, "gateway_id": gateway_id,
        "is_geofence_violation": bool(is_violation), "distance_to_center_m": round(dist_center, 1),
        "maps_url": maps_url
    }
    telemetry_doc = {
        "collar_id": collar_id, "cow_name": cow_name, "timestamp": timestamp,
        "latitude": lat, "longitude": lng, "altitude": alt, "speed_kmh": speed,
        "satellites": sats, "pitch": pitch, "roll": roll, "motion_index": motion,
        "activity": activity, "battery_v": batt_v, "battery_pct": batt_pct,
        "rssi": rssi, "snr": snr, "gateway_id": gateway_id,
        "is_geofence_violation": bool(is_violation)
    }
    is_specific_behavior = bool(
        generated_alerts or activity in ["Agitado", "Pastando", "Rumia"] or (prev_status != final_status)
    )
    behavior_event = {
        "collar_id": collar_id, "cow_name": cow_name, "activity": activity,
        "status": final_status, "previous_status": prev_status or "Inicial",
        "alert_band": alert_band, "timestamp": timestamp, "lat": lat, "lng": lng,
        "maps_url": maps_url, "trigger_reason": "alert" if generated_alerts else "behavior_update"
    } if is_specific_behavior else None

    fb_res = firebase_mgr.push_telemetry_event(
        collar_doc, telemetry_doc, alert_records=generated_alerts, behavior_event=behavior_event
    )

    # 11. Enviar directo al Vaquero vía SSE y Webhook saliente si aplica
    live_event = {
        "collar": collar_doc,
        "alerts": generated_alerts,
        "behavior_event": behavior_event,
        "firebase": fb_res,
        "timestamp": timestamp
    }
    broadcast_sse_event("cowlar_update", live_event)
    if generated_alerts or (prev_status and prev_status != final_status):
        fire_outbound_webhook(live_event)

    return {
        "status": "success",
        "message": "Telemetría registrada exitosamente",
        "collar_id": collar_id,
        "activity": activity,
        "is_geofence_violation": bool(is_violation),
        "distance_to_center_m": round(dist_center, 1),
        "firebase": fb_res,
        "alerts_triggered": len(generated_alerts),
        "timestamp": timestamp
    }


class CowlarRequestHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=get_static_dir(), **kwargs)

    def do_HEAD(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path in ["/", "/index.html", "/healthz", "/style.css", "/app.js", "/favicon.ico"]:
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        return super().do_HEAD()

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type, Authorization')
        self.end_headers()

    def send_json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        # 1. API: List Collars & Latest Telemetry
        if path == "/api/collars":
            conn = get_db()
            cur = conn.cursor()
            cur.execute("""
            SELECT c.*, 
                   t.pitch, t.roll, t.motion_index, t.activity, 
                   t.rssi, t.snr, t.speed_kmh, t.satellites, t.gateway_id
            FROM collars c
            LEFT JOIN telemetry t ON t.id = (
                SELECT MAX(id) FROM telemetry WHERE collar_id = c.collar_id
            )
            ORDER BY c.collar_id ASC
            """)
            rows = [dict(r) for r in cur.fetchall()]
            conn.close()
            return self.send_json({"collars": rows})

        # 2. API: Collar History
        elif path.startswith("/api/collars/") and path.endswith("/history"):
            parts = path.strip("/").split("/")
            collar_id = parts[2]
            limit = int(query.get("limit", [100])[0])
            conn = get_db()
            cur = conn.cursor()
            cur.execute("""
            SELECT id, collar_id, timestamp, latitude, longitude, altitude, 
                   speed_kmh, satellites, hdop, pitch, roll, motion_index, 
                   activity, battery_v, battery_pct, rssi, snr, is_geofence_violation
            FROM telemetry
            WHERE collar_id = ?
            ORDER BY id DESC
            LIMIT ?
            """, (collar_id, limit))
            rows = [dict(r) for r in cur.fetchall()]
            conn.close()
            return self.send_json({"collar_id": collar_id, "history": rows})

        # 3. API: Dashboard Statistics
        elif path == "/api/dashboard/stats":
            conn = get_db()
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM collars")
            total_cows = cur.fetchone()[0]

            cur.execute("SELECT AVG(battery_pct) FROM collars")
            avg_batt = round(cur.fetchone()[0] or 0, 1)

            cur.execute("SELECT COUNT(*) FROM alerts WHERE is_resolved = 0")
            active_alerts = cur.fetchone()[0]

            cur.execute("""
            SELECT activity, COUNT(*) as count 
            FROM (SELECT activity FROM telemetry ORDER BY id DESC LIMIT 200)
            GROUP BY activity
            """)
            act_rows = cur.fetchall()
            activity_breakdown = {r["activity"] or "Otro": r["count"] for r in act_rows}

            conn.close()
            return self.send_json({
                "total_cows": total_cows,
                "average_battery_pct": avg_batt,
                "active_alerts_count": active_alerts,
                "activity_breakdown": activity_breakdown
            })

        # 4. API: Geofence details
        elif path == "/api/geofence":
            conn = get_db()
            cur = conn.cursor()
            cur.execute("SELECT * FROM geofences WHERE is_active = 1 LIMIT 1")
            row = cur.fetchone()
            conn.close()
            if row:
                d = dict(row)
                d["polygon"] = json.loads(d["polygon_json"])
                return self.send_json(d)
            return self.send_json({"error": "No active geofence"}, 404)

        # 5. API: Active Alerts
        elif path == "/api/alerts":
            conn = get_db()
            cur = conn.cursor()
            cur.execute("SELECT * FROM alerts WHERE is_resolved = 0 ORDER BY id DESC LIMIT 50")
            rows = [dict(r) for r in cur.fetchall()]
            conn.close()
            return self.send_json({"alerts": rows})

        # 6. API: Estado del Cliente MQTT
        elif path == "/api/mqtt/status":
            if mqtt_mgr:
                return self.send_json(mqtt_mgr.get_status())
            return self.send_json({"connected": False, "status_text": "Gestor MQTT no inicializado"})

        # 6b. API: Estado de Firebase
        elif path == "/api/firebase/status":
            return self.send_json(firebase_mgr.get_status())

        # 6c. API: Flujo en tiempo real al vaquero (Server-Sent Events)
        elif path == "/api/events/stream":
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream; charset=utf-8')
            self.send_header('Cache-Control', 'no-cache')
            self.send_header('Connection', 'keep-alive')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()

            q = queue.Queue(maxsize=50)
            with _sse_lock:
                _sse_clients.append(q)
            try:
                welcome = f"event: connected\ndata: {json.dumps({'status': 'live', 'firebase': firebase_mgr.get_status()})}\n\n".encode("utf-8")
                self.wfile.write(welcome)
                self.wfile.flush()
                while True:
                    try:
                        msg = q.get(timeout=20)
                        self.wfile.write(msg)
                        self.wfile.flush()
                    except queue.Empty:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
            except Exception:
                pass
            finally:
                with _sse_lock:
                    if q in _sse_clients:
                        _sse_clients.remove(q)
            return

        # 6d. API: Matriz horaria y franjas del día + eventos de celo
        elif path == "/api/behavior/timeline":
            collar_id = query.get("collar_id", ["ALL"])[0]
            conn = get_db()
            cur = conn.cursor()
            if collar_id and collar_id != "ALL":
                cur.execute("""
                SELECT timestamp, collar_id, activity, pitch, motion_index, is_geofence_violation
                FROM telemetry WHERE collar_id = ? ORDER BY id DESC LIMIT 300
                """, (collar_id,))
            else:
                cur.execute("""
                SELECT timestamp, collar_id, activity, pitch, motion_index, is_geofence_violation
                FROM telemetry ORDER BY id DESC LIMIT 300
                """)
            rows = [dict(r) for r in cur.fetchall()]

            cur.execute("""
            SELECT timestamp, collar_id, alert_type, message
            FROM alerts WHERE alert_type = 'HIGH_ACCEL' ORDER BY id DESC LIMIT 20
            """)
            estrus_events = [dict(r) for r in cur.fetchall()]
            conn.close()

            slots = {
                "Madrugada (00-06)": {"Pastando": 0, "Rumia": 0, "Reposo": 0, "Caminando": 0, "Agitado": 0},
                "Mañana (06-12)":    {"Pastando": 0, "Rumia": 0, "Reposo": 0, "Caminando": 0, "Agitado": 0},
                "Tarde (12-18)":     {"Pastando": 0, "Rumia": 0, "Reposo": 0, "Caminando": 0, "Agitado": 0},
                "Noche (18-24)":     {"Pastando": 0, "Rumia": 0, "Reposo": 0, "Caminando": 0, "Agitado": 0},
            }
            act_counts = {"Pastando": 0, "Rumia": 0, "Reposo": 0, "Caminando": 0, "Agitado": 0}
            for r in rows:
                act = r.get("activity") or "Reposo"
                if act not in act_counts:
                    act = "Reposo"
                act_counts[act] += 1
                ts = str(r.get("timestamp") or "")
                hour = 12
                try:
                    if " " in ts:
                        hour = int(ts.split(" ")[1].split(":")[0])
                except Exception:
                    hour = 12
                if hour < 6:
                    slot = "Madrugada (00-06)"
                elif hour < 12:
                    slot = "Mañana (06-12)"
                elif hour < 18:
                    slot = "Tarde (12-18)"
                else:
                    slot = "Noche (18-24)"
                slots[slot][act] += 1

            total_samples = max(1, sum(act_counts.values()))
            hours_summary = {k: round((v / total_samples) * 24.0, 1) for k, v in act_counts.items()}
            return self.send_json({
                "collar_id": collar_id,
                "total_samples": sum(act_counts.values()),
                "hours_summary": hours_summary,
                "slots": slots,
                "estrus_events": estrus_events
            })

        # 7. API: CSV Export
        elif path == "/api/export/csv":
            conn = get_db()
            cur = conn.cursor()
            cur.execute("""
            SELECT t.id, t.timestamp, t.collar_id, c.cow_name, t.latitude, t.longitude,
                   t.altitude, t.speed_kmh, t.satellites, t.pitch, t.roll, t.motion_index,
                   t.activity, t.battery_v, t.battery_pct, t.rssi, t.snr, t.gateway_id,
                   t.is_geofence_violation
            FROM telemetry t
            LEFT JOIN collars c ON c.collar_id = t.collar_id
            ORDER BY t.id DESC LIMIT 1000
            """)
            rows = cur.fetchall()
            conn.close()

            csv_lines = [
                "ID;FechaHora;CollarID;NombreVaca;Latitud;Longitud;Altitud;VelocidadKmH;Satelites;InclinacionPitch;GiroRoll;IndiceMovimiento;Actividad;BateriaVoltios;BateriaPct;RSSI_dBm;SNR_dB;GatewayID;AlertaCerco"
            ]
            for r in rows:
                csv_lines.append(";".join(str(r[k] if r[k] is not None else "") for k in r.keys()))

            csv_content = "\r\n".join(csv_lines).encode("utf-8-sig")
            self.send_response(200)
            self.send_header('Content-Type', 'text/csv; charset=utf-8')
            self.send_header('Content-Disposition', 'attachment; filename="Cowlar_Telemetria_Historica.csv"')
            self.send_header('Content-Length', str(len(csv_content)))
            self.end_headers()
            return self.wfile.write(csv_content)

        # Manejo explícito de archivos estáticos para la nube (Render)
        s_dir = get_static_dir()
        if path in ["/", "/index.html"]:
            idx_file = os.path.join(s_dir, "index.html")
            if os.path.exists(idx_file):
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                with open(idx_file, 'rb') as f:
                    content = f.read()
                self.send_header('Content-Length', str(len(content)))
                self.end_headers()
                return self.wfile.write(content)
            else:
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                html = """<!DOCTYPE html><html lang="es"><head><meta charset="utf-8"><title>Cowlar</title><style>body{background:#0c120e;color:#fff;font-family:sans-serif;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;padding:20px;text-align:center;}div{background:#17201a;border:1px solid rgba(56,178,89,0.3);padding:30px;border-radius:14px;max-width:500px;}h2{color:#38b259;}p{color:#8ca493;line-height:1.6;}</style></head><body><div><h2>Servidor Cowlar Activo</h2><p>El servidor est&aacute; corriendo en Render, pero falta subir la carpeta <strong>static</strong> (con index.html, style.css y app.js) a tu repositorio de GitHub.</p></div></body></html>""".encode('utf-8')
                self.send_header('Content-Length', str(len(html)))
                self.end_headers()
                return self.wfile.write(html)
        elif path in ["/style.css", "/static/style.css"]:
            css_file = os.path.join(s_dir, "style.css")
            if os.path.exists(css_file):
                self.send_response(200)
                self.send_header('Content-Type', 'text/css; charset=utf-8')
                with open(css_file, 'rb') as f:
                    content = f.read()
                self.send_header('Content-Length', str(len(content)))
                self.end_headers()
                return self.wfile.write(content)
        elif path in ["/app.js", "/static/app.js"]:
            js_file = os.path.join(s_dir, "app.js")
            if os.path.exists(js_file):
                self.send_response(200)
                self.send_header('Content-Type', 'application/javascript; charset=utf-8')
                with open(js_file, 'rb') as f:
                    content = f.read()
                self.send_header('Content-Length', str(len(content)))
                self.end_headers()
                return self.wfile.write(content)
        elif path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return

        # Static fallback
        if path.startswith("/static/"):
            self.path = path[7:]
        return super().do_GET()

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        content_len = int(self.headers.get('Content-Length', 0))
        body = self.rfile.read(content_len).decode('utf-8', errors='ignore') if content_len > 0 else "{}"
        try:
            payload = json.loads(body)
        except Exception:
            payload = {}

        # 1. THE THINGS NETWORK (TTN) WEBHOOK / UPLINK INGESTION
        if path in ["/api/ttn/webhook", "/api/uplink"]:
            expected_secret = os.environ.get("TTN_WEBHOOK_SECRET", "").strip()
            if expected_secret:
                provided = (self.headers.get("X-Webhook-Secret") or self.headers.get("Authorization") or "").replace("Bearer ", "").strip()
                if provided != expected_secret:
                    return self.send_json({"error": "Unauthorized webhook secret"}, 401)
            result = ingest_telemetry_payload(payload)
            return self.send_json(result)

        # 2. SIMULATION TICK
        elif path == "/api/simulate/tick":
            return self.handle_simulation_tick(payload)

        # 3. RESOLVE ALERT
        elif path.startswith("/api/alerts/") and path.endswith("/resolve"):
            parts = path.strip("/").split("/")
            alert_id = parts[2]
            conn = get_db()
            cur = conn.cursor()
            cur.execute("UPDATE alerts SET is_resolved = 1 WHERE id = ?", (alert_id,))
            conn.commit()
            conn.close()
            broadcast_sse_event("alert_resolved", {"id": alert_id})
            return self.send_json({"status": "resolved", "id": alert_id})

        # 4. UPDATE GEOFENCE (soporta polígono/rectángulo editable por el usuario)
        elif path == "/api/geofence":
            custom_poly = payload.get("polygon")
            name = payload.get("name", "Potrero Editado por Usuario")

            if isinstance(custom_poly, list) and len(custom_poly) >= 3:
                polygon = [[float(p[0]), float(p[1])] for p in custom_poly]
                if polygon[0] != polygon[-1]:
                    polygon.append(list(polygon[0]))
                lats = [p[0] for p in polygon[:-1]]
                lngs = [p[1] for p in polygon[:-1]]
                center_lat = sum(lats) / len(lats)
                center_lng = sum(lngs) / len(lngs)
                radius = max(haversine_distance(center_lat, center_lng, p[0], p[1]) for p in polygon[:-1])
                paddock_size = round(radius * 1.414, 1)
            else:
                center_lat = float(payload.get("center_lat", -0.3245))
                center_lng = float(payload.get("center_lng", -78.4520))
                radius = float(payload.get("radius_meters", 70.0))
                paddock_size = float(payload.get("paddock_size_meters", 100.0))
                delta = (paddock_size / 2.0) / 111320.0
                polygon = [
                    [center_lat + delta, center_lng - delta],
                    [center_lat + delta, center_lng + delta],
                    [center_lat - delta, center_lng + delta],
                    [center_lat - delta, center_lng - delta],
                    [center_lat + delta, center_lng - delta]
                ]

            conn = get_db()
            cur = conn.cursor()
            cur.execute("""
            UPDATE geofences 
            SET name = ?, center_lat = ?, center_lng = ?, radius_meters = ?, paddock_size_meters = ?, polygon_json = ?
            WHERE is_active = 1
            """, (name, center_lat, center_lng, radius, paddock_size, json.dumps(polygon)))
            conn.commit()
            conn.close()

            geo_doc = {
                "name": name,
                "center_lat": center_lat,
                "center_lng": center_lng,
                "radius_meters": round(radius, 1),
                "paddock_size_meters": paddock_size,
                "polygon": polygon,
                "updated_at": now_iso()
            }
            firebase_mgr.push_geofence(geo_doc)
            broadcast_sse_event("geofence_updated", geo_doc)
            return self.send_json({"status": "updated", **geo_doc})

        # 4b. CONFIGURACIÓN Y PRUEBA DE FIREBASE
        elif path == "/api/firebase/config":
            st = firebase_mgr.reload(payload)
            return self.send_json({"status": "saved", "firebase": st})

        elif path == "/api/firebase/test":
            res = firebase_mgr.test_connection()
            return self.send_json(res, status=200 if res.get("ok") else 400)

        # 4c. VERIFICACIÓN DE PIN ADMINISTRADOR (Roles Vaquero vs Admin)
        elif path == "/api/admin/verify":
            expected_pin = os.environ.get("COWLAR_ADMIN_PIN", "1234").strip()
            pin = str(payload.get("pin", "")).strip()
            return self.send_json({"ok": pin == expected_pin})

        # 5. CONFIGURACIÓN MQTT
        elif path == "/api/mqtt/config":
            if mqtt_mgr:
                mqtt_mgr.update_config(payload)
                if payload.get("connect_now", False) or payload.get("enabled", False):
                    mqtt_mgr.start()
                else:
                    mqtt_mgr.stop()
                return self.send_json({"status": "saved", "mqtt": mqtt_mgr.get_status()})
            return self.send_json({"error": "MQTT no disponible"}, 500)

        elif path == "/api/mqtt/connect":
            if mqtt_mgr:
                mqtt_mgr.config["enabled"] = True
                save_config(mqtt_mgr.config)
                mqtt_mgr.start()
                return self.send_json({"status": "connecting", "mqtt": mqtt_mgr.get_status()})
            return self.send_json({"error": "MQTT no disponible"}, 500)

        elif path == "/api/mqtt/disconnect":
            if mqtt_mgr:
                mqtt_mgr.config["enabled"] = False
                save_config(mqtt_mgr.config)
                mqtt_mgr.stop()
                return self.send_json({"status": "disconnected", "mqtt": mqtt_mgr.get_status()})
            return self.send_json({"status": "disconnected"})

        return self.send_json({"error": "Endpoint not found"}, 404)

    def handle_simulation_tick(self, payload):
        collar_id = payload.get("collar_id", "COW-01")
        scenario = payload.get("scenario", "normal")

        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT * FROM collars WHERE collar_id = ?", (collar_id,))
        cow = cur.fetchone()
        
        cur.execute("SELECT center_lat, center_lng, radius_meters FROM geofences WHERE is_active = 1 LIMIT 1")
        geo = cur.fetchone()
        center_lat = geo["center_lat"] if geo else -0.3245
        center_lng = geo["center_lng"] if geo else -78.4520

        current_lat = cow["last_lat"] if cow and cow["last_lat"] else center_lat
        current_lng = cow["last_lng"] if cow and cow["last_lng"] else center_lng
        current_batt_v = cow["battery_v"] if cow and cow["battery_v"] else 3.98

        if scenario == "escape":
            new_lat = center_lat + 0.00110
            new_lng = center_lng + 0.00115
            pitch = -10.0
            roll = 5.0
            motion = 1.1
            activity = "Caminando"
            speed = 3.2
            batt_v = current_batt_v
        elif scenario == "low_battery":
            new_lat = current_lat + random.uniform(-0.00008, 0.00008)
            new_lng = current_lng + random.uniform(-0.00008, 0.00008)
            pitch = -5.0
            roll = 0.0
            motion = 0.05
            activity = "Reposo"
            speed = 0.0
            batt_v = 3.32
        elif scenario == "agitated":
            new_lat = current_lat + random.uniform(-0.00015, 0.00015)
            new_lng = current_lng + random.uniform(-0.00015, 0.00015)
            pitch = random.uniform(15.0, 35.0)
            roll = random.uniform(-25.0, 25.0)
            motion = 2.45
            activity = "Agitado"
            speed = 4.5
            batt_v = current_batt_v
        else: # normal
            r = random.random()
            new_lat = current_lat + random.uniform(-0.00005, 0.00005)
            new_lng = current_lng + random.uniform(-0.00005, 0.00005)
            dist_to_center = haversine_distance(new_lat, new_lng, center_lat, center_lng)
            if dist_to_center > 45:
                new_lat = center_lat + random.uniform(-0.0001, 0.0001)
                new_lng = center_lng + random.uniform(-0.0001, 0.0001)

            if r < 0.60:
                activity = "Pastando"
                pitch = random.uniform(-35.0, -22.0)
                roll = random.uniform(-8.0, 8.0)
                motion = random.uniform(0.15, 0.45)
                speed = random.uniform(0.1, 0.4)
            elif r < 0.85:
                activity = "Rumia"
                pitch = random.uniform(-15.0, 5.0)
                roll = random.uniform(-5.0, 5.0)
                motion = random.uniform(0.10, 0.28)
                speed = 0.0
            elif r < 0.95:
                activity = "Reposo"
                pitch = random.uniform(-5.0, 5.0)
                roll = random.uniform(-2.0, 2.0)
                motion = random.uniform(0.01, 0.06)
                speed = 0.0
            else:
                activity = "Caminando"
                pitch = random.uniform(-10.0, 15.0)
                roll = random.uniform(-10.0, 10.0)
                motion = random.uniform(0.65, 1.1)
                speed = random.uniform(0.8, 1.8)

            batt_v = max(3.3, current_batt_v - 0.001)

        conn.close()

        sim_payload = {
            "end_device_ids": {"device_id": collar_id.lower()},
            "uplink_message": {
                "decoded_payload": {
                    "lat": round(new_lat, 6),
                    "lng": round(new_lng, 6),
                    "alt": 2650.0 + random.uniform(-1.0, 1.0),
                    "speed": round(speed, 1),
                    "sats": random.randint(8, 11),
                    "hdop": round(random.uniform(0.9, 1.3), 1),
                    "pitch": round(pitch, 1),
                    "roll": round(roll, 1),
                    "motion": round(motion, 2),
                    "activity": activity,
                    "batt_v": round(batt_v, 2),
                    "batt_pct": int(max(0, min(100, (batt_v - 3.2) / (4.15 - 3.2) * 100)))
                },
                "rx_metadata": [{
                    "gateway_ids": {"gateway_id": "heltec-htm7603-hacienda"},
                    "rssi": random.randint(-88, -74),
                    "snr": round(random.uniform(7.5, 11.2), 1)
                }]
            }
        }
        res = ingest_telemetry_payload(sim_payload)
        return self.send_json(res)


def run_server():
    global mqtt_mgr
    init_db()
    hydrate_from_firebase()

    # Inicializar cliente MQTT en segundo plano
    mqtt_mgr = TTNMqttManager(ingest_telemetry_payload)
    if mqtt_mgr.config.get("enabled", False) and mqtt_mgr.config.get("api_key"):
        print("[MQTT] Iniciando conexión automática con The Things Network...")
        mqtt_mgr.start()

    socketserver.TCPServer.allow_reuse_address = True
    server_address = ('', PORT)
    with socketserver.ThreadingTCPServer(server_address, CowlarRequestHandler) as httpd:
        print("================================================================")
        print("  COWLAR - Servidor Web & Ingesta TTN (MQTT + Webhook)")
        print(f"  Dashboard Web:   http://localhost:{PORT}")
        print(f"  Cliente MQTT:    Conexión nativa a nam1.cloud.thethings.network")
        print(f"  Webhook TTN URL: http://localhost:{PORT}/api/ttn/webhook")
        print("================================================================")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nDeteniendo servidor Cowlar...")
            if mqtt_mgr:
                mqtt_mgr.stop()
            print("Servidor cerrado.")

if __name__ == "__main__":
    run_server()
