package com.nacho.revelations2;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.provider.Settings;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewGroup;
import android.widget.ArrayAdapter;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.HorizontalScrollView;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.Spinner;
import android.widget.TextView;

import java.io.File;
import java.io.FileWriter;
import java.io.IOException;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.RandomAccessFile;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

/**
 * Launcher with swipeable tabs. No game artwork is bundled in the APK
 * or the repository: the background is read at runtime from the user's
 * own game folder (/sdcard/Revelations2/launcher_bg.jpg|png, or the
 * TitleImage.png/DashboardIconImage.png from their extracted copy),
 * falling back to
 * a plain dark gradient with the title text. The tab panel sits as a
 * translucent bar along the bottom. Landscape fullscreen; on the
 * S24 FE that is 2340x1080 (19.5:9).
 *
 * Tabs (swipe sideways with page snap, or tap the tab titles):
 *   Jogar       - game-file status, storage permission, big play button
 *   Graficos    - internal resolution, frame generation
 *   Desempenho  - FPS cap, performance toggles, Vulkan driver
 *                 (sistema / RADV Xclipse / MaliSX2 pra GPU Mali)
 *   Relatorios  - tail of rev2-log.txt (rev2 perf lines + errors)
 *
 * Options are persisted in SharedPreferences and mirrored to
 * /sdcard/Revelations2/rev2-options.txt, which main.cpp reads at startup.
 */
public final class MainActivity extends Activity {
    /** This is where the game files go. */
    static final String GAME_DIR = "/sdcard/Revelations2";
    /** Carimbo visivel da build (launcher, overlay, LEIA-ME, log). */
    static final String APP_VERSION = "beta1";
    // Defaults provados no aparelho (beta1). DEVEM bater com os
    // defaults nativos: se o rev2-options.txt faltar/estiver velho,
    // o nativo cai nos mesmos valores -- nada de VRS desligado,
    // driver do sistema ou submit agrupado por divergencia.
    private static final int DEFAULT_FPS_CAP = 30;
    private static final int DEFAULT_RES_HEIGHT = 720;
    private static final int DEFAULT_FRAME_GEN = 1;
    private static final int DEFAULT_VRS = 2;          // 2x2
    private static final int DEFAULT_SUBMIT = 2;       // coalescido 8ms
    private static final int DEFAULT_ASYNC_SHADERS = 1;
    private static final String DEFAULT_DRIVER = "radv";
    private static final int DEFAULT_SUSTAINED = 0;
    private static final int DEFAULT_FIFO = 1;
    /** Episode 1 base release 0.0.0.3 (Title ID 5841144C). */
    static final long EXPECTED_XEX_SIZE = 28364800L;
    /** Sentinel data file: MT Framework title archive. */
    static final String TITLE_ARC = "nativeXenon/arc/X360/Title.arc";
    static final long EXPECTED_TITLE_ARC_SIZE = 15973238L;

    // Palette (alfa6 premium): blood red + near-black glass, to
    // match the Claire/Moira key art the professor sent.
    private static final int BG_DEEP = 0xFF12030A;   // near-black red
    private static final int BG_PANEL = 0xCC16060C;  // translucent glass
    private static final int NEON_CYAN = 0xFFFF4D5E;    // blood-red trim
    private static final int REV2_RED = 0xFFE11D2E;  // play-button accent
    private static final int REV2_RED_DARK = 0xFF7F1D1D;
    private static final int TEXT_MAIN = 0xFFFFF5F5;
    private static final int TEXT_DIM = 0xFFE8B9BE;

    private static final String PREFS = "rev2_options";
    private static final String[] TAB_TITLES =
            {"Jogo", "Imagem", "Desempenho", "Sistema", "Driver GPU", "Pasta do jogo"};
    private static final String[] SECTION_ICONS =
            {"\u25B6", "\u25A6", "\u25D0", "\u2699", "\u25A4", "\u25A1"};
    private static final int[] FPS_CAPS = {30, 60, 90, 120, 0};
    private static final String[] FPS_LABELS =
            {"30 FPS (original do 360)", "60 FPS (experimental)", "90 FPS",
            "120 FPS", "Ilimitado"};
    // Unified internal resolution (Graficos tab): heights below 720 use
    // the guest video mode (kernel clamps to >=640x480, so 854x480 is
    // the floor), above 720 use the SDK integer draw scale.
    private static final int[] RES_HEIGHTS = {480, 540, 720, 1440, 2160};
    private static final String[] RES_LABELS = {
            "854x480 (mais leve)", "960x540 (leve)", "1280x720 (padrão)",
            "2560x1440 (pesado)", "3840x2160 (muito pesado)"};
    private static final int[] FRAME_GENS = {1, 2};
    private static final String[] FRAME_GEN_LABELS =
            {"Desligado", "2x (experimental)"};
    // Performance A/B toggles: 0 = fast path (default), 1 = accurate.
    private static final int[] TOGGLES = {0, 1};
    private static final String[] MEMEXPORT_LABELS =
            {"Desligado (rápido)", "Ligado (preciso)"};
    private static final String[] OCCLUSION_LABELS =
            {"Contagem falsa (rápido)", "Real (preciso)"};
    private static final String[] ANISO_LABELS =
            {"Desligado (rápido)", "8x (nítido)"};
    // Custom Vulkan driver: 0 = system, 1 = RADV Xclipse (default,
    // embedded in the APK), 2 = MaliSX2 (embedded, GPU Mali only).
    // A newer .so dropped in /sdcard/Revelations2/driver/ wins.
    private static final String[] SKIP_INCOMPLETE_LABELS =
            {"Apresentar (suave)", "Pular frame (padrão SDK)"};
    private static final int[] PIPELINE_THREADS = {1, 2, 4};
    private static final String[] PIPELINE_THREADS_LABELS =
            {"1 (leve)", "2 (recomendado)", "4 (compila rápido)"};
    private static final String[] DRIVER_VALUES = {"system", "radv", "mali"};
    private static final String[] DRIVER_LABELS =
            {"Sistema", "RADV Xclipse", "MaliSX2 (GPU Mali)"};
    static final String DRIVER_DIR = GAME_DIR + "/driver";
    // Alfa4 VRS: fragment shading rate cut (480p-class shading cost).
    private static final int[] VRS_VALUES = {0, 1, 2, 3};
    private static final String[] VRS_LABELS = {
            "Desligado (720p cheio)", "2x1 (leve)",
            "2x2 (tipo 480p, recomendado)", "4x2 (extremo)"};

    private TextView status;
    private TextView reportText;
    private Spinner fpsSpinner;
    private Spinner resSpinner;
    private Spinner frameGenSpinner;
    private Spinner memexportSpinner;
    private Spinner occlusionSpinner;
    private Spinner anisoSpinner;
    private Spinner submitSpinner;
    private Spinner skipIncompleteSpinner;
    private Spinner pipelineThreadsSpinner;
    private Spinner clearPageSpinner;
    private Spinner affinitySpinner;
    private Spinner msaaSpinner;
    private Spinner asyncShaderSpinner;
    private Spinner adpfSpinner;
    private Spinner driverSpinner;
    private Spinner vrsSpinner;
    private Spinner fifoSpinner;
    private Spinner gammaSpinner;
    private Spinner unclippedSpinner;
    private Spinner sustainedSpinner;
    private Spinner touchHudSpinner;
    private Spinner touchOpacitySpinner;
    private Spinner touchSizeSpinner;
    private String driverOrigin = "";
    private TextView driverStatus;
    private boolean driverExtracting;
    private boolean packageExtracting;
    private String packageStatus = "";
    private String packageTriedSignature = "";
    private final java.util.Set<String> dlcLoggedSignatures =
            new java.util.HashSet<>();
    private PagerScrollView pager;
    private final List<View> pages = new ArrayList<>();
    private final List<TextView> tabViews = new ArrayList<>();
    private final List<TextView> iconViews = new ArrayList<>();
    private final List<TextView> topTabViews = new ArrayList<>();
    private final List<Runnable> pillRefreshers = new ArrayList<>();
    private TextView clockView;
    private TextView specView;
    private GaugeView gaugeRes;
    private GaugeView gaugeFps;
    private GaugeView gaugeVrs;
    private int currentPage = 0;

    /**
     * Horizontal pager: one full-width page per tab, snaps to the nearest
     * page on release and to the next/previous page on a fling.
     */
    private final class PagerScrollView extends HorizontalScrollView {
        private boolean flingHandled;

        PagerScrollView() {
            super(MainActivity.this);
            setHorizontalScrollBarEnabled(false);
            setOverScrollMode(View.OVER_SCROLL_NEVER);
            setFillViewport(true);
        }

        @Override
        public void fling(int velocityX) {
            int page = currentPage;
            if (velocityX > 700) {
                page++;
            } else if (velocityX < -700) {
                page--;
            }
            flingHandled = true;
            goToPage(page, true);
        }

        @Override
        public boolean onTouchEvent(MotionEvent event) {
            if (event.getActionMasked() == MotionEvent.ACTION_DOWN) {
                flingHandled = false;
            }
            boolean handled = super.onTouchEvent(event);
            int action = event.getActionMasked();
            if ((action == MotionEvent.ACTION_UP
                    || action == MotionEvent.ACTION_CANCEL) && !flingHandled) {
                int width = getWidth();
                if (width > 0) {
                    goToPage(Math.round((float) getScrollX() / width), true);
                }
            }
            return handled;
        }

        @Override
        protected void onScrollChanged(int l, int t, int oldl, int oldt) {
            super.onScrollChanged(l, t, oldl, oldt);
            int width = getWidth();
            if (width > 0) {
                updateTabIndicator(Math.round((float) l / width));
            }
        }
    }

    private void goToPage(int page, boolean smooth) {
        page = Math.max(0, Math.min(pages.isEmpty() ? TAB_TITLES.length - 1 : pages.size() - 1, page));
        currentPage = page;
        updateTabIndicator(page);
        if (pager != null && pager.getWidth() > 0) {
            int x = page * pager.getWidth();
            if (smooth) {
                pager.smoothScrollTo(x, 0);
            } else {
                pager.scrollTo(x, 0);
            }
        }
        if (page == pages.size() - 1) {
            refreshReports();
        }
    }

    private void updateTabIndicator(int active) {
        for (int i = 0; i < iconViews.size(); i++) {
            boolean sel = i == active;
            TextView icon = iconViews.get(i);
            icon.setTextColor(sel ? Color.WHITE : TEXT_DIM);
            icon.setBackground(roundedStroke(sel ? 0xE6B3121F : 0xB316060C,
                    sel ? Color.WHITE : 0x88FF4D5E, dp(14)));
            icon.setElevation(sel ? dp(6) : 0);
        }
        for (int i = 0; i < topTabViews.size(); i++) {
            boolean sel = (i == 0 && active == 0) || (i == 1 && active != 0);
            TextView tab = topTabViews.get(i);
            tab.setTextColor(sel ? 0xFF1A0406 : TEXT_DIM);
            tab.setTypeface(Typeface.DEFAULT_BOLD);
            tab.setBackground(sel ? new SkewDrawable(Color.WHITE)
                    : new SkewDrawable(0x00000000));
        }
        for (int i = 0; i < tabViews.size(); i++) {
            tabViews.get(i).setTextColor(i == active ? NEON_CYAN : TEXT_DIM);
        }
    }

    /** Parallelogram faixa inclinada (aba ativa estilo referencia). */
    private final class SkewDrawable extends android.graphics.drawable.Drawable {
        private final android.graphics.Paint paint = new android.graphics.Paint(
                android.graphics.Paint.ANTI_ALIAS_FLAG);
        SkewDrawable(int color) { paint.setColor(color); }
        @Override public void draw(android.graphics.Canvas canvas) {
            android.graphics.Rect b = getBounds();
            float skew = dp(14);
            android.graphics.Path path = new android.graphics.Path();
            path.moveTo(b.left + skew, b.top);
            path.lineTo(b.right, b.top);
            path.lineTo(b.right - skew, b.bottom);
            path.lineTo(b.left, b.bottom);
            path.close();
            canvas.drawPath(path, paint);
        }
        @Override public void setAlpha(int alpha) { paint.setAlpha(alpha); }
        @Override public void setColorFilter(android.graphics.ColorFilter cf) {
            paint.setColorFilter(cf);
        }
        @Override public int getOpacity() {
            return android.graphics.PixelFormat.TRANSLUCENT;
        }
    }

    /** Card translucido com cantos cortados (clip path). */
    private final class CutCard extends LinearLayout {
        CutCard() {
            super(MainActivity.this);
            setOrientation(VERTICAL);
            setPadding(dp(16), dp(12), dp(16), dp(14));
            setWillNotDraw(false);
        }
        @Override protected void onDraw(android.graphics.Canvas canvas) {
            float w = getWidth(), h = getHeight(), c = dp(18);
            android.graphics.Path path = new android.graphics.Path();
            path.moveTo(c, 0); path.lineTo(w, 0); path.lineTo(w, h - c);
            path.lineTo(w - c, h); path.lineTo(0, h); path.lineTo(0, c);
            path.close();
            android.graphics.Paint fill = new android.graphics.Paint(
                    android.graphics.Paint.ANTI_ALIAS_FLAG);
            fill.setColor(0xD91A060D);
            canvas.drawPath(path, fill);
            android.graphics.Paint stroke = new android.graphics.Paint(
                    android.graphics.Paint.ANTI_ALIAS_FLAG);
            stroke.setStyle(android.graphics.Paint.Style.STROKE);
            stroke.setStrokeWidth(dp(1));
            stroke.setColor(0xAAFF4D5E);
            canvas.drawPath(path, stroke);
            super.onDraw(canvas);
        }
    }

    /** Medidor circular (resolucao/FPS/VRS) da tela Jogo. */
    private final class GaugeView extends View {
        private String value = "";
        private final String caption;
        private final int color;
        private float fraction = 0.7f;
        GaugeView(String caption, int color) {
            super(MainActivity.this);
            this.caption = caption;
            this.color = color;
            setMinimumWidth(dp(92));
            setMinimumHeight(dp(108));
        }
        void setValue(String v, float f) {
            value = v; fraction = Math.max(0.05f, Math.min(1f, f));
            invalidate();
        }
        @Override protected void onDraw(android.graphics.Canvas canvas) {
            float cx = getWidth() / 2f, cy = dp(42), r = dp(34);
            android.graphics.Paint arc = new android.graphics.Paint(
                    android.graphics.Paint.ANTI_ALIAS_FLAG);
            arc.setStyle(android.graphics.Paint.Style.STROKE);
            arc.setStrokeWidth(dp(6));
            arc.setStrokeCap(android.graphics.Paint.Cap.ROUND);
            arc.setColor(0x44FFFFFF);
            canvas.drawArc(cx - r, cy - r, cx + r, cy + r, -90, 360, false, arc);
            arc.setColor(color);
            canvas.drawArc(cx - r, cy - r, cx + r, cy + r, -90,
                    360 * fraction, false, arc);
            float ang = (float) Math.toRadians(-90 + 360 * fraction);
            android.graphics.Paint dot = new android.graphics.Paint(
                    android.graphics.Paint.ANTI_ALIAS_FLAG);
            dot.setColor(Color.WHITE);
            canvas.drawCircle(cx + r * (float) Math.cos(ang),
                    cy + r * (float) Math.sin(ang), dp(5), dot);
            android.graphics.Paint text = new android.graphics.Paint(
                    android.graphics.Paint.ANTI_ALIAS_FLAG);
            text.setColor(Color.WHITE);
            text.setTextAlign(android.graphics.Paint.Align.CENTER);
            text.setTypeface(Typeface.DEFAULT_BOLD);
            text.setTextSize(dp(17));
            canvas.drawText(value, cx, cy + dp(6), text);
            text.setTypeface(Typeface.DEFAULT);
            text.setTextSize(dp(12));
            text.setColor(TEXT_DIM);
            canvas.drawText(caption, cx, cy + r + dp(22), text);
        }
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        // Alfa7: create /sdcard/Revelations2 (+ driver/, rev2-data/,
        // LEIA-ME.txt) on first launch. Without file permission this
        // is a no-op; refresh() (onResume) retries once it is granted.
        ensureGameFolder();
        Diag.log("MainActivity.onCreate enter " + APP_VERSION
                + ", sdk=" + Build.VERSION.SDK_INT);

        Thread.UncaughtExceptionHandler previous = Thread.getDefaultUncaughtExceptionHandler();
        Thread.setDefaultUncaughtExceptionHandler((thread, error) -> {
            Diag.logThrowable("uncaught in " + thread.getName(), error);
            if (previous != null) {
                previous.uncaughtException(thread, error);
            }
        });

        FrameLayout frame = new FrameLayout(this);
        frame.setBackgroundColor(BG_DEEP);
        ImageView background = backgroundImage();
        if (background != null) {
            frame.addView(background, new FrameLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT,
                    ViewGroup.LayoutParams.MATCH_PARENT));
        }
        // Soft vignette so the panel and text stay readable over the art.
        View scrim = new View(this);
        GradientDrawable scrimGradient = new GradientDrawable(
                GradientDrawable.Orientation.TOP_BOTTOM,
                new int[] {0x6612030A, 0x0012030A, 0x1A12030A, 0xE612030A});
        scrim.setBackground(scrimGradient);
        frame.addView(scrim, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT));


        SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        fpsSpinner = optionSpinner(FPS_LABELS,
                indexOf(FPS_CAPS, prefs.getInt("fps_cap", DEFAULT_FPS_CAP),
                        DEFAULT_FPS_CAP));
        // Migrate old prefs: resolution_scale>1 wins, else video_mode.
        int migratedHeight = prefs.getInt("resolution_height", 0);
        if (migratedHeight == 0) {
            int oldScale = prefs.getInt("resolution_scale", 1);
            migratedHeight = oldScale > 1 ? oldScale * 720
                    : prefs.getInt("video_mode", 720);
        }
        resSpinner = optionSpinner(RES_LABELS,
                indexOf(RES_HEIGHTS, migratedHeight));
        frameGenSpinner = optionSpinner(FRAME_GEN_LABELS,
                indexOf(FRAME_GENS, prefs.getInt("frame_gen", 1)));
        memexportSpinner = optionSpinner(MEMEXPORT_LABELS,
                indexOf(TOGGLES, prefs.getInt("memexport_readback", 0)));
        occlusionSpinner = optionSpinner(OCCLUSION_LABELS,
                indexOf(TOGGLES, prefs.getInt("occlusion_query", 0)));
        anisoSpinner = optionSpinner(ANISO_LABELS,
                indexOf(TOGGLES, prefs.getInt("anisotropic", 0)));
        // Alfa5: coalesced submit (8 ms window) is the new default --
        // grouped starved the GPU, per-buffer breaks the render pass
        // at every primary buffer. New pref key so the old default
        // does not stick.
        submitSpinner = optionSpinner(
                new String[]{"Agrupado", "A cada buffer",
                        "Coalescido 8ms (recomendado)"},
                indexOf(new int[]{0, 1, 2},
                        prefs.getInt("submit_each_buffer_v3", DEFAULT_SUBMIT),
                        DEFAULT_SUBMIT));
        skipIncompleteSpinner = optionSpinner(SKIP_INCOMPLETE_LABELS,
                indexOf(TOGGLES, prefs.getInt("skip_incomplete_frames", 0)));
        pipelineThreadsSpinner = optionSpinner(PIPELINE_THREADS_LABELS,
                indexOf(PIPELINE_THREADS, prefs.getInt("pipeline_threads", 2)));
        clearPageSpinner = optionSpinner(
                new String[]{"Desligado (rápido)", "Ligado (padrão SDK)"},
                indexOf(TOGGLES, prefs.getInt("clear_page_state", 0)));
        affinitySpinner = optionSpinner(
                new String[]{"Desligado", "Ligado (recomendado)"},
                indexOf(TOGGLES, prefs.getInt("affinity", 1)));
        msaaSpinner = optionSpinner(
                new String[]{"Desligado (rápido)", "Ligado (nativo 2x)"},
                indexOf(TOGGLES, prefs.getInt("msaa2x", 0)));
        // debug3: async compile + startup precompile is the pair that
        // keeps first-appearance pipelines off the frame path. New
        // pref key so the old sync default does not stick.
        asyncShaderSpinner = optionSpinner(
                new String[]{"Síncrono (trava na 1ª vez)",
                        "Assíncrono + pré-compilar (recomendado)"},
                indexOf(TOGGLES,
                        prefs.getInt("async_shaders_v2", DEFAULT_ASYNC_SHADERS),
                        DEFAULT_ASYNC_SHADERS));
        adpfSpinner = optionSpinner(
                new String[]{"Desligado", "Ligado (recomendado)"},
                indexOf(TOGGLES, prefs.getInt("adpf", 1)));
        // Same pref key as alfa6: a saved "radv"/"system" keeps its
        // meaning, "mali" is new, and the default stays RADV (the
        // professor's S24 FE / Xclipse). Unknown values -> RADV.
        driverSpinner = optionSpinner(DRIVER_LABELS,
                driverIndex(prefs.getString("vulkan_driver_v2",
                        DEFAULT_DRIVER)));
        vrsSpinner = optionSpinner(VRS_LABELS,
                indexOf(VRS_VALUES, prefs.getInt("vrs", DEFAULT_VRS),
                        DEFAULT_VRS));
        fifoSpinner = optionSpinner(
                new String[]{"Mailbox", "FIFO (padrão)"},
                // Alfa12: FIFO vira o padrao (fila absorve o
                // jitter de producao a 30 fps); chave nova pra
                // quem tinha mailbox salvo herdar o novo padrao.
                indexOf(TOGGLES,
                        prefs.getInt("fifo_present_v2", DEFAULT_FIFO),
                        DEFAULT_FIFO));
        gammaSpinner = optionSpinner(
                new String[]{"Preciso (UNORM16)", "Rápido (sRGB)"},
                indexOf(TOGGLES, prefs.getInt("gamma_fast", 0)));
        unclippedSpinner = optionSpinner(
                new String[]{"Desligado (padrão SDK)", "Ligado (CPU)"},
                indexOf(TOGGLES, prefs.getInt("unclipped_cpu", 0)));
        // Alfa6 heat: sustained mode held clocks up (+2 degrees).
        sustainedSpinner = optionSpinner(
                new String[]{"Desligado (menos calor, recomendado)",
                        "Ligado (clock travado)"},
                indexOf(TOGGLES,
                        prefs.getInt("sustained_mode", DEFAULT_SUSTAINED),
                        DEFAULT_SUSTAINED));
        // Alfa11: HUD touch com icones por acao (sem botao de Xbox),
        // layout arrastavel dentro do jogo (botao Editar no topo).
        touchHudSpinner = optionSpinner(
                new String[]{"Desligado", "Ligado (recomendado sem controle)"},
                indexOf(TOGGLES, prefs.getInt("touch_hud", 1)));
        touchOpacitySpinner = optionSpinner(
                new String[]{"35%", "50%", "65%", "80%"},
                indexOf(new int[]{35, 50, 65, 80},
                        prefs.getInt("touch_hud_opacity", 50)));
        touchSizeSpinner = optionSpinner(
                new String[]{"80%", "100%", "120%", "140%"},
                indexOf(new int[]{80, 100, 120, 140},
                        prefs.getInt("touch_hud_size", 100)));

        // ---- Launcher estilo referencia (PES recomp), paleta Rev2 ----
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(dp(22), dp(10), dp(22), dp(14));

        LinearLayout topBar = new LinearLayout(this);
        topBar.setOrientation(LinearLayout.HORIZONTAL);
        topBar.setGravity(Gravity.CENTER_VERTICAL);
        String[] topTitles = {"Jogo", "Ajustes"};
        for (int i = 0; i < topTitles.length; i++) {
            final int idx = i;
            TextView tab = label(topTitles[i], 20);
            tab.setGravity(Gravity.CENTER);
            tab.setPadding(dp(26), dp(6), dp(26), dp(6));
            tab.setOnClickListener(v -> goToPage(idx == 0 ? 0 : 1, true));
            topTabViews.add(tab);
            topBar.addView(tab);
        }
        View spacer = new View(this);
        topBar.addView(spacer, new LinearLayout.LayoutParams(0, 1, 1f));
        TextView lang = label("\u25CE  PT-BR  \u25BE", 14);
        lang.setTextColor(0xFF1A0406);
        lang.setTypeface(Typeface.DEFAULT_BOLD);
        lang.setPadding(dp(16), dp(7), dp(16), dp(7));
        lang.setBackground(roundedStroke(Color.WHITE, Color.WHITE, dp(20)));
        topBar.addView(lang);
        TextView folderTop = label("  \u25A1  \u2600  ", 18);
        folderTop.setTextColor(Color.WHITE);
        folderTop.setShadowLayer(6f, 0f, 2f, 0xCC000000);
        topBar.addView(folderTop);
        clockView = label("", 19);
        clockView.setTextColor(Color.WHITE);
        clockView.setShadowLayer(6f, 0f, 2f, 0xCC000000);
        topBar.addView(clockView);
        root.addView(topBar);
        updateClock();

        LinearLayout iconRow = new LinearLayout(this);
        iconRow.setOrientation(LinearLayout.HORIZONTAL);
        iconRow.setPadding(0, dp(10), 0, dp(6));
        for (int i = 0; i < TAB_TITLES.length; i++) {
            final int page = i;
            TextView icon = label(SECTION_ICONS[i], 24);
            icon.setGravity(Gravity.CENTER);
            icon.setContentDescription(TAB_TITLES[i]);
            icon.setOnClickListener(v -> goToPage(page, true));
            iconViews.add(icon);
            LinearLayout.LayoutParams ip = new LinearLayout.LayoutParams(dp(58), dp(58));
            ip.setMargins(0, 0, dp(12), 0);
            iconRow.addView(icon, ip);
            TextView hidden = label(TAB_TITLES[i], 1);
            hidden.setVisibility(View.GONE);
            tabViews.add(hidden);
        }
        TextView sectionName = label("Revelations 2 Beta \u00b7 "
                + APP_VERSION, 17);
        sectionName.setTypeface(Typeface.DEFAULT_BOLD);
        sectionName.setShadowLayer(6f, 0f, 2f, 0xCC000000);
        sectionName.setGravity(Gravity.CENTER_VERTICAL);
        iconRow.addView(sectionName);
        root.addView(iconRow);

        pages.add(playPage());
        pages.add(scrollable(graphicsPage()));
        pages.add(scrollable(performancePage()));
        pages.add(scrollable(systemPage()));
        pages.add(scrollable(driverPage()));
        pages.add(folderPage());

        LinearLayout pageRow = new LinearLayout(this);
        pageRow.setOrientation(LinearLayout.HORIZONTAL);
        for (View page : pages) {
            pageRow.addView(page, new LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT,
                    ViewGroup.LayoutParams.MATCH_PARENT));
        }
        pager = new PagerScrollView();
        pager.addView(pageRow, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.MATCH_PARENT));
        pager.addOnLayoutChangeListener((v, left, top, right, bottom,
                oldLeft, oldTop, oldRight, oldBottom) -> {
            int width = right - left;
            if (width <= 0) return;
            boolean changed = false;
            for (View page : pages) {
                ViewGroup.LayoutParams params = page.getLayoutParams();
                if (params.width != width) {
                    params.width = width;
                    page.setLayoutParams(params);
                    changed = true;
                }
            }
            if (changed) pager.post(() -> goToPage(currentPage, false));
        });
        root.addView(pager, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));
        frame.addView(root, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT));
        setContentView(frame);

        updateTabIndicator(0);
        refresh();
        refreshReports();
        Diag.log("MainActivity.onCreate done");
    }

    private void updateClock() {
        if (clockView == null) return;
        clockView.setText(new java.text.SimpleDateFormat("HH:mm",
                java.util.Locale.ROOT).format(new java.util.Date()));
        clockView.postDelayed(this::updateClock, 20000);
    }

    private CutCard card(String title, String recommended) {
        CutCard card = new CutCard();
        LinearLayout head = new LinearLayout(this);
        head.setOrientation(LinearLayout.HORIZONTAL);
        head.setGravity(Gravity.CENTER_VERTICAL);
        TextView t = label("/  " + title, 17);
        t.setTypeface(Typeface.create(Typeface.DEFAULT, Typeface.BOLD_ITALIC));
        t.setTextColor(Color.WHITE);
        head.addView(t, new LinearLayout.LayoutParams(0,
                ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        if (recommended != null && !recommended.isEmpty()) {
            TextView rec = label("Recomendado: " + recommended, 12);
            rec.setTextColor(TEXT_DIM);
            head.addView(rec);
        }
        card.addView(head);
        return card;
    }

    private LinearLayout cardRow(View... cards) {
        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        for (int i = 0; i < cards.length; i++) {
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                    0, ViewGroup.LayoutParams.MATCH_PARENT, 1f);
            if (i > 0) lp.setMargins(dp(14), 0, 0, 0);
            row.addView(cards[i], lp);
        }
        return row;
    }

    /** Seletor em pilula ligado ao Spinner que saveOptions() le. */
    private View pillSelector(Spinner spinner, String[] labels) {
        HorizontalScrollView scroll = new HorizontalScrollView(this);
        scroll.setHorizontalScrollBarEnabled(false);
        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        row.setBackground(roundedStroke(0x6612030A, 0x00000000, dp(22)));
        row.setPadding(dp(4), dp(4), dp(4), dp(4));
        List<TextView> pills = new ArrayList<>();
        for (int i = 0; i < labels.length; i++) {
            final int idx = i;
            TextView pill = label(labels[i], 13);
            pill.setGravity(Gravity.CENTER);
            pill.setPadding(dp(16), dp(8), dp(16), dp(8));
            pill.setOnClickListener(v -> {
                spinner.setSelection(idx);
                refreshPills();
                saveOptions();
                refreshGauges();
                if (spinner == driverSpinner) {
                    refreshDriverStatus();
                }
            });
            pills.add(pill);
            row.addView(pill);
        }
        Runnable refresher = () -> {
            int sel = spinner.getSelectedItemPosition();
            for (int i = 0; i < pills.size(); i++) {
                boolean active = i == sel;
                pills.get(i).setTextColor(active ? Color.WHITE : TEXT_DIM);
                pills.get(i).setTypeface(active
                        ? Typeface.DEFAULT_BOLD : Typeface.DEFAULT);
                pills.get(i).setBackground(active
                        ? roundedStroke(0xFFE11D2E, 0xFFFF8A94, dp(18))
                        : roundedStroke(0x00000000, 0x00000000, dp(18)));
            }
        };
        pillRefreshers.add(refresher);
        refresher.run();
        scroll.addView(row);
        return scroll;
    }

    private void refreshPills() {
        for (Runnable r : pillRefreshers) r.run();
    }

    private View optionCard(String title, String recommended,
            Spinner spinner, String[] labels, String noteText) {
        CutCard card = card(title, recommended);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.topMargin = dp(10);
        card.addView(pillSelector(spinner, labels), lp);
        if (noteText != null && !noteText.isEmpty()) {
            TextView n = note(noteText);
            n.setPadding(0, dp(8), 0, 0);
            card.addView(n);
        }
        return card;
    }

    private Button bigButton(String text, boolean primary) {
        Button b = new Button(this);
        b.setText(text);
        b.setTextColor(Color.WHITE);
        b.setTextSize(primary ? 20 : 14);
        b.setTypeface(Typeface.create(Typeface.DEFAULT, Typeface.BOLD_ITALIC));
        b.setAllCaps(true);
        if (primary) {
            GradientDrawable bg = new GradientDrawable(
                    GradientDrawable.Orientation.LEFT_RIGHT,
                    new int[] {0xFFFF3B4E, REV2_RED, REV2_RED_DARK});
            bg.setCornerRadius(dp(8));
            bg.setStroke(dp(1), 0xFFFFC9CE);
            b.setBackground(bg);
            b.setElevation(dp(8));
            b.setPadding(dp(28), dp(14), dp(28), dp(14));
        } else {
            b.setBackground(roundedStroke(0x553A0A12, 0xAAFF4D5E, dp(8)));
            b.setPadding(dp(18), dp(10), dp(18), dp(10));
        }
        return b;
    }

    private void refreshGauges() {
        if (gaugeRes == null) return;
        int resH = RES_HEIGHTS[resSpinner.getSelectedItemPosition()];
        int cap = FPS_CAPS[fpsSpinner.getSelectedItemPosition()];
        int vrs = VRS_VALUES[vrsSpinner.getSelectedItemPosition()];
        gaugeRes.setValue(resH + "p", resH / 2160f);
        gaugeFps.setValue(cap == 0 ? "∞" : String.valueOf(cap),
                cap == 0 ? 1f : cap / 120f);
        gaugeVrs.setValue(new String[]{"Desl.", "2x1", "2x2", "4x2"}[vrs],
                0.25f + vrs * 0.25f);
        if (specView != null) {
            specView.setText(resH + "p  ·  " + (cap == 0 ? "sem limite" : cap + " FPS")
                    + "  ·  VRS " + new String[]{"desl.", "2x1", "2x2", "4x2"}[vrs]
                    + "\n" + APP_VERSION + "  ·  Episódio 1  ·  PT-BR");
        }
    }

    /** Jogo: card do jogo + medidores + dados (estilo referencia). */
    private View playPage() {
        CutCard game = card("Resident Evil Revelations 2", "");
        specView = label("", 14);
        specView.setTextColor(TEXT_DIM);
        specView.setPadding(0, dp(10), 0, dp(14));
        game.addView(specView);
        Button play = bigButton("▶  Jogar", true);
        play.setOnClickListener(v -> startGame());
        game.addView(play, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT));
        Button recommended = bigButton("Configurações recomendadas", false);
        recommended.setOnClickListener(v -> applyRecommended());
        LinearLayout.LayoutParams rp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT);
        rp.topMargin = dp(10);
        game.addView(recommended, rp);

        CutCard perf = card("Desempenho", "");
        LinearLayout gauges = new LinearLayout(this);
        gauges.setOrientation(LinearLayout.HORIZONTAL);
        gauges.setGravity(Gravity.CENTER);
        gaugeRes = new GaugeView("Resolução", 0xFFFF4D5E);
        gaugeFps = new GaugeView("FPS", 0xFFFF8A5E);
        gaugeVrs = new GaugeView("VRS", 0xFFFFC24D);
        gauges.addView(gaugeRes);
        gauges.addView(gaugeFps);
        gauges.addView(gaugeVrs);
        perf.addView(gauges);
        TextView perfNote = note("Toque nos ícones acima para ajustar. "
                + "30 FPS é o alvo original do Xbox 360.");
        perf.addView(perfNote);

        CutCard data = card("Dados do jogo", "");
        status = label("", 11);
        status.setTextColor(TEXT_DIM);
        status.setLineSpacing(0f, 1.12f);
        ScrollView statusScroll = new ScrollView(this);
        statusScroll.addView(status);
        data.addView(statusScroll, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));
        Button perm = bigButton("Dar acesso aos arquivos", false);
        perm.setOnClickListener(v -> askAllFiles());
        data.addView(perm, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT));

        LinearLayout page = new LinearLayout(this);
        page.setOrientation(LinearLayout.VERTICAL);
        page.addView(cardRow(game, perf, data),
                new LinearLayout.LayoutParams(
                        ViewGroup.LayoutParams.MATCH_PARENT,
                        ViewGroup.LayoutParams.MATCH_PARENT));
        refreshGauges();
        return page;
    }

    /**
     * Preset recomendado completo (beta1): TODA opcao volta pro
     * valor provado -- inclusive as da aba Sistema, que antes
     * ficavam de fora e podiam segurar um A/B ruim. A unica
     * excecao e o driver de GPU: RADV e o padrao no Xclipse, mas
     * quem escolheu MaliSX2/Sistema mantem a escolha (trocar o
     * driver por baixo do usuario quebraria aparelho Mali).
     */
    private void applyRecommended() {
        fpsSpinner.setSelection(indexOf(FPS_CAPS, DEFAULT_FPS_CAP));
        resSpinner.setSelection(indexOf(RES_HEIGHTS, DEFAULT_RES_HEIGHT));
        frameGenSpinner.setSelection(indexOf(FRAME_GENS, DEFAULT_FRAME_GEN));
        vrsSpinner.setSelection(indexOf(VRS_VALUES, DEFAULT_VRS));
        submitSpinner.setSelection(
                indexOf(new int[]{0, 1, 2}, DEFAULT_SUBMIT));
        asyncShaderSpinner.setSelection(
                indexOf(TOGGLES, DEFAULT_ASYNC_SHADERS));
        sustainedSpinner.setSelection(indexOf(TOGGLES, DEFAULT_SUSTAINED));
        fifoSpinner.setSelection(indexOf(TOGGLES, DEFAULT_FIFO));
        skipIncompleteSpinner.setSelection(indexOf(TOGGLES, 0));
        pipelineThreadsSpinner.setSelection(indexOf(PIPELINE_THREADS, 2));
        memexportSpinner.setSelection(indexOf(TOGGLES, 0));
        occlusionSpinner.setSelection(indexOf(TOGGLES, 0));
        anisoSpinner.setSelection(indexOf(TOGGLES, 0));
        clearPageSpinner.setSelection(indexOf(TOGGLES, 0));
        affinitySpinner.setSelection(indexOf(TOGGLES, 1));
        msaaSpinner.setSelection(indexOf(TOGGLES, 0));
        adpfSpinner.setSelection(indexOf(TOGGLES, 1));
        gammaSpinner.setSelection(indexOf(TOGGLES, 0));
        unclippedSpinner.setSelection(indexOf(TOGGLES, 0));
        touchHudSpinner.setSelection(indexOf(TOGGLES, 1));
        touchOpacitySpinner.setSelection(indexOf(new int[]{35, 50, 65, 80}, 50));
        touchSizeSpinner.setSelection(indexOf(new int[]{80, 100, 120, 140}, 100));
        // driverSpinner: intocado de proposito (ver javadoc acima).
        refreshPills();
        saveOptions();
        refreshGauges();
        android.widget.Toast.makeText(this,
                "Configurações recomendadas aplicadas (driver mantido)",
                android.widget.Toast.LENGTH_SHORT).show();
    }

    /** Delete only save/profile data; game files, driver and the
     *  shader/pipeline cache stay untouched. */
    private void confirmResetSave() {
        new AlertDialog.Builder(this)
                .setTitle("Apagar save?")
                .setMessage("Apaga só o save e o perfil do jogo. Os arquivos "
                        + "do jogo, o driver e o cache de shaders ficam.")
                .setPositiveButton("Apagar", (dialog, which) -> {
                    String[] paths = {
                        GAME_DIR + "/rev2-data/B13EBABEBABEBABE/5841144C/00000001",
                        GAME_DIR + "/rev2-data/B13EBABEBABEBABE/5841144C/Headers/00000001",
                        GAME_DIR + "/rev2-data/5841144C/profile/User",
                    };
                    int deleted = 0;
                    for (String path : paths) {
                        deleted += deleteRecursively(new File(path));
                    }
                    android.widget.Toast.makeText(this,
                            deleted > 0 ? "Save apagado (" + deleted + " arquivos)"
                                    : "Nenhum save encontrado",
                            android.widget.Toast.LENGTH_LONG).show();
                    refresh();
                })
                .setNegativeButton("Cancelar", null)
                .show();
    }

    private int deleteRecursively(File file) {
        if (!file.exists()) return 0;
        int count = 0;
        File[] children = file.listFiles();
        if (children != null) {
            for (File child : children) count += deleteRecursively(child);
        }
        if (file.delete()) count++;
        return count;
    }

    /** Imagem: resolucao, VRS, frame gen (so opcoes reais). */
    private View graphicsPage() {
        LinearLayout page = optionsPage();
        page.addView(sectionTitle("Imagem"));
        page.addView(optionCard("Resolução", "720p", resSpinner,
                new String[]{"480p", "540p", "720p", "1440p", "2160p"},
                "Acima de 720p a escala interna sobe de verdade e pesa "
                + "muito na GPU. Abaixo de 720p só muda o modo reportado: "
                + "este título renderiza em 720p fixo e ignora o modo menor, "
                + "então 480p/540p NÃO aliviam sozinhas — use o VRS."));
        page.addView(optionCard("Sombreamento VRS", "2x2", vrsSpinner,
                new String[]{"Desl.", "2x1", "2x2", "4x2"},
                "Corta o custo de sombreamento por pixel (2x2 ≈ 640x360) "
                + "mantendo geometria, HUD e pós em 720p. É o alívio tipo "
                + "480p deste renderer. Se o driver não suportar, ignora."));
        page.addView(optionCard("Frame gen", "Desl.", frameGenSpinner,
                new String[]{"Desl.", "2x"},
                "Com cap 30, apresenta um quadro duplicado no meio do "
                + "intervalo (cadência 60). É duplicação, não interpolação: "
                + "não cria movimento novo nem salva FPS real baixo."));
        return page;
    }

    /** Desempenho: FPS e o caminho quente. */
    private View performancePage() {
        LinearLayout page = optionsPage();
        page.addView(sectionTitle("Desempenho"));
        page.addView(optionCard("FPS", "30", fpsSpinner,
                new String[]{"30", "60", "90", "120", "Ilimitado"},
                "30 FPS travados é o alvo original do Xbox 360 e evita o "
                + "aquecimento que derruba o FPS. Acima é experimental."));
        page.addView(optionCard("Submit Vulkan", "Coalescido 8ms", submitSpinner,
                new String[]{"Agrupado", "A cada buffer", "Coalescido 8ms"},
                "Coalescido alimenta a GPU cedo sem quebrar o render pass "
                + "a cada buffer."));
        page.addView(optionCard("Shader", "Assíncrono + pré-compilar",
                asyncShaderSpinner,
                new String[]{"Síncrono", "Assíncrono + pré-compilar"},
                "Compila fora do caminho do frame e pré-compila na abertura "
                + "com o cache quente."));
        page.addView(optionCard("Modo sustentado", "Desl.", sustainedSpinner,
                new String[]{"Desl. (menos calor)", "Ligado (clock travado)"},
                "Desligado deixa o aparelho respirar; ligado segura o clock "
                + "e esquenta mais."));
        page.addView(optionCard("Esperar Vsync", "Ligado (FIFO)", fifoSpinner,
                new String[]{"Desl. (Mailbox)", "Ligado (FIFO)"},
                "O vsync já fica ligado sempre (sem tearing); esta opção só "
                + "troca a fila de apresentação. A 30 FPS o FIFO segura "
                + "cada quadro o mesmo tempo na tela e absorve o jitter "
                + "de produção — é o padrão da beta. Mailbox "
                + "responde um pouco mais rápido, mas a cadência oscila. "
                + "Teste A/B no mesmo trecho."));
        page.addView(optionCard("Frames incompletos", "Apresentar",
                skipIncompleteSpinner,
                new String[]{"Apresentar (suave)", "Pular frame incompleto"},
                "Isto NÃO é o 'saltar frames' do launcher de referência: "
                + "pular o render mantendo a lógica não é seguro aqui, porque "
                + "o MT Framework mistura lógica e desenho no mesmo ciclo e "
                + "espera o resultado do quadro. Esta opção só pula a "
                + "apresentação de quadro incompleto (shader compilando)."));
        page.addView(optionCard("Threads de shader", "2", pipelineThreadsSpinner,
                new String[]{"1", "2", "4"}, ""));
        return page;
    }

    /** Sistema: toggles A/B reais do runtime. */
    private View systemPage() {
        LinearLayout page = optionsPage();
        page.addView(sectionTitle("Sistema"));
        page.addView(optionCard("Controles touch (HUD)", "Ligado",
                touchHudSpinner,
                new String[]{"Desl.", "Ligado"},
                "Botões na tela com ícone de cada ação (mirar, atirar, "
                + "correr, esquiva...), analógico virtual e câmera "
                + "arrastando na área livre. Dentro do jogo, o botão "
                + "Editar no topo deixa arrastar cada botão pra onde "
                + "quiser — o layout salva sozinho e o Padrão volta "
                + "ao original. Soma com controle físico se houver."));
        page.addView(optionCard("Opacidade do HUD", "50%",
                touchOpacitySpinner,
                new String[]{"35%", "50%", "65%", "80%"}, ""));
        page.addView(optionCard("Tamanho do HUD", "100%",
                touchSizeSpinner,
                new String[]{"80%", "100%", "120%", "140%"}, ""));
        page.addView(optionCard("Readback memexport", "Desl.", memexportSpinner,
                new String[]{"Desl. (rápido)", "Ligado (preciso)"}, ""));
        page.addView(optionCard("Occlusion query", "Contagem falsa",
                occlusionSpinner,
                new String[]{"Contagem falsa (rápido)", "Real (preciso)"}, ""));
        page.addView(optionCard("Filtro anisotrópico", "Desl.", anisoSpinner,
                new String[]{"Desl. (rápido)", "8x (nítido)"}, ""));
        page.addView(optionCard("Limpeza de páginas GPU", "Desl.",
                clearPageSpinner,
                new String[]{"Desl. (rápido)", "Ligado (padrão SDK)"}, ""));
        page.addView(optionCard("Cores grandes (afinidade)", "Ligado",
                affinitySpinner, new String[]{"Desl.", "Ligado"}, ""));
        page.addView(optionCard("MSAA 2x nativo", "Desl.", msaaSpinner,
                new String[]{"Desl. (rápido)", "Ligado (nativo 2x)"}, ""));
        page.addView(optionCard("ADPF (dica térmica)", "Ligado", adpfSpinner,
                new String[]{"Desl.", "Ligado"}, ""));
        page.addView(optionCard("Gamma RT", "Preciso", gammaSpinner,
                new String[]{"Preciso (UNORM16)", "Rápido (sRGB)"}, ""));
        page.addView(optionCard("Extent CPU (unclipped)", "Desl.",
                unclippedSpinner,
                new String[]{"Desl. (padrão SDK)", "Ligado (CPU)"}, ""));
        page.addView(note("Opções experimentais: o caminho rápido desliga "
                + "sincronizações GPU/CPU caras. Se algo quebrar, volte uma "
                + "de cada vez pro modo preciso e teste de novo."));
        return page;
    }

    /** Driver GPU. */
    private View driverPage() {
        LinearLayout page = optionsPage();
        page.addView(sectionTitle("Driver da GPU"));
        CutCard card = card("Driver em uso",
                "RADV no Xclipse · MaliSX2 no Mali");
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.topMargin = dp(10);
        card.addView(pillSelector(driverSpinner,
                new String[]{"Sistema", "RADV Xclipse",
                        "MaliSX2 (GPU Mali)"}), lp);
        driverStatus = note("");
        card.addView(driverStatus);
        TextView n = note("RADV Xclipse já vem embutido no APK e é o padrão "
                + "(aparelho com GPU Xclipse, tipo o S24 FE). MaliSX2 0.7.0 "
                + "também vem embutido, mas é só pra aparelho com GPU Mali — "
                + "no Xclipse não usar. Um driver mais novo em " + DRIVER_DIR
                + " tem prioridade (vulkan.radeon.so pro RADV, "
                + "libvulkan_malisx2.so pro MaliSX2). Se o driver escolhido "
                + "falhar, volta sozinho pro driver do sistema.");
        card.addView(n);
        page.addView(card);
        return page;
    }

    /** Pasta do jogo + relatorios + apagar save. */
    private View folderPage() {
        CutCard folder = card("Pasta do jogo", "");
        TextView folderNote = note("A pasta " + GAME_DIR + " é criada "
                + "sozinha na primeira abertura (com driver/, rev2-data/ e "
                + "LEIA-ME.txt). Coloque o pacote inteiro do Episódio 1 "
                + "(arquivo único do Xbox, sem extensão) nela e reabra o "
                + "app: ele extrai default.xex e nativeXenon/ sozinho. "
                + "Não apague rev2-data (save/cache). Episódios 2-4 (DLC) "
                + "ainda não são montados.");
        folder.addView(folderNote);
        Button perm = bigButton("Dar acesso aos arquivos", false);
        perm.setOnClickListener(v -> askAllFiles());
        folder.addView(perm, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT));
        Button resetSave = bigButton("Apagar save", false);
        resetSave.setOnClickListener(v -> confirmResetSave());
        LinearLayout.LayoutParams rp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT);
        rp.topMargin = dp(10);
        folder.addView(resetSave, rp);

        CutCard reports = card("Relatórios", "");
        reportText = label("", 11);
        reportText.setTypeface(Typeface.MONOSPACE);
        reportText.setTextColor(TEXT_DIM);
        ScrollView reportScroll = new ScrollView(this);
        reportScroll.addView(reportText);
        reports.addView(reportScroll, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));
        Button refreshButton = bigButton("Atualizar", false);
        refreshButton.setOnClickListener(v -> refreshReports());
        reports.addView(refreshButton, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT));

        LinearLayout page = new LinearLayout(this);
        page.setOrientation(LinearLayout.VERTICAL);
        page.addView(sectionTitle("Pasta do jogo"));
        page.addView(cardRow(folder, reports),
                new LinearLayout.LayoutParams(
                        ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));
        return page;
    }

    private TextView sectionTitle(String text) {
        TextView t = label(text, 17);
        t.setTypeface(Typeface.DEFAULT_BOLD);
        t.setShadowLayer(6f, 0f, 2f, 0xCC000000);
        t.setPadding(0, 0, 0, dp(8));
        return t;
    }

    private LinearLayout optionsPage() {
        // Alfa4: pages outgrew the fixed panel height; keep the
        // LinearLayout API but let it scroll vertically.
        LinearLayout page = new LinearLayout(this);
        page.setOrientation(LinearLayout.VERTICAL);
        page.setPadding(0, 0, 0, dp(14));
        return page;
    }

    private View scrollable(View page) {
        ScrollView scroll = new ScrollView(this);
        scroll.addView(page);
        return scroll;
    }

    private TextView note(String text) {
        TextView view = label(text, 12);
        view.setTextColor(TEXT_DIM);
        view.setPadding(0, dp(2), 0, dp(8));
        return view;
    }

    @Override
    protected void onResume() {
        super.onResume();
        refresh();
        refreshReports();
    }

    @Override
    protected void onPause() {
        saveOptions();
        super.onPause();
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private GradientDrawable roundedStroke(int fill, int stroke, int radius) {
        GradientDrawable drawable = new GradientDrawable();
        drawable.setColor(fill);
        drawable.setCornerRadius(radius);
        drawable.setStroke(dp(1), stroke);
        return drawable;
    }

    private TextView label(String text, float size) {
        TextView view = new TextView(this);
        view.setText(text);
        view.setTextSize(size);
        view.setTextColor(TEXT_MAIN);
        return view;
    }

    private Spinner optionSpinner(String[] labels, int selection) {
        Spinner spinner = new Spinner(this);
        ArrayAdapter<String> adapter = new ArrayAdapter<String>(
                this, android.R.layout.simple_spinner_item, labels) {
            @Override
            public View getView(int position, View convertView, ViewGroup parent) {
                TextView view = (TextView) super.getView(position, convertView, parent);
                view.setTextColor(TEXT_MAIN);
                view.setTextSize(14);
                view.setPadding(dp(12), dp(8), dp(12), dp(8));
                return view;
            }

            @Override
            public View getDropDownView(int position, View convertView, ViewGroup parent) {
                TextView view = (TextView) super.getDropDownView(position, convertView, parent);
                view.setTextColor(TEXT_MAIN);
                view.setBackgroundColor(0xFF2A0A12);
                view.setPadding(dp(14), dp(12), dp(14), dp(12));
                return view;
            }
        };
        adapter.setDropDownViewResource(
                android.R.layout.simple_spinner_dropdown_item);
        spinner.setAdapter(adapter);
        spinner.setSelection(selection);
        spinner.setBackground(roundedStroke(0xCC12030A, 0x99FF4D5E, dp(10)));
        spinner.setPopupBackgroundDrawable(roundedStroke(0xFF2A0A12, NEON_CYAN, dp(10)));
        return spinner;
    }

    private View optionRow(String name, Spinner spinner) {
        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        row.setGravity(Gravity.CENTER_VERTICAL);
        row.setPadding(0, dp(4), 0, dp(4));
        TextView text = label(name, 14);
        text.setTextColor(TEXT_DIM);
        row.addView(text, new LinearLayout.LayoutParams(
                0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        row.addView(spinner, new LinearLayout.LayoutParams(
                0, ViewGroup.LayoutParams.WRAP_CONTENT, 1.5f));
        return row;
    }

    private static int indexOf(int[] values, int wanted) {
        return indexOf(values, wanted, values.length > 0 ? values[0] : 0);
    }

    /**
     * Index of {@code wanted}, or of {@code fallback} when the saved
     * pref is corrupt/unknown -- so a bad pref lands on the proven
     * default, never silently on values[0] (VRS off, submit
     * agrupado, FIFO desligado...).
     */
    private static int indexOf(int[] values, int wanted, int fallback) {
        for (int i = 0; i < values.length; i++) {
            if (values[i] == wanted) {
                return i;
            }
        }
        for (int i = 0; i < values.length; i++) {
            if (values[i] == fallback) {
                return i;
            }
        }
        return 0;
    }

    /**
     * Fullscreen background (alfa6 premium): the Claire/Moira key
     * art the professor sent, bundled as assets/launcher_bg.jpg,
     * covering the whole screen without distortion. A user-dropped
     * launcher_bg.jpg/png in the game folder still wins. Focal
     * crop (not plain centerCrop): the focal point sits on Claire
     * (x 0.52) and high (y 0.30) so both faces and the logo stay
     * in frame in landscape and portrait alike.
     */
    private ImageView backgroundImage() {
        Bitmap bitmap = null;
        for (String name : new String[] {
                "launcher_bg.jpg", "launcher_bg.png"}) {
            File art = new File(GAME_DIR, name);
            if (art.isFile()) {
                bitmap = BitmapFactory.decodeFile(art.getAbsolutePath());
                if (bitmap != null) {
                    break;
                }
            }
        }
        if (bitmap == null) {
            try (java.io.InputStream in =
                         getAssets().open("launcher_bg.jpg")) {
                bitmap = BitmapFactory.decodeStream(in);
            } catch (java.io.IOException ignored) {
                // No bundled art: dark gradient fallback.
            }
        }
        if (bitmap == null) {
            return null;
        }
        final Bitmap art = bitmap;
        ImageView view = new ImageView(this);
        view.setScaleType(ImageView.ScaleType.MATRIX);
        view.setImageBitmap(art);
        view.addOnLayoutChangeListener((v, l, top, r, b,
                ol, ot, orr, ob) -> {
            int vw = r - l;
            int vh = b - top;
            if (vw <= 0 || vh <= 0) {
                return;
            }
            float scale = Math.max((float) vw / art.getWidth(),
                    (float) vh / art.getHeight());
            float dx = vw * 0.52f - art.getWidth() * scale * 0.52f;
            float dy = vh * 0.30f - art.getHeight() * scale * 0.30f;
            dx = Math.min(0f, Math.max(vw - art.getWidth() * scale, dx));
            dy = Math.min(0f, Math.max(vh - art.getHeight() * scale, dy));
            android.graphics.Matrix matrix = new android.graphics.Matrix();
            matrix.setScale(scale, scale);
            matrix.postTranslate(dx, dy);
            view.setImageMatrix(matrix);
        });
        return view;
    }

    /** Index into DRIVER_VALUES for a saved pref value (default RADV). */
    private static int driverIndex(String value) {
        for (int i = 0; i < DRIVER_VALUES.length; i++) {
            if (DRIVER_VALUES[i].equals(value)) {
                return i;
            }
        }
        return 1;  // radv: default do S24 FE / Xclipse
    }

    private String selectedDriver() {
        if (driverSpinner == null) {
            return "radv";
        }
        int idx = driverSpinner.getSelectedItemPosition();
        return idx >= 0 && idx < DRIVER_VALUES.length
                ? DRIVER_VALUES[idx] : "radv";
    }

    /**
     * Driver status for the Driver GPU card, per selected driver so
     * RADV and MaliSX2 never get mixed up. RADV: the user may drop a
     * zip/.so in /sdcard/Revelations2/driver/ (extracted here once so
     * native only ever sees the .so); otherwise the embedded RADV is
     * used. MaliSX2: embedded in the APK, with an optional
     * libvulkan_malisx2.so override in driver/. System: nothing.
     */
    private void refreshDriverStatus() {
        if (driverStatus == null) {
            return;
        }
        ensureGameFolder();
        String selected = selectedDriver();
        if ("system".equals(selected)) {
            driverStatus.setText("Driver do sistema selecionado: nenhum "
                    + "driver customizado será carregado.");
            return;
        }
        if ("mali".equals(selected)) {
            File override = new File(DRIVER_DIR, "libvulkan_malisx2.so");
            if (override.isFile()) {
                driverStatus.setText("MaliSX2: usando libvulkan_malisx2.so "
                        + "de " + DRIVER_DIR + " ("
                        + (override.length() / (1024 * 1024))
                        + " MB), que tem prioridade sobre o embutido. "
                        + "Só pra GPU Mali.");
            } else {
                driverStatus.setText("MaliSX2 0.7.0 embutido no APK será "
                        + "usado — driver pra GPU Mali; no Xclipse (S24 FE) "
                        + "não usar, volte pro RADV. Um libvulkan_malisx2.so "
                        + "mais novo em " + DRIVER_DIR
                        + " tem prioridade sobre o embutido.");
            }
            return;
        }
        // RADV Xclipse (default).
        File dir = new File(DRIVER_DIR);
        File so = new File(dir, "vulkan.radeon.so");
        if (!so.isFile() && !driverExtracting) {
            // The driver zip/.so may already be on the phone outside
            // DRIVER_DIR: dropped in the game folder root, or in the
            // sibling Doritos/Trials HD ports' driver folders. Find
            // it, copy or
            // extract it into DRIVER_DIR, and say where it came from
            // instead of reporting "not found".
            File candidate = findDriverCandidate();
            if (candidate != null) {
                driverExtracting = true;
                driverOrigin = candidate.getAbsolutePath();
                driverStatus.setText("RADV: preparando de "
                        + candidate.getAbsolutePath() + "…");
                new Thread(() -> {
                    boolean ok = candidate.getName().toLowerCase()
                            .endsWith(".zip")
                            ? extractDriverZip(candidate, dir)
                            : copyDriverSo(candidate, dir);
                    runOnUiThread(() -> {
                        driverExtracting = false;
                        Diag.log("driver prepare " + candidate.getAbsolutePath()
                                + " ok=" + ok);
                        refreshDriverStatus();
                    });
                }).start();
                return;
            }
        }
        if (so.isFile()) {
            String meta = readDriverMeta(new File(dir, "meta.json"));
            driverStatus.setText("RADV encontrado: " + so.getName()
                    + " em " + DRIVER_DIR
                    + " (" + (so.length() / (1024 * 1024)) + " MB)"
                    + (meta.isEmpty() ? "" : " — " + meta)
                    + (driverOrigin.isEmpty() ? ""
                            : " (veio de " + driverOrigin + ")")
                    + ". Tem prioridade sobre o embutido.");
        } else {
            driverStatus.setText("RADV Xclipse embutido no APK será usado. "
                    + "Um zip/.so mais novo em " + DRIVER_DIR + ", em "
                    + GAME_DIR + " ou em /sdcard/Doritos/driver ou "
                    + "/sdcard/TrialsHD/driver tem prioridade.");
        }
    }

    /**
     * Driver zip/.so outside DRIVER_DIR, in search order: zip in
     * DRIVER_DIR, then game folder root, then the sibling ports'
     * /sdcard/Doritos/driver and /sdcard/TrialsHD/driver.
     * A zip only counts if it actually contains vulkan.radeon.so (the
     * game folder also holds data zips); a loose .so only counts by
     * that exact name outside a driver folder.
     */
    private File findDriverCandidate() {
        File zip = findDriverZip(new File(DRIVER_DIR));
        if (zip != null && zipContainsDriver(zip)) {
            return zip;
        }
        File rootSo = new File(GAME_DIR, "vulkan.radeon.so");
        if (rootSo.isFile()) {
            return rootSo;
        }
        zip = findDriverZip(new File(GAME_DIR));
        if (zip != null && zipContainsDriver(zip)) {
            return zip;
        }
        for (String sibling : new String[] {"/sdcard/Doritos/driver",
                "/sdcard/TrialsHD/driver"}) {
            File siblingDir = new File(sibling);
            File siblingSo = new File(siblingDir, "vulkan.radeon.so");
            if (siblingSo.isFile()) {
                return siblingSo;
            }
            zip = findDriverZip(siblingDir);
            if (zip != null && zipContainsDriver(zip)) {
                return zip;
            }
        }
        return null;
    }

    private boolean zipContainsDriver(File zip) {
        // Driver packages are a few MB; never scan a game-data zip
        // (hundreds of MB) on the UI thread looking for the .so.
        if (zip.length() > 64L * 1024 * 1024) {
            return false;
        }
        try (ZipInputStream in = new ZipInputStream(new FileInputStream(zip))) {
            ZipEntry entry;
            while ((entry = in.getNextEntry()) != null) {
                if (new File(entry.getName()).getName()
                        .equals("vulkan.radeon.so")) {
                    return true;
                }
            }
        } catch (IOException e) {
            Diag.logThrowable("zipContainsDriver", e);
        }
        return false;
    }

    private boolean copyDriverSo(File source, File dir) {
        File out = new File(dir, "vulkan.radeon.so");
        try (FileInputStream in = new FileInputStream(source);
             FileOutputStream fos = new FileOutputStream(out)) {
            byte[] buffer = new byte[64 * 1024];
            int read;
            while ((read = in.read(buffer)) > 0) {
                fos.write(buffer, 0, read);
            }
            // meta.json next to the source .so, when present.
            File meta = new File(source.getParentFile(), "meta.json");
            if (meta.isFile()) {
                try (FileInputStream min = new FileInputStream(meta);
                     FileOutputStream mout = new FileOutputStream(
                             new File(dir, "meta.json"))) {
                    while ((read = min.read(buffer)) > 0) {
                        mout.write(buffer, 0, read);
                    }
                }
            }
            return out.isFile();
        } catch (IOException e) {
            Diag.logThrowable("copyDriverSo", e);
            return false;
        }
    }

    private File findDriverZip(File dir) {
        File[] files = dir.listFiles((d, name) ->
                name.toLowerCase().endsWith(".zip"));
        if (files == null || files.length == 0) {
            return null;
        }
        // Prefer a zip that actually contains the driver .so.
        for (File file : files) {
            if (zipContainsDriver(file)) {
                return file;
            }
        }
        return files[0];
    }

    private boolean extractDriverZip(File zip, File dir) {
        try (ZipInputStream in = new ZipInputStream(new FileInputStream(zip))) {
            ZipEntry entry;
            byte[] buffer = new byte[64 * 1024];
            while ((entry = in.getNextEntry()) != null) {
                String name = new File(entry.getName()).getName();
                if (!name.equals("vulkan.radeon.so")
                        && !name.equals("meta.json")
                        && !name.endsWith(".so")) {
                    continue;
                }
                File out = new File(dir, name);
                try (FileOutputStream fos = new FileOutputStream(out)) {
                    int read;
                    while ((read = in.read(buffer)) > 0) {
                        fos.write(buffer, 0, read);
                    }
                }
            }
            return new File(dir, "vulkan.radeon.so").isFile();
        } catch (IOException e) {
            Diag.logThrowable("extractDriverZip", e);
            return false;
        }
    }

    /** "name (driverVersion)" from the driver package meta.json. */
    private String readDriverMeta(File metaFile) {
        if (!metaFile.isFile()) {
            return "";
        }
        try {
            byte[] bytes = new byte[(int) Math.min(metaFile.length(), 8192)];
            try (FileInputStream in = new FileInputStream(metaFile)) {
                int read = in.read(bytes);
                if (read <= 0) {
                    return "";
                }
            }
            String json = new String(bytes, StandardCharsets.UTF_8);
            String name = jsonString(json, "name");
            String version = jsonString(json, "driverVersion");
            if (name.isEmpty()) {
                return "";
            }
            return version.isEmpty() ? name : name + " (" + version + ")";
        } catch (IOException e) {
            return "";
        }
    }

    private String jsonString(String json, String key) {
        String needle = "\"" + key + "\"";
        int at = json.indexOf(needle);
        if (at < 0) {
            return "";
        }
        int colon = json.indexOf(':', at + needle.length());
        int open = colon < 0 ? -1 : json.indexOf('"', colon);
        int close = open < 0 ? -1 : json.indexOf('"', open + 1);
        return close < 0 ? "" : json.substring(open + 1, close);
    }

    /** Persist options to SharedPreferences and to the file native reads. */
    private void saveOptions() {
        if (fpsSpinner == null) {
            return;
        }
        ensureGameFolder();
        int fpsCap = FPS_CAPS[fpsSpinner.getSelectedItemPosition()];
        int resHeight = RES_HEIGHTS[resSpinner.getSelectedItemPosition()];
        int resScale = resHeight > 720 ? resHeight / 720 : 1;
        int frameGen = FRAME_GENS[frameGenSpinner.getSelectedItemPosition()];
        int memexport = TOGGLES[memexportSpinner.getSelectedItemPosition()];
        int occlusion = TOGGLES[occlusionSpinner.getSelectedItemPosition()];
        int aniso = TOGGLES[anisoSpinner.getSelectedItemPosition()];
        int videoMode = resHeight > 720 ? 720 : resHeight;
        int submit = new int[]{0, 1, 2}[submitSpinner.getSelectedItemPosition()];
        int skipIncomplete =
                TOGGLES[skipIncompleteSpinner.getSelectedItemPosition()];
        int pipelineThreads =
                PIPELINE_THREADS[pipelineThreadsSpinner.getSelectedItemPosition()];
        int clearPage = TOGGLES[clearPageSpinner.getSelectedItemPosition()];
        int affinity = TOGGLES[affinitySpinner.getSelectedItemPosition()];
        int msaa2x = TOGGLES[msaaSpinner.getSelectedItemPosition()];
        int asyncShaders = TOGGLES[asyncShaderSpinner.getSelectedItemPosition()];
        int adpf = TOGGLES[adpfSpinner.getSelectedItemPosition()];
        int sustained = TOGGLES[sustainedSpinner.getSelectedItemPosition()];
        String driver = DRIVER_VALUES[driverSpinner.getSelectedItemPosition()];
        int vrs = VRS_VALUES[vrsSpinner.getSelectedItemPosition()];
        int fifo = TOGGLES[fifoSpinner.getSelectedItemPosition()];
        int gamma = TOGGLES[gammaSpinner.getSelectedItemPosition()];
        int unclipped = TOGGLES[unclippedSpinner.getSelectedItemPosition()];
        int touchHud = TOGGLES[touchHudSpinner.getSelectedItemPosition()];
        int touchOpacity = new int[]{35, 50, 65, 80}[
                touchOpacitySpinner.getSelectedItemPosition()];
        int touchSize = new int[]{80, 100, 120, 140}[
                touchSizeSpinner.getSelectedItemPosition()];
        getSharedPreferences(PREFS, MODE_PRIVATE).edit()
                .putInt("fps_cap", fpsCap)
                .putInt("resolution_scale", resScale)
                .putInt("resolution_height", resHeight)
                .putInt("frame_gen", frameGen)
                .putInt("memexport_readback", memexport)
                .putInt("occlusion_query", occlusion)
                .putInt("anisotropic", aniso)
                .putInt("video_mode", videoMode)
                .putInt("submit_each_buffer_v3", submit)
                .putInt("skip_incomplete_frames", skipIncomplete)
                .putInt("pipeline_threads", pipelineThreads)
                .putInt("clear_page_state", clearPage)
                .putInt("affinity", affinity)
                .putInt("msaa2x", msaa2x)
                .putInt("async_shaders_v2", asyncShaders)
                .putInt("adpf", adpf)
                .putInt("sustained_mode", sustained)
                .putString("vulkan_driver_v2", driver)
                .putInt("vrs", vrs)
                .putInt("fifo_present_v2", fifo)
                .putInt("gamma_fast", gamma)
                .putInt("unclipped_cpu", unclipped)
                .putInt("touch_hud", touchHud)
                .putInt("touch_hud_opacity", touchOpacity)
                .putInt("touch_hud_size", touchSize)
                .apply();
        try (FileWriter writer = new FileWriter(
                new File(GAME_DIR, "rev2-options.txt"))) {
            writer.write("fps_cap=" + fpsCap + "\n");
            writer.write("resolution_scale=" + resScale + "\n");
            writer.write("frame_gen=" + frameGen + "\n");
            writer.write("memexport_readback=" + memexport + "\n");
            writer.write("occlusion_query=" + occlusion + "\n");
            writer.write("anisotropic=" + aniso + "\n");
            writer.write("video_mode=" + videoMode + "\n");
            writer.write("submit_each_buffer=" + submit + "\n");
            writer.write("skip_incomplete_frames=" + skipIncomplete + "\n");
            writer.write("pipeline_threads=" + pipelineThreads + "\n");
            writer.write("clear_page_state=" + clearPage + "\n");
            writer.write("affinity=" + affinity + "\n");
            writer.write("msaa2x=" + msaa2x + "\n");
            writer.write("async_shaders=" + asyncShaders + "\n");
            writer.write("adpf=" + adpf + "\n");
            writer.write("vulkan_driver=" + driver + "\n");
            writer.write("vrs=" + vrs + "\n");
            writer.write("fifo_present=" + fifo + "\n");
            writer.write("gamma_fast=" + gamma + "\n");
            writer.write("unclipped_cpu=" + unclipped + "\n");
        } catch (IOException e) {
            Diag.logThrowable("saveOptions", e);
        }
        Diag.log("options " + APP_VERSION + " fps_cap=" + fpsCap
                + " resolution_scale=" + resScale
                + " frame_gen=" + frameGen + " vrs=" + vrs
                + " submit=" + submit + " async_shaders=" + asyncShaders
                + " driver=" + driver + " sustained=" + sustained
                + " fifo=" + fifo);
    }

    private boolean hasAllFiles() {
        return Build.VERSION.SDK_INT < 30 || Environment.isExternalStorageManager();
    }

    /**
     * Alfa7: create the game folder automatically on first launch —
     * /sdcard/Revelations2 plus driver/ and rev2-data/, and a short
     * LEIA-ME.txt explaining where the Episode 1 package goes. No-op
     * without file permission (refresh()/onResume retries after the
     * user grants it). Beta1: the LEIA-ME is versioned -- an old
     * one written by us (Alfa/Beta header, older marker) is
     * rewritten in place on upgrade, so existing installs do not
     * keep stale instructions forever. A LEIA-ME that is not ours
     * (no Revelations header) is left untouched, and nothing else
     * in the folder is ever deleted here.
     */
    private boolean ensureGameFolder() {
        if (!hasAllFiles()) {
            return false;
        }
        File dir = new File(GAME_DIR);
        boolean created = !dir.isDirectory();
        //noinspection ResultOfMethodCallIgnored
        dir.mkdirs();
        //noinspection ResultOfMethodCallIgnored
        new File(dir, "driver").mkdirs();
        //noinspection ResultOfMethodCallIgnored
        new File(dir, "rev2-data").mkdirs();
        if (!dir.isDirectory()) {
            Diag.log("ensureGameFolder: could not create " + GAME_DIR);
            return false;
        }
        File readme = new File(dir, "LEIA-ME.txt");
        String marker = "Versão do LEIA-ME: " + APP_VERSION;
        boolean writeReadme = !readme.exists();
        if (!writeReadme) {
            String head = readFileHead(readme, 4096);
            boolean ours = head.contains("Revelations 2 Alfa")
                    || head.contains("Revelations 2 Beta");
            writeReadme = ours && !head.contains(marker);
            if (!ours) {
                Diag.log("ensureGameFolder: LEIA-ME.txt nao e nosso, "
                        + "mantido como esta");
            }
        }
        if (writeReadme) {
            String text = "Revelations 2 Beta (" + APP_VERSION
                    + ") — pasta do jogo\n"
                    + "=====================================\n"
                    + marker + "\n\n"
                    + "Coloque aqui, nesta pasta (" + GAME_DIR + "), o pacote "
                    + "do Episódio 1 do Xbox 360: é o arquivo grande, sem "
                    + "extensão. Depois reabra o app — ele extrai o jogo "
                    + "sozinho, não precisa descompactar nada. "
                    + "Episódios 2-4 (DLC) ainda não são montados.\n\n"
                    + "Não apague a pasta rev2-data: é onde ficam o save e "
                    + "o cache de shaders.\n\n"
                    + "Driver de GPU: o padrão já vem no APK (RADV pra "
                    + "Xclipse, MaliSX2 pra GPU Mali — escolha na aba "
                    + "Driver GPU). A pasta driver/ é opcional, só pra "
                    + "um driver mais novo.\n\n"
                    + "Se o desempenho estiver ruim, abra o launcher e "
                    + "toque em \"Configurações recomendadas\" (não troca "
                    + "o driver escolhido). Os arquivos rev2-*.txt são "
                    + "opções e logs do app.\n";
            try (FileOutputStream out = new FileOutputStream(readme)) {
                out.write(text.getBytes(StandardCharsets.UTF_8));
                Diag.log("ensureGameFolder: LEIA-ME.txt gravado ("
                        + APP_VERSION + ")");
            } catch (IOException e) {
                Diag.logThrowable("ensureGameFolder LEIA-ME", e);
            }
        }
        if (created) {
            Diag.log("ensureGameFolder: created " + GAME_DIR
                    + " (+ driver/, rev2-data/)");
        }
        return true;
    }

    /** First {@code maxBytes} of a file as UTF-8, "" on any error. */
    private static String readFileHead(File file, int maxBytes) {
        try (FileInputStream in = new FileInputStream(file)) {
            byte[] buf = new byte[maxBytes];
            int n = in.read(buf);
            return n <= 0 ? "" : new String(buf, 0, n,
                    StandardCharsets.UTF_8);
        } catch (IOException e) {
            return "";
        }
    }

    /**
     * If the Episode 1 Xbox package (single extensionless STFS file)
     * sits in the game folder and the extracted files are missing,
     * extract default.xex + nativeXenon/ from it automatically, once
     * per package file. Episodic DLC packages (same Title ID,
     * marketplace content type) are logged and ignored for now.
     */
    private void maybeExtractPackage() {
        if (packageExtracting || !hasAllFiles()) {
            return;
        }
        File dir = new File(GAME_DIR);
        File[] files = dir.listFiles();
        if (files == null) {
            return;
        }
        File pkg = null;
        for (File file : files) {
            if (StfsExtractor.isRev2DlcPackage(file)) {
                // Episodes 2-4 / extras: not mounted yet. Log once per
                // file so the report shows they were seen, not lost.
                String dlcSignature = "dlc:" + file.getName() + ":"
                        + file.length();
                if (dlcLoggedSignatures.add(dlcSignature)) {
                    Diag.log("DLC package ignored for now: "
                            + file.getName() + " (" + file.length()
                            + " bytes)");
                }
                continue;
            }
            if (pkg == null && StfsExtractor.isRev2Package(file)) {
                pkg = file;
            }
        }
        if (pkg == null) {
            return;
        }
        String signature = pkg.getName() + ":" + pkg.length();
        if (signature.equals(packageTriedSignature)) {
            return;
        }
        packageTriedSignature = signature;
        packageExtracting = true;
        packageStatus = "Pacote do jogo encontrado (" + pkg.getName()
                + "): extraindo default.xex e nativeXenon/…";
        Diag.log("package extract start " + signature);
        final File packageFile = pkg;
        new Thread(() -> {
            String result;
            try {
                long written = StfsExtractor.extractGameFiles(
                        packageFile, new File(GAME_DIR),
                        (name, done, total) -> {
                            if (total > 0) {
                                long percent = done * 100 / total;
                                String text = "Extraindo do pacote: "
                                        + percent + "%"
                                        + (name.isEmpty() ? "" : " (" + name + ")");
                                if (!text.equals(packageStatus)
                                        && percent % 5 == 0) {
                                    packageStatus = text;
                                    runOnUiThread(this::refresh);
                                } else {
                                    packageStatus = text;
                                }
                            }
                        });
                result = "Pacote extraído: default.xex e nativeXenon/ prontos ("
                        + (written / (1024 * 1024)) + " MB). Pode jogar!";
                Diag.log("package extract ok bytes=" + written);
            } catch (Exception e) {
                result = "Falha ao extrair o pacote: " + e.getMessage();
                Diag.logThrowable("package extract", e);
            }
            final String message = result;
            runOnUiThread(() -> {
                packageExtracting = false;
                packageStatus = message;
                android.widget.Toast.makeText(this, message,
                        android.widget.Toast.LENGTH_LONG).show();
                refresh();
            });
        }).start();
    }

    private void refresh() {
        if (status == null) {
            return;
        }
        // Cria a pasta na primeira abertura / assim que a permissao
        // de arquivos for concedida (onResume chama refresh()).
        ensureGameFolder();
        File dir = new File(GAME_DIR);
        refreshDriverStatus();
        File xexFile = new File(GAME_DIR, "default.xex");
        File dataPak = new File(GAME_DIR, TITLE_ARC);
        boolean xexOk = xexFile.isFile()
                && xexFile.length() == EXPECTED_XEX_SIZE;
        boolean dataOk = dataPak.isFile()
                && dataPak.length() == EXPECTED_TITLE_ARC_SIZE;
        String access = hasAllFiles() ? "sim" : "não";
        String xexStatus = !xexFile.isFile() ? "NÃO ENCONTRADO"
                : (xexOk ? "ok (" + xexFile.length() + " bytes)"
                        : "tamanho errado (" + xexFile.length()
                                + " bytes, esperado " + EXPECTED_XEX_SIZE
                                + " do Episódio 1, versão 0.0.0.3)");
        String pakStatus = !dataPak.isFile() ? "NÃO ENCONTRADO"
                : (dataOk ? "ok (" + dataPak.length() + " bytes)"
                        : "tamanho errado (" + dataPak.length()
                                + " bytes, esperado "
                                + EXPECTED_TITLE_ARC_SIZE + ")");
        StringBuilder extras = new StringBuilder();
        for (String rel : new String[] {"arcadeinfo.xml",
                "nativeXenon/movie/ui/main_menu_00.wmv",
                "nativeXenon/system/app_shader/AppShaderPackage.mfx",
                "nativeXenon/arc/X360/Core.arc"}) {
            extras.append("  ").append(rel).append(": ")
                    .append(new File(GAME_DIR, rel).isFile()
                            ? "ok" : "NÃO ENCONTRADO")
                    .append("\n");
        }

        boolean extrasOk = true;
        for (String rel : new String[] {"arcadeinfo.xml",
                "nativeXenon/movie/ui/main_menu_00.wmv",
                "nativeXenon/system/app_shader/AppShaderPackage.mfx",
                "nativeXenon/arc/X360/Core.arc"}) {
            extrasOk &= new File(GAME_DIR, rel).isFile();
        }
        if (!xexOk || !dataOk || !extrasOk) {
            maybeExtractPackage();
        }

        StringBuilder warning = new StringBuilder();
        if (!xexOk) {
            warning.append("AVISO: default.xex ausente ou de outra versão em ")
                    .append(GAME_DIR).append(".\n");
        }
        if (!dataOk) {
            warning.append("AVISO: " + TITLE_ARC + " ausente ou com tamanho errado em ")
                    .append(GAME_DIR).append(".\n");
        }
        if (!packageExtracting && (!xexOk || !dataOk)) {
            warning.append("Ou coloque o pacote inteiro do Episódio 1 (o arquivo "
                    + "único do Xbox, sem extensão) nesta pasta e reabra o "
                    + "app: ele extrai "
                    + "default.xex e nativeXenon/ sozinho.\n");
        }

        String folderStatus;
        if (!hasAllFiles()) {
            folderStatus = "Pasta: aguardando permissão de arquivos para "
                    + "criar " + GAME_DIR + " automaticamente.";
        } else if (!dir.isDirectory()) {
            folderStatus = "Pasta: não consegui criar " + GAME_DIR + ".";
        } else if (xexOk && dataOk) {
            folderStatus = "Pasta criada — jogo encontrado. ✓";
        } else if (packageExtracting) {
            folderStatus = "Pasta criada — pacote do jogo encontrado, "
                    + "extraindo…";
        } else {
            folderStatus = "Pasta criada — aguardando jogo: coloque o "
                    + "pacote do Episódio 1 aqui (veja o LEIA-ME.txt).";
        }
        status.setText("Pasta: " + GAME_DIR + "\n"
                + folderStatus + "\n"
                + (packageStatus.isEmpty() ? "" : packageStatus + "\n")
                + "default.xex: " + xexStatus + "\n"
                + TITLE_ARC + ": " + pakStatus + "\n"
                + extras
                + "Acesso a arquivos: " + access + "\n\n"
                + (warning.length() > 0 ? warning + "\n" : "")
                + libraryReport() + "\n"
                + "Log: " + GAME_DIR + "/rev2-java.txt");
    }

    /** Tries to load the native libraries and reports the result on screen. */
    private String libraryReport() {
        StringBuilder text = new StringBuilder("Bibliotecas:\n");
        for (String name : new String[] {"c++_shared", "rexruntime", "rexgpu-xenos", "main"}) {
            try {
                System.loadLibrary(name);
                text.append("  ").append(name).append(": ok\n");
            } catch (Throwable error) {
                text.append("  ").append(name).append(": ").append(error).append("\n");
                Diag.logThrowable("load " + name, error);
            }
        }
        return text.toString();
    }

    /**
     * Reports tab: last "rev2 perf" samples and recent errors from
     * /sdcard/Revelations2/rev2-log.txt. Reads only the tail of the file so a
     * huge log never lands in the UI whole.
     */
    private void refreshReports() {
        if (reportText == null) {
            return;
        }
        File log = new File(GAME_DIR, "rev2-log.txt");
        if (!log.isFile()) {
            reportText.setText("Nenhum relatório ainda.\n\n"
                    + "Jogue um pouco e volte aqui: o FPS médio e os erros "
                    + "da última sessão aparecem nesta aba.\n\n"
                    + "Arquivo esperado: " + GAME_DIR + "/rev2-log.txt");
            return;
        }
        List<String> perf = new ArrayList<>();
        List<String> errors = new ArrayList<>();
        try {
            String tail = readTail(log, 384 * 1024);
            for (String line : tail.split("\n")) {
                int perfAt = line.indexOf("rev2 perf");
                if (perfAt >= 0) {
                    perf.add(shorten(line, perfAt));
                    continue;
                }
                String lower = line.toLowerCase(java.util.Locale.ROOT);
                if (lower.contains("[error]") || lower.contains("[fatal]")) {
                    errors.add(shorten(line, line.indexOf("] [")));
                }
            }
        } catch (IOException e) {
            Diag.logThrowable("refreshReports", e);
            reportText.setText("Não consegui ler o log: " + e.getMessage());
            return;
        }

        StringBuilder text = new StringBuilder();
        text.append("Desempenho da última sessão (a cada 10 s):\n");
        if (perf.isEmpty()) {
            text.append("  sem amostras ainda — jogue um pouco e toque em Atualizar.\n");
        } else {
            for (String line : lastOf(perf, 10)) {
                text.append("  ").append(line).append("\n");
            }
        }
        text.append("\nErros recentes:\n");
        if (errors.isEmpty()) {
            text.append("  nenhum erro registrado. 🎉\n");
        } else {
            for (String line : lastOf(errors, 10)) {
                text.append("  ").append(line).append("\n");
            }
        }
        text.append("\nLog completo: ").append(GAME_DIR).append("/rev2-log.txt");
        reportText.setText(text.toString());
    }

    /** "HH:mm:ss rev2 perf ..." / trimmed error line, capped for the UI. */
    private static String shorten(String line, int from) {
        String time = line.length() >= 20 && line.charAt(0) == '['
                ? line.substring(12, 20) + " " : "";
        String body = from >= 0 ? line.substring(from) : line;
        String result = time + body.trim();
        return result.length() > 140 ? result.substring(0, 140) + "…" : result;
    }

    private static List<String> lastOf(List<String> lines, int count) {
        return lines.subList(Math.max(0, lines.size() - count), lines.size());
    }

    private static String readTail(File file, int maxBytes) throws IOException {
        try (RandomAccessFile raf = new RandomAccessFile(file, "r")) {
            long length = raf.length();
            long start = Math.max(0, length - maxBytes);
            raf.seek(start);
            byte[] buffer = new byte[(int) (length - start)];
            raf.readFully(buffer);
            String text = new String(buffer, StandardCharsets.UTF_8);
            if (start > 0) {
                int firstNewline = text.indexOf('\n');
                if (firstNewline >= 0) {
                    text = text.substring(firstNewline + 1);
                }
            }
            return text;
        }
    }

    private void askAllFiles() {
        Diag.log("askAllFiles");
        if (Build.VERSION.SDK_INT < 30) {
            return;
        }
        try {
            Intent intent = new Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION,
                    Uri.parse("package:" + getPackageName()));
            startActivity(intent);
        } catch (Exception e) {
            Diag.logThrowable("askAllFiles", e);
            startActivity(new Intent(Settings.ACTION_MANAGE_ALL_FILES_ACCESS_PERMISSION));
        }
    }

    private void startGame() {
        Diag.log("startGame");
        saveOptions();
        if (packageExtracting) {
            android.widget.Toast.makeText(this,
                    "Extraindo o pacote do jogo, aguenta aí…",
                    android.widget.Toast.LENGTH_LONG).show();
            return;
        }
        File xexFile = new File(GAME_DIR, "default.xex");
        File dataPak = new File(GAME_DIR, TITLE_ARC);
        if (!xexFile.isFile() || xexFile.length() != EXPECTED_XEX_SIZE
                || !dataPak.isFile()
                || dataPak.length() != EXPECTED_TITLE_ARC_SIZE) {
            Diag.log("startGame blocked: missing game files");
            refresh();
            android.widget.Toast.makeText(this,
                    "Faltam arquivos do jogo em " + GAME_DIR, android.widget.Toast.LENGTH_LONG).show();
            return;
        }
        Intent intent = new Intent(this, GameActivity.class);
        intent.putExtra("game_dir", GAME_DIR);
        startActivity(intent);
    }
}
