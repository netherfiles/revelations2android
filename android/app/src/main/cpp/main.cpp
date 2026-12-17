/**
 * Revelations 2 - Android native entry point.
 *
 * Largely based on the Android port in EvilNathan/cod3-android (BSD-3-Clause).
 * SDLActivity starts this thread, the ReXGlue runtime mounts the game folder
 * (/sdcard/Revelations2) from the phone, loads default.xex and runs the
 * recompiled guest.
 *
 * Note: the nacho_* globals resolved via dlsym below (pacing, present
 * counter, driver path) are the internal patch markers shared with
 * tools/patch_rexglue.py and the sibling Doritos/Trials HD ports; they
 * are not
 * user-facing names and are kept identical on purpose.
 */

#include <SDL3/SDL_main.h>
#include <SDL3/SDL_hints.h>
#include <SDL3/SDL_system.h>

#include <android/log.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <jni.h>
#include <signal.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <unistd.h>
#include <unwind.h>

#include <algorithm>
#include <atomic>
#include <cstdlib>
#include <exception>
#include <typeinfo>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <map>
#include <memory>
#include <mutex>
#include <thread>
#include <chrono>
#include <string>
#include <tuple>  // NACHO_ALFA8B
#include <utility>
#include <vector>

#include <rex/cvar.h>
#include <rex/logging.h>
#include <rex/main_android.h>
#include <rex/platform.h>
#include <rex/rex_app.h>
#include <rex/ui/windowed_app.h>
#include <rex/ui/windowed_app_context_sdl.h>

#include "rev2_init.h"

// Import-stub aliases. One guest address is an xboxkrnl import thunk
// (16-byte stub: ordinal word + mtctr/bctr) that the pointer sweep
// registered in the manifest as a sub_* function. Codegen emits
// declaration/registration but no body, so the first link failed with
// exactly one undefined symbol. Ordinal read from the XEX image
// (0x155) and cross-checked in the SDK export table
// (src/kernel/xboxkrnl/export_table.inc): KeTlsSetValue.
extern "C" {
REX_EXTERN(__imp__KeTlsSetValue);

REX_FUNC(sub_8392FFF4) { __imp__KeTlsSetValue(ctx, base); }  // ordinal 0x155
}

#if REX_PLATFORM_ANDROID

namespace {

constexpr char kAppIdentifier[] = "rev2";

#define ALOGE(...) __android_log_print(ANDROID_LOG_ERROR, "rev2", __VA_ARGS__)
#define ALOGI(...) __android_log_print(ANDROID_LOG_INFO, "rev2", __VA_ARGS__)

// rexui is an OBJECT library linked into BOTH libmain.so and
// librexruntime.so, so presenter/vulkan_instance -- and every nacho_*
// global in them -- exist twice in the process. Writing only the
// copy dlsym(RTLD_DEFAULT) finds first is how RADV got "staged" but
// never adopted (2026-12-16): the Vulkan instance was created by
// the other copy, whose driver-path global was still empty.
// Resolve in every loaded copy; write all, sum counters across all.
std::vector<void*> NachoResolveAll(const char* name) {
  std::vector<void*> out;
  auto add = [&](void* sym) {
    if (!sym) return;
    for (void* existing : out) {
      if (existing == sym) return;
    }
    out.push_back(sym);
  };
  add(dlsym(RTLD_DEFAULT, name));
  for (const char* lib :
       {"librexruntime.so", "librexgpu-xenos.so", "libmain.so"}) {
    if (void* handle = dlopen(lib, RTLD_NOW | RTLD_LOCAL)) {
      add(dlsym(handle, name));
    }
  }
  return out;
}

template <typename T>
void NachoWriteAll(const char* name, T value) {
  for (void* sym : NachoResolveAll(name)) {
    static_cast<std::atomic<T>*>(sym)->store(value,
                                             std::memory_order_relaxed);
  }
}

// Sum of an atomic counter across every copy that defines it.
unsigned long long NachoCounterSum(const char* name) {
  unsigned long long total = 0;
  for (void* sym : NachoResolveAll(name)) {
    total += static_cast<std::atomic<unsigned long long>*>(sym)->load(
        std::memory_order_relaxed);
  }
  return total;
}

bool NachoCounterExists(const char* name) {
  return !NachoResolveAll(name).empty();
}

// Written by Java before the SDL thread starts, read on the SDL thread.
std::mutex g_paths_mutex;
std::string g_game_data_path;

// Kept open so a crashing thread can still write to it.
std::atomic<int> g_crash_fd{-1};
char g_crash_path[512] = "/sdcard/Revelations2/rev2-crash.txt";

void SetHostPaths(std::string game_data) {
  std::lock_guard lock(g_paths_mutex);
  g_game_data_path = std::move(game_data);
}

std::string GetGameDataPath() {
  std::lock_guard lock(g_paths_mutex);
  return g_game_data_path;
}

// Launcher options (MainActivity writes rev2-options.txt in the game
// folder; SharedPreferences is the UI-side copy). Read once at startup:
// resolution_scale needs a restart in the SDK anyway, and fps_cap /
// frame_gen are applied to the presenter globals before the app starts.
struct Rev2Options {
  int fps_cap = 30;          // 0 = unlimited; 30 = original 360 target
  int resolution_scale = 1;  // integer draw scale: 1=720p 2=1440p 3=2160p
  int frame_gen = 1;         // 1 = off, 2 = duplication pacing 2x
  // Performance A/B toggles (Desempenho tab). Defaults are the fast path:
  // memexport readback and host occlusion queries both force mid-frame
  // GPU/CPU synchronization; anisotropic_override=3 (8x) taxes texture
  // sampling on a tile GPU. All reversible from the launcher, no rebuild.
  int memexport_readback = 0;  // 0 = off (fast), 1 = on (accurate)
  int occlusion_query = 0;     // 0 = fake count, 1 = host queries
  int anisotropic = 0;         // 0 = off, 1 = 8x override
  int video_mode = 720;        // guest video mode height: 720 or 540
  int submit_each_buffer = 2;  // beta1: aligned with launcher default
                          // (2 = coalesced 8 ms, alfa5); grouped
                          // starved the GPU, per-buffer broke passes
  // Async pipeline compilation: by default the SDK SKIPS presenting a
  // frame that used a placeholder pipeline, which reads as a visible
  // FPS drop whenever a new shader appears. Presenting it (placeholder
  // draw may be missing for a frame or two) keeps cadence smooth.
  int skip_incomplete_frames = 0;  // 0 = present, 1 = skip (SDK default)
  // Pipeline creation threads: SDK default is 3/4 of cores (6 on the
  // S24 FE), competing with the guest during gameplay compilations and
  // feeding sustained CPU/heat (measured in the sibling Doritos port).
  // 2 is plenty with the cache.
  int pipeline_threads = 2;
  // clear_memory_page_state (SDK default on): at frame end the shared
  // memory page-valid state is refreshed from GPU-written memory,
  // which can force large re-uploads of CPU-written pages next frame
  // (CrownPark fork profiles set it off; documented hazard is tile
  // texture corruption in some titles). Default fast/off here, A/B
  // reversible from the launcher if textures glitch.
  int clear_page_state = 0;  // 0 = off (fast), 1 = on (SDK default)
  int affinity = 1;          // 1 = guest/CP threads on big cores
  int msaa2x = 0;            // 0 = native 2x MSAA off (fast)
  int async_shaders = 1;     // 1 = async compile (debug3: sync
                          // compile on the CP thread froze
                          // first-appearance pipelines)
  int descriptor_reuse = 1;  // 1 = reuse identical texture/sampler sets
  int vrs = 2;               // beta1: aligned 2x2; 0=off 1=2x1 2=2x2 3=4x2
  int fifo_present = 1;      // alfa12: FIFO default (queue absorbs
                             // 30 fps production jitter); 0 = mailbox
  int gamma_fast = 0;        // 1 = gamma RT as sRGB (half bandwidth)
  int unclipped_cpu = 0;     // 1 = execute unclipped draw VS on CPU
  // "system", "radv" (RADV Xclipse) or "mali" (MaliSX2, GPU Mali).
  // Beta1: aligned with launcher default radv even when
  // rev2-options.txt is missing (clean fallback to system if the
  // embedded driver cannot load on this GPU).
  std::string vulkan_driver = "radv";
};

Rev2Options ReadRev2Options(const std::string& game_data) {
  Rev2Options options;
  if (game_data.empty()) {
    return options;
  }
  const std::string path = game_data + "/rev2-options.txt";
  FILE* file = std::fopen(path.c_str(), "r");
  if (!file) {
    return options;
  }
  char line[128];
  while (std::fgets(line, sizeof(line), file)) {
    int value = 0;
    if (std::sscanf(line, "fps_cap=%d", &value) == 1) {
      options.fps_cap = value;
    } else if (std::sscanf(line, "resolution_scale=%d", &value) == 1) {
      options.resolution_scale = value;
    } else if (std::sscanf(line, "frame_gen=%d", &value) == 1) {
      options.frame_gen = value;
    } else if (std::sscanf(line, "memexport_readback=%d", &value) == 1) {
      options.memexport_readback = value;
    } else if (std::sscanf(line, "occlusion_query=%d", &value) == 1) {
      options.occlusion_query = value;
    } else if (std::sscanf(line, "anisotropic=%d", &value) == 1) {
      options.anisotropic = value;
    } else if (std::sscanf(line, "video_mode=%d", &value) == 1) {
      options.video_mode = value;
    } else if (std::sscanf(line, "submit_each_buffer=%d", &value) == 1) {
      options.submit_each_buffer = value;
    } else if (std::sscanf(line, "skip_incomplete_frames=%d", &value) == 1) {
      options.skip_incomplete_frames = value;
    } else if (std::sscanf(line, "pipeline_threads=%d", &value) == 1) {
      options.pipeline_threads = value;
    } else if (std::sscanf(line, "clear_page_state=%d", &value) == 1) {
      options.clear_page_state = value;
    } else if (std::sscanf(line, "affinity=%d", &value) == 1) {
      options.affinity = value;
    } else if (std::sscanf(line, "msaa2x=%d", &value) == 1) {
      options.msaa2x = value;
    } else if (std::sscanf(line, "async_shaders=%d", &value) == 1) {
      options.async_shaders = value;
    } else if (std::sscanf(line, "descriptor_reuse=%d", &value) == 1) {
      options.descriptor_reuse = value;
    } else if (std::sscanf(line, "vrs=%d", &value) == 1) {
      options.vrs = value;
    } else if (std::sscanf(line, "fifo_present=%d", &value) == 1) {
      options.fifo_present = value;
    } else if (std::sscanf(line, "gamma_fast=%d", &value) == 1) {
      options.gamma_fast = value;
    } else if (std::sscanf(line, "unclipped_cpu=%d", &value) == 1) {
      options.unclipped_cpu = value;
    } else if (char driver[64];
               std::sscanf(line, "vulkan_driver=%63s", driver) == 1) {
      options.vulkan_driver = driver;
    }
  }
  std::fclose(file);
  if (options.fps_cap < 0 || options.fps_cap > 240) options.fps_cap = 30;
  if (options.resolution_scale < 1 || options.resolution_scale > 3) {
    options.resolution_scale = 1;
  }
  if (options.frame_gen != 2) options.frame_gen = 1;
  options.memexport_readback = options.memexport_readback ? 1 : 0;
  options.occlusion_query = options.occlusion_query ? 1 : 0;
  options.anisotropic = options.anisotropic ? 1 : 0;
  if (options.video_mode != 540 && options.video_mode != 480) {
    options.video_mode = 720;
  }
  if (options.submit_each_buffer < 0 || options.submit_each_buffer > 2) {
    options.submit_each_buffer = 2;  // alfa5: 0 grouped, 1 per-buffer, 2 coalesced
  }
  options.skip_incomplete_frames = options.skip_incomplete_frames ? 1 : 0;
  if (options.pipeline_threads < 1 || options.pipeline_threads > 6) {
    options.pipeline_threads = 2;
  }
  options.clear_page_state = options.clear_page_state ? 1 : 0;
  options.affinity = options.affinity ? 1 : 0;
  options.msaa2x = options.msaa2x ? 1 : 0;
  options.async_shaders = options.async_shaders ? 1 : 0;
  options.descriptor_reuse = options.descriptor_reuse ? 1 : 0;
  if (options.vrs < 0 || options.vrs > 3) options.vrs = 0;
  options.fifo_present = options.fifo_present ? 1 : 0;
  options.gamma_fast = options.gamma_fast ? 1 : 0;
  options.unclipped_cpu = options.unclipped_cpu ? 1 : 0;
  if (options.vulkan_driver != "radv" &&
      options.vulkan_driver != "mali") {
    options.vulkan_driver = "system";
  }
  return options;
}

// The pacing globals live in librexruntime (NACHO_PACING patch in
// tools/patch_rexglue.py); resolve via dlsym so a missing symbol just
// leaves the presenter defaults (cap 30, frame gen off).
void ApplyPacingOptions(const Rev2Options& options) {
  NachoWriteAll<int>("nacho_fps_cap", options.fps_cap);
  NachoWriteAll<int>("nacho_frame_gen", options.frame_gen);
  NachoWriteAll<int>("nacho_affinity_enabled", options.affinity);
  NachoWriteAll<int>("nacho_descriptor_reuse", options.descriptor_reuse);
}

// Custom Vulkan driver: RADV Xclipse ("radv", default on the
// professor's S24 FE) or MaliSX2 ("mali", for a friend's Mali GPU;
// alfa7). Both are embedded in the APK (jniLibs/arm64-v8a:
// libvulkan_radeon.so / libvulkan_malisx2.so); a newer .so dropped
// in <game>/driver/ wins (vulkan.radeon.so for RADV,
// libvulkan_malisx2.so for MaliSX2). dlopen from shared storage is
// blocked by W^X / linker namespaces, so copy the .so into the
// app's internal storage and hand that path to the SDK via the
// nacho_vulkan_driver_path global (NACHO_DRIVER patch in
// tools/patch_rexglue.py). The SDK probes the ICD and falls back to
// the system driver in the same launch if anything fails. Returns a
// human-readable status for the REV2_DRIVER log line, naming which
// driver was staged.
std::string PrepareVulkanDriver(const std::string& game_data,
                                const Rev2Options& options,
                                const std::string& lib_dir) {
  if (options.vulkan_driver != "radv" &&
      options.vulkan_driver != "mali") {
    return "system";
  }
  const bool mali = options.vulkan_driver == "mali";
  const char* tag = mali ? "mali" : "radv";
  namespace fs = std::filesystem;
  const fs::path driver_dir = fs::path(game_data) / "driver";
  std::error_code ec;
  fs::path source;
  if (mali) {
    // Exact name only: never stage vulkan.radeon.so (or any other
    // .so) as the Mali driver. A user-dropped newer MaliSX2 in
    // driver/ wins over the embedded one.
    ec.clear();
    if (fs::is_regular_file(driver_dir / "libvulkan_malisx2.so", ec)) {
      source = driver_dir / "libvulkan_malisx2.so";
    } else if (!lib_dir.empty()) {
      const fs::path embedded =
          fs::path(lib_dir) / "libvulkan_malisx2.so";
      ec.clear();
      if (fs::is_regular_file(embedded, ec)) {
        source = embedded;
      }
    }
    if (source.empty()) {
      return "mali requested but no libvulkan_malisx2.so in " +
             driver_dir.string() +
             " or embedded in the APK (system fallback)";
    }
  } else {
    // Search order: <game>/driver/ (canonical), then the game folder
    // root, then the sibling Doritos/Trials HD ports' driver folders
    // -- the zip/.so was already on the phone for Doritos and "not
    // found" here was a path problem, not a missing driver. The
    // launcher also copies/extracts into <game>/driver/ and shows
    // where it came from; this native fallback covers a launch that
    // skipped the launcher status.
    const fs::path search_dirs[] = {driver_dir, fs::path(game_data),
                                    fs::path("/sdcard/Doritos/driver"),
                                    fs::path("/sdcard/TrialsHD/driver")};
    for (const fs::path& dir : search_dirs) {
      ec.clear();
      if (fs::is_regular_file(dir / "vulkan.radeon.so", ec)) {
        source = dir / "vulkan.radeon.so";
        break;
      }
      // Any other .so in the folder counts (renamed driver builds),
      // except the MaliSX2 driver and the libhardware stub, which
      // must never be staged as RADV now that both ship together.
      ec.clear();
      for (const auto& entry : fs::directory_iterator(dir, ec)) {
        const std::string name = entry.path().filename().string();
        if (entry.is_regular_file(ec) &&
            entry.path().extension() == ".so" &&
            name != "libvulkan_malisx2.so" &&
            name != "libhardware.so") {
          source = entry.path();
          break;
        }
      }
      if (!source.empty()) {
        break;
      }
    }
    if (source.empty() && !lib_dir.empty()) {
      // Alfa4: RADV Xclipse embedded in the APK (jniLibs), per the
      // professor's order to stuff the driver into the game itself.
      // A user-dropped zip/.so in driver/ still wins (newer builds).
      const fs::path embedded = fs::path(lib_dir) / "libvulkan_radeon.so";
      ec.clear();
      if (fs::is_regular_file(embedded, ec)) {
        source = embedded;
      }
    }
    if (source.empty()) {
      return "radv requested but no .so in " + driver_dir.string() +
             ", game folder, /sdcard/Doritos/driver, "
             "/sdcard/TrialsHD/driver or embedded (system fallback)";
    }
  }
  const char* internal = SDL_GetAndroidInternalStoragePath();
  if (!internal || !*internal) {
    return std::string(tag) +
           " requested but internal storage unavailable (system fallback)";
  }
  // Alfa4 RADV route: preload the stub libhardware.so shipped in the
  // APK (native library dir) with RTLD_GLOBAL. The driver's only
  // libhardware import is hw_get_module, which Mesa treats as
  // optional ("No gralloc hwmodule detected"); with the stub already
  // loaded, the driver's DT_NEEDED libhardware.so resolves by SONAME
  // and plain dlopen succeeds -- no linker namespace needed. The
  // namespace route in the SDK loader remains as fallback.
  // Alfa6: do NOT preload the stub here. Preloading it made plain
  // dlopen succeed and the namespace route (real gralloc) was never
  // tried; with the stub Mesa announced no Android surface. Hand
  // the stub path to the SDK loader, which tries namespace first
  // and preloads the stub only as fallback.
  // Alfa7 MaliSX2: no stub at all. Its DT_NEEDED is only
  // liblog/libm/libdl/libc (checked with readelf), so there is no
  // libhardware to resolve and handing the stub over could only
  // hide the real gralloc from it.
  std::string stub_status =
      mali ? "no libhardware stub (MaliSX2 needs only system libs)"
           : "stub path handed to SDK (namespace first)";
  if (!mali && !lib_dir.empty()) {
    const std::string stub_path = lib_dir + "/libhardware.so";
    for (void* sym : NachoResolveAll("nacho_hardware_stub_path")) {
      std::snprintf(static_cast<char*>(sym), 512, "%s", stub_path.c_str());
    }
  }
  std::fprintf(stderr, "REV2_DRIVER: %s %s\n", tag, stub_status.c_str());
  const fs::path dest_dir = fs::path(internal) / "driver";
  fs::create_directories(dest_dir, ec);
  const fs::path dest = dest_dir / source.filename();
  const auto source_size = fs::file_size(source, ec);
  ec.clear();
  const auto dest_size = fs::file_size(dest, ec);
  bool needs_copy = ec || dest_size != source_size;
  if (!needs_copy) {
    // Same size is not same driver (embedded vs a same-size newer
    // .so dropped in driver/, same filename): compare bytes so a
    // swapped driver is never silently kept stale in staging.
    FILE* a = std::fopen(source.c_str(), "rb");
    FILE* b = std::fopen(dest.c_str(), "rb");
    if (!a || !b) {
      needs_copy = true;
    } else {
      char buf_a[64 * 1024];
      char buf_b[64 * 1024];
      while (true) {
        const size_t na = std::fread(buf_a, 1, sizeof(buf_a), a);
        const size_t nb = std::fread(buf_b, 1, sizeof(buf_b), b);
        if (na != nb || std::memcmp(buf_a, buf_b, na) != 0) {
          needs_copy = true;
          break;
        }
        if (na == 0) break;
      }
    }
    if (a) std::fclose(a);
    if (b) std::fclose(b);
  }
  if (needs_copy) {
    ec.clear();
    if (!fs::copy_file(source, dest, fs::copy_options::overwrite_existing,
                       ec)) {
      return std::string(tag) +
             " copy to internal storage failed: " + ec.message() +
             " (system fallback)";
    }
  }
  ::chmod(dest.c_str(), 0755);
  const std::vector<void*> path_globals =
      NachoResolveAll("nacho_vulkan_driver_path");
  if (path_globals.empty()) {
    return std::string(tag) +
           " staged but SDK global missing (system fallback)";
  }
  for (void* sym : path_globals) {
    std::snprintf(static_cast<char*>(sym), 512, "%s", dest.c_str());
  }
  return std::string(tag) + " staged at " + dest.string() + " (from " +
         source.string() + ", " +
         std::to_string(path_globals.size()) + " copies written; " +
         stub_status + ")";
}

void WriteRaw(int fd, const char* text) {
  if (fd < 0 || !text) {
    return;
  }
  const size_t len = std::strlen(text);
  ssize_t written = 0;
  while (static_cast<size_t>(written) < len) {
    const ssize_t n = ::write(fd, text + written, len - written);
    if (n <= 0) {
      return;
    }
    written += n;
  }
}

struct TraceState {
  int fd;
  int depth;
};

_Unwind_Reason_Code TraceFrame(struct _Unwind_Context* ctx, void* arg) {
  auto* state = static_cast<TraceState*>(arg);
  if (state->depth >= 40) {
    return _URC_END_OF_STACK;
  }
  const uintptr_t ip = _Unwind_GetIP(ctx);
  if (ip) {
    // Module + offset + nearest symbol, not just the raw address: a
    // bare 0x6eb6... cannot be symbolized offline without the load
    // base (the 2026-12-15 mission abort was exactly that dead end).
    // dladdr is not formally async-signal-safe, but in practice it
    // only walks the linker's already-loaded list; the raw address
    // is printed first either way.
    char line[512];
    Dl_info info {};
    if (dladdr(reinterpret_cast<void*>(ip), &info) && info.dli_fname) {
      const char* base = std::strrchr(info.dli_fname, '/');
      base = base ? base + 1 : info.dli_fname;
      const uintptr_t module_off =
          ip - reinterpret_cast<uintptr_t>(info.dli_fbase);
      const uintptr_t sym_off =
          info.dli_saddr
              ? ip - reinterpret_cast<uintptr_t>(info.dli_saddr)
              : 0;
      std::snprintf(line, sizeof(line), "  #%02d %p %s+0x%zx %s+0x%zx\n",
                    state->depth, reinterpret_cast<void*>(ip), base,
                    static_cast<size_t>(module_off),
                    info.dli_sname ? info.dli_sname : "?", 
                    static_cast<size_t>(sym_off));
    } else {
      std::snprintf(line, sizeof(line), "  #%02d %p ?\n", state->depth,
                    reinterpret_cast<void*>(ip));
    }
    WriteRaw(state->fd, line);
    ++state->depth;
  }
  return _URC_NO_REASON;
}

void CrashHandler(int sig) {
  int fd = g_crash_fd.load();
  if (fd < 0) {
    fd = ::open(g_crash_path, O_WRONLY | O_CREAT | O_APPEND, 0644);
  }
  char header[64];
  const int n = std::snprintf(header, sizeof(header),
                              "\n=== native crash, signal %d ===\n", sig);
  WriteRaw(fd, header);
  TraceState state{fd, 0};
  _Unwind_Backtrace(TraceFrame, &state);
  ::fsync(fd);
  if (fd >= 0 && fd != g_crash_fd.load()) {
    ::close(fd);
  }
  ::signal(sig, SIG_DFL);
  ::raise(sig);
}

// Give the crash handler its own stack on this thread, so even a host
  // stack overflow still writes a dump
// instead of double-faulting inside the handler. Guest threads get
// theirs from the SDK patch (NACHO_SIGALTSTACK in threading_posix.cpp).
void InstallAltStack() {
  stack_t alt{};
  alt.ss_size = 64 * 1024;
  alt.ss_sp = std::malloc(alt.ss_size);
  if (alt.ss_sp) {
    ::sigaltstack(&alt, nullptr);
  }
}

// Assert failures (rex_assert_fail), FatalError and std::terminate all
// print their message to stderr and abort; on Android stderr goes to
// logcat, which we never see, so the 2026-12-15 mission abort arrived
// as a bare signal 6. Redirect stderr to a file in the game folder
// and name uncaught exceptions in the crash file before aborting.
void TerminateHandler() {
  int fd = g_crash_fd.load();
  if (fd < 0) {
    fd = ::open(g_crash_path, O_WRONLY | O_CREAT | O_APPEND, 0644);
  }
  WriteRaw(fd, "\n=== std::terminate");
  if (std::exception_ptr eptr = std::current_exception()) {
    try {
      std::rethrow_exception(eptr);
    } catch (const std::exception& e) {
      WriteRaw(fd, ": ");
      WriteRaw(fd, typeid(e).name());
      WriteRaw(fd, ": ");
      WriteRaw(fd, e.what());
    } catch (...) {
      WriteRaw(fd, ": unknown exception");
    }
  }
  WriteRaw(fd, " ===\n");
  if (fd >= 0) {
    ::fsync(fd);
  }
  std::abort();  // CrashHandler writes the backtrace.
}

void RedirectStderrToGameDir(const std::string& game_dir) {
  const std::string path = game_dir + "/rev2-stderr.txt";
  const int fd = ::open(path.c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0644);
  if (fd >= 0) {
    ::dup2(fd, STDERR_FILENO);
    if (fd > STDERR_FILENO) {
      ::close(fd);
    }
    std::setvbuf(stderr, nullptr, _IONBF, 0);
  }
  std::set_terminate(TerminateHandler);
}

void InstallCrashHandler() {
  InstallAltStack();
  struct sigaction action {};
  action.sa_handler = CrashHandler;
  action.sa_flags = SA_RESETHAND | SA_ONSTACK;
  sigemptyset(&action.sa_mask);
  for (const int sig : {SIGSEGV, SIGABRT, SIGILL, SIGFPE, SIGBUS, SIGTRAP}) {
    ::sigaction(sig, &action, nullptr);
  }
}

// Per-thread CPU snapshot from /proc/self/task/*/stat (utime+stime
// ticks + comm). The 60 fps mission burns ~390% total; without this
// the heat hunt is guessing which of the ~64 threads spin.
struct ThreadCpu {
  std::string name;
  unsigned long long ticks = 0;
};
std::map<int, ThreadCpu> ReadThreadCpu() {
  std::map<int, ThreadCpu> out;
  namespace fs = std::filesystem;
  std::error_code ec;
  for (const auto& entry : fs::directory_iterator("/proc/self/task", ec)) {
    const std::string tid_str = entry.path().filename().string();
    char* end = nullptr;
    const long tid = std::strtol(tid_str.c_str(), &end, 10);
    if (!end || *end) continue;
    FILE* f = std::fopen((entry.path() / "stat").c_str(), "r");
    if (!f) continue;
    char buf[1024];
    const size_t n = std::fread(buf, 1, sizeof(buf) - 1, f);
    std::fclose(f);
    if (!n) continue;
    buf[n] = 0;
    const char* open = std::strchr(buf, '(');
    const char* close = std::strrchr(buf, ')');
    if (!open || !close || close < open) continue;
    ThreadCpu tc;
    tc.name.assign(open + 1, close);
    // Tokens after comm start at field 3 (state); utime=14, stime=15.
    const char* p = close + 1;
    unsigned long long fields[13] = {};
    bool ok = true;
    for (int i = 0; i < 13; ++i) {
      while (*p == ' ') ++p;
      if (i == 0) {  // state char
        if (!*p) { ok = false; break; }
        ++p;
        continue;
      }
      char* e = nullptr;
      fields[i] = std::strtoull(p, &e, 10);
      if (e == p) { ok = false; break; }
      p = e;
    }
    if (!ok) continue;
    tc.ticks = fields[11] + fields[12];
    out[static_cast<int>(tid)] = std::move(tc);
  }
  return out;
}

// The SDK installs its own SIGSEGV/SIGILL handler for guest faults after
// JNI_OnLoad, replacing ours. Reclaim the signals it does not own, and
// leave an atexit marker so a clean exit is distinguishable from a kill.
void InstallLateDiagnostics() {
  InstallAltStack();
  struct sigaction action {};
  action.sa_handler = CrashHandler;
  action.sa_flags = SA_RESETHAND | SA_ONSTACK;
  sigemptyset(&action.sa_mask);
  for (const int sig : {SIGABRT, SIGFPE, SIGBUS, SIGTERM, SIGTRAP}) {
    ::sigaction(sig, &action, nullptr);
  }
  std::atexit([]() {
    int fd = g_crash_fd.load();
    if (fd >= 0) {
      const char msg[] = "\n=== atexit: clean native exit ===\n";
      ssize_t unused = ::write(fd, msg, sizeof(msg) - 1);
      (void)unused;
      ::fsync(fd);
    }
  });
  // Performance summary every 10 s (was: 1 s heartbeat + forced flush,
  // which kept the storage busy for the whole session). FPS comes from
  // the same present counter the overlay reads; no FlushLogging here,
  // the log_flush_interval cvar batches the writes.
  std::thread([]() {
    // Counters are summed across every library copy that defines
    // them (rexui OBJECT lib is linked twice; see NachoResolveAll).
    auto hist_bucket = [](int b) {
      unsigned long long total = 0;
      for (void* sym : NachoResolveAll("nacho_frame_hist")) {
        total += static_cast<std::atomic<unsigned long long>*>(sym)[b]
                     .load(std::memory_order_relaxed);
      }
      return total;
    };
    unsigned long long last_hist[7] = {};
    for (int b = 0; b < 7; ++b) last_hist[b] = hist_bucket(b);
    unsigned long long last_sum = NachoCounterSum("nacho_frame_sum_ns");
    unsigned long long last_frames = NachoCounterSum("nacho_present_count");
    unsigned long long last_generated =
        NachoCounterSum("nacho_generated_count");
    unsigned long long last_stat[101] = {};  // NACHO_BETA1
    const char* stat_names[101] = {  // NACHO_BETA1
        "nacho_stat_draws",      "nacho_stat_reg_writes",
        "nacho_stat_const_written", "nacho_stat_const_skipped",
        "nacho_stage_draw_ns",   "nacho_stage_bind_ns",
        "nacho_stage_fence_ns",  "nacho_stage_cp_ns",
        "nacho_stage_pace_ns", "nacho_stat_submissions",
        "nacho_stat_render_passes", "nacho_stat_barriers",
        "nacho_stat_upload_bytes", "nacho_stat_video_uploads",
        "nacho_stat_pipeline_wait_ns", "nacho_stat_stale_faults",
        "nacho_stat_pass_begins", "nacho_stat_pass_switch_ends",
        "nacho_stat_barrier_items", "nacho_stat_barrier_groups_merged",
        "nacho_stat_barriers_skipped_equal", "nacho_stat_upload_batches",
        "nacho_stat_texture_loads", "nacho_stat_scratch_barrier_skipped",
        "nacho_stat_shared_barrier_narrowed",
        // NACHO_ALFA8
        "nacho_stat_splits_avoided", "nacho_stat_guest_begins",
        "nacho_stat_transfer_begins", "nacho_stat_draws_vertex_upload",
        "nacho_stat_transfer_area_px", "nacho_stat_transfer_full_px",
        // NACHO_ALFA8B
        "nacho_stat_tex_watch_cpu", "nacho_stat_tex_watch_gpu",
        "nacho_stat_tex_miss",
        // NACHO_ALFA9: timer spin + resolve histogram + direct
        // RT->texture resolve hits/fallback reasons.
        "nacho_timer_wait_iters", "nacho_stat_resolves",
        "nacho_stat_res_color", "nacho_stat_res_depth",
        "nacho_stat_res_msaa2", "nacho_stat_res_msaa4",
        "nacho_stat_res_expbias", "nacho_stat_res_swap",
        "nacho_stat_res_array", "nacho_stat_res_partial",
        "nacho_stat_res_dest_8888", "nacho_stat_res_dest_float",
        "nacho_stat_res_dest_other", "nacho_stat_direct_attempt",
        "nacho_stat_direct_success", "nacho_stat_direct_fallback",
        "nacho_stat_direct_tex_hit", "nacho_stat_direct_tex_px",
        "nacho_stat_direct_tex_exempt", "nacho_stat_dtex_fb_depth",
        "nacho_stat_dtex_fb_scaled", "nacho_stat_dtex_fb_msaa",
        "nacho_stat_dtex_fb_expbias", "nacho_stat_dtex_fb_swap",
        "nacho_stat_dtex_fb_array", "nacho_stat_dtex_fb_endian",
        "nacho_stat_dtex_fb_number", "nacho_stat_dtex_fb_format",
        "nacho_stat_dtex_fb_no_tex", "nacho_stat_dtex_fb_ambiguous",
        "nacho_stat_dtex_fb_tex_key", "nacho_stat_dtex_fb_outdated",
        "nacho_stat_dtex_fb_rt", "nacho_stat_dtex_fb_host_fmt",
        // NACHO_ALFA10: compute direct resolve + RT pair histogram.
        "nacho_stat_dtex_compute_hit", "nacho_stat_dtex_fb_storage",
        "nacho_stat_dtex_pair_gamma", "nacho_stat_dtex_pair_2101010",
        "nacho_stat_dtex_pair_8888", "nacho_stat_dtex_pair_float",
        "nacho_stat_dtex_pair_other",
        // NACHO_ALFA12: pacing misses + fb_no_tex split + flush
        // fusion proof.
        "nacho_stat_pace_miss", "nacho_stat_dtex_fb_notex_unaligned",
        "nacho_stat_dtex_fb_notex_px", "nacho_stat_flush_fused",
        // NACHO_ALFA13: mirror skip + poison readers.
        "nacho_stat_skip_mirror_direct", "nacho_stat_skip_mirror_notex",
        "nacho_stat_skip_mirror_reject", "nacho_stat_poison_read_tex",
        "nacho_stat_poison_read_vfetch",
        // NACHO_BETA1: P1 no-flush, P2 general skip + overlap
        // index, P3 RequestRanges fast-path, stage sub-timers,
        // transfer->guest fusion eligibility.
        "nacho_stat_resolve_skip_noflush",
        "nacho_stat_resolve_pass_was_open",
        "nacho_stat_skip_mirror_general", "nacho_stat_overlap_queries",
        "nacho_stat_overlap_rebuilds", "nacho_stat_reqranges_fast_hit",
        "nacho_stat_reqranges_fast_miss", "nacho_stage_reqranges_ns",
        "nacho_stage_overlap_ns", "nacho_stage_transfer_ns",
        "nacho_stage_texload_ns", "nacho_stage_resolve_ns",
        "nacho_stat_fuse_eligible", "nacho_stat_fuse_already",
        "nacho_stat_fuse_block_fb", "nacho_stat_fuse_block_pass",
        "nacho_stat_fuse_block_barrier"};
    for (int s = 0; s < 101; ++s) last_stat[s] = NachoCounterSum(stat_names[s]);  // NACHO_BETA1
    std::map<int, ThreadCpu> last_threads = ReadThreadCpu();
    const long clk_tck = sysconf(_SC_CLK_TCK);
    double last_cpu_s = -1.0;
    {
      struct rusage ru {};
      if (getrusage(RUSAGE_SELF, &ru) == 0) {
        last_cpu_s = ru.ru_utime.tv_sec + ru.ru_utime.tv_usec / 1e6 +
                     ru.ru_stime.tv_sec + ru.ru_stime.tv_usec / 1e6;
      }
    }
    for (int i = 1;; ++i) {
      std::this_thread::sleep_for(std::chrono::seconds(10));
      long rss_kb = -1;
      long threads = -1;
      if (FILE* f = std::fopen("/proc/self/status", "r")) {
        char line[256];
        while (std::fgets(line, sizeof(line), f)) {
          std::sscanf(line, "VmRSS: %ld kB", &rss_kb);
          std::sscanf(line, "Threads: %ld", &threads);
        }
        std::fclose(f);
      }
      double cpu_pct = -1.0;
      {
        struct rusage ru {};
        if (getrusage(RUSAGE_SELF, &ru) == 0) {
          const double cpu_s =
              ru.ru_utime.tv_sec + ru.ru_utime.tv_usec / 1e6 +
              ru.ru_stime.tv_sec + ru.ru_stime.tv_usec / 1e6;
          if (last_cpu_s >= 0.0) cpu_pct = (cpu_s - last_cpu_s) * 10.0;
          last_cpu_s = cpu_s;
        }
      }
      const unsigned long long frames =
          NachoCounterSum("nacho_present_count");
      const unsigned long long gen_frames =
          NachoCounterSum("nacho_generated_count");
      const double gen_fps =
          static_cast<double>(gen_frames - last_generated) / 10.0;
      const double fps = static_cast<double>(
                             (frames - last_frames) -
                             (gen_frames - last_generated)) /
                         10.0;
      last_frames = frames;
      last_generated = gen_frames;
      double ft_avg = -1.0;
      double ft_max = -1.0;
      long ft_p50 = -1, ft_p95 = -1, ft_p99 = -1;
      unsigned long long over25 = 0, over33 = 0;
      {
        static constexpr long kBucketMs[7] = {17, 20, 25, 33, 50, 100, 999};
        unsigned long long delta_hist[7];
        unsigned long long total = 0;
        for (int b = 0; b < 7; ++b) {
          const unsigned long long cur = hist_bucket(b);
          delta_hist[b] = cur - last_hist[b];
          last_hist[b] = cur;
          total += delta_hist[b];
        }
        const unsigned long long sum =
            NachoCounterSum("nacho_frame_sum_ns");
        if (total > 0) {
          ft_avg = static_cast<double>(sum - last_sum) / 1e6 /
                   static_cast<double>(total);
          auto percentile = [&](double q) {
            const unsigned long long target =
                static_cast<unsigned long long>(total * q) + 1;
            unsigned long long acc = 0;
            for (int b = 0; b < 7; ++b) {
              acc += delta_hist[b];
              if (acc >= target) return kBucketMs[b];
            }
            return kBucketMs[6];
          };
          ft_p50 = percentile(0.50);
          ft_p95 = percentile(0.95);
          ft_p99 = percentile(0.99);
          over25 = delta_hist[3] + delta_hist[4] + delta_hist[5] +
                   delta_hist[6];
          over33 = delta_hist[4] + delta_hist[5] + delta_hist[6];
        }
        last_sum = sum;
        unsigned long long max_ns = 0;
        for (void* sym : NachoResolveAll("nacho_frame_max_ns")) {
          const unsigned long long v =
              static_cast<std::atomic<unsigned long long>*>(sym)->exchange(
                  0, std::memory_order_relaxed);
          if (v > max_ns) max_ns = v;
        }
        ft_max = static_cast<double>(max_ns) / 1e6;
      }
      // Renderer counters + stage timers: draws/regw/const per s and
      // ms of wall time per second spent in IssueDraw, UpdateBindings,
      // fence waits and the whole CP execute loop. cp_ms near 1000 =
      // command processor saturated; fence_ms high = GPU/sync bound;
      // both low with low fps = guest CPU bound.
      double stat_rate[101];  // NACHO_BETA1
      for (int s = 0; s < 101; ++s) {
        if (!NachoCounterExists(stat_names[s])) {
          stat_rate[s] = -1.0;
          continue;
        }
        const unsigned long long cur = NachoCounterSum(stat_names[s]);
        stat_rate[s] = static_cast<double>(cur - last_stat[s]) / 10.0;
        last_stat[s] = cur;
      }
      // Hottest threads this window (name:pct of one core).
      std::string hot;
      {
        std::map<int, ThreadCpu> now_threads = ReadThreadCpu();
        std::vector<std::tuple<double, std::string, int>> ranked;  // NACHO_ALFA8B tid
        for (const auto& [tid, tc] : now_threads) {
          auto it = last_threads.find(tid);
          if (it == last_threads.end() || clk_tck <= 0) continue;
          const double pct =
              static_cast<double>(tc.ticks - it->second.ticks) * 10.0 /
              static_cast<double>(clk_tck);
          if (pct >= 5.0) ranked.emplace_back(pct, tc.name, tid);  // NACHO_ALFA8B
        }
        std::sort(ranked.begin(), ranked.end(),
                  [](const auto& a, const auto& b) {
                    return std::get<0>(a) > std::get<0>(b);
                  });  // NACHO_ALFA8B
        for (size_t k = 0; k < ranked.size() && k < 6; ++k) {
          char piece[64];
          std::snprintf(piece, sizeof(piece), "%s%s(%d):%.0f%%",
                        k ? "," : "", std::get<1>(ranked[k]).c_str(),
                        std::get<2>(ranked[k]), std::get<0>(ranked[k]));  // NACHO_ALFA8B
          hot += piece;
        }
        if (hot.empty()) hot = "-";
        last_threads = std::move(now_threads);
      }
      REXLOG_INFO(
          "rev2 perf t={}s fps_avg={:.1f} gen_fps={:.1f} cpu={:.0f}% "
          "threads={} rss={}MB ft_avg={:.1f}ms ft_p50<={}ms "
          "ft_p95<={}ms ft_p99<={}ms ft_max={:.1f}ms over25={} over33={} "
          "draws_s={:.0f} regw_s={:.0f} constw_s={:.0f} constskip_s={:.0f} "
          "draw_ms_s={:.0f} bind_ms_s={:.0f} fence_ms_s={:.0f} "
          "cp_ms_s={:.0f} pace_ms_s={:.0f} submits_s={:.0f} "
          "rpass_s={:.0f} barriers_s={:.0f} upload_kb_s={:.0f} "
          "video_up_s={:.0f} pipewait_ms_s={:.0f} stale_s={:.0f} "
          "passbegins_s={:.0f} passswitch_s={:.0f} barrieritems_s={:.0f} "
          "barriermerged_s={:.0f} barrierskip_s={:.0f} uploadbatches_s={:.0f} "
          "texloads_s={:.0f} scratchskip_s={:.0f} narrow_s={:.0f} "
          "splits_avoided_s={:.0f} guest_begins_s={:.0f} "
          "transfer_begins_s={:.0f} vtxup_draws_s={:.0f} "
          "transfer_area_pct={:.0f} texwatch_cpu_s={:.0f} "
          "texwatch_gpu_s={:.0f} texmiss_s={:.0f} "
          "timer_iters_s={:.0f} resolves_s={:.0f} res_color_s={:.0f} "
          "res_depth_s={:.0f} res_msaa2_s={:.0f} res_msaa4_s={:.0f} "
          "res_expbias_s={:.0f} res_swap_s={:.0f} res_array_s={:.0f} "
          "res_partial_s={:.0f} res_dest8888_s={:.0f} "
          "res_destfloat_s={:.0f} res_destother_s={:.0f} "
          "direct_attempt_s={:.0f} direct_success_s={:.0f} "
          "direct_fallback_s={:.0f} direct_tex_hit_s={:.0f} "
          "direct_tex_kpx_s={:.0f} direct_tex_exempt_s={:.0f} "
          "fb_depth_s={:.0f} fb_scaled_s={:.0f} fb_msaa_s={:.0f} "
          "fb_expbias_s={:.0f} fb_swap_s={:.0f} fb_array_s={:.0f} "
          "fb_endian_s={:.0f} fb_number_s={:.0f} fb_format_s={:.0f} "
          "fb_no_tex_s={:.0f} fb_ambiguous_s={:.0f} fb_tex_key_s={:.0f} "
          "fb_outdated_s={:.0f} fb_rt_s={:.0f} fb_host_fmt_s={:.0f} "
          "dtex_compute_s={:.0f} fb_storage_s={:.0f} "
          "pair_gamma_s={:.0f} pair_2101010_s={:.0f} pair_8888_s={:.0f} "
          "pair_float_s={:.0f} pair_other_s={:.0f} "
          "pace_miss_s={:.0f} fb_notex_unaligned_s={:.0f} "
          "fb_notex_kpx_s={:.0f} flush_fused_s={:.0f} "
          "skip_mirror_direct_s={:.0f} skip_mirror_notex_s={:.0f} "
          "skip_mirror_reject_s={:.0f} poison_read_tex_s={:.0f} "
          "poison_read_vfetch_s={:.0f} "
          "resolve_skip_noflush_s={:.0f} resolve_pass_was_open_s={:.0f} "
          "skip_mirror_general_s={:.0f} overlap_queries_s={:.0f} "
          "overlap_rebuilds_s={:.0f} reqranges_fast_hit_s={:.0f} "
          "reqranges_fast_miss_s={:.0f} stage_reqranges_ms_s={:.1f} "
          "stage_overlap_ms_s={:.1f} stage_transfer_ms_s={:.1f} "
          "stage_texload_ms_s={:.1f} stage_resolve_ms_s={:.1f} "
          "fuse_eligible_s={:.0f} fuse_already_s={:.0f} "
          "fuse_block_fb_s={:.0f} fuse_block_pass_s={:.0f} "
          "fuse_block_barrier_s={:.0f} "
          "hot=[{}]",
          i * 10, fps, gen_fps, cpu_pct, threads, rss_kb / 1024, ft_avg,
          ft_p50, ft_p95, ft_p99, ft_max, over25, over33, stat_rate[0],
          stat_rate[1], stat_rate[2], stat_rate[3], stat_rate[4] / 1e6,
          stat_rate[5] / 1e6, stat_rate[6] / 1e6, stat_rate[7] / 1e6,
          stat_rate[8] / 1e6, stat_rate[9], stat_rate[10], stat_rate[11],
          stat_rate[12] / 1024.0, stat_rate[13], stat_rate[14] / 1e6,
          stat_rate[15], stat_rate[16], stat_rate[17], stat_rate[18],
          stat_rate[19], stat_rate[20], stat_rate[21], stat_rate[22],
          stat_rate[23], stat_rate[24], stat_rate[25], stat_rate[26],
          stat_rate[27], stat_rate[28],
          stat_rate[30] > 0 ? 100.0 * stat_rate[29] / stat_rate[30] : 100.0,
          stat_rate[31], stat_rate[32], stat_rate[33], stat_rate[34],
          stat_rate[35], stat_rate[36], stat_rate[37], stat_rate[38],
          stat_rate[39], stat_rate[40], stat_rate[41], stat_rate[42],
          stat_rate[43], stat_rate[44], stat_rate[45], stat_rate[46],
          stat_rate[47], stat_rate[48], stat_rate[49], stat_rate[50],
          stat_rate[51] / 1024.0, stat_rate[52], stat_rate[53],
          stat_rate[54], stat_rate[55], stat_rate[56], stat_rate[57],
          stat_rate[58], stat_rate[59], stat_rate[60], stat_rate[61],
          stat_rate[62], stat_rate[63], stat_rate[64], stat_rate[65],
          stat_rate[66], stat_rate[67], stat_rate[68], stat_rate[69],
          stat_rate[70], stat_rate[71], stat_rate[72], stat_rate[73],
          stat_rate[74], stat_rate[75], stat_rate[76],
          stat_rate[77] / 1024.0, stat_rate[78], stat_rate[79],
          stat_rate[80], stat_rate[81], stat_rate[82], stat_rate[83],
          stat_rate[84], stat_rate[85], stat_rate[86], stat_rate[87],
          stat_rate[88], stat_rate[89], stat_rate[90],
          stat_rate[91] / 1e6, stat_rate[92] / 1e6, stat_rate[93] / 1e6,
          stat_rate[94] / 1e6, stat_rate[95] / 1e6, stat_rate[96],
          stat_rate[97], stat_rate[98], stat_rate[99], stat_rate[100], hot);
    }
  }).detach();
}

// ApplicationInfo.nativeLibraryDir without JNI: the load path of this library.
std::string QueryNativeLibraryDir() {
  Dl_info info{};
  if (dladdr(reinterpret_cast<void*>(&QueryNativeLibraryDir), &info) &&
      info.dli_fname) {
    std::string path(info.dli_fname);
    const size_t slash = path.find_last_of('/');
    if (slash != std::string::npos) {
      return path.substr(0, slash);
    }
  }
  return {};
}

JavaVM* QueryJavaVm() {
  auto* env = static_cast<JNIEnv*>(SDL_GetAndroidJNIEnv());
  JavaVM* vm = nullptr;
  if (env && env->GetJavaVM(&vm) == JNI_OK) {
    return vm;
  }
  return nullptr;
}

class Rev2AndroidApp final : public rex::ReXApp {
 public:
  using rex::ReXApp::ReXApp;

  static std::unique_ptr<rex::ui::WindowedApp> Create(
      rex::ui::WindowedAppContext& app_context) {
    return std::unique_ptr<Rev2AndroidApp>(
        new Rev2AndroidApp(app_context, "rev2", PPCImageConfig));
  }

  void OnPreSetup(rex::RuntimeConfig& config) override {
    // The SDK default is headless. The Xenos plugin ships next to libmain.so.
    config.gpu_plugin = "xenos";
  }

  void OnConfigurePaths(rex::PathConfig& paths) override {
    const std::string game_data = GetGameDataPath();
    if (!game_data.empty()) {
      paths.game_data_root = game_data;
      paths.update_data_root.clear();
      const std::filesystem::path user_root =
          std::filesystem::path(game_data) / "rev2-data";
      paths.user_data_root = user_root;
      paths.cache_root = user_root / "cache";
      paths.metadata_root = user_root / "metadata";
      paths.config_path = user_root / "rev2.toml";
    }
  }
};

int RunAndroidApp(int argc, char** argv) {
  const std::string game_data = GetGameDataPath();
  ALOGI("android_main: enter, game data dir=%s", game_data.c_str());

  const std::string lib_dir = QueryNativeLibraryDir();
  JavaVM* java_vm = QueryJavaVm();
  if (!java_vm) {
    ALOGE("android_main: JavaVM unavailable");
    return EXIT_FAILURE;
  }

  SDL_SetHint(SDL_HINT_ORIENTATIONS, "LandscapeLeft LandscapeRight");
  // Zandatsu: the poll-sentinel event keeps the SDL UI/event thread
  // waking at ~99% of a core in their profile; we never consume it.
  SDL_SetHint(SDL_HINT_POLL_SENTINEL, "0");
  rex::SetAndroidApplicationContext(java_vm, SDL_GetAndroidActivity(),
                                    lib_dir.c_str());

  auto remaining = rex::cvar::Init(argc, argv);
  (void)remaining;
  rex::cvar::ApplyEnvironment();

  // Keep a log next to the game so a phone-only test can still be debugged.
  // Archive the previous run's log first so each launch starts a fresh
  // rev2-log.txt instead of appending to (and rotating) the old one.
  if (!game_data.empty()) {
    namespace fs = std::filesystem;
    std::error_code ec;
    const fs::path log_file = fs::path(game_data) / "rev2-log.txt";
    const fs::path prev_file = fs::path(game_data) / "rev2-log-prev.txt";
    fs::remove(prev_file, ec);
    ec.clear();
    fs::rename(log_file, prev_file, ec);
    for (int i = 1; i <= 9; ++i) {
      ec.clear();
      fs::remove(fs::path(game_data) / ("rev2-log." + std::to_string(i)), ec);
    }
    const std::string log_path = log_file.string();
    if (FILE* probe = std::fopen(log_path.c_str(), "a")) {
      std::fclose(probe);
      rex::cvar::SetFlagByName("log_file", log_path);
    }
  }
  // Runtime logging stays at info: debug logs one PRESENT line per frame
  // plus per-draw GPU chatter, all written to /sdcard while playing -
  // measurable CPU/IO and heat on the phone. Errors/warnings and the
  // 10 s perf summary still land in the log. For a bring-up session,
  // drop an empty "rev2-debug-log" file in the game folder to get
  // debug verbosity back for that launch.
  const bool debug_log =
      !game_data.empty() &&
      std::filesystem::exists(std::filesystem::path(game_data) /
                              "rev2-debug-log");
  rex::cvar::SetFlagByName("log_level", debug_log ? "debug" : "info");
  rex::cvar::SetFlagByName("log_flush_interval", debug_log ? "1" : "5");
  rex::cvar::SetFlagByName("log_max_file_size_mb", "5");
  // Persistent shader storage + async pipeline creation are SDK defaults;
  // pin them so a stray rev2.toml cannot turn the caches off. The shader
  // storage lives under cache_root (rev2-data/cache), and the Vulkan
  // driver pipeline cache blob is persisted next to it by the
  // NACHO_VK_PIPELINE_CACHE patch in tools/patch_rexglue.py.
  rex::cvar::SetFlagByName("store_shaders", "true");
  // async_shaders option applied below, after options are read.
  // Bring-up safety net inherited from the sibling Doritos port:
  // mapping the first 64 KiB as readable/writable zeroes lets a guest
  // null-object dereference complete instead of fault-looping, while
  // the NACHO_UNREGISTERED / NACHO_NULL_FAULT logs identify the skipped
  // function/caller that produced the null pointer. Steady-state cost
  // is zero (only faults/unregistered calls take these paths).
  // Re-evaluate once Revelations 2 runs menu + gameplay with zero hits.
  rex::cvar::SetFlagByName("protect_zero", "false");
  // Full game rather than the Xbox Live Arcade trial: the loose files
  // in /sdcard/Revelations2 carry no STFS license, so report a full mask
  // (same setting the PC recomp uses; bring your own purchased copy).
  rex::cvar::SetFlagByName("license_mask", "1");
  // Launcher options: FPS cap + frame generation go to the presenter
  // pacing globals; resolution is the SDK's integer draw scale (the
  // guest renders 1280x720, so 1=720p, 2=2560x1440, 3=3840x2160; the
  // SDK has no fractional/downscale option). Present mode: forbid
  // IMMEDIATE (tearing + spin), keep MAILBOX under the pacing cap.
  const Rev2Options options = ReadRev2Options(game_data);
  ApplyPacingOptions(options);
  const std::string driver_status =
      PrepareVulkanDriver(game_data, options, lib_dir);
  rex::cvar::SetFlagByName("resolution_scale",
                           std::to_string(options.resolution_scale));
  // Set the per-axis scales too: GetConfigDrawResolutionScale only
  // honors the shared scale when it is non-default, and these are
  // what the texture/render-target caches actually read.
  rex::cvar::SetFlagByName("draw_resolution_scale_x",
                           std::to_string(options.resolution_scale));
  rex::cvar::SetFlagByName("draw_resolution_scale_y",
                           std::to_string(options.resolution_scale));
  rex::cvar::SetFlagByName("vulkan_allow_present_mode_immediate", "false");
  rex::cvar::SetFlagByName("vsync", "true");
  // Performance toggles. NOTE the readback trap in this SDK: the Vulkan
  // override (vulkan_readback_memexport=false) only applies when it is
  // NON-default, so by default the generic readback_memexport=true wins
  // and every memexport forces a mid-frame GPU->CPU sync. Setting the
  // generic flag is the only reliable off switch.
  rex::cvar::SetFlagByName("readback_memexport",
                           options.memexport_readback ? "true" : "false");
  rex::cvar::SetFlagByName("occlusion_query_enable",
                           options.occlusion_query ? "true" : "false");
  rex::cvar::SetFlagByName("anisotropic_override",
                           options.anisotropic ? "3" : "0");
  rex::cvar::SetFlagByName("vulkan_log_debug_messages", "false");
  rex::cvar::SetFlagByName("vulkan_submit_on_primary_buffer_end",
                           options.submit_each_buffer ? "true" : "false");
  rex::cvar::SetFlagByName("nacho_submit_coalesce_ms",
                           options.submit_each_buffer == 2 ? "8" : "0");
  rex::cvar::SetFlagByName("vulkan_async_skip_incomplete_frames",
                           options.skip_incomplete_frames ? "true" : "false");
  rex::cvar::SetFlagByName("vulkan_pipeline_creation_threads",
                           std::to_string(options.pipeline_threads));
  rex::cvar::SetFlagByName("clear_memory_page_state",
                           options.clear_page_state ? "true" : "false");
  // Brutal round (debug5) cvars, from CrownPark/rexauto/DOA4
  // research: FBO render-target path (never FSI: 25% of frame in
  // their MCLA profile), no resolve readback, no swap post effect,
  // no CPU vertex-shader execution for unclipped draws, no present
  // clear, native 2x MSAA off by default (toggle), texture cache
  // roomier so residency churn does not evict mid-gameplay.
  rex::cvar::SetFlagByName("render_target_path_vulkan", "fbo");
  rex::cvar::SetFlagByName("readback_resolve", "none");
  rex::cvar::SetFlagByName("vulkan_readback_resolve", "false");
  rex::cvar::SetFlagByName("swap_post_effect", "none");
  rex::cvar::SetFlagByName(
      "execute_unclipped_draw_vs_on_cpu_for_psi_render_backend", "false");
  rex::cvar::SetFlagByName("present_render_pass_clear", "false");
  rex::cvar::SetFlagByName("native_2x_msaa",
                           options.msaa2x ? "true" : "false");
  rex::cvar::SetFlagByName("async_shader_compilation",
                           options.async_shaders ? "true" : "false");
  rex::cvar::SetFlagByName("texture_cache_memory_limit_soft", "768");
  rex::cvar::SetFlagByName("texture_cache_memory_limit_hard", "1536");
  rex::cvar::SetFlagByName("texture_cache_memory_limit_soft_lifetime",
                           "120");
  rex::cvar::SetFlagByName("texture_cache_memory_limit_render_to_texture",
                           "64");
  // Below-720p internal resolution via the guest video mode. The
  // kernel clamps the reported mode to >=640x480, so 854x480 is the
  // floor; whether the game actually renders smaller depends on it
  // honoring the reported mode (the log/present size will tell).
  if (options.video_mode == 540) {
    rex::cvar::SetFlagByName("video_mode_width", "960");
    rex::cvar::SetFlagByName("video_mode_height", "540");
  } else if (options.video_mode == 480) {
    rex::cvar::SetFlagByName("video_mode_width", "854");
    rex::cvar::SetFlagByName("video_mode_height", "480");
  }
  // Guest threads must NOT be pinned to host cores 0-5 (the little
  // A520 cluster on Exynos): SDK default already ignores affinities,
  // pin it so a stray rev2.toml cannot re-enable the pinning.
  rex::cvar::SetFlagByName("ignore_thread_affinities", "true");
  // Alfa4 toggles: VRS fragment-rate cut (480p-class shading cost),
  // FIFO present, gamma RT bandwidth, unclipped-draw CPU extent.
  rex::cvar::SetFlagByName("vulkan_fragment_shading_rate",
                           std::to_string(options.vrs));
  if (options.fifo_present) {
    rex::cvar::SetFlagByName("vulkan_allow_present_mode_mailbox", "false");
    rex::cvar::SetFlagByName("vulkan_allow_present_mode_fifo_relaxed",
                             "false");
  }
  rex::cvar::SetFlagByName("gamma_render_target_as_unorm16",
                           options.gamma_fast ? "false" : "true");
  rex::cvar::SetFlagByName("execute_unclipped_draw_vs_on_cpu",
                           options.unclipped_cpu ? "true" : "false");

  rex::InitLoggingEarly();

  REXLOG_INFO("android_main: app={} lib_dir={} protect_zero={}", kAppIdentifier, lib_dir,
              rex::cvar::GetFlagByName("protect_zero"));
  REXLOG_INFO("android_main: game data dir={}", game_data);
  REXLOG_INFO(
      "rev2 options fps_cap={} resolution_scale={} frame_gen={} "
      "memexport_readback={} occlusion_query={} anisotropic={} video_mode={} "
      "submit_each_buffer={} skip_incomplete_frames={} pipeline_threads={} "
      "clear_page_state={} affinity={} msaa2x={} async_shaders={} "
      "descriptor_reuse={} vrs={} fifo_present={} gamma_fast={} "
      "unclipped_cpu={}",
      options.fps_cap, options.resolution_scale, options.frame_gen,
      options.memexport_readback, options.occlusion_query, options.anisotropic,
      options.video_mode, options.submit_each_buffer,
      options.skip_incomplete_frames, options.pipeline_threads,
      options.clear_page_state, options.affinity, options.msaa2x,
      options.async_shaders, options.descriptor_reuse, options.vrs,
      options.fifo_present, options.gamma_fast, options.unclipped_cpu);
  REXLOG_INFO("REV2_DRIVER: option={} {}", options.vulkan_driver,
              driver_status);
  // Early REXLOG lines can miss the file sink (logging initializes
  // later); stderr is redirected to rev2-stderr.txt and logcat
  // always captures, so the driver verdict is never invisible again
  // (2026-12-16: radv selected, system driver used, no reason logged).
  std::fprintf(stderr,
               "rev2 options fps_cap=%d resolution_scale=%d frame_gen=%d "
               "video_mode=%d submit_each_buffer=%d "
               "skip_incomplete_frames=%d pipeline_threads=%d "
               "async_shaders=%d descriptor_reuse=%d vrs=%d "
               "fifo_present=%d gamma_fast=%d unclipped_cpu=%d driver=%s\n",
               options.fps_cap, options.resolution_scale,
               options.frame_gen, options.video_mode,
               options.submit_each_buffer, options.skip_incomplete_frames,
               options.pipeline_threads, options.async_shaders,
               options.descriptor_reuse, options.vrs, options.fifo_present,
               options.gamma_fast, options.unclipped_cpu,
               options.vulkan_driver.c_str());
  std::fprintf(stderr, "REV2_DRIVER: option=%s %s\n",
               options.vulkan_driver.c_str(), driver_status.c_str());
  ALOGI("REV2_DRIVER: option=%s %s", options.vulkan_driver.c_str(),
        driver_status.c_str());

  if (game_data.empty()) {
    REXLOG_ERROR("android_main: no game data directory");
  } else {
    std::error_code ec;
    const auto xex = std::filesystem::path(game_data) / "default.xex";
    const auto size = std::filesystem::file_size(xex, ec);
    if (ec) {
      REXLOG_ERROR("android_main: default.xex missing in {}", game_data);
    } else {
      REXLOG_INFO("android_main: default.xex found ({} bytes)", size);
    }
  }
  rex::FlushLogging();

  InstallLateDiagnostics();
  if (!rex::InitializeAndroidSystemForApplicationContext()) {
    REXLOG_ERROR("android_main: InitializeAndroidSystemForApplicationContext failed");
    return EXIT_FAILURE;
  }

  int result = EXIT_FAILURE;
  {
    rex::ui::SDLWindowedAppContext app_context;
    if (!app_context.Initialize()) {
      REXLOG_ERROR("android_main: SDLWindowedAppContext::Initialize failed: {}",
                   SDL_GetError());
      return EXIT_FAILURE;
    }

    const auto creator = rex::ui::WindowedApp::GetCreator(kAppIdentifier);
    if (!creator) {
      REXLOG_ERROR("android_main: app '{}' is not registered", kAppIdentifier);
      return EXIT_FAILURE;
    }

    std::unique_ptr<rex::ui::WindowedApp> app = creator(app_context);
    if (!app->OnInitialize()) {
      REXLOG_ERROR("android_main: OnInitialize failed");
      return EXIT_FAILURE;
    }

    result = app_context.RunMainMessageLoop();
    app->InvokeOnDestroy();
  }

  rex::ShutdownAndroidSystem();
  REXLOG_INFO("android_main: exiting with code {}", result);
  rex::FlushLogging();
  return result;
}

}  // namespace

// Called from GameActivity.onCreate() before SDL starts the native thread.
extern "C" JNIEXPORT void JNICALL
Java_com_nacho_revelations2_GameActivity_nativeSetPaths(JNIEnv* env, jclass,
                                                  jstring game_dir) {
  std::string value;
  if (game_dir) {
    const char* utf = env->GetStringUTFChars(game_dir, nullptr);
    if (utf) {
      value = utf;
      env->ReleaseStringUTFChars(game_dir, utf);
    }
  }
  if (!value.empty()) {
    std::snprintf(g_crash_path, sizeof(g_crash_path), "%s/rev2-crash.txt",
                  value.c_str());
    const int fd = ::open(g_crash_path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd >= 0) {
      g_crash_fd.store(fd);
    }
    RedirectStderrToGameDir(value);
  }
  ALOGI("nativeSetPaths: %s", value.c_str());
  SetHostPaths(std::move(value));
}

// Alfa11 touch HUD: Java sends the full pad state; it lands in
// atomics in librexruntime (patch_alfa11, mnk driver) and merges
// into guest user 0 like the keyboard/mouse synthetic device.
// Resolved pointers are cached: touch events are frequent and
// NachoResolveAll dlopens on every call.
namespace {
std::vector<void*>& NachoTouchSyms(const char* name) {
  static std::map<std::string, std::vector<void*>> cache;
  auto it = cache.find(name);
  if (it == cache.end()) {
    it = cache.emplace(name, NachoResolveAll(name)).first;
  }
  return it->second;
}
template <typename T>
void NachoTouchWrite(const char* name, T value) {
  for (void* sym : NachoTouchSyms(name)) {
    static_cast<std::atomic<T>*>(sym)->store(value,
                                             std::memory_order_relaxed);
  }
}
}  // namespace

extern "C" JNIEXPORT void JNICALL
Java_com_nacho_revelations2_GameActivity_nativeTouchEnabled(JNIEnv*, jclass,
                                                             jint enabled) {
  NachoTouchWrite<uint32_t>("nacho_touch_enabled",
                            enabled ? 1u : 0u);
  ALOGI("touch HUD enabled=%d", enabled);
}

extern "C" JNIEXPORT void JNICALL
Java_com_nacho_revelations2_GameActivity_nativeTouchState(
    JNIEnv*, jclass, jint buttons, jint lt, jint rt, jint lx, jint ly,
    jint rx, jint ry) {
  NachoTouchWrite<uint32_t>("nacho_touch_buttons",
                            static_cast<uint32_t>(buttons));
  NachoTouchWrite<uint32_t>("nacho_touch_lt", static_cast<uint32_t>(lt));
  NachoTouchWrite<uint32_t>("nacho_touch_rt", static_cast<uint32_t>(rt));
  NachoTouchWrite<int32_t>("nacho_touch_lx", lx);
  NachoTouchWrite<int32_t>("nacho_touch_ly", ly);
  NachoTouchWrite<int32_t>("nacho_touch_rx", rx);
  NachoTouchWrite<int32_t>("nacho_touch_ry", ry);
}

// Frames presented so far, for the FPS overlay in GameActivity. The counter
// lives in librexruntime (added by tools/patch_rexglue.py); resolved with
// dlsym so a missing symbol degrades to -1 instead of failing to link/load.
extern "C" JNIEXPORT jlong JNICALL
Java_com_nacho_revelations2_GameActivity_nativePresentCount(JNIEnv*, jclass) {
  if (!NachoCounterExists("nacho_present_count")) {
    return -1;
  }
  return static_cast<jlong>(NachoCounterSum("nacho_present_count"));
}

// Alfa5 ms counter: {present, generated, frame_sum_ns, hist_total}.
// Same counters the 10 s perf log reads; GameActivity turns deltas
// into real FPS, generated FPS and mean frame time in milliseconds.
extern "C" JNIEXPORT jlongArray JNICALL
Java_com_nacho_revelations2_GameActivity_nativeFrameStats(JNIEnv* env,
                                                          jclass) {
  jlong values[4] = {0, 0, 0, 0};
  values[0] = static_cast<jlong>(NachoCounterSum("nacho_present_count"));
  values[1] = static_cast<jlong>(NachoCounterSum("nacho_generated_count"));
  values[2] = static_cast<jlong>(NachoCounterSum("nacho_frame_sum_ns"));
  unsigned long long hist_total = 0;
  for (void* sym : NachoResolveAll("nacho_frame_hist")) {
    for (int b = 0; b < 7; ++b) {
      hist_total += static_cast<std::atomic<unsigned long long>*>(sym)[b].load(
          std::memory_order_relaxed);
    }
  }
  values[3] = static_cast<jlong>(hist_total);
  jlongArray out = env->NewLongArray(4);
  if (out) {
    env->SetLongArrayRegion(out, 0, 4, values);
  }
  return out;
}

REX_DEFINE_APP(rev2, Rev2AndroidApp::Create);

int main(int argc, char* argv[]) {
  return RunAndroidApp(argc, argv);
}

// Runs as soon as libmain.so is loaded, before any native call from Java.
extern "C" JNIEXPORT jint JNICALL JNI_OnLoad(JavaVM*, void*) {
  InstallCrashHandler();
  return JNI_VERSION_1_6;
}

#endif  // REX_PLATFORM_ANDROID
