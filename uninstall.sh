#!/usr/bin/env bash
# Desinstala Asuslin del usuario actual.
set -euo pipefail
APP_ID="io.github.Reyjes18.Asuslin"
EXT_UUID="oled-pixel-shift@asuslin"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"

# Sonido espacial: apaga el servicio de usuario y borra su unidad.
systemctl --user disable --now asuslin-sound-auto.service asuslin-sound.service 2>/dev/null || true
rm -f "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/asuslin-sound.service" \
      "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/asuslin-sound-auto.service"
systemctl --user daemon-reload 2>/dev/null || true
command -v gnome-extensions >/dev/null && gnome-extensions disable "$EXT_UUID" 2>/dev/null || true
# Regresa la pantalla a su perfil de color de fábrica: al borrar los perfiles de
# Asuslin, colord vuelve a usar el que GNOME generó para el panel.
rm -f "$DATA"/icc/asuslin-*.icc
rm -rf "${XDG_CONFIG_HOME:-$HOME/.config}/asuslin"
rm -rf "$DATA/asuslin" "$DATA/gnome-shell/extensions/$EXT_UUID"
rm -f "$HOME/.local/bin/asuslin" "$DATA/applications/$APP_ID.desktop" \
      "$DATA/icons/hicolor/scalable/apps/$APP_ID.svg" "${XDG_CONFIG_HOME:-$HOME/.config}/oled-pixel-shift.json"
command -v update-desktop-database >/dev/null && update-desktop-database "$DATA/applications" || true
if [ -e /etc/systemd/system/asuslin-charge-limit.service ]; then
    echo "==> Quitando el servicio del límite de carga (pide tu contraseña)…"
    sudo sh -c 'systemctl disable --now asuslin-charge-limit.service asuslin-oneshot.service 2>/dev/null
        rm -f /etc/systemd/system/asuslin-charge-limit.service /usr/local/libexec/asuslin-charge-limit
        rm -rf /etc/asuslin
        systemctl daemon-reload
        for f in /sys/class/power_supply/*/charge_control_end_threshold; do echo 100 > "$f"; done' || true
fi
echo "Asuslin se desinstaló."
