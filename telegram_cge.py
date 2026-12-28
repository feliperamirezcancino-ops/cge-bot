#!/usr/bin/env python3
"""
Escucha los mensajes que le escribes al bot de Alertas CGE.
«actualiza» fuerza una lectura del mapa y de los cortes programados.
Solo obedece al chat configurado en CGE_TG_CHAT. No abre puertos: pregunta a Telegram.
Solo librería estándar.
"""
import json, re, subprocess, sys, time
import urllib.error, urllib.parse, urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
import cge_alertas as cge  # noqa: E402

ESPERA_MINIMA = 30        # segundos entre actualizaciones, para no sobrecargar a CGE
ANTIGUEDAD_MAXIMA = 300   # si el servicio estuvo apagado, no ejecuta pedidos viejos
AYUDA = "Escribe «actualiza» para leer ahora los cortes de CGE."
_ultima = [float("-inf")]


def leer_mensajes(offset):
    datos = {"timeout": 50, "allowed_updates": json.dumps(["message"])}
    if offset is not None:
        datos["offset"] = offset
    url = f"https://api.telegram.org/bot{cge.TELEGRAM_TOKEN}/getUpdates"
    with urllib.request.urlopen(url, urllib.parse.urlencode(datos).encode(), timeout=70) as r:
        return json.loads(r.read())["result"]


def es_actualiza(texto):
    t = re.sub(r"@\w+", "", cge._normalizar(texto))
    return re.sub(r"[^a-z ]", "", t).strip() in ("actualiza", "actualizar")


def actualizar():
    falta = ESPERA_MINIMA - (time.monotonic() - _ultima[0])
    if falta > 0:
        cge.enviar(f"⏳ Recién actualicé. Espera {int(falta) + 1} segundos y vuelve a intentar.")
        return
    cge.log("Actualización pedida por Telegram")
    try:
        # Proceso aparte: toma la configuración vigente y responde él mismo por Telegram.
        r = subprocess.run([sys.executable, str(BASE / "cge_alertas.py"), "--actualizar"],
                           cwd=BASE, stdout=subprocess.DEVNULL, timeout=240)
        fallo = r.returncode != 0
    except subprocess.TimeoutExpired:
        fallo = True
    _ultima[0] = time.monotonic()
    if fallo:
        cge.log("ERROR: falló la actualización pedida por Telegram")
        cge.enviar("⚠️ No pude completar la actualización. Intenta de nuevo en unos minutos.")


def atender(update):
    m = update.get("message") or {}
    if str(m.get("chat", {}).get("id")) != str(cge.TELEGRAM_CHAT_ID):
        return   # otro chat: se ignora sin responder
    if time.time() - m.get("date", 0) > ANTIGUEDAD_MAXIMA:
        return
    if es_actualiza(m.get("text", "")):
        actualizar()
    else:
        cge.enviar(AYUDA)


def main():
    if not (cge.TELEGRAM_TOKEN and cge.TELEGRAM_CHAT_ID):
        sys.exit("Falta configurar Telegram: ejecuta ./instalar.sh")
    offset, con_error = None, False
    while True:
        try:
            updates = leer_mensajes(offset)
            if con_error:
                cge.log("Telegram: vuelvo a recibir mensajes")
                con_error = False
        except Exception as e:
            if not con_error:   # se registra una vez, no en cada reintento
                detalle = "otro programa está leyendo los mensajes de este bot" \
                    if isinstance(e, urllib.error.HTTPError) and e.code == 409 else e
                cge.log(f"ERROR al recibir mensajes de Telegram: {detalle}")
                con_error = True
            time.sleep(30)
            continue
        for u in updates:
            offset = u["update_id"] + 1
            try:
                atender(u)
            except Exception as e:
                cge.log(f"ERROR al atender un mensaje de Telegram: {e}")


if __name__ == "__main__":
    main()
