package com.nacho.revelations2;

import android.content.Context;
import android.content.SharedPreferences;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.Rect;
import android.graphics.RectF;
import android.os.Handler;
import android.os.Looper;
import android.view.HapticFeedbackConstants;
import android.view.MotionEvent;
import android.view.View;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;

/**
 * Alfa11: HUD touch intuitivo do Revelations 2.
 *
 * Nada de botao de Xbox: cada acao tem seu icone desenhado (mira,
 * tiro, correr, esquiva...) e seu rotulo em portugues. O estado vai
 * pro guest como XInput (mesclado no driver sintetico do SDK), entao
 * funciona sem controle fisico e soma com um controle se houver.
 *
 * Multitouch de verdade: cada dedo tem dono (botao, analogico ou
 * camera), da pra mover + mirar + atirar ao mesmo tempo. Arrastar
 * na area livre da direita move a camera (analogico direito).
 * "Mirar" e trava (toque liga, toque desliga); "Mirar+Atirar"
 * segura os dois enquanto o dedo estiver nele.
 *
 * Modo edicao: botao "Editar" no topo; arrasta cada botao/
 * analogico pra onde quiser, solta e ja salva (persiste entre
 * sessoes, SharedPreferences). "Padrao" volta ao layout original.
 */
public final class TouchHudView extends View {
    // Bits XInput (rex/input/input.h).
    static final int BTN_DPAD_UP = 0x0001;
    static final int BTN_DPAD_DOWN = 0x0002;
    static final int BTN_DPAD_LEFT = 0x0004;
    static final int BTN_DPAD_RIGHT = 0x0008;
    static final int BTN_START = 0x0010;
    static final int BTN_BACK = 0x0020;
    static final int BTN_LTHUMB = 0x0040;
    static final int BTN_RTHUMB = 0x0080;
    static final int BTN_LSHOULDER = 0x0100;
    static final int BTN_RSHOULDER = 0x0200;
    static final int BTN_A = 0x1000;
    static final int BTN_B = 0x2000;
    static final int BTN_X = 0x4000;
    static final int BTN_Y = 0x8000;

    private static final int ICON_STICK = 0;
    private static final int ICON_RUN = 1;
    private static final int ICON_CROUCH = 2;
    private static final int ICON_FIRE = 3;
    private static final int ICON_AIM = 4;
    private static final int ICON_COMBO = 5;
    private static final int ICON_DODGE = 6;
    private static final int ICON_ACTION = 7;
    private static final int ICON_RELOAD = 8;
    private static final int ICON_KNIFE = 9;
    private static final int ICON_SWAP = 10;
    private static final int ICON_HEAL = 11;
    private static final int ICON_SUB = 12;
    private static final int ICON_LIGHT = 13;
    private static final int ICON_MAP = 14;
    private static final int ICON_PAUSE = 15;
    private static final int ICON_WEAPON = 16;

    public interface Listener {
        void onTouchState(int buttons, int leftTrigger, int rightTrigger,
                          int lx, int ly, int rx, int ry);
    }

    private static final class El {
        final String id;
        final String label;
        final int icon;
        final int button;      // bit XInput, 0 = especial
        final float defX, defY; // centro normalizado padrao
        final float radiusDp;
        float nx, ny;           // centro normalizado atual
        int pointers;           // dedos segurando

        El(String id, String label, int icon, int button,
           float defX, float defY, float radiusDp) {
            this.id = id;
            this.label = label;
            this.icon = icon;
            this.button = button;
            this.defX = defX;
            this.defY = defY;
            this.radiusDp = radiusDp;
            this.nx = defX;
            this.ny = defY;
        }
    }

    private final Listener listener;
    private final float density;
    private final float opacity;   // 0..1
    private final float sizeScale;
    private final List<El> elements = new ArrayList<>();
    private final El stick;
    private final El aim;
    private final El combo;
    private final El fire;
    private final El knife;

    private final Paint fill = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint stroke = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint iconPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint textPaint = new Paint(Paint.ANTI_ALIAS_FLAG);

    // pointerId -> elemento (ou null = camera)
    private final Map<Integer, El> pointerOwner = new HashMap<>();
    private final Map<Integer, float[]> pointerLast = new HashMap<>();
    private int stickPointer = -1;
    private float stickDx, stickDy; // -1..1 (y pra cima positivo)
    private float camRx, camRy;
    private boolean aimLatched;
    private boolean editMode;
    private El editDrag;
    private int editPointer = -1;
    private final RectF editButtonRect = new RectF();
    private final RectF resetRect = new RectF();
    private final RectF doneRect = new RectF();
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final Runnable camDecay = new Runnable() {
        @Override public void run() {
            camRx *= 0.72f;
            camRy *= 0.72f;
            if (Math.abs(camRx) < 0.01f) camRx = 0;
            if (Math.abs(camRy) < 0.01f) camRy = 0;
            sendState();
            if (camRx != 0 || camRy != 0) {
                handler.postDelayed(this, 16);
            }
        }
    };

    public TouchHudView(Context context, Listener listener,
                        int opacityPct, int sizePct) {
        super(context);
        this.listener = listener;
        this.density = context.getResources().getDisplayMetrics().density;
        this.opacity = Math.max(0.15f, Math.min(1f, opacityPct / 100f));
        this.sizeScale = Math.max(0.6f, Math.min(1.6f, sizePct / 100f));
        setFocusable(false);

        // Mapa de acoes do Revelations 2 (manual Xbox 360):
        // LT mirar, RT atirar/faca/corpo a corpo, LB sub-arma
        // (segurar + atirar arremessa), RB segurar = cura (erva),
        // A acao/confirmar + segurar correndo, B esquiva/cancelar,
        // X pegar/recarregar, Y trocar personagem, LS clique
        // agachar, RS clique lanterna, D-pad trocar arma,
        // Back status/mapa, Start pausa.
        stick = add("stick", "Mover", ICON_STICK, 0, 0.105f, 0.70f, 62);
        add("run", "Correr", ICON_RUN, BTN_A, 0.225f, 0.84f, 34);
        add("crouch", "Agachar", ICON_CROUCH, BTN_LTHUMB, 0.045f, 0.44f, 27);
        add("wpn_up", "Arma 1", ICON_WEAPON, BTN_DPAD_UP, 0.075f, 0.155f, 21);
        add("wpn_left", "Arma 2", ICON_WEAPON, BTN_DPAD_LEFT, 0.035f, 0.235f, 21);
        add("wpn_right", "Arma 3", ICON_WEAPON, BTN_DPAD_RIGHT, 0.115f, 0.235f, 21);
        add("wpn_down", "Arma 4", ICON_WEAPON, BTN_DPAD_DOWN, 0.075f, 0.315f, 21);
        fire = add("fire", "Atirar", ICON_FIRE, 0, 0.908f, 0.75f, 53);
        aim = add("aim", "Mirar", ICON_AIM, 0, 0.798f, 0.86f, 39);
        combo = add("combo", "Mirar+Atirar", ICON_COMBO, 0, 0.705f, 0.76f, 33);
        add("dodge", "Esquiva", ICON_DODGE, BTN_B, 0.798f, 0.615f, 36);
        add("action", "Ação", ICON_ACTION, BTN_A, 0.93f, 0.525f, 36);
        add("reload", "Pegar/Recarregar", ICON_RELOAD, BTN_X, 0.848f, 0.455f, 31);
        knife = add("knife", "Faca", ICON_KNIFE, 0, 0.72f, 0.50f, 29);
        add("swap", "Trocar", ICON_SWAP, BTN_Y, 0.93f, 0.335f, 31);
        add("heal", "Cura", ICON_HEAL, BTN_RSHOULDER, 0.848f, 0.295f, 29);
        add("sub", "Sub-arma", ICON_SUB, BTN_LSHOULDER, 0.763f, 0.375f, 29);
        add("light", "Lanterna", ICON_LIGHT, BTN_RTHUMB, 0.685f, 0.29f, 25);
        add("map", "Mapa", ICON_MAP, BTN_BACK, 0.635f, 0.075f, 23);
        add("pause", "Pausa", ICON_PAUSE, BTN_START, 0.565f, 0.075f, 23);
        loadLayout();
    }

    private El add(String id, String label, int icon, int button,
                   float x, float y, float r) {
        El el = new El(id, label, icon, button, x, y, r);
        elements.add(el);
        return el;
    }

    // ---- layout persistido ----
    private SharedPreferences prefs() {
        return getContext().getSharedPreferences("rev2_options",
                Context.MODE_PRIVATE);
    }

    private void loadLayout() {
        String saved = prefs().getString("touch_hud_layout", "");
        if (saved == null || saved.isEmpty()) {
            return;
        }
        Map<String, El> byId = new HashMap<>();
        for (El el : elements) {
            byId.put(el.id, el);
        }
        for (String part : saved.split(";")) {
            String[] kv = part.split("=");
            if (kv.length != 2) continue;
            El el = byId.get(kv[0]);
            String[] xy = kv[1].split(",");
            if (el == null || xy.length != 2) continue;
            try {
                el.nx = clamp01(Float.parseFloat(xy[0]));
                el.ny = clamp01(Float.parseFloat(xy[1]));
            } catch (NumberFormatException ignored) {
            }
        }
    }

    private void saveLayout() {
        StringBuilder sb = new StringBuilder();
        for (El el : elements) {
            if (sb.length() > 0) sb.append(';');
            sb.append(el.id).append('=')
                    .append(String.format(Locale.US, "%.4f,%.4f", el.nx, el.ny));
        }
        prefs().edit().putString("touch_hud_layout", sb.toString()).apply();
        Diag.log("touch HUD layout saved");
    }

    private void resetLayout() {
        for (El el : elements) {
            el.nx = el.defX;
            el.ny = el.defY;
        }
        prefs().edit().remove("touch_hud_layout").apply();
        Diag.log("touch HUD layout reset");
        invalidate();
    }

    private static float clamp01(float v) {
        return Math.max(0.02f, Math.min(0.98f, v));
    }

    // ---- estado pro guest ----
    private void sendState() {
        int buttons = 0;
        for (El el : elements) {
            if (el.pointers > 0 && el.button != 0) {
                buttons |= el.button;
            }
        }
        int lt = (aimLatched || combo.pointers > 0) ? 255 : 0;
        int rt = (fire.pointers > 0 || knife.pointers > 0
                || combo.pointers > 0) ? 255 : 0;
        listener.onTouchState(buttons, lt, rt,
                axis(stickDx), axis(stickDy), axis(camRx), axis(camRy));
    }

    private static int axis(float v) {
        float c = Math.max(-1f, Math.min(1f, v));
        return Math.round(c * 32767f);
    }

    public void releaseAll() {
        for (El el : elements) {
            el.pointers = 0;
        }
        pointerOwner.clear();
        pointerLast.clear();
        stickPointer = -1;
        stickDx = stickDy = 0;
        camRx = camRy = 0;
        aimLatched = false;
        editDrag = null;
        editPointer = -1;
        handler.removeCallbacks(camDecay);
        sendState();
        invalidate();
    }

    // Beta1: invalidate so a regiao do controle afetado. Antes
    // cada MotionEvent (inclusive arrasto de camera, que nao muda
    // nada na tela) invalidava a tela cheia e redesenhava os 20
    // elementos -- custo de UI thread no meio do jogo.
    private void invalidateElement(El el) {
        if (el == null || getWidth() == 0 || getHeight() == 0) {
            return;
        }
        float cx = el.nx * getWidth();
        float cy = el.ny * getHeight();
        float r = el.radiusDp * density * sizeScale;
        // Rotulo pode ser mais largo que o circulo (ex.:
        // "Pegar/Recarregar"): margem horizontal maior.
        invalidate(new Rect(
                Math.max(0, (int) (cx - r * 2.1f)),
                Math.max(0, (int) (cy - r * 1.4f)),
                Math.min(getWidth(), (int) (cx + r * 2.1f) + 1),
                Math.min(getHeight(), (int) (cy + r * 1.4f) + 1)));
    }

    /** Barra superior (Editar / modo edicao), sem tela cheia. */
    private void invalidateTopChrome() {
        invalidate(new Rect(0, 0, getWidth(),
                Math.min(getHeight(), (int) (96 * density))));
    }

    // ---- toque ----
    @Override
    public boolean onTouchEvent(MotionEvent event) {
        int action = event.getActionMasked();
        int index = event.getActionIndex();
        int pointerId = event.getPointerId(index);
        float x = event.getX(index);
        float y = event.getY(index);
        switch (action) {
            case MotionEvent.ACTION_DOWN:
            case MotionEvent.ACTION_POINTER_DOWN: {
                boolean wasEdit = editMode;
                El hitEl = hit(x, y);
                onDown(pointerId, x, y);
                if (wasEdit != editMode) {
                    invalidateTopChrome();
                }
                invalidateElement(hitEl);
                break;
            }
            case MotionEvent.ACTION_MOVE: {
                // So redesenha quem se mexe na tela: analogico e
                // arrasto no modo edicao. Arrasto de camera nao
                // muda pixel nenhum do HUD -- sem invalidate.
                El dragBefore = editMode ? editDrag : null;
                if (dragBefore != null) {
                    invalidateElement(dragBefore);
                }
                boolean stickMoved = false;
                for (int i = 0; i < event.getPointerCount(); i++) {
                    if (event.getPointerId(i) == stickPointer) {
                        stickMoved = true;
                    }
                    onMove(event.getPointerId(i), event.getX(i), event.getY(i));
                }
                if (editMode && editDrag != null) {
                    invalidateElement(editDrag);
                } else if (stickMoved) {
                    invalidateElement(stick);
                }
                break;
            }
            case MotionEvent.ACTION_UP:
            case MotionEvent.ACTION_POINTER_UP: {
                El owner = pointerOwner.get(pointerId);
                boolean wasEdit = editMode;
                onUp(pointerId);
                if (wasEdit && !editMode) {
                    invalidateTopChrome();
                }
                invalidateElement(owner != null ? owner : hit(x, y));
                break;
            }
            case MotionEvent.ACTION_CANCEL:
                // Cancelamento (gesto do sistema, foco perdido)
                // libera TODOS os dedos, nao so o do evento:
                // senao botao/analogico fica preso no guest.
                // releaseAll() ja invalida (uma vez, nao por move)
                // e zera o estado enviado.
                releaseAll();
                break;
            default:
                break;
        }
        return true;
    }

    private El hit(float x, float y) {
        El best = null;
        float bestDist = Float.MAX_VALUE;
        for (El el : elements) {
            float cx = el.nx * getWidth();
            float cy = el.ny * getHeight();
            float r = el.radiusDp * density * sizeScale;
            float d = (float) Math.hypot(x - cx, y - cy);
            if (d <= r * 1.25f && d < bestDist) {
                best = el;
                bestDist = d;
            }
        }
        return best;
    }

    private void onDown(int pointerId, float x, float y) {
        if (editMode) {
            if (doneRect.contains(x, y)) {
                editMode = false;
                saveLayout();
                return;
            }
            if (resetRect.contains(x, y)) {
                resetLayout();
                return;
            }
            El el = hit(x, y);
            if (el != null) {
                editDrag = el;
                editPointer = pointerId;
            }
            return;
        }
        if (editButtonRect.contains(x, y)) {
            editMode = true;
            releaseAll();
            return;
        }
        El el = hit(x, y);
        if (el == stick) {
            stickPointer = pointerId;
            pointerOwner.put(pointerId, el);
            updateStick(x, y);
        } else if (el == aim) {
            aimLatched = !aimLatched;
            pointerOwner.put(pointerId, el);
            performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP);
        } else if (el != null) {
            el.pointers++;
            pointerOwner.put(pointerId, el);
            performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP);
        } else {
            // Area livre: camera (analogico direito) por arrasto.
            pointerOwner.put(pointerId, null);
            pointerLast.put(pointerId, new float[]{x, y});
        }
        sendState();
    }

    private void onMove(int pointerId, float x, float y) {
        if (editMode) {
            if (editDrag != null && pointerId == editPointer
                    && getWidth() > 0 && getHeight() > 0) {
                editDrag.nx = clamp01(x / getWidth());
                editDrag.ny = clamp01(y / getHeight());
            }
            return;
        }
        if (pointerId == stickPointer) {
            updateStick(x, y);
            sendState();
            return;
        }
        float[] last = pointerLast.get(pointerId);
        if (last != null && pointerOwner.containsKey(pointerId)
                && pointerOwner.get(pointerId) == null) {
            float dx = x - last[0];
            float dy = y - last[1];
            last[0] = x;
            last[1] = y;
            // Arrasto vira deflexao do analogico direito.
            camRx = clampAxis(camRx + dx / (90f * density));
            camRy = clampAxis(camRy - dy / (90f * density));
            handler.removeCallbacks(camDecay);
            handler.postDelayed(camDecay, 24);
            sendState();
        }
    }

    private void onUp(int pointerId) {
        if (editMode) {
            if (pointerId == editPointer) {
                editDrag = null;
                editPointer = -1;
                saveLayout();
            }
            return;
        }
        El el = pointerOwner.remove(pointerId);
        pointerLast.remove(pointerId);
        if (el != null && el != stick && el != aim && el.pointers > 0) {
            el.pointers--;
        }
        if (pointerId == stickPointer) {
            stickPointer = -1;
            stickDx = stickDy = 0;
        }
        sendState();
    }

    private void updateStick(float x, float y) {
        float cx = stick.nx * getWidth();
        float cy = stick.ny * getHeight();
        float r = stick.radiusDp * density * sizeScale;
        float dx = (x - cx) / r;
        float dy = (cy - y) / r;
        float mag = (float) Math.hypot(dx, dy);
        if (mag > 1f) {
            dx /= mag;
            dy /= mag;
            mag = 1f;
        }
        if (mag < 0.12f) {
            dx = dy = 0;
        }
        stickDx = dx;
        stickDy = dy;
    }

    private static float clampAxis(float v) {
        return Math.max(-1f, Math.min(1f, v));
    }

    // ---- desenho ----
    @Override
    protected void onDraw(Canvas canvas) {
        super.onDraw(canvas);
        int w = getWidth();
        int h = getHeight();
        if (w == 0 || h == 0) {
            return;
        }
        for (El el : elements) {
            drawElement(canvas, el, w, h);
        }
        drawEditChrome(canvas, w, h);
    }

    private void drawElement(Canvas canvas, El el, int w, int h) {
        float cx = el.nx * w;
        float cy = el.ny * h;
        float r = el.radiusDp * density * sizeScale;
        boolean active = el.pointers > 0
                || (el == aim && aimLatched)
                || (el == stick && stickPointer >= 0);
        int alpha = (int) (255 * opacity);
        fill.setStyle(Paint.Style.FILL);
        fill.setColor(active ? 0xB3121F : 0x14060A);
        fill.setAlpha(active ? Math.min(255, alpha + 70) : alpha);
        canvas.drawCircle(cx, cy, r, fill);
        stroke.setStyle(Paint.Style.STROKE);
        stroke.setStrokeWidth(1.6f * density);
        stroke.setColor(editMode && el == editDrag ? 0xFFFFFF : 0xE33A47);
        stroke.setAlpha(Math.min(255, alpha + 60));
        canvas.drawCircle(cx, cy, r, stroke);
        if (el == stick) {
            float knobR = r * 0.42f;
            float kx = cx + stickDx * r * 0.55f;
            float ky = cy - stickDy * r * 0.55f;
            fill.setColor(0xE33A47);
            fill.setAlpha(Math.min(255, alpha + 40));
            canvas.drawCircle(kx, ky, knobR, fill);
            stroke.setColor(0xFFFFFF);
            stroke.setAlpha(alpha);
            canvas.drawCircle(kx, ky, knobR, stroke);
        } else {
            drawIcon(canvas, el.icon, cx, cy - r * 0.14f, r * 0.52f, alpha);
        }
        textPaint.setColor(Color.WHITE);
        textPaint.setAlpha(Math.min(255, alpha + 80));
        textPaint.setTextAlign(Paint.Align.CENTER);
        textPaint.setTextSize(Math.max(9f * density, r * 0.30f));
        textPaint.setShadowLayer(3f, 0, 1f, 0xCC000000);
        canvas.drawText(el.label, cx, cy + r * 0.72f, textPaint);
    }

    private void drawEditChrome(Canvas canvas, int w, int h) {
        float bw = 74 * density;
        float bh = 30 * density;
        float top = 10 * density;
        textPaint.setTextAlign(Paint.Align.CENTER);
        textPaint.setTextSize(13 * density);
        if (!editMode) {
            editButtonRect.set(w / 2f - bw / 2f, top, w / 2f + bw / 2f, top + bh);
            pill(canvas, editButtonRect, "Editar", false);
            return;
        }
        // Barra do modo edicao.
        fill.setStyle(Paint.Style.FILL);
        fill.setColor(0x14060A);
        fill.setAlpha(210);
        canvas.drawRect(0, 0, w, top + bh + 12 * density, fill);
        textPaint.setColor(Color.WHITE);
        textPaint.setAlpha(255);
        canvas.drawText("Arraste cada botão pra onde quiser — salva sozinho",
                w / 2f, top + bh * 0.68f, textPaint);
        resetRect.set(w / 2f - bw - 8 * density, top + bh + 6 * density,
                w / 2f - 8 * density, top + bh * 2 + 6 * density);
        doneRect.set(w / 2f + 8 * density, top + bh + 6 * density,
                w / 2f + bw + 8 * density, top + bh * 2 + 6 * density);
        pill(canvas, resetRect, "Padrão", false);
        pill(canvas, doneRect, "Pronto", true);
    }

    private void pill(Canvas canvas, RectF rect, String label, boolean hot) {
        fill.setStyle(Paint.Style.FILL);
        fill.setColor(hot ? 0xB3121F : 0x14060A);
        fill.setAlpha(200);
        canvas.drawRoundRect(rect, rect.height() / 2f, rect.height() / 2f, fill);
        stroke.setStyle(Paint.Style.STROKE);
        stroke.setStrokeWidth(1.4f * density);
        stroke.setColor(0xE33A47);
        stroke.setAlpha(220);
        canvas.drawRoundRect(rect, rect.height() / 2f, rect.height() / 2f, stroke);
        textPaint.setColor(Color.WHITE);
        textPaint.setAlpha(255);
        canvas.drawText(label, rect.centerX(),
                rect.centerY() + 4.5f * density, textPaint);
    }

    /** Icones vetoriais simples, desenhados na hora (sem asset). */
    private void drawIcon(Canvas canvas, int icon, float cx, float cy,
                          float s, int alpha) {
        iconPaint.setColor(Color.WHITE);
        iconPaint.setAlpha(Math.min(255, alpha + 90));
        iconPaint.setStrokeWidth(Math.max(1.8f * density, s * 0.13f));
        iconPaint.setStrokeCap(Paint.Cap.ROUND);
        iconPaint.setStrokeJoin(Paint.Join.ROUND);
        Path p = new Path();
        switch (icon) {
            case ICON_AIM:
            case ICON_COMBO: {
                iconPaint.setStyle(Paint.Style.STROKE);
                canvas.drawCircle(cx, cy, s * 0.62f, iconPaint);
                canvas.drawLine(cx - s, cy, cx - s * 0.3f, cy, iconPaint);
                canvas.drawLine(cx + s * 0.3f, cy, cx + s, cy, iconPaint);
                canvas.drawLine(cx, cy - s, cx, cy - s * 0.3f, iconPaint);
                canvas.drawLine(cx, cy + s * 0.3f, cx, cy + s, iconPaint);
                if (icon == ICON_COMBO) {
                    iconPaint.setStyle(Paint.Style.FILL);
                    canvas.drawCircle(cx, cy, s * 0.16f, iconPaint);
                }
                break;
            }
            case ICON_FIRE: {
                // Bala com rastro.
                iconPaint.setStyle(Paint.Style.FILL);
                p.moveTo(cx - s * 0.1f, cy - s * 0.95f);
                p.lineTo(cx + s * 0.34f, cy - s * 0.3f);
                p.lineTo(cx + s * 0.34f, cy + s * 0.55f);
                p.lineTo(cx - s * 0.1f, cy + s * 0.55f);
                p.close();
                canvas.drawPath(p, iconPaint);
                iconPaint.setStyle(Paint.Style.STROKE);
                canvas.drawLine(cx - s * 0.55f, cy - s * 0.5f,
                        cx - s * 0.55f, cy + s * 0.55f, iconPaint);
                canvas.drawLine(cx - s * 0.95f, cy - s * 0.1f,
                        cx - s * 0.95f, cy + s * 0.55f, iconPaint);
                break;
            }
            case ICON_KNIFE: {
                iconPaint.setStyle(Paint.Style.FILL);
                p.moveTo(cx + s * 0.85f, cy - s * 0.9f);
                p.quadTo(cx + s * 0.2f, cy - s * 0.15f,
                        cx - s * 0.25f, cy + s * 0.3f);
                p.lineTo(cx - s * 0.05f, cy + s * 0.5f);
                p.quadTo(cx + s * 0.55f, cy - s * 0.1f,
                        cx + s * 0.85f, cy - s * 0.9f);
                canvas.drawPath(p, iconPaint);
                iconPaint.setStyle(Paint.Style.STROKE);
                canvas.drawLine(cx - s * 0.2f, cy + s * 0.42f,
                        cx - s * 0.75f, cy + s * 0.95f, iconPaint);
                break;
            }
            case ICON_RUN:
            case ICON_DODGE:
            case ICON_CROUCH: {
                // Figura humana simples; esquiva inclina + arcos.
                iconPaint.setStyle(Paint.Style.STROKE);
                float lean = icon == ICON_DODGE ? s * 0.45f : s * 0.18f;
                float hipY = cy + (icon == ICON_CROUCH ? s * 0.35f : s * 0.05f);
                canvas.drawCircle(cx + lean, cy - s * 0.72f, s * 0.26f, iconPaint);
                canvas.drawLine(cx + lean, cy - s * 0.46f, cx, hipY, iconPaint);
                canvas.drawLine(cx, hipY, cx - s * 0.62f, cy + s * 0.85f, iconPaint);
                canvas.drawLine(cx, hipY, cx + s * 0.55f,
                        cy + (icon == ICON_CROUCH ? s * 0.45f : s * 0.8f), iconPaint);
                canvas.drawLine(cx + lean * 0.6f, cy - s * 0.3f,
                        cx + s * 0.7f, cy + s * 0.05f, iconPaint);
                if (icon == ICON_DODGE) {
                    RectF arc = new RectF(cx - s * 1.05f, cy - s * 0.7f,
                            cx + s * 0.35f, cy + s * 0.7f);
                    canvas.drawArc(arc, 110, 140, false, iconPaint);
                }
                break;
            }
            case ICON_ACTION: {
                // Mao / pegar: circulo com dedos.
                iconPaint.setStyle(Paint.Style.STROKE);
                canvas.drawCircle(cx, cy + s * 0.25f, s * 0.52f, iconPaint);
                for (int i = -1; i <= 1; i++) {
                    canvas.drawLine(cx + i * s * 0.34f, cy - s * 0.2f,
                            cx + i * s * 0.34f, cy - s * 0.85f, iconPaint);
                }
                break;
            }
            case ICON_RELOAD: {
                iconPaint.setStyle(Paint.Style.STROKE);
                RectF arc = new RectF(cx - s * 0.75f, cy - s * 0.75f,
                        cx + s * 0.75f, cy + s * 0.75f);
                canvas.drawArc(arc, -40, 290, false, iconPaint);
                iconPaint.setStyle(Paint.Style.FILL);
                p.moveTo(cx + s * 0.78f, cy - s * 0.62f);
                p.lineTo(cx + s * 0.28f, cy - s * 0.72f);
                p.lineTo(cx + s * 0.62f, cy - s * 0.2f);
                p.close();
                canvas.drawPath(p, iconPaint);
                canvas.drawCircle(cx, cy, s * 0.14f, iconPaint);
                break;
            }
            case ICON_SWAP: {
                // Duas figuras + setas de troca.
                iconPaint.setStyle(Paint.Style.STROKE);
                canvas.drawCircle(cx - s * 0.45f, cy - s * 0.45f, s * 0.3f, iconPaint);
                canvas.drawCircle(cx + s * 0.45f, cy + s * 0.45f, s * 0.3f, iconPaint);
                canvas.drawLine(cx - s * 0.1f, cy - s * 0.75f,
                        cx + s * 0.75f, cy - s * 0.75f, iconPaint);
                canvas.drawLine(cx + s * 0.75f, cy - s * 0.75f,
                        cx + s * 0.45f, cy - s * 1.0f, iconPaint);
                canvas.drawLine(cx + s * 0.1f, cy + s * 0.75f,
                        cx - s * 0.75f, cy + s * 0.75f, iconPaint);
                canvas.drawLine(cx - s * 0.75f, cy + s * 0.75f,
                        cx - s * 0.45f, cy + s * 1.0f, iconPaint);
                break;
            }
            case ICON_HEAL: {
                iconPaint.setStyle(Paint.Style.FILL);
                float t = s * 0.34f;
                canvas.drawRect(cx - t / 2, cy - s * 0.85f, cx + t / 2,
                        cy + s * 0.85f, iconPaint);
                canvas.drawRect(cx - s * 0.85f, cy - t / 2, cx + s * 0.85f,
                        cy + t / 2, iconPaint);
                break;
            }
            case ICON_SUB: {
                // Granada / sub-arma.
                iconPaint.setStyle(Paint.Style.STROKE);
                canvas.drawCircle(cx, cy + s * 0.3f, s * 0.58f, iconPaint);
                canvas.drawRect(cx - s * 0.22f, cy - s * 0.62f,
                        cx + s * 0.22f, cy - s * 0.25f, iconPaint);
                canvas.drawLine(cx + s * 0.22f, cy - s * 0.55f,
                        cx + s * 0.7f, cy - s * 0.85f, iconPaint);
                break;
            }
            case ICON_LIGHT: {
                iconPaint.setStyle(Paint.Style.FILL);
                p.moveTo(cx - s * 0.3f, cy - s * 0.85f);
                p.lineTo(cx + s * 0.3f, cy - s * 0.85f);
                p.lineTo(cx + s * 0.18f, cy - s * 0.25f);
                p.lineTo(cx - s * 0.18f, cy - s * 0.25f);
                p.close();
                canvas.drawPath(p, iconPaint);
                iconPaint.setStyle(Paint.Style.STROKE);
                canvas.drawLine(cx - s * 0.55f, cy + s * 0.15f,
                        cx - s * 0.85f, cy + s * 0.85f, iconPaint);
                canvas.drawLine(cx, cy + s * 0.2f, cx, cy + s * 0.95f, iconPaint);
                canvas.drawLine(cx + s * 0.55f, cy + s * 0.15f,
                        cx + s * 0.85f, cy + s * 0.85f, iconPaint);
                break;
            }
            case ICON_MAP: {
                iconPaint.setStyle(Paint.Style.STROKE);
                p.moveTo(cx - s * 0.85f, cy - s * 0.6f);
                p.lineTo(cx - s * 0.3f, cy - s * 0.85f);
                p.lineTo(cx + s * 0.3f, cy - s * 0.6f);
                p.lineTo(cx + s * 0.85f, cy - s * 0.85f);
                p.lineTo(cx + s * 0.85f, cy + s * 0.6f);
                p.lineTo(cx + s * 0.3f, cy + s * 0.85f);
                p.lineTo(cx - s * 0.3f, cy + s * 0.6f);
                p.lineTo(cx - s * 0.85f, cy + s * 0.85f);
                p.close();
                canvas.drawPath(p, iconPaint);
                canvas.drawLine(cx - s * 0.3f, cy - s * 0.85f,
                        cx - s * 0.3f, cy + s * 0.6f, iconPaint);
                canvas.drawLine(cx + s * 0.3f, cy - s * 0.6f,
                        cx + s * 0.3f, cy + s * 0.85f, iconPaint);
                break;
            }
            case ICON_PAUSE: {
                iconPaint.setStyle(Paint.Style.FILL);
                canvas.drawRect(cx - s * 0.62f, cy - s * 0.8f,
                        cx - s * 0.18f, cy + s * 0.8f, iconPaint);
                canvas.drawRect(cx + s * 0.18f, cy - s * 0.8f,
                        cx + s * 0.62f, cy + s * 0.8f, iconPaint);
                break;
            }
            case ICON_WEAPON: {
                // Pistola simplificada.
                iconPaint.setStyle(Paint.Style.FILL);
                p.moveTo(cx - s * 0.9f, cy - s * 0.45f);
                p.lineTo(cx + s * 0.9f, cy - s * 0.45f);
                p.lineTo(cx + s * 0.9f, cy - s * 0.05f);
                p.lineTo(cx + s * 0.05f, cy - s * 0.05f);
                p.lineTo(cx - s * 0.25f, cy + s * 0.85f);
                p.lineTo(cx - s * 0.7f, cy + s * 0.85f);
                p.lineTo(cx - s * 0.5f, cy - s * 0.05f);
                p.lineTo(cx - s * 0.9f, cy - s * 0.05f);
                p.close();
                canvas.drawPath(p, iconPaint);
                break;
            }
            default:
                break;
        }
    }
}
