#!/usr/bin/env bash
# Instalador de Alertas CGE (Linux con systemd o macOS).
#   ./instalar.sh               instala o actualiza
#   ./instalar.sh --desinstalar quita los servicios (no borra la carpeta ni tus datos)
# Variable opcional: CGE_WEB_PUERTO (por defecto 8090).
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PUERTO="${CGE_WEB_PUERTO:-8090}"
ENV_DIR="$HOME/.config/cge-alertas"
ENV_FILE="$ENV_DIR/cge-alertas.env"
SO="$(uname -s)"

verde() { printf '\033[32m%s\033[0m\n' "$*"; }
rojo()  { printf '\033[31m%s\033[0m\n' "$*" >&2; }
paso()  { printf '\n\033[1m%s\033[0m\n' "$*"; }

plantilla() {  # plantilla <origen> <destino>
  sed -e "s|__DIR__|$DIR|g" -e "s|__PYTHON__|$PYTHON|g" -e "s|__PUERTO__|$PUERTO|g" "$1" > "$2"
}

# ------------------------------------------------------------ desinstalar
if [[ "${1:-}" == "--desinstalar" ]]; then
  if [[ "$SO" == "Linux" ]]; then
    systemctl --user disable --now cge-alertas.timer cge-web.service cge-telegram.service 2>/dev/null || true
    rm -f "$HOME/.config/systemd/user/"{cge-alertas.service,cge-alertas.timer,cge-web.service,cge-telegram.service}
    systemctl --user daemon-reload
  elif [[ "$SO" == "Darwin" ]]; then
    for p in cl.cgebot.alertas cl.cgebot.web cl.cgebot.telegram; do
      launchctl unload "$HOME/Library/LaunchAgents/$p.plist" 2>/dev/null || true
      rm -f "$HOME/Library/LaunchAgents/$p.plist"
    done
  fi
  verde "Servicios desinstalados. Tus credenciales siguen en $ENV_FILE (bórralo si ya no lo usas)."
  exit 0
fi

# ------------------------------------------------------------ requisitos
paso "1/5 Revisando requisitos"
PYTHON="$(command -v python3 || true)"
if [[ -z "$PYTHON" ]]; then rojo "No encontré python3. Instálalo (3.9 o superior) y vuelve a ejecutar."; exit 1; fi
if ! "$PYTHON" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)'; then
  rojo "Se necesita Python 3.9 o superior (tienes $("$PYTHON" -V))."; exit 1
fi
if [[ "$SO" != "Linux" && "$SO" != "Darwin" ]]; then rojo "Sistema no soportado: $SO"; exit 1; fi
if [[ "$SO" == "Linux" ]] && ! command -v systemctl >/dev/null; then
  rojo "Este instalador necesita systemd. Puedes programar cge_alertas.py con cron cada 10 minutos."; exit 1
fi
verde "Python $("$PYTHON" -c 'import platform; print(platform.python_version())') en $SO — ok"

# ------------------------------------------------------------ credenciales
paso "2/5 Telegram"
pedir=1
if [[ -f "$ENV_FILE" ]]; then
  read -r -p "Ya existe $ENV_FILE. ¿Mantener esas credenciales? [S/n] " r
  [[ "$r" == [nN]* ]] || pedir=0
fi
if [[ $pedir == 1 ]]; then
  echo "Si aún no tienes bot: en Telegram abre @BotFather → /newbot y copia el token."
  echo "Luego escríbele cualquier cosa a tu bot y pide tu número en @userinfobot."
  read -r -s -p "Token del bot: " TOKEN; echo
  read -r -p "Tu chat_id: " CHAT
  if [[ -z "$TOKEN" || -z "$CHAT" ]]; then rojo "Faltan datos."; exit 1; fi
  mkdir -p "$ENV_DIR"; chmod 700 "$ENV_DIR"
  ( umask 077; printf 'CGE_TG_TOKEN=%s\nCGE_TG_CHAT=%s\n' "$TOKEN" "$CHAT" > "$ENV_FILE" )
  verde "Guardado en $ENV_FILE (solo tu usuario puede leerlo)."
fi

# ------------------------------------------------------------ zonas
paso "3/5 Zonas"
if [[ ! -f "$DIR/config_cge.json" ]]; then
  cp "$DIR/config_cge.ejemplo.json" "$DIR/config_cge.json"
  verde "Creé config_cge.json con zonas de ejemplo (Talca). Cámbialas después desde la web."
else
  verde "Uso tu config_cge.json existente."
fi

# ------------------------------------------------------------ prueba
paso "4/5 Mensaje de prueba"
antes=0; [[ -f "$DIR/cge_alertas.log" ]] && antes=$(wc -c < "$DIR/cge_alertas.log" | tr -d " ")
(cd "$DIR" && "$PYTHON" cge_alertas.py --prueba >/dev/null)
if [[ -f "$DIR/cge_alertas.log" ]] && tail -c +"$((antes + 1))" "$DIR/cge_alertas.log" | grep -q "ERROR\|AVISO"; then
  rojo "Telegram rechazó el mensaje. Revisa el token y el chat_id (vuelve a ejecutar ./instalar.sh)."
  tail -c +"$((antes + 1))" "$DIR/cge_alertas.log" >&2
  exit 1
fi
verde "Enviado. Deberías ver «🧪 Prueba de Alertas CGE» en Telegram."

# ------------------------------------------------------------ servicios
paso "5/5 Dejándolo automático"
if [[ "$SO" == "Linux" ]]; then
  UD="$HOME/.config/systemd/user"; mkdir -p "$UD"
  for f in cge-alertas.service cge-alertas.timer cge-web.service cge-telegram.service; do plantilla "$DIR/instalar/linux/$f" "$UD/$f"; done
  systemctl --user daemon-reload
  systemctl --user enable --now cge-alertas.timer cge-web.service cge-telegram.service
  systemctl --user restart cge-web.service cge-telegram.service
  verde "Lectura cada 10 minutos y web activadas (systemd de usuario)."
  if [[ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null)" != "yes" ]]; then
    echo "Para que siga funcionando sin sesión iniciada (p. ej. tras reiniciar), ejecuta una vez:"
    echo "    sudo loginctl enable-linger $USER"
  fi
  IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
else
  LA="$HOME/Library/LaunchAgents"; mkdir -p "$LA"
  for p in cl.cgebot.alertas cl.cgebot.web cl.cgebot.telegram; do
    plantilla "$DIR/instalar/macos/$p.plist" "$LA/$p.plist"
    launchctl unload "$LA/$p.plist" 2>/dev/null || true
    launchctl load "$LA/$p.plist"
  done
  verde "Lectura cada 10 minutos y web activadas (launchd)."
  IP="$(ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || true)"
fi

echo
verde "Listo. Abre la interfaz en:"
echo "    http://localhost:$PUERTO        (en este equipo)"
[[ -n "${IP:-}" ]] && echo "    http://$IP:$PUERTO   (desde otros equipos de tu red)"
echo "La web no tiene contraseña: no abras el puerto $PUERTO en tu router."
