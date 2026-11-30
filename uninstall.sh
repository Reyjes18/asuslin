#!/usr/bin/env bash
# Desinstala Asuslin del usuario actual.
set -euo pipefail
APP_ID="io.github.Reyjes18.Asuslin"
EXT_UUID="oled-pixel-shift@asuslin"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"

command -v gnome-extensions >/dev/null && gnome-extensions disable "$EXT_UUID" 2>/dev/null || true
# Regresa la pantalla a su perfil de color de fábrica: al borrar los perfiles de
# Asuslin, colord vuelve a usar el que GNOME generó para el panel.
rm -f "$DATA"/icc/asuslin-*.icc
rm -rf "${XDG_CONFIG_HOME:-$HOME/.config}/asuslin"
rm -rf "$DATA/asuslin" "$DATA/gnome-shell/extensions/$EXT_UUID"
rm -f "$HOME/.local/bin/asuslin" "$DATA/applications/$APP_ID.desktop" \
      "$DATA/icons/hicolor/scalable/apps/$APP_ID.svg" "${XDG_CONFIG_HOME:-$HOME/.config}/oled-pixel-shift.json"
command -v update-desktop-database >/dev/null && update-desktop-database "$DATA/applications" || true
echo "Asuslin se desinstaló."
