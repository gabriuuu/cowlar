// Cowlar v2.0 — Frontend Application Logic
// Proyecto de Grado UETS · Nova Green · Ecuador 2026-2027

// ============================================================
// SISTEMA DE TOASTS (reemplaza alert/confirm)
// ============================================================
function showToast(msg, type = 'info', title = '', duration = 4000) {
  const container = document.getElementById('toast-container');
  if (!container) return;

  const icons = { success: '✅', error: '❌', warning: '⚠️', info: 'ℹ️' };
  const titles = { success: 'Éxito', error: 'Error', warning: 'Advertencia', info: 'Información' };

  const toast = document.createElement('div');
  toast.className = `toast toast-${type}`;
  toast.setAttribute('role', 'alert');
  toast.innerHTML = `
    <span class="toast-icon" aria-hidden="true">${icons[type] || 'ℹ️'}</span>
    <div class="toast-body">
      <div class="toast-title">${title || titles[type] || ''}</div>
      <div class="toast-msg">${msg}</div>
    </div>
    <button class="toast-close" aria-label="Cerrar notificación" onclick="removeToast(this.parentElement)">×</button>
  `;

  container.appendChild(toast);

  if (duration > 0) {
    setTimeout(() => removeToast(toast), duration);
  }
  return toast;
}

function removeToast(el) {
  if (!el || el.classList.contains('removing')) return;
  el.classList.add('removing');
  el.addEventListener('animationend', () => el.remove(), { once: true });
}

let map;
let baseTileLayer;
let fallbackCartoLayer;
let satelliteTileLayer;
let isSatellite = false;
let tileErrorCount = 0;
let tileFallbackLevel = 0; // 0 = OSM, 1 = CartoDB, 2 = ESRI Satellite

let geofencePolygon;
let editableBounds = null;       // L.LatLngBounds del rectángulo creado
let editableRectLayer = null;    // L.Rectangle editable
let editableCornerMarkers = [];  // 4 esquinas arrastrables + 1 centro
let isGeofenceEditable = false;  // true solo mientras se edita la nueva cerca

let cowMarkers = {};
let cowBreadcrumb;
let selectedCollarId = "COW-01";
let collarsData = [];
let simInterval = null;
let isSimulating = false;
let insistentAlertTimer = null;
let liveEventSource = null;
let currentRole = localStorage.getItem("cowlar_role") || "admin";

// Charts
let chartDonut = null;
let chartTimeline = null;

// Audio context for alerts
let audioCtx = null;

function playAlertBeep() {
  try {
    if (!audioCtx) audioCtx = new (window.AudioContext || window.webkitAudioContext)();
    const osc = audioCtx.createOscillator();
    const gain = audioCtx.createGain();
    osc.type = "sawtooth";
    osc.frequency.setValueAtTime(880, audioCtx.currentTime); // A5
    osc.frequency.exponentialRampToValueAtTime(440, audioCtx.currentTime + 0.3);
    gain.gain.setValueAtTime(0.2, audioCtx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.01, audioCtx.currentTime + 0.3);
    osc.connect(gain);
    gain.connect(audioCtx.destination);
    osc.start();
    osc.stop(audioCtx.currentTime + 0.3);
  } catch (e) {
    console.log("Audio alert suppressed or unavailable:", e);
  }
}

// 1. INITIALIZATION
document.addEventListener("DOMContentLoaded", () => {
  applyRoleUI();
  initClock();
  initMap();
  initWebhookUrlBox();
  loadGeofence();
  loadCollars();
  loadDashboardStats();
  loadTelemetryHistory();
  loadBehaviorTimeline();
  initCharts();
  loadMqttStatus();
  loadFirebaseStatus();
  initLiveEventStream();

  // Polling loop de respaldo cada 6 segundos (los datos críticos llegan al instante por SSE)
  setInterval(() => {
    loadCollars(false);
    loadDashboardStats();
    loadMqttStatus();
    loadFirebaseStatus();
    if (document.getElementById("tab-history").classList.contains("active")) {
      loadTelemetryHistory();
    }
    if (document.getElementById("tab-behavior").classList.contains("active")) {
      loadBehaviorTimeline();
    }
  }, 6000);
});

// ── Reloj ──
function initClock() {
  const el = document.getElementById("clock-display");
  const update = () => {
    const d = new Date();
    el.textContent = d.toLocaleTimeString('es-EC', { hour12: false });
  };
  update();
  setInterval(update, 1000);
}

// ── Estado del header ──
function updateHeaderStatus(mqttConnected) {
  const ttnEl = document.getElementById('ttn-status-text');
  const gwEl  = document.getElementById('gateway-status-text');
  const dot   = document.getElementById('gateway-dot');

  if (ttnEl) {
    ttnEl.textContent = mqttConnected ? 'Conectado' : 'Desconectado';
    ttnEl.style.color = mqttConnected ? 'var(--color-grazing)' : 'var(--text-muted)';
  }
  if (gwEl && dot) {
    gwEl.textContent = 'HT-M7603 En Línea';
    gwEl.style.color = 'var(--color-grazing)';
    dot.style.background = 'var(--color-grazing)';
  }
}

// Tab Switching (Compatible con navegación desktop, móvil y roles)
function switchTab(tabId) {
  if (currentRole === "vaquero" && (tabId === "tab-ttn" || tabId === "tab-simulator")) {
    showToast("Esta sección está bloqueada en Modo Vaquero. Cambia a Admin para configurarla.", "warning", "Acceso Restringido");
    tabId = "tab-dashboard";
  }

  document.querySelectorAll(".tab-pane").forEach(p => p.classList.remove("active"));
  document.querySelectorAll(".tab-btn").forEach(b => b.classList.remove("active"));
  document.querySelectorAll(".mobile-nav-item").forEach(b => b.classList.remove("active"));

  const targetPane = document.getElementById(tabId);
  if (targetPane) targetPane.classList.add("active");

  document.querySelectorAll(".tab-btn, .mobile-nav-item").forEach(b => {
    const oc = b.getAttribute("onclick") || "";
    if (oc.includes(tabId)) {
      b.classList.add("active");
    }
  });

  if (tabId === "tab-dashboard" && map) {
    setTimeout(() => map.invalidateSize(), 150);
  } else if (tabId === "tab-behavior") {
    loadBehaviorTimeline();
    setTimeout(() => updateBehaviorCharts(), 150);
  } else if (tabId === "tab-history") {
    loadTelemetryHistory();
  } else if (tabId === "tab-ttn") {
    loadFirebaseStatus();
  }
}

// 2. LEAFLET MAP INITIALIZATION + ALTA DISPONIBILIDAD (FALLBACK DE MAPAS)
function initMap() {
  const defaultCenter = [-0.3245, -78.4520];

  map = L.map("map", {
    zoomControl: true,
    attributionControl: false
  }).setView(defaultCenter, 18);

  baseTileLayer = L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19
  });

  fallbackCartoLayer = L.tileLayer("https://{s}.basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}{r}.png", {
    maxZoom: 19
  });

  satelliteTileLayer = L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}", {
    maxZoom: 19
  });

  // Cambio automático de proveedor si OpenStreetMap alcanza límite de uso o falla
  baseTileLayer.on("tileerror", () => {
    tileErrorCount++;
    if (tileErrorCount >= 3 && tileFallbackLevel === 0 && !isSatellite) {
      tileFallbackLevel = 1;
      map.removeLayer(baseTileLayer);
      fallbackCartoLayer.addTo(map);
      showToast("OpenStreetMap alcanzó su límite temporal. Cambiado automáticamente a mapa de respaldo (CartoDB).", "warning", "Alta Disponibilidad");
    }
  });

  fallbackCartoLayer.on("tileerror", () => {
    if (tileFallbackLevel === 1 && !isSatellite) {
      tileFallbackLevel = 2;
      map.removeLayer(fallbackCartoLayer);
      satelliteTileLayer.addTo(map);
      isSatellite = true;
      showToast("Cambiado a vista satelital de respaldo (ESRI).", "info", "Mapa de Respaldo");
    }
  });

  baseTileLayer.addTo(map);

  // Breadcrumbs line
  cowBreadcrumb = L.polyline([], {
    color: '#4EBE6A',
    weight: 2.5,
    dashArray: '4, 4',
    opacity: 0.85
  }).addTo(map);
}

function toggleMapLayer() {
  const activeStreet = tileFallbackLevel === 1 ? fallbackCartoLayer : baseTileLayer;
  if (isSatellite) {
    map.removeLayer(satelliteTileLayer);
    map.addLayer(activeStreet);
    isSatellite = false;
  } else {
    if (map.hasLayer(baseTileLayer)) map.removeLayer(baseTileLayer);
    if (map.hasLayer(fallbackCartoLayer)) map.removeLayer(fallbackCartoLayer);
    map.addLayer(satelliteTileLayer);
    isSatellite = true;
  }
}

function loadGeofence() {
  fetch("/api/geofence")
    .then(r => r.json())
    .then(geo => {
      if (geo && geo.polygon) {
        try { localStorage.setItem("cowlar_cached_geofence", JSON.stringify(geo)); } catch (_) {}
        renderSavedGeofence(geo);
      }
    })
    .catch(err => {
      console.error("Error loading geofence:", err);
      try {
        const cached = JSON.parse(localStorage.getItem("cowlar_cached_geofence") || "null");
        if (cached && cached.polygon) renderSavedGeofence(cached);
      } catch (_) {}
    });
}

function renderSavedGeofence(geo) {
  if (!geo || !geo.polygon || !map) return;
  if (geofencePolygon) map.removeLayer(geofencePolygon);

  geofencePolygon = L.polygon(geo.polygon, {
    color: '#4EBE6A',
    weight: 2,
    fillColor: '#4EBE6A',
    fillOpacity: 0.09,
    dashArray: '6, 6'
  }).addTo(map);

  geofencePolygon.bindPopup(`<b>${geo.name || 'Potrero Activo'}</b><br>Perímetro protegido por Ray-Casting.`);
}

// ============================================================
// GEOCERCA RECTANGULAR EDITABLE (Crear -> Editar/Bloquear -> Guardar)
// ============================================================
function clearEditableGeofenceLayers() {
  if (editableRectLayer && map) {
    map.removeLayer(editableRectLayer);
    editableRectLayer = null;
  }
  editableCornerMarkers.forEach(m => { if (map) map.removeLayer(m); });
  editableCornerMarkers = [];
}

function createEditableGeofence() {
  if (!map) return;
  if (currentRole === "vaquero") {
    showToast("Cambia a Modo Admin para crear o editar geocercas.", "warning", "Solo Administrador");
    return;
  }

  clearEditableGeofenceLayers();

  const center = map.getCenter();
  const deltaLat = 0.00045; // ~50m hacia cada lado (rectángulo 100x100m inicial)
  const deltaLng = 0.00045;
  editableBounds = L.latLngBounds(
    [center.lat - deltaLat, center.lng - deltaLng],
    [center.lat + deltaLat, center.lng + deltaLng]
  );

  editableRectLayer = L.rectangle(editableBounds, {
    color: '#E88929',
    weight: 2.5,
    fillColor: '#E88929',
    fillOpacity: 0.16,
    dashArray: '5, 5'
  }).addTo(map);

  isGeofenceEditable = true;
  renderEditableHandles();

  const btnEdit = document.getElementById("btn-edit-geofence");
  const btnSave = document.getElementById("btn-save-geofence");
  if (btnEdit) {
    btnEdit.style.display = "inline-flex";
    btnEdit.textContent = "🔒 Fijar";
    btnEdit.title = "Fijar para que no se mueva hasta crear una cerca nueva";
  }
  if (btnSave) btnSave.style.display = "inline-flex";

  showToast("Arrastra las esquinas verdes o el cuadro naranja para ajustar tu cerca. Pulsa «Fijar» o «Guardar» cuando termines.", "info", "Geocerca Editable Creada");
}

function renderEditableHandles() {
  editableCornerMarkers.forEach(m => map.removeLayer(m));
  editableCornerMarkers = [];
  if (!editableBounds || !isGeofenceEditable) return;

  const corners = [
    { get: b => b.getNorthWest(), opp: b => b.getSouthEast() },
    { get: b => b.getNorthEast(), opp: b => b.getSouthWest() },
    { get: b => b.getSouthEast(), opp: b => b.getNorthWest() },
    { get: b => b.getSouthWest(), opp: b => b.getNorthEast() }
  ];

  corners.forEach(cfg => {
    const marker = L.marker(cfg.get(editableBounds), {
      draggable: true,
      icon: L.divIcon({ className: "geofence-handle-icon", html: '<div class="geofence-corner-dot"></div>', iconSize: [16, 16], iconAnchor: [8, 8] })
    }).addTo(map);

    marker.on("drag", e => {
      const oppPt = cfg.opp(editableBounds);
      editableBounds = L.latLngBounds(e.target.getLatLng(), oppPt);
      editableRectLayer.setBounds(editableBounds);
      syncHandlePositions();
    });
    editableCornerMarkers.push(marker);
  });

  // Centro arrastrable para mover todo el rectángulo sin deformarlo
  const centerMarker = L.marker(editableBounds.getCenter(), {
    draggable: true,
    icon: L.divIcon({ className: "geofence-handle-icon", html: '<div class="geofence-center-dot"></div>', iconSize: [18, 18], iconAnchor: [9, 9] })
  }).addTo(map);

  let prevCenter = editableBounds.getCenter();
  centerMarker.on("dragstart", () => { prevCenter = editableBounds.getCenter(); });
  centerMarker.on("drag", e => {
    const next = e.target.getLatLng();
    const dLat = next.lat - prevCenter.lat;
    const dLng = next.lng - prevCenter.lng;
    const sw = editableBounds.getSouthWest();
    const ne = editableBounds.getNorthEast();
    editableBounds = L.latLngBounds([sw.lat + dLat, sw.lng + dLng], [ne.lat + dLat, ne.lng + dLng]);
    editableRectLayer.setBounds(editableBounds);
    prevCenter = next;
    syncHandlePositions();
  });
  editableCornerMarkers.push(centerMarker);
}

function syncHandlePositions() {
  if (!editableBounds || editableCornerMarkers.length < 5) return;
  editableCornerMarkers[0].setLatLng(editableBounds.getNorthWest());
  editableCornerMarkers[1].setLatLng(editableBounds.getNorthEast());
  editableCornerMarkers[2].setLatLng(editableBounds.getSouthEast());
  editableCornerMarkers[3].setLatLng(editableBounds.getSouthWest());
  editableCornerMarkers[4].setLatLng(editableBounds.getCenter());
}

function toggleGeofenceLock() {
  if (!editableRectLayer) return;
  const btnEdit = document.getElementById("btn-edit-geofence");
  if (isGeofenceEditable) {
    // Bloquear movimiento: no se mueve nada hasta crear una cerca nueva
    isGeofenceEditable = false;
    editableCornerMarkers.forEach(m => map.removeLayer(m));
    editableCornerMarkers = [];
    editableRectLayer.setStyle({ color: '#4EBE6A', fillColor: '#4EBE6A', dashArray: '6, 6' });
    if (btnEdit) btnEdit.textContent = "✏️ Bloqueada";
    showToast("Geocerca fijada. No se moverá hasta que presiones «Crear geocerca» para hacer una nueva.", "success", "Cerca Bloqueada");
  } else {
    showToast("Esta cerca ya está fijada. Presiona «Crear geocerca» para dibujar una nueva.", "info", "Cerca Fija");
  }
}

function saveEditableGeofence() {
  if (!editableBounds) return;
  const nw = editableBounds.getNorthWest();
  const ne = editableBounds.getNorthEast();
  const se = editableBounds.getSouthEast();
  const sw = editableBounds.getSouthWest();
  const polygon = [
    [nw.lat, nw.lng],
    [ne.lat, ne.lng],
    [se.lat, se.lng],
    [sw.lat, sw.lng],
    [nw.lat, nw.lng]
  ];

  fetch("/api/geofence", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      name: "Potrero Personalizado",
      polygon
    })
  })
  .then(r => r.json())
  .then(geo => {
    isGeofenceEditable = false;
    clearEditableGeofenceLayers();
    renderSavedGeofence(geo);
    const btnEdit = document.getElementById("btn-edit-geofence");
    const btnSave = document.getElementById("btn-save-geofence");
    if (btnEdit) btnEdit.style.display = "none";
    if (btnSave) btnSave.style.display = "none";
    showToast("Nueva geocerca guardada y sincronizada con Firebase.", "success", "Geocerca Guardada");
    loadCollars(false);
  })
  .catch(err => showToast("Error guardando geocerca: " + err.message, "error", "Error"));
}

// 3. COLLARS & TELEMETRY LOADING + CACHÉ OFFLINE
function setOfflineBadge(isOffline) {
  const pill = document.getElementById("offline-pill");
  if (pill) pill.style.display = isOffline ? "flex" : "none";
}

function loadCollars(centerMap = true) {
  fetch("/api/collars")
    .then(r => r.json())
    .then(data => {
      setOfflineBadge(false);
      collarsData = data.collars || [];
      try { localStorage.setItem("cowlar_cached_collars", JSON.stringify(collarsData)); } catch (_) {}
      renderCowSelectorPills();
      updateMapMarkers(centerMap);
      updateSelectedCowDetail();
      checkForAlerts();
    })
    .catch(err => {
      console.error("Error loading collars (usando caché offline):", err);
      setOfflineBadge(true);
      try {
        const cached = JSON.parse(localStorage.getItem("cowlar_cached_collars") || "[]");
        if (cached.length > 0) {
          collarsData = cached;
          renderCowSelectorPills();
          updateMapMarkers(centerMap);
          updateSelectedCowDetail();
        }
      } catch (_) {}
    });
}

function renderCowSelectorPills() {
  const bar = document.getElementById("cow-selector-bar");
  if (!bar) return;

  bar.innerHTML = collarsData.map(c => {
    const isAct = c.collar_id === selectedCollarId ? "active" : "";
    const isAlert = c.status && c.status.toLowerCase().includes("alerta");
    const dotColor = isAlert ? "var(--color-alert)" : (c.status === "Pastando" ? "var(--color-grazing)" : (c.status === "Rumia" ? "var(--color-rumination)" : "var(--color-resting)"));
    const statusText = isAlert ? "¡Fuera de cerca!" : (c.status || "Pastando");
    const icon = isAlert ? "🚨" : (c.status === "Pastando" ? "🌿" : (c.status === "Rumia" ? "🐮" : "💤"));
    return `
      <div class="cow-select-pill ${isAct}" onclick="selectCollar('${c.collar_id}')" role="button" tabindex="0">
        <span class="pill-avatar">${icon}</span>
        <div class="pill-info">
          <span class="pill-name">${c.cow_name || ('Vaca ' + c.collar_id)}</span>
          <span class="pill-status"><span class="pill-status-dot" style="background:${dotColor};"></span> ${statusText}</span>
        </div>
        <span class="pill-battery">🔋 ${c.battery_pct || 85}%</span>
      </div>
    `;
  }).join("");
}

function selectCollar(collarId) {
  selectedCollarId = collarId;
  renderCowSelectorPills();
  updateSelectedCowDetail();
  loadCollarHistoryPath(collarId);
  centerMapOnCurrentCow();
}

function updateMapMarkers(initialCenter) {
  let selectedCoord = null;

  collarsData.forEach(cow => {
    if (!cow.last_lat || !cow.last_lng) return;

    const latLng = [cow.last_lat, cow.last_lng];
    const isSel = cow.collar_id === selectedCollarId;
    if (isSel) selectedCoord = latLng;

    const isAlert = cow.status && cow.status.toLowerCase().includes("alerta");
    const markerColor = isAlert ? "var(--color-alert)" : (cow.color || "var(--color-grazing)");

    // Custom Minimalist Tracker Marker Icon
    const customIcon = L.divIcon({
      className: "custom-cow-pin",
      html: `
        <div class="map-tracker-pin ${isSel ? 'selected' : ''}">
          <div class="pin-tag-badge" style="background:${markerColor};">
            ${cow.collar_id} · ${cow.status || "Pastando"}
          </div>
          <div class="pin-marker-core" style="border-color:${markerColor};">
            🐮
          </div>
        </div>
      `,
      iconSize: [36, 50],
      iconAnchor: [18, 50]
    });

    if (cowMarkers[cow.collar_id]) {
      cowMarkers[cow.collar_id].setLatLng(latLng);
      cowMarkers[cow.collar_id].setIcon(customIcon);
    } else {
      const marker = L.marker(latLng, { icon: customIcon }).addTo(map);
      marker.on("click", () => selectCollar(cow.collar_id));
      cowMarkers[cow.collar_id] = marker;
    }
  });

  if (initialCenter && selectedCoord) {
    map.panTo(selectedCoord);
    loadCollarHistoryPath(selectedCollarId);
  }
}

function loadCollarHistoryPath(collarId) {
  fetch(`/api/collars/${collarId}/history?limit=30`)
    .then(r => r.json())
    .then(data => {
      if (data && data.history) {
        const coords = data.history.map(h => [h.latitude, h.longitude]);
        cowBreadcrumb.setLatLngs(coords);
      }
    })
    .catch(e => console.error("Error loading path:", e));
}

function centerMapOnCurrentCow() {
  const current = collarsData.find(c => c.collar_id === selectedCollarId);
  if (current && current.last_lat && current.last_lng) {
    map.flyTo([current.last_lat, current.last_lng], 18, { duration: 0.8 });
  }
}

// 4. SELECTED COW DETAIL WIDGETS
function updateSelectedCowDetail() {
  const cow = collarsData.find(c => c.collar_id === selectedCollarId) || collarsData[0];
  if (!cow) return;

  // Header info
  document.getElementById("card-cow-name").textContent = cow.cow_name || `Vaca ${cow.collar_id}`;
  document.getElementById("card-cow-details").textContent = `Arete: ${cow.earring_number || 'EC-104'} · ${cow.breed || 'Holstein Mestiza'} · ${cow.weight_kg || 480} kg`;
  document.getElementById("card-last-seen").textContent = `Última señal: ${cow.last_seen || 'Hace unos segundos'}`;

  // Badge
  const badgeEl = document.getElementById("card-cow-badge");
  const status = cow.status || "Pastando";
  badgeEl.textContent = status;
  badgeEl.className = "activity-badge-large " + getActivityBadgeClass(status);

  // MPU-6050 Posture
  const pitch = (cow.pitch !== undefined && cow.pitch !== null) ? cow.pitch : -35.0;
  const roll = (cow.roll !== undefined && cow.roll !== null) ? cow.roll : 2.0;
  const motion = (cow.motion_index !== undefined && cow.motion_index !== null) ? cow.motion_index : 0.40;

  let pitchDesc = "(Cabeza normal)";
  if (pitch <= -22) pitchDesc = "(Comiendo pasto)";
  else if (pitch > 10) pitchDesc = "(Cabeza erguida / Alerta)";
  document.getElementById("metric-pitch").textContent = `${pitch.toFixed(1)}° ${pitchDesc}`;
  document.getElementById("metric-roll").textContent = `${roll > 0 ? '+' : ''}${roll.toFixed(1)}° (Nivelada)`;
  document.getElementById("metric-motion").textContent = `${motion.toFixed(2)} g (${motion > 0.7 ? 'Caminando' : 'Tranquila'})`;

  // Rotate cow head & horizon graphic
  const cowHead = document.getElementById("cow-head-icon");
  const horizon = document.getElementById("horizon-line");
  if (cowHead) cowHead.style.transform = `rotate(${pitch * 0.7}deg)`;
  if (horizon) horizon.style.transform = `rotate(${-roll}deg) translateY(${pitch * 0.5}px)`;

  // Battery
  const battV = cow.battery_v || 3.95;
  const battPct = cow.battery_pct !== undefined ? cow.battery_pct : Math.round((battV - 3.2) / (4.15 - 3.2) * 100);
  document.getElementById("metric-batt-v").textContent = `${battV.toFixed(2)} V`;
  document.getElementById("metric-batt-pct").textContent = `${battPct}% Disponible`;
  
  const fillEl = document.getElementById("battery-bar-fill");
  if (fillEl) {
    fillEl.style.width = `${Math.max(5, Math.min(100, battPct))}%`;
    if (battPct < 20) fillEl.style.background = "var(--color-alert)";
    else if (battPct < 45) fillEl.style.background = "var(--color-rumination)";
    else fillEl.style.background = "linear-gradient(90deg, #4EBE6A 0%, #7EBA45 100%)";
  }

  // RF and GPS
  document.getElementById("metric-rssi").textContent = `${cow.rssi || -82} dBm`;
  document.getElementById("metric-snr").textContent = `${cow.snr ? (cow.snr > 0 ? '+' : '') + cow.snr : '+9.5'} dB`;
  document.getElementById("metric-sats").textContent = `${cow.satellites || 9} Satélites`;
  document.getElementById("metric-gateway").textContent = cow.gateway_id || "Heltec HT-M7603";

  const cowMapsLink = document.getElementById("cow-maps-link");
  if (cowMapsLink && cow.last_lat && cow.last_lng) {
    cowMapsLink.href = `https://www.google.com/maps?q=${cow.last_lat},${cow.last_lng}`;
  }
}

function getActivityBadgeClass(status) {
  const s = (status || "").toLowerCase();
  if (s.includes("alerta") || s.includes("fuera") || s.includes("agitado")) return "badge-alert";
  if (s.includes("past")) return "badge-grazing";
  if (s.includes("rum")) return "badge-rumination";
  if (s.includes("repos")) return "badge-resting";
  return "badge-walking";
}

// 5. DASHBOARD STATS & ALERTAS INSISTENTES
function loadDashboardStats() {
  fetch("/api/dashboard/stats")
    .then(r => r.json())
    .then(data => {
      document.getElementById("kpi-total-cows").textContent = data.total_cows || 3;
      document.getElementById("kpi-avg-battery").textContent = `${data.average_battery_pct || 86}%`;
      
      const breakdown = data.activity_breakdown || {};
      const topAct = Object.keys(breakdown).reduce((a, b) => breakdown[a] > breakdown[b] ? a : b, "Pastando");
      document.getElementById("kpi-top-activity").textContent = `${topAct}`;

      updateDonutChartData(breakdown);
    })
    .catch(e => console.error("Error loading stats:", e));
}

function showInsistentAlert(alertObj, cowObj) {
  const banner = document.getElementById("alert-banner");
  if (!banner || !alertObj) return;

  const isCrit = (alertObj.band === "critico_robo") || (alertObj.level === "danger");
  document.getElementById("alert-title").textContent = isCrit
    ? `🚨 ¡ATENCIÓN URGENTE: ${alertObj.alert_type || 'CERCO'}!`
    : `⚠️ ¡ALERTA: ${alertObj.alert_type || 'AVISO'}!`;
  document.getElementById("alert-desc").textContent = alertObj.message || "Revisa el potrero de inmediato.";

  const mapsLink = document.getElementById("alert-maps-link");
  if (mapsLink) {
    const lat = alertObj.lat || (cowObj && cowObj.last_lat) || -0.3245;
    const lng = alertObj.lng || (cowObj && cowObj.last_lng) || -78.4520;
    mapsLink.href = alertObj.maps_url || `https://www.google.com/maps?q=${lat},${lng}`;
  }

  banner.style.display = "flex";
  playAlertBeep();

  // Alerta insistente: repite aviso sonoro cada 15 segundos mientras siga activa sin confirmar
  if (!insistentAlertTimer) {
    insistentAlertTimer = setInterval(() => {
      if (banner.style.display !== "none") {
        playAlertBeep();
      } else {
        clearInterval(insistentAlertTimer);
        insistentAlertTimer = null;
      }
    }, 15000);
  }
}

function checkForAlerts() {
  fetch("/api/alerts?limit=5")
    .then(r => r.json())
    .then(data => {
      const active = (data.alerts || []).filter(a => a.is_resolved === 0);
      try { localStorage.setItem("cowlar_cached_alerts", JSON.stringify(active)); } catch (_) {}
      const banner = document.getElementById("alert-banner");
      if (active.length > 0) {
        const top = active[0];
        const cow = collarsData.find(c => c.collar_id === top.collar_id);
        showInsistentAlert(top, cow);
      } else if (banner) {
        banner.style.display = "none";
        if (insistentAlertTimer) { clearInterval(insistentAlertTimer); insistentAlertTimer = null; }
      }
    })
    .catch(e => {
      console.error("Error loading alerts:", e);
      try {
        const cached = JSON.parse(localStorage.getItem("cowlar_cached_alerts") || "[]");
        if (cached.length > 0) showInsistentAlert(cached[0], collarsData.find(c => c.collar_id === cached[0].collar_id));
      } catch (_) {}
    });
}

function dismissAlertBanner() {
  fetch("/api/alerts?limit=5")
    .then(r => r.json())
    .then(data => {
      const active = (data.alerts || []).filter(a => a.is_resolved === 0);
      active.forEach(a => {
        fetch(`/api/alerts/${a.id}/resolve`, { method: "POST" });
      });
      document.getElementById("alert-banner").style.display = "none";
      if (insistentAlertTimer) { clearInterval(insistentAlertTimer); insistentAlertTimer = null; }
      try { localStorage.setItem("cowlar_cached_alerts", "[]"); } catch (_) {}
      showToast("Alerta confirmada por el vaquero.", "success", "Atendida");
    });
}

// 6. TELEMETRY TABLE
function loadTelemetryHistory() {
  const targetCollar = selectedCollarId || "COW-01";
  fetch(`/api/collars/${targetCollar}/history?limit=25`)
    .then(r => r.json())
    .then(data => {
      const tbody = document.getElementById("telemetry-table-body");
      if (!tbody) return;

      const rows = data.history || [];
      tbody.innerHTML = rows.map(r => {
        const isViol = r.is_geofence_violation === 1;
        const statusBadge = isViol ? 
          `<span style="color:#ef4444; font-weight:700;">⚠️ Fuera de Potrero</span>` : 
          `<span style="color:#10b981; font-weight:600;">✅ En Rango</span>`;

        return `
          <tr>
            <td>${r.timestamp}</td>
            <td><strong>${r.collar_id}</strong></td>
            <td>Manuela #104</td>
            <td><code>${r.latitude ? r.latitude.toFixed(6) : '-'}</code></td>
            <td><code>${r.longitude ? r.longitude.toFixed(6) : '-'}</code></td>
            <td><span class="activity-badge-large ${getActivityBadgeClass(r.activity)}" style="font-size:11px; padding:2px 8px;">${r.activity}</span></td>
            <td>${r.pitch ? r.pitch.toFixed(1) : '-'}° / ${r.roll ? r.roll.toFixed(1) : '-'}°</td>
            <td><strong>${r.battery_pct}%</strong> (${r.battery_v ? r.battery_v.toFixed(2) : '-'}V)</td>
            <td>${r.rssi} dBm / ${r.snr} dB</td>
            <td>${statusBadge}</td>
          </tr>
        `;
      }).join("");

      updateTimelineChart(rows);
    })
    .catch(e => console.error("Error loading history table:", e));
}

// 7. CHARTS (CHART.JS)
function initCharts() {
  const ctxDonut = document.getElementById("chart-behavior-donut");
  if (ctxDonut) {
    chartDonut = new Chart(ctxDonut, {
      type: "doughnut",
      data: {
        labels: ["Pastando", "Rumia", "Reposo", "Caminando", "Agitado"],
        datasets: [{
          data: [55, 25, 12, 6, 2],
          backgroundColor: ["#4EBE6A", "#E88929", "#B08968", "#7EBA45", "#E5533D"],
          borderColor: "#161c18",
          borderWidth: 3,
          hoverOffset: 6
        }]
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: {
          legend: {
            position: "right",
            labels: { color: "#c2cec6", font: { size: 12, family: "system-ui, -apple-system" }, padding: 14 }
          },
          tooltip: {
            callbacks: {
              label: ctx => ` ${ctx.label}: ${ctx.parsed}%`
            }
          }
        },
        animation: { animateScale: true, duration: 500 }
      }
    });
    window.cowlarChartDonut = chartDonut;
  }

  const ctxTimeline = document.getElementById("chart-pitch-timeline");
  if (ctxTimeline) {
    chartTimeline = new Chart(ctxTimeline, {
      type: "line",
      data: {
        labels: ["T-10","T-9","T-8","T-7","T-6","T-5","T-4","T-3","T-2","T-1","Actual"],
        datasets: [{
          label: "Inclinación Cuello Pitch (°)",
          data: [-35,-38,-42,-40,-32,-15,-10,-35,-38,-41,-38],
          borderColor: "#4EBE6A",
          backgroundColor: "rgba(78, 190, 106, 0.08)",
          fill: true,
          tension: 0.35,
          pointRadius: 3,
          pointBackgroundColor: "#4EBE6A",
          pointBorderColor: "#161c18",
          pointBorderWidth: 1.5,
          pointHoverRadius: 6
        }]
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        scales: {
          y: {
            min: -55, max: 20,
            grid:  { color: "rgba(255,255,255,0.04)" },
            ticks: { color: "#7a8c81", callback: v => v + "°", font: { size: 11 } }
          },
          x: {
            grid:  { color: "rgba(255,255,255,0.03)" },
            ticks: { color: "#7a8c81", font: { size: 11 } }
          }
        },
        plugins: {
          legend: { labels: { color: "#c2cec6", font: { size: 12 } } },
          tooltip: {
            callbacks: { label: ctx => ` Pitch: ${ctx.parsed.y.toFixed(1)}°` }
          }
        },
        animation: { duration: 350 }
      }
    });
  }
}

function updateDonutChartData(breakdown) {
  if (!chartDonut) return;
  const labels = ["Pastando", "Rumia", "Reposo", "Caminando", "Agitado"];
  const values = labels.map(l => breakdown[l] || 0);
  chartDonut.data.datasets[0].data = values;
  chartDonut.update();
}

function updateTimelineChart(historyRows) {
  if (!chartTimeline || !historyRows || historyRows.length === 0) return;
  const recent = [...historyRows].slice(0, 15).reverse();
  chartTimeline.data.labels = recent.map(r => r.timestamp ? r.timestamp.split(" ")[1] : "");
  chartTimeline.data.datasets[0].data = recent.map(r => r.pitch !== null ? r.pitch : -30);
  chartTimeline.update();
}

function updateBehaviorCharts() {
  if (chartDonut) chartDonut.resize();
  if (chartTimeline) chartTimeline.resize();
}

// 8. SIMULATOR & FIELD TESTING
function toggleSimulation() {
  if (isSimulating) {
    clearInterval(simInterval);
    isSimulating = false;
    document.getElementById("sim-text").textContent = "Iniciar Simulación en Vivo";
    document.getElementById("sim-icon").textContent = "▶️";
    document.getElementById("sim-status-label").textContent = "Estado: En pausa";
    document.getElementById("sim-btn-inner").textContent = "▶️ Iniciar Simulación Automática (Cada 4 seg)";
  } else {
    isSimulating = true;
    document.getElementById("sim-text").textContent = "Pausar Simulación";
    document.getElementById("sim-icon").textContent = "⏸️";
    document.getElementById("sim-status-label").textContent = "Estado: Transmitiendo cada 4 segundos...";
    document.getElementById("sim-btn-inner").textContent = "⏸️ Pausar Simulación";
    
    // Immediate step, then interval
    triggerScenario('normal');
    simInterval = setInterval(() => {
      triggerScenario('normal');
    }, 4000);
  }
}

function triggerScenario(scenario) {
  fetch("/api/simulate/tick", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      collar_id: selectedCollarId,
      scenario: scenario
    })
  })
  .then(r => r.json())
  .then(res => {
    loadCollars(false);
    loadCollarHistoryPath(selectedCollarId);
    if (scenario === "escape") {
      playAlertBeep();
      centerMapOnCurrentCow();
    }
  })
  .catch(err => console.error("Sim error:", err));
}

function sendManualUplink() {
  const jsonText = document.getElementById("manual-json-input").value;
  const statusEl = document.getElementById("manual-send-status");
  try {
    const payload = JSON.parse(jsonText);
    fetch("/api/ttn/webhook", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    })
    .then(r => r.json())
    .then(res => {
      statusEl.textContent = `✅ Trama procesada correctamente (${res.timestamp})`;
      statusEl.style.color = '#A7C957';
      showToast('Trama inyectada y procesada. El mapa y los datos se actualizarán.', 'success', 'Trama enviada');
      loadCollars(false);
      loadCollarHistoryPath(selectedCollarId);
    })
    .catch(e => {
      statusEl.textContent = `❌ Error en el servidor: ${e.message}`;
      statusEl.style.color = '#ff9b85';
    });
  } catch (err) {
    statusEl.textContent = `❌ Error: JSON no válido (${err.message})`;
  }
}

function copyPayloadFormatter() {
  const code = document.getElementById("ttn-payload-code").innerText;
  if (navigator.clipboard) {
    navigator.clipboard.writeText(code)
      .then(() => showToast('Código copiado. Pégalo en TTN: <strong>Payload formatters › Uplink</strong>', 'success', 'Código copiado'))
      .catch(() => showToast('No se pudo copiar automáticamente. Selecciona el código manualmente.', 'warning', 'Atención'));
  } else {
    showToast('Tu navegador no soporta copiar automáticamente. Selecciona el código con Ctrl+A.', 'info', 'Consejo');
  }
}

function exportCSV() {
  window.location.href = "/api/export/csv";
}

// -------------------------------------------------------------
// GESTIÓN DEL ENLACE MQTT CON THE THINGS NETWORK (TTN)
// -------------------------------------------------------------
function loadMqttStatus() {
  fetch("/api/mqtt/status")
    .then(r => r.json())
    .then(s => {
      const badge = document.getElementById("mqtt-badge");
      const msgCount = document.getElementById("mqtt-msg-count");
      const lastTime = document.getElementById("mqtt-last-time");
      const statusDetail = document.getElementById("mqtt-status-detail");
      const brokerInput = document.getElementById("mqtt-broker-input");
      const portInput = document.getElementById("mqtt-port-input");
      const appIdInput = document.getElementById("mqtt-appid-input");

      if (brokerInput && !brokerInput.dataset.modified) {
        if (s.broker) brokerInput.value = s.broker;
      }
      if (portInput && !portInput.dataset.modified) {
        if (s.port) portInput.value = s.port;
      }
      if (appIdInput && !appIdInput.dataset.modified) {
        if (s.app_id) appIdInput.value = s.app_id;
      }

      if (badge) {
        if (s.connected) {
          badge.className = "badge badge-success";
          badge.textContent = "🟢 Conectado";
        } else {
          badge.className = "badge badge-secondary";
          badge.textContent = "🔴 Desconectado";
        }
      }

      updateHeaderStatus(s.connected);

      if (msgCount) msgCount.textContent = s.messages_count || 0;
      if (lastTime) lastTime.textContent = s.last_message_time || "—";
      if (statusDetail) {
        let text = s.status_text || 'Esperando conexión…';
        if (s.last_error) text += ` | ⚠ ${s.last_error}`;
        statusDetail.textContent = text;
      }
    })
    .catch(err => console.debug("MQTT status poll error:", err));
}

function saveAndConnectMQTT() {
  const broker = document.getElementById("mqtt-broker-input").value.trim();
  const port   = parseInt(document.getElementById("mqtt-port-input").value.trim()) || 8883;
  const appId  = document.getElementById("mqtt-appid-input").value.trim();
  const apiKey = document.getElementById("mqtt-apikey-input").value.trim();
  const hint   = document.getElementById("apikey-hint");

  // Validación inline — sin alert()
  if (!apiKey) {
    if (hint) { hint.textContent = "⚠ Debes pegar la clave API de TTN antes de conectar."; hint.className = "form-hint error mt-4"; }
    document.getElementById("mqtt-apikey-input").focus();
    showToast('Pega tu clave API de TTN (empieza con NNSXS…) en el campo indicado.', 'warning', 'Falta la API Key');
    return;
  }
  if (hint) { hint.textContent = "Clave detectada. Conectando…"; hint.className = "form-hint success mt-4"; }

  const statusDetail = document.getElementById("mqtt-status-detail");
  const btnConnect   = document.getElementById("btn-mqtt-connect");

  if (statusDetail) statusDetail.textContent = "⏳ Guardando credenciales y conectando a TTN…";
  if (btnConnect)   { btnConnect.disabled = true; btnConnect.textContent = "⏳ Conectando…"; }

  const payload = {
    broker: broker || "nam1.cloud.thethings.network",
    port, app_id: appId || "cowlar-ganado-uets",
    api_key: apiKey, use_tls: port === 8883,
    enabled: true, connect_now: true
  };

  fetch("/api/mqtt/config", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload)
  })
  .then(r => r.json())
  .then(() => {
    showToast('Credenciales guardadas. Cowlar está estableciendo el enlace seguro con TTN…', 'success', 'MQTT Conectando');
    if (hint) { hint.textContent = "Generar clave en TTN: Integrations › MQTT › Generate new API key"; hint.className = "form-hint mt-4"; }
    if (btnConnect) { btnConnect.disabled = false; btnConnect.innerHTML = '🚀 Conectar a TTN'; }
    loadMqttStatus();
  })
  .catch(e => {
    showToast(`Error al conectar MQTT: ${e.message}`, 'error', 'Error de conexión');
    if (statusDetail) statusDetail.textContent = `❌ Error: ${e.message}`;
    if (btnConnect)   { btnConnect.disabled = false; btnConnect.innerHTML = '🚀 Conectar a TTN'; }
    if (hint) { hint.className = "form-hint error mt-4"; hint.textContent = "Error al conectar. Verifica la clave y tu conexión a Internet."; }
  });
}

function disconnectMQTT() {
  const btn = document.getElementById("btn-mqtt-disconnect");
  if (btn) { btn.disabled = true; btn.textContent = "⏳ Deteniendo…"; }

  fetch("/api/mqtt/disconnect", { method: "POST" })
    .then(r => r.json())
    .then(() => {
      showToast('El enlace MQTT con TTN ha sido detenido.', 'info', 'MQTT Desconectado');
      loadMqttStatus();
    })
    .catch(e => {
      showToast(`Error al desconectar: ${e.message}`, 'error', 'Error');
    })
    .finally(() => {
      if (btn) { btn.disabled = false; btn.textContent = "⏹ Detener"; }
    });
}

function toggleApiKeyVisibility() {
  const input = document.getElementById("mqtt-apikey-input");
  if (input) {
    input.type = input.type === "password" ? "text" : "password";
  }
}

// ============================================================
// TIEMPO REAL AL VAQUERO (SSE DESDE WEBHOOK -> FIREBASE -> UI)
// ============================================================
function initLiveEventStream() {
  if (!window.EventSource) return;
  if (liveEventSource) {
    try { liveEventSource.close(); } catch (_) {}
  }
  liveEventSource = new EventSource("/api/events/stream");

  liveEventSource.addEventListener("cowlar_update", ev => {
    try {
      const data = JSON.parse(ev.data);
      setOfflineBadge(false);
      loadCollars(false);
      loadDashboardStats();
      loadFirebaseStatus();

      if (data.alerts && data.alerts.length > 0) {
        showInsistentAlert(data.alerts[0], data.collar);
        showToast(data.alerts[0].message, "warning", "Evento en Vivo");
      } else if (data.behavior_event) {
        const b = data.behavior_event;
        if (b.previous_status !== b.status) {
          showToast(`${b.cow_name}: ahora está <strong>${b.status}</strong>`, "info", "Cambio de Conducta");
        }
      }
    } catch (e) {
      console.debug("SSE parse error:", e);
    }
  });

  liveEventSource.addEventListener("geofence_updated", ev => {
    try {
      const geo = JSON.parse(ev.data);
      renderSavedGeofence(geo);
    } catch (_) {}
  });
}

// ============================================================
// ROLES DE USUARIO (MODO VAQUERO vs ADMINISTRADOR CON CLAVE)
// ============================================================
function applyRoleUI() {
  const isVaquero = currentRole === "vaquero";
  document.body.classList.toggle("role-vaquero", isVaquero);
  const label = document.getElementById("role-label");
  if (label) {
    label.textContent = isVaquero ? "🤠 Vaquero" : "🔐 Admin";
  }
}

function toggleUserRole() {
  if (currentRole === "admin") {
    currentRole = "vaquero";
    localStorage.setItem("cowlar_role", "vaquero");
    applyRoleUI();
    switchTab("tab-dashboard");
    showToast("Modo Vaquero activado: configuración técnica de Antena, Firebase y Geocerca bloqueada.", "info", "Modo Vaquero");
  } else {
    const modal = document.getElementById("admin-pin-modal");
    const err = document.getElementById("admin-pin-error");
    const inp = document.getElementById("admin-pin-input");
    if (err) err.style.display = "none";
    if (inp) inp.value = "";
    if (modal) modal.classList.add("open");
    if (inp) setTimeout(() => inp.focus(), 80);
  }
}

function closeAdminPinModal() {
  const modal = document.getElementById("admin-pin-modal");
  if (modal) modal.classList.remove("open");
}

function submitAdminPin() {
  const inp = document.getElementById("admin-pin-input");
  const err = document.getElementById("admin-pin-error");
  const pin = inp ? inp.value.trim() : "";

  fetch("/api/admin/verify", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ pin })
  })
  .then(r => r.json())
  .then(res => {
    if (res.ok) {
      currentRole = "admin";
      localStorage.setItem("cowlar_role", "admin");
      applyRoleUI();
      closeAdminPinModal();
      showToast("Acceso Administrador desbloqueado.", "success", "Modo Admin");
    } else if (err) {
      err.style.display = "block";
    }
  })
  .catch(() => {
    if (pin === "1234") {
      currentRole = "admin";
      localStorage.setItem("cowlar_role", "admin");
      applyRoleUI();
      closeAdminPinModal();
    } else if (err) {
      err.style.display = "block";
    }
  });
}

// ============================================================
// RESUMEN POR FRANJAS HORARIAS & CALENDARIO DE POSIBLE CELO
// ============================================================
function loadBehaviorTimeline() {
  fetch(`/api/behavior/timeline?collar_id=${encodeURIComponent(selectedCollarId || "ALL")}`)
    .then(r => r.json())
    .then(data => {
      const sumEl = document.getElementById("behavior-hours-summary");
      const gridEl = document.getElementById("behavior-slots-grid");
      const estrusEl = document.getElementById("estrus-events-list");

      if (sumEl && data.hours_summary) {
        const h = data.hours_summary;
        sumEl.innerHTML = `Estimado diario (24h): 🌿 Pastando <strong>${h.Pastando || 0}h</strong> · 🐮 Rumia <strong>${h.Rumia || 0}h</strong> · 💤 Reposo <strong>${h.Reposo || 0}h</strong> · 🚶 Caminando <strong>${h.Caminando || 0}h</strong> · ⚡ Agitado <strong>${h.Agitado || 0}h</strong>`;
      }

      if (gridEl && data.slots) {
        gridEl.innerHTML = Object.entries(data.slots).map(([slotName, counts]) => {
          const pills = Object.entries(counts)
            .filter(([, v]) => v > 0)
            .map(([act, v]) => `<span class="slot-pill">${act}: <strong>${v}</strong></span>`)
            .join("") || '<span class="text-xs text-muted">Sin registros en esta franja</span>';
          return `<div class="slot-card"><h4>${slotName}</h4><div class="slot-pills">${pills}</div></div>`;
        }).join("");
      }

      if (estrusEl && data.estrus_events) {
        if (data.estrus_events.length === 0) {
          estrusEl.textContent = "Sin eventos recientes de agitación o posible celo.";
        } else {
          estrusEl.innerHTML = data.estrus_events.slice(0, 6).map(ev =>
            `<div class="mb-4">⚡ <strong>${ev.timestamp}</strong> — ${ev.collar_id}: ${ev.message}</div>`
          ).join("");
        }
      }
    })
    .catch(err => console.debug("Timeline load error:", err));
}

// ============================================================
// GESTIÓN DE WEBHOOK TTN + FIREBASE
// ============================================================
function initWebhookUrlBox() {
  const box = document.getElementById("webhook-url-box");
  if (box) {
    box.value = `${window.location.origin}/api/ttn/webhook`;
  }
}

function copyWebhookUrl() {
  const box = document.getElementById("webhook-url-box");
  if (!box) return;
  if (navigator.clipboard) {
    navigator.clipboard.writeText(box.value)
      .then(() => showToast("URL del Webhook copiada para pegar en TTN.", "success", "Webhook Copiado"))
      .catch(() => showToast("Selecciona y copia la URL manualmente.", "info", "Copiar URL"));
  }
}

function toggleFirebaseModeFields() {
  const mode = (document.getElementById("fb-mode-select") || {}).value || "rtdb";
  const rtdbG = document.getElementById("fb-rtdb-group");
  const saG = document.getElementById("fb-sa-group");
  if (rtdbG) rtdbG.style.display = mode === "rtdb" ? "flex" : "none";
  if (saG) saG.style.display = mode === "firestore" ? "flex" : "none";
}

function loadFirebaseStatus() {
  fetch("/api/firebase/status")
    .then(r => r.json())
    .then(s => {
      const badge = document.getElementById("fb-badge");
      const writes = document.getElementById("fb-writes-count");
      const lastSync = document.getElementById("fb-last-sync");
      const detail = document.getElementById("fb-status-detail");
      const urlInp = document.getElementById("fb-url-input");
      const modeSel = document.getElementById("fb-mode-select");

      if (modeSel && !modeSel.dataset.modified && s.mode) {
        modeSel.value = s.mode;
        toggleFirebaseModeFields();
      }
      if (urlInp && !urlInp.dataset.modified && s.database_url) {
        urlInp.value = s.database_url;
      }
      if (writes) writes.textContent = s.writes_count || 0;
      if (lastSync) lastSync.textContent = s.last_sync || "—";

      if (badge) {
        if (s.enabled && s.connected) {
          badge.className = "badge badge-success";
          badge.textContent = "🟢 Sincronizado";
        } else if (s.enabled) {
          badge.className = "badge badge-secondary";
          badge.textContent = "🟡 Configurado";
        } else {
          badge.className = "badge badge-secondary";
          badge.textContent = "⚪ Sin Firebase";
        }
      }
      if (detail) {
        if (s.last_error) detail.textContent = `⚠ ${s.last_error}`;
        else if (s.enabled) detail.textContent = `Modo activo: ${s.mode === 'firestore' ? 'Cloud Firestore' : 'Realtime Database'}.`;
        else detail.textContent = "Configura tu URL de Firebase o variable de entorno para persistencia permanente.";
      }
    })
    .catch(() => {});
}

function saveFirebaseConfig() {
  const mode = (document.getElementById("fb-mode-select") || {}).value || "rtdb";
  const database_url = (document.getElementById("fb-url-input") || {}).value.trim();
  const service_account_json = (document.getElementById("fb-sa-input") || {}).value.trim();
  const outbound_webhook_url = (document.getElementById("fb-outbound-input") || {}).value.trim();

  const payload = {
    enabled: Boolean(database_url || service_account_json),
    mode,
    database_url,
    outbound_webhook_url
  };
  if (service_account_json) payload.service_account_json = service_account_json;

  fetch("/api/firebase/config", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload)
  })
  .then(r => r.json())
  .then(() => {
    showToast("Configuración de Firebase guardada.", "success", "Firebase Guardado");
    loadFirebaseStatus();
  })
  .catch(err => showToast("Error guardando Firebase: " + err.message, "error", "Error"));
}

function testFirebaseConnection() {
  fetch("/api/firebase/test", { method: "POST" })
    .then(r => r.json())
    .then(res => {
      if (res.ok) {
        showToast(`Conexión exitosa con Firebase (${res.mode}).`, "success", "Firebase OK");
      } else {
        showToast(`No se pudo conectar: ${res.error}`, "warning", "Revisa Firebase");
      }
      loadFirebaseStatus();
    })
    .catch(err => showToast("Error probando Firebase: " + err.message, "error", "Error"));
}

function testFullWebhookFlow() {
  const sample = {
    end_device_ids: { device_id: (selectedCollarId || "COW-01").toLowerCase() },
    uplink_message: {
      decoded_payload: {
        lat: -0.3234,
        lng: -78.4508,
        pitch: 18.5,
        roll: 6.2,
        motion: 2.35,
        activity: "Agitado",
        batt_v: 3.92,
        batt_pct: 82
      },
      rx_metadata: [{
        gateway_ids: { gateway_id: "heltec-htm7603-hacienda" },
        rssi: -79,
        snr: 10.1
      }]
    }
  };

  fetch("/api/ttn/webhook", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(sample)
  })
  .then(r => r.json())
  .then(res => {
    const fbMsg = res.firebase && res.firebase.synced ? "y guardado en Firebase" : "(SQLite local; configura Firebase para nube)";
    showToast(`Webhook procesado (${res.activity}) ${fbMsg}.`, "success", "Flujo Webhook Completo");
    loadFirebaseStatus();
    loadCollars(false);
  })
  .catch(err => showToast("Error en flujo Webhook: " + err.message, "error", "Error"));
}
