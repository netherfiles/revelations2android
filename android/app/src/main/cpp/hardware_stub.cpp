// Stub libhardware.so shipped inside the APK (alfa4).
//
// The professor's RADV Xclipse driver (vulkan.radeon.so, Mesa) has a
// DT_NEEDED on libhardware.so, which Android does not expose to apps:
// plain dlopen from internal storage dies with "library
// libhardware.so not found" and the app falls back to the Samsung
// driver. Inspecting the driver's undefined symbols shows exactly ONE
// symbol comes from libhardware.so: hw_get_module (the rest are
// AHardwareBuffer_* from libnativewindow and sync_* from libsync,
// both public). Mesa treats a missing gralloc hwmodule gracefully
// ("No gralloc hwmodule detected (video buffers won't be supported)")
// and this Xclipse fork synthesizes buffer layouts from the private
// handle, so a stub that reports "module not found" is enough to let
// the real driver load and run.
//
// main.cpp preloads this library with RTLD_GLOBAL before the SDK
// dlopens the driver, so the driver's DT_NEEDED libhardware.so
// resolves to this already-loaded stub by SONAME. It lives in the
// APK's native library dir and is never used by our own code.
#include <cerrno>

extern "C" {

// int hw_get_module(const char* id, const struct hw_module_t** module)
__attribute__((visibility("default"))) int hw_get_module(
    const char* /*id*/, const void** module) {
  if (module) {
    *module = nullptr;
  }
  return -ENOENT;
}

// int hw_get_module_by_class(const char* class_id, const char* inst,
//                            const struct hw_module_t** module)
__attribute__((visibility("default"))) int hw_get_module_by_class(
    const char* /*class_id*/, const char* /*inst*/, const void** module) {
  if (module) {
    *module = nullptr;
  }
  return -ENOENT;
}

}  // extern "C"
