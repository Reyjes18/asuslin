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

APP_ID = "io.github.Reyjes18.Asuslin"
VERSION = "0.1.0"
REPO_URL = "https://github.com/Reyjes18/asuslin"
OLED_EXTS = ("oled-pixel-shift@asuslin", "oled-pixel-shift@local")
OLED_CFG = os.path.join(GLib.get_user_config_dir(), "oled-pixel-shift.json")
REFRESH_MS = 2000
HAS_ASUSCTL = shutil.which("asusctl") is not None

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
            desc = "La laptop deja de cargar al llegar al límite."
            desc += (" Se mantiene aunque reinicies." if HAS_ASUSCTL else
                     " Sin asusctl se pide tu contraseña y el límite vuelve a 100 % al reiniciar.")
            g = Adw.PreferencesGroup(title="Cuidado de la batería", description=desc)
            self.limit_checks = radio_rows(g, self.LIMITS, self._set_limit)
            if HAS_ASUSCTL:
                once = Adw.ActionRow(title="Cargar al 100 % solo esta vez",
                                     subtitle="Útil antes de un viaje; después vuelve a tu límite")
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
        if HAS_ASUSCTL:
            run_async(["asusctl", "battery", "limit", key], done)
        else:
            run_async(["pkexec", "sh", "-c", f'echo {int(key)} > "$1"', "sh", self.limit_file], done)

    def _oneshot(self, _row):
        run_async(["asusctl", "battery", "oneshot"],
                  lambda ok, out: self.toast("Cargará al 100 % una vez y luego vuelve a tu límite"
                                             if ok else f"No se pudo: {out[:80]}"))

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
        self.backend = "ppd" if dbus_has(self.PP[0]) else ("asusctl" if HAS_ASUSCTL else None)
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
            g.set_description("Instala power-profiles-daemon, tuned-ppd o asusctl para cambiar el modo.")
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
        elif self.backend == "asusctl":
            asus = next(m[4] for m in self.MODES if m[0] == key)
            run_async(["asusctl", "profile", "set", asus],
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
    COLOR_PROFILES = [
        ("native", "Nativo de la pantalla", "Los colores originales del panel (en OLED: gama amplia e intensa)", None),
        ("sRGB.icc", "sRGB", "Colores precisos para web, fotos y redes sociales", None),
        ("AdobeRGB1998.icc", "Adobe RGB", "Para edición de fotos profesional", None),
        ("Rec709.icc", "Rec. 709 (video)", "Para ver o editar video y películas", None),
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
        self.shift_row = Adw.SwitchRow(title="Mover la imagen poco a poco",
                                       subtitle="Desplaza toda la pantalla unos píxeles cada cierto tiempo")
        self.shift_row.add_prefix(Gtk.Image.new_from_icon_name("view-fullscreen-symbolic"))
        self.shift_row.connect("notify::active", self._toggle_shift)
        g.add(self.shift_row)
        cfg = self._read_oled_cfg()
        self.int_row = Adw.SpinRow.new_with_range(1, 30, 1)
        self.int_row.set_title("Cada cuántos minutos")
        self.int_row.set_value(cfg["interval"])
        self.rad_row = Adw.SpinRow.new_with_range(1, 8, 1)
        self.rad_row.set_title("Distancia máxima (píxeles)")
        self.rad_row.set_value(cfg["radius"])
        for r in (self.int_row, self.rad_row):
            r.connect("notify::value", self._save_oled_cfg)
            g.add(r)
        if not (self.oled_ext and self.shell):
            self.shift_row.set_subtitle("Necesita GNOME y la extensión incluida (ejecuta install.sh)")
            for r in (self.shift_row, self.int_row, self.rad_row):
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

        # ── Perfiles de color
        g = Adw.PreferencesGroup(title="Perfil de color",
                                 description="Cambia cómo se ven los colores en toda la pantalla. Se aplica al instante.")
        self.color_checks = radio_rows(g, self.COLOR_PROFILES, self._set_color)
        self.add(g)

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

        self._display = None
        self._native_profile = None
        if self.shell:
            self._sync_shift()
            self.shell.connect("changed::enabled-extensions", lambda *_: self._sync_shift())
            self.shell.connect("changed::disabled-extensions", lambda *_: self._sync_shift())
        self._sync_color()

    # OLED
    def _read_oled_cfg(self):
        cfg = {"interval": 3, "radius": 3}
        try:
            with open(OLED_CFG) as f:
                cfg.update({k: v for k, v in json.load(f).items() if k in cfg})
        except (OSError, ValueError):
            pass
        return cfg

    def _save_oled_cfg(self, *_):
        os.makedirs(os.path.dirname(OLED_CFG), exist_ok=True)
        tmp = OLED_CFG + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"interval": int(self.int_row.get_value()), "radius": int(self.rad_row.get_value())}, f)
        os.replace(tmp, OLED_CFG)

    def _sync_shift(self):
        if not self.oled_ext:
            return
        on = (self.oled_ext in self.shell.get_strv("enabled-extensions")
              and self.oled_ext not in self.shell.get_strv("disabled-extensions")
              and not self.shell.get_boolean("disable-user-extensions"))
        self._syncing = True
        self.shift_row.set_active(on)
        self._syncing = False
        self.int_row.set_sensitive(on)
        self.rad_row.set_sensitive(on)

    def _toggle_shift(self, row, _):
        if getattr(self, "_syncing", False) or not self.oled_ext:
            return
        on = row.get_active()
        run_async(["gnome-extensions", "enable" if on else "disable", self.oled_ext],
                  lambda ok, out: self.toast(("Protección OLED activada" if on else "Protección OLED desactivada")
                                             if ok else f"Error: {out[:80]} (si acabas de instalar, cierra sesión)"))

    # Color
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

    def _sync_color(self):
        self._display = self._find_display()
        if not self._display:
            for c in self.color_checks.values():
                c._row.set_sensitive(False)
            return
        profiles = dbus_get(self.CM, self._display, self.CM + ".Device", "Profiles") or []
        for p in profiles:
            if "/edid-" in self._profile_file(p):
                self._native_profile = p
        current = os.path.basename(self._profile_file(profiles[0])) if profiles else ""
        keys = {k for k, *_ in self.COLOR_PROFILES}
        set_radio(self.color_checks, current if current in keys else "native")

    def _set_color(self, key):
        if not self._display:
            return
        try:
            if key == "native":
                target = self._native_profile
                if not target:
                    raise GLib.Error("no encontré el perfil original de la pantalla")
            else:
                (target,) = dbus_call(self.CM, "/org/freedesktop/ColorManager", self.CM,
                                      "FindProfileByFilename",
                                      GLib.Variant("(s)", (f"/usr/share/color/icc/colord/{key}",)), "(o)")
                try:
                    dbus_call(self.CM, self._display, self.CM + ".Device", "AddProfile",
                              GLib.Variant("(so)", ("hard", target)))
                except GLib.Error:
                    pass  # ya estaba agregado
            dbus_call(self.CM, self._display, self.CM + ".Device", "MakeProfileDefault",
                      GLib.Variant("(o)", (target,)))
            self.toast(f"Perfil de color: {next(t for k, t, *_ in self.COLOR_PROFILES if k == key)}")
        except GLib.Error as e:
            self.toast(f"No se pudo cambiar el color: {e.message[:80]}")
            self._sync_color()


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
            banner = Adw.Banner(title="Asuslin está pensado para laptops ASUS: algunas funciones podrían no estar "
                                      "disponibles en este equipo.", revealed=True)
            outer.append(banner)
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
        for cls in (SistemaPage, BateriaPage, EnergiaPage, PantallaPage, DispositivosPage):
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
            comments="Centro de control para laptops ASUS en Linux.\n"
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
