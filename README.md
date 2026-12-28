# Alertas CGE

Aviso por **Telegram** cuando hay un corte de luz de **CGE** (Chile) cerca de los lugares que te importan,
con una pequeña **interfaz web** para dibujar tus zonas en un mapa.

![Interfaz web](docs/captura.png)

Lee cada 10 minutos el mapa público de afectaciones de CGE
(`https://mapa-afectaciones.grupocge.cl/afectaciones/mapa_cge.kmz`, el mismo que usa su Sucursal Virtual)
y te avisa cuando:

| Evento | Mensaje |
|---|---|
| Aparece un corte en una de tus zonas (falla, falla sin confirmar o programado) | ⚡ NUEVO CORTE |
| Una falla sin confirmar pasa a confirmada | 🔄 Cambió de estado |
| Los clientes afectados cambian más de un % (20 % por defecto) | 📊 Cambió clientes |
| Cambia la hora estimada de reposición | 🕒 Nueva hora |
| El corte desaparece del mapa | ✅ NORMALIZADO |
| Todos los días a la hora que elijas | ☀️ Resumen (tus zonas + total país) |
| El mapa de CGE no responde por ~1 hora | ⚠️ Aviso de error |

Funciona para cualquier zona con servicio CGE; los ejemplos usan Talca.

> Proyecto personal, sin relación con CGE. Depende de que CGE mantenga público ese archivo y su formato.

## Requisitos

- Un equipo que quede encendido: **Linux con systemd** (Ubuntu, Debian, Raspberry Pi OS…) o **macOS**.
- **Python 3.9 o superior** (viene en casi todos los sistemas). No hay que instalar librerías.
- Una cuenta de **Telegram**.

## Instalación

### 1. Crea tu bot de Telegram (2 minutos)
1. En Telegram abre **@BotFather**, envía `/newbot` y sigue los pasos. Copia el **token** que te entrega.
2. Abre tu bot nuevo y envíale cualquier mensaje (si no, el bot no puede escribirte).
3. Abre **@userinfobot**: te responde con tu **chat_id** (un número).

### 2. Descarga e instala
```bash
git clone https://github.com/feliperamirezcancino-ops/cge-bot.git
cd cge-bot
./instalar.sh
```
El instalador:
1. revisa que tengas Python 3.9+;
2. te pide el token y el chat_id y los guarda en `~/.config/cge-alertas/cge-alertas.env` (solo tu usuario puede leerlo; nunca dentro del proyecto);
3. crea `config_cge.json` con zonas de ejemplo;
4. te envía un **mensaje de prueba** por Telegram;
5. deja todo automático: la lectura cada 10 minutos y la interfaz web (systemd de usuario en Linux, launchd en macOS).

Al terminar te muestra la dirección de la web, por ejemplo `http://192.168.1.50:8090`.

> **Linux:** para que siga funcionando aunque no tengas la sesión abierta (por ejemplo, después de reiniciar),
> ejecuta una vez `sudo loginctl enable-linger $USER`. El instalador te avisa si hace falta.

### 3. Configura tus zonas
Abre la web y, en la pestaña **Zonas**:
- haz clic en el mapa para crear una zona, ponle nombre y ajusta el radio;
- arrastra el punto central para moverla;
- presiona **Guardar**. Se aplica en la siguiente lectura (máximo 10 minutos).

Si un corte cae dentro de varias zonas, el mensaje usa la de menor radio.
En **Ajustes** eliges qué tipos de corte avisan, los umbrales y la hora del resumen diario;
**Cortes** muestra lo que hay ahora en el mapa de CGE y **Registro**, el historial.

## Uso diario

| Quiero… | Cómo |
|---|---|
| Probar que llegan los mensajes | Botón **Enviar prueba** en la web, o `python3 cge_alertas.py --prueba` |
| Forzar una lectura ahora | Botón **Revisar ahora** |
| Forzar una lectura desde el teléfono | Escríbele **actualiza** a tu bot: lee el mapa y los cortes programados, y te responde siempre |
| Ver el registro | Pestaña **Registro**, o `tail -f cge_alertas.log` |
| Cambiar el token o el chat_id | Vuelve a ejecutar `./instalar.sh` |
| Usar otro puerto para la web | `CGE_WEB_PUERTO=8100 ./instalar.sh` |
| Actualizar a una versión nueva | `git pull` y luego `./instalar.sh` (conserva tus zonas y credenciales) |
| Desinstalar | `./instalar.sh --desinstalar` y borra la carpeta |

**Linux:** `systemctl --user status cge-alertas.timer cge-web.service cge-telegram.service`
**macOS:** `launchctl list | grep cgebot`

## Seguridad

La interfaz web **no tiene contraseña**: está pensada para usarse solo dentro de tu red local.
**No abras el puerto 8090 en tu router.** Si quieres verla desde fuera de casa, usa una VPN como Tailscale o WireGuard.

Aun sin contraseña, la web rechaza cambios enviados desde otros sitios web (pide una cabecera propia y
revisa el nombre del host), valida todo lo que se guarda y limita los mensajes de prueba a uno cada 30 segundos.

## Opcional: avisos por correo
Agrega estas líneas a `~/.config/cge-alertas/cge-alertas.env` (para Gmail usa una
[contraseña de aplicación](https://myaccount.google.com/apppasswords)):
```
CGE_SMTP_USER=tucorreo@gmail.com
CGE_SMTP_PASS=contraseña_de_aplicacion
CGE_MAIL_TO=destino@ejemplo.com
```

## Archivos

| Archivo | Qué es |
|---|---|
| `cge_alertas.py` | Lee el mapa de CGE, compara con la lectura anterior y envía los avisos |
| `web_cge.py`, `web/` | Interfaz web (Python estándar + [Leaflet](https://leafletjs.com) incluido, mapa © OpenStreetMap) |
| `config_cge.ejemplo.json` | Zonas y ajustes de ejemplo; tu copia `config_cge.json` no se sube a git |
| `instalar.sh`, `instalar/` | Instalador y plantillas de systemd / launchd |
| `telegram_cge.py` | Escucha «actualiza» en Telegram; solo obedece a tu `chat_id` |
| `cge_alertas.log`, `estado_cge.json` | Registro y estado de la última lectura (se crean solos) |

## Licencia
[MIT](LICENSE)
