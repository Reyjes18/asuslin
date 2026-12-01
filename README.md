<div align="center">

<img src="data/io.github.Reyjes18.Asuslin.svg" width="112" alt="Icono de Asuslin">

# Asuslin

**Centro de control para laptops ASUS en Linux**

Batería, ventilador, pantalla OLED, perfiles de color y el estado de todos tus dispositivos en una sola app nativa de GNOME.

![Licencia MIT](https://img.shields.io/badge/licencia-MIT-blue)
![GTK 4 + libadwaita](https://img.shields.io/badge/GTK_4-libadwaita-4a86cf)
![Python 3](https://img.shields.io/badge/Python-3-3776ab)
![Estado: beta](https://img.shields.io/badge/estado-beta-orange)
![Probado en: Fedora + GNOME](https://img.shields.io/badge/probado_en-Fedora_45_%2B_GNOME_51-yellow)

</div>

---

En Windows, las laptops ASUS traen una app para cuidar la batería, cambiar el modo del ventilador o revisar el equipo. En Linux esas opciones existen, pero están repartidas entre la terminal, archivos del sistema y varias herramientas. **Asuslin las junta en una interfaz sencilla y en español**, hecha con GTK 4 y libadwaita para que se vea como el resto de tu escritorio.

> [!WARNING]
> **Proyecto en fase beta, probado en un solo equipo.**
> Asuslin solo se ha probado en una **ASUS Zenbook 14 OLED (UM3402YA)** con **Fedora 45** y **GNOME 51**.
> En otros modelos de ASUS, otras distribuciones (Ubuntu, Arch…) u otros escritorios (KDE, XFCE…) **puede tener fallas**: opciones que no aparecen, datos incorrectos o funciones que no hacen nada.
> Úsalo bajo tu propio riesgo y, si algo falla, [repórtalo en un issue](https://github.com/Reyjes18/asuslin/issues).

## Capturas

| Sistema | Batería |
|---|---|
| ![Información del sistema](docs/screenshots/sistema.png) | ![Batería: salud, ciclos y límite de carga](docs/screenshots/bateria.png) |
| **Energía y ventilador** | **Pantalla y colores** |
| ![Modos de energía, ventilador y temperaturas](docs/screenshots/energia.png) | ![Protección OLED y ajustes de pantalla](docs/screenshots/pantalla.png) |
| **Modos de color** | |
| ![Panel detectado, gamas que cubre y modo de color manual](docs/screenshots/colores.png) | |

## Funciones

### 🖥️ Sistema
Modelo, versión de BIOS, procesador, gráficos (integrada y dedicada), RAM en uso, almacenamiento, pantallas (resolución, Hz y escala), distribución, kernel, escritorio y tiempo encendida.

### 🔋 Batería
- Nivel, estado, tiempo estimado y consumo en watts.
- **Salud de la batería**: capacidad actual frente a la original, con una calificación fácil de entender.
- **Ciclos de carga** y capacidad en Wh.
- **Límite de carga** de 60 %, 80 % o 100 % para alargar la vida de la batería.
- **Cargar al 100 % solo una vez**, útil antes de un viaje.

### ⚡ Energía y ventilador
- Modos **Silencioso**, **Equilibrado** y **Rendimiento**. En las laptops ASUS el firmware ajusta el ventilador según el modo.
- Perfil térmico que el firmware está aplicando en ese momento.
- **RPM del ventilador** en los modelos que las reportan (ROG y TUF, por ejemplo).
- Temperaturas en vivo del procesador, gráficos, disco, Wi-Fi y placa, con colores de alerta.
- Uso y frecuencia del procesador.

### 🎨 Pantalla y colores
- **Detecta tu pantalla**: lee el EDID del panel para saber el fabricante, el modelo, si es OLED y **qué gamas de color cubre** (sRGB, DCI-P3, Adobe RGB).
- **Modos de color**, al estilo de las apps de los fabricantes:
  - **Normal**: los colores de siempre, con toda la gama de la pantalla (el predeterminado de GNOME).
  - **Vívido**: más contraste y colores con más fuerza, con 5 niveles.
  - **Preciso (sRGB)**: colores exactos, como en otras pantallas; ideal para fotos y diseño. Solo aparece en pantallas de gama amplia (como los OLED).
  - **Cuidado de la vista**: menos luz azul, con 5 niveles.
  - **Manual**: temperatura de color de 5000 K a 9300 K y ganancia de **rojo, verde y azul**.
- **Cuidado OLED** (incluye una extensión de GNOME):
  - **Pixel Shift**: mueve la imagen unos píxeles cada cierto tiempo para evitar el quemado, con intervalo y distancia ajustables.
  - **Pixel Refresh**: si no usas la laptop (30 s a 5 min), muestra una pantalla negra con una franja tenue para que los píxeles descansen. Se quita al mover el mouse o tocar una tecla, no interrumpe videos ni juegos en pantalla completa y tiene un botón para probarlo.
- Tema oscuro y tiempo para apagar la pantalla, dos ajustes clave para cuidar un OLED.

> [!CAUTION]
> **Advertencias del cuidado OLED**
> - **Reduce el riesgo de quemado, pero no lo elimina.** Nada por software puede garantizar que un OLED no se queme. Si dejas la misma imagen fija con brillo alto durante horas, el desgaste puede aparecer de todos modos.
> - **El Pixel Refresh de Asuslin no es el del fabricante.** Las apps de los fabricantes en Windows pueden pedirle al panel un ciclo interno de compensación. En Linux no hay forma conocida de hacerlo, así que Asuslin solo apaga los píxeles con una pantalla negra para que descansen.
> - **Pixel Shift mueve toda la imagen hasta 8 px.** En los bordes puede cortarse una franja muy delgada de la pantalla y quedar una línea negra del otro lado. Si te molesta, baja la distancia o apágalo.
> - **Solo funciona en GNOME** (extensión de GNOME Shell) y hay que **cerrar sesión y volver a entrar** después de instalar o actualizar. En la pantalla de bloqueo y en el inicio de sesión no está activo.
> - **El Pixel Refresh no aparece si la ventana activa está en pantalla completa**, para no cortar videos ni juegos. Mientras ves un video en pantalla completa, esa protección no actúa.
> - **No sustituye a los ajustes del sistema**: usa tema oscuro, brillo moderado, ocultar la barra o el dock si puedes y deja que la pantalla se apague sola.
- **Luz nocturna** con control de calidez.

### 🔌 Dispositivos
Revisa de un vistazo si funcionan la pantalla, el teclado (con control de su luz), el touchpad, las bocinas, el micrófono, la cámara, el Wi-Fi, el Bluetooth, el lector de huellas, la batería, el cargador y el disco. También muestra lo que tienes conectado por USB.

## Instalación

### 1. Dependencias

| Distribución | Comando |
|---|---|
| Fedora | `sudo dnf install python3-gobject gtk4 libadwaita` |
| Ubuntu 24.04+ / Debian 13+ | `sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1` |
| Arch / Manjaro | `sudo pacman -S python-gobject gtk4 libadwaita` |
| openSUSE Tumbleweed | `sudo zypper install python3-gobject-Gdk typelib-1_0-Adw-1` |

### 2. Asuslin

> [!CAUTION]
> Asuslin cambia ajustes reales de tu equipo: el límite de carga de la batería, el modo de energía y el perfil de color de la pantalla. Si los colores se ven raros, entra a **Pantalla y colores → Restablecer** o ejecuta `./uninstall.sh`, que regresa la pantalla a su perfil de fábrica.

```bash
git clone https://github.com/Reyjes18/asuslin.git
cd asuslin
./install.sh
```

Después búscalo como **Asuslin** en tus aplicaciones o ejecuta `asuslin` en la terminal. Si usas GNOME, **cierra sesión y vuelve a entrar** una vez para activar la protección OLED.

No necesita `sudo`: todo se instala en tu carpeta personal (`~/.local`).

### Desinstalar

```bash
./uninstall.sh
```

## Compatibilidad

Asuslin detecta qué puede hacer tu laptop y desactiva o explica lo que no está disponible.

| Función | Qué usa por dentro | Notas |
|---|---|---|
| Límite de carga | driver `asus-wmi` del kernel + un servicio pequeño de systemd | Pide tu contraseña al cambiarlo; se mantiene al reiniciar y al despertar. No necesita `asusctl` |
| Modos de energía | `power-profiles-daemon` / `tuned-ppd`, o `platform_profile` del kernel | Es lo mismo que usa el menú rápido de GNOME |
| RPM del ventilador | sensores `hwmon` del kernel | Solo en modelos que las reportan (ROG, TUF…); los Zenbook no |
| Temperaturas | sensores `hwmon` | AMD e Intel |
| Modos de color | EDID del panel + LittleCMS + `colord` + modo de color de mutter | GNOME reciente con modos de color en mutter (probado en GNOME 51) |
| Pixel Shift / Pixel Refresh, tema, luz nocturna | GNOME Shell 46 o más nuevo | En otros escritorios estas opciones aparecen desactivadas |
| Luz del teclado | UPower | |
| Lector de huellas | `fprintd` | |
| Audio, Wi-Fi, Bluetooth | PipeWire/PulseAudio (`pactl`), NetworkManager, `rfkill` | |

**Probado únicamente en:** ASUS Zenbook 14 OLED (UM3402YA) · Fedora 45 · GNOME 51.

> [!IMPORTANT]
> El resto de la tabla dice lo que *debería* funcionar según cómo está hecho el código, **no lo que se ha comprobado**. En cualquier otra combinación de laptop, distribución o escritorio pueden aparecer fallas.
Si lo pruebas en otro modelo (Vivobook, ROG, TUF, ProArt…), [abre un issue](https://github.com/Reyjes18/asuslin/issues) contando cómo te fue. ¡Ayuda mucho!

## Cómo funciona

- **Es un solo archivo de Python** (`asuslin.py`) con GTK 4 y libadwaita. No corre nada en segundo plano; lo único que instala en el sistema es el servicio `asuslin-charge-limit`, que aplica tu límite de carga al encender y al despertar, la primera vez que lo cambias.
- **No necesita root.** Se comunica por D-Bus con servicios estándar de Linux (UPower, power-profiles, colord, fprintd) y lee la información de `/sys`. Solo pide contraseña al cambiar el límite de carga. **No necesita `asusctl`**; si lo tienes instalado, su servicio `asusd` también controla el límite y puede cambiarlo.
- **Modos de color** (`asuslin_color.py`): en GNOME 51 el color de la pantalla se controla en dos partes, y Asuslin usa las dos:
  - **La gama** la decide el *modo de color* del monitor en mutter: `default` usa toda la gama del panel y `sdr-native` convierte a sRGB exacto con los primarios del EDID. Asuslin lo cambia por D-Bus (`org.gnome.Mutter.DisplayConfig`) sin tocar la resolución, la escala ni los Hz.
  - **El tono y el contraste** salen de la curva de calibración (VCGT) del perfil ICC asignado en `colord`. Mutter la carga en la tabla `GAMMA_LUT` de la tarjeta de video. Asuslin genera ese perfil con LittleCMS: ganancias R/G/B en luz lineal para la temperatura y una curva S para el modo Vívido. Al elegir *Normal* o *Restablecer*, vuelve el perfil original que GNOME creó para tu pantalla.
  - Mutter 51 ignora la matriz de colores del perfil ICC, así que **no se puede imitar DCI-P3 ni Adobe RGB**. Por eso Asuslin solo ofrece lo que GNOME de verdad aplica.
- El cuidado OLED es una extensión pequeña de GNOME Shell (`extension/`). El Pixel Refresh usa el monitor de inactividad de mutter. La extensión lee su configuración de `~/.config/oled-pixel-shift.json` y aplica los cambios al instante.

## Ideas para el futuro

- [ ] Control de iluminación RGB (Aura) en ROG y TUF
- [ ] Cambio de modo de GPU (integrada/híbrida/dedicada) con `supergfxctl`
- [ ] Curvas de ventilador personalizadas en los modelos que las soportan
- [ ] Traducción al inglés
- [ ] Paquete Flatpak / RPM

¿Quieres ayudar? Los pull requests y los issues son bienvenidos.

## English

> **Beta — only tested on an ASUS Zenbook 14 OLED (UM3402YA) with Fedora 45 and GNOME 51.** Other models, distros or desktops may have bugs. Use at your own risk and please report issues.

**Asuslin** is a GTK 4 / libadwaita control center for ASUS laptops on Linux (UI in Spanish for now). It shows battery health and charge cycles, sets the charge limit, switches power/fan profiles, shows temperatures and fan RPM, adds OLED care for GNOME (pixel shift and an idle pixel-refresh screen — it lowers the risk of burn-in but cannot prevent it, and it is not the manufacturer's hardware panel refresh), reads the panel's EDID and offers color modes (Normal, Vivid, accurate sRGB on wide-gamut panels, Eye care, Manual temperature + RGB gains) using mutter's monitor color mode plus generated ICC VCGT curves and checks the status of every device. Install it with `./install.sh` (no root needed). It does not need asusctl: the charge limit is written to the kernel's asus-wmi driver and re-applied at boot and resume by a tiny systemd service.

## Licencia

[MIT](LICENSE) © 2026 Reyjes18

> Asuslin es un proyecto independiente de la comunidad. **No tiene relación con ASUSTeK Computer Inc.** ni está respaldado por ella. «ASUS», «Zenbook», «Vivobook», «ROG» y «TUF» son marcas de sus respectivos dueños y aquí solo se usan para indicar compatibilidad.
