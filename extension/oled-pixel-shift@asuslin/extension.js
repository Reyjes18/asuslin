import GLib from 'gi://GLib';
import Gio from 'gi://Gio';
import Clutter from 'gi://Clutter';
import St from 'gi://St';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

// Cuidado OLED de Asuslin.
//
// * Pixel Shift (`shift`): cada `interval` minutos mueve toda la imagen al siguiente
//   punto de un recorrido pequeño alrededor del centro (máx. `radius` px).
// * Pixel Refresh (`refresh`): si no usas la laptop durante `refresh_idle` segundos,
//   muestra una pantalla negra con una franja tenue que la recorre despacio.
//   En un OLED el negro apaga los píxeles y así descansan. No es el ciclo de
//   compensación interno del panel (eso solo lo pide el firmware del
//   fabricante). Se quita al mover el mouse o tocar una tecla.
//
// Todo se lee de ~/.config/oled-pixel-shift.json (lo escribe Asuslin) y se
// aplica al instante cuando el archivo cambia. Si `test` trae una marca de
// tiempo reciente, el Pixel Refresh se muestra de inmediato (botón «Probar»).
const DEFAULTS = {shift: true, interval: 3, radius: 3, refresh: false, refresh_idle: 60, test: 0};
const MAX_RADIUS = 8;
const CONFIG_PATH = GLib.build_filenamev([GLib.get_user_config_dir(), 'oled-pixel-shift.json']);
const BAND_WIDTH = 0.35; // ancho de la franja, en fracción de la pantalla
const SWEEP_MS = 9000;

export default class OledCare extends Extension {
    enable() {
        this._group = Main.layoutManager.uiGroup;
        this._step = 0;
        this._timer = null;
        this._idleWatch = 0;
        this._activeWatch = 0;
        this._overlay = null;
        this._armId = 0;
        this._lastTest = 0;
        this._idleMonitor = global.backend.get_core_idle_monitor();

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
            if (typeof data.shift === 'boolean')
                cfg.shift = data.shift;
            if (typeof data.refresh === 'boolean')
                cfg.refresh = data.refresh;
            if (Number.isFinite(data.refresh_idle))
                cfg.refresh_idle = Math.min(Math.max(Math.round(data.refresh_idle), 10), 3600);
            if (Number.isFinite(data.test))
                cfg.test = data.test;
        } catch {
            // Sin archivo o archivo inválido: se usan los valores por defecto.
        }
        return cfg;
    }

    _restart() {
        const cfg = this._readConfig();
        this._setupShift(cfg);
        this._setupRefresh(cfg);

        // «Probar ahora» desde Asuslin: marca de tiempo de los últimos 15 s
        const now = Date.now() / 1000;
        if (cfg.test && cfg.test !== this._lastTest && now - cfg.test < 15) {
            this._lastTest = cfg.test;
            this._showRefresh(true);
        }
    }

    // ── Pixel Shift ─────────────────────────────────────────────
    _setupShift({shift, interval, radius}) {
        if (this._timer) {
            GLib.source_remove(this._timer);
            this._timer = null;
        }
        if (!shift) {
            this._group.remove_all_transitions();
            this._group.translation_x = 0;
            this._group.translation_y = 0;
            return;
        }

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

    // ── Pixel Refresh ───────────────────────────────────────────
    _setupRefresh({refresh, refresh_idle: idle}) {
        if (this._idleWatch) {
            this._idleMonitor.remove_watch(this._idleWatch);
            this._idleWatch = 0;
        }
        if (refresh)
            this._idleWatch = this._idleMonitor.add_idle_watch(idle * 1000, () => this._showRefresh(false));
    }

    _showRefresh(isTest) {
        if (this._overlay)
            return;
        if (!isTest) {
            // No interrumpir videos o juegos en pantalla completa
            const win = global.display.get_focus_window();
            if (win && win.is_fullscreen())
                return;
        }

        const {width, height} = global.stage;
        const overlay = new St.Widget({
            style: 'background-color: black;',
            reactive: true,
            x: 0, y: 0, width, height,
            opacity: 0,
        });

        // Franja suave: dos degradados espalda con espalda
        const bandW = Math.round(width * BAND_WIDTH);
        const band = new St.BoxLayout({x: -bandW, y: 0, width: bandW, height});
        const soft = 'rgba(255,255,255,0.10)';
        band.add_child(new St.Widget({
            x_expand: true, y_expand: true,
            style: `background-gradient-direction: horizontal; background-gradient-start: transparent; background-gradient-end: ${soft};`,
        }));
        band.add_child(new St.Widget({
            x_expand: true, y_expand: true,
            style: `background-gradient-direction: horizontal; background-gradient-start: ${soft}; background-gradient-end: transparent;`,
        }));
        overlay.add_child(band);

        overlay.connect('button-press-event', () => {
            this._hideRefresh();
            return Clutter.EVENT_STOP;
        });

        global.stage.add_child(overlay);
        this._overlay = overlay;
        this._band = band;
        overlay.ease({opacity: 255, duration: 800, mode: Clutter.AnimationMode.EASE_OUT_QUAD});
        this._sweep();

        // Se quita con cualquier actividad (mouse, teclado, touchpad). En la
        // prueba se espera un momento para que el clic en «Probar» no la cierre.
        this._armId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, isTest ? 1500 : 0, () => {
            this._armId = 0;
            if (this._overlay) {
                this._activeWatch = this._idleMonitor.add_user_active_watch(() => {
                    this._activeWatch = 0;
                    this._hideRefresh();
                });
            }
            return GLib.SOURCE_REMOVE;
        });
    }

    _sweep() {
        if (!this._band)
            return;
        const {width} = global.stage;
        this._band.translation_x = 0;
        this._band.ease({
            translation_x: width + this._band.width,
            duration: SWEEP_MS,
            mode: Clutter.AnimationMode.LINEAR,
            onComplete: () => this._sweep(),
        });
    }

    _hideRefresh() {
        if (this._armId) {
            GLib.source_remove(this._armId);
            this._armId = 0;
        }
        if (this._activeWatch) {
            this._idleMonitor.remove_watch(this._activeWatch);
            this._activeWatch = 0;
        }
        const overlay = this._overlay;
        if (!overlay)
            return;
        this._overlay = null;
        this._band?.remove_all_transitions();
        this._band = null;
        overlay.ease({
            opacity: 0,
            duration: 300,
            mode: Clutter.AnimationMode.EASE_OUT_QUAD,
            onComplete: () => overlay.destroy(),
        });
    }

    disable() {
        if (this._timer) {
            GLib.source_remove(this._timer);
            this._timer = null;
        }
        if (this._idleWatch) {
            this._idleMonitor.remove_watch(this._idleWatch);
            this._idleWatch = 0;
        }
        if (this._armId) {
            GLib.source_remove(this._armId);
            this._armId = 0;
        }
        if (this._activeWatch) {
            this._idleMonitor.remove_watch(this._activeWatch);
            this._activeWatch = 0;
        }
        if (this._overlay) {
            this._band?.remove_all_transitions();
            this._overlay.destroy();
            this._overlay = null;
            this._band = null;
        }
        if (this._monitor) {
            this._monitor.disconnect(this._monitorId);
            this._monitor.cancel();
            this._monitor = null;
        }
        this._file = null;
        this._idleMonitor = null;
        if (this._group) {
            this._group.remove_all_transitions();
            this._group.translation_x = 0;
            this._group.translation_y = 0;
            this._group = null;
        }
    }
}
