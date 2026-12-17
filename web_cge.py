#!/usr/bin/env python3
"""
Interfaz web local para Alertas CGE Talca.
Sirve en http://<ip-del-equipo>:8090 — pensada solo para la red local (sin contraseña).
Lee y escribe config_cge.json, que cge_alertas.py usa en cada lectura.
Solo librería estándar.
"""
import ipaddress, json, os, re, shutil, socket, subprocess, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
import cge_alertas as cge  # noqa: E402

PUERTO = int(os.getenv("CGE_WEB_PUERTO", "8090"))
HTML = BASE / "web" / "index.html"
_lock = threading.Lock()
_cache = {"t": 0, "datos": None, "modificado": ""}
_ultima_prueba = [0.0]
HAY_SYSTEMD = shutil.which("systemctl") is not None and sys.platform.startswith("linux")


# ---------------------------------------------------------------- config
def leer_config():
    cge.cargar_config()
    return cge.config_actual()


def validar_config(c):
    if not isinstance(c, dict):
        raise ValueError("formato inválido")
    zonas = []
    for z in c.get("zonas", []):
        nombre = str(z.get("nombre", "")).strip()[:60]
        lat, lon, radio = float(z["lat"]), float(z["lon"]), float(z["radio_km"])
        if not nombre:
            raise ValueError("toda zona necesita nombre")
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError(f"coordenadas fuera de rango en «{nombre}»")
        if not (0.1 <= radio <= 100):
            raise ValueError(f"el radio de «{nombre}» debe estar entre 0,1 y 100 km")
        zonas.append({"nombre": nombre, "lat": round(lat, 6), "lon": round(lon, 6),
                      "radio_km": round(radio, 2)})
    tipos = [t for t in c.get("tipos", []) if t in cge.NOMBRES_TIPOS]
    umbral = float(c.get("umbral_cambio_clientes", 0.2))
    if not (0.01 <= umbral <= 5):
        raise ValueError("el umbral de cambio de clientes debe estar entre 1 % y 500 %")
    hora = c.get("resumen_diario_hora", 8)
    if hora is not None:
        hora = int(hora)
        if not (0 <= hora <= 23):
            raise ValueError("la hora del resumen debe estar entre 0 y 23")
    return {
        "zonas": zonas, "tipos": tipos,
        "avisar_cambio_clientes": bool(c.get("avisar_cambio_clientes", True)),
        "umbral_cambio_clientes": round(umbral, 3),
        "avisar_cambio_reposicion": bool(c.get("avisar_cambio_reposicion", True)),
        "avisar_normalizado": bool(c.get("avisar_normalizado", True)),
        "resumen_diario_hora": hora,
        "incluir_resumen_nacional": bool(c.get("incluir_resumen_nacional", True)),
        # Cortes programados (cge.cl): la interfaz aún no los edita, pero se conservan al guardar
        "programados_activo": bool(c.get("programados_activo", cge.PROGRAMADOS_ACTIVO)),
        "programados_comunas": [str(x).strip()[:60] for x in c.get("programados_comunas", cge.PROGRAMADOS_COMUNAS) if str(x).strip()],
        "programados_palabras": [str(x).strip()[:60] for x in c.get("programados_palabras", cge.PROGRAMADOS_PALABRAS) if str(x).strip()],
        "programados_recordatorio": bool(c.get("programados_recordatorio", cge.PROGRAMADOS_RECORDATORIO)),
    }


def guardar_config(c):
    tmp = cge.CONFIG.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(c, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, cge.CONFIG)


# ---------------------------------------------------------------- datos
def cortes():
    with _lock:
        if _cache["datos"] is None or time.time() - _cache["t"] > 90:
            kml, modificado = cge.descargar_kml()
            _cache.update(datos=cge.parsear(kml), modificado=modificado, t=time.time())
        eventos = [dict(e) for e in _cache["datos"]]
        modificado = _cache["modificado"]
    cge.cargar_config()
    for ev in eventos:
        zona, dist = cge.zona_de(ev)
        ev["zona"], ev["dist"] = zona, (round(dist, 2) if dist is not None else None)
        ev["vigilado"] = bool(zona) and ev["tipo"] in cge.TIPOS
        ev["nombre_tipo"] = cge.NOMBRES_TIPOS.get(ev["tipo"], ev["tipo"])
    return {"eventos": eventos, "modificado": modificado, "descargado": _cache["t"]}


def systemctl(*args):
    try:
        r = subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=10)
        return r.stdout.strip()
    except Exception:
        return ""


def estado():
    est = cge.cargar_estado()
    lineas = []
    if cge.LOG.exists():
        with open(cge.LOG, encoding="utf-8", errors="replace") as f:
            lineas = f.readlines()[-40:]
    activo, proxima, ultima = None, None, None   # None = desconocido (p. ej. macOS)
    if HAY_SYSTEMD:
        activo = systemctl("is-active", "cge-alertas.timer") == "active"
        try:
            t = json.loads(systemctl("list-timers", "cge-alertas.timer", "--no-pager", "-o", "json") or "[]")
            if t:
                proxima = t[0].get("next") and t[0]["next"] // 1000      # ms epoch
                ultima = t[0].get("last") and t[0]["last"] // 1000
        except Exception:
            pass
    if ultima is None:   # sin systemd: hora de la última línea "OK" del registro
        for l in reversed(lineas):
            m = re.match(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) \| OK", l)
            if m:
                ultima = int(time.mktime(time.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")) * 1000)
                break
    return {
        "timer_activo": activo,
        "proxima": proxima,
        "ultima": ultima,
        "errores_seguidos": est.get("errores_seguidos", 0),
        "ultimo_resumen": est.get("ultimo_resumen", ""),
        "eventos_activos": list(est.get("eventos", {}).values()),
        "log": [l.rstrip("\n") for l in lineas],
        "telegram": bool(cge.TELEGRAM_TOKEN and cge.TELEGRAM_CHAT_ID),
        "nombres_tipos": cge.NOMBRES_TIPOS,
    }


# ---------------------------------------------------------------- HTTP
def host_permitido(host):
    """Evita DNS rebinding: solo IPs, localhost o el nombre de esta máquina."""
    nombre = urlsplit("//" + (host or "")).hostname or ""
    try:
        ipaddress.ip_address(nombre)
        return True
    except ValueError:
        pass
    propio = socket.gethostname().lower()
    return nombre.lower() in {"localhost", propio, propio + ".local", propio + ".lan"}


class Manejador(BaseHTTPRequestHandler):
    server_version = "AlertasCGE"

    def log_message(self, fmt, *args):
        pass

    def _json(self, datos, codigo=200):
        cuerpo = json.dumps(datos, ensure_ascii=False).encode()
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def _verificar(self, escritura=False):
        if not host_permitido(self.headers.get("Host")):
            self._json({"error": "host no permitido"}, 403)
            return False
        # Cabecera propia: un sitio externo no puede enviarla sin preflight CORS (que no respondemos).
        if escritura and self.headers.get("X-CGE") != "1":
            self._json({"error": "falta cabecera"}, 403)
            return False
        return True

    def _cuerpo(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 100_000:
            raise ValueError("cuerpo demasiado grande")
        return json.loads(self.rfile.read(n) or b"{}")

    def do_GET(self):
        if not self._verificar():
            return
        ruta = urlsplit(self.path).path
        try:
            if ruta in ("/", "/index.html"):
                cuerpo = HTML.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Content-Length", str(len(cuerpo)))
                self.end_headers()
                self.wfile.write(cuerpo)
            elif ruta in ("/vendor/leaflet.css", "/vendor/leaflet.js"):
                cuerpo = (BASE / "web" / ruta.lstrip("/")).read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/css" if ruta.endswith(".css")
                                 else "text/javascript")
                self.send_header("Cache-Control", "max-age=86400")
                self.send_header("Content-Length", str(len(cuerpo)))
                self.end_headers()
                self.wfile.write(cuerpo)
            elif ruta == "/api/config":
                self._json(leer_config())
            elif ruta == "/api/estado":
                self._json(estado())
            elif ruta == "/api/cortes":
                self._json(cortes())
            else:
                self._json({"error": "no encontrado"}, 404)
        except Exception as e:
            self._json({"error": str(e)}, 502 if ruta == "/api/cortes" else 500)

    def do_PUT(self):
        if not self._verificar(escritura=True):
            return
        if urlsplit(self.path).path != "/api/config":
            return self._json({"error": "no encontrado"}, 404)
        try:
            c = validar_config(self._cuerpo())
        except Exception as e:
            return self._json({"error": f"No se guardó: {e}"}, 400)
        guardar_config(c)
        cge.log(f"WEB: configuración actualizada ({len(c['zonas'])} zonas)")
        self._json(leer_config())

    def do_POST(self):
        if not self._verificar(escritura=True):
            return
        ruta = urlsplit(self.path).path
        if ruta == "/api/prueba":
            if time.time() - _ultima_prueba[0] < 30:
                return self._json({"error": "Espera 30 segundos entre pruebas."}, 429)
            _ultima_prueba[0] = time.time()
            if not (cge.TELEGRAM_TOKEN and cge.TELEGRAM_CHAT_ID):
                return self._json({"error": "Telegram no está configurado en este servicio."}, 400)
            n = cge.LOG.stat().st_size if cge.LOG.exists() else 0
            cge.enviar("🧪 Prueba desde la interfaz web de Alertas CGE: el canal funciona.")
            error = ""
            if cge.LOG.exists() and cge.LOG.stat().st_size > n:
                with open(cge.LOG, encoding="utf-8") as f:
                    f.seek(n)
                    error = f.read().strip()
            return self._json({"ok": not error, "error": error}, 200 if not error else 502)
        if ruta == "/api/revisar":
            if HAY_SYSTEMD:
                systemctl("start", "--no-block", "cge-alertas.service")
            else:
                subprocess.Popen([sys.executable, str(BASE / "cge_alertas.py")], cwd=BASE,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            with _lock:
                _cache["datos"] = None
            return self._json({"ok": True})
        self._json({"error": "no encontrado"}, 404)


if __name__ == "__main__":
    srv = ThreadingHTTPServer(("0.0.0.0", PUERTO), Manejador)
    print(f"Interfaz Alertas CGE en http://0.0.0.0:{PUERTO}", flush=True)
    srv.serve_forever()
