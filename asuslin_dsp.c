// SPDX-License-Identifier: MIT
/*
 * Efectos de sonido de Asuslin: plugin LADSPA que carga el filter-chain de PipeWire.
 * No depende de nada: el install.sh lo compila con
 *     gcc -O2 -shared -fPIC -o asuslin_dsp.so asuslin_dsp.c -lm
 *
 * Etiquetas (todas estéreo):
 *   asuslin_leveler  nivelador de volumen: sube lo bajo y baja lo fuerte, sin «golpes»
 *                    después de un silencio (la ganancia se congela mientras no suena nada)
 *   asuslin_xtc      virtualizador: cancela el cruce entre bocinas para que el sonido
 *                    salga de fuera de la laptop
 *   asuslin_vbass    graves virtuales: crea armónicos de los graves que las bocinas
 *                    pequeñas no pueden reproducir; el oído «completa» la nota grave
 *   asuslin_limiter  limitador con anticipación: permite subir el volumen sin saturar;
 *                    con «Bass limit» también frena los graves fuertes, que es lo que
 *                    hace sonar «ronca» a una bocina pequeña con el volumen al tope
 *   asuslin_binaural para audífonos: dos bocinas virtuales frente a ti (diferencia de
 *                    tiempo y sombra de la cabeza entre oídos) y reflexiones de una
 *                    habitación, para que el sonido no se quede «dentro de la cabeza»
 *
 * Para el estilo «Zenbook» (el preset de EasyEffects recreado):
 *   asuslin_bassenh  realce de graves con el algoritmo del Bass Enhancer de Calf
 *                    (paso bajo → saturación de válvula de TAP → paso bajo, sumado a la señal)
 *   asuslin_comp     compresor hacia abajo como el de LSP: detector RMS del centro,
 *                    codo suave y ataque/liberación con las mismas constantes de tiempo
 *   asuslin_limiter5 el mismo limitador, con 5 ms de anticipación (como el LSP Limiter)
 */
#include <math.h>
#include <stdlib.h>
#include <string.h>

/* ── ABI de LADSPA 1.1 (equivalente a ladspa.h, para no depender de ladspa-devel) ── */
typedef float LADSPA_Data;
typedef void *LADSPA_Handle;
typedef int LADSPA_PortDescriptor;
typedef struct { int HintDescriptor; LADSPA_Data LowerBound, UpperBound; } LADSPA_PortRangeHint;
typedef struct LADSPA_Descriptor {
    unsigned long UniqueID;
    const char *Label;
    int Properties;
    const char *Name, *Maker, *Copyright;
    unsigned long PortCount;
    const LADSPA_PortDescriptor *PortDescriptors;
    const char *const *PortNames;
    const LADSPA_PortRangeHint *PortRangeHints;
    void *ImplementationData;
    LADSPA_Handle (*instantiate)(const struct LADSPA_Descriptor *, unsigned long);
    void (*connect_port)(LADSPA_Handle, unsigned long, LADSPA_Data *);
    void (*activate)(LADSPA_Handle);
    void (*run)(LADSPA_Handle, unsigned long);
    void (*run_adding)(LADSPA_Handle, unsigned long);
    void (*set_run_adding_gain)(LADSPA_Handle, LADSPA_Data);
    void (*deactivate)(LADSPA_Handle);
    void (*cleanup)(LADSPA_Handle);
} LADSPA_Descriptor;

#define P_IN 0x1
#define P_OUT 0x2
#define P_CTL 0x4
#define P_AUD 0x8
#define AI (P_IN | P_AUD)
#define AO (P_OUT | P_AUD)
#define CI (P_IN | P_CTL)
#define H_BOUND 0x3
#define H_DEF_MIN 0x40
#define H_DEF_MID 0xC0
#define H_DEF_0 0x200
#define H_DEF_1 0x240

#define MAXPORTS 10

/* ── utilidades ── */
typedef struct { float b0, b1, b2, a1, a2, z1, z2; } biquad;

static void bq_set(biquad *q, int hp, float f, float Q, float fs) {
    float w = 2.0f * (float)M_PI * f / fs, cw = cosf(w), al = sinf(w) / (2.0f * Q), a0 = 1.0f + al;
    if (hp) { q->b0 = (1 + cw) / 2; q->b1 = -(1 + cw); q->b2 = (1 + cw) / 2; }
    else    { q->b0 = (1 - cw) / 2; q->b1 = 1 - cw;    q->b2 = (1 - cw) / 2; }
    q->b0 /= a0; q->b1 /= a0; q->b2 /= a0;
    q->a1 = -2 * cw / a0; q->a2 = (1 - al) / a0;
}

static inline float bq_run(biquad *q, float x) {
    float y = q->b0 * x + q->z1;
    q->z1 = q->b1 * x - q->a1 * y + q->z2;
    q->z2 = q->b2 * x - q->a2 * y;
    return y;
}

static inline float coef(float seconds, float fs) { return 1.0f - expf(-1.0f / (seconds * fs)); }
static inline float db2lin(float db) { return powf(10.0f, db / 20.0f); }
#define DENORMAL 1e-20f

/* Cada efecto: 2 entradas, 2 salidas y hasta 4 controles */
typedef struct {
    float fs;
    LADSPA_Data *port[MAXPORTS];
    /* nivelador */
    float pow_env, gain_db;
    /* xtc */
    biquad hp_l, hp_r, lp_l, lp_r;
    float *dl, *dr; int dlen, dpos; float last_freq;
    /* graves virtuales */
    biquad lp1, lp2, hp1, lp3; float env, vb_freq;
    /* limitador */
    float *xl, *xr, *e, *m; int L, pos; float env_g, sum;
    biquad blp_l, blp_r; float benv, bg; int bg_init;
    /* binaural */
    float *bl, *br; int blen, bpos; biquad sh_l, sh_r, rlp_l, rlp_r, rhp_l, rhp_r; int bin_init;
    /* realce de graves (Calf) */
    biquad be_lp[2][4]; float be_freq;
    struct tapd { float drive, blend, rdrive, rbdr, kpa, kpb, ap, kc, srct, sq, knb, kna, an, imr, pwrq,
                  prev_med, prev_out; } td[2];
    /* compresor (LSP) */
    float *rb; int rlen, rpos; double rsum; float cenv;
} fx;

#define UID_LIMITER5 0x41534c08

static LADSPA_Handle instantiate(const LADSPA_Descriptor *d, unsigned long rate) {
    fx *f = calloc(1, sizeof(fx));
    if (!f) return NULL;
    f->fs = (float)rate;
    f->dlen = (int)(0.002f * f->fs) + 2;      /* hasta 2 ms de retardo para el xtc */
    f->dl = calloc(f->dlen, sizeof(float));
    f->dr = calloc(f->dlen, sizeof(float));
    /* 1.5 ms de anticipación del limitador (5 ms en el del estilo Zenbook) */
    f->L = (int)((d->UniqueID == UID_LIMITER5 ? 0.005f : 0.0015f) * f->fs) + 1;
    f->xl = calloc(f->L, sizeof(float));
    f->xr = calloc(f->L, sizeof(float));
    f->e = calloc(f->L, sizeof(float));
    f->m = calloc(f->L, sizeof(float));
    for (int i = 0; i < f->L; i++) f->e[i] = f->m[i] = 1.0f;
    f->sum = (float)f->L;
    f->blen = (int)(0.045f * f->fs) + 2;      /* 45 ms para las reflexiones */
    f->bl = calloc(f->blen, sizeof(float));
    f->br = calloc(f->blen, sizeof(float));
    f->rlen = (int)(0.010f * f->fs) + 1;      /* 10 ms de ventana RMS del compresor */
    f->rb = calloc(f->rlen, sizeof(float));
    f->env_g = 1.0f;
    f->bg = 1.0f;
    f->pow_env = 1e-6f;
    return f;
}

static void connect_port(LADSPA_Handle h, unsigned long p, LADSPA_Data *d) {
    if (p < MAXPORTS) ((fx *)h)->port[p] = d;
}

static void cleanup(LADSPA_Handle h) {
    fx *f = h;
    free(f->dl); free(f->dr); free(f->xl); free(f->xr); free(f->e); free(f->m);
    free(f->bl); free(f->br); free(f->rb);
    free(f);
}

#define IN_L f->port[0]
#define IN_R f->port[1]
#define OUT_L f->port[2]
#define OUT_R f->port[3]
#define CTL(i, def) (f->port[4 + (i)] ? *f->port[4 + (i)] : (def))

/* ── nivelador ──
 * controles: Amount (0–1), Target (dBFS RMS), Max gain (dB) */
static void run_leveler(LADSPA_Handle h, unsigned long n) {
    fx *f = h;
    float amount = CTL(0, 0), target = CTL(1, -20), maxg = CTL(2, 9);
    float a_pow = coef(0.4f, f->fs);
    float a_down = coef(0.12f, f->fs), a_up = coef(2.5f, f->fs), a_idle = coef(2.0f, f->fs);
    float g = db2lin(f->gain_db);
    for (unsigned long i = 0; i < n; i++) {
        float l = IN_L[i], r = IN_R[i];
        f->pow_env += a_pow * ((l * l + r * r) * 0.5f - f->pow_env) + DENORMAL;
        if ((i & 15) == 0) {
            float lvl = 10.0f * log10f(f->pow_env + 1e-12f);
            /* Bajo −50 dB es silencio o ruido: no se sube nada y la ganancia regresa poco a poco
             * a 0 dB, para que lo que suene después de una pausa no llegue con el volumen inflado. */
            if (lvl <= -50.0f) {
                f->gain_db -= f->gain_db * a_idle * 16.0f;
            } else {
                float want = (target - lvl) * amount;
                if (want > maxg) want = maxg;
                if (want < -maxg) want = -maxg;
                float a = want < f->gain_db ? a_down : a_up;
                f->gain_db += (want - f->gain_db) * a * 16.0f;
            }
            if (amount <= 0.0f) f->gain_db *= 0.99f;
            g = db2lin(f->gain_db);
        }
        OUT_L[i] = l * g;
        OUT_R[i] = r * g;
    }
}

/* ── virtualizador (cancelación de cruce) ──
 * controles: Amount (0–0.9), Delay (ms)
 *
 * Cada oído oye también la bocina contraria, un poco después y más apagada; eso junta
 * el sonido en el centro de la laptop. Se cancela restando esa copia de forma recursiva.
 * Solo se aplica a la parte estéreo (lados, S = (L−R)/2): en el centro (voces, M) la
 * cancelación solo colorearía el sonido, así que el centro queda intacto. */
static void run_xtc(LADSPA_Handle h, unsigned long n) {
    fx *f = h;
    float a = CTL(0, 0), dms = CTL(1, 0.15f);
    if (f->last_freq == 0.0f) {
        bq_set(&f->hp_l, 1, 300.0f, 0.707f, f->fs);
        bq_set(&f->lp_l, 0, 5000.0f, 0.707f, f->fs);
        f->last_freq = 1.0f;
    }
    if (a > 0.9f) a = 0.9f;
    int d = (int)(dms * 0.001f * f->fs + 0.5f);
    if (d < 1) d = 1;
    if (d >= f->dlen) d = f->dlen - 1;
    for (unsigned long i = 0; i < n; i++) {
        float l = IN_L[i], r = IN_R[i];
        float m = (l + r) * 0.5f, sd = (l - r) * 0.5f;
        float hs = bq_run(&f->hp_l, sd);
        int rp = f->dpos - d; if (rp < 0) rp += f->dlen;
        /* para una señal opuesta (L = −R) la resta del cruce se vuelve suma */
        float ys = hs + a * bq_run(&f->lp_l, f->dl[rp]);
        f->dl[f->dpos] = ys + DENORMAL;
        if (++f->dpos >= f->dlen) f->dpos = 0;
        float s2 = (sd - hs) + ys;   /* lados graves sin tocar + lados procesados */
        OUT_L[i] = m + s2;
        OUT_R[i] = m - s2;
    }
}

/* ── graves virtuales ──
 * controles: Amount (0–1), Freq (Hz: hasta dónde llegan las bocinas) */
static void run_vbass(LADSPA_Handle h, unsigned long n) {
    fx *f = h;
    float amount = CTL(0, 0), freq = CTL(1, 150);
    if (freq < 40) freq = 40;
    if (freq != f->vb_freq) {
        bq_set(&f->lp1, 0, freq, 0.707f, f->fs); bq_set(&f->lp2, 0, freq, 0.707f, f->fs);
        bq_set(&f->hp1, 1, freq, 0.707f, f->fs); bq_set(&f->lp3, 0, freq * 4.0f, 0.707f, f->fs);
        f->vb_freq = freq;
    }
    float a_att = coef(0.005f, f->fs), a_rel = coef(0.12f, f->fs);
    for (unsigned long i = 0; i < n; i++) {
        float l = IN_L[i], r = IN_R[i];
        float lo = bq_run(&f->lp2, bq_run(&f->lp1, (l + r) * 0.5f));
        float al = fabsf(lo);
        f->env += (al - f->env) * (al > f->env ? a_att : a_rel) + DENORMAL;
        /* x·|x| / env: genera armónicos impares (3.º, 5.º…) con el mismo nivel que el grave */
        float hrm = lo * al / (f->env + 1e-6f);
        hrm = bq_run(&f->lp3, bq_run(&f->hp1, hrm)) * amount * 1.6f;
        OUT_L[i] = l + hrm;
        OUT_R[i] = r + hrm;
    }
}

/* ── limitador ──
 * controles: Gain (dB, antes del limitador), Ceiling (dBFS), Release (s),
 *            Bass limit (dBFS: nivel máximo de los graves bajo 250 Hz; 0 = sin límite) */
static void run_limiter(LADSPA_Handle h, unsigned long n) {
    fx *f = h;
    float gain = db2lin(CTL(0, 0)), ceil_ = db2lin(CTL(1, -1)), rel = coef(CTL(2, 0.08f), f->fs);
    float blim_db = CTL(3, 0), blim = db2lin(blim_db);
    int L = f->L;
    if (!f->bg_init) {
        bq_set(&f->blp_l, 0, 250.0f, 0.707f, f->fs); bq_set(&f->blp_r, 0, 250.0f, 0.707f, f->fs);
        f->bg_init = 1;
    }
    /* el protector de graves entra rápido y suelta lento: así no «bombea» con cada golpe */
    float b_att = coef(0.004f, f->fs), b_rel = coef(0.25f, f->fs), b_smooth = coef(0.002f, f->fs);
    for (unsigned long i = 0; i < n; i++) {
        float l = IN_L[i] * gain, r = IN_R[i] * gain;
        /* protector de graves: si la parte grave pasa de «Bass limit», solo ella se baja
         * (como un ecualizador que se mueve solo); medios y agudos quedan igual */
        float lo_l = bq_run(&f->blp_l, l), lo_r = bq_run(&f->blp_r, r);
        float bp = fmaxf(fabsf(lo_l), fabsf(lo_r));
        f->benv += (bp - f->benv) * (bp > f->benv ? b_att : b_rel) + DENORMAL;
        float bt = (blim_db < -0.05f && f->benv > blim) ? blim / f->benv : 1.0f;
        f->bg += (bt - f->bg) * b_smooth;
        l -= lo_l * (1.0f - f->bg);
        r -= lo_r * (1.0f - f->bg);
        float pk = fmaxf(fabsf(l), fabsf(r));
        float req = pk > ceil_ ? ceil_ / pk : 1.0f;
        /* envolvente: baja al instante, sube con el tiempo de liberación */
        float e = f->env_g + (1.0f - f->env_g) * rel;
        if (req < e) e = req;
        f->env_g = e;
        f->e[f->pos] = e;
        /* mínimo de la ventana de anticipación y promedio móvil: la ganancia baja
         * suavemente ANTES de que llegue el pico y nunca lo deja pasar */
        float mn = 1.0f;
        for (int k = 0; k < L; k++) if (f->e[k] < mn) mn = f->e[k];
        f->sum += mn - f->m[f->pos];
        f->m[f->pos] = mn;
        float g = f->sum / (float)L;
        int rp = f->pos + 1; if (rp >= L) rp = 0;   /* muestra de hace L−1 */
        float dl = f->xl[rp], dr = f->xr[rp];
        f->xl[f->pos] = l; f->xr[f->pos] = r;
        if (++f->pos >= L) f->pos = 0;
        float ol = dl * g, or_ = dr * g;
        /* red de seguridad por redondeos */
        if (ol > ceil_) ol = ceil_; else if (ol < -ceil_) ol = -ceil_;
        if (or_ > ceil_) or_ = ceil_; else if (or_ < -ceil_) or_ = -ceil_;
        OUT_L[i] = ol;
        OUT_R[i] = or_;
    }
    /* el promedio acumulado se recalcula para que no se desvíe con el tiempo */
    float s = 0; for (int k = 0; k < L; k++) s += f->m[k]; f->sum = s;
}

/* ── binaural para audífonos ──
 * controles: Amount (0–1: bocinas virtuales), Room (0–1: habitación) */
static const float REF_MS_L[] = {5.3f, 9.7f, 13.1f, 19.9f, 27.4f, 34.1f};
static const float REF_MS_R[] = {6.1f, 10.9f, 14.3f, 21.7f, 25.9f, 36.7f};
static const float REF_G[] = {0.50f, -0.42f, 0.35f, -0.28f, 0.22f, -0.16f};
#define NREF 6

static void run_binaural(LADSPA_Handle h, unsigned long n) {
    fx *f = h;
    float amount = CTL(0, 0), room = CTL(1, 0);
    if (!f->bin_init) {
        /* la cabeza tapa los agudos que llegan al oído contrario */
        bq_set(&f->sh_l, 0, 1800.0f, 0.6f, f->fs); bq_set(&f->sh_r, 0, 1800.0f, 0.6f, f->fs);
        bq_set(&f->rlp_l, 0, 5000.0f, 0.707f, f->fs); bq_set(&f->rlp_r, 0, 5000.0f, 0.707f, f->fs);
        bq_set(&f->rhp_l, 1, 200.0f, 0.707f, f->fs); bq_set(&f->rhp_r, 1, 200.0f, 0.707f, f->fs);
        f->bin_init = 1;
    }
    float c = 0.45f * amount;                       /* nivel del cruce entre oídos */
    float g = 1.0f / (1.0f + 0.6f * c);             /* compensa lo que suma el cruce */
    float rg = 0.22f * room;
    int itd = (int)(0.00027f * f->fs + 0.5f);       /* 0.27 ms: bocinas a ±30° */
    int rl[NREF], rr[NREF];
    for (int k = 0; k < NREF; k++) {
        rl[k] = (int)(REF_MS_L[k] * 0.001f * f->fs);
        rr[k] = (int)(REF_MS_R[k] * 0.001f * f->fs);
    }
    for (unsigned long i = 0; i < n; i++) {
        float l = IN_L[i], r = IN_R[i];
        f->bl[f->bpos] = l; f->br[f->bpos] = r;
        int p = f->bpos - itd; if (p < 0) p += f->blen;
        float xl = bq_run(&f->sh_l, f->br[p]);      /* lo que oye el izquierdo de la bocina derecha */
        float xr = bq_run(&f->sh_r, f->bl[p]);
        float el = 0, er = 0;
        if (rg > 0) {
            for (int k = 0; k < NREF; k++) {
                int a = f->bpos - rl[k]; if (a < 0) a += f->blen;
                int b = f->bpos - rr[k]; if (b < 0) b += f->blen;
                /* cada reflexión mezcla los dos canales, con más del propio */
                el += REF_G[k] * (0.7f * f->bl[a] + 0.3f * f->br[a]);
                er += REF_G[k] * (0.7f * f->br[b] + 0.3f * f->bl[b]);
            }
            el = bq_run(&f->rhp_l, bq_run(&f->rlp_l, el)) * rg;
            er = bq_run(&f->rhp_r, bq_run(&f->rlp_r, er)) * rg;
        }
        if (++f->bpos >= f->blen) f->bpos = 0;
        OUT_L[i] = (l + c * xl) * g + el;
        OUT_R[i] = (r + c * xr) * g + er;
    }
}

/* ── realce de graves (Bass Enhancer de Calf, como lo usa EasyEffects) ──
 * controles: Amount (dB), Drive (armónicos, 0.1–10), Blend (−10–10), Scope (Hz)
 *
 * Igual que Calf: la señal pasa por dos pasos bajo (24 dB/oct) en «Scope», se satura con la
 * curva de válvula de TAP (genera armónicos de los graves), se vuelve a filtrar con otros dos
 * pasos bajo y se suma a la original multiplicada por «Amount». */
#define TD_D(x) (fabsf(x) > 1e-9f ? sqrtf(fabsf(x)) : 0.0f)
#define TD_M(x) (fabsf(x) > 1e-9f ? (x) : 0.0f)

static void tapd_set(struct tapd *t, float blend, float drive, float fs) {
    if (t->drive == drive && t->blend == blend) return;
    t->drive = drive; t->blend = blend;
    t->rdrive = 12.0f / drive;
    t->rbdr = t->rdrive / (10.5f - blend) * 780.0f / 33.0f;
    t->kpa = TD_D(2.0f * t->rdrive * t->rdrive - 1.0f) + 1.0f;
    t->kpb = (2.0f - t->kpa) / 2.0f;
    t->ap = (t->rdrive * t->rdrive - t->kpa + 1.0f) / 2.0f;
    t->kc = t->kpa / TD_D(2.0f * TD_D(2.0f * t->rdrive * t->rdrive - 1.0f) - 2.0f * t->rdrive * t->rdrive);
    t->srct = (0.1f * fs) / (0.1f * fs + 1.0f);
    t->sq = t->kc * t->kc + 1.0f;
    t->knb = -1.0f * t->rbdr / TD_D(t->sq);
    t->kna = 2.0f * t->kc * t->rbdr / TD_D(t->sq);
    t->an = t->rbdr * t->rbdr / t->sq;
    t->imr = 2.0f * t->knb + TD_D(2.0f * t->kna + 4.0f * t->an - 1.0f);
    t->pwrq = 2.0f / (t->imr + 1.0f);
}

static inline float tapd_run(struct tapd *t, float x) {
    float med;
    if (x >= 0.0f) med = (TD_D(t->ap + x * (t->kpa - x)) + t->kpb) * t->pwrq;
    else           med = (TD_D(t->an - x * (t->kna + x)) + t->knb) * t->pwrq * -1.0f;
    float y = t->srct * (med - t->prev_med + t->prev_out);   /* quita la componente de CD */
    t->prev_med = TD_M(med);
    t->prev_out = TD_M(y);
    return y;
}

static void run_bassenh(LADSPA_Handle h, unsigned long n) {
    fx *f = h;
    float amount = db2lin(CTL(0, 0)), drive = CTL(1, 8.5f), blend = CTL(2, 0), freq = CTL(3, 120);
    if (drive < 0.1f) drive = 0.1f;
    if (freq < 10) freq = 10;
    if (freq != f->be_freq) {
        for (int c = 0; c < 2; c++)
            for (int k = 0; k < 4; k++) bq_set(&f->be_lp[c][k], 0, freq, 0.707f, f->fs);
        f->be_freq = freq;
    }
    LADSPA_Data *in[2] = {IN_L, IN_R}, *out[2] = {OUT_L, OUT_R};
    for (int c = 0; c < 2; c++) {
        tapd_set(&f->td[c], blend, drive, f->fs);
        biquad *q = f->be_lp[c];
        for (unsigned long i = 0; i < n; i++) {
            float x = in[c][i];
            float p = bq_run(&q[1], bq_run(&q[0], x));
            p = tapd_run(&f->td[c], p);
            p = bq_run(&q[2], bq_run(&q[3], p));
            out[c][i] = x + p * amount;
        }
    }
}

/* ── compresor (Compressor de LSP, como lo usa EasyEffects) ──
 * controles: Threshold (dB), Ratio, Knee (dB, negativo: ancho del codo), Attack (ms),
 *            Release (ms), Makeup (dB)
 *
 * Detector: RMS de 10 ms del centro (L+R)/2. La envolvente sube con «Attack» y baja con
 * «Release» con las constantes de LSP; la misma ganancia se aplica a los dos canales. */
static void run_comp(LADSPA_Handle h, unsigned long n) {
    fx *f = h;
    float thr = CTL(0, -24), ratio = CTL(1, 3), knee = CTL(2, -6), att = CTL(3, 15), rel = CTL(4, 150);
    float makeup = db2lin(CTL(5, 0));
    if (ratio < 1.0f) ratio = 1.0f;
    if (knee > -0.01f) knee = -0.01f;
    float k = 1.0f / ratio - 1.0f;
    /* en logaritmo natural: el codo va de umbral+knee a umbral−knee */
    float lth = thr * 0.11512925f, lks = (thr + knee) * 0.11512925f, lke = (thr - knee) * 0.11512925f;
    float ta = 1.0f - expf(logf(1.0f - (float)M_SQRT1_2) / fmaxf(1.0f, att * 0.001f * f->fs));
    float tr = 1.0f - expf(logf(1.0f - (float)M_SQRT1_2) / fmaxf(1.0f, rel * 0.001f * f->fs));
    for (unsigned long i = 0; i < n; i++) {
        float l = IN_L[i], r = IN_R[i];
        float m = (l + r) * 0.5f, sq = m * m;
        f->rsum += sq - f->rb[f->rpos];
        f->rb[f->rpos] = sq;
        if (++f->rpos >= f->rlen) { f->rpos = 0; }
        if (f->rsum < 0) f->rsum = 0;
        float s = sqrtf((float)(f->rsum / f->rlen));
        f->cenv += (s > f->cenv ? ta : tr) * (s - f->cenv) + DENORMAL;
        float g = 1.0f;
        if (f->cenv > 1e-6f) {
            float lx = logf(f->cenv);
            if (lx >= lke)      g = expf(k * (lx - lth));
            else if (lx > lks) { float d = lx - lks; g = expf(k * d * d / (2.0f * (lke - lks))); }
        }
        g *= makeup;
        OUT_L[i] = l * g;
        OUT_R[i] = r * g;
    }
    /* el acumulado se recalcula para que no se desvíe con el tiempo */
    double t = 0; for (int j = 0; j < f->rlen; j++) t += f->rb[j]; f->rsum = t;
}

/* ── descriptores ── */
static const char *const names_lev[] = {"In L", "In R", "Out L", "Out R", "Amount", "Target", "Max gain"};
static const char *const names_xtc[] = {"In L", "In R", "Out L", "Out R", "Amount", "Delay"};
static const char *const names_vb[] = {"In L", "In R", "Out L", "Out R", "Amount", "Freq"};
static const char *const names_lim[] = {"In L", "In R", "Out L", "Out R", "Gain", "Ceiling", "Release", "Bass limit"};
static const LADSPA_PortDescriptor pd8[] = {AI, AI, AO, AO, CI, CI, CI, CI};
static const LADSPA_PortDescriptor pd7[] = {AI, AI, AO, AO, CI, CI, CI};
static const LADSPA_PortDescriptor pd6[] = {AI, AI, AO, AO, CI, CI};
static const LADSPA_PortRangeHint h_lev[] = {{0}, {0}, {0}, {0},
    {H_BOUND | H_DEF_0, 0, 1}, {H_BOUND | H_DEF_MID, -40, 0}, {H_BOUND | H_DEF_MID, 0, 18}};
static const LADSPA_PortRangeHint h_xtc[] = {{0}, {0}, {0}, {0},
    {H_BOUND | H_DEF_0, 0, 0.9f}, {H_BOUND | H_DEF_MIN, 0.05f, 1.0f}};
static const LADSPA_PortRangeHint h_vb[] = {{0}, {0}, {0}, {0},
    {H_BOUND | H_DEF_0, 0, 1}, {H_BOUND | H_DEF_MID, 40, 300}};
static const char *const names_bin[] = {"In L", "In R", "Out L", "Out R", "Amount", "Room"};
static const LADSPA_PortRangeHint h_bin[] = {{0}, {0}, {0}, {0},
    {H_BOUND | H_DEF_0, 0, 1}, {H_BOUND | H_DEF_0, 0, 1}};
static const char *const names_be[] = {"In L", "In R", "Out L", "Out R", "Amount", "Drive", "Blend", "Scope"};
static const LADSPA_PortRangeHint h_be[] = {{0}, {0}, {0}, {0},
    {H_BOUND | H_DEF_0, -60, 36}, {H_BOUND | H_DEF_MID, 0.1f, 10}, {H_BOUND | H_DEF_0, -10, 10},
    {H_BOUND | H_DEF_MID, 10, 250}};
static const char *const names_comp[] = {"In L", "In R", "Out L", "Out R",
                                         "Threshold", "Ratio", "Knee", "Attack", "Release", "Makeup"};
static const LADSPA_PortDescriptor pd10[] = {AI, AI, AO, AO, CI, CI, CI, CI, CI, CI};
static const LADSPA_PortRangeHint h_comp[] = {{0}, {0}, {0}, {0},
    {H_BOUND | H_DEF_MID, -60, 0}, {H_BOUND | H_DEF_MIN, 1, 20}, {H_BOUND | H_DEF_MID, -24, 0},
    {H_BOUND | H_DEF_MID, 0, 200}, {H_BOUND | H_DEF_MID, 0, 1000}, {H_BOUND | H_DEF_0, 0, 24}};
static const LADSPA_PortRangeHint h_lim[] = {{0}, {0}, {0}, {0},
    {H_BOUND | H_DEF_0, 0, 12}, {H_BOUND | H_DEF_0, -12, 0}, {H_BOUND | H_DEF_MIN, 0.01f, 1},
    {H_BOUND | H_DEF_0, -30, 0}};

#define DESC(id, label, name, n, pd, pn, ph, fn) \
    {id, label, 0, name, "Asuslin", "MIT", n, pd, pn, ph, NULL, \
     instantiate, connect_port, NULL, fn, NULL, NULL, NULL, cleanup}

static const LADSPA_Descriptor descs[] = {
    DESC(0x41534c01, "asuslin_leveler", "Asuslin nivelador", 7, pd7, names_lev, h_lev, run_leveler),
    DESC(0x41534c02, "asuslin_xtc", "Asuslin virtualizador", 6, pd6, names_xtc, h_xtc, run_xtc),
    DESC(0x41534c03, "asuslin_vbass", "Asuslin graves virtuales", 6, pd6, names_vb, h_vb, run_vbass),
    DESC(0x41534c04, "asuslin_limiter", "Asuslin limitador", 8, pd8, names_lim, h_lim, run_limiter),
    DESC(0x41534c05, "asuslin_binaural", "Asuslin binaural", 6, pd6, names_bin, h_bin, run_binaural),
    DESC(0x41534c06, "asuslin_bassenh", "Asuslin realce de graves", 8, pd8, names_be, h_be, run_bassenh),
    DESC(0x41534c07, "asuslin_comp", "Asuslin compresor", 10, pd10, names_comp, h_comp, run_comp),
    DESC(UID_LIMITER5, "asuslin_limiter5", "Asuslin limitador (5 ms)", 8, pd8, names_lim, h_lim, run_limiter),
};

__attribute__((visibility("default")))
const LADSPA_Descriptor *ladspa_descriptor(unsigned long i) {
    return i < sizeof(descs) / sizeof(descs[0]) ? &descs[i] : NULL;
}
