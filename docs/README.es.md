# MX Creative Console para Omarchy (`hugorc.mxconsole`)

> 🇪🇸 Español · 🇬🇧 [English Documentation](../README.md)

![MX Creative Console para Omarchy](../preview.png)

Soporte nativo para Linux y [Omarchy](https://omarchy.org) de la **Logitech MX Creative Console** — tanto el **Keypad USB-C** (9 teclas LCD + P1/P2) como el **Dialpad inalámbrico** (dial suave, rodillo con clics y 4 botones redondos).

Diseñado para igualar **Logi Options+** en Linux y superarlo con funciones exclusivas de Omarchy: sincronización en vivo con el tema, widgets LCD en tiempo real, **Actions Ring 2.0** con submenús, embrague **Hold-and-Turn**, **19 perfiles listos para usar** (incluyendo **9 pestañas inteligentes de navegador**), un **editor visual Studio completo** en la barra de Omarchy e **idioma automático Español / Inglés**.

Daemon de usuario en Python puro (solo librería estándar) + plugin nativo Quickshell QML. Sin daemon como root, sin Electron y sin compilación C++.

---

## Qué hace esta app

### Hardware y motor de entrada
* **Keypad + Dialpad completos**: Keypad USB-C (`046d:c354`, carga JPEG en LCD por `hidraw` + botones y P1/P2) y Dialpad por Bluetooth LE o Logi Bolt (`evdev` con captura exclusiva `EVIOCGRAB` para que el scroll no se duplique).
* **Teclado y rueda virtuales en `/dev/uinput` (Python puro)**:
  * Envía *keycodes* reales de Linux según tu distribución activa en Hyprland (detección automática `es`/`us`), evitando fallos de `wtype` en apps WebKitGTK/Tauri como RapidRAW.
  * Emite scroll suave de alta resolución y recoloca automáticamente el cursor fuera de la barra lateral de pestañas en navegadores al hacer scroll.
* **Brillo LCD por HID++ 4.5 y atenuado automático**: deslizador de brillo real (`0–100%`) con apagado/atenuado automático al bloquear la sesión.
* **Batería BLE del Dialpad**: porcentaje de batería en vivo en el panel de la barra y en `mxcc status`.
* **Aceleración por velocidad (`accel`)**: giros lentos precisos y giros rápidos acelerados en líneas de tiempo o lectura larga.
* **Recuperación automática tras suspensión**: detecta la suspensión comparando `CLOCK_BOOTTIME` y `CLOCK_MONOTONIC`, reconecta el USB del Keypad y repinta las 9 teclas LCD automáticamente al despertar.

### Paridad con Logi Options+ y funciones exclusivas de Omarchy
* **Cambio automático por ventana y por pestaña inteligente**: escucha `activewindow`, `activewindowv2` y `windowtitlev2` en Hyprland, de modo que al cambiar de app — o cambiar de pestaña/navegar dentro de SPAs como X, Gemini, YouTube o WordPress — la consola cambia al instante.
* **Actions Ring 2.0 (`ring` + submenús anidados)**: menú radial nativo en Quickshell junto al cursor, con sub-anillos y controlable con ratón, teclado o **a una mano desde el Dialpad**.
* **Embrague *Hold-and-Turn* (`hold_dial`)**: mantén pulsado un botón del Dialpad mientras giras el dial grande para pasar temporalmente a otra capa (por ejemplo, Zoom) y volver a Scroll al soltar.
* **Teclas Multi-Toggle (`cycle`)**: alterna entre 2 y 8 estados secuenciales en una misma tecla LCD con etiqueta, icono, color y puntos de estado en vivo.
* **Widgets LCD en tiempo real (`widget`)**: medidores dibujados directamente en las pantallas de `118×118`:
  * `dial_mode` (modo activo del dial)
  * `volume` (barra de volumen PipeWire en vivo + silencio)
  * `brightness` (nivel de brillo LCD)
  * `pomodoro` (temporizador de enfoque 25:00 interactivo)
  * `system` (monitor CPU y RAM en vivo desde `/proc`)
  * `clock` (hora y fecha localizada)
  * `superwhisper` (estado en vivo y activación de dictado por voz)
* **Tema de Omarchy en vivo e iconos reales de apps (`app:<nombre>`)**:
  * Lee `~/.local/state/omarchy/current/theme/colors.toml` y repinta el LCD automáticamente al cambiar de tema en Omarchy (hook `theme-set.d`).
  * Extrae iconos a todo color de `/usr/share/icons` y archivos `.desktop` (`app:firefox`, `app:kdenlive`, etc.) y admite PNG/SVG propios en `~/.config/mxconsole/icons/`.
* **Smart Actions (`macro`)**, **pulsación larga (`long_press`)**, **múltiples páginas (`pages`, hasta 15)** y **carpetas anidadas (`folders`)**.
* **Editor visual Studio en la barra de Omarchy (`BarWidget.qml`)**:
  * Vista previa 3×3 interactiva (clic para ejecutar, clic derecho para editar), intercambio de teclas en 2 clics (`Mover`), `+ Pág.` / `- Pág.` / `+ Carpeta`.
  * **Catálogo guiado de acciones** y **grabadora interactiva de atajos** (`Grabar`).
  * Edición completa de teclas, botones del Dialpad, modos del Dial, Rodillo y gajos del Actions Ring.
  * **Backups en 1 clic** en formato `.tar.gz` (perfiles + iconos personalizados).
* **Bilingüe en vivo (Español e Inglés — `auto` / `es` / `en`)**:
  * Tanto el plugin QML (`i18n/es.json`, `i18n/en.json`) como el daemon y las etiquetas del LCD físico siguen automáticamente el idioma de Omarchy (*Setup → Region → Language*) sin reiniciar.
  * Puedes forzar el idioma en cualquier momento con `mxcc lang en`, `mxcc lang es` o `mxcc lang auto`.

---

## Perfiles incluidos (20 en total)

### Escritorio y aplicaciones nativas (11)
| ID | Aplicación | Destacado |
|---|---|---|
| `default` | **Escritorio** *(por defecto)* | 4 páginas (Media y Apps, Ventanas, Capturas, Widgets y Voz), carpeta `Estudio` con iconos reales, 5 modos de dial (Scroll, Volumen, Escritorios, Pestañas, Brillo), Actions Ring con submenús |
| `rapidraw` | **RapidRAW** | 2 páginas (Edición, Deslizadores y Vista), Speed Edit + navegación de deslizadores, modos de dial Zoom / Ajuste / Volumen |
| `greycard` | **Greycard** | 3 páginas (Edición, Selección/Estrellas, Música), Recorte, Máscaras/Radial, Efectos/Película, Antes/Después, modos Zoom / Pincel / Fotos / Volumen |
| `digikam` | **digiKam** | 2 páginas (Selección por estrellas y banderas, Revelado y herramientas), 4 modos de dial |
| `darktable` | **Darktable / Ansel** | 3 páginas (Mesa Luz, Cuarto Oscuro, Máscaras y Vista), 5 modos de dial |
| `rawtherapee` | **RawTherapee / ART** | 2 páginas (Revelado, Paneles y Vista), 4 modos de dial |
| `gimp` | **GIMP** | 2 páginas (Herramientas, Capas y Lienzo), modos Pincel / Zoom / Opacidad |
| `kdenlive` | **Kdenlive** | 2 páginas (Timeline, Reproducción y Render), modos Frame / Timeline / Volumen |
| `omaview` | **Omaview** | Visor de fotos: Anterior/Siguiente, Ajustar, 100%, Girar, Pantalla completa |
| `obsidian` | **Obsidian** | 2 páginas (Notas + `Ajustar` / Canvas `Ajust. Lienzo`, Zoom y Lienzo), Hold-and-Turn Zoom |
| `firefox` | **Navegador** *(Firefox / Zen / Chromium / Chrome / Brave)* | 2 páginas (Navegación, Pestañas y Zoom), scroll suave que evita barras laterales + Hold-and-Turn Zoom |

### Pestañas inteligentes de navegador (9)
Se activan automáticamente dentro del navegador según el título de la pestaña activa (sin interferir nunca con otras apps):

| ID | Páginas web | Destacado |
|---|---|---|
| `x-social` | **X (Twitter)** | 2 páginas (Feed y Hilos, Vídeo y Nav.): rodillo tuit a tuit (`j`/`k`), **Ver Tuit (`Enter`)** para leer comentarios con el dial, **Volver (`Alt+←`)**, **Abrir Media (`o`)**, **Play/Pausa** por MPRIS sin mover el scroll, **Silenciar Pestaña (`Ctrl+M`)** |
| `gemini-ai` | **Google Gemini, ChatGPT, Claude, Perplexity** | Nuevo Chat, Buscar, widget en vivo **`Dictar` (Superwhisper)** + botón en Dialpad, Cap. OCR, macro Pegar+Enviar, plantillas Resumir/Mejorar |
| `wordpress-web` | **WordPress (`wp-admin` / Gutenberg)** | Guardar, Comandos (`Ctrl+K`), Duplicar/Borrar Bloque, Ajustes, Código/Visual y widget Dictar |
| `google-photos` | **Google Fotos, Lightroom Web, Flickr** | Navegar fotos, Editar (`e`), Favorito (`f`), Info EXIF (`i`), Zoom, Descargar |
| `github-web` | **GitHub / GitLab** | Comandos (`Ctrl+K`), Buscar (`/`), Ir a Archivo (`t`), macros `g→c/i/p/a/n`, Blame (`b`) |
| `gmail-web` | **Gmail / Proton Mail** | Redactar (`c`), Responder (`r`), Resp. Todos (`a`), Archivar (`e`), Borrar, Destacar (`s`), No leído, Dictar, rodillo entre hilos (`j`/`k`) |
| `music-web` | **YouTube Music, Spotify Web, SoundCloud** | Play/Pausa en vivo, widget Volumen %, cambiar salida de audio, Buscar, Aleatorio, Repetir, Cola |
| `youtube` | **YouTube** | Play/Pausa (`k`), -10s/+10s (`j`/`l`), Modo Cine (`t`), Pantalla completa (`f`), Subtítulos (`c`), Velocidad -/+ |
| `webapp-design` | **Figma, Photopea, Excalidraw, Canva** | Deshacer/Rehacer, herramientas, Zoom Fit / 100%, Hold-and-Turn Zoom |

---

## Instalación rápida

```bash
omarchy pkg add python imagemagick wtype
git clone https://github.com/HugoRC/mxconsole.git
cd mxconsole
./install.sh
sudo ./enable-device-access.sh
systemctl --user restart mxconsole
omarchy plugin enable hugorc.mxconsole --section right
```

Para emparejar el **Dialpad** inalámbrico, mantén pulsado el botón Easy-Switch trasero 3 segundos, vincúlalo por Bluetooth en Omarchy y comprueba con `mxcc status`.

---

## Comandos principales (`mxcc`)

```bash
mxcc status              # estado completo (hardware, perfil, página, dial, brillo, batería, idioma)
mxcc profiles            # lista todos los perfiles
mxcc set <id|auto>       # fija un perfil o vuelve al modo automático
mxcc lang [auto|es|en]   # consulta o cambia el idioma en vivo (auto sigue a Omarchy)
mxcc page next           # cambia de página LCD
mxcc dial next           # cambia el modo del dial
mxcc brightness 75       # ajusta el brillo del LCD (0..100, up, down, cycle)
mxcc ring toggle         # abre o cierra el Actions Ring 2.0
mxcc export              # guarda un backup .tar.gz con tus perfiles e iconos
mxcc import <pack.tar.gz># restaura un backup .tar.gz
mxcc reload              # recarga perfiles, tema e idioma sin reiniciar
```

## Desinstalación

```bash
omarchy plugin disable hugorc.mxconsole
omarchy plugin remove hugorc.mxconsole --yes
systemctl --user disable --now mxconsole.service
rm -rf ~/.local/lib/mxconsole ~/.local/bin/mxconsole-daemon ~/.local/bin/mxcc \
       ~/.config/systemd/user/mxconsole.service \
       ~/.config/omarchy/hooks/theme-set.d/mxconsole \
       ~/.config/omarchy/plugins/hugorc.mxconsole
sudo rm -f /etc/udev/rules.d/70-mxconsole.rules
systemctl --user daemon-reload
```

*(Tus perfiles propios y backups en `~/.config/mxconsole/` se conservan salvo que borres esa carpeta manualmente.)*

## Pruebas y validación

```bash
./tests/run
omarchy plugin validate ~/.config/omarchy/plugins/hugorc.mxconsole
omarchy agent look plugin ~/.config/omarchy/plugins/hugorc.mxconsole
```

## Licencia

[MIT](../LICENSE)
