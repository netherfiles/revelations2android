package com.nacho.revelations2;

import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.ActivityInfo;
import android.graphics.Color;
import android.graphics.Typeface;
import android.net.Uri;
import android.os.BatteryManager;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.ParcelFileDescriptor;
import android.os.PowerManager;
import android.os.SystemClock;
import android.view.Gravity;
import android.view.ViewGroup;
import android.widget.FrameLayout;
import android.widget.TextView;

import org.libsdl.app.SDLActivity;

/** SDL3 host activity. SDL owns the surface and calls SDL_main in libmain.so. */
public final class GameActivity extends SDLActivity {
    static {
        System.loadLibrary("rexruntime");
        System.loadLibrary("main");
    }

    private final Handler overlayHandler = new Handler(Looper.getMainLooper());
    private TextView overlay;
    private TouchHudView touchHud;
    private long lastPresentCount = -1;
    private long lastGeneratedCount = -1;
    private long lastFrameSumNs = -1;
    private long lastFrameHistTotal = -1;
    private long lastOverlayMs;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        Diag.log("GameActivity.onCreate enter");
        try {
            String gameDir = getIntent().getStringExtra("game_dir");
            if (gameDir == null || gameDir.isEmpty()) {
                gameDir = MainActivity.GAME_DIR;
            }
            Diag.log("GameActivity game_dir=" + gameDir);
            try {
                nativeSetPaths(gameDir);
                Diag.log("GameActivity nativeSetPaths ok");
            } catch (Throwable error) {
                Diag.logThrowable("nativeSetPaths", error);
            }
            setRequestedOrientation(ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE);
            // Alfa6: sustained mode holds clocks up = heat (the
            // professor's +2 degrees on entry). Default off now,
            // A/B toggle in Desempenho ("Modo sustentado").
            try {
                boolean sustained = getSharedPreferences("rev2_options",
                        MODE_PRIVATE).getInt("sustained_mode", 0) != 0;
                getWindow().setSustainedPerformanceMode(sustained);
                Diag.log("sustainedPerformance=" + sustained);
            } catch (Throwable error) {
                Diag.logThrowable("sustainedPerformance", error);
            }
            // Alfa12: vota na maior taxa do painel. A 30 fps, painel
            // a 120 Hz quantiza a exibicao em 8,3 ms (frame = 4
            // refreshes); a 60 Hz qualquer jitter cruza a fronteira
            // e vira 16,7/50 ms alternado. Nao deixar o painel
            // decidir sozinho.
            try {
                android.view.Display display = getWindowManager()
                        .getDefaultDisplay();
                android.view.Display.Mode best = null;
                for (android.view.Display.Mode mode
                        : display.getSupportedModes()) {
                    if (best == null
                            || mode.getRefreshRate() > best.getRefreshRate()) {
                        best = mode;
                    }
                }
                if (best != null) {
                    android.view.WindowManager.LayoutParams lp =
                            getWindow().getAttributes();
                    lp.preferredDisplayModeId = best.getModeId();
                    lp.preferredRefreshRate = best.getRefreshRate();
                    getWindow().setAttributes(lp);
                    Diag.log("refreshVote=" + best.getRefreshRate()
                            + "Hz mode=" + best.getModeId());
                }
            } catch (Throwable error) {
                Diag.logThrowable("refreshVote", error);
            }
            super.onCreate(savedInstanceState);
            Diag.log("GameActivity.onCreate returned from SDLActivity");
            installTouchHud();
            installOverlay();
            if (overlay != null) {
                overlay.bringToFront();
            }
        } catch (Throwable error) {
            Diag.logThrowable("GameActivity.onCreate", error);
            showError(error);
        }
    }

    /**
     * Alfa11: HUD touch (icones por acao, editavel). Ligado por
     * padrao; desligar em Ajustes > Sistema > Controles touch.
     * O estado vai pro driver sintetico do SDK e soma com um
     * controle fisico se houver.
     */
    private void installTouchHud() {
        try {
            android.content.SharedPreferences prefs =
                    getSharedPreferences("rev2_options", MODE_PRIVATE);
            boolean enabled = prefs.getInt("touch_hud", 1) != 0;
            nativeTouchEnabled(enabled ? 1 : 0);
            Diag.log("touch HUD enabled=" + enabled);
            if (!enabled) {
                return;
            }
            touchHud = new TouchHudView(this,
                    (buttons, lt, rt, lx, ly, rx, ry) -> {
                        try {
                            nativeTouchState(buttons, lt, rt, lx, ly, rx, ry);
                        } catch (Throwable ignored) {
                        }
                    },
                    prefs.getInt("touch_hud_opacity", 50),
                    prefs.getInt("touch_hud_size", 100));
            addContentView(touchHud, new FrameLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT,
                    ViewGroup.LayoutParams.MATCH_PARENT));
        } catch (Throwable error) {
            Diag.logThrowable("touchHud", error);
        }
    }

    @Override
    protected void onPause() {
        if (touchHud != null) {
            touchHud.releaseAll();
        }
        super.onPause();
    }

    /**
     * Monitoring panel (top-left): FPS from frames actually presented by the
     * native presenter, battery temperature, and the device thermal status.
     * Android does not expose GPU temperature to regular apps, so the thermal
     * status is the honest proxy for SoC/GPU heat.
     */
    private void installOverlay() {
        overlay = new TextView(this);
        overlay.setTextColor(Color.WHITE);
        overlay.setTextSize(13);
        overlay.setTypeface(Typeface.MONOSPACE);
        overlay.setBackgroundColor(0x66000000);
        overlay.setPadding(16, 8, 16, 8);
        overlay.setText(MainActivity.APP_VERSION + "  FPS --");
        FrameLayout.LayoutParams params = new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT,
                Gravity.TOP | Gravity.START);
        params.setMargins(12, 12, 0, 0);
        addContentView(overlay, params);
        lastOverlayMs = SystemClock.elapsedRealtime();
        overlayHandler.postDelayed(this::updateOverlay, 1000);
        // Alfa6: the main thread sat at 99% CPU in every alfa5
        // window; dump its stack once so the next log names why.
        overlayHandler.postDelayed(() -> {
            try {
                StringBuilder sb = new StringBuilder("main thread stack:");
                for (StackTraceElement el :
                        android.os.Looper.getMainLooper().getThread()
                                .getStackTrace()) {
                    sb.append("\n  at ").append(el);
                }
                Diag.log(sb.toString());
            } catch (Throwable ignored) {
            }
        }, 45000);
    }

    private void updateOverlay() {
        try {
            long now = SystemClock.elapsedRealtime();
            long count = -1;
            try {
                count = nativePresentCount();
            } catch (Throwable ignored) {
                // Counter symbol missing: FPS stays unavailable.
            }
            String fps = "--";
            double totalFps = -1;
            if (count >= 0 && lastPresentCount >= 0 && now > lastOverlayMs) {
                totalFps = (count - lastPresentCount) * 1000.0 / (now - lastOverlayMs);
                fps = String.format(java.util.Locale.US, "%.0f", totalFps);
            }
            if (count >= 0) {
                lastPresentCount = count;
            }
            // Alfa5 ms counter (professor's order): real frame time in
            // milliseconds from the same counters the 10 s log uses.
            // present includes frame-gen duplicates, so real FPS and
            // generated FPS are shown separately: "FPS 24+12 41.7ms".
            String ms = "--";
            try {
                long[] stats = nativeFrameStats();
                if (stats != null && stats.length >= 4) {
                    long gen = stats[1];
                    long sumNs = stats[2];
                    long histTotal = stats[3];
                    if (lastFrameHistTotal >= 0 && histTotal > lastFrameHistTotal
                            && sumNs >= lastFrameSumNs) {
                        double frameMs = (sumNs - lastFrameSumNs) / 1.0e6
                                / (histTotal - lastFrameHistTotal);
                        ms = String.format(java.util.Locale.US, "%.1fms", frameMs);
                    }
                    if (lastGeneratedCount >= 0 && now > lastOverlayMs
                            && gen >= lastGeneratedCount) {
                        double genFps = (gen - lastGeneratedCount) * 1000.0
                                / (now - lastOverlayMs);
                        if (genFps >= 0.5 && totalFps >= 0) {
                            double realFps = Math.max(0, totalFps - genFps);
                            fps = String.format(java.util.Locale.US, "%.0f+%.0f",
                                    realFps, genFps);
                        }
                    }
                    lastGeneratedCount = gen;
                    lastFrameSumNs = sumNs;
                    lastFrameHistTotal = histTotal;
                }
            } catch (Throwable ignored) {
                // Stats symbol missing: ms stays unavailable.
            }
            lastOverlayMs = now;

            String battery = "--";
            Intent batt = registerReceiver(null,
                    new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
            if (batt != null) {
                int temp = batt.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, -1);
                int level = batt.getIntExtra(BatteryManager.EXTRA_LEVEL, -1);
                int scale = batt.getIntExtra(BatteryManager.EXTRA_SCALE, 100);
                if (temp >= 0) {
                    battery = String.format(java.util.Locale.US, "%.1f\u00B0C", temp / 10.0);
                }
                if (level >= 0 && scale > 0) {
                    battery += " " + (level * 100 / scale) + "%";
                }
            }

            String thermal = "--";
            PowerManager pm = (PowerManager) getSystemService(POWER_SERVICE);
            if (pm != null) {
                thermal = thermalLabel(pm.getCurrentThermalStatus());
            }

            updatePerformanceHint(count);
            overlay.setText(MainActivity.APP_VERSION + "  FPS " + fps
                    + "  " + ms + "  Bat " + battery
                    + "  T\u00E9rmico " + thermal);
        } catch (Throwable error) {
            Diag.logThrowable("overlay", error);
        }
        overlayHandler.postDelayed(this::updateOverlay, 1000);
    }

    private static String thermalLabel(int status) {
        switch (status) {
            case PowerManager.THERMAL_STATUS_NONE: return "ok";
            case PowerManager.THERMAL_STATUS_LIGHT: return "leve";
            case PowerManager.THERMAL_STATUS_MODERATE: return "moderado";
            case PowerManager.THERMAL_STATUS_SEVERE: return "severo";
            case PowerManager.THERMAL_STATUS_CRITICAL: return "cr\u00EDtico";
            case PowerManager.THERMAL_STATUS_EMERGENCY: return "emerg\u00EAncia";
            case PowerManager.THERMAL_STATUS_SHUTDOWN: return "desligando";
            default: return String.valueOf(status);
        }
    }


    // ---- ADPF Performance Hint (Zandatsu) ----
    // Tell the Android governor the hot threads owe a frame every
    // 1/fps_cap (33.3 ms at the default 30 fps, the original 360
    // target), and report the real per-frame duration from the
    // present counter. Without it the governor boosts burst-then-
    // throttle: clocks sag mid-gameplay and the phone cooks. Threads
    // are re-picked by CPU time every ~5 s (top 8 from
    // /proc/self/task). Reflection only: API 31+, minSdk is 29.
    private Object hintSession;
    private long lastHintReportMs;
    private long lastHintPresent = -1;
    private long lastHintCpuTicks = -1;  // beta1: CPU-time ADPF
    private long lastHintPickMs;
    private int[] lastHintTids;
    private final java.util.Map<Integer, Long> lastThreadTicks =
            new java.util.HashMap<>();

    private void updatePerformanceHint(long presentCount) {
        if (android.os.Build.VERSION.SDK_INT < 31) {
            return;
        }
        try {
            if (getSharedPreferences("rev2_options", MODE_PRIVATE)
                    .getInt("adpf", 1) == 0) {
                return;
            }
            long now = SystemClock.elapsedRealtime();
            if (hintSession == null || now - lastHintPickMs > 15000) {
                lastHintPickMs = now;
                int[] tids = pickHotThreads();
                if (tids.length == 0) {
                    return;
                }
                // Alfa6: same thread set -> keep the session (the
                // 5 s close+create churn fed the governor noise).
                if (hintSession != null
                        && java.util.Arrays.equals(tids, lastHintTids)) {
                    return;
                }
                lastHintTids = tids;
                Object manager = getSystemService("performance_hint");
                if (manager == null) {
                    return;
                }
                int fpsCap = getSharedPreferences("rev2_options",
                        MODE_PRIVATE).getInt("fps_cap", 30);
                long targetNs = fpsCap > 0
                        ? 1_000_000_000L / fpsCap : 16_666_667L;
                Object session = manager.getClass()
                        .getMethod("createHintSession", int[].class, long.class)
                        .invoke(manager, tids, targetNs);
                if (session == null) {
                    return;
                }
                if (hintSession != null) {
                    try {
                        hintSession.getClass().getMethod("close")
                                .invoke(hintSession);
                    } catch (Throwable ignored) {
                    }
                }
                hintSession = session;
                lastHintReportMs = now;
                lastHintPresent = presentCount;
                lastHintCpuTicks = hintCpuTicks();
                Diag.log("ADPF hint session threads=" + tids.length
                        + " targetNs=" + targetNs);
                return;
            }
            if (presentCount > lastHintPresent && lastHintPresent >= 0
                    && now > lastHintReportMs) {
                long frames = presentCount - lastHintPresent;
                // Beta1: report CPU work of the hinted threads, not
                // wall period (wall == target when capped, which
                // told the governor nothing). Ticks are USER_HZ=100
                // on Android: 1 tick = 10 ms of CPU.
                long cpuTicks = hintCpuTicks();
                long actualNs;
                if (cpuTicks >= 0 && lastHintCpuTicks >= 0
                        && cpuTicks > lastHintCpuTicks) {
                    actualNs = (cpuTicks - lastHintCpuTicks)
                            * 10_000_000L / frames;
                } else {
                    actualNs = (now - lastHintReportMs)
                            * 1_000_000L / frames;
                }
                lastHintCpuTicks = cpuTicks;
                // Clamp to a sane frame budget window.
                actualNs = Math.max(1_000_000L,
                        Math.min(actualNs, 100_000_000L));
                hintSession.getClass()
                        .getMethod("reportActualWorkDuration", long.class)
                        .invoke(hintSession, actualNs);
                lastHintReportMs = now;
                lastHintPresent = presentCount;
            }
        } catch (Throwable error) {
            Diag.logThrowable("adpf", error);
            hintSession = null;
        }
    }

    // Sum of utime+stime ticks of the hinted threads, or -1.
    private long hintCpuTicks() {
        if (lastHintTids == null) {
            return -1;
        }
        long sum = 0;
        boolean any = false;
        for (int tid : lastHintTids) {
            try {
                String stat = new String(java.nio.file.Files.readAllBytes(
                        new java.io.File("/proc/self/task/" + tid + "/stat")
                                .toPath()),
                        java.nio.charset.StandardCharsets.UTF_8);
                int close = stat.lastIndexOf(')');
                if (close < 0) {
                    continue;
                }
                String[] fields = stat.substring(close + 2).split(" ");
                sum += Long.parseLong(fields[11])
                        + Long.parseLong(fields[12]);
                any = true;
            } catch (Throwable ignored) {
                // Thread exited; skip it.
            }
        }
        return any ? sum : -1;
    }

    private int[] pickHotThreads() {
        java.util.Map<Integer, Long> nowTicks = new java.util.HashMap<>();
        java.io.File[] tasks = new java.io.File("/proc/self/task").listFiles();
        if (tasks == null) {
            return new int[0];
        }
        for (java.io.File task : tasks) {
            try {
                int tid = Integer.parseInt(task.getName());
                String stat = new String(java.nio.file.Files.readAllBytes(
                        new java.io.File(task, "stat").toPath()),
                        java.nio.charset.StandardCharsets.UTF_8);
                int close = stat.lastIndexOf(')');
                if (close < 0) {
                    continue;
                }
                String[] fields = stat.substring(close + 2).split(" ");
                // fields[0]=state(field3); utime=field14 -> [11], stime -> [12]
                long ticks = Long.parseLong(fields[11])
                        + Long.parseLong(fields[12]);
                // Alfa6: never hint the spinners. The main thread
                // (99% in alfa5), audio and pipeline-creation
                // threads were getting clock boosts for burning.
                String comm = stat.substring(
                        stat.indexOf('(') + 1, close);
                if (tid == android.os.Process.myPid()
                        || comm.contains("Audio")
                        || comm.contains("Vulkan Pipeline")
                        || comm.contains("SDLThread")
                        || comm.contains("GPU VSync")) {
                    continue;
                }
                nowTicks.put(tid, ticks);
            } catch (Throwable ignored) {
                // Thread exited mid-scan.
            }
        }
        java.util.List<int[]> ranked = new java.util.ArrayList<>();
        for (java.util.Map.Entry<Integer, Long> e : nowTicks.entrySet()) {
            Long prev = lastThreadTicks.get(e.getKey());
            long delta = prev == null ? e.getValue() : e.getValue() - prev;
            if (delta > 0) {
                ranked.add(new int[]{e.getKey(), (int) Math.min(delta, 1_000_000)});
            }
        }
        lastThreadTicks.clear();
        lastThreadTicks.putAll(nowTicks);
        ranked.sort((a, b) -> Integer.compare(b[1], a[1]));
        int n = Math.min(8, ranked.size());
        int[] tids = new int[n];
        for (int i = 0; i < n; i++) {
            tids[i] = ranked.get(i)[0];
        }
        return tids;
    }

    @Override
    protected void onDestroy() {
        overlayHandler.removeCallbacksAndMessages(null);
        if (hintSession != null) {
            try {
                hintSession.getClass().getMethod("close").invoke(hintSession);
            } catch (Throwable ignored) {
            }
            hintSession = null;
        }
        super.onDestroy();
    }

    /** Called from native code to open a content:// URI. */
    public static ParcelFileDescriptor openContentFd(String uri, String mode) {
        try {
            return getContext().getContentResolver()
                    .openFileDescriptor(Uri.parse(uri), mode == null ? "r" : mode);
        } catch (Throwable error) {
            Diag.logThrowable("openContentFd " + uri, error);
            return null;
        }
    }

    private void showError(Throwable error) {
        TextView text = new TextView(this);
        text.setGravity(Gravity.CENTER);
        text.setTextSize(14);
        text.setText("Falha ao iniciar o jogo:\n" + error + "\n\nVeja "
                + MainActivity.GAME_DIR + "/rev2-java.txt");
        text.setPadding(48, 48, 48, 48);
        setContentView(text);
    }

    @Override
    protected String[] getLibraries() {
        return new String[] {"rexruntime", "main"};
    }

    @Override
    protected String getMainSharedObject() {
        return getApplicationInfo().nativeLibraryDir + "/libmain.so";
    }

    @Override
    protected String getMainFunction() {
        return "SDL_main";
    }

    private static native void nativeSetPaths(String gameDir);

    private static native void nativeTouchEnabled(int enabled);

    private static native void nativeTouchState(int buttons, int lt, int rt,
            int lx, int ly, int rx, int ry);

    private static native long nativePresentCount();

    /** {present, generated, frame_sum_ns, frame_hist_total} for the ms counter. */
    private static native long[] nativeFrameStats();
}
