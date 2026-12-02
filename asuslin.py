#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Asuslin — centro de control para laptops ASUS en Linux (GTK4 + libadwaita)."""

import glob
import json
import os
import platform
import re
import shutil
import subprocess
import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
try:
    import asuslin_color as AC  # noqa: E402
except ImportError:
    AC = None
import asuslin_audio as AU  # noqa: E402

APP_ID = "io.github.Reyjes18.Asuslin"
VERSION = "0.1.0"
REPO_URL = "https://github.com/Reyjes18/asuslin"
OLED_EXTS = ("oled-pixel-shift@asuslin", "oled-pixel-shift@local")
OLED_CFG = os.path.join(GLib.get_user_config_dir(), "oled-pixel-shift.json")
REFRESH_MS = 2000

# ── Límite de carga sin asusctl ──
# Asuslin escribe el límite en el driver asus-wmi del kernel y deja un servicio
# de systemd que lo vuelve a aplicar al encender y al despertar. Todo lo que
# necesita root se hace en un solo pkexec.
CHARGE_HELPER = "/usr/local/libexec/asuslin-charge-limit"
CHARGE_CONF = "/etc/asuslin/charge-limit"
CHARGE_HELPER_SH = r"""#!/bin/sh
# Instalado por Asuslin: aplica el límite de carga de la batería.
CONF=/etc/asuslin/charge-limit
apply() {
    for f in /sys/class/power_supply/*/charge_control_end_threshold; do
        [ -w "$f" ] && echo "$1" > "$f"
    done
}
saved() { cat "$CONF" 2>/dev/null || echo 100; }
case "$1" in
    boot) apply "$(saved)" ;;
    oneshot)
        # Carga al 100 % y regresa al límite cuando se llena o se desconecta el cargador.
        apply 100
        i=0
        while [ $i -lt 720 ]; do
            sleep 60; i=$((i + 1))
            ac=0; full=0
            for d in /sys/class/power_supply/*; do
                case "$(cat "$d/type" 2>/dev/null)" in
                    Mains|USB) [ "$(cat "$d/online" 2>/dev/null)" = 1 ] && ac=1 ;;
                    Battery)
                        [ -e "$d/charge_control_end_threshold" ] || continue
                        [ "$(cat "$d/status")" = Full ] && full=1
                        [ "$(cat "$d/capacity")" -ge 100 ] && full=1 ;;
                esac
            done
            [ $ac = 0 ] || [ $full = 1 ] && break
        done
        apply "$(saved)" ;;
esac
"""
CHARGE_UNIT = f"""[Unit]
Description=Asuslin: límite de carga de la batería
After=multi-user.target suspend.target hibernate.target hybrid-sleep.target suspend-then-hibernate.target

[Service]
Type=oneshot
ExecStart=/bin/sh {CHARGE_HELPER} boot

[Install]
WantedBy=multi-user.target suspend.target hibernate.target hybrid-sleep.target suspend-then-hibernate.target
"""
# Se ejecuta como root: $1 = acción (limit|oneshot), $2 = porcentaje, $3 = helper, $4 = unidad
CHARGE_ROOT_SH = f"""set -e
mkdir -p /etc/asuslin /usr/local/libexec
printf '%s' "$3" > {CHARGE_HELPER}
chmod 755 {CHARGE_HELPER}
printf '%s' "$4" > /etc/systemd/system/asuslin-charge-limit.service
systemctl daemon-reload
systemctl enable -q asuslin-charge-limit.service
systemctl stop asuslin-oneshot.service 2>/dev/null || true
case "$1" in
    limit)
        case "$2" in ''|*[!0-9]*) exit 2 ;; esac
        [ "$2" -ge 20 ] && [ "$2" -le 100 ] || exit 2
        echo "$2" > {CHARGE_CONF}
        /bin/sh {CHARGE_HELPER} boot ;;
    oneshot)
        systemd-run -q --collect --unit=asuslin-oneshot /bin/sh {CHARGE_HELPER} oneshot ;;
esac
"""


def charge_root(action, value=""):
    return ["pkexec", "/bin/sh", "-c", CHARGE_ROOT_SH, "sh", action, str(value), CHARGE_HELPER_SH, CHARGE_UNIT]

CSS = """
.pill { border-radius: 999px; padding: 2px 10px; font-weight: bold; font-size: 0.85em; }
.pill.ok   { background: alpha(@success_color, 0.15); color: @success_color; }
.pill.warn { background: alpha(@warning_color, 0.18); color: @warning_color; }
.pill.bad  { background: alpha(@error_color, 0.15);   color: @error_color; }
.pill.off  { background: alpha(@view_fg_color, 0.08); color: alpha(@view_fg_color, 0.6); }
.hero-number { font-size: 3em; font-weight: 800; }
"""


# ───────────────────────── utilidades ─────────────────────────

def rd(path, default=None):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return default


def rd_int(path, default=None):
    try:
        return int(rd(path))
    except (TypeError, ValueError):
        return default


def run(argv, timeout=3):
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def run_async(argv, cb=None):
    """Ejecuta un comando sin congelar la ventana. cb(ok, salida)."""
    try:
        proc = Gio.Subprocess.new(argv, Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_MERGE)
    except GLib.Error as e:
        if cb:
            cb(False, e.message)
        return

    def done(p, res):
        try:
            _, out, _ = p.communicate_utf8_finish(res)
        except GLib.Error as e:
            out = e.message
        if cb:
            cb(p.get_successful(), (out or "").strip())

    proc.communicate_utf8_async(None, None, done)


SYS = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)


def dbus_call(name, path, iface, method, args=None, reply=None):
    return SYS.call_sync(name, path, iface, method, args,
                         GLib.VariantType(reply) if reply else None,
                         Gio.DBusCallFlags.NONE, 3000, None).unpack()


def dbus_get(name, path, iface, prop):
    try:
        return dbus_call(name, path, "org.freedesktop.DBus.Properties", "Get",
                         GLib.Variant("(ss)", (iface, prop)), "(v)")[0]
    except GLib.Error:
        return None


def dbus_set(name, path, iface, prop, variant):
    dbus_call(name, path, "org.freedesktop.DBus.Properties", "Set",
              GLib.Variant("(ssv)", (iface, prop, variant)))


def dbus_has(name):
    try:
        (owned,) = dbus_call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                             "NameHasOwner", GLib.Variant("(s)", (name,)), "(b)")
        if owned:
            return True
        (names,) = dbus_call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                             "ListActivatableNames", None, "(as)")
        return name in names
    except GLib.Error:
        return False


def power_supply(kind):
    """Primera fuente de energía del tipo dado ('Battery' o 'Mains') que sea del sistema."""
    for d in sorted(glob.glob("/sys/class/power_supply/*")):
        if rd(f"{d}/type") == kind and rd(f"{d}/scope", "System") != "Device":
            return d
    return None


def hwmons():
    for h in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
        yield h, rd(f"{h}/name", "")


def fmt_duration(sec):
    sec = int(sec)
    h, m = sec // 3600, (sec % 3600) // 60
    if h and m:
        return f"{h} h {m} min"
    return f"{h} h" if h else f"{m} min"


def has_icon(name):
    return Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).has_icon(name)


def icon(*names):
    for n in names:
        if has_icon(n):
            return n
    return names[-1]


def pill(text="", kind="ok"):
    lbl = Gtk.Label(label=text, valign=Gtk.Align.CENTER)
    lbl.add_css_class("pill")
    lbl.add_css_class(kind)
    lbl._kind = kind
    return lbl


def set_pill(lbl, text, kind):
    lbl.set_label(text)
    if lbl._kind != kind:
        lbl.remove_css_class(lbl._kind)
        lbl.add_css_class(kind)
        lbl._kind = kind


def info_row(title, subtitle="", icon_name=None):
    row = Adw.ActionRow(title=title, subtitle=subtitle)
    if icon_name:
        row.add_prefix(Gtk.Image.new_from_icon_name(icon_name))
    return row


def value_row(title, icon_name=None):
    """Fila con un valor a la derecha. Devuelve (fila, etiqueta del valor)."""
    row = Adw.ActionRow(title=title)
    if icon_name:
        row.add_prefix(Gtk.Image.new_from_icon_name(icon_name))
    lbl = Gtk.Label(xalign=1, valign=Gtk.Align.CENTER)
    lbl.add_css_class("dim-label")
    row.add_suffix(lbl)
    return row, lbl


def radio_rows(group, options, on_pick):
    """options: [(clave, título, subtítulo, icono)]. Devuelve {clave: CheckButton}."""
    checks, first = {}, None
    for key, title, sub, icon_name in options:
        row = Adw.ActionRow(title=title, subtitle=sub)
        if icon_name:
            row.add_prefix(Gtk.Image.new_from_icon_name(icon_name))
        chk = Gtk.CheckButton(valign=Gtk.Align.CENTER)
        if first:
            chk.set_group(first)
        else:
            first = chk
        chk._quiet = False
        chk._row = row
        chk.connect("toggled", lambda c, k=key: c.get_active() and not c._quiet and on_pick(k))
        row.add_suffix(chk)
        row.set_activatable_widget(chk)
        group.add(row)
        checks[key] = chk
    return checks


def set_radio(checks, key):
    chk = checks.get(key)
    if chk and not chk.get_active():
        chk._quiet = True
        chk.set_active(True)
        chk._quiet = False


def temp_kind(t):
    if t is None:
        return "off"
    return "ok" if t < 65 else ("warn" if t < 85 else "bad")


def gpus():
    out = []
    for line in run(["lspci", "-mm"]).splitlines():
        parts = re.findall(r'"([^"]*)"', line)
        if len(parts) >= 3 and any(c in parts[0] for c in ("VGA", "3D", "Display")):
            vendor = parts[1]
            short = ("AMD" if "AMD" in vendor or "ATI" in vendor else
                     "NVIDIA" if "NVIDIA" in vendor else "Intel" if "Intel" in vendor else vendor)
            out.append(f"{short} {parts[2]}")
    return out


def main_disk():
    for pattern in ("/sys/block/nvme*n1", "/sys/block/sd*", "/sys/block/mmcblk*"):
        for d in sorted(glob.glob(pattern)):
            if rd(f"{d}/removable") == "1":
                continue
            size = (rd_int(f"{d}/size", 0) or 0) * 512
            if size:
                return d, (rd(f"{d}/device/model") or os.path.basename(d)).replace("_", " ").strip(), size
    return None, None, 0


def oled_extension():
    """Devuelve el UUID de la extensión de protección OLED instalada, o None."""
    dirs = [os.path.join(GLib.get_user_data_dir(), "gnome-shell/extensions"),
            "/usr/share/gnome-shell/extensions", "/usr/local/share/gnome-shell/extensions"]
    for uuid in OLED_EXTS:
        if any(os.path.isdir(os.path.join(d, uuid)) for d in dirs):
            return uuid
    return None


STATE_FILE = os.path.join(GLib.get_user_config_dir(), "asuslin", "state.json")


def app_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_app_state(**values):
    state = app_state()
    state.update(values)
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    with open(STATE_FILE, "w") as f:
        json.dump(state, f)


# ───────────────────────── páginas ─────────────────────────

class Page(Adw.PreferencesPage):
    def __init__(self, win):
        super().__init__()
        self.win = win

    def refresh(self):
        pass

    def toast(self, text):
        self.win.toast(text)


class SistemaPage(Page):
    title, icon = "Sistema", "computer-symbolic"

    def __init__(self, win):
        super().__init__(win)
        dmi = "/sys/class/dmi/id"
        vendor = rd(f"{dmi}/sys_vendor", "")
        product = rd(f"{dmi}/product_name", "")
        family = rd(f"{dmi}/product_family", "")

        hero = Adw.PreferencesGroup()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin_top=6, margin_bottom=6)
        img = Gtk.Image.new_from_icon_name("computer-symbolic")
        img.set_pixel_size(72)
        img.add_css_class("dim-label")
        name = Gtk.Label(label=family or product.split("_")[0] or "Mi laptop", wrap=True, justify=Gtk.Justification.CENTER)
        name.add_css_class("title-1")
        sub = Gtk.Label(label=f"{vendor} · {product.split('_')[0]}".strip(" ·"), wrap=True)
        sub.add_css_class("dim-label")
        for w in (img, name, sub):
            box.append(w)
        hero.add(box)
        self.add(hero)

        g = Adw.PreferencesGroup(title="Equipo")
        g.add(info_row("Modelo", product or "—"))
        g.add(info_row("BIOS", f"{rd(f'{dmi}/bios_version', '—')} ({rd(f'{dmi}/bios_date', '')})"))
        self.add(g)

        g = Adw.PreferencesGroup(title="Hardware")
        cpu, cores = "—", None
        for line in (rd("/proc/cpuinfo") or "").splitlines():
            if line.startswith("model name") and cpu == "—":
                cpu = line.split(":", 1)[1].strip()
            elif line.startswith("cpu cores") and cores is None:
                cores = line.split(":", 1)[1].strip()
        cpu = re.sub(r" with Radeon.*| \d+-Core Processor", "", cpu)
        sub = f"{cores} núcleos · {os.cpu_count()} hilos" if cores else f"{os.cpu_count()} hilos"
        g.add(info_row("Procesador", f"{cpu}\n{sub}"))
        g.add(info_row("Gráficos", "\n".join(gpus()) or "—"))

        mem_total = 0
        for line in (rd("/proc/meminfo") or "").splitlines():
            if line.startswith("MemTotal"):
                mem_total = int(line.split()[1]) * 1024
        self.mem_row, self.mem_lbl = value_row("Memoria RAM")
        self.mem_row.set_subtitle(f"{mem_total / 1024**3:.1f} GB")
        g.add(self.mem_row)

        _, disk_model, disk_size = main_disk()
        self.disk_row, self.disk_lbl = value_row("Almacenamiento")
        self.disk_row.set_subtitle(f"{disk_model} · {disk_size / 1e9:.0f} GB" if disk_model else "—")
        g.add(self.disk_row)

        self.screen_row = info_row("Pantalla", "—")
        g.add(self.screen_row)
        self.add(g)

        g = Adw.PreferencesGroup(title="Software")
        osname = "Linux"
        for line in (rd("/etc/os-release") or "").splitlines():
            if line.startswith("PRETTY_NAME="):
                osname = line.split("=", 1)[1].strip('"')
        g.add(info_row("Sistema operativo", osname))
        g.add(info_row("Kernel", platform.release()))
        self.desk_row = info_row("Escritorio", os.environ.get("XDG_CURRENT_DESKTOP", "—"))
        g.add(self.desk_row)
        self.up_row, self.up_lbl = value_row("Encendida desde hace")
        g.add(self.up_row)
        self.add(g)

        if shutil.which("gnome-shell"):
            run_async(["gnome-shell", "--version"],
                      lambda ok, out: ok and self.desk_row.set_subtitle(out.replace("GNOME Shell", "GNOME")))
        GLib.idle_add(self._screen_info)

    def _screen_info(self):
        mons = Gdk.Display.get_default().get_monitors()
        lines = []
        for i in range(mons.get_n_items()):
            m = mons.get_item(i)
            geo, scale = m.get_geometry(), m.get_scale()
            w, h = round(geo.width * scale), round(geo.height * scale)
            hz = m.get_refresh_rate() / 1000
            name = m.get_connector() or ""
            lines.append(f"{name} · {w}×{h} · {hz:.0f} Hz · escala {scale * 100:.0f} %".strip(" ·"))
        if lines:
            self.screen_row.set_subtitle("\n".join(lines))
        return False

    def refresh(self):
        info = {}
        for line in (rd("/proc/meminfo") or "").splitlines():
            k, v = line.split(":", 1)
            info[k] = int(v.split()[0])
        used = (info.get("MemTotal", 0) - info.get("MemAvailable", 0)) / 1024**2
        self.mem_lbl.set_label(f"{used:.1f} GB en uso")
        st = os.statvfs("/")
        self.disk_lbl.set_label(f"{st.f_bavail * st.f_frsize / 1e9:.0f} GB libres")
        up = float((rd("/proc/uptime") or "0").split()[0])
        d = int(up // 86400)
        self.up_lbl.set_label((f"{d} d " if d else "") + fmt_duration(up % 86400))


class BateriaPage(Page):
    title, icon = "Batería", "battery-full-symbolic"
    LIMITS = [
        ("60", "Máxima vida útil · 60 %", "Ideal si casi siempre la usas conectada", "battery-good-symbolic"),
        ("80", "Equilibrado · 80 %", "Recomendado: buena autonomía y menos desgaste", "battery-full-symbolic"),
        ("100", "Carga completa · 100 %", "Más autonomía, pero la batería se desgasta más rápido",
         "battery-full-charged-symbolic"),
    ]

    def __init__(self, win):
        super().__init__(win)
        self.bat = power_supply("Battery")
        self.ac = power_supply("Mains")
        if not self.bat:
            g = Adw.PreferencesGroup()
            g.add(Adw.StatusPage(title="No se encontró batería", icon_name="battery-missing-symbolic"))
            self.add(g)
            return
        b = self.bat

        g = Adw.PreferencesGroup()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=6, margin_bottom=6)
        self.level_lbl = Gtk.Label(label="—")
        self.level_lbl.add_css_class("hero-number")
        self.level_bar = Gtk.LevelBar(min_value=0, max_value=100, hexpand=True)
        self.level_bar.set_size_request(-1, 10)
        self.state_lbl = Gtk.Label()
        self.state_lbl.add_css_class("dim-label")
        for w in (self.level_lbl, self.level_bar, self.state_lbl):
            box.append(w)
        g.add(box)
        self.add(g)

        g = Adw.PreferencesGroup(title="Ahora")
        r, self.time_lbl = value_row("Tiempo estimado", "preferences-system-time-symbolic")
        g.add(r)
        r, self.power_lbl = value_row("Consumo", "thunderbolt-symbolic")
        g.add(r)
        r, self.ac_lbl = value_row("Cargador", "ac-adapter-symbolic")
        g.add(r)
        self.add(g)

        g = Adw.PreferencesGroup(title="Salud de la batería")
        row = Adw.ActionRow(title="Salud", subtitle="Capacidad actual comparada con cuando era nueva")
        row.add_prefix(Gtk.Image.new_from_icon_name("battery-level-50-symbolic"))
        self.health_pill = pill("—", "off")
        row.add_suffix(self.health_pill)
        g.add(row)
        r, self.cycles_lbl = value_row("Ciclos de carga", "view-refresh-symbolic")
        r.set_subtitle("Un ciclo = usar el 100 % de la batería (aunque sea en varias cargas)")
        g.add(r)
        r, self.cap_lbl = value_row("Capacidad", "battery-level-100-symbolic")
        g.add(r)
        g.add(info_row("Batería", f"{rd(f'{b}/manufacturer', '')} {rd(f'{b}/model_name', '')} · "
                                  f"{rd(f'{b}/technology', '')}".strip(" ·")))
        self.add(g)

        self.limit_file = f"{b}/charge_control_end_threshold"
        if os.path.exists(self.limit_file):
            desc = ("La laptop deja de cargar al llegar al límite. Se mantiene aunque reinicies; "
                    "al cambiarlo se pide tu contraseña.")
            if run(["systemctl", "is-active", "asusd"]) == "active":
                desc += " Aviso: asusd (asusctl) también controla el límite y puede cambiarlo."
            g = Adw.PreferencesGroup(title="Cuidado de la batería", description=desc)
            self.limit_checks = radio_rows(g, self.LIMITS, self._set_limit)
            once = Adw.ActionRow(title="Cargar al 100 % solo esta vez",
                                 subtitle="Útil antes de un viaje; al llenarse o desconectar el cargador vuelve a tu límite")
            once.add_prefix(Gtk.Image.new_from_icon_name("battery-full-charging-symbolic"))
            btn = Gtk.Button(label="Cargar", valign=Gtk.Align.CENTER)
            btn.connect("clicked", self._oneshot)
            once.add_suffix(btn)
            once.set_activatable_widget(btn)
            g.add(once)
            self.add(g)
        else:
            self.limit_checks = {}

    def _set_limit(self, key):
        def done(ok, out):
            self.toast(f"Límite de carga: {key} %" if ok else f"No se pudo cambiar: {out[:80]}")
            self.refresh()
        run_async(charge_root("limit", int(key)), done)

    def _oneshot(self, _row):
        def done(ok, out):
            self.toast("Cargará al 100 % una vez y luego vuelve a tu límite" if ok else f"No se pudo: {out[:80]}")
            GLib.timeout_add(1000, lambda: self.refresh() and False)
        run_async(charge_root("oneshot"), done)

    def refresh(self):
        if not self.bat:
            return
        b = self.bat
        cap = rd_int(f"{b}/capacity", 0)
        status = rd(f"{b}/status", "")
        ac = bool(self.ac) and rd_int(f"{self.ac}/online", 0) == 1
        limit = rd_int(f"{b}/charge_control_end_threshold", 100)
        self.level_lbl.set_label(f"{cap} %")
        self.level_bar.set_value(cap)
        txt = {"Charging": "Cargando", "Discharging": "Usando batería", "Full": "Cargada"}.get(status)
        if txt is None:
            txt = f"Conectada · detenida en el límite de {limit} %" if ac else status
        self.state_lbl.set_label(txt)
        self.ac_lbl.set_label("Conectado" if ac else "Desconectado")

        dev = "/org/freedesktop/UPower/devices/DisplayDevice"
        tte = dbus_get("org.freedesktop.UPower", dev, "org.freedesktop.UPower.Device", "TimeToEmpty") or 0
        ttf = dbus_get("org.freedesktop.UPower", dev, "org.freedesktop.UPower.Device", "TimeToFull") or 0
        if status == "Discharging" and tte:
            self.time_lbl.set_label(f"{fmt_duration(tte)} restantes")
        elif status == "Charging" and ttf:
            self.time_lbl.set_label(f"{fmt_duration(ttf)} para llenarse")
        else:
            self.time_lbl.set_label("—")

        # Algunas baterías reportan carga (µAh) y otras energía (µWh)
        pw = rd_int(f"{b}/power_now")
        cur, volt = rd_int(f"{b}/current_now"), rd_int(f"{b}/voltage_now")
        watts = pw / 1e6 if pw else (cur * volt / 1e12 if cur and volt else None)
        self.power_lbl.set_label(f"{watts:.1f} W" if watts else "—")

        full, design = rd_int(f"{b}/energy_full"), rd_int(f"{b}/energy_full_design")
        to_wh = 1e6
        if not (full and design):
            full, design = rd_int(f"{b}/charge_full"), rd_int(f"{b}/charge_full_design")
            vmin = rd_int(f"{b}/voltage_min_design")
            to_wh = 1e12 / vmin if vmin else None
        if full and design:
            h = full / design * 100
            kind, word = (("ok", "Excelente") if h >= 90 else ("ok", "Buena") if h >= 80
                          else ("warn", "Desgastada") if h >= 65 else ("bad", "Considera cambiarla"))
            set_pill(self.health_pill, f"{h:.0f} % · {word}", kind)
            if to_wh:
                self.cap_lbl.set_label(f"{full / to_wh:.1f} Wh de {design / to_wh:.1f} Wh")
        cycles = rd_int(f"{b}/cycle_count")
        self.cycles_lbl.set_label(str(cycles) if cycles else "No disponible")
        set_radio(self.limit_checks, str(limit))


class EnergiaPage(Page):
    title, icon = "Energía y ventilador", "power-profile-balanced-symbolic"
    PP = ("org.freedesktop.UPower.PowerProfiles", "/org/freedesktop/UPower/PowerProfiles",
          "org.freedesktop.UPower.PowerProfiles")
    MODES = [
        ("power-saver", "Silencioso", "Ventilador casi siempre apagado. Menos calor y más batería.",
         "power-profile-power-saver-symbolic", "Quiet"),
        ("balanced", "Equilibrado", "El ventilador se enciende cuando hace falta.",
         "power-profile-balanced-symbolic", "Balanced"),
        ("performance", "Rendimiento", "Máxima potencia. El ventilador gira más rápido y más seguido.",
         "power-profile-performance-symbolic", "Performance"),
    ]
    FW = {"quiet": "Silencioso", "low-power": "Bajo consumo", "cool": "Fresco", "balanced": "Equilibrado",
          "balanced-performance": "Equilibrado+", "performance": "Rendimiento"}
    TEMP_LABELS = [
        (("k10temp", "zenpower", "coretemp"), "Procesador", "system-run-symbolic"),
        (("amdgpu", "nouveau", "i915", "xe"), "Gráficos", "video-display-symbolic"),
        (("nvme", "drivetemp"), "Disco", "drive-harddisk-solidstate-symbolic"),
        (("iwlwifi", "mt79", "mt76", "ath1", "rtw", "phy"), "Wi-Fi", "network-wireless-symbolic"),
        (("acpitz",), "Placa", "temperature-symbolic"),
    ]

    def __init__(self, win):
        super().__init__(win)
        self.backend = ("ppd" if dbus_has(self.PP[0]) else
                        "sysfs" if os.path.exists("/sys/firmware/acpi/platform_profile") else None)
        g = Adw.PreferencesGroup(
            title="Modo de energía y ventilador",
            description="En las laptops ASUS el ventilador lo controla el firmware según el modo que elijas.")
        modes = self.MODES
        if self.backend == "ppd":
            avail = dbus_get(*self.PP, "Profiles") or []
            names = {p.get("Profile") for p in avail}
            modes = [m for m in self.MODES if m[0] in names] or self.MODES
        self.checks = radio_rows(g, [m[:4] for m in modes], self._set_mode)
        if not self.backend:
            g.set_description("Instala power-profiles-daemon o tuned-ppd para cambiar el modo.")
            for c in self.checks.values():
                c._row.set_sensitive(False)
        self.add(g)

        g = Adw.PreferencesGroup(title="Ventilador")
        self.fw_row, self.fw_lbl = value_row("Perfil térmico activo", "weather-windy-symbolic")
        self.fw_row.set_subtitle("Lo que el firmware está aplicando ahora")
        g.add(self.fw_row)
        self.fans = []
        for h, name in hwmons():
            for f in sorted(glob.glob(f"{h}/fan*_input")):
                label = rd(f.replace("_input", "_label")) or f"Ventilador {len(self.fans) + 1}"
                label = {"cpu_fan": "Ventilador CPU", "gpu_fan": "Ventilador GPU", "mid_fan": "Ventilador central"}.get(
                    label, label)
                r, lbl = value_row(label, "weather-windy-symbolic")
                g.add(r)
                self.fans.append((f, lbl))
        if not self.fans:
            g.add(info_row("Velocidad del ventilador",
                           "Este modelo no reporta las RPM; la velocidad se ajusta sola según el modo y la temperatura.",
                           "dialog-information-symbolic"))
        self.add(g)

        g = Adw.PreferencesGroup(title="Temperaturas")
        self.temps = []
        seen = {}
        for h, name in hwmons():
            if not os.path.exists(f"{h}/temp1_input"):
                continue
            label, ic = name, "temperature-symbolic"
            for keys, lab, i in self.TEMP_LABELS:
                if any(name.startswith(k) for k in keys):
                    label, ic = lab, i
                    break
            else:
                continue
            seen[label] = seen.get(label, 0) + 1
            if seen[label] > 1:
                label = f"{label} {seen[label]}"
            row = Adw.ActionRow(title=label)
            row.add_prefix(Gtk.Image.new_from_icon_name(ic))
            p = pill("—", "off")
            row.add_suffix(p)
            g.add(row)
            self.temps.append((f"{h}/temp1_input", p))
        self.add(g)

        g = Adw.PreferencesGroup(title="Procesador")
        r, self.cpu_lbl = value_row("Uso")
        g.add(r)
        r, self.freq_lbl = value_row("Frecuencia promedio")
        g.add(r)
        self.add(g)
        self._last_stat = None

    def _set_mode(self, key):
        title = next(m[1] for m in self.MODES if m[0] == key)
        if self.backend == "ppd":
            try:
                dbus_set(*self.PP, "ActiveProfile", GLib.Variant("s", key))
                self.toast(f"Modo: {title}")
            except GLib.Error as e:
                self.toast(f"No se pudo cambiar el modo: {e.message[:80]}")
        elif self.backend == "sysfs":
            choices = (rd("/sys/firmware/acpi/platform_profile_choices", "") or "").split()
            wanted = {"power-saver": ("quiet", "low-power"), "balanced": ("balanced",),
                      "performance": ("performance",)}[key]
            fw = next((c for c in wanted if c in choices), None)
            if not fw:
                self.toast("Tu laptop no tiene ese modo")
                return
            run_async(["pkexec", "/bin/sh", "-c", 'echo "$1" > /sys/firmware/acpi/platform_profile', "sh", fw],
                      lambda ok, out: self.toast(f"Modo: {title}" if ok else f"No se pudo: {out[:80]}"))
        GLib.timeout_add(500, lambda: self.refresh() and False)

    def _current_mode(self):
        if self.backend == "ppd":
            return dbus_get(*self.PP, "ActiveProfile")
        fw = rd("/sys/firmware/acpi/platform_profile", "")
        return {"quiet": "power-saver", "low-power": "power-saver", "balanced": "balanced",
                "performance": "performance"}.get(fw)

    def refresh(self):
        mode = self._current_mode()
        if mode:
            set_radio(self.checks, mode)
        fw = rd("/sys/firmware/acpi/platform_profile", "")
        self.fw_lbl.set_label(self.FW.get(fw, fw or "—"))
        for f, lbl in self.fans:
            rpm = rd_int(f)
            lbl.set_label(f"{rpm} RPM" if rpm else "Detenido" if rpm == 0 else "—")
        for f, p in self.temps:
            v = rd_int(f)
            t = v / 1000 if v is not None else None
            set_pill(p, f"{t:.0f} °C" if t is not None else "—", temp_kind(t))

        fields = [int(x) for x in (rd("/proc/stat") or "cpu 0").splitlines()[0].split()[1:]]
        idle, total = fields[3] + (fields[4] if len(fields) > 4 else 0), sum(fields)
        if self._last_stat:
            di, dt = idle - self._last_stat[0], total - self._last_stat[1]
            if dt > 0:
                self.cpu_lbl.set_label(f"{100 * (1 - di / dt):.0f} %")
        self._last_stat = (idle, total)
        freqs = [rd_int(f) for f in glob.glob("/sys/devices/system/cpu/cpu*/cpufreq/scaling_cur_freq")]
        freqs = [f for f in freqs if f]
        if freqs:
            self.freq_lbl.set_label(f"{sum(freqs) / len(freqs) / 1e6:.2f} GHz")


class PantallaPage(Page):
    title, icon = "Pantalla y colores", "video-display-symbolic"
    CM = "org.freedesktop.ColorManager"
    COLOR_CFG = os.path.join(GLib.get_user_config_dir(), "asuslin", "color.json")
    DEFAULT_COLOR = {"mode": "normal", "vivid": 3, "eye": 3, "temp": 6500, "r": 100, "g": 100, "b": 100}
    EYE_KELVIN = {1: 6000, 2: 5500, 3: 5000, 4: 4500, 5: 4000}
    COLOR_MODE_DEFAULT, COLOR_MODE_SDR_NATIVE = 0, 2
    MODES = [
        ("normal", "Normal", "Los colores de siempre, con toda la gama de la pantalla", "video-display-symbolic"),
        ("vivid", "Vívido", "Más contraste y colores con más fuerza", "color-select-symbolic"),
        ("srgb", "Preciso (sRGB)", "Colores exactos, como en otras pantallas: ideal para fotos y diseño",
         "applications-graphics-symbolic"),
        ("eyecare", "Cuidado de la vista", "Menos luz azul con un tono más cálido", "view-reveal-symbolic"),
        ("manual", "Manual", "Ajusta tú la temperatura y los canales rojo, verde y azul", "preferences-color-symbolic"),
    ]

    def __init__(self, win):
        super().__init__(win)
        src = Gio.SettingsSchemaSource.get_default()

        def settings(schema):
            return Gio.Settings.new(schema) if src.lookup(schema, True) else None

        self.iface = settings("org.gnome.desktop.interface")
        self.session = settings("org.gnome.desktop.session")
        self.night = settings("org.gnome.settings-daemon.plugins.color")
        self.shell = settings("org.gnome.shell")

        # ── OLED
        g = Adw.PreferencesGroup(title="Protección para pantallas OLED",
                                 description="Evita que se queden marcadas imágenes fijas (quemado).")
        self.oled_ext = oled_extension()
        self._syncing = False
        cfg = self._read_oled_cfg()
        self.oled_cfg = cfg

        self.shift_row = Adw.SwitchRow(title="Pixel Shift",
                                       subtitle="Mueve toda la imagen unos píxeles cada cierto tiempo")
        self.shift_row.add_prefix(Gtk.Image.new_from_icon_name("view-fullscreen-symbolic"))
        g.add(self.shift_row)
        self.int_row = Adw.SpinRow.new_with_range(1, 30, 1)
        self.int_row.set_title("Cada cuántos minutos")
        self.int_row.set_value(cfg["interval"])
        self.rad_row = Adw.SpinRow.new_with_range(1, 8, 1)
        self.rad_row.set_title("Distancia máxima (píxeles)")
        self.rad_row.set_value(cfg["radius"])
        for r in (self.int_row, self.rad_row):
            r.connect("notify::value", self._save_oled_cfg)
            g.add(r)

        self.refresh_row = Adw.SwitchRow(
            title="Pixel Refresh",
            subtitle="Si no usas la laptop, muestra una pantalla negra especial para que los píxeles descansen. "
                     "Se quita al mover el mouse o tocar una tecla")
        self.refresh_row.add_prefix(Gtk.Image.new_from_icon_name("view-refresh-symbolic"))
        g.add(self.refresh_row)
        self.refresh_opts = [(30, "30 segundos"), (60, "1 minuto"), (120, "2 minutos"), (300, "5 minutos")]
        self.refresh_idle_row = Adw.ComboRow(title="Activar después de",
                                             model=Gtk.StringList.new([t for _, t in self.refresh_opts]))
        idx = next((i for i, (v, _) in enumerate(self.refresh_opts) if v == cfg["refresh_idle"]), 1)
        self.refresh_idle_row.set_selected(idx)
        self.refresh_idle_row.connect("notify::selected", self._save_oled_cfg)
        g.add(self.refresh_idle_row)
        test = Adw.ActionRow(title="Probar Pixel Refresh",
                             subtitle="Se muestra 1 vez ahora; muévete o toca una tecla para quitarlo")
        self.test_btn = Gtk.Button(label="Probar", valign=Gtk.Align.CENTER)
        self.test_btn.connect("clicked", self._test_refresh)
        test.add_suffix(self.test_btn)
        g.add(test)
        self.test_row = test

        for r in (self.shift_row, self.refresh_row):
            r.connect("notify::active", self._toggle_oled)
        if not (self.oled_ext and self.shell):
            self.shift_row.set_subtitle("Necesita GNOME y la extensión incluida (ejecuta install.sh)")
            for r in (self.shift_row, self.int_row, self.rad_row, self.refresh_row, self.refresh_idle_row, test):
                r.set_sensitive(False)

        if self.iface:
            self.dark_row = Adw.SwitchRow(title="Tema oscuro",
                                          subtitle="En OLED los píxeles negros se apagan: menos desgaste y más batería")
            self.dark_row.add_prefix(Gtk.Image.new_from_icon_name("weather-clear-night-symbolic"))
            self.dark_row.set_active(self.iface.get_string("color-scheme") == "prefer-dark")
            self.dark_row.connect("notify::active", lambda r, _: self.iface.set_string(
                "color-scheme", "prefer-dark" if r.get_active() else "default"))
            g.add(self.dark_row)

        if self.session:
            self.idle_opts = [(60, "1 minuto"), (120, "2 minutos"), (300, "5 minutos"),
                              (600, "10 minutos"), (900, "15 minutos"), (0, "Nunca")]
            self.idle_row = Adw.ComboRow(title="Apagar pantalla si no la usas",
                                         model=Gtk.StringList.new([t for _, t in self.idle_opts]))
            self.idle_row.add_prefix(Gtk.Image.new_from_icon_name("preferences-desktop-screensaver-symbolic"))
            cur = self.session.get_uint("idle-delay")
            idx = next((i for i, (v, _) in enumerate(self.idle_opts) if v == cur), None)
            if idx is None:
                self.idle_opts.append((cur, f"{cur // 60} minutos"))
                self.idle_row.get_model().append(self.idle_opts[-1][1])
                idx = len(self.idle_opts) - 1
            self.idle_row.set_selected(idx)
            self.idle_row.connect("notify::selected", lambda r, _: self.session.set_uint(
                "idle-delay", self.idle_opts[r.get_selected()][0]))
            g.add(self.idle_row)
        self.add(g)

        # ── Modos y gama de color
        self._build_color()

        # ── Luz nocturna
        if self.night:
            g = Adw.PreferencesGroup(title="Luz nocturna",
                                     description="Colores más cálidos para cansar menos la vista en la noche.")
            self.night_row = Adw.SwitchRow(title="Activar luz nocturna",
                                           subtitle="Se enciende sola del atardecer al amanecer")
            self.night_row.add_prefix(Gtk.Image.new_from_icon_name("night-light-symbolic"))
            self.night.bind("night-light-enabled", self.night_row, "active", Gio.SettingsBindFlags.DEFAULT)
            g.add(self.night_row)
            warm = Adw.ActionRow(title="Calidez")
            scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 1700, 4700, 100)
            scale.set_inverted(True)
            scale.set_draw_value(False)
            scale.set_size_request(220, -1)
            scale.set_valign(Gtk.Align.CENTER)
            scale.set_value(self.night.get_uint("night-light-temperature"))
            scale.connect("value-changed", lambda s: self.night.set_uint(
                "night-light-temperature", int(s.get_value())))
            warm.add_suffix(scale)
            self.night_row.bind_property("active", warm, "sensitive", GObject.BindingFlags.SYNC_CREATE)
            g.add(warm)
            self.add(g)

        if self.shell:
            self._sync_shift()
            self.shell.connect("changed::enabled-extensions", lambda *_: self._sync_shift())
            self.shell.connect("changed::disabled-extensions", lambda *_: self._sync_shift())

    # OLED
    def _read_oled_cfg(self):
        cfg = {"shift": True, "interval": 3, "radius": 3, "refresh": False, "refresh_idle": 60}
        try:
            with open(OLED_CFG) as f:
                cfg.update({k: v for k, v in json.load(f).items() if k in cfg})
        except (OSError, ValueError):
            pass
        return cfg

    def _save_oled_cfg(self, *_, test=None):
        cfg = self.oled_cfg
        cfg.update(shift=self.shift_row.get_active() or not self._ext_enabled() and cfg["shift"],
                   refresh=self.refresh_row.get_active() or not self._ext_enabled() and cfg["refresh"],
                   interval=int(self.int_row.get_value()), radius=int(self.rad_row.get_value()),
                   refresh_idle=self.refresh_opts[self.refresh_idle_row.get_selected()][0])
        data = dict(cfg)
        if test:
            data["test"] = test
        os.makedirs(os.path.dirname(OLED_CFG), exist_ok=True)
        tmp = OLED_CFG + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f)
        os.replace(tmp, OLED_CFG)

    def _ext_enabled(self):
        return bool(self.oled_ext and self.shell
                    and self.oled_ext in self.shell.get_strv("enabled-extensions")
                    and self.oled_ext not in self.shell.get_strv("disabled-extensions")
                    and not self.shell.get_boolean("disable-user-extensions"))

    def _sync_shift(self):
        if not self.oled_ext:
            return
        on = self._ext_enabled()
        self._syncing = True
        self.shift_row.set_active(on and self.oled_cfg["shift"])
        self.refresh_row.set_active(on and self.oled_cfg["refresh"])
        self._syncing = False
        self._sync_oled_sensitivity()

    def _sync_oled_sensitivity(self):
        shift, refresh = self.shift_row.get_active(), self.refresh_row.get_active()
        self.int_row.set_sensitive(shift)
        self.rad_row.set_sensitive(shift)
        self.refresh_idle_row.set_sensitive(refresh)
        self.test_row.set_sensitive(refresh)

    def _toggle_oled(self, row, _):
        if self._syncing or not self.oled_ext:
            return
        self.oled_cfg["shift"] = self.shift_row.get_active()
        self.oled_cfg["refresh"] = self.refresh_row.get_active()
        self._save_oled_cfg()
        self._sync_oled_sensitivity()
        want = self.oled_cfg["shift"] or self.oled_cfg["refresh"]
        name = "Pixel Shift" if row is self.shift_row else "Pixel Refresh"
        msg = f"{name} {'activado' if row.get_active() else 'desactivado'}"
        if want != self._ext_enabled():
            run_async(["gnome-extensions", "enable" if want else "disable", self.oled_ext],
                      lambda ok, out: self.toast(msg if ok else f"Error: {out[:80]} (si acabas de instalar, "
                                                                 "cierra sesión y vuelve a entrar)"))
        else:
            self.toast(msg)

    def _test_refresh(self, *_):
        import time
        self._save_oled_cfg(test=round(time.time(), 3))
        self.toast("Mostrando Pixel Refresh…")

    # ── Color
    # GNOME 51 (mutter) aplica el color en dos partes:
    #   * gama: el «modo de color» del monitor (default = gama completa, sdr-native = sRGB exacto)
    #   * tono/contraste: la curva VCGT del perfil ICC asignado en colord (va a la GAMMA_LUT)
    def _build_color(self):
        self.panel = AC.internal_panel() if AC else None
        self._display = self._find_display()
        self._native_profile = None
        self._apply_src = 0
        self._pending_toast = None
        self.ccfg = dict(self.DEFAULT_COLOR)
        try:
            with open(self.COLOR_CFG) as f:
                self.ccfg.update({k: v for k, v in json.load(f).items() if k in self.DEFAULT_COLOR})
        except (OSError, ValueError):
            pass
        cm, supported = self._monitor_color_mode()
        self.can_srgb = bool(self.panel and self.panel.wide_gamut and self.COLOR_MODE_SDR_NATIVE in supported)

        g = Adw.PreferencesGroup(title="Tu pantalla")
        if self.panel:
            p = self.panel
            g.add(info_row("Panel", f"{p.vendor} {p.name} · {'OLED' if p.is_oled else 'LCD'} · {p.connector}",
                           "video-display-symbolic"))
            row = Adw.ActionRow(title="Gamas de color que cubre")
            row.add_prefix(Gtk.Image.new_from_icon_name("applications-graphics-symbolic"))
            box = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, valign=Gtk.Align.CENTER,
                              max_children_per_line=3, min_children_per_line=1, column_spacing=6, row_spacing=4)
            for k, (name, _) in AC.GAMUTS.items():
                cov = p.coverage[k]
                box.append(pill(f"{name} {cov:.0f} %", "ok" if cov >= 95 else "warn" if cov >= 80 else "off"))
            row.add_suffix(box)
            g.add(row)
        else:
            g.add(info_row("Panel", "No se pudo leer la información de la pantalla integrada", "video-display-symbolic"))
        self.add(g)

        usable = bool(self.panel and AC and AC.LCMS and self._display)
        g = Adw.PreferencesGroup(title="Modo de color",
                                 description="Se aplica al instante en toda la pantalla y se mantiene al reiniciar.")
        modes = [m for m in self.MODES if m[0] != "srgb" or self.can_srgb]
        self.mode_checks = radio_rows(g, modes, self._on_mode)
        self.vivid_row, self.vivid_scale, _ = self._scale_row(g, "Intensidad", 1, 5, 1, "vivid", None, marks=True)
        self.eye_row, self.eye_scale, _ = self._scale_row(g, "Intensidad", 1, 5, 1, "eye", None, marks=True)
        self.temp_row, self.temp_scale, _ = self._scale_row(
            g, "Temperatura", 5000, 9300, 100, "temp", lambda v: f"{v:.0f} K", mark=6500)
        rgb = [self._scale_row(g, name, 50, 100, 1, key, lambda v: f"{v:.0f} %")
               for name, key in (("Rojo", "r"), ("Verde", "g"), ("Azul", "b"))]
        self.rgb_rows = [r[0] for r in rgb]
        self.rgb_scales = [r[1] for r in rgb]
        reset = Adw.ActionRow(title="Restablecer colores", subtitle="Vuelve al modo Normal, como de fábrica")
        reset.add_prefix(Gtk.Image.new_from_icon_name("edit-undo-symbolic"))
        btn = Gtk.Button(label="Restablecer", valign=Gtk.Align.CENTER)
        btn.connect("clicked", self._reset_color)
        reset.add_suffix(btn)
        reset.set_activatable_widget(btn)
        g.add(reset)
        if not usable:
            g.set_description("No disponible: se necesita GNOME con colord y LittleCMS, y una pantalla integrada.")
            g.set_sensitive(False)
        self.add(g)

        self._detect_color_state(cm)
        self._sync_color_ui()

    def _scale_row(self, group, title, lo, hi, step, key, fmt, marks=False, mark=None):
        row = Adw.ActionRow(title=title)
        scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, lo, hi, step)
        scale.set_draw_value(False)
        scale.set_size_request(200, -1)
        scale.set_valign(Gtk.Align.CENTER)
        scale.set_value(self.ccfg[key])
        if marks:
            for v in range(lo, hi + 1, step):
                scale.add_mark(v, Gtk.PositionType.BOTTOM, None)
        if mark:
            scale.add_mark(mark, Gtk.PositionType.BOTTOM, None)
        lbl = None
        if fmt:
            lbl = Gtk.Label(label=fmt(self.ccfg[key]), width_chars=7, xalign=1)
            lbl.add_css_class("dim-label")
            lbl.add_css_class("numeric")
            row.add_suffix(lbl)
        row.add_suffix(scale)

        def changed(s):
            v = int(round(s.get_value()))
            if lbl:
                lbl.set_label(fmt(v))
            if self.ccfg[key] != v:
                self.ccfg[key] = v
                self._schedule_color()
        scale.connect("value-changed", changed)
        group.add(row)
        return row, scale, lbl

    def _sync_color_ui(self):
        mode = self.ccfg["mode"]
        set_radio(self.mode_checks, mode)
        self.vivid_row.set_visible(mode == "vivid")
        self.eye_row.set_visible(mode == "eyecare")
        self.temp_row.set_visible(mode == "manual")
        for r in self.rgb_rows:
            r.set_visible(mode == "manual")

    def _on_mode(self, key):
        self.ccfg["mode"] = key
        self._sync_color_ui()
        self._schedule_color(toast=f"Modo de color: {next(t for k, t, *_ in self.MODES if k == key)}")

    def _reset_color(self, *_):
        self.ccfg = dict(self.DEFAULT_COLOR)
        for scale, key in ((self.vivid_scale, "vivid"), (self.eye_scale, "eye"), (self.temp_scale, "temp"),
                           *zip(self.rgb_scales, "rgb")):
            scale.set_value(self.ccfg[key])
        self._sync_color_ui()
        self._schedule_color(toast="Colores restablecidos")

    def _schedule_color(self, toast=None):
        if self._apply_src:
            GLib.source_remove(self._apply_src)
        self._pending_toast = toast or self._pending_toast

        def go():
            self._apply_src = 0
            msg, self._pending_toast = self._pending_toast, None
            self._apply_color(msg)
            return False
        self._apply_src = GLib.timeout_add(250, go)

    # modo de color del monitor (org.gnome.Mutter.DisplayConfig)
    def _display_config(self):
        return Gio.DBusProxy.new_for_bus_sync(
            Gio.BusType.SESSION, Gio.DBusProxyFlags.NONE, None, "org.gnome.Mutter.DisplayConfig",
            "/org/gnome/Mutter/DisplayConfig", "org.gnome.Mutter.DisplayConfig", None)

    def _monitor_color_mode(self):
        """(modo actual, modos soportados) de la pantalla integrada; (None, []) si no se puede."""
        if not self.panel:
            return None, []
        try:
            _, monitors, _, _ = self._display_config().call_sync(
                "GetCurrentState", None, Gio.DBusCallFlags.NO_AUTO_START, 3000, None).unpack()
        except GLib.Error:
            return None, []
        for spec, _modes, props in monitors:
            if spec[0] == self.panel.connector:
                return props.get("color-mode"), list(props.get("supported-color-modes", []))
        return None, []

    def _set_monitor_color_mode(self, value):
        proxy = self._display_config()
        serial, monitors, logical, props = proxy.call_sync(
            "GetCurrentState", None, Gio.DBusCallFlags.NO_AUTO_START, 3000, None).unpack()
        current = {}
        for spec, modes, mprops in monitors:
            if spec[0] == self.panel.connector and mprops.get("color-mode") == value:
                return  # ya está así
            mode_id = next((m[0] for m in modes if m[6].get("is-current")), None)
            opts = {}
            if "color-mode" in mprops:
                opts["color-mode"] = GLib.Variant("u", value if spec[0] == self.panel.connector
                                                  else mprops["color-mode"])
            if "rgb-range" in mprops:
                opts["rgb-range"] = GLib.Variant("u", mprops["rgb-range"])
            current[tuple(spec)] = (spec[0], mode_id, opts)
        # Se conserva todo lo demás tal cual (posición, escala, rotación, resolución, Hz)
        lms = [(x, y, scale, transform, primary, [current[tuple(sp)] for sp in specs])
               for x, y, scale, transform, primary, specs, _lp in logical]
        out_props = {}
        if props.get("supports-changing-layout-mode"):
            out_props["layout-mode"] = GLib.Variant("u", props.get("layout-mode", 1))
        proxy.call_sync("ApplyMonitorsConfig",
                        GLib.Variant("(uua(iiduba(ssa{sv}))a{sv})", (serial, 2, lms, out_props)),
                        Gio.DBusCallFlags.NO_AUTO_START, 5000, None)

    # colord
    def _find_display(self):
        try:
            (paths,) = dbus_call(self.CM, "/org/freedesktop/ColorManager", self.CM,
                                 "GetDevicesByKind", GLib.Variant("(s)", ("display",)), "(ao)")
        except GLib.Error:
            return None
        for p in paths:
            if dbus_get(self.CM, p, self.CM + ".Device", "Embedded"):
                return p
        return paths[0] if paths else None

    def _profile_file(self, path):
        return dbus_get(self.CM, path, self.CM + ".Profile", "Filename") or ""

    def _device_profiles(self):
        if not self._display:
            return []
        return dbus_get(self.CM, self._display, self.CM + ".Device", "Profiles") or []

    def _detect_color_state(self, color_mode):
        profiles = self._device_profiles()
        for p in profiles:
            if "/edid-" in self._profile_file(p):
                self._native_profile = p
        current = os.path.basename(self._profile_file(profiles[0])) if profiles else ""
        mode = self.ccfg["mode"]
        if mode not in {k for k, *_ in self.MODES} or (mode == "srgb" and not self.can_srgb):
            mode = "normal"
        uses_profile = mode in ("vivid", "eyecare", "manual")
        if uses_profile and not current.startswith("asuslin-"):
            mode = "normal"  # alguien quitó el perfil: lo real es el perfil de fábrica
        if color_mode == self.COLOR_MODE_SDR_NATIVE and self.can_srgb and not uses_profile:
            mode = "srgb"
        elif color_mode == self.COLOR_MODE_DEFAULT and mode == "srgb":
            mode = "normal"
        self.ccfg["mode"] = mode

    def _color_curve(self):
        """(ganancias R,G,B lineales, contraste) del modo actual."""
        c = self.ccfg
        if c["mode"] == "vivid":
            return [1.0, 1.0, 1.0], 0.05 * c["vivid"]
        if c["mode"] == "eyecare":
            return AC.temperature_gains(self.panel.matrix(), self.EYE_KELVIN.get(c["eye"], 5000)), 0.0
        if c["mode"] == "manual":
            t = AC.temperature_gains(self.panel.matrix(), c["temp"])
            return [t[0] * c["r"] / 100, t[1] * c["g"] / 100, t[2] * c["b"] / 100], 0.0
        return [1.0, 1.0, 1.0], 0.0

    def _apply_color(self, toast=None):
        if not (self.panel and self._display and AC and AC.LCMS):
            return
        os.makedirs(os.path.dirname(self.COLOR_CFG), exist_ok=True)
        with open(self.COLOR_CFG, "w") as f:
            json.dump(self.ccfg, f)

        if self.can_srgb:
            try:
                self._set_monitor_color_mode(self.COLOR_MODE_SDR_NATIVE if self.ccfg["mode"] == "srgb"
                                             else self.COLOR_MODE_DEFAULT)
            except GLib.Error as e:
                self.toast(f"No se pudo cambiar la gama de color: {e.message[:80]}")

        gains, contrast = self._color_curve()
        try:
            if not AC.needs_profile(gains, contrast) and self._native_profile:
                self._make_default(self._native_profile)
                self._cleanup_profiles(keep=None)
                if toast:
                    self.toast(toast)
                return
            path = AC.build_profile(self.panel, gains, contrast, title=f"Asuslin {self.ccfg['mode']}")
        except (GLib.Error, RuntimeError, OSError) as e:
            self.toast(f"No se pudo cambiar el color: {str(e)[:80]}")
            return
        self._wait_and_apply(path, toast, 0)

    def _wait_and_apply(self, path, toast, tries):
        # colord importa solo los .icc nuevos de ~/.local/share/icc; esperamos a que aparezca
        try:
            (prof,) = dbus_call(self.CM, "/org/freedesktop/ColorManager", self.CM, "FindProfileByFilename",
                                GLib.Variant("(s)", (path,)), "(o)")
        except GLib.Error:
            if tries < 40:
                GLib.timeout_add(100, lambda: self._wait_and_apply(path, toast, tries + 1) and False)
            else:
                self.toast("colord no cargó el perfil de color")
            return
        try:
            try:
                dbus_call(self.CM, self._display, self.CM + ".Device", "AddProfile",
                          GLib.Variant("(so)", ("hard", prof)))
            except GLib.Error:
                pass  # ya estaba agregado
            self._make_default(prof)
            self._cleanup_profiles(keep=prof)
            if toast:
                self.toast(toast)
        except GLib.Error as e:
            self.toast(f"No se pudo cambiar el color: {e.message[:80]}")

    def _make_default(self, prof):
        dbus_call(self.CM, self._display, self.CM + ".Device", "MakeProfileDefault", GLib.Variant("(o)", (prof,)))

    def _cleanup_profiles(self, keep):
        """Quita de la pantalla y borra los perfiles viejos que generó Asuslin."""
        keep_file = self._profile_file(keep) if keep else None
        for p in self._device_profiles():
            f = self._profile_file(p)
            if os.path.basename(f).startswith("asuslin-") and p != keep:
                try:
                    dbus_call(self.CM, self._display, self.CM + ".Device", "RemoveProfile",
                              GLib.Variant("(o)", (p,)))
                except GLib.Error:
                    pass
        for f in glob.glob(os.path.join(GLib.get_user_data_dir(), "icc", "asuslin-*.icc")):
            if f != keep_file:
                try:
                    os.remove(f)
                except OSError:
                    pass


class DispositivosPage(Page):
    title, icon = "Dispositivos", "preferences-system-devices-symbolic"
    KBD = ("org.freedesktop.UPower", "/org/freedesktop/UPower/KbdBacklight", "org.freedesktop.UPower.KbdBacklight")
    FP = ("net.reactivated.Fprint", "/net/reactivated/Fprint/Manager", "net.reactivated.Fprint.Manager")

    def __init__(self, win):
        super().__init__(win)
        self.bat = power_supply("Battery")
        self.ac = power_supply("Mains")
        self.rows = {}
        groups = [
            ("Pantalla y entrada", [
                ("screen", "Pantalla", "video-display-symbolic"),
                ("keyboard", "Teclado", "input-keyboard-symbolic"),
                ("touchpad", "Touchpad", "input-touchpad-symbolic"),
            ]),
            ("Audio y cámara", [
                ("speakers", "Bocinas", "audio-speakers-symbolic"),
                ("mic", "Micrófono", "audio-input-microphone-symbolic"),
                ("camera", "Cámara web", "camera-web-symbolic"),
            ]),
            ("Conexiones", [
                ("wifi", "Wi-Fi", "network-wireless-symbolic"),
                ("bt", "Bluetooth", "bluetooth-symbolic"),
            ]),
            ("Seguridad y energía", [
                ("finger", "Lector de huellas", icon("fingerprint-symbolic", "auth-fingerprint-symbolic")),
                ("battery", "Batería", "battery-full-symbolic"),
                ("charger", "Cargador", "ac-adapter-symbolic"),
                ("disk", "Disco", "drive-harddisk-solidstate-symbolic"),
            ]),
        ]
        self.kbd_scale = None
        for gtitle, items in groups:
            g = Adw.PreferencesGroup(title=gtitle)
            for key, title, ic in items:
                row = Adw.ActionRow(title=title)
                row.add_prefix(Gtk.Image.new_from_icon_name(ic))
                p = pill("…", "off")
                row.add_suffix(p)
                g.add(row)
                self.rows[key] = (row, p)
                if key == "keyboard":
                    self._add_kbd_light(g)
            self.add(g)

        self.usb_group = Adw.PreferencesGroup(title="USB conectados")
        self.usb_rows = []
        self.add(self.usb_group)

        self._finger = None
        self._check_fingerprint()

    def _add_kbd_light(self, g):
        try:
            (mx,) = dbus_call(*self.KBD, "GetMaxBrightness", None, "(i)")
        except GLib.Error:
            return
        if mx <= 0:
            return
        row = Adw.ActionRow(title="Luz del teclado")
        row.add_prefix(Gtk.Image.new_from_icon_name("keyboard-brightness-symbolic"))
        self.kbd_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, mx, 1)
        self.kbd_scale.set_draw_value(False)
        self.kbd_scale.set_size_request(180, -1)
        self.kbd_scale.set_valign(Gtk.Align.CENTER)
        for i in range(mx + 1):
            self.kbd_scale.add_mark(i, Gtk.PositionType.BOTTOM, None)
        self.kbd_scale.connect("value-changed", self._set_kbd)
        row.add_suffix(self.kbd_scale)
        g.add(row)
        self._kbd_quiet = False

    def _set_kbd(self, s):
        if self._kbd_quiet:
            return
        try:
            dbus_call(*self.KBD, "SetBrightness", GLib.Variant("(i)", (int(round(s.get_value())),)))
        except GLib.Error as e:
            self.toast(f"No se pudo cambiar la luz: {e.message[:60]}")

    def _check_fingerprint(self):
        if not dbus_has(self.FP[0]):
            self._finger = "missing"
            return
        try:
            (devs,) = dbus_call(*self.FP, "GetDevices", None, "(ao)")
        except GLib.Error:
            devs = []
        if not devs:
            self._finger = "none"
            return

        def done(_ok, out):
            self._finger = len(re.findall(r"^\s*- #\d+", out, re.M))
            self.refresh()
        run_async(["fprintd-list", GLib.get_user_name()], done)

    def _set(self, key, kind, text, sub=""):
        row, p = self.rows[key]
        set_pill(p, text, kind)
        row.set_subtitle(sub)

    def _audio(self, kind, key):
        if not shutil.which("pactl"):
            self._set(key, "off", "Desconocido", "Falta pactl")
            return
        default = run(["pactl", f"get-default-{kind}"])
        if not default or default.startswith("auto_null"):
            self._set(key, "bad", "No detectado")
            return
        desc, muted, vol = default, False, None
        try:
            for dev in json.loads(run(["pactl", "--format=json", "list", f"{kind}s"]) or "[]"):
                if dev.get("name") == default:
                    desc = dev.get("description", default)
                    muted = dev.get("mute", False)
                    vols = [int(v["value_percent"].rstrip("%")) for v in dev.get("volume", {}).values()]
                    vol = max(vols) if vols else None
                    break
        except (ValueError, KeyError):
            pass
        sub = desc + (f" · volumen {vol} %" if vol is not None else "")
        self._set(key, "warn" if muted else "ok", "Silenciado" if muted else "Funciona", sub)

    def refresh(self):
        # USB: removable = puerto externo; fixed = integrado en la laptop
        usb_ext, cam_usb = [], None
        for d in glob.glob("/sys/bus/usb/devices/*"):
            vid, pid = rd(f"{d}/idVendor"), rd(f"{d}/idProduct")
            if not (vid and pid) or rd(f"{d}/bDeviceClass") == "09":
                continue
            name = rd(f"{d}/product") or rd(f"{d}/manufacturer") or "Dispositivo USB"
            ifclasses = {rd(i) for i in glob.glob(f"{d}/*:*/bInterfaceClass")}
            if "0e" in ifclasses and rd(f"{d}/removable") != "removable":
                cam_usb = name
            if rd(f"{d}/removable") == "removable":
                usb_ext.append((name, f"{vid}:{pid}"))

        bl = (glob.glob("/sys/class/backlight/*") or [None])[0]
        if bl:
            b, m = rd_int(f"{bl}/brightness", 0), rd_int(f"{bl}/max_brightness", 1)
            self._set("screen", "ok", "Funciona", f"Brillo {round(b * 100 / max(m, 1))} %")
        else:
            self._set("screen", "warn", "Sin control de brillo")

        inputs = rd("/proc/bus/input/devices") or ""
        self._set("keyboard", "ok", "Funciona")
        name = re.search(r'Name="([^"]*(?:Touchpad|TouchPad|touchpad)[^"]*)"', inputs)
        if name:
            self._set("touchpad", "ok", "Funciona", name.group(1))
        else:
            self._set("touchpad", "bad", "No detectado")
        if self.kbd_scale:
            try:
                (kb,) = dbus_call(*self.KBD, "GetBrightness", None, "(i)")
                self._kbd_quiet = True
                self.kbd_scale.set_value(kb)
                self._kbd_quiet = False
            except GLib.Error:
                pass

        self._audio("sink", "speakers")
        self._audio("source", "mic")

        if cam_usb or glob.glob("/dev/video*"):
            self._set("camera", "ok", "Funciona", cam_usb or "")
        else:
            self._set("camera", "off", "No detectada",
                      "Puede estar desactivada con la tecla de cámara (ej. F10) o en la BIOS")

        rfk = {}
        try:
            for d in json.loads(run(["rfkill", "-J"]) or "{}").get("rfkilldevices", []):
                rfk[d["type"]] = d["soft"] == "blocked" or d["hard"] == "blocked"
        except (ValueError, KeyError):
            pass
        state, ssid, has_wifi = "", "", False
        for line in run(["nmcli", "-t", "-f", "TYPE,STATE,CONNECTION", "device"]).splitlines():
            parts = line.split(":")
            if parts[0] == "wifi":
                has_wifi, state, ssid = True, parts[1], ":".join(parts[2:])
                break
        if rfk.get("wlan"):
            self._set("wifi", "off", "Apagado")
        elif state.startswith(("connected", "conectado")):
            self._set("wifi", "ok", "Conectado", ssid)
        elif has_wifi or "wlan" in rfk:
            self._set("wifi", "warn", "Sin conexión")
        else:
            self._set("wifi", "bad", "No detectado")
        if "bluetooth" not in rfk:
            self._set("bt", "bad", "No detectado")
        elif rfk["bluetooth"]:
            self._set("bt", "off", "Apagado", "Funciona, solo está desactivado")
        else:
            self._set("bt", "ok", "Encendido")

        f = self._finger
        if f == "missing":
            self._set("finger", "off", "Sin fprintd", "Instala fprintd para usar el lector de huellas")
        elif f == "none":
            self._set("finger", "off", "No detectado", "Tu laptop no tiene lector o no es compatible")
        elif f is None:
            self._set("finger", "off", "Revisando…")
        elif f:
            self._set("finger", "ok", "Funciona", f"{f} huella(s) registrada(s)")
        else:
            self._set("finger", "warn", "Sin huellas", "Regístralas en Configuración → Usuarios")

        if self.bat:
            cap = rd_int(f"{self.bat}/capacity", 0)
            full = rd_int(f"{self.bat}/energy_full") or rd_int(f"{self.bat}/charge_full") or 0
            design = rd_int(f"{self.bat}/energy_full_design") or rd_int(f"{self.bat}/charge_full_design") or 0
            sub = f"{cap} %" + (f" · salud {round(full * 100 / design)} %" if design else "")
            self._set("battery", "ok", "Funciona", sub)
        else:
            self._set("battery", "bad", "No detectada")
        ac = bool(self.ac) and rd_int(f"{self.ac}/online", 0) == 1
        self._set("charger", "ok" if ac else "off", "Conectado" if ac else "Desconectado")

        d, model, _ = main_disk()
        if model:
            t = None
            for h, name in hwmons():
                if name == "nvme" and os.path.realpath(f"{h}/device").startswith(
                        os.path.realpath(f"{d}/device")):
                    t = (rd_int(f"{h}/temp1_input") or 0) / 1000 or None
            self._set("disk", "ok", "Funciona", model + (f" · {t:.0f} °C" if t else ""))
        else:
            self._set("disk", "bad", "No detectado")

        for r in self.usb_rows:
            self.usb_group.remove(r)
        self.usb_rows = []
        if not usb_ext:
            r = Adw.ActionRow(title="Ninguno conectado")
            r.add_css_class("dim-label")
            self.usb_rows.append(r)
        for name, ids in sorted(usb_ext):
            r = Adw.ActionRow(title=name, subtitle=ids)
            r.add_prefix(Gtk.Image.new_from_icon_name("media-removable-symbolic"))
            r.add_suffix(pill("Conectado", "ok"))
            self.usb_rows.append(r)
        for r in self.usb_rows:
            self.usb_group.add(r)


class SonidoPage(Page):
    title, icon = "Sonido", "audio-speakers-symbolic"
    EE_AUTOSTART = os.path.join(GLib.get_user_config_dir(), "autostart", "easyeffects-service.desktop")

    def __init__(self, win):
        super().__init__(win)
        self.spk = AU.detect_speakers()
        self.cfg = AU.load_settings()
        self._live_src = 0
        self._quiet = False
        ok, why = AU.available()

        # ── Detección de bocinas ──
        s = self.spk
        g = Adw.PreferencesGroup(title="Tus bocinas")
        row = Adw.ActionRow(title=f"Bocinas {s['brand']}" if s["brand"] else "Bocinas integradas",
                            subtitle=s["model"])
        row.add_prefix(Gtk.Image.new_from_icon_name("audio-speakers-symbolic"))
        if s["brand"]:
            row.add_suffix(pill(f"Certificadas {s['brand']}" if "Harman" in s["brand"] else s["brand"], "ok"))
        g.add(row)
        amps = ", ".join(f"{n} × {name}" for name, n in s["amps"])
        g.add(info_row("Bocinas", (f"{s['speakers']} (estéreo)" if s["speakers"] == 2 else f"{s['speakers']}")
                       + (f" · amplificadores: {amps}" if amps else " · sin amplificador inteligente detectado"),
                       "audio-card-symbolic"))
        if s["codec"]:
            g.add(info_row("Chip de audio", s["codec"], "media-flash-symbolic"))
        prof = AU.SPEAKER_PROFILES[s["profile"]]
        g.set_description("La marca se deduce del modelo de la laptop: el hardware de audio no la reporta.")
        self.add(g)

        # ── Encendido ──
        g = Adw.PreferencesGroup(
            title="Sonido espacial",
            description="Sonido envolvente, graves y voces más claras para las bocinas y los audífonos. "
                        "Funciona solo con Asuslin y PipeWire, sin EasyEffects. HDMI no se modifica.")
        self.sw = Adw.SwitchRow(title="Activar sonido espacial")
        self.sw.add_prefix(Gtk.Image.new_from_icon_name(icon("audio-speakers-symbolic")))
        self.state_pill = pill("…", "off")
        self.sw.add_suffix(self.state_pill)
        self.sw.set_active(self.cfg["enabled"])
        self.sw.connect("notify::active", self._toggle)
        g.add(self.sw)
        self.style_keys = list(AU.STYLES)
        self.style_row = Adw.ComboRow(title="Estilo de sonido",
                                      model=Gtk.StringList.new([AU.STYLES[k][0] for k in self.style_keys]))
        self.style_row.add_prefix(Gtk.Image.new_from_icon_name(icon("multimedia-equalizer-symbolic",
                                                                     "audio-x-generic-symbolic")))
        self.style_row.connect("notify::selected", self._on_style)
        self.style_row.set_visible(AU.has_zenbook())
        g.add(self.style_row)
        self.corr = Adw.SwitchRow(title=f"Corrección para bocinas {prof['name']}", subtitle=prof["about"])
        self.corr.add_prefix(Gtk.Image.new_from_icon_name(icon("object-select-symbolic", "emblem-ok-symbolic")))
        self.corr.set_active(self.cfg.get("correction", True))
        self.corr.connect("notify::active", self._on_corr)
        g.add(self.corr)
        self.boost = None
        if AU.has_dsp():
            row = Adw.ActionRow(title="Volumen extra",
                                subtitle="Solo bocinas: más fuerte sin distorsión gracias a un limitador")
            row.add_prefix(Gtk.Image.new_from_icon_name("audio-volume-high-symbolic"))
            self.boost = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 5)
            self.boost.set_draw_value(False)
            self.boost.set_size_request(200, -1)
            self.boost.set_valign(Gtk.Align.CENTER)
            self.boost_lbl = Gtk.Label(width_chars=7, xalign=1)
            self.boost_lbl.add_css_class("dim-label")
            self.boost_lbl.add_css_class("numeric")
            row.add_suffix(self.boost_lbl)
            row.add_suffix(self.boost)
            self.boost.connect("value-changed", self._on_boost)
            self.boost_row = row
            g.add(row)
        self.hp = None
        if AU.has_dsp():
            self.hp = Adw.SwitchRow(
                title="También en audífonos",
                subtitle="Sonido binaural: los audífonos suenan como bocinas frente a ti. "
                         "Con jack, adaptador USB-C o Bluetooth; no sube el volumen.")
            self.hp.add_prefix(Gtk.Image.new_from_icon_name(icon("audio-headphones-symbolic",
                                                                 "audio-headset-symbolic")))
            self.hp.set_active(self.cfg.get("headphones", True))
            self.hp.connect("notify::active", self._on_hp)
            g.add(self.hp)
        self.ee_row = Adw.ActionRow(
            title="EasyEffects está abierto",
            subtitle="Procesaría el sonido otra vez encima de Asuslin. Ciérralo para usar el sonido espacial.")
        self.ee_row.add_prefix(Gtk.Image.new_from_icon_name("dialog-warning-symbolic"))
        btn = Gtk.Button(label="Cerrar EasyEffects", valign=Gtk.Align.CENTER)
        btn.add_css_class("destructive-action")
        btn.connect("clicked", self._close_ee)
        self.ee_row.add_suffix(btn)
        self.ee_row.set_visible(False)
        g.add(self.ee_row)
        if not ok:
            g.set_description(f"No disponible: {why}.")
            g.set_sensitive(False)
        self.add(g)

        # ── Modo ──
        self.modes_group = Adw.PreferencesGroup(title="Modo")
        self.auto = Adw.SwitchRow(title="Automático",
                                  subtitle="Elige el modo según lo que se está reproduciendo")
        self.auto.add_prefix(Gtk.Image.new_from_icon_name(icon("starred-symbolic", "emblem-system-symbolic")))
        self.auto.connect("notify::active", self._on_auto)
        self.modes_group.add(self.auto)
        self.view_mode = self.cfg["mode"]
        self.mode_checks = radio_rows(self.modes_group, [(k, m["name"], m["sub"], icon(m["icon"], "audio-x-generic-symbolic"))
                                                         for k, m in AU.MODES.items()], self._on_mode)
        self.add(self.modes_group)

        # ── Ajustes del modo ──
        self.adj_group = Adw.PreferencesGroup(title="Ajustes")
        reset = Gtk.Button(icon_name="edit-undo-symbolic", tooltip_text="Restablecer este modo", valign=Gtk.Align.CENTER)
        reset.add_css_class("flat")
        reset.connect("clicked", self._reset_mode)
        self.adj_group.set_header_suffix(reset)
        self.scales = {}
        for key, title, ic in (("spatial", "Espacialidad", "object-flip-horizontal-symbolic"),
                               ("bass", "Graves", "audio-volume-high-symbolic"),
                               ("voice", "Claridad de voz", "user-available-symbolic")):
            row = Adw.ActionRow(title=title)
            row.add_prefix(Gtk.Image.new_from_icon_name(icon(ic, "audio-x-generic-symbolic")))
            sc = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 5)
            sc.set_draw_value(False)
            sc.set_size_request(200, -1)
            sc.set_valign(Gtk.Align.CENTER)
            lbl = Gtk.Label(width_chars=5, xalign=1)
            lbl.add_css_class("dim-label")
            lbl.add_css_class("numeric")
            row.add_suffix(lbl)
            row.add_suffix(sc)
            sc.connect("value-changed", self._on_scale, key, lbl)
            self.adj_group.add(row)
            self.scales[key] = (sc, lbl)

        self.lev = None
        if AU.has_dsp():
            self.lev = Adw.SwitchRow(title="Nivelador de volumen",
                                     subtitle="Sube las partes bajas y baja las fuertes (diálogos y explosiones)")
            self.lev.add_prefix(Gtk.Image.new_from_icon_name(icon("view-continuous-symbolic",
                                                                  "audio-volume-medium-symbolic")))
            self.lev.connect("notify::active", self._on_lev)
            self.adj_group.add(self.lev)

        self.tone_keys = list(AU.TONES)
        self.tone_row = Adw.ComboRow(title="Ecualizador",
                                     model=Gtk.StringList.new([AU.TONES[k][0] for k in self.tone_keys]))
        self.tone_row.add_prefix(Gtk.Image.new_from_icon_name(icon("multimedia-equalizer-symbolic",
                                                                   "org.gnome.Settings-sound-symbolic",
                                                                   "audio-x-generic-symbolic")))
        self.tone_row.connect("notify::selected", self._on_tone)
        self.adj_group.add(self.tone_row)

        # Ecualizador de 10 bandas (solo en «Personalizado»)
        self.eq_row = Adw.PreferencesRow(activatable=False)
        box = Gtk.Box(spacing=4, homogeneous=True, margin_top=12, margin_bottom=8, margin_start=8, margin_end=8)
        self.eq_scales = []
        for i, f in enumerate(AU.EQ_FREQS):
            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            val = Gtk.Label()
            val.add_css_class("caption")
            val.add_css_class("dim-label")
            val.add_css_class("numeric")
            sc = Gtk.Scale.new_with_range(Gtk.Orientation.VERTICAL, -12, 12, 0.5)
            sc.set_inverted(True)
            sc.set_has_origin(False)  # sin relleno: el 0 dB queda al centro
            sc.set_draw_value(False)
            sc.set_size_request(-1, 150)
            sc.add_mark(0, Gtk.PositionType.RIGHT, None)
            sc.connect("value-changed", self._on_eq, i, val)
            name = Gtk.Label(label=f"{f // 1000}k" if f >= 1000 else str(f))
            name.add_css_class("caption")
            col.append(val)
            col.append(sc)
            col.append(name)
            box.append(col)
            self.eq_scales.append((sc, val))
        self.eq_row.set_child(box)
        self.adj_group.add(self.eq_row)
        self.add(self.adj_group)

        self._sync_ui()
        # Si estaba activado pero el servicio no corre (p. ej. se actualizó Asuslin), lo arranca.
        if ok and self.cfg["enabled"] and not AU.is_running():
            self._start()

    # ── estado ──
    def _mode(self):
        """Ajustes del modo que se está viendo (en automático, el que eligió la detección)."""
        return self.cfg["modes"][self.view_mode]

    def _sync_ui(self):
        self._quiet = True
        st = AU.style(self.cfg)
        zen = st == "zenbook"
        self.style_row.set_selected(self.style_keys.index(st))
        self.style_row.set_subtitle(AU.STYLES[st][1])
        # En el estilo Zenbook los modos y ajustes no aplican: el preset suena siempre igual.
        for w in (self.modes_group, self.adj_group, self.corr):
            w.set_visible(not zen)
        if self.boost:
            self.boost_row.set_visible(not zen)
        if self.hp:
            self.hp.set_subtitle("El mismo preset Zenbook también en los audífonos (jack, USB-C o Bluetooth)."
                                 if zen else
                                 "Sonido binaural: los audífonos suenan como bocinas frente a ti. "
                                 "Con jack, adaptador USB-C o Bluetooth; no sube el volumen.")
        if not self.cfg.get("auto"):
            self.view_mode = self.cfg["mode"]
        m = self._mode()
        self.auto.set_active(bool(self.cfg.get("auto")))
        set_radio(self.mode_checks, self.view_mode)
        self.adj_group.set_title(f"Ajustes de {AU.MODES[self.view_mode]['name']}")
        if self.lev:
            self.lev.set_active(bool(m.get("leveler")))
        if self.boost:
            b = self.cfg.get("boost", 50)
            self.boost.set_value(b)
            self.boost_lbl.set_label(f"+{8 * b / 100:.1f} dB")
        for key, (sc, lbl) in self.scales.items():
            sc.set_value(m[key])
            lbl.set_label(f"{m[key]:.0f} %")
        self.tone_row.set_selected(self.tone_keys.index(m["tone"]) if m["tone"] in self.tone_keys else 0)
        self.eq_row.set_visible(m["tone"] == "custom")
        for (sc, val), g in zip(self.eq_scales, m["eq"]):
            sc.set_value(g)
            val.set_label(f"{g:+g}" if g else "0")
        on = self.cfg["enabled"]
        self.modes_group.set_sensitive(on)
        self.adj_group.set_sensitive(on)
        self.corr.set_sensitive(on)
        if self.hp:
            self.hp.set_sensitive(on)
            self.hp.set_active(self.cfg.get("headphones", True))
        self._quiet = False

    def _changed(self, restart=False):
        """Guarda y aplica en vivo (con una pequeña espera para no saturar mientras se arrastra)."""
        AU.save_settings(self.cfg)
        if not self.cfg["enabled"]:
            return
        if self._live_src:
            GLib.source_remove(self._live_src)

        def apply():
            self._live_src = 0
            # La configuración en disco también se actualiza, para que al reiniciar quede igual.
            AU.write_files(self.cfg, self.spk["profile"], self.spk["sink"])
            if not AU.set_live(self.cfg, self.spk["profile"], mode=self.view_mode):
                self._start()
            return False
        self._live_src = GLib.timeout_add(120, apply)

    def _start(self):
        self.spk["sink"] = AU._speaker_sink() or self.spk["sink"]
        ok, err = AU.start(self.cfg, self.spk["profile"], self.spk["sink"])
        if not ok:
            self.toast(f"No se pudo iniciar el sonido espacial: {err[:60]}")
        return ok

    # ── eventos ──
    def _toggle(self, row, _):
        if self._quiet:
            return
        self.cfg["enabled"] = row.get_active()
        AU.save_settings(self.cfg)
        if self.cfg["enabled"]:
            if AU.easyeffects_running():
                self.toast("Cierra EasyEffects para que no procese el sonido dos veces")
            if self._start():
                self.toast("Sonido espacial activado")
        else:
            AU.stop()
            self.toast("Sonido espacial desactivado")
        self._sync_ui()
        self.refresh()

    def _on_style(self, row, _):
        if self._quiet:
            return
        self.cfg["style"] = self.style_keys[row.get_selected()]
        AU.save_settings(self.cfg)
        self._sync_ui()
        # La cadena cambia de forma: hay que reiniciar el servicio, no basta con ajustar valores.
        if self.cfg["enabled"] and self._start():
            self.toast(f"Estilo: {AU.STYLES[self.cfg['style']][0]}")
        self.refresh()

    def _on_corr(self, row, _):
        if not self._quiet:
            self.cfg["correction"] = row.get_active()
            self._changed()

    def _on_mode(self, key):
        if self._quiet:
            return
        # Elegir un modo a mano apaga el automático.
        self.cfg["auto"] = False
        self.cfg["mode"] = key
        self._sync_ui()
        self._changed()

    def _on_auto(self, row, _):
        if self._quiet:
            return
        self.cfg["auto"] = row.get_active()
        if not self.cfg["auto"]:
            self.cfg["mode"] = self.view_mode  # se queda en el modo que estaba sonando
        self._sync_ui()
        self._changed()
        self.refresh()

    def _on_hp(self, row, _):
        if not self._quiet:
            self.cfg["headphones"] = row.get_active()
            self._changed()  # el servicio automático conecta o desconecta los audífonos

    def _on_lev(self, row, _):
        if not self._quiet:
            self._mode()["leveler"] = row.get_active()
            self._changed()

    def _on_boost(self, sc):
        v = int(round(sc.get_value()))
        self.boost_lbl.set_label(f"+{8 * v / 100:.1f} dB")
        if not self._quiet and self.cfg.get("boost") != v:
            self.cfg["boost"] = v
            self._changed()

    def _on_scale(self, sc, key, lbl):
        v = int(round(sc.get_value()))
        lbl.set_label(f"{v} %")
        if not self._quiet and self._mode()[key] != v:
            self._mode()[key] = v
            self._changed()

    def _on_tone(self, row, _):
        if self._quiet:
            return
        self._mode()["tone"] = self.tone_keys[row.get_selected()]
        self.eq_row.set_visible(self._mode()["tone"] == "custom")
        self._changed()

    def _on_eq(self, sc, i, val):
        v = round(sc.get_value() * 2) / 2
        val.set_label(f"{v:+g}" if v else "0")
        if not self._quiet and self._mode()["eq"][i] != v:
            self._mode()["eq"][i] = v
            self._changed()

    def _reset_mode(self, *_):
        self.cfg["modes"][self.view_mode] = AU.default_mode(self.view_mode)
        self._sync_ui()
        self._changed()
        self.toast(f"Modo {AU.MODES[self.view_mode]['name']} restablecido")

    def _close_ee(self, *_):
        run(["flatpak", "kill", "com.github.wwmm.easyeffects"])
        run(["pkill", "-x", "easyeffects"])
        # Quita su inicio automático para que no vuelva a abrirse al iniciar sesión.
        if os.path.exists(self.EE_AUTOSTART):
            try:
                with open(self.EE_AUTOSTART) as f:
                    text = f.read()
                if "X-GNOME-Autostart-enabled=false" not in text:
                    with open(self.EE_AUTOSTART, "a") as f:
                        f.write("\nX-GNOME-Autostart-enabled=false\nHidden=true\n")
            except OSError:
                pass
        self.toast("EasyEffects cerrado y quitado del inicio automático")
        GLib.timeout_add(800, lambda: (self.refresh(), False)[1])

    def refresh(self):
        self.ee_row.set_visible(AU.easyeffects_running())
        if not self.cfg["enabled"]:
            set_pill(self.state_pill, "Apagado", "off")
            self.sw.set_subtitle("")
            return
        if not AU.is_running():
            set_pill(self.state_pill, "Detenido", "bad")
            self.sw.set_subtitle("El servicio no está corriendo: apágalo y vuelve a encenderlo")
            return
        st = AU.read_status()
        mode_txt = f"modo {AU.MODES[self.view_mode]['name']}" + (" (automático)" if self.cfg.get("auto") else "")
        if AU.style(self.cfg) == "zenbook":
            mode_txt = "preset Zenbook"
        kind = st.get("output")
        if kind == "headphones" and st.get("headphones_active"):
            set_pill(self.state_pill, "Audífonos", "ok")
            self.sw.set_subtitle(f"{st.get('output_name', 'Audífonos')} · {mode_txt}")
        elif kind == "headphones":
            set_pill(self.state_pill, "En espera", "warn")
            self.sw.set_subtitle(f"Suenan los audífonos ({st.get('output_name', '')}): "
                                 "activa «También en audífonos» para aplicarlo")
        elif kind == "other":
            set_pill(self.state_pill, "En espera", "warn")
            self.sw.set_subtitle(f"Ahora suena {st.get('output_name') or 'otra salida'} (HDMI u otra): "
                                 "se aplica a las bocinas y audífonos")
        else:
            set_pill(self.state_pill, "Activo", "ok")
            self.sw.set_subtitle(f"Bocinas · {mode_txt}")
        if self.cfg.get("auto"):
            mode = st.get("mode")
            if mode in AU.MODES and mode != self.view_mode:
                self.view_mode = mode
                self._sync_ui()
            if st.get("playing"):
                self.auto.set_subtitle(f"Ahora: {AU.MODES[self.view_mode]['name']} · {st.get('why', '')}")
            else:
                self.auto.set_subtitle("Elige el modo según lo que se está reproduciendo · nada suena ahora")
        else:
            self.auto.set_subtitle("Elige el modo según lo que se está reproduciendo")


# ───────────────────────── ventana ─────────────────────────

class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Asuslin")
        self.set_default_size(960, 700)
        self.set_size_request(360, 400)

        self.toasts = Adw.ToastOverlay()
        self.split = Adw.NavigationSplitView(min_sidebar_width=220, max_sidebar_width=260)
        self.toasts.set_child(self.split)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        vendor = rd("/sys/class/dmi/id/sys_vendor", "")
        if "ASUS" not in vendor.upper():
            outer.append(Adw.Banner(title="Asuslin está pensado para laptops ASUS: algunas funciones podrían no "
                                          "estar disponibles en este equipo.", revealed=True))
        if not app_state().get("beta_warning_ok"):
            beta = Adw.Banner(
                title="Versión beta: solo se ha probado en una Zenbook 14 OLED (UM3402YA) con Fedora y GNOME. "
                      "En otros equipos puede tener fallas.",
                button_label="Entendido", revealed=True)

            def dismiss(b):
                b.set_revealed(False)
                save_app_state(beta_warning_ok=True)
            beta.connect("button-clicked", dismiss)
            outer.append(beta)
        self.toasts.set_vexpand(True)
        outer.append(self.toasts)
        self.set_content(outer)

        bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 640sp"))
        bp.add_setter(self.split, "collapsed", True)
        self.add_breakpoint(bp)

        # Barra lateral
        self.listbox = Gtk.ListBox()
        self.listbox.add_css_class("navigation-sidebar")
        side = Adw.ToolbarView()
        header = Adw.HeaderBar()
        menu = Gio.Menu()
        menu.append("Acerca de Asuslin", "app.about")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, tooltip_text="Menú"))
        side.add_top_bar(header)
        side.set_content(Gtk.ScrolledWindow(child=self.listbox, vexpand=True))
        self.split.set_sidebar(Adw.NavigationPage(title="Asuslin", child=side))

        # Contenido
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        content = Adw.ToolbarView()
        content.add_top_bar(Adw.HeaderBar())
        content.set_content(self.stack)
        self.content_page = Adw.NavigationPage(title="Sistema", child=content)
        self.split.set_content(self.content_page)

        self.pages = []
        for cls in (SistemaPage, BateriaPage, EnergiaPage, PantallaPage, SonidoPage, DispositivosPage):
            try:
                page = cls(self)
            except Exception as e:  # una sección rota no debe impedir abrir la app
                print(f"[asuslin] no se pudo crear {cls.title}: {e}", file=sys.stderr)
                continue
            self.pages.append(page)
            self.stack.add_named(page, cls.title)
            row = Gtk.Box(spacing=12, margin_top=8, margin_bottom=8, margin_start=6)
            row.append(Gtk.Image.new_from_icon_name(cls.icon))
            row.append(Gtk.Label(label=cls.title, xalign=0))
            self.listbox.append(row)

        self.listbox.connect("row-selected", self._on_select)
        self.listbox.select_row(self.listbox.get_row_at_index(0))
        GLib.timeout_add(REFRESH_MS, self._tick)

    def _on_select(self, _lb, row):
        if not row:
            return
        page = self.pages[row.get_index()]
        self.stack.set_visible_child(page)
        self.content_page.set_title(page.title)
        self.split.set_show_content(True)
        self._tick()

    def _tick(self):
        page = self.stack.get_visible_child()
        if page and self.is_visible():
            try:
                page.refresh()
            except Exception as e:  # una falla de lectura no debe cerrar la app
                print(f"[asuslin] error al actualizar {page.title}: {e}", file=sys.stderr)
        return True

    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=text, timeout=3))


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)

    def do_startup(self):
        Adw.Application.do_startup(self)
        css = Gtk.CssProvider()
        if hasattr(css, "load_from_string"):  # GTK ≥ 4.12
            css.load_from_string(CSS)
        else:
            css.load_from_data(CSS, -1)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        for name, cb, accels in (("quit", lambda *_: self.quit(), ["<Control>q"]),
                                 ("about", self._about, [])):
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", cb)
            self.add_action(act)
            if accels:
                self.set_accels_for_action(f"app.{name}", accels)

    def _about(self, *_):
        props = dict(
            application_name="Asuslin", application_icon=APP_ID, version=VERSION,
            developer_name="Reyjes18", license_type=Gtk.License.MIT_X11,
            comments="Centro de control para laptops ASUS en Linux.\n\n"
                     "⚠️ Versión beta: solo probada en una Zenbook 14 OLED (UM3402YA) con Fedora 45 y "
                     "GNOME 51. En otros modelos, distribuciones o escritorios puede tener fallas.\n\n"
                     "Proyecto independiente, sin relación con ASUSTeK Computer Inc.",
            website=REPO_URL, issue_url=f"{REPO_URL}/issues",
        )
        if hasattr(Adw, "AboutDialog"):  # libadwaita ≥ 1.5
            Adw.AboutDialog(**props).present(self.get_active_window())
        else:
            Adw.AboutWindow(transient_for=self.get_active_window(), **props).present()

    def do_activate(self):
        (self.get_active_window() or Window(self)).present()


def main():
    return App().run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
