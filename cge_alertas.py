#!/usr/bin/env python3
"""
Alertas de cortes de luz CGE - Talca
Lee el KMZ público del mapa de afectaciones de CGE, filtra los eventos cercanos
a Talca (o a cualquier punto que definas) y avisa por Telegram / correo cuando:
  - aparece un corte nuevo (falla confirmada, sin confirmar o programado)
  - cambia la cantidad de clientes afectados
  - cambia la hora estimada de reposición
  - una falla sin confirmar pasa a confirmada
  - un corte desaparece del mapa (normalizado)
  - CGE publica un corte programado en tu comuna (tabla de cge.cl), con
    recordatorio cuando falten menos de 24 h
  - (opcional) resumen diario
Solo usa librería estándar de Python 3.9+.
"""
import fcntl, html, io, json, math, os, re, smtplib, socket, ssl, sys, time, unicodedata, zipfile
import urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path

# ============================ CONFIGURACIÓN ============================
KMZ_URL = "https://mapa-afectaciones.grupocge.cl/afectaciones/mapa_cge.kmz"

# Zonas a vigilar: nombre, lat, lon, radio en km.
# Valores por defecto: se usan solo si no existe config_cge.json
# (edítalo desde la interfaz web o copia config_cge.ejemplo.json).
ZONAS = [
    {"nombre": "Talca", "lat": -35.4266, "lon": -71.6554, "radio_km": 9.0},
    # {"nombre": "Mi casa", "lat": -35.43, "lon": -71.67, "radio_km": 1.0},
]

# Tipos a notificar (comenta los que no quieras)
NOMBRES_TIPOS = {
    "confirmed-outage":   "🔴 Falla confirmada",
    "unconfirmed-outage": "🟠 Falla sin confirmar",
    "planned-outage":     "🔵 Corte programado",
}

AVISAR_CAMBIO_CLIENTES   = True
UMBRAL_CAMBIO_CLIENTES   = 0.20   # avisa si cambia más de 20 %
AVISAR_CAMBIO_REPOSICION = True
AVISAR_NORMALIZADO       = True
RESUMEN_DIARIO_HORA      = 8      # hora local del resumen diario (None = desactivado)
INCLUIR_RESUMEN_NACIONAL = True   # en el resumen diario, total país

# Cortes programados con anticipación (tabla publicada en cge.cl).
# La tabla no trae coordenadas: se filtra por comuna y, opcionalmente, por
# palabras clave en sector/ubicación (lista vacía = toda la comuna).
PROGRAMADOS_URL         = "https://www.cge.cl/datos-utiles/cortes-programados/"
PROGRAMADOS_ACTIVO      = True
PROGRAMADOS_COMUNAS     = ["Talca"]
PROGRAMADOS_PALABRAS    = []
PROGRAMADOS_RECORDATORIO = True   # recordatorio cuando falten menos de 24 h
PROGRAMADOS_CADA_HORAS  = 3       # la página pesa ~0,9 MB: no se consulta cada 10 min

# Credenciales: variables de entorno o el archivo ~/.config/cge-alertas/cge-alertas.env
# (líneas CLAVE=valor). Las variables de entorno tienen prioridad.
ARCHIVO_ENV = Path(os.getenv("CGE_ENV_FILE", Path.home() / ".config" / "cge-alertas" / "cge-alertas.env"))
if ARCHIVO_ENV.exists():
    for _l in ARCHIVO_ENV.read_text(encoding="utf-8").splitlines():
        _l = _l.strip()
        if _l and not _l.startswith("#") and "=" in _l:
            _k, _v = _l.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))

# Telegram: crea el bot con @BotFather y obtén tu chat_id con @userinfobot
TELEGRAM_TOKEN   = os.getenv("CGE_TG_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("CGE_TG_CHAT", "")

# Correo (opcional). Para Gmail usa una "contraseña de aplicación".
SMTP_HOST = os.getenv("CGE_SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("CGE_SMTP_PORT", "465"))
SMTP_USER = os.getenv("CGE_SMTP_USER", "")
SMTP_PASS = os.getenv("CGE_SMTP_PASS", "")
MAIL_TO   = os.getenv("CGE_MAIL_TO", "")

# Notificación local en el Mac (útil para probar)
NOTIF_MAC = False

BASE = Path(__file__).resolve().parent
ESTADO = BASE / "estado_cge.json"
LOG    = BASE / "cge_alertas.log"
CANDADO = BASE / ".cge_alertas.lock"   # evita dos lecturas a la vez (automática y pedida por Telegram)
# ======================================================================

CONFIG = BASE / "config_cge.json"   # lo edita la interfaz web (web_cge.py)


def cargar_config():
    """Aplica config_cge.json (si existe) sobre los valores de arriba."""
    global ZONAS, TIPOS, AVISAR_CAMBIO_CLIENTES, UMBRAL_CAMBIO_CLIENTES
    global AVISAR_CAMBIO_REPOSICION, AVISAR_NORMALIZADO, RESUMEN_DIARIO_HORA, INCLUIR_RESUMEN_NACIONAL
    global PROGRAMADOS_ACTIVO, PROGRAMADOS_COMUNAS, PROGRAMADOS_PALABRAS, PROGRAMADOS_RECORDATORIO
    tipos_activos = list(NOMBRES_TIPOS)
    if CONFIG.exists():
        try:
            c = json.loads(CONFIG.read_text(encoding="utf-8"))
            ZONAS = c.get("zonas", ZONAS)
            tipos_activos = c.get("tipos", tipos_activos)
            AVISAR_CAMBIO_CLIENTES = c.get("avisar_cambio_clientes", AVISAR_CAMBIO_CLIENTES)
            UMBRAL_CAMBIO_CLIENTES = c.get("umbral_cambio_clientes", UMBRAL_CAMBIO_CLIENTES)
            AVISAR_CAMBIO_REPOSICION = c.get("avisar_cambio_reposicion", AVISAR_CAMBIO_REPOSICION)
            AVISAR_NORMALIZADO = c.get("avisar_normalizado", AVISAR_NORMALIZADO)
            RESUMEN_DIARIO_HORA = c.get("resumen_diario_hora", RESUMEN_DIARIO_HORA)
            INCLUIR_RESUMEN_NACIONAL = c.get("incluir_resumen_nacional", INCLUIR_RESUMEN_NACIONAL)
            PROGRAMADOS_ACTIVO = c.get("programados_activo", PROGRAMADOS_ACTIVO)
            PROGRAMADOS_COMUNAS = c.get("programados_comunas", PROGRAMADOS_COMUNAS)
            PROGRAMADOS_PALABRAS = c.get("programados_palabras", PROGRAMADOS_PALABRAS)
            PROGRAMADOS_RECORDATORIO = c.get("programados_recordatorio", PROGRAMADOS_RECORDATORIO)
        except Exception as e:
            print(f"config_cge.json inválido, uso valores del script: {e}", file=sys.stderr)
    TIPOS = {k: v for k, v in NOMBRES_TIPOS.items() if k in tipos_activos}


def config_actual():
    return {
        "zonas": ZONAS, "tipos": list(TIPOS),
        "avisar_cambio_clientes": AVISAR_CAMBIO_CLIENTES,
        "umbral_cambio_clientes": UMBRAL_CAMBIO_CLIENTES,
        "avisar_cambio_reposicion": AVISAR_CAMBIO_REPOSICION,
        "avisar_normalizado": AVISAR_NORMALIZADO,
        "resumen_diario_hora": RESUMEN_DIARIO_HORA,
        "incluir_resumen_nacional": INCLUIR_RESUMEN_NACIONAL,
        "programados_activo": PROGRAMADOS_ACTIVO,
        "programados_comunas": PROGRAMADOS_COMUNAS,
        "programados_palabras": PROGRAMADOS_PALABRAS,
        "programados_recordatorio": PROGRAMADOS_RECORDATORIO,
    }


cargar_config()


# --- Respaldo DNS: algunos routers no resuelven el dominio GSLB de CGE.
# Si el DNS local falla, se consulta por DNS-over-HTTPS (Cloudflare 1.1.1.1).
_getaddrinfo_orig = socket.getaddrinfo


def _resolver_doh(host):
    url = "https://1.1.1.1/dns-query?" + urllib.parse.urlencode({"name": host, "type": "A"})
    req = urllib.request.Request(url, headers={"accept": "application/dns-json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        resp = json.loads(r.read())
    ips = [a["data"] for a in resp.get("Answer", []) if a.get("type") == 1]
    return ips[0] if ips else None


def _getaddrinfo_con_respaldo(host, *args, **kwargs):
    try:
        return _getaddrinfo_orig(host, *args, **kwargs)
    except socket.gaierror:
        if not isinstance(host, str) or re.fullmatch(r"[\d.]+", host):
            raise
        ip = _resolver_doh(host)
        if not ip:
            raise
        return _getaddrinfo_orig(ip, *args, **kwargs)


socket.getaddrinfo = _getaddrinfo_con_respaldo


def log(msg):
    linea = f"{datetime.now():%Y-%m-%d %H:%M:%S} | {msg}"
    print(linea)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(linea + "\n")


def miles(n):
    return f"{n:,}".replace(",", ".")


def distancia_km(lat1, lon1, lat2, lon2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def descargar_kml():
    req = urllib.request.Request(KMZ_URL, headers={"User-Agent": "Mozilla/5.0 (alertas-cge)"})
    with urllib.request.urlopen(req, timeout=30) as r:
        datos = r.read()
        modificado = r.headers.get("Last-Modified", "")
    with zipfile.ZipFile(io.BytesIO(datos)) as z:
        nombre = next(n for n in z.namelist() if n.lower().endswith(".kml"))
        return z.read(nombre).decode("utf-8", errors="replace"), modificado


def parsear(kml_texto):
    """Devuelve lista de eventos: tipo, clientes, reposicion, etiqueta, lat, lon."""
    kml_texto = re.sub(r'\sxmlns(:\w+)?="[^"]+"', "", kml_texto, count=0)
    raiz = ET.fromstring(kml_texto.encode("utf-8"))
    eventos = []
    for pm in raiz.iter("Placemark"):
        estilo = (pm.findtext("styleUrl") or "").split("#")[-1]
        tipo = estilo.split(".")[-1] if estilo else "desconocido"
        desc = re.sub(r"<[^>]+>", " ", pm.findtext("description") or "")
        m_cli = re.search(r"afectados:\s*([\d\.]+)", desc, re.I)
        m_rep = re.search(r"(\d{2}/\d{2}/\d{4}\s+\d{2}:\d{2})", desc)
        etiqueta = ""
        for d in pm.iter("Data"):
            if d.get("name") == "label":
                etiqueta = (d.findtext("value") or "").strip()
        coords = (pm.findtext(".//coordinates") or "").strip().split()
        if not coords:
            continue
        lon, lat = map(float, coords[0].split(",")[:2])
        eventos.append({
            "tipo": tipo,
            "clientes": int(m_cli.group(1).replace(".", "")) if m_cli else 0,
            "reposicion": m_rep.group(1) if m_rep else "",
            "etiqueta": etiqueta,
            "lat": lat, "lon": lon,
            "id": pm.get("id") or f"{lat:.4f},{lon:.4f}",
        })
    return eventos


# ------------------------------------------------ cortes programados (cge.cl)
def _normalizar(s):
    """Minúsculas y sin tildes, para comparar comunas y palabras clave."""
    s = unicodedata.normalize("NFD", s or "")
    return "".join(c for c in s if unicodedata.category(c) != "Mn").lower().strip()


def descargar_programados():
    # La página rechaza (403) clientes que no se identifican como navegador.
    req = urllib.request.Request(PROGRAMADOS_URL, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"})
    with urllib.request.urlopen(req, timeout=40) as r:
        return r.read().decode("utf-8", errors="replace")


def parsear_programados(html_texto):
    """Lee la tabla de cortes programados. Columnas: fecha/hora inicio,
    fecha/hora término, comuna, sector, ubicación, estado, publicado."""
    cortes = []
    for fila in re.findall(r"<tr[^>]*>(.*?)</tr>", html_texto, re.S):
        celdas = [html.unescape(re.sub(r"<[^>]+>", "", c)).strip()
                  for c in re.findall(r'<td class="column-\d+">(.*?)</td>', fila, re.S)]
        if len(celdas) < 9:
            continue
        try:
            inicio = datetime.strptime(f"{celdas[0]} {celdas[1]}", "%d-%m-%Y %H:%M")
            termino = datetime.strptime(f"{celdas[2]} {celdas[3]}", "%d-%m-%Y %H:%M")
        except ValueError:
            continue   # fila con fecha mal escrita: se omite
        comuna, sector, ubicacion = celdas[4], celdas[5], celdas[6]
        cortes.append({
            "id": f"{inicio:%Y%m%d%H%M}|{_normalizar(comuna)}|{_normalizar(sector)}|{_normalizar(ubicacion)}",
            "inicio": inicio.isoformat(timespec="minutes"),
            "termino": termino.isoformat(timespec="minutes"),
            "comuna": comuna, "sector": sector, "ubicacion": ubicacion,
            "estado": celdas[7], "publicado": celdas[8],
        })
    if not cortes:
        # Si la página carga pero no trae filas, probablemente CGE cambió su formato.
        raise ValueError("la página de cortes programados no trae la tabla esperada (¿cambió su formato?)")
    return cortes


def programado_vigilado(c):
    comunas = {_normalizar(x) for x in PROGRAMADOS_COMUNAS}
    if _normalizar(c["comuna"]) not in comunas:
        return False
    if not PROGRAMADOS_PALABRAS:
        return True   # sin palabras clave: toda la comuna
    texto = _normalizar(f"{c['sector']} {c['ubicacion']}")
    return any(_normalizar(p) in texto for p in PROGRAMADOS_PALABRAS if p.strip())


def fmt_programado(c, titulo):
    ini, fin = datetime.fromisoformat(c["inicio"]), datetime.fromisoformat(c["termino"])
    dias = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
    horario = f"{dias[ini.weekday()]} {ini:%d/%m/%Y} de {ini:%H:%M} a {fin:%H:%M} hrs" \
        if ini.date() == fin.date() else f"{ini:%d/%m/%Y %H:%M} a {fin:%d/%m/%Y %H:%M} hrs"
    lineas = [titulo, f"🔵 Corte programado — {c['comuna']}",
              f"🗓️ {horario}", f"🏘️ Sector: {c['sector']}"]
    if c["ubicacion"] and _normalizar(c["ubicacion"]) != _normalizar(c["sector"]):
        lineas.append(f"📍 {c['ubicacion']}")
    if _normalizar(c["estado"]) != "programada":
        lineas.append(f"ℹ️ Estado: {c['estado']}")
    lineas.append(f"🔗 {PROGRAMADOS_URL}")
    return "\n".join(lineas)


def revisar_programados(est, forzar=False):
    """Avisa cortes programados nuevos y recuerda los que empiezan en < 24 h.
    Consulta la página cada PROGRAMADOS_CADA_HORAS; el resto de las veces no hace nada."""
    if not PROGRAMADOS_ACTIVO:
        return
    ahora = datetime.now()
    ultima = est.get("programados_ultima_consulta", "")
    if not forzar and ultima and \
            (ahora - datetime.fromisoformat(ultima)).total_seconds() < PROGRAMADOS_CADA_HORAS * 3600:
        return
    try:
        todos = parsear_programados(descargar_programados())
        est["programados_errores"] = 0
    except Exception as e:
        est["programados_errores"] = est.get("programados_errores", 0) + 1
        log(f"ERROR al leer cortes programados ({est['programados_errores']}): {e}")
        if est["programados_errores"] == 4:   # ~12 horas fallando
            enviar(f"⚠️ Alertas CGE: no puedo leer la página de cortes programados hace ~12 horas.\n{e}")
        # se reintenta en la próxima ejecución del script (10 min), no en 3 horas
        return
    est["programados_ultima_consulta"] = ahora.isoformat(timespec="seconds")

    conocidos = est.setdefault("programados", {})
    vigilados = [c for c in todos if programado_vigilado(c)
                 and datetime.fromisoformat(c["termino"]) > ahora]   # los ya terminados no se avisan
    nuevos = 0
    for c in sorted(vigilados, key=lambda c: c["inicio"]):
        faltan_h = (datetime.fromisoformat(c["inicio"]) - ahora).total_seconds() / 3600
        previo = conocidos.get(c["id"])
        if not previo:
            enviar(fmt_programado(c, "📅 NUEVO CORTE PROGRAMADO"))
            log(f"Programado nuevo: {c['comuna']} {c['inicio']} {c['sector']}")
            # si ya falta menos de un día, este aviso sirve también de recordatorio
            conocidos[c["id"]] = {**c, "recordado": faltan_h <= 24}
            nuevos += 1
        elif PROGRAMADOS_RECORDATORIO and not previo.get("recordado") and 0 < faltan_h <= 24:
            enviar(fmt_programado(c, "⏰ RECORDATORIO: corte programado en menos de 24 h"))
            previo["recordado"] = True
        elif previo.get("estado") != c["estado"]:
            enviar(fmt_programado(c, f"🔄 Cambió el estado del corte programado (antes: {previo.get('estado')})"))
            previo["estado"] = c["estado"]

    # Olvida los cortes ya terminados para que el estado no crezca sin límite
    for k in [k for k, v in conocidos.items() if datetime.fromisoformat(v["termino"]) < ahora]:
        del conocidos[k]
    log(f"OK programados: {len(todos)} en la tabla, {len(vigilados)} vigentes vigilados, {nuevos} nuevos")


def zona_de(ev):
    """Devuelve (zona más específica, distancia) o (None, None)."""
    hits = []
    for z in ZONAS:
        d = distancia_km(ev["lat"], ev["lon"], z["lat"], z["lon"])
        if d <= z["radio_km"]:
            hits.append((z["radio_km"], z["nombre"], d))
    if not hits:
        return None, None
    hits.sort()
    return hits[0][1], hits[0][2]


def fmt_evento(ev, titulo):
    zona, dist = ev.get("zona"), ev.get("dist")
    tiempo = ev["etiqueta"].split("/")[-1].strip() if "/" in ev["etiqueta"] else ""
    mapa = f"https://maps.google.com/?q={ev['lat']},{ev['lon']}"
    lineas = [
        f"{titulo}",
        f"{NOMBRES_TIPOS.get(ev['tipo'], ev['tipo'])} — {zona} ({dist:.1f} km)",
        f"👥 Clientes afectados: {miles(ev['clientes'])}",
    ]
    if tiempo:
        lineas.append(f"⏱️ Tiempo transcurrido: {tiempo}")
    if ev["reposicion"]:
        lineas.append(f"🔧 Reposición estimada: {ev['reposicion']} hrs")
    lineas.append(f"📍 {mapa}")
    return "\n".join(lineas)


def enviar(texto):
    ok = False
    if TELEGRAM_TOKEN and TELEGRAM_CHAT_ID:
        try:
            data = urllib.parse.urlencode({
                "chat_id": TELEGRAM_CHAT_ID, "text": texto,
                "disable_web_page_preview": "true"}).encode()
            urllib.request.urlopen(
                f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage", data, timeout=20)
            ok = True
        except Exception as e:
            log(f"ERROR Telegram: {e}")
    if SMTP_USER and SMTP_PASS and MAIL_TO:
        try:
            msg = EmailMessage()
            msg["Subject"] = "⚡ Alerta CGE: " + texto.splitlines()[0][:80]
            msg["From"], msg["To"] = SMTP_USER, MAIL_TO
            msg.set_content(texto)
            with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=ssl.create_default_context()) as s:
                s.login(SMTP_USER, SMTP_PASS)
                s.send_message(msg)
            ok = True
        except Exception as e:
            log(f"ERROR correo: {e}")
    if NOTIF_MAC and sys.platform == "darwin":
        t = texto.replace('"', "'").splitlines()
        os.system(f'osascript -e \'display notification "{" ".join(t[1:3])}" with title "{t[0]}"\'')
        ok = True
    if not ok:
        log("AVISO (sin canal configurado):\n" + texto)


def cargar_estado():
    if ESTADO.exists():
        try:
            return json.loads(ESTADO.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"eventos": {}, "ultimo_resumen": "", "errores_seguidos": 0}


def guardar_estado(est):
    ESTADO.write_text(json.dumps(est, ensure_ascii=False, indent=1), encoding="utf-8")


def resumen(locales, todos):
    lineas = [f"☀️ Resumen CGE {datetime.now():%d/%m/%Y %H:%M}"]
    if locales:
        for ev in sorted(locales, key=lambda e: -e["clientes"]):
            lineas.append(f"• {NOMBRES_TIPOS.get(ev['tipo'], ev['tipo'])}: {miles(ev['clientes'])} clientes, "
                          f"{ev['zona']}, reposición {ev['reposicion'] or 's/i'}")
    else:
        lineas.append("✅ Sin cortes en tus zonas vigiladas.")
    if INCLUIR_RESUMEN_NACIONAL:
        tot = sum(e["clientes"] for e in todos)
        lineas.append(f"\n🇨🇱 Total CGE país: {len(todos)} eventos, {miles(tot)} clientes")
    return "\n".join(lineas)


def respuesta_actualizacion(est, locales, todos):
    """Respuesta a «actualiza»: siempre informa, aunque no haya novedades."""
    lineas = []
    if locales is None:
        lineas.append(f"⚠️ {datetime.now():%H:%M} No pude leer el mapa de cortes de CGE. Intenta de nuevo en unos minutos.")
    else:
        lineas.append(f"✅ Actualizado {datetime.now():%d/%m %H:%M}")
        if not locales:
            lineas.append("Sin cortes en tus zonas.")
        for ev in sorted(locales, key=lambda e: -e["clientes"]):
            lineas.append(f"• {ev['zona']}: {NOMBRES_TIPOS.get(ev['tipo'], ev['tipo'])}, {miles(ev['clientes'])} clientes, "
                          f"reposición {ev['reposicion'] or 's/i'}")
        lineas.append(f"País: {len(todos)} cortes, {miles(sum(e['clientes'] for e in todos))} clientes")
    if PROGRAMADOS_ACTIVO:
        if est.get("programados_errores"):
            lineas.append("⚠️ No pude leer los cortes programados; se reintentará solo.")
        else:
            prog = sorted(est.get("programados", {}).values(), key=lambda c: c["inicio"])
            lineas.append(f"📅 Programados vigentes: {len(prog)}")
            for c in prog[:5]:
                lineas.append(f"• {datetime.fromisoformat(c['inicio']):%d/%m %H:%M} a "
                              f"{datetime.fromisoformat(c['termino']):%H:%M}, {c['sector'][:120]}")
            if len(prog) > 5:
                lineas.append(f"… y {len(prog) - 5} más")
    return "\n".join(lineas)


def main(a_pedido=False):
    """a_pedido=True: fuerza también los programados y responde con el resultado."""
    est = cargar_estado()
    # Independiente del mapa: si el KMZ falla, igual se revisan los programados.
    try:
        revisar_programados(est, forzar=a_pedido)
    except Exception as e:
        log(f"ERROR inesperado en cortes programados: {e}")
    try:
        kml, modificado = descargar_kml()
        todos = parsear(kml)
        est["errores_seguidos"] = 0
    except Exception as e:
        est["errores_seguidos"] = est.get("errores_seguidos", 0) + 1
        log(f"ERROR al descargar/leer KMZ ({est['errores_seguidos']}): {e}")
        if est["errores_seguidos"] == 6:   # ~1 hora fallando
            enviar(f"⚠️ Alertas CGE: no puedo leer el mapa hace ~1 hora.\n{e}")
        guardar_estado(est)
        if a_pedido:
            enviar(respuesta_actualizacion(est, None, None))
        return

    locales = []
    for ev in todos:
        if ev["tipo"] not in TIPOS:
            continue
        zona, dist = zona_de(ev)
        if zona:
            ev["zona"], ev["dist"] = zona, dist
            locales.append(ev)

    previos = est["eventos"]
    actuales = {ev["id"]: ev for ev in locales}

    for k, ev in actuales.items():
        ant = previos.get(k)
        if not ant:
            enviar(fmt_evento(ev, "⚡ NUEVO CORTE"))
            log(f"Nuevo: {ev['tipo']} {ev['clientes']} cli en {ev['zona']}")
            continue
        if ant["tipo"] != ev["tipo"]:
            enviar(fmt_evento(ev, f"🔄 Cambió de estado (antes: {NOMBRES_TIPOS.get(ant['tipo'], ant['tipo'])})"))
        elif AVISAR_CAMBIO_CLIENTES and ant["clientes"] and \
                abs(ev["clientes"] - ant["clientes"]) / ant["clientes"] > UMBRAL_CAMBIO_CLIENTES:
            enviar(fmt_evento(ev, f"📊 Cambió clientes afectados (antes: {ant['clientes']})"))
        elif AVISAR_CAMBIO_REPOSICION and ant["reposicion"] != ev["reposicion"] and ev["reposicion"]:
            enviar(fmt_evento(ev, f"🕒 Nueva hora de reposición (antes: {ant['reposicion'] or 's/i'})"))

    if AVISAR_NORMALIZADO:
        for k, ant in previos.items():
            if k not in actuales:
                enviar(f"✅ NORMALIZADO\n{NOMBRES_TIPOS.get(ant['tipo'], ant['tipo'])} — {ant['zona']}\n"
                       f"👥 Eran {miles(ant['clientes'])} clientes\n"
                       f"📍 https://maps.google.com/?q={ant['lat']},{ant['lon']}")
                log(f"Normalizado: {ant['tipo']} en {ant['zona']}")

    hoy = datetime.now().strftime("%Y-%m-%d")
    if RESUMEN_DIARIO_HORA is not None and datetime.now().hour >= RESUMEN_DIARIO_HORA \
            and est.get("ultimo_resumen") != hoy:
        enviar(resumen(locales, todos))
        est["ultimo_resumen"] = hoy

    est["eventos"] = actuales
    est["ultima_lectura"] = modificado
    guardar_estado(est)
    log(f"OK: {len(todos)} eventos país, {len(locales)} en zonas vigiladas")
    if a_pedido:
        enviar(respuesta_actualizacion(est, locales, todos))


if __name__ == "__main__":
    if "--prueba" in sys.argv:
        enviar("🧪 Prueba de Alertas CGE Talca: si ves esto, el canal funciona.")
    else:
        with open(CANDADO, "w") as _candado:
            fcntl.flock(_candado, fcntl.LOCK_EX)   # si hay otra lectura en curso, espera a que termine
            main(a_pedido="--actualizar" in sys.argv)
