"""
Módulo de integración con Firebase (Cloud Firestore y Firebase Realtime Database)
para Cowlar — Proyecto de Grado UETS.

Soporta dos modos de conexión:
1. Cloud Firestore (mediante Service Account JSON y google-auth + requests,
   o variable de entorno FIREBASE_SERVICE_ACCOUNT_JSON).
2. Firebase Realtime Database (mediante REST API estándar con urllib, cero dependencias).

Nunca detiene el servidor si Firebase no está configurado o si no hay internet;
degrada de forma segura manteniendo SQLite local como caché rápida.
"""

import json
import os
import threading
import urllib.request
import urllib.error
from datetime import datetime, timezone

try:
    import requests as _requests
    from google.oauth2 import service_account as _sa
    from google.auth.transport.requests import Request as _GoogleAuthRequest
    HAS_GOOGLE_AUTH = True
except ImportError:
    _requests = None
    _sa = None
    _GoogleAuthRequest = None
    HAS_GOOGLE_AUTH = False

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "firebase_config.json")
KEY_PATH = os.path.join(BASE_DIR, "firebase_key.json")

DEFAULT_CONFIG = {
    "enabled": False,
    "mode": "rtdb",  # "rtdb" (Realtime Database) o "firestore"
    "database_url": "",  # ej. https://cowlar-tesis-default-rtdb.firebaseio.com
    "auth_token": "",    # opcional para RTDB si tiene reglas privadas
    "project_id": "",    # para Firestore
    "service_account_json": ""  # JSON en texto o ruta a archivo
}


def load_firebase_config():
    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    cfg.update(data)
        except Exception:
            pass

    # Variables de entorno tienen prioridad (para Render / Cloud Run Secret Manager)
    env_db_url = os.environ.get("FIREBASE_DB_URL", "").strip()
    env_token = os.environ.get("FIREBASE_AUTH_TOKEN", "").strip()
    env_sa = os.environ.get("FIREBASE_SERVICE_ACCOUNT_JSON", "").strip()
    env_proj = os.environ.get("FIREBASE_PROJECT_ID", "").strip()

    if env_db_url:
        cfg["database_url"] = env_db_url
        cfg["enabled"] = True
        cfg["mode"] = "rtdb"
    if env_token:
        cfg["auth_token"] = env_token
    if env_sa:
        cfg["service_account_json"] = env_sa
        cfg["enabled"] = True
        cfg["mode"] = "firestore"
    elif os.path.exists(KEY_PATH) and not cfg.get("service_account_json"):
        cfg["service_account_json"] = KEY_PATH
        if cfg.get("mode") == "firestore":
            cfg["enabled"] = True
    if env_proj:
        cfg["project_id"] = env_proj

    return cfg


def save_firebase_config(new_cfg):
    cfg = load_firebase_config()
    cfg.update(new_cfg or {})
    # Limpiar trailing slash en database_url
    if cfg.get("database_url"):
        cfg["database_url"] = cfg["database_url"].strip().rstrip("/")
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)
    return cfg


def _to_firestore_value(val):
    if val is None:
        return {"nullValue": None}
    if isinstance(val, bool):
        return {"booleanValue": val}
    if isinstance(val, int):
        return {"integerValue": str(val)}
    if isinstance(val, float):
        return {"doubleValue": val}
    if isinstance(val, dict):
        return {"mapValue": {"fields": {str(k): _to_firestore_value(v) for k, v in val.items()}}}
    if isinstance(val, list):
        return {"arrayValue": {"values": [_to_firestore_value(v) for v in val]}}
    return {"stringValue": str(val)}


def _from_firestore_value(v):
    if "stringValue" in v:
        return v["stringValue"]
    if "integerValue" in v:
        return int(v["integerValue"])
    if "doubleValue" in v:
        return float(v["doubleValue"])
    if "booleanValue" in v:
        return bool(v["booleanValue"])
    if "nullValue" in v:
        return None
    if "timestampValue" in v:
        return v["timestampValue"]
    if "arrayValue" in v:
        return [_from_firestore_value(x) for x in v["arrayValue"].get("values", [])]
    if "mapValue" in v:
        return {k: _from_firestore_value(val) for k, val in v["mapValue"].get("fields", {}).items()}
    return None


class FirebaseManager:
    def __init__(self):
        self.config = load_firebase_config()
        self._lock = threading.Lock()
        self._credentials = None
        self.status = {
            "enabled": bool(self.config.get("enabled", False)),
            "mode": self.config.get("mode", "rtdb"),
            "connected": False,
            "writes_count": 0,
            "last_sync": None,
            "last_error": None,
            "firestore_sdk_available": HAS_GOOGLE_AUTH,
        }

    def reload(self, new_cfg=None):
        with self._lock:
            if new_cfg is not None:
                self.config = save_firebase_config(new_cfg)
            else:
                self.config = load_firebase_config()
            self._credentials = None
            self.status["enabled"] = bool(self.config.get("enabled", False))
            self.status["mode"] = self.config.get("mode", "rtdb")
            self.status["last_error"] = None
            return self.get_status()

    def get_status(self):
        s = dict(self.status)
        s["database_url"] = self.config.get("database_url", "")
        s["project_id"] = self.config.get("project_id", "")
        s["has_service_account"] = bool(self.config.get("service_account_json", "").strip())
        s["has_auth_token"] = bool(self.config.get("auth_token", "").strip())
        return s

    def is_configured(self):
        if not self.config.get("enabled"):
            return False
        if self.config.get("mode") == "firestore":
            return bool(self.config.get("service_account_json", "").strip())
        return bool(self.config.get("database_url", "").strip())

    def _get_firestore_token_and_project(self):
        if not HAS_GOOGLE_AUTH:
            raise RuntimeError("Falta instalar google-auth y requests para modo Firestore (usa Realtime Database URL o instala requirements.txt).")

        raw_sa = self.config.get("service_account_json", "").strip()
        if not raw_sa:
            raise RuntimeError("No hay Service Account JSON configurado para Firestore.")

        if self._credentials is None:
            scopes = ["https://www.googleapis.com/auth/datastore"]
            if raw_sa.startswith("{"):
                info = json.loads(raw_sa)
                self._credentials = _sa.Credentials.from_service_account_info(info, scopes=scopes)
                if not self.config.get("project_id") and info.get("project_id"):
                    self.config["project_id"] = info["project_id"]
            elif os.path.exists(raw_sa):
                self._credentials = _sa.Credentials.from_service_account_file(raw_sa, scopes=scopes)
                with open(raw_sa, "r", encoding="utf-8") as f:
                    info = json.load(f)
                if not self.config.get("project_id") and info.get("project_id"):
                    self.config["project_id"] = info["project_id"]
            else:
                raise RuntimeError("La ruta o JSON de Service Account no es válida.")

        if not self._credentials.valid:
            self._credentials.refresh(_GoogleAuthRequest())

        proj = self.config.get("project_id") or getattr(self._credentials, "project_id", "")
        if not proj:
            raise RuntimeError("No se encontró project_id en el Service Account.")
        return self._credentials.token, proj

    def _rtdb_request(self, path, method="GET", data=None):
        base = self.config.get("database_url", "").strip().rstrip("/")
        if not base:
            raise RuntimeError("Falta configurar database_url de Firebase Realtime Database.")
        clean_path = path.strip("/")
        url = f"{base}/{clean_path}.json"
        token = self.config.get("auth_token", "").strip()
        if token:
            url += f"?auth={token}"

        body = json.dumps(data, ensure_ascii=False).encode("utf-8") if data is not None else None
        req = urllib.request.Request(url, data=body, method=method)
        req.add_header("Content-Type", "application/json; charset=utf-8")
        with urllib.request.urlopen(req, timeout=6) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
            return json.loads(raw) if raw else {}

    def _firestore_write_doc(self, collection, doc_id, data_dict):
        token, proj = self._get_firestore_token_and_project()
        base = f"https://firestore.googleapis.com/v1/projects/{proj}/databases/(default)/documents"
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        payload = {"fields": {str(k): _to_firestore_value(v) for k, v in data_dict.items()}}

        if doc_id:
            url = f"{base}/{collection}/{doc_id}"
            r = _requests.patch(url, headers=headers, json=payload, timeout=6)
        else:
            url = f"{base}/{collection}"
            r = _requests.post(url, headers=headers, json=payload, timeout=6)
        if r.status_code >= 400:
            raise RuntimeError(f"Firestore HTTP {r.status_code}: {r.text[:180]}")
        return r.json()

    def _firestore_list_docs(self, collection, page_size=50):
        token, proj = self._get_firestore_token_and_project()
        url = f"https://firestore.googleapis.com/v1/projects/{proj}/databases/(default)/documents/{collection}?pageSize={page_size}"
        headers = {"Authorization": f"Bearer {token}"}
        r = _requests.get(url, headers=headers, timeout=6)
        if r.status_code >= 400:
            raise RuntimeError(f"Firestore HTTP {r.status_code}: {r.text[:180]}")
        docs = r.json().get("documents", [])
        res = []
        for d in docs:
            fields = {k: _from_firestore_value(v) for k, v in d.get("fields", {}).items()}
            fields["_doc_id"] = d.get("name", "").split("/")[-1]
            res.append(fields)
        return res

    def push_telemetry_event(self, collar_data, telemetry_record, alert_records=None, behavior_event=None):
        """
        Registra en Firebase:
        1. Estado actual del collar en collars/{collar_id}
        2. Log histórico en telemetry/{auto_id}
        3. Alertas y eventos específicos de comportamiento en alerts/ y behavior_events/
        """
        if not self.is_configured():
            return {"synced": False, "reason": "Firebase no configurado"}

        collar_id = collar_data.get("collar_id", "COW-01")
        try:
            mode = self.config.get("mode", "rtdb")
            if mode == "firestore":
                self._firestore_write_doc("collars", collar_id, collar_data)
                self._firestore_write_doc("telemetry", None, telemetry_record)
                if behavior_event:
                    self._firestore_write_doc("behavior_events", None, behavior_event)
                for al in (alert_records or []):
                    self._firestore_write_doc("alerts", None, al)
            else:
                # Realtime Database REST API (funciona sin librerías externas)
                self._rtdb_request(f"collars/{collar_id}", method="PATCH", data=collar_data)
                self._rtdb_request("telemetry", method="POST", data=telemetry_record)
                if behavior_event:
                    self._rtdb_request("behavior_events", method="POST", data=behavior_event)
                for al in (alert_records or []):
                    self._rtdb_request("alerts", method="POST", data=al)

            self.status["connected"] = True
            self.status["writes_count"] += 1
            self.status["last_sync"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
            self.status["last_error"] = None
            return {"synced": True, "mode": mode}
        except Exception as e:
            self.status["connected"] = False
            self.status["last_error"] = str(e)
            print(f"[Firebase] Error sincronizando datos: {e}")
            return {"synced": False, "error": str(e)}

    def push_geofence(self, geofence_data):
        if not self.is_configured():
            return
        try:
            if self.config.get("mode") == "firestore":
                self._firestore_write_doc("geofences", "active", geofence_data)
            else:
                self._rtdb_request("geofence/active", method="PUT", data=geofence_data)
        except Exception as e:
            print(f"[Firebase] Error guardando geocerca: {e}")

    def pull_snapshot(self):
        """Recupera collares, geocerca y últimas tramas desde Firebase al arrancar el servidor."""
        if not self.is_configured():
            return None
        try:
            if self.config.get("mode") == "firestore":
                collars = self._firestore_list_docs("collars", page_size=50)
                telemetry = self._firestore_list_docs("telemetry", page_size=100)
                alerts = self._firestore_list_docs("alerts", page_size=50)
                geos = self._firestore_list_docs("geofences", page_size=5)
                self.status["connected"] = True
                return {
                    "collars": collars,
                    "telemetry": telemetry,
                    "alerts": alerts,
                    "geofence": geos[0] if geos else None
                }
            else:
                collars_map = self._rtdb_request("collars", method="GET") or {}
                geo = self._rtdb_request("geofence/active", method="GET")
                self.status["connected"] = True
                collars = list(collars_map.values()) if isinstance(collars_map, dict) else []
                return {
                    "collars": collars,
                    "telemetry": [],
                    "alerts": [],
                    "geofence": geo if isinstance(geo, dict) else None
                }
        except Exception as e:
            self.status["connected"] = False
            self.status["last_error"] = str(e)
            print(f"[Firebase] Advertencia al hidratar datos iniciales: {e}")
            return None

    def test_connection(self):
        if not self.is_configured():
            return {"ok": False, "error": "Firebase está desactivado o faltan credenciales."}
        try:
            ping_doc = {
                "status": "ok",
                "source": "cowlar-server",
                "checked_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
            }
            if self.config.get("mode") == "firestore":
                self._firestore_write_doc("system_health", "ping", ping_doc)
            else:
                self._rtdb_request("system_health/ping", method="PUT", data=ping_doc)
            self.status["connected"] = True
            self.status["last_error"] = None
            self.status["last_sync"] = ping_doc["checked_at"]
            return {"ok": True, "mode": self.config.get("mode"), "checked_at": ping_doc["checked_at"]}
        except Exception as e:
            self.status["connected"] = False
            self.status["last_error"] = str(e)
            return {"ok": False, "error": str(e)}
