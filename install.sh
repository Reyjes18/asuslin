#!/usr/bin/env bash
# Instala Asuslin para el usuario actual (no necesita sudo).
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

APP_ID="io.github.Reyjes18.Asuslin"
EXT_UUID="oled-pixel-shift@asuslin"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
BIN="$HOME/.local/bin"

echo "==> Revisando dependencias…"
if ! python3 - <<'PY' 2>/dev/null
import gi
gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1")
from gi.repository import Adw
assert (Adw.get_major_version(), Adw.get_minor_version()) >= (1, 4)
PY
then
    cat <<'MSG'
Faltan GTK 4 / libadwaita (≥ 1.4) para Python. Instálalos con:
  Fedora:          sudo dnf install python3-gobject gtk4 libadwaita
  Ubuntu/Debian:   sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1
  Arch/Manjaro:    sudo pacman -S python-gobject gtk4 libadwaita
  openSUSE:        sudo zypper install python3-gobject-Gdk typelib-1_0-Adw-1
MSG
    exit 1
fi

echo "==> Instalando la app…"
install -Dm755 asuslin.py "$DATA/asuslin/asuslin.py"
install -Dm644 asuslin_color.py "$DATA/asuslin/asuslin_color.py"
install -Dm644 asuslin_audio.py "$DATA/asuslin/asuslin_audio.py"
# Efectos de sonido propios (nivelador, virtualizador, graves virtuales y limitador)
if command -v cc >/dev/null && cc -O2 -shared -fPIC -o "$DATA/asuslin/asuslin_dsp.so" asuslin_dsp.c -lm; then
    :
else
    rm -f "$DATA/asuslin/asuslin_dsp.so"
    echo "⚠️  No se pudo compilar asuslin_dsp.c: el sonido espacial funcionará sin limitador,"
    echo "    nivelador, virtualizador ni graves virtuales. Instala gcc y vuelve a correr install.sh"
    echo "    (Fedora: sudo dnf install gcc · Ubuntu: sudo apt install gcc · Arch: sudo pacman -S gcc)"
fi
mkdir -p "$BIN"
ln -sf "$DATA/asuslin/asuslin.py" "$BIN/asuslin"
install -Dm644 "data/$APP_ID.svg" "$DATA/icons/hicolor/scalable/apps/$APP_ID.svg"
mkdir -p "$DATA/applications"
sed "s|@EXEC@|$DATA/asuslin/asuslin.py|" "data/$APP_ID.desktop.in" > "$DATA/applications/$APP_ID.desktop"
command -v update-desktop-database >/dev/null && update-desktop-database "$DATA/applications" || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -qf -t "$DATA/icons/hicolor" || true

if command -v gnome-extensions >/dev/null; then
    echo "==> Instalando la extensión de protección OLED para GNOME…"
    rm -rf "$DATA/gnome-shell/extensions/$EXT_UUID"
    mkdir -p "$DATA/gnome-shell/extensions"
    cp -r "extension/$EXT_UUID" "$DATA/gnome-shell/extensions/"
    # Recién copiada, GNOME aún no la conoce: la agregamos a la lista de activadas
    # para que se cargue al volver a iniciar sesión.
    if ! gnome-extensions enable "$EXT_UUID" 2>/dev/null; then
        current="$(gsettings get org.gnome.shell enabled-extensions)"
        new="$(python3 -c 'import ast,sys
cur = sys.argv[1].removeprefix("@as ")
lst = ast.literal_eval(cur)
if sys.argv[2] not in lst:
    lst.append(sys.argv[2])
print(lst)' "$current" "$EXT_UUID")"
        gsettings set org.gnome.shell enabled-extensions "$new" || true
    fi
    EXT_NOTE=1
fi

echo
echo "✅ Asuslin instalado. Búscalo como «Asuslin» en tus aplicaciones o ejecuta: asuslin"
[ "${EXT_NOTE:-0}" = 1 ] && echo "ℹ️  Cierra sesión y vuelve a entrar para activar la protección OLED."
