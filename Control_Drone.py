"""
╔══════════════════════════════════════════════════════════╗
║          DRON CONTROL — Todo en un archivo               ║
║  Flask + Leaflet + DJI Tello SDK                         ║
║                                                          ║
║  Uso:                                                    ║
║    pip install flask djitellopy                          ║
║    python dron_control.py                                ║
║  Luego abre: http://localhost:5000                        ║
╚══════════════════════════════════════════════════════════╝
"""

import time
import math
import threading
import json
from flask import Flask, request, jsonify

# ─── TELLO ───────────────────────────────────────────────
# Descomenta cuando tengas el dron conectado:
# from djitellopy import Tello

# Clase mock para pruebas sin dron físico
class TelloMock:
    def connect(self):
        print("[MOCK] Tello conectado")
    def get_battery(self):
        return 87
    def takeoff(self):
        print("[MOCK] Despegando...")
    def land(self):
        print("[MOCK] Aterrizando...")
    def move_forward(self, cm):
        print(f"[MOCK] Adelante {cm} cm")
        time.sleep(0.3)
    def move_back(self, cm):
        print(f"[MOCK] Atrás {cm} cm")
        time.sleep(0.3)
    def move_left(self, cm):
        print(f"[MOCK] Izquierda {cm} cm")
        time.sleep(0.3)
    def move_right(self, cm):
        print(f"[MOCK] Derecha {cm} cm")
        time.sleep(0.3)
    def move_up(self, cm):
        print(f"[MOCK] Subir {cm} cm")
        time.sleep(0.3)
    def move_down(self, cm):
        print(f"[MOCK] Bajar {cm} cm")
        time.sleep(0.3)
    def rotate_clockwise(self, deg):
        print(f"[MOCK] Girar {deg}°")
        time.sleep(0.3)
    def end(self):
        print("[MOCK] Tello desconectado")

# ─── ESTADO GLOBAL ───────────────────────────────────────
tello = TelloMock()   # Cambia a Tello() con dron real
# tello = Tello()     # ← descomenta para dron físico

flight_status = {
    "flying": False,
    "battery": 0,
    "log": [],
    "waypoints": []
}
flight_thread = None
stop_flag = threading.Event()

def log(msg):
    ts = time.strftime("%H:%M:%S")
    entry = f"[{ts}] {msg}"
    flight_status["log"].append(entry)
    if len(flight_status["log"]) > 200:
        flight_status["log"].pop(0)
    print(entry)

# ─── CONVERSIÓN GPS → METROS ──────────────────────────────
def haversine_cm(lat1, lon1, lat2, lon2):
    """Distancia entre dos puntos GPS en centímetros."""
    R = 6371000  # metros
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi/2)**2 + math.cos(phi1)*math.cos(phi2)*math.sin(dlam/2)**2
    return 2 * R * math.asin(math.sqrt(a)) * 100  # en cm

def bearing_deg(lat1, lon1, lat2, lon2):
    """Rumbo en grados (0=Norte, 90=Este, etc.)"""
    dlon = math.radians(lon2 - lon1)
    x = math.sin(dlon) * math.cos(math.radians(lat2))
    y = (math.cos(math.radians(lat1)) * math.sin(math.radians(lat2))
         - math.sin(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.cos(dlon))
    return (math.degrees(math.atan2(x, y)) + 360) % 360

def gps_waypoints_to_moves(waypoints, altitude_cm=150):
    """
    Convierte lista de {lat, lon, alt?} en movimientos relativos Tello.
    Cada segmento: rotar hacia el punto, avanzar la distancia.
    """
    moves = []
    current_bearing = 0.0  # el dron arranca mirando al Norte

    for i in range(len(waypoints) - 1):
        p1 = waypoints[i]
        p2 = waypoints[i + 1]
        dist = haversine_cm(p1["lat"], p1["lon"], p2["lat"], p2["lon"])
        target_bearing = bearing_deg(p1["lat"], p1["lon"], p2["lat"], p2["lon"])

        # Rotación necesaria (diferencial)
        turn = (target_bearing - current_bearing + 360) % 360
        if turn > 180:
            turn -= 360  # preferir giro más corto

        # Altitud
        alt_from = p1.get("alt", altitude_cm)
        alt_to   = p2.get("alt", altitude_cm)
        dz = alt_to - alt_from

        moves.append({
            "from": i,
            "to": i + 1,
            "turn_deg": round(turn, 1),
            "dist_cm": round(dist, 1),
            "dz_cm": round(dz, 1),
        })
        current_bearing = target_bearing

    return moves

# ─── VUELO ───────────────────────────────────────────────
TELLO_MIN_CM = 20
TELLO_MAX_CM = 500

def clamp_dist(d):
    return max(TELLO_MIN_CM, min(TELLO_MAX_CM, int(round(abs(d)))))

def execute_flight(waypoints, altitude_cm):
    global flight_status
    stop_flag.clear()
    flight_status["flying"] = True

    try:
        log("Conectando al Tello…")
        tello.connect()
        batt = tello.get_battery()
        flight_status["battery"] = batt
        log(f"Batería: {batt}%")

        if batt < 10:
            log("ERROR: Batería muy baja. Abortando.")
            return

        log("Despegando…")
        tello.takeoff()
        time.sleep(2)

        if stop_flag.is_set():
            log("Vuelo cancelado antes de iniciar ruta.")
            tello.land()
            return

        # Subir a altitud inicial
        if altitude_cm > 0:
            dist = clamp_dist(altitude_cm)
            log(f"Subiendo a altitud inicial {dist} cm")
            tello.move_up(dist)
            time.sleep(1)

        moves = gps_waypoints_to_moves(waypoints, altitude_cm)
        log(f"Ruta con {len(moves)} segmentos generada.")

        for idx, move in enumerate(moves):
            if stop_flag.is_set():
                log("Vuelo cancelado por el usuario.")
                break

            log(f"── Segmento {idx+1}/{len(moves)} ──")

            # Rotar
            turn = move["turn_deg"]
            if abs(turn) >= 1:
                if turn > 0:
                    deg = int(round(turn))
                    log(f"Girar derecha {deg}°")
                    tello.rotate_clockwise(deg)
                else:
                    deg = int(round(-turn))
                    log(f"Girar izquierda {deg}°")
                    # djitellopy: rotate_counter_clockwise
                    # Si usas mock, ajusta el nombre:
                    tello.rotate_clockwise(-deg)  # usa ccw en dron real
                time.sleep(1)

            # Avanzar
            dist = clamp_dist(move["dist_cm"])
            log(f"Avanzar {dist} cm")
            tello.move_forward(dist)
            time.sleep(1)

            # Cambio de altitud
            dz = move["dz_cm"]
            if abs(dz) >= TELLO_MIN_CM:
                dz_cl = clamp_dist(dz)
                if dz > 0:
                    log(f"Subir {dz_cl} cm")
                    tello.move_up(dz_cl)
                else:
                    log(f"Bajar {dz_cl} cm")
                    tello.move_down(dz_cl)
                time.sleep(1)

        log("Misión completada — aterrizando.")
        tello.land()
        time.sleep(2)

    except Exception as e:
        log(f"ERROR en vuelo: {e}")
        log("Intentando aterrizaje de emergencia…")
        try:
            tello.land()
        except:
            pass
    finally:
        flight_status["flying"] = False
        try:
            tello.end()
        except:
            pass

# ─── FLASK ───────────────────────────────────────────────
app = Flask(__name__)

@app.route("/")
def index():
    return HTML_PAGE

@app.route("/api/status")
def api_status():
    return jsonify({
        "flying": flight_status["flying"],
        "battery": flight_status["battery"],
        "log": flight_status["log"][-50:],
    })

@app.route("/api/fly", methods=["POST"])
def api_fly():
    global flight_thread
    if flight_status["flying"]:
        return jsonify({"ok": False, "msg": "Ya hay un vuelo en curso."})

    data = request.get_json()
    waypoints = data.get("waypoints", [])
    altitude  = int(data.get("altitude", 150))

    if len(waypoints) < 2:
        return jsonify({"ok": False, "msg": "Necesitas al menos 2 waypoints."})

    flight_status["log"] = []
    flight_status["waypoints"] = waypoints
    flight_thread = threading.Thread(
        target=execute_flight, args=(waypoints, altitude), daemon=True
    )
    flight_thread.start()
    return jsonify({"ok": True, "msg": "Vuelo iniciado."})

@app.route("/api/stop", methods=["POST"])
def api_stop():
    stop_flag.set()
    return jsonify({"ok": True, "msg": "Señal de parada enviada."})

@app.route("/api/preview", methods=["POST"])
def api_preview():
    """Devuelve los movimientos calculados sin volar."""
    data = request.get_json()
    waypoints = data.get("waypoints", [])
    altitude  = int(data.get("altitude", 150))
    if len(waypoints) < 2:
        return jsonify({"ok": False, "moves": []})
    moves = gps_waypoints_to_moves(waypoints, altitude)
    return jsonify({"ok": True, "moves": moves})

# ─── PÁGINA HTML EMBEBIDA ─────────────────────────────────
HTML_PAGE = r"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Dron Control</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Space+Mono:wght@400;700&family=DM+Sans:wght@300;400;500;600&display=swap" rel="stylesheet">
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css"/>
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<style>
  *, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }

  :root {
    --bg: #0d0f14;
    --surface: #161920;
    --surface2: #1e2230;
    --border: rgba(255,255,255,0.07);
    --border-bright: rgba(255,255,255,0.15);
    --accent: #00e5a0;
    --accent-dim: rgba(0,229,160,0.12);
    --accent-glow: 0 0 20px rgba(0,229,160,0.3);
    --danger: #ff4d6d;
    --warning: #ffb703;
    --text: #e8eaf0;
    --text-dim: #7c8196;
    --mono: 'Space Mono', monospace;
    --sans: 'DM Sans', sans-serif;
    --radius: 10px;
    --radius-lg: 16px;
  }

  html, body { height: 100%; background: var(--bg); color: var(--text); font-family: var(--sans); overflow: hidden; }

  /* ── Layout ── */
  .app {
    display: grid;
    grid-template-columns: 340px 1fr;
    grid-template-rows: 54px 1fr;
    height: 100vh;
  }

  /* ── Header ── */
  header {
    grid-column: 1 / -1;
    display: flex;
    align-items: center;
    gap: 16px;
    padding: 0 20px;
    background: var(--surface);
    border-bottom: 1px solid var(--border);
  }
  .logo {
    font-family: var(--mono);
    font-size: 15px;
    font-weight: 700;
    letter-spacing: 0.08em;
    color: var(--accent);
  }
  .logo span { color: var(--text-dim); font-weight: 400; }
  .header-pills { display: flex; gap: 8px; margin-left: auto; }
  .pill {
    font-size: 11px;
    font-family: var(--mono);
    padding: 4px 10px;
    border-radius: 999px;
    border: 1px solid var(--border-bright);
    color: var(--text-dim);
    letter-spacing: 0.05em;
  }
  .pill.live { border-color: var(--accent); color: var(--accent); }
  .pill .dot {
    display: inline-block; width: 6px; height: 6px; border-radius: 50%;
    background: var(--accent); margin-right: 5px;
    animation: pulse 1.4s ease-in-out infinite;
  }
  @keyframes pulse { 0%,100%{opacity:1} 50%{opacity:0.3} }

  /* ── Sidebar ── */
  .sidebar {
    background: var(--surface);
    border-right: 1px solid var(--border);
    display: flex;
    flex-direction: column;
    overflow: hidden;
  }
  .sidebar-scroll {
    flex: 1;
    overflow-y: auto;
    padding: 16px;
    display: flex;
    flex-direction: column;
    gap: 16px;
  }
  .sidebar-scroll::-webkit-scrollbar { width: 4px; }
  .sidebar-scroll::-webkit-scrollbar-thumb { background: var(--border-bright); border-radius: 2px; }

  .section-label {
    font-size: 10px;
    font-family: var(--mono);
    letter-spacing: 0.12em;
    color: var(--text-dim);
    text-transform: uppercase;
    margin-bottom: 8px;
  }

  /* ── Controls ── */
  .control-group { display: flex; flex-direction: column; gap: 8px; }

  label.field-label {
    font-size: 12px;
    color: var(--text-dim);
    font-family: var(--mono);
    letter-spacing: 0.04em;
  }

  input[type=number], input[type=text], select {
    width: 100%;
    background: var(--bg);
    border: 1px solid var(--border-bright);
    color: var(--text);
    font-family: var(--mono);
    font-size: 13px;
    padding: 8px 12px;
    border-radius: var(--radius);
    outline: none;
    transition: border-color 0.2s;
  }
  input[type=number]:focus, select:focus { border-color: var(--accent); }

  /* Tiles selector */
  .tile-toggle { display: flex; gap: 6px; }
  .tile-toggle button {
    flex: 1;
    background: var(--bg);
    border: 1px solid var(--border-bright);
    color: var(--text-dim);
    font-size: 11px;
    font-family: var(--mono);
    padding: 6px 4px;
    border-radius: var(--radius);
    cursor: pointer;
    transition: all 0.18s;
  }
  .tile-toggle button.active {
    background: var(--accent-dim);
    border-color: var(--accent);
    color: var(--accent);
  }

  /* ── Waypoint list ── */
  .wp-list { display: flex; flex-direction: column; gap: 4px; }
  .wp-item {
    display: flex;
    align-items: center;
    gap: 8px;
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 8px 10px;
    font-family: var(--mono);
    font-size: 11px;
    animation: slideIn 0.2s ease;
  }
  @keyframes slideIn { from { opacity:0; transform: translateY(-6px); } to { opacity:1; transform:none; } }
  .wp-index {
    width: 20px; height: 20px;
    border-radius: 50%;
    background: var(--accent-dim);
    color: var(--accent);
    display: flex; align-items: center; justify-content: center;
    font-size: 10px; font-weight: 700; flex-shrink: 0;
  }
  .wp-coords { flex: 1; color: var(--text-dim); line-height: 1.5; }
  .wp-coords strong { color: var(--text); display: block; font-size: 10px; }
  .wp-del {
    background: none; border: none; color: var(--text-dim); cursor: pointer;
    font-size: 16px; padding: 2px 4px; border-radius: 4px; transition: color 0.15s;
  }
  .wp-del:hover { color: var(--danger); }

  .wp-empty {
    text-align: center; padding: 20px 0;
    color: var(--text-dim); font-size: 12px; font-family: var(--mono);
    border: 1px dashed var(--border-bright);
    border-radius: var(--radius);
  }

  /* ── Preview moves ── */
  .moves-list { display: flex; flex-direction: column; gap: 3px; }
  .move-row {
    display: flex; gap: 6px; align-items: center;
    font-size: 11px; font-family: var(--mono);
    padding: 5px 8px;
    background: var(--bg);
    border-radius: 6px;
    color: var(--text-dim);
  }
  .move-row .seg { color: var(--accent); font-size: 10px; width: 22px; flex-shrink: 0; }
  .move-row .val { color: var(--text); }

  /* ── Buttons ── */
  .btn {
    width: 100%;
    padding: 11px 16px;
    border-radius: var(--radius);
    border: none;
    font-family: var(--mono);
    font-size: 13px;
    font-weight: 700;
    letter-spacing: 0.06em;
    cursor: pointer;
    transition: all 0.18s;
  }
  .btn-primary {
    background: var(--accent);
    color: #000;
    box-shadow: var(--accent-glow);
  }
  .btn-primary:hover { filter: brightness(1.1); }
  .btn-primary:disabled { opacity: 0.35; cursor: not-allowed; box-shadow: none; }
  .btn-ghost {
    background: transparent;
    border: 1px solid var(--border-bright);
    color: var(--text-dim);
  }
  .btn-ghost:hover { border-color: var(--accent); color: var(--accent); }
  .btn-danger {
    background: transparent;
    border: 1px solid var(--danger);
    color: var(--danger);
  }
  .btn-danger:hover { background: rgba(255,77,109,0.1); }

  .btn-row { display: flex; gap: 8px; }
  .btn-row .btn { flex: 1; }

  /* ── Console ── */
  .console {
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 10px 12px;
    height: 160px;
    overflow-y: auto;
    font-family: var(--mono);
    font-size: 11px;
    color: var(--text-dim);
    line-height: 1.7;
  }
  .console::-webkit-scrollbar { width: 3px; }
  .console::-webkit-scrollbar-thumb { background: var(--border-bright); }
  .console .log-line { transition: color 0.1s; }
  .console .log-line.new { color: var(--accent); }

  /* ── Map ── */
  .map-container { position: relative; }
  #map { width: 100%; height: 100%; background: #111; }

  .map-hint {
    position: absolute;
    top: 14px; left: 50%; transform: translateX(-50%);
    background: rgba(13,15,20,0.85);
    backdrop-filter: blur(8px);
    border: 1px solid var(--border-bright);
    border-radius: 999px;
    padding: 6px 16px;
    font-size: 12px;
    font-family: var(--mono);
    color: var(--text-dim);
    pointer-events: none;
    z-index: 1000;
    white-space: nowrap;
  }

  .map-overlay {
    position: absolute;
    bottom: 14px; right: 14px;
    display: flex; flex-direction: column; gap: 6px;
    z-index: 1000;
  }
  .map-btn {
    background: rgba(13,15,20,0.9);
    border: 1px solid var(--border-bright);
    color: var(--text-dim);
    font-family: var(--mono);
    font-size: 11px;
    padding: 7px 14px;
    border-radius: var(--radius);
    cursor: pointer;
    transition: all 0.18s;
    backdrop-filter: blur(8px);
    white-space: nowrap;
  }
  .map-btn:hover { border-color: var(--accent); color: var(--accent); }

  /* Battery indicator */
  .batt-bar {
    height: 4px; border-radius: 2px; background: var(--border);
    overflow: hidden; margin-top: 6px;
  }
  .batt-fill { height: 100%; border-radius: 2px; background: var(--accent); transition: width 1s; }

  /* Divider */
  hr.div { border: none; border-top: 1px solid var(--border); }
</style>
</head>
<body>
<div class="app">

  <!-- ── HEADER ── -->
  <header>
    <div class="logo">DRON<span>.control</span></div>
    <div class="header-pills">
      <div class="pill" id="pill-batt">BAT: —%</div>
      <div class="pill" id="pill-wps">WPs: 0</div>
      <div class="pill" id="pill-status">IDLE</div>
    </div>
  </header>

  <!-- ── SIDEBAR ── -->
  <aside class="sidebar">
    <div class="sidebar-scroll">

      <!-- Tile layer -->
      <div>
        <div class="section-label">Vista de mapa</div>
        <div class="tile-toggle">
          <button class="active" onclick="setTile('osm',this)">OSM</button>
          <button onclick="setTile('satellite',this)">Satélite</button>
          <button onclick="setTile('dark',this)">Dark</button>
        </div>
      </div>

      <hr class="div">

      <!-- Altitud -->
      <div class="control-group">
        <div class="section-label">Configuración de vuelo</div>
        <label class="field-label">Altitud de vuelo (cm)</label>
        <input type="number" id="altitude" value="150" min="50" max="1000" step="10">
      </div>

      <hr class="div">

      <!-- Waypoints -->
      <div>
        <div class="section-label">Waypoints — click en el mapa para añadir</div>
        <div class="wp-list" id="wp-list">
          <div class="wp-empty">Sin waypoints. <br>Haz click en el mapa.</div>
        </div>
      </div>

      <!-- Preview -->
      <div>
        <div class="section-label">Vista previa de movimientos</div>
        <div class="moves-list" id="moves-list">
          <div class="wp-empty" style="font-size:11px">Añade ≥2 waypoints y presiona Preview.</div>
        </div>
      </div>

      <div class="btn-row">
        <button class="btn btn-ghost" onclick="clearWaypoints()">Limpiar</button>
        <button class="btn btn-ghost" onclick="previewRoute()">Preview</button>
      </div>

      <hr class="div">

      <!-- Console -->
      <div>
        <div class="section-label">Consola de vuelo</div>
        <div class="console" id="console">Esperando órdenes…<br></div>
        <div class="batt-bar"><div class="batt-fill" id="batt-fill" style="width:0%"></div></div>
      </div>

      <!-- Actions -->
      <div style="display:flex;flex-direction:column;gap:8px;">
        <button class="btn btn-primary" id="btn-fly" onclick="startFlight()">▶ INICIAR VUELO</button>
        <button class="btn btn-danger" id="btn-stop" onclick="stopFlight()" disabled>■ DETENER</button>
      </div>

    </div>
  </aside>

  <!-- ── MAP ── -->
  <div class="map-container">
    <div class="map-hint" id="map-hint">Click para añadir waypoints • Arrastra marcadores para reposicionar</div>
    <div id="map"></div>
    <div class="map-overlay">
      <button class="map-btn" onclick="centerOnRoute()">⊕ Centrar ruta</button>
      <button class="map-btn" onclick="exportRoute()">↓ Exportar JSON</button>
      <button class="map-btn" onclick="importRouteDialog()">↑ Importar JSON</button>
    </div>
  </div>

</div>

<script>
// ─── ESTADO ─────────────────────────────────────────────
let waypoints = [];   // [{lat, lon, alt?}]
let markers   = [];
let polyline  = null;
let flying    = false;
let statusInterval = null;

// ─── MAPA ────────────────────────────────────────────────
const TILES = {
  osm: {
    url: 'https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png',
    attr: '© OpenStreetMap contributors'
  },
  satellite: {
    url: 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
    attr: '© Esri'
  },
  dark: {
    url: 'https://{s}.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}{r}.png',
    attr: '© CartoDB'
  }
};

const map = L.map('map', {
  center: [10.4264302, -75.5376717],
  zoom: 17,
  zoomControl: false
});
L.control.zoom({ position: 'topleft' }).addTo(map);

let tileLayer = L.tileLayer(TILES.osm.url, { attribution: TILES.osm.attr, maxZoom: 19 }).addTo(map);

function setTile(key, btn) {
  document.querySelectorAll('.tile-toggle button').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  map.removeLayer(tileLayer);
  const t = TILES[key];
  tileLayer = L.tileLayer(t.url, { attribution: t.attr, maxZoom: 19 }).addTo(map);
  tileLayer.bringToBack();
}

// Click en mapa → añadir waypoint
map.on('click', e => {
  addWaypoint(e.latlng.lat, e.latlng.lng);
});

// ─── WAYPOINTS ───────────────────────────────────────────
function wpIcon(index) {
  const n = index + 1;
  const isFirst = index === 0;
  const color = isFirst ? '#00e5a0' : '#ffffff';
  const bg    = isFirst ? 'rgba(0,229,160,0.15)' : 'rgba(255,255,255,0.1)';
  return L.divIcon({
    className: '',
    html: `<div style="
      width:28px;height:28px;border-radius:50%;
      background:${bg};border:2px solid ${color};
      display:flex;align-items:center;justify-content:center;
      font-family:'Space Mono',monospace;font-size:10px;font-weight:700;
      color:${color};backdrop-filter:blur(4px);
      box-shadow:0 0 10px ${color}55;
    ">${n}</div>`,
    iconSize: [28, 28],
    iconAnchor: [14, 14]
  });
}

function addWaypoint(lat, lon, alt) {
  alt = alt || parseInt(document.getElementById('altitude').value) || 150;
  const idx = waypoints.length;
  waypoints.push({ lat, lon, alt });

  const marker = L.marker([lat, lon], {
    icon: wpIcon(idx),
    draggable: true
  }).addTo(map);

  marker.bindTooltip(`WP ${idx+1}<br>${lat.toFixed(6)}, ${lon.toFixed(6)}`, { permanent: false });

  marker.on('dragend', e => {
    const pos = e.target.getLatLng();
    waypoints[idx].lat = pos.lat;
    waypoints[idx].lon = pos.lng;
    marker.setTooltipContent(`WP ${idx+1}<br>${pos.lat.toFixed(6)}, ${pos.lng.toFixed(6)}`);
    updatePolyline();
    renderWpList();
  });

  markers.push(marker);
  updatePolyline();
  renderWpList();
}

function removeWaypoint(idx) {
  map.removeLayer(markers[idx]);
  markers.splice(idx, 1);
  waypoints.splice(idx, 1);
  // Re-indexar íconos
  markers.forEach((m, i) => m.setIcon(wpIcon(i)));
  updatePolyline();
  renderWpList();
}

function clearWaypoints() {
  markers.forEach(m => map.removeLayer(m));
  markers = []; waypoints = [];
  if (polyline) { map.removeLayer(polyline); polyline = null; }
  document.getElementById('moves-list').innerHTML = '<div class="wp-empty" style="font-size:11px">Añade ≥2 waypoints y presiona Preview.</div>';
  renderWpList();
}

function updatePolyline() {
  if (polyline) map.removeLayer(polyline);
  if (waypoints.length < 2) return;
  const latlngs = waypoints.map(w => [w.lat, w.lon]);
  polyline = L.polyline(latlngs, {
    color: '#00e5a0',
    weight: 2.5,
    opacity: 0.75,
    dashArray: '6 4'
  }).addTo(map);
}

function renderWpList() {
  const el = document.getElementById('wp-list');
  document.getElementById('pill-wps').textContent = `WPs: ${waypoints.length}`;

  if (waypoints.length === 0) {
    el.innerHTML = '<div class="wp-empty">Sin waypoints. <br>Haz click en el mapa.</div>';
    return;
  }
  el.innerHTML = waypoints.map((w, i) => `
    <div class="wp-item">
      <div class="wp-index">${i+1}</div>
      <div class="wp-coords">
        <strong>${i === 0 ? '◎ Inicio' : i === waypoints.length-1 ? '⬛ Fin' : `Punto ${i+1}`}</strong>
        ${w.lat.toFixed(6)}, ${w.lon.toFixed(6)}<br>Alt: ${w.alt} cm
      </div>
      <button class="wp-del" onclick="removeWaypoint(${i})" title="Eliminar">×</button>
    </div>
  `).join('');
}

// ─── PREVIEW ─────────────────────────────────────────────
async function previewRoute() {
  if (waypoints.length < 2) { appendLog('⚠ Necesitas al menos 2 waypoints.'); return; }
  const alt = parseInt(document.getElementById('altitude').value) || 150;
  const res = await fetch('/api/preview', {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify({ waypoints, altitude: alt })
  });
  const data = await res.json();
  const el = document.getElementById('moves-list');
  if (!data.ok || !data.moves.length) { el.innerHTML = '<div class="wp-empty" style="font-size:11px">No se pudo calcular.</div>'; return; }

  el.innerHTML = data.moves.map(m => {
    const turn = m.turn_deg !== 0 ? `<span class="val">${m.turn_deg > 0 ? '↻' : '↺'} ${Math.abs(m.turn_deg)}°</span>` : '';
    const dz   = m.dz_cm   !== 0 ? `<span class="val">${m.dz_cm > 0 ? '↑' : '↓'} ${Math.abs(m.dz_cm)}cm</span>` : '';
    return `
      <div class="move-row">
        <span class="seg">${m.from+1}→${m.to+1}</span>
        <span class="val">→ ${m.dist_cm}cm</span>
        ${turn}${dz}
      </div>
    `;
  }).join('');
}

// ─── VUELO ───────────────────────────────────────────────
async function startFlight() {
  if (waypoints.length < 2) { appendLog('⚠ Necesitas al menos 2 waypoints.'); return; }
  const alt = parseInt(document.getElementById('altitude').value) || 150;
  const res = await fetch('/api/fly', {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify({ waypoints, altitude: alt })
  });
  const data = await res.json();
  appendLog(data.msg);
  if (data.ok) setFlying(true);
}

async function stopFlight() {
  const res = await fetch('/api/stop', { method: 'POST' });
  const data = await res.json();
  appendLog(data.msg);
}

function setFlying(state) {
  flying = state;
  document.getElementById('btn-fly').disabled = state;
  document.getElementById('btn-stop').disabled = !state;
  const pill = document.getElementById('pill-status');
  pill.textContent = state ? 'VOLANDO' : 'IDLE';
  pill.className = 'pill' + (state ? ' live' : '');
  if (state && !pill.querySelector('.dot')) {
    pill.innerHTML = '<span class="dot"></span>' + pill.textContent;
  }
}

// ─── CONSOLE / STATUS POLL ───────────────────────────────
let lastLogLen = 0;

function appendLog(msg) {
  const el = document.getElementById('console');
  el.innerHTML += `<div class="log-line new">${msg}</div>`;
  el.scrollTop = el.scrollHeight;
  setTimeout(() => { el.querySelectorAll('.log-line.new').forEach(l => l.classList.remove('new')); }, 1200);
}

async function pollStatus() {
  try {
    const res = await fetch('/api/status');
    const data = await res.json();

    // Batería
    document.getElementById('pill-batt').textContent = `BAT: ${data.battery}%`;
    document.getElementById('batt-fill').style.width = `${data.battery}%`;

    // Estado vuelo
    if (data.flying !== flying) setFlying(data.flying);

    // Log nuevo
    if (data.log.length > lastLogLen) {
      const newLines = data.log.slice(lastLogLen);
      newLines.forEach(appendLog);
      lastLogLen = data.log.length;
    }
  } catch(e) { /* servidor no disponible */ }
}

statusInterval = setInterval(pollStatus, 800);

// ─── UTILIDADES ──────────────────────────────────────────
function centerOnRoute() {
  if (waypoints.length === 0) return;
  const latlngs = waypoints.map(w => [w.lat, w.lon]);
  map.fitBounds(L.latLngBounds(latlngs), { padding: [60, 60] });
}

function exportRoute() {
  const blob = new Blob([JSON.stringify({ waypoints, altitude: parseInt(document.getElementById('altitude').value) }, null, 2)], { type: 'application/json' });
  const a = document.createElement('a'); a.href = URL.createObjectURL(blob);
  a.download = 'ruta_dron.json'; a.click();
}

function importRouteDialog() {
  const input = document.createElement('input'); input.type = 'file'; input.accept = '.json';
  input.onchange = e => {
    const f = e.target.files[0]; if (!f) return;
    const reader = new FileReader();
    reader.onload = ev => {
      try {
        const data = JSON.parse(ev.target.result);
        clearWaypoints();
        if (data.altitude) document.getElementById('altitude').value = data.altitude;
        (data.waypoints || []).forEach(w => addWaypoint(w.lat, w.lon, w.alt));
        if (waypoints.length > 0) centerOnRoute();
        appendLog(`✓ Ruta importada con ${waypoints.length} waypoints.`);
      } catch(e) { appendLog('✗ Error al importar JSON.'); }
    };
    reader.readAsText(f);
  };
  input.click();
}
</script>
</body>
</html>
"""

# ─── MAIN ─────────────────────────────────────────────────
if __name__ == "__main__":
    import webbrowser
    print("\n" + "="*52)
    print("  DRON CONTROL — Iniciando servidor")
    print("  Abre: http://localhost:5000")
    print("="*52 + "\n")
    # Abrir el navegador automáticamente
    threading.Timer(1.2, lambda: webbrowser.open("http://localhost:5000")).start()
    app.run(host="0.0.0.0", port=5000, debug=False, threaded=True)
