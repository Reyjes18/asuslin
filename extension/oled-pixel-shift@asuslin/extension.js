import GLib from 'gi://GLib';
import Gio from 'gi://Gio';
import Clutter from 'gi://Clutter';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

// Cada `interval` minutos la imagen se mueve al siguiente punto de un
// recorrido pequeño alrededor del centro (máx. `radius` píxeles).
// Los valores se leen de ~/.config/oled-pixel-shift.json (lo escribe la app
// Asuslin) y se aplican al instante cuando el archivo cambia.
const DEFAULTS = {interval: 3, radius: 3};
const MAX_RADIUS = 8;
const CONFIG_PATH = GLib.build_filenamev([GLib.get_user_config_dir(), 'oled-pixel-shift.json']);

export default class OledPixelShift extends Extension {
    enable() {
        this._group = Main.layoutManager.uiGroup;
        this._step = 0;
        this._timer = null;

        this._file = Gio.File.new_for_path(CONFIG_PATH);
        this._monitor = this._file.monitor_file(Gio.FileMonitorFlags.NONE, null);
        this._monitorId = this._monitor.connect('changed', (_m, _f, _o, event) => {
            if (event === Gio.FileMonitorEvent.CHANGES_DONE_HINT ||
                event === Gio.FileMonitorEvent.CREATED ||
                event === Gio.FileMonitorEvent.DELETED)
                this._restart();
        });

        this._restart();
    }

    _readConfig() {
        const cfg = {...DEFAULTS};
        try {
            const [, bytes] = this._file.load_contents(null);
            const data = JSON.parse(new TextDecoder().decode(bytes));
            if (Number.isFinite(data.interval))
                cfg.interval = Math.min(Math.max(data.interval, 1), 60);
            if (Number.isFinite(data.radius))
                cfg.radius = Math.min(Math.max(Math.round(data.radius), 1), MAX_RADIUS);
        } catch {
            // Sin archivo o archivo inválido: se usan los valores por defecto.
        }
        return cfg;
    }

    _restart() {
        if (this._timer) {
            GLib.source_remove(this._timer);
            this._timer = null;
        }
        const {interval, radius} = this._readConfig();

        // Recorrido: puntos dentro de un círculo de `radius` píxeles
        this._points = [];
        for (let y = -radius; y <= radius; y++)
            for (let x = -radius; x <= radius; x++)
                if (x * x + y * y <= radius * radius)
                    this._points.push([x, y]);
        // Mezcla determinista para que no sea un barrido lineal
        this._points.sort((a, b) => ((a[0] * 7 + a[1] * 13) % 11) - ((b[0] * 7 + b[1] * 13) % 11));
        this._step %= this._points.length;

        this._timer = GLib.timeout_add_seconds(GLib.PRIORITY_LOW, Math.round(interval * 60), () => {
            this._step = (this._step + 1) % this._points.length;
            const [x, y] = this._points[this._step];
            this._group.ease({
                translation_x: x,
                translation_y: y,
                duration: 2000,
                mode: Clutter.AnimationMode.EASE_IN_OUT_QUAD,
            });
            return GLib.SOURCE_CONTINUE;
        });
    }

    disable() {
        if (this._timer) {
            GLib.source_remove(this._timer);
            this._timer = null;
        }
        if (this._monitor) {
            this._monitor.disconnect(this._monitorId);
            this._monitor.cancel();
            this._monitor = null;
        }
        this._file = null;
        if (this._group) {
            this._group.remove_all_transitions();
            this._group.translation_x = 0;
            this._group.translation_y = 0;
            this._group = null;
        }
    }
}
