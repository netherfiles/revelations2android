#!/usr/bin/env python3
"""Apply Revelations 2 bring-up patches to the pinned ReXGlue SDK checkout.

The Android workflow downloads a pristine SDK and then runs this script.
Every replacement is anchored and idempotent: if upstream moves, the build
fails loudly instead of silently producing an APK without the diagnostics.

The internal patch markers/symbols keep their NACHO_*/nacho_* names from
the sibling Doritos/Trials HD ports this skeleton came from: main.cpp
resolves some
of them via dlsym, and renaming would only add churn/risk. They are not
user-facing (logs/options on the phone are rev2-*).
"""

from __future__ import annotations

import os
import pathlib
import re
import shutil
import subprocess
import sys

# Pinned SDK identity (must match .github/workflows/android.yml env).
SDK_COMMIT = "0c7b01a0ac0479801757507d80533f662fa0815d"
SDK_REPO = "https://github.com/rexglue/rexglue-sdk.git"
ANDROID_PATCH_URL = (
    "https://raw.githubusercontent.com/EvilNathan/cod3-android/"
    "f9b9dc4563756b01ffeb821d2db4aa56853943b8/android/patches/"
    "rexglue-android.patch"
)


def _sdk_tree_is_pinned(sdk: pathlib.Path) -> tuple[bool, str]:
    """Detect a mixed/foreign SDK tree restored from the CI cache.

    The workflow caches the whole rexglue-sdk directory under a fixed
    key and actions/cache does not re-save on an exact hit, so a tree
    saved by an older/different run can be restored forever. Runs #47
    and #48 compiled against a tree that is NOT the pinned 0.10.0:
    #47 saw include/rex/arch/fpscr.h (pinned layout is rex/platform/)
    and guest_memory_ references the pinned runtime header does not
    declare; #48 then failed inside libc++ __iterator headers, the
    classic symptom of a header tree mixed across versions.
    """
    if not (sdk / "include/rex/platform/fpscr.h").is_file():
        return False, "include/rex/platform/fpscr.h missing"
    if (sdk / "include/rex/arch/fpscr.h").is_file():
        return False, "include/rex/arch/fpscr.h present (newer SDK layout)"
    for root in (sdk / "src", sdk / "include/rex"):
        if not root.is_dir():
            continue
        for path in root.rglob("*"):
            if path.suffix not in (".cpp", ".h", ".hpp", ".cc"):
                continue
            if path.is_symlink() or not path.is_file():
                continue
            if "guest_memory_" in path.read_text(errors="ignore"):
                return False, f"guest_memory_ reference in {path}"
    return True, "pinned layout"


def ensure_pinned_sdk(sdk: pathlib.Path) -> None:
    """Self-heal a poisoned CI cache without touching the workflow.

    If the restored SDK tree is not the pinned one, re-fetch the
    pinned commit + Android patch exactly like the workflow's own
    download step, then let the normal patches apply. This runs in
    the workflow step that already has network access. Set
    REV2_SDK_SELFHEAL=0 to disable (local experiments). On any fetch
    failure we keep the existing tree and let the compat rewrites
    below do their best, rather than failing harder.
    """
    ok, why = _sdk_tree_is_pinned(sdk)
    if ok:
        print(f"SDK tree OK: {why}")
        return
    print(f"warning: SDK tree is not the pinned 0.10.0 ({why})")
    if os.environ.get("REV2_SDK_SELFHEAL") == "0":
        print("warning: self-heal disabled via REV2_SDK_SELFHEAL=0")
        return
    fresh = sdk.with_name(sdk.name + ".rev2-fresh")
    try:
        if fresh.exists():
            shutil.rmtree(fresh)
        fresh.mkdir(parents=True)
        def run(*args: str, cwd: pathlib.Path | None = None) -> None:
            subprocess.run(args, cwd=cwd, check=True)
        run("git", "init", "-q", str(fresh))
        run("git", "remote", "add", "origin", SDK_REPO, cwd=fresh)
        run("git", "fetch", "-q", "--depth", "1", "origin", SDK_COMMIT,
            cwd=fresh)
        run("git", "checkout", "-q", "FETCH_HEAD", cwd=fresh)
        run("git", "submodule", "update", "--init", "--recursive",
            "--depth", "1", "--quiet", cwd=fresh)
        patch_file = fresh / "rexglue-android.patch"
        run("curl", "-fsSL", "-o", str(patch_file), ANDROID_PATCH_URL)
        with patch_file.open("rb") as fh:
            subprocess.run(
                ["patch", "-p1", "--forward", "--fuzz=0"],
                cwd=fresh, stdin=fh, check=True)
        patch_file.unlink()
        (fresh / ".rev2-ready").touch()
        ok, why = _sdk_tree_is_pinned(fresh)
        if not ok:
            raise RuntimeError(f"fresh tree still not pinned: {why}")
        shutil.rmtree(sdk)
        fresh.rename(sdk)
        print(f"SDK tree self-healed to pinned commit {SDK_COMMIT}")
    except Exception as exc:  # keep building with what we have
        print(f"warning: SDK self-heal failed ({exc}); "
              "continuing with existing tree")
        if fresh.exists():
            shutil.rmtree(fresh, ignore_errors=True)


def replace_once(path: pathlib.Path, old: str, new: str, marker: str) -> None:
    text = path.read_text()
    if marker in text:
        print(f"already patched: {path}")
        return
    if old not in text:
        raise SystemExit(f"patch anchor not found in {path}: {old[:120]!r}")
    path.write_text(text.replace(old, new, 1))
    print(f"patched: {path}")


def patch_function_dispatcher(sdk: pathlib.Path) -> None:
    path = sdk / "src/system/function_dispatcher.cpp"
    text = path.read_text()
    if "lr=0x{:08X}" in text:
        print(f"already patched: {path}")
        return

    if "#include <mutex>" not in text:
        if "#include <atomic>\n" in text:
            text = text.replace(
                "#include <atomic>\n",
                "#include <atomic>\n#include <mutex>\n#include <unordered_set>\n",
                1,
            )
        elif "#include <rex/assert.h>\n" in text:
            text = text.replace(
                "#include <rex/assert.h>\n",
                "#include <atomic>\n#include <mutex>\n#include <unordered_set>\n\n"
                "#include <rex/assert.h>\n",
                1,
            )
        else:
            raise SystemExit(f"patch anchor not found in {path}: includes")

    old_pristine = """static void InvalidFunctionTrap(PPCContext& ctx, uint8_t* /*base*/) {
  REX_FATAL("Call to invalid or unregistered function at guest address 0x{:08X}",
            ctx.last_indirect_target);
}
"""
    # The workflow used to apply this smaller trap inline, and the SDK is
    # cached between runs, so upgrade that version in place too.
    old_inline = """static void InvalidFunctionTrap(PPCContext& ctx, uint8_t* /*base*/) {
  // NACHO_UNREGISTERED: registra o alvo e segue, para colher varios
  // enderecos em um build so. Depois de 64 alvos ainda aborta.
  static std::atomic<uint32_t> hits{0};
  const uint32_t hit = hits.fetch_add(1) + 1;
  const uint32_t address = ctx.last_indirect_target;
  if (hit <= 64) {
    REXCPU_ERROR("[NACHO_UNREGISTERED] 0x{:08X}", address);
    ctx.r3.u64 = 0;
    return;
  }
  REX_FATAL("Call to invalid or unregistered function at guest address 0x{:08X}",
            address);
}
"""
    new = """static void InvalidFunctionTrap(PPCContext& ctx, uint8_t* /*base*/) {
  // NACHO_UNREGISTERED: log each skipped target once, with the guest caller
  // and argument registers, then return zero so one build can harvest many
  // missing functions. The old 64-hit cap could abort a productive run; the
  // much larger cap below only stops a genuine indirect-call spin.
  static std::atomic<uint32_t> hits{0};
  static std::mutex seen_mutex;
  static std::unordered_set<uint32_t> seen;
  const uint32_t hit = hits.fetch_add(1) + 1;
  const uint32_t address = ctx.last_indirect_target;
  bool first_for_target = false;
  {
    std::lock_guard lock(seen_mutex);
    first_for_target = seen.insert(address).second;
  }
  if (first_for_target) {
    REXCPU_ERROR(
        "[NACHO_UNREGISTERED] target=0x{:08X} lr=0x{:08X} "
        "r3=0x{:08X} r4=0x{:08X} r5=0x{:08X} r6=0x{:08X} "
        "r7=0x{:08X} r8=0x{:08X} r9=0x{:08X} r10=0x{:08X}",
        address, static_cast<uint32_t>(ctx.lr), static_cast<uint32_t>(ctx.r3.u64),
        static_cast<uint32_t>(ctx.r4.u64), static_cast<uint32_t>(ctx.r5.u64),
        static_cast<uint32_t>(ctx.r6.u64), static_cast<uint32_t>(ctx.r7.u64),
        static_cast<uint32_t>(ctx.r8.u64), static_cast<uint32_t>(ctx.r9.u64),
        static_cast<uint32_t>(ctx.r10.u64));
  }
  if (hit <= 4096) {
    ctx.r3.u64 = 0;
    return;
  }
  REX_FATAL("Call to invalid or unregistered function at guest address 0x{:08X}",
            address);
}
"""
    if old_pristine in text:
        text = text.replace(old_pristine, new, 1)
    elif old_inline in text:
        text = text.replace(old_inline, new, 1)
    else:
        raise SystemExit(f"patch anchor not found in {path}: InvalidFunctionTrap")
    path.write_text(text)
    print(f"patched: {path}")


MMIO_HELPERS = r'''
// NACHO_FAULT_RECOVERY
//
// An unhandled guest fault used to return from the POSIX signal handler
// without advancing the host PC, so the same ARM64 load retried forever and
// flooded/rotated the log. For bring-up we recover the specific, common
// null-object case (guest address below 64 KiB) by completing the load with
// zero / skipping the store, and we fail fast on any other fault that
// repeats identically instead of freezing on a black frame.
#if REX_ARCH_ARM64
struct NachoNullFault {
  bool is_load = false;
  bool is_vector = false;
  bool is_pair = false;
  uint8_t rt = 31;
  uint8_t rt2 = 31;
  uint8_t rn = 31;
  bool writeback = false;
  int32_t writeback_offset = 0;
};

bool NachoDecodeNullFault(uint32_t instruction, NachoNullFault& out) {
  out.rt = static_cast<uint8_t>(instruction & 31);
  out.rn = static_cast<uint8_t>((instruction >> 5) & 31);

  // Load/store pair: bits 29..27 = 101, bit 25 = 0.
  if ((instruction & UINT32_C(0x3A000000)) == UINT32_C(0x28000000)) {
    out.is_pair = true;
    out.is_load = (instruction & (UINT32_C(1) << 22)) != 0;
    out.is_vector = (instruction & (UINT32_C(1) << 26)) != 0;
    out.rt2 = static_cast<uint8_t>((instruction >> 10) & 31);
    const uint32_t mode = (instruction >> 23) & 3;
    out.writeback = mode == 1 || mode == 3;  // post-index / pre-index
    const int32_t imm7 = static_cast<int32_t>(instruction << 10) >> 25;
    const uint32_t opc = instruction >> 30;
    uint32_t scale = 2;
    if (out.is_vector) {
      scale = opc == 0 ? 2 : (opc == 1 ? 3 : 4);
    } else {
      scale = opc == 2 ? 3 : 2;
    }
    out.writeback_offset = imm7 << scale;
    return true;
  }

  // Single-register load/store: bits 29..27 = 111, bit 25 = 0.
  if ((instruction & UINT32_C(0x3A000000)) != UINT32_C(0x38000000)) {
    return false;
  }
  switch (Arm64LoadStoreOp(instruction & kArm64LoadStoreMask)) {
    case Arm64LoadStoreOp::kSTRB_w:
    case Arm64LoadStoreOp::kSTRH_w:
    case Arm64LoadStoreOp::kSTR_w:
    case Arm64LoadStoreOp::kSTR_x:
      out.is_load = false;
      out.is_vector = false;
      break;
    case Arm64LoadStoreOp::kLDRB_w:
    case Arm64LoadStoreOp::kLDRH_w:
    case Arm64LoadStoreOp::kLDR_w:
    case Arm64LoadStoreOp::kLDR_x:
    case Arm64LoadStoreOp::kLDRSB_x:
    case Arm64LoadStoreOp::kLDRSH_x:
    case Arm64LoadStoreOp::kLDRSW_x:
    case Arm64LoadStoreOp::kLDRSB_w:
    case Arm64LoadStoreOp::kLDRSH_w:
      out.is_load = true;
      out.is_vector = false;
      break;
    case Arm64LoadStoreOp::kSTR_b:
    case Arm64LoadStoreOp::kSTR_h:
    case Arm64LoadStoreOp::kSTR_s:
    case Arm64LoadStoreOp::kSTR_d:
    case Arm64LoadStoreOp::kSTR_q:
      out.is_load = false;
      out.is_vector = true;
      break;
    case Arm64LoadStoreOp::kLDR_b:
    case Arm64LoadStoreOp::kLDR_h:
    case Arm64LoadStoreOp::kLDR_s:
    case Arm64LoadStoreOp::kLDR_d:
    case Arm64LoadStoreOp::kLDR_q:
      out.is_load = true;
      out.is_vector = true;
      break;
    case Arm64LoadStoreOp::kPRFM:
      out.is_load = true;
      out.is_vector = false;
      out.rt = 31;  // prefetch: no destination register
      break;
    default:
      return false;
  }

  const uint32_t offset_kind = instruction & kArm64LoadStoreOffsetFMask;
  if (offset_kind == static_cast<uint32_t>(Arm64LoadStoreOffsetFixed::kPostIndex) ||
      offset_kind == static_cast<uint32_t>(Arm64LoadStoreOffsetFixed::kPreIndex)) {
    out.writeback = true;
    out.writeback_offset = static_cast<int32_t>(instruction << 11) >> 23;
  }
  return true;
}

bool NachoRecoverNullFault(arch::Exception* ex, uint32_t guest_address, bool is_write) {
  const uint64_t pc = ex->pc();
  const uint32_t instruction = *reinterpret_cast<const uint32_t*>(pc);
  NachoNullFault decoded;
  if (!NachoDecodeNullFault(instruction, decoded) || decoded.is_load == is_write) {
    return false;
  }

  static std::atomic<uint32_t> recoveries{0};
  const uint32_t count = recoveries.fetch_add(1) + 1;
  arch::HostThreadContext& thread_context = *ex->thread_context();
  if (count <= 32 || count % 10000 == 0) {
    REXLOG_ERROR(
        "[NACHO_NULL_FAULT] count={} {} guest=0x{:08X} host_pc=0x{:016X} "
        "host_lr=0x{:016X} insn=0x{:08X} rt={} rt2={} rn={} pair={} vector={}",
        count, is_write ? "write" : "read", guest_address, pc, thread_context.x[30],
        instruction, decoded.rt, decoded.rt2, decoded.rn, decoded.is_pair, decoded.is_vector);
  }

  uintptr_t writeback_address = 0;
  if (decoded.writeback) {
    const uintptr_t base = decoded.rn == 31 ? static_cast<uintptr_t>(thread_context.sp)
                                            : static_cast<uintptr_t>(thread_context.x[decoded.rn]);
    writeback_address = base + decoded.writeback_offset;
  }

  if (decoded.is_load) {
    const uint8_t targets[2] = {decoded.rt, decoded.rt2};
    const size_t target_count = decoded.is_pair ? 2 : 1;
    for (size_t i = 0; i < target_count; ++i) {
      if (decoded.is_vector) {
        ex->ModifyVRegister(targets[i]) = vec128_t{};
      } else if (targets[i] < 31) {
        ex->ModifyXRegister(targets[i]) = 0;
      }
    }
  }

  if (decoded.writeback) {
    if (decoded.rn == 31) {
      thread_context.sp = writeback_address;
    } else {
      ex->ModifyXRegister(decoded.rn) = writeback_address;
    }
  }
  ex->set_resume_pc(pc + sizeof(uint32_t));
  return true;
}
#endif  // REX_ARCH_ARM64

bool NachoTrackUnhandledFault(arch::Exception* ex, uint32_t guest_address, bool is_write) {
  static std::atomic<uint64_t> last_key{0};
  static std::atomic<uint32_t> repeats{0};
  const uint64_t pc = ex->pc();
  const uint64_t key = pc ^ (static_cast<uint64_t>(guest_address) << 1) ^ (is_write ? 1 : 0);
  uint32_t count = 1;
  if (last_key.exchange(key) == key) {
    count = repeats.fetch_add(1) + 1;
  } else {
    repeats.store(1);
  }

  uint64_t host_lr = 0;
#if REX_ARCH_ARM64
  host_lr = ex->thread_context()->x[30];
#endif
  if (count == 1 || count % 1000 == 0) {
    REXLOG_ERROR(
        "[NACHO_UNHANDLED_FAULT] count={} {} guest=0x{:08X} host_pc=0x{:016X} host_lr=0x{:016X}",
        count, is_write ? "write" : "read", guest_address, pc, host_lr);
  }
  if (count >= 100) {
    REXLOG_ERROR("[NACHO_FATAL_FAULT] same unhandled fault repeated {} times; aborting", count);
    std::abort();
  }
  return false;
}

'''


def patch_mmio_handler(sdk: pathlib.Path) -> None:
    path = sdk / "src/system/mmio_handler.cpp"
    replace_once(
        path,
        "#include <algorithm>\n#include <cstring>\n#include <utility>\n",
        "#include <algorithm>\n#include <atomic>\n#include <cstdint>\n#include <cstdlib>\n"
        "#include <cstring>\n#include <utility>\n",
        "NACHO_FAULT_RECOVERY",
    )
    replace_once(
        path,
        "namespace rex::runtime {\n",
        "namespace rex::runtime {\n" + MMIO_HELPERS,
        "NACHO_FAULT_RECOVERY",
    )
    old = """    if (access_violation_callback_) {
      return access_violation_callback_(std::move(lock), access_violation_callback_context_,
                                        fault_host_address, is_write);
    }
    return false;
"""
    new = """    if (access_violation_callback_ &&
        access_violation_callback_(std::move(lock), access_violation_callback_context_,
                                   fault_host_address, is_write)) {
      return true;
    }
#if REX_ARCH_ARM64
    if (ex->fault_address() < uint64_t(physical_membase_) &&
        fault_guest_virtual_address < 0x10000 &&
        NachoRecoverNullFault(ex, fault_guest_virtual_address, is_write)) {
      return true;
    }
#endif
    return NachoTrackUnhandledFault(ex, fault_guest_virtual_address, is_write);
"""
    replace_once(path, old, new, "NachoTrackUnhandledFault(ex")


def patch_xmemory(sdk: pathlib.Path) -> None:
    path = sdk / "src/system/xmemory.cpp"
    replace_once(
        path,
        "#include <algorithm>\n#include <cstring>\n#include <utility>\n",
        "#include <algorithm>\n#include <atomic>\n#include <cstring>\n#include <utility>\n",
        "NACHO_FAULT_LOG_LIMIT",
    )
    old = """  BaseHeap* heap = LookupHeap(virtual_address);
  if (!heap || heap->heap_type() != memory::HeapType::kGuestPhysical) {
    REXSYS_ERROR(
        "Unhandled guest access violation: {} of guest 0x{:08X} (host 0x{:016X}) on thread 0x{:X}",
        is_write ? "write" : "read", virtual_address, reinterpret_cast<uintptr_t>(host_address),
        rex::thread::current_thread_id());
    return false;
  }
"""
    new = """  BaseHeap* heap = LookupHeap(virtual_address);
  if (!heap || heap->heap_type() != memory::HeapType::kGuestPhysical) {
    // NACHO_FAULT_LOG_LIMIT: MMIOHandler logs/recovers low-address faults
    // with host PC/LR. Logging every retry here previously produced tens of
    // thousands of identical lines and rotated away the start of the log.
    if (virtual_address >= 0x10000) {
      static std::atomic<uint32_t> unhandled_logs{0};
      const uint32_t count = unhandled_logs.fetch_add(1) + 1;
      if (count <= 20 || count % 10000 == 0) {
        REXSYS_ERROR(
            "Unhandled guest access violation: {} of guest 0x{:08X} (host 0x{:016X}) "
            "on thread 0x{:X} (count={})",
            is_write ? "write" : "read", virtual_address,
            reinterpret_cast<uintptr_t>(host_address), rex::thread::current_thread_id(), count);
      }
    }
    return false;
  }
"""
    replace_once(path, old, new, "NACHO_FAULT_LOG_LIMIT")


def patch_xma(sdk: pathlib.Path) -> None:
    path = sdk / "src/audio/xma_decoder.cpp"
    replace_once(
        path,
        "#include <rex/audio/xma/context.h>\n",
        "#include <atomic>\n#include <cstdint>\n\n#include <rex/audio/xma/context.h>\n",
        "NACHO_XMA_LOG_LIMIT",
    )
    old = """      default: {
        const auto register_info = register_file_.GetRegisterInfo(r);
        if (register_info) {
          REXAPU_DEBUG("XMA: Write to unhandled register ({:04X}, {}): {:08X}", r,
                       register_info->name, value);
        } else {
          REXAPU_DEBUG("XMA: Write to unknown register ({:04X}): {:08X}", r, value);
        }
        break;
      }
"""
    new = """      default: {
        // NACHO_XMA_LOG_LIMIT: register 0601 is written around every audio
        // lock operation; log it once in a while, not thousands of times.
        static std::atomic<uint32_t> last_register{UINT32_MAX};
        static std::atomic<uint32_t> repeats{0};
        uint32_t count = 1;
        if (last_register.exchange(r) == r) {
          count = repeats.fetch_add(1) + 1;
        } else {
          repeats.store(1);
        }
        if (count == 1 || count % 10000 == 0) {
          const auto register_info = register_file_.GetRegisterInfo(r);
          if (register_info) {
            REXAPU_DEBUG("XMA: Write to unhandled register ({:04X}, {}): {:08X} (count={})", r,
                         register_info->name, value, count);
          } else {
            REXAPU_DEBUG("XMA: Write to unknown register ({:04X}): {:08X} (count={})", r, value,
                         count);
          }
        }
        break;
      }
"""
    replace_once(path, old, new, "NACHO_XMA_LOG_LIMIT")


def patch_log_spam(sdk: pathlib.Path) -> None:
    """Demote/rate-limit per-frame log spam measured on device.

    Trials HD session 2026-12-15 (37 s, mission): 9,052 "Begin/End viz
    query" INFO lines (~245/s, written to /sdcard while playing),
    119 "Creating graphics pipeline state" INFO, 102 BaseHeap::Release
    ERROR and 155 NtCreateFile probe WARNINGs. The viz queries are
    faked visible in the command processor regardless of the host
    occlusion toggle (already off by default), so this is pure log
    cost: CPU, storage IO and heat, plus it rotates away useful lines.
    All of it stays available at debug level (rev2-debug-log file).
    """
    cp = sdk / "src/graphics/command_processor.cpp"
    replace_once(
        cp,
        '    REXGPU_INFO("Begin viz query ID {:02X}", id);\n',
        '    REXGPU_DEBUG("Begin viz query ID {:02X}", id);  // NACHO_LOG_SPAM_VIZ_BEGIN\n',
        "NACHO_LOG_SPAM_VIZ_BEGIN",
    )
    replace_once(
        cp,
        '    REXGPU_INFO("End viz query ID {:02X}", id);\n',
        '    REXGPU_DEBUG("End viz query ID {:02X}", id);  // NACHO_LOG_SPAM_VIZ_END\n',
        "NACHO_LOG_SPAM_VIZ_END",
    )

    pc = sdk / "src/graphics/vulkan/pipeline_cache.cpp"
    replace_once(
        pc,
        '    REXGPU_INFO("Creating graphics pipeline state with VS {:016X}, PS {:016X}",\n',
        '    REXGPU_DEBUG("Creating graphics pipeline state with VS {:016X}, PS {:016X}",  // NACHO_LOG_SPAM_PIPE_PS\n',
        "NACHO_LOG_SPAM_PIPE_PS",
    )
    replace_once(
        pc,
        '    REXGPU_INFO("Creating graphics pipeline state with VS {:016X}",\n',
        '    REXGPU_DEBUG("Creating graphics pipeline state with VS {:016X}",  // NACHO_LOG_SPAM_PIPE_VS\n',
        "NACHO_LOG_SPAM_PIPE_VS",
    )

    xm = sdk / "src/system/xmemory.cpp"
    replace_once(
        xm,
        '  if (base_page_entry.base_address != base_page_number) {\n'
        '    REXSYS_ERROR("BaseHeap::Release failed because address is not a region start");\n'
        '    return false;\n'
        '  }\n',
        '  if (base_page_entry.base_address != base_page_number) {\n'
        '    // NACHO_LOG_SPAM_BASEHEAP: the guest frees interior pointers\n'
        '    // routinely (102x in one 37 s session); count, do not flood.\n'
        '    static std::atomic<uint32_t> release_fail_logs{0};\n'
        '    const uint32_t count = release_fail_logs.fetch_add(1) + 1;\n'
        '    if (count <= 5 || count % 1000 == 0) {\n'
        '      REXSYS_ERROR(\n'
        '          "BaseHeap::Release failed because address is not a region "\n'
        '          "start (count={})",\n'
        '          count);\n'
        '    }\n'
        '    return false;\n'
        '  }\n',
        "NACHO_LOG_SPAM_BASEHEAP",
    )

    ks = sdk / "include/rex/system/kernel_state.h"
    replace_once(
        ks,
        '#define REXKRNL_IMPORT_FAIL(name, fmt, ...) REXKRNL_WARN("[" name "] FAILED: " fmt, ##__VA_ARGS__)\n',
        '// NACHO_LOG_SPAM_IMPORT_FAIL: loose-file probes fail by design and\n'
        '// fall back to the .pak (155 warnings in one session); debug only.\n'
        '#define REXKRNL_IMPORT_FAIL(name, fmt, ...) REXKRNL_DEBUG("[" name "] FAILED: " fmt, ##__VA_ARGS__)\n',
        "NACHO_LOG_SPAM_IMPORT_FAIL",
    )


def patch_renderer_cpu(sdk: pathlib.Path) -> None:
    """Cut per-frame CPU in the Vulkan command processor (measured class).

    Device session 2026-12-15 22:17 (debug3, system driver): no crash,
    pipeline cache warm, log spam dead, but fps 48-58 with cpu
    205-251% sustained and ft_p95<=50ms. The remaining cost is CPU per
    frame in the renderer. CrownPark's fork campaign on this same SDK
    0.10.0 (docs/REXGLUE_FORK_CHANGES.md, read narrowly) measured the
    same hot spots; the safe, semantics-preserving subset ported here:

    1. WriteRegister called GetRegisterInfo() on EVERY register write
       just to decide a debug log line. That is a switch over the
       3,443-entry register table per write (their profile: WriteRegister
       5.9% of all CPU). Gate it behind the debug level check the log
       macro itself would do; at info level the table is never walked.
    2. Constant-write memoization: float/bool/fetch constant writes
       invalidated constant buffers / texture bindings / vertex
       residency unconditionally, even when the guest rewrote identical
       bits (13-30% of fetch writes in their profile). Identical bits
       mean identical state, so skip the invalidation for unchanged
       dwords/slots. This also avoids the descriptor-set rewrite and
       constant-buffer re-upload the invalidation triggers per draw.
    3. Counters (nacho_stat_*) exported for the perf summary in
       main.cpp: register writes, draws, constant dwords written vs
       skipped-identical per 10 s window, so the next round measures
       instead of guessing where the frame time goes.
    """
    cp = sdk / "src/graphics/command_processor.cpp"
    replace_once(
        cp,
        'REXCVAR_DEFINE_BOOL(vsync, true, "GPU", "Enable vertical sync");\n',
        'REXCVAR_DEFINE_BOOL(vsync, true, "GPU", "Enable vertical sync");\n'
        "\n"
        "// NACHO_RENDERER_CPU counters, read by main.cpp via dlsym for the\n"
        "// 10 s perf summary (draws/register writes/constant writes).\n"
        'extern "C" std::atomic<unsigned long long> nacho_stat_reg_writes{0};\n'
        'extern "C" std::atomic<unsigned long long> nacho_stat_draws{0};\n'
        'extern "C" std::atomic<unsigned long long> nacho_stat_const_written{0};\n'
        'extern "C" std::atomic<unsigned long long> nacho_stat_const_skipped{0};\n',
        "NACHO_RENDERER_CPU counters",
    )
    replace_once(
        cp,
        "  // Volatile for the WAIT_REG_MEM loop.\n"
        "  const_cast<volatile uint32_t&>(regs.values[index]) = value;\n"
        "  if (!regs.GetRegisterInfo(index)) {\n"
        '    REXGPU_DEBUG("GPU: Write to unknown register ({:04X} = {:08X})", index, value);\n'
        "  }\n",
        "  // Volatile for the WAIT_REG_MEM loop.\n"
        "  const_cast<volatile uint32_t&>(regs.values[index]) = value;\n"
        "  nacho_stat_reg_writes.fetch_add(1, std::memory_order_relaxed);\n"
        "  // NACHO_RENDERER_CPU: GetRegisterInfo walks a 3,443-case switch;\n"
        "  // only pay it when the debug line would actually print.\n"
        "  if (auto* nacho_logger = ::rex::GetLoggerRaw(::rex::log::gpu());\n"
        "      nacho_logger && nacho_logger->should_log(spdlog::level::debug) &&\n"
        "      !regs.GetRegisterInfo(index)) {\n"
        '    REXGPU_DEBUG("GPU: Write to unknown register ({:04X} = {:08X})", index, value);\n'
        "  }\n",
        "NACHO_RENDERER_CPU: GetRegisterInfo",
    )

    vcp = sdk / "src/graphics/vulkan/command_processor.cpp"
    # Counter declarations + identical-bits helper. Guest ring values
    # are big-endian; register_file_ holds host values.
    replace_once(
        vcp,
        "void VulkanCommandProcessor::WriteRegister(uint32_t index, uint32_t value) {\n"
        "  CommandProcessor::WriteRegister(index, value);\n",
        "// NACHO_RENDERER_CPU: counters defined in command_processor.cpp.\n"
        'extern "C" std::atomic<unsigned long long> nacho_stat_draws;\n'
        'extern "C" std::atomic<unsigned long long> nacho_stat_const_written;\n'
        'extern "C" std::atomic<unsigned long long> nacho_stat_const_skipped;\n'
        "namespace {\n"
        "// True when every guest (big-endian) dword in base[0..count) already\n"
        "// equals the host value in regs[start..start+count): rewriting\n"
        "// identical constant bits cannot change any bound state.\n"
        "bool NachoConstantsUnchanged(const uint32_t* regs, uint32_t start,\n"
        "                             const uint32_t* base, uint32_t count,\n"
        "                             uint32_t* changed_dwords) {\n"
        "  uint32_t changed = 0;\n"
        "  for (uint32_t i = 0; i < count; ++i) {\n"
        "    if (__builtin_bswap32(base[i]) != regs[start + i]) {\n"
        "      ++changed;\n"
        "    }\n"
        "  }\n"
        "  if (changed_dwords) {\n"
        "    *changed_dwords = changed;\n"
        "  }\n"
        "  nacho_stat_const_written.fetch_add(changed, std::memory_order_relaxed);\n"
        "  nacho_stat_const_skipped.fetch_add(count - changed,\n"
        "                                     std::memory_order_relaxed);\n"
        "  return changed == 0;\n"
        "}\n"
        "}  // namespace\n"
        "\n"
        "void VulkanCommandProcessor::WriteRegister(uint32_t index, uint32_t value) {\n"
        "  const bool nacho_unchanged =\n"
        "      index < RegisterFile::kRegisterCount &&\n"
        "      register_file_->values[index] == value;\n"
        "  CommandProcessor::WriteRegister(index, value);\n"
        "  if (nacho_unchanged) {\n"
        "    nacho_stat_const_skipped.fetch_add(1, std::memory_order_relaxed);\n"
        "    return;\n"
        "  }\n",
        "NACHO_RENDERER_CPU: counters defined",
    )
    # Bulk float constants: skip buffer invalidation when identical.
    replace_once(
        vcp,
        "  if (start_index >= XE_GPU_REG_SHADER_CONSTANT_000_X &&\n"
        "      end_index <= XE_GPU_REG_SHADER_CONSTANT_511_W) {\n"
        "    memory::copy_and_swap(register_file_->values + start_index, base, num_registers);\n"
        "    if (frame_open_) {\n",
        "  if (start_index >= XE_GPU_REG_SHADER_CONSTANT_000_X &&\n"
        "      end_index <= XE_GPU_REG_SHADER_CONSTANT_511_W) {\n"
        "    const bool nacho_unchanged = NachoConstantsUnchanged(\n"
        "        register_file_->values, start_index, base, num_registers, nullptr);\n"
        "    memory::copy_and_swap(register_file_->values + start_index, base, num_registers);\n"
        "    if (frame_open_ && !nacho_unchanged) {\n",
        "nacho_unchanged = NachoConstantsUnchanged(\n        register_file_->values, start_index",
    )
    # Bulk bool/loop constants.
    replace_once(
        vcp,
        "  if (start_index >= XE_GPU_REG_SHADER_CONSTANT_BOOL_000_031 &&\n"
        "      end_index <= XE_GPU_REG_SHADER_CONSTANT_LOOP_31) {\n"
        "    memory::copy_and_swap(register_file_->values + start_index, base, num_registers);\n"
        "    current_constant_buffers_up_to_date_ &=\n"
        "        ~(UINT32_C(1) << SpirvShaderTranslator::kConstantBufferBoolLoop);\n"
        "    return;\n"
        "  }\n",
        "  if (start_index >= XE_GPU_REG_SHADER_CONSTANT_BOOL_000_031 &&\n"
        "      end_index <= XE_GPU_REG_SHADER_CONSTANT_LOOP_31) {\n"
        "    const bool nacho_unchanged = NachoConstantsUnchanged(\n"
        "        register_file_->values, start_index, base, num_registers, nullptr);\n"
        "    memory::copy_and_swap(register_file_->values + start_index, base, num_registers);\n"
        "    if (!nacho_unchanged) {\n"
        "      current_constant_buffers_up_to_date_ &=\n"
        "          ~(UINT32_C(1) << SpirvShaderTranslator::kConstantBufferBoolLoop);\n"
        "    }\n"
        "    return;\n"
        "  }\n",
        "kConstantBufferBoolLoop);\n    }\n    return;",
    )
    # Bulk fetch constants: invalidate only slots/dwords that changed.
    replace_once(
        vcp,
        "  if (start_index >= XE_GPU_REG_SHADER_CONSTANT_FETCH_00_0 &&\n"
        "      end_index <= XE_GPU_REG_SHADER_CONSTANT_FETCH_31_5) {\n"
        "    memory::copy_and_swap(register_file_->values + start_index, base, num_registers);\n"
        "    current_constant_buffers_up_to_date_ &=\n"
        "        ~(UINT32_C(1) << SpirvShaderTranslator::kConstantBufferFetch);\n"
        "    uint32_t first_fetch_dword = start_index - XE_GPU_REG_SHADER_CONSTANT_FETCH_00_0;\n"
        "    uint32_t last_fetch_dword = end_index - XE_GPU_REG_SHADER_CONSTANT_FETCH_00_0;\n"
        "    if (texture_cache_) {\n"
        "      texture_cache_->TextureFetchConstantsWritten(first_fetch_dword / 6, last_fetch_dword / 6);\n"
        "    }\n"
        "    InvalidateVertexBufferResidencyRange(first_fetch_dword / 2, last_fetch_dword / 2);\n"
        "    return;\n"
        "  }\n",
        "  if (start_index >= XE_GPU_REG_SHADER_CONSTANT_FETCH_00_0 &&\n"
        "      end_index <= XE_GPU_REG_SHADER_CONSTANT_FETCH_31_5) {\n"
        "    uint32_t first_fetch_dword = start_index - XE_GPU_REG_SHADER_CONSTANT_FETCH_00_0;\n"
        "    // NACHO_RENDERER_CPU: compare before the copy; only changed\n"
        "    // fetch slots lose their texture binding / vertex residency.\n"
        "    uint32_t nacho_changed_slots = 0;\n"
        "    uint32_t nacho_changed_dwords = 0;\n"
        "    for (uint32_t i = 0; i < num_registers; ++i) {\n"
        "      if (__builtin_bswap32(base[i]) != register_file_->values[start_index + i]) {\n"
        "        nacho_changed_slots |= UINT32_C(1) << ((first_fetch_dword + i) / 6);\n"
        "        ++nacho_changed_dwords;\n"
        "      }\n"
        "    }\n"
        "    nacho_stat_const_written.fetch_add(nacho_changed_dwords,\n"
        "                                       std::memory_order_relaxed);\n"
        "    nacho_stat_const_skipped.fetch_add(num_registers - nacho_changed_dwords,\n"
        "                                       std::memory_order_relaxed);\n"
        "    memory::copy_and_swap(register_file_->values + start_index, base, num_registers);\n"
        "    if (nacho_changed_dwords) {\n"
        "      current_constant_buffers_up_to_date_ &=\n"
        "          ~(UINT32_C(1) << SpirvShaderTranslator::kConstantBufferFetch);\n"
        "      for (uint32_t slot = 0; slot < 32; ++slot) {\n"
        "        if ((nacho_changed_slots >> slot) & 1) {\n"
        "          if (texture_cache_) {\n"
        "            texture_cache_->TextureFetchConstantWritten(slot);\n"
        "          }\n"
        "          InvalidateVertexBufferResidencyRange(slot * 3, slot * 3 + 2);\n"
        "        }\n"
        "      }\n"
        "    }\n"
        "    return;\n"
        "  }\n",
        "nacho_changed_slots",
    )
    # Draw counter for the perf summary.
    replace_once(
        vcp,
        "bool VulkanCommandProcessor::IssueDraw(xenos::PrimitiveType prim_type, uint32_t index_count,\n"
        "                                       IndexBufferInfo* index_buffer_info,\n"
        "                                       bool major_mode_explicit) {\n",
        "bool VulkanCommandProcessor::IssueDraw(xenos::PrimitiveType prim_type, uint32_t index_count,\n"
        "                                       IndexBufferInfo* index_buffer_info,\n"
        "                                       bool major_mode_explicit) {\n"
        "  nacho_stat_draws.fetch_add(1, std::memory_order_relaxed);  // NACHO_RENDERER_CPU\n",
        "nacho_stat_draws.fetch_add",
    )


def patch_input_driver_precompile(sdk: pathlib.Path) -> None:
    """Input crash guard, driver-fallback reason, shader precompile chain.

    Three device-proven problems (2026-12-16 logs):
    1. Abort in InputSystem::RefreshDevices from XamInputSetState
       (vibration). RefreshDevices mutates devices_/device_owners_
       with no lock while guest threads poll GetState concurrently --
       a data race on the vectors. Serialize the public entry points
       and turn the SDL driver's init asserts into NOT_CONNECTED.
    2. options said vulkan_driver=radv but the log only said "using
       system driver": the staged-path-empty case must name why.
    3. "0 stored pipelines to precompile" on every launch while the
       driver blob grew. The description/shader storage files are
       opened "a+b" and the header is fread without a seek; where the
       initial position is end-of-file (bionic append semantics) the
       header never reads, descriptions are treated as absent and
       the file is truncated back to a bare header each launch.
       Seek to 0 before reading, flush after each storage write so a
       kill/crash cannot lose buffered descriptions, and log the
       storage file size + descriptions read vs creations queued.
    """
    # --- 1. InputSystem serialization ---
    isys = sdk / "src/input/input_system.cpp"
    replace_once(
        isys,
        "namespace rex::input {\n",
        "namespace rex::input {\n"
        "\n"
        "// NACHO_INPUT_SAFETY: guest threads poll GetState while another\n"
        "// calls SetState (vibration); RefreshDevices mutates the device\n"
        "// vectors, so serialize every public entry point. One process-\n"
        "// wide lock is fine: input calls are short and infrequent\n"
        "// compared to frame work.\n"
        "namespace {\n"
        "std::mutex& NachoInputMutex() {\n"
        "  static std::mutex mutex;\n"
        "  return mutex;\n"
        "}\n"
        "}  // namespace\n",
        "NACHO_INPUT_SAFETY",
    )
    for signature in (
        "X_RESULT InputSystem::GetCapabilities(uint32_t user_index, uint32_t flags,\n"
        "                                      X_INPUT_CAPABILITIES* out_caps) {\n",
        "X_RESULT InputSystem::GetState(uint32_t user_index, X_INPUT_STATE* out_state) {\n",
        "X_RESULT InputSystem::SetState(uint32_t user_index, X_INPUT_VIBRATION* vibration) {\n",
        "X_RESULT InputSystem::GetKeystroke(uint32_t user_index, uint32_t flags,\n"
        "                                   X_INPUT_KEYSTROKE* out_keystroke) {\n",
    ):
        marker = "NACHO_INPUT_LOCK_" + signature.split("::")[1].split("(")[0]
        replace_once(
            isys,
            signature,
            signature
            + "  std::lock_guard<std::mutex> nacho_input_lock("
            + "NachoInputMutex());  // "
            + marker
            + "\n",
            marker,
        )
    replace_once(
        isys,
        "#include <algorithm>\n#include <cmath>\n",
        "#include <algorithm>\n#include <cmath>\n#include <mutex>\n",
        "#include <mutex>\n\n#include <rex/dbg.h>",
    )
    # SDL driver: init asserts -> NOT_CONNECTED, vibration null guard.
    sdl = sdk / "src/input/sdl/sdl_input_driver.cpp"
    text = sdl.read_text()
    if "NACHO_INPUT_SAFETY" not in text:
        text = text.replace(
            "  assert(sdl_events_initialized_ && SDL_Gamepad_initialized_);\n",
            "  if (!sdl_events_initialized_ || !SDL_Gamepad_initialized_) {\n"
            "    return X_ERROR_DEVICE_NOT_CONNECTED;  // NACHO_INPUT_SAFETY\n"
            "  }\n",
        )
        text = text.replace(
            "  return SDL_RumbleGamepad(controller->sdl, vibration->left_motor_speed,",
            "  if (!vibration) {\n"
            "    return X_ERROR_BAD_ARGUMENTS;  // NACHO_INPUT_SAFETY\n"
            "  }\n"
            "  return SDL_RumbleGamepad(controller->sdl, vibration->left_motor_speed,",
        )
        sdl.write_text(text)
        print(f"patched: {sdl}")
    else:
        print(f"already patched: {sdl}")

    # --- 2. Driver fallback reason ---
    vi = sdk / "src/ui/vulkan/vulkan_instance.cpp"
    replace_once(
        vi,
        '      REXLOG_INFO("NACHO_DRIVER: using system driver");\n',
        '      REXLOG_INFO(\n'
        '          "NACHO_DRIVER: using system driver (no custom driver staged: "\n'
        '          "option not radv or no .so found - see REV2_DRIVER line)");\n',
        "no custom driver staged",
    )

    # --- 3. Shader storage seek + flush + counts ---
    pc = sdk / "src/graphics/vulkan/pipeline_cache.cpp"
    replace_once(
        pc,
        "  if (fread(&pipeline_storage_file_header, sizeof(pipeline_storage_file_header), 1,\n"
        "            pipeline_storage_file_) &&\n",
        "  // NACHO_PRECOMPILE: \"a+b\" may start positioned at EOF (bionic);\n"
        "  // without this seek the header never reads and stored pipeline\n"
        "  // descriptions are truncated away on every launch.\n"
        "  rex::filesystem::Seek(pipeline_storage_file_, 0, SEEK_SET);\n"
        "  if (fread(&pipeline_storage_file_header, sizeof(pipeline_storage_file_header), 1,\n"
        "            pipeline_storage_file_) &&\n",
        "NACHO_PRECOMPILE: \"a+b\" may start",
    )
    replace_once(
        pc,
        "  if (fread(&shader_storage_file_header, sizeof(shader_storage_file_header), 1,\n"
        "            shader_storage_file_) &&\n",
        "  rex::filesystem::Seek(shader_storage_file_, 0, SEEK_SET);  // NACHO_PRECOMPILE\n"
        "  if (fread(&shader_storage_file_header, sizeof(shader_storage_file_header), 1,\n"
        "            shader_storage_file_) &&\n",
        "Seek(shader_storage_file_, 0, SEEK_SET);  // NACHO_PRECOMPILE",
    )
    replace_once(
        pc,
        '      "NACHO_VK_PIPELINE_CACHE: {} stored pipelines to precompile",\n'
        "      pipeline_creations.size());\n",
        '      "NACHO_VK_PIPELINE_CACHE: {} stored pipelines to precompile "\n'
        '      "({} descriptions read from {})",\n'
        "      pipeline_creations.size(), pipeline_stored_descriptions.size(),\n"
        "      rex::path_to_utf8(pipeline_storage_file_path));\n",
        "descriptions read from",
    )
    # Flush after each storage write: descriptions must survive a
    # recents kill / crash, not just a clean shutdown. The writer is
    # a dedicated thread; fflush cost is off the frame path.
    replace_once(
        pc,
        "    if (write_pipeline) {\n"
        "      assert_not_null(pipeline_storage_file_);\n"
        "      fwrite(&pipeline_description, sizeof(pipeline_description), 1, pipeline_storage_file_);\n"
        "    }\n",
        "    if (write_pipeline) {\n"
        "      assert_not_null(pipeline_storage_file_);\n"
        "      fwrite(&pipeline_description, sizeof(pipeline_description), 1, pipeline_storage_file_);\n"
        "      fflush(pipeline_storage_file_);  // NACHO_PRECOMPILE\n"
        "    }\n"
        "    if (shader) {\n"
        "      fflush(shader_storage_file_);  // NACHO_PRECOMPILE\n"
        "    }\n",
        "fflush(pipeline_storage_file_);  // NACHO_PRECOMPILE",
    )


def fix_generated_gotos(root: pathlib.Path) -> None:
    """Turn cross-function gotos in generated code into real tail calls.

    Registering every pointer-called address splits some original
    functions at loop heads. The codegen then emits `goto loc_<addr>`
    in the parent even though that label now lives in the split-off
    function, which does not compile. The target is a registered
    function, so a tail call preserves the semantics -- but only a
    *guaranteed* one: plain `sub_X(ctx, base); return;` is an ordinary
    C++ call, and when the split point is a loop head every iteration
    pushes another host frame until the guest thread's host stack
    overflows (runs #36/#37 died silently ~2.2 s in, no crash file:
    the fault handler itself had no stack left). [[clang::musttail]]
    makes the compiler guarantee the sibling call or refuse to build.
    All generated functions share the exact signature
    void(PPCContext&, uint8_t*), which musttail requires.

    The previous version of this fix also had a semantic bug: a
    conditional goto became `if (cond) sub_X(ctx, base); return;`,
    which returns unconditionally and truncates the function when the
    branch is not taken. Conditional sites are braced now.

    Unresolved jump/branch sites get the same treatment via
    REX_TAIL_CALL_INDIRECT_FUNC (injected into rev2_pch.h below).
    Unresolved *call* sites are different: the guest expects to come
    back through LR, so those become a plain indirect call with no
    return, letting execution continue after the call site.
    """
    import re

    gen = root / "generated/default"
    if not gen.is_dir():
        print(f"no generated code at {gen}, skipping goto fix")
        return

    # Inject the tail-call indirect dispatch macro into the PCH.
    pch = gen / "rev2_pch.h"
    if pch.is_file():
        pch_text = pch.read_text()
        if "REX_TAIL_CALL_INDIRECT_FUNC" not in pch_text:
            pch_text += """
// NACHO_TAIL_CALL: like REX_CALL_INDIRECT_FUNC, but as a guaranteed
// tail call for branch/jump sites whose target was split into its own
// registered function. Plain call+return would grow the host stack on
// every loop iteration through such a site.
#define REX_TAIL_CALL_INDIRECT_FUNC(x)                                     \
  do {                                                                     \
    uint32_t rex_tail_target_ = (uint32_t)(x);                             \
    PPCFunc* rex_tail_func_ = nullptr;                                     \
    if ((uint32_t)(rex_tail_target_ - REX_CODE_BASE) <                     \
        REX_CODE_SIZE + REX_THUNK_RESERVE_SIZE) [[likely]] {               \
      rex_tail_func_ = REX_LOOKUP_FUNC(base, rex_tail_target_);            \
    }                                                                      \
    if (!rex_tail_func_) [[unlikely]] {                                    \
      ctx.last_indirect_target = rex_tail_target_;                         \
      rex_tail_func_ =                                                     \
          rex::runtime::ResolveIndirectFunction(rex_tail_target_);         \
    }                                                                      \
    [[clang::musttail]] return rex_tail_func_(ctx, base);                  \
  } while (0)
"""
            pch.write_text(pch_text)
            print("injected REX_TAIL_CALL_INDIRECT_FUNC into rev2_pch.h")
        if "NACHO_DB16CYC_YIELD" not in pch_text:
            # std::this_thread::yield() for db16cyc sites (below).
            pch_text = pch.read_text()
            pch_text += "\n#include <thread>  // NACHO_DB16CYC_YIELD\n"
            pch.write_text(pch_text)
            print("injected <thread> into rev2_pch.h")

    # Sorted guest function starts, for fallthrough repair below.
    import bisect
    import json

    func_starts = []
    # Name -> guest address for non-sub_* functions (xstart!): the
    # fallthrough repair below originally only matched sub_<addr>
    # names, so the entrypoint xstart (split at 0x837A1CB4 by a
    # manifest size boundary) fell off its end and returned --
    # guest exited in ~1 s with "Execution complete" and no file
    # opened (first S24 FE test, 2026-12-16). Parse the mapping
    # table the codegen emitted.
    name_to_addr = {}
    init_cpp = gen / "rev2_init.cpp"
    if init_cpp.is_file():
        for m in re.finditer(r"\{\s*(0x[0-9A-Fa-f]+),\s*(\w+)\s*\}",
                             init_cpp.read_text()):
            name_to_addr[m.group(2)] = int(m.group(1), 16)
    partition = gen / "codegen.partition.json"
    if partition.is_file():
        try:
            assignments = json.loads(partition.read_text())["assignments"]
            func_starts = sorted(int(k, 16) for k in assignments)
        except Exception as exc:  # noqa: BLE001 - diagnostic only
            print(f"could not parse {partition}: {exc}")

    fixed = 0
    db16cyc_fixed = 0
    for path in sorted(gen.glob("rev2_recomp.*.cpp")):
        text = path.read_text()
        # db16cyc is the Xenon spin/delay hint; codegen drops it, so
        # guest delay loops burn a host core at full speed. Yield
        # instead (CrownPark fork measured -26% total CPU in a title
        # whose frame-sync poll spun on it). 17 sites in Trials HD.
        if "\t// db16cyc \n" in text:
            db16cyc_fixed += text.count("\t// db16cyc \n")
            text = text.replace(
                "\t// db16cyc \n",
                "\tstd::this_thread::yield();  // db16cyc NACHO_DB16CYC_YIELD\n",
            )
            path.write_text(text)
        starts = [m.start() for m in re.finditer(r"DEFINE_REX_FUNC\(\w+\) \{", text)]
        if not starts:
            continue
        starts.append(len(text))
        out = [text[: starts[0]]]
        changed = False
        decls = []
        for i in range(len(starts) - 1):
            body = text[starts[i] : starts[i + 1]]
            labels = set(re.findall(r"^\s*(loc_[0-9A-Fa-f]+):", body, re.M))

            def repl(m: "re.Match[str]") -> str:
                nonlocal changed, fixed
                label = m.group(1)
                if label in labels:
                    return m.group(0)
                changed = True
                fixed += 1
                decls.append(f"DECLARE_REX_FUNC(sub_{label[4:]});")
                return f"[[clang::musttail]] return sub_{label[4:]}(ctx, base);"

            body = re.sub(r"goto (loc_[0-9A-Fa-f]+);", repl, body)

            # Unresolved jump/branch sites: tail dispatch. Unresolved
            # call sites: plain dispatch, execution continues after.
            def jump_repl(m: "re.Match[str]") -> str:
                nonlocal changed, fixed
                changed = True
                fixed += 1
                return f"REX_TAIL_CALL_INDIRECT_FUNC({m.group(1)});"

            def call_repl(m: "re.Match[str]") -> str:
                nonlocal changed, fixed
                changed = True
                fixed += 1
                return f"REX_CALL_INDIRECT_FUNC({m.group(1)});"

            body = re.sub(
                r'REX_FATAL\("Jump target (0x[0-9A-F]+) unresolved at bctr 0x[0-9A-F]+"\)\s*;',
                jump_repl, body)
            body = re.sub(
                r'REX_FATAL\("Unresolved branch from 0x[0-9A-F]+ to (0x[0-9A-F]+)"\)\s*;',
                jump_repl, body)
            body = re.sub(
                r'REX_FATAL\("Unresolved call from 0x[0-9A-F]+ to (0x[0-9A-F]+)"\)\s*;',
                call_repl, body)

            # CTR branches (bdz/bdnz/bdzf) crossing a split cut:
            # codegen emits a plain return with the target only in a
            # comment -- wrong semantics when taken (Rev2 final tree:
            # 47 sites, 44 unique targets, all registered). The CTR
            # decrement already happened before the condition, so a
            # tail dispatch to the commented target is exact.
            def ctr_branch_repl(m: "re.Match[str]") -> str:
                nonlocal changed, fixed
                changed = True
                fixed += 1
                return (f"{{ REX_TAIL_CALL_INDIRECT_FUNC({m.group(1)}); }}"
                        f"  // NACHO_CTR_BRANCH was outside-function return")

            body = re.sub(
                r"\{ /\* branch to (0x[0-9A-Fa-f]+) outside function \*/"
                r" return; \}",
                ctr_branch_repl, body)

            # Upgrade sites written by the previous version of this fix
            # (already-patched generated trees): plain call+return and
            # the unbraced conditional form.
            def upgrade_sub(m: "re.Match[str]") -> str:
                nonlocal changed, fixed
                changed = True
                fixed += 1
                return f"[[clang::musttail]] return {m.group(1)}(ctx, base);"

            body = re.sub(r"(?<!musttail\]\] return )(sub_[0-9A-Fa-f]+)\(ctx, base\); return;",
                          upgrade_sub, body)
            # Every generated tail branch is `callee(ctx, base); return;`
            # (usually split across lines): switch cases, shared
            # epilogues (__restgprlr_*), retry loops. As plain calls
            # they nest host frames; a retry loop through such sites
            # (sub_826E1184 -> sub_826E11B0 -> switch -> sub_826E1184)
            # grows the host stack without bound. musttail makes each
            # one a sibling call. Semantics are unchanged: the guest
            # branch does not return to this site either.
            body = re.sub(
                r"(?<!musttail\]\] return )(\w+)\(ctx, base\);\n(\t*)return;",
                lambda m: (upgrade_sub(m) if not m.group(1).startswith("REX_")
                           else m.group(0)),
                body)
            def upgrade_indirect(m: "re.Match[str]") -> str:
                nonlocal changed, fixed
                changed = True
                fixed += 1
                return f"REX_TAIL_CALL_INDIRECT_FUNC({m.group(1)});"

            body = re.sub(
                r"REX_CALL_INDIRECT_FUNC\((0x[0-9A-F]+)\); return;",
                upgrade_indirect, body)

            # Switch defaults: codegen emits __builtin_trap() for jump
            # table entries it did not turn into cases (e.g. targets
            # that are separate registered functions; Trials HD had
            # 184 such sites, the Rev2 scan tree has 661 __builtin_trap
            # in total). On arm64 that trap is a brk -> SIGTRAP,
            # which nobody handles: the process dies instantly with no
            # crash dump. The guest instruction is bctr and the CTR
            # already holds the exact table target, so dispatch it as
            # a tail call. Which CTR: with ctr_as_local (Trials HD,
            # from the PC recomp config) codegen keeps CTR in a C++
            # local named `ctr` and ctx.ctr is never synced -- it
            # holds 0 or a stale value, and dispatching it sent the
            # shader compiler's token switch (sub_8238EA80, cases
            # 11-13) to target 0x0/0xBF00 on device. Without
            # ctr_as_local (Doritos) there is no local and ctx.ctr
            # is the real one. The Rev2 manifest does NOT use
            # ctr_as_local (nor xer/cr_as_local), and the scan tree
            # confirms it: generated code writes ctx.ctr.u64 and no
            # function declares a `ctr` local, so every Rev2 switch
            # site must dispatch ctx.ctr.u32. Keep the per-function
            # pick anyway (it is what makes the patch safe if the
            # final manifest ever flips the option), and repair
            # sites an earlier version of this fix already wrote,
            # in either direction.
            ctr_expr = "ctr.u32" if "PPCRegister ctr{};" in body else "ctx.ctr.u32"

            def switch_trap_repl(m: "re.Match[str]") -> str:
                nonlocal changed, fixed
                changed = True
                fixed += 1
                return f"REX_TAIL_CALL_INDIRECT_FUNC({ctr_expr});"

            body = re.sub(
                r"__builtin_trap\(\); // Switch case out of range",
                switch_trap_repl, body)
            wrong_expr = "ctx.ctr.u32" if ctr_expr == "ctr.u32" else "ctr.u32"
            wrong_site = f"REX_TAIL_CALL_INDIRECT_FUNC({wrong_expr});"
            if wrong_site in body:
                fixed += body.count(wrong_site)
                body = body.replace(
                    wrong_site,
                    f"REX_TAIL_CALL_INDIRECT_FUNC({ctr_expr});")
                changed = True

            # Generic fallthrough repair: generated functions can
            # simply fall off the end because codegen split the
            # original function at the next registered address and
            # dropped the guest fallthrough (shared epilogues are the
            # common case; returning instead leaks guest stack per
            # call and corrupts the caller). If the body
            # does not end in a return/tail call, execution reaching
            # the end must continue at the next guest function start,
            # exactly as the guest would fall through.
            name_m = re.match(r"DEFINE_REX_FUNC\((\w+)\) \{", body)
            if name_m and func_starts and "NACHO_FALLTHROUGH" not in body:
                fname = name_m.group(1)
                if fname.startswith("sub_"):
                    addr = int(fname[4:], 16)
                else:
                    addr = name_to_addr.get(fname)
                if addr is None:
                    addr = -1
                nxt = (bisect.bisect_right(func_starts, addr)
                       if addr >= 0 else len(func_starts))
                close = body.find("\n}\n")
                if nxt < len(func_starts) and close > 0:
                    inner = body[:close].rstrip()
                    last = inner.splitlines()[-1].strip() if inner else ""
                    if not (last.startswith("return")
                            or "musttail" in last
                            or last.startswith("REX_TAIL_CALL_INDIRECT_FUNC")):
                        tail = ("\t// NACHO_FALLTHROUGH: guest falls "
                                "through to the next split piece.\n"
                                f"\tREX_TAIL_CALL_INDIRECT_FUNC("
                                f"0x{func_starts[nxt]:08X});\n")
                        body = body[:close] + "\n" + tail + body[close:]
                        changed = True
                        fixed += 1

            # Conditional forms need braces so the return/tail call is
            # part of the branch, not an unconditional exit.
            body = re.sub(
                r"(if \([^)]*\) )\[\[clang::musttail\]\] return (sub_[0-9A-Fa-f]+\(ctx, base\);)",
                r"\1{ [[clang::musttail]] return \2 }", body)
            body = re.sub(
                r"(if \([^)]*\) )REX_TAIL_CALL_INDIRECT_FUNC\((0x[0-9A-F]+)\);",
                r"\1{ REX_TAIL_CALL_INDIRECT_FUNC(\2); }", body)
            body = re.sub(
                r"(if \([^)]*\) \{ )REX_TAIL_CALL_INDIRECT_FUNC\((0x[0-9A-F]+)\); return; \}",
                r"\1REX_TAIL_CALL_INDIRECT_FUNC(\2); }", body)
            out.append(body)
        if changed:
            header = "\n".join(sorted(set(decls))) + "\n"
            path.write_text(out[0] + header + "".join(out[1:]))
            print(f"fixed cross-function gotos in {path.name}")
    print(f"cross-function goto fix: {fixed} replaced")
    print(f"db16cyc yield fix: {db16cyc_fixed} replaced")

    # rev2_register.cpp is one function with 152k SetFunction calls;
    # clang is pathological on it at every opt level with -g (O3 >33
    # min, O0+debug also minutes). Split into chunk helpers of 8000
    # calls; semantics identical, compiles in seconds. Idempotent via
    # the marker.
    reg = gen / "rev2_register.cpp"
    if reg.is_file():
        text = reg.read_text()
        if "NACHO_REGISTER_SPLIT" not in text:
            lines = text.splitlines(keepends=True)
            calls = [ln for ln in lines if "registrar->SetFunction(" in ln]
            head = [ln for ln in lines
                    if "registrar->SetFunction(" not in ln
                    and "rev2_RegisterFunctions" not in ln
                    and ln.strip() not in ("{", "}")]
            if len(calls) > 16000:
                chunks = [calls[i:i + 8000]
                          for i in range(0, len(calls), 8000)]
                out = ["// NACHO_REGISTER_SPLIT\n"]
                out.extend(head)
                for idx, chunk in enumerate(chunks):
                    out.append(
                        "static void rev2_RegisterChunk%d("
                        "rex::runtime::IModuleRegistrar* registrar) {\n"
                        % idx)
                    out.extend(chunk)
                    out.append("}\n")
                out.append(
                    "void rev2_RegisterFunctions("
                    "rex::runtime::IModuleRegistrar* registrar) {\n")
                for idx in range(len(chunks)):
                    out.append(f"  rev2_RegisterChunk{idx}(registrar);\n")
                out.append("}\n")
                reg.write_text("".join(out))
                print(f"split rev2_register.cpp into {len(chunks)} chunks")


def patch_host_stack(sdk: pathlib.Path) -> None:
    """Bigger host stack for guest threads + sigaltstack per thread.

    The recompiled guest mirrors its call depth on the host stack, and
    split loop heads turn iterations into nested host calls wherever a
    tail call is not guaranteed. 16 MiB proved too small (silent death
    ~2.2 s into loading, runs #36/#37); 64 MiB of virtual stack per
    guest thread is cheap. The sigaltstack ensures the fault handler
    can still run (and write the crash dump) if a stack ever does run
    out, instead of faulting inside the handler and dying silently.
    """
    xthread = sdk / "src/system/xthread.cpp"
    text = xthread.read_text()
    if "NACHO_HOST_STACK" not in text:
        if text.count("params.stack_size = 16_MiB;") != 2:
            raise SystemExit(f"patch anchor not found in {xthread}: stack_size")
        text = text.replace(
            "params.stack_size = 16_MiB;",
            "params.stack_size = 64_MiB;  // NACHO_HOST_STACK (was 16_MiB)")
        xthread.write_text(text)
        print(f"patched: {xthread}")

    threading = sdk / "src/core/threading_posix.cpp"
    text = threading.read_text()
    if "NACHO_SIGALTSTACK" not in text:
        anchor = "void* PosixCondition<Thread>::ThreadStartRoutine(void* parameter) {\n"
        if anchor not in text:
            raise SystemExit(f"patch anchor not found in {threading}: ThreadStartRoutine")
        if "#include <cstdlib>" not in text:
            text = text.replace("#include <signal.h>\n",
                                "#include <signal.h>\n#include <cstdlib>\n", 1)
        text = text.replace(anchor, anchor + """  // NACHO_SIGALTSTACK: give the fault handler its own stack so a
  // host stack overflow still produces a crash dump instead of a
  // silent double fault. Intentionally leaked per thread.
  {
    stack_t alt{};
    alt.ss_size = 64 * 1024;
    alt.ss_sp = std::malloc(alt.ss_size);
    if (alt.ss_sp) {
      sigaltstack(&alt, nullptr);
    }
  }
""", 1)
        threading.write_text(text)
        print(f"patched: {threading}")

    handler = sdk / "src/core/exception_handler_posix.cpp"
    text = handler.read_text()
    if "SA_ONSTACK" not in text:
        old = "signal_handler.sa_flags = SA_SIGINFO;"
        if old not in text:
            raise SystemExit(f"patch anchor not found in {handler}: sa_flags")
        text = text.replace(old, "signal_handler.sa_flags = SA_SIGINFO | SA_ONSTACK;  // NACHO_SIGALTSTACK", 1)
        handler.write_text(text)
        print(f"patched: {handler}")


def patch_exception_handler(sdk: pathlib.Path) -> None:
    path = sdk / "src/core/exception_handler_posix.cpp"
    text = path.read_text()
    if "NACHO_CRASH_DUMP" in text:
        print(f"already patched: {path}")
        return
    anchor = "#include <signal.h>\n"
    if anchor not in text:
        raise SystemExit(f"patch anchor not found in {path}: includes")
    text = text.replace(anchor, anchor + "#include <fcntl.h>\n#include <unistd.h>\n#include <cstdio>\n#include <cstdlib>\n#include <unwind.h>\n", 1)
    old = """      return;
    }
  }
}

void ExceptionHandler::Install"""
    new = """      return;
    }
  }
  // NACHO_CRASH_DUMP: no handler claimed this fault. Record it where a
  // phone-only test can read it, then abort instead of re-executing the
  // faulting instruction forever.
  {
    int fd = ::open("/sdcard/Revelations2/rev2-crash.txt",
                    O_WRONLY | O_CREAT | O_APPEND, 0644);
    if (fd >= 0) {
      char buf[256];
      int n = std::snprintf(
          buf, sizeof(buf),
          "\\n=== unhandled fault signal %d addr %p pc 0x%llx ===\\n",
          signal_number, signal_info ? signal_info->si_addr : nullptr,
          (unsigned long long)ex.pc());
      if (n > 0) {
        ssize_t unused = ::write(fd, buf, (size_t)n);
        (void)unused;
      }
      struct NachoTrace { int fd; int depth; };
      NachoTrace trace{fd, 0};
      _Unwind_Backtrace(
          [](_Unwind_Context* ctx, void* arg) -> _Unwind_Reason_Code {
            auto* t = static_cast<NachoTrace*>(arg);
            char line[64];
            int m = std::snprintf(line, sizeof(line), "  #%02d 0x%llx\\n",
                                  t->depth++,
                                  (unsigned long long)_Unwind_GetIP(ctx));
            if (m > 0) {
              ssize_t unused = ::write(t->fd, line, (size_t)m);
              (void)unused;
            }
            return t->depth > 40 ? _URC_END_OF_STACK : _URC_NO_REASON;
          },
          &trace);
      ::fsync(fd);
      ::close(fd);
    }
  }
  std::abort();
}

void ExceptionHandler::Install"""
    if old not in text:
        raise SystemExit(f"patch anchor not found in {path}: unhandled path")
    text = text.replace(old, new, 1)
    path.write_text(text)
    print(f"patched: {path}")


def patch_present_pacing(sdk: pathlib.Path) -> None:
    """Frame pacing (FPS cap), present counter and frame generation.

    Run #42 diagnosis: with MAILBOX and no cap the menu presented at
    145-270 fps, cooking the phone before gameplay even started, and
    gameplay then throttled to 12-25 fps. This patch adds, in
    Presenter::PaintAndPresent (the single funnel for guest presents):

      - `nacho_fps_cap` (atomic int, default 30, 0 = unlimited): the
        present thread sleeps until the next frame deadline before
        presenting, back-pressuring the guest instead of spinning.
        main.cpp sets it from rev2-options.txt via dlsym.
      - `nacho_present_count`: every presented frame (overlay + log).
      - `nacho_frame_gen` (1 = off, 2 = 2x): after a real frame, one
        duplicate present of the same guest output is inserted half an
        interval later (duplication pacing). This is NOT interpolation:
        there are no motion vectors and no previous-frame blend in this
        present path, so the generated frame is identical to the real
        one. It only evens out present cadence on high-refresh panels;
        `nacho_generated_count` keeps the log honest about real fps.
      - NACHO_FRAME_STATS: real-frame interval histogram
        (`nacho_frame_hist`, buckets <=17/20/25/33/50/100/>100 ms),
        sum and max, so the 10 s perf summary can report p50/p95/p99
        and hitch counts instead of only an average that hides drops
        (run #45: near 60 fps with falls to 40/35/30).
      - Hybrid pacing: sleep_until alone overshoots on Android, so the
        last ~1 ms is a yield-spin to the absolute deadline.

    Optional performance feature, so a moved anchor only warns instead
    of failing the build (the game then runs uncapped, as before).
    """
    presenter = sdk / "src/ui/presenter.cpp"
    if not presenter.is_file():
        print(f"warning: {presenter} not found, present pacing skipped")
        return
    text = presenter.read_text()
    if "NACHO_PACING" in text:
        print(f"already patched: {presenter}")
        return
    anchor = "  PaintResult result = PaintAndPresentImpl(execute_ui_drawers);\n"
    if anchor not in text or "#include <atomic>" not in text:
        print(f"warning: present anchor moved in {presenter}, pacing skipped")
        return

    globals_cpp = r"""
// NACHO_PACING: FPS cap + frame generation + present counters, set by
// main.cpp from rev2-options.txt via dlsym. See tools/patch_rexglue.py.
extern "C" std::atomic<unsigned long long> nacho_present_count{0};
extern "C" std::atomic<unsigned long long> nacho_generated_count{0};
extern "C" std::atomic<int> nacho_fps_cap{30};  // Rev2: original 360 target
extern "C" std::atomic<int> nacho_frame_gen{1};
// NACHO_FRAME_STATS: real-frame interval distribution for the perf log.
extern "C" std::atomic<unsigned long long> nacho_frame_hist[7]{};
extern "C" std::atomic<unsigned long long> nacho_frame_sum_ns{0};
extern "C" std::atomic<unsigned long long> nacho_frame_max_ns{0};
namespace {
std::mutex nacho_pacing_mutex;
std::chrono::steady_clock::time_point nacho_next_deadline{};
// Sleep until the next guest-frame deadline for the configured cap.
// Returns the frame interval (zero when uncapped). Deadlines that fall
// far behind (loading hitch, pause) reset instead of bursting to catch
// up, which would just re-cook the phone. Hybrid wait: sleep_until
// overshoots by ~1 ms or more on Android, which turns a 60 fps cap
// into an uneven 60/50/40 cadence, so only sleep to 1 ms before the
// absolute deadline and yield-spin the rest (bounded, ~1 ms).
std::chrono::steady_clock::duration NachoPaceGuestFrame() {
  const int cap = nacho_fps_cap.load(std::memory_order_relaxed);
  if (cap <= 0) {
    return std::chrono::steady_clock::duration::zero();
  }
  const auto interval =
      std::chrono::duration_cast<std::chrono::steady_clock::duration>(
          std::chrono::duration<double>(1.0 / cap));
  std::lock_guard<std::mutex> lock(nacho_pacing_mutex);
  const auto now = std::chrono::steady_clock::now();
  if (nacho_next_deadline < now - interval) {
    nacho_next_deadline = now;
  }
  if (nacho_next_deadline > now) {
    const auto spin_from =
        nacho_next_deadline - std::chrono::milliseconds(1);
    if (spin_from > now) {
      std::this_thread::sleep_until(spin_from);
    }
    while (std::chrono::steady_clock::now() < nacho_next_deadline) {
      std::this_thread::yield();
    }
  }
  nacho_next_deadline += interval;
  return interval;
}
// Record one real (non-generated) frame interval. Intervals over 2 s
// are pauses/loading screens, not hitches, and are skipped.
void NachoRecordFrame() {
  static std::atomic<long long> last_ns{0};
  const long long now_ns =
      std::chrono::duration_cast<std::chrono::nanoseconds>(
          std::chrono::steady_clock::now().time_since_epoch())
          .count();
  const long long prev_ns = last_ns.exchange(now_ns);
  if (prev_ns <= 0) {
    return;
  }
  const unsigned long long delta_ns =
      static_cast<unsigned long long>(now_ns - prev_ns);
  if (delta_ns > 2000000000ULL) {
    return;
  }
  const unsigned long long delta_ms = delta_ns / 1000000ULL;
  const int bucket = delta_ms <= 17 ? 0
                     : delta_ms <= 20 ? 1
                     : delta_ms <= 25 ? 2
                     : delta_ms <= 33 ? 3
                     : delta_ms <= 50 ? 4
                     : delta_ms <= 100 ? 5
                                       : 6;
  nacho_frame_hist[bucket].fetch_add(1, std::memory_order_relaxed);
  nacho_frame_sum_ns.fetch_add(delta_ns, std::memory_order_relaxed);
  unsigned long long max_ns =
      nacho_frame_max_ns.load(std::memory_order_relaxed);
  while (delta_ns > max_ns &&
         !nacho_frame_max_ns.compare_exchange_weak(
             max_ns, delta_ns, std::memory_order_relaxed)) {
  }
}
}  // namespace
"""
    if "nacho_present_count" in text:
        # Upgrade the run #40 counter-only patch in place.
        old_decl = ("// NACHO_FPS: frames presented, read by the Android FPS overlay.\n"
                    'extern "C" std::atomic<unsigned long long> nacho_present_count{0};\n')
        if old_decl not in text:
            print(f"warning: old counter decl moved in {presenter}, pacing skipped")
            return
        text = text.replace(old_decl, globals_cpp.lstrip("\n"), 1)
        old_count = (anchor
                     + "  if (result == PaintResult::kPresented ||\n"
                     + "      result == PaintResult::kPresentedSuboptimal) {\n"
                     + "    nacho_present_count.fetch_add(1, std::memory_order_relaxed);\n"
                     + "  }\n")
        if old_count not in text:
            print(f"warning: old counter block moved in {presenter}, pacing skipped")
            return
        text = text.replace(old_count, anchor, 1)
    else:
        text = text.replace("#include <atomic>\n",
                            "#include <atomic>\n" + globals_cpp, 1)
    for include in ("<chrono>", "<mutex>", "<thread>"):
        if f"#include {include}" not in text:
            text = text.replace("#include <atomic>\n",
                                f"#include <atomic>\n#include {include}\n", 1)

    paced = (
        "  const auto nacho_interval = NachoPaceGuestFrame();  // NACHO_PACING\n"
        + anchor
        + "  if (result == PaintResult::kPresented ||\n"
        + "      result == PaintResult::kPresentedSuboptimal) {\n"
        + "    nacho_present_count.fetch_add(1, std::memory_order_relaxed);\n"
        + "    NachoRecordFrame();  // NACHO_FRAME_STATS\n"
        + "    // NACHO_PACING frame generation 2x: duplicate present of the\n"
        + "    // same guest output half an interval later. Duplication\n"
        + "    // pacing only - no motion vectors, no blend (see patch).\n"
        + "    static std::atomic<long long> nacho_last_present_ns{0};\n"
        + "    const long long nacho_now_ns =\n"
        + "        std::chrono::duration_cast<std::chrono::nanoseconds>(\n"
        + "            std::chrono::steady_clock::now().time_since_epoch())\n"
        + "            .count();\n"
        + "    const long long nacho_since_last_ns = nacho_now_ns -\n"
        + "        nacho_last_present_ns.exchange(nacho_now_ns);\n"
        + "    if (nacho_frame_gen.load(std::memory_order_relaxed) >= 2 && nacho_since_last_ns > 0 &&\n"
        + "        nacho_since_last_ns < std::chrono::duration_cast<\n"
        + "            std::chrono::nanoseconds>(nacho_interval * 3 / 2)\n"
        + "                .count() &&\n"
        + "        nacho_interval.count() > 0) {\n"
        + "      std::this_thread::sleep_for(nacho_interval / 2);\n"
        + "      const PaintResult nacho_dup =\n"
        + "          PaintAndPresentImpl(execute_ui_drawers);\n"
        + "      if (nacho_dup == PaintResult::kPresented ||\n"
        + "          nacho_dup == PaintResult::kPresentedSuboptimal) {\n"
        + "        nacho_present_count.fetch_add(1, std::memory_order_relaxed);\n"
        + "        nacho_generated_count.fetch_add(1, std::memory_order_relaxed);\n"
        + "      }\n"
        + "    }\n"
        + "  }\n")
    text = text.replace(anchor, paced, 1)
    presenter.write_text(text)
    print(f"patched: {presenter}")



def patch_vulkan_pipeline_cache(sdk: pathlib.Path) -> None:
    """Persist the Vulkan driver pipeline cache across launches.

    The SDK stores shader/pipeline *descriptions* (store_shaders) and
    re-creates every pipeline at startup, but passes VK_NULL_HANDLE as
    the VkPipelineCache, so the driver recompiles each pipeline from
    SPIR-V on every launch (the slow-motion intro / first-appearance
    stutter). This patch:
      - loads the four vk*PipelineCache entry points (core Vulkan 1.0,
        missing from the SDK function table);
      - gives each pipeline-creation thread its own VkPipelineCache
        seeded from <cache_root>/vk_pipeline_cache.bin (a single shared
        cache would need external synchronization around
        vkCreateGraphicsPipelines, serializing the async creation
        threads);
      - merges and saves the blob back in ShutdownShaderStorage, which
        runs both on shutdown and before a storage switch;
      - ALSO dumps each creation thread's own cache periodically
        (every 20 creations or 30 s) to vk_pipeline_cache.bin.thread<N>:
        the professor kills the app from recents, so the shutdown save
        often never runs and every launch recompiled from scratch
        (seed 0 bytes in the run #44 log). A thread dumping only its
        own cache needs no extra synchronization (it is the only user
        of that cache); at startup the per-thread blobs are merged
        into each new thread cache. This kills first-appearance
        pipeline hitches from the second launch on.
    A stale blob (driver update) falls back to an empty cache.
    """
    marker = "NACHO_VK_PIPELINE_CACHE"

    inc = sdk / "include/rex/ui/vulkan/functions/device_1_0.inc"
    text = inc.read_text()
    if "vkCreatePipelineCache" not in text:
        anchor = "XE_UI_VULKAN_FUNCTION(vkCreatePipelineLayout)\n"
        if anchor not in text:
            raise SystemExit(f"patch anchor not found in {inc}: vkCreatePipelineLayout")
        text = text.replace(
            anchor,
            anchor
            + "XE_UI_VULKAN_FUNCTION(vkCreatePipelineCache)  // NACHO_VK_PIPELINE_CACHE\n"
            + "XE_UI_VULKAN_FUNCTION(vkDestroyPipelineCache)\n"
            + "XE_UI_VULKAN_FUNCTION(vkGetPipelineCacheData)\n"
            + "XE_UI_VULKAN_FUNCTION(vkMergePipelineCaches)\n",
            1,
        )
        inc.write_text(text)
        print(f"patched: {inc}")
    else:
        print(f"already patched: {inc}")

    header = sdk / "include/rex/graphics/vulkan/pipeline_cache.h"
    text = header.read_text()
    if marker not in text:
        anchor = "  std::filesystem::path shader_storage_cache_root_;\n"
        if anchor not in text:
            raise SystemExit(f"patch anchor not found in {header}: shader_storage_cache_root_")
        text = text.replace(
            anchor,
            anchor
            + "\n"
            + "  // NACHO_VK_PIPELINE_CACHE: persistent driver pipeline cache,\n"
            + "  // one VkPipelineCache per creation thread (see patch script).\n"
            + "  VkPipelineCache NachoThreadPipelineCache(\n"
            + "      const ui::vulkan::VulkanDevice* vulkan_device);\n"
            + "  void NachoMaybeSaveThreadCache(\n"
            + "      const ui::vulkan::VulkanDevice* vulkan_device,\n"
            + "      VkPipelineCache cache);\n"
            + "  void NachoSaveAndDestroyPipelineCaches();\n"
            + "  std::mutex nacho_vk_cache_lock_;\n"
            + "  std::vector<VkPipelineCache> nacho_vk_caches_;\n"
            + "  std::vector<uint8_t> nacho_vk_cache_seed_;\n"
            + "  std::vector<std::vector<uint8_t>> nacho_vk_cache_extra_seeds_;\n"
            + "  std::filesystem::path nacho_vk_cache_path_;\n"
            + "  std::atomic<uint32_t> nacho_vk_cache_generation_{0};\n",
            1,
        )
        header.write_text(text)
        print(f"patched: {header}")
    else:
        print(f"already patched: {header}")

    cpp = sdk / "src/graphics/vulkan/pipeline_cache.cpp"
    text = cpp.read_text()
    if marker in text:
        # Upgrade path for trees patched by an older version: on device
        # the per-thread blob stayed 52 bytes (header only). Two fixes:
        # last_save started at the epoch, so the first creation dumped
        # an almost-empty cache immediately; and the dump was silent,
        # so we could not tell whether later dumps grew. Start the
        # clock at first use and log every dump size.
        upgraded = False
        if "NACHO_VK_CACHE_DUMP_LOG" not in text:
            old = "  thread_local std::chrono::steady_clock::time_point last_save{};\n"
            if old not in text:
                raise SystemExit(f"patch anchor not found in {cpp}: last_save")
            text = text.replace(
                old,
                "  thread_local std::chrono::steady_clock::time_point last_save =\n"
                "      std::chrono::steady_clock::now();  // NACHO_VK_CACHE_DUMP_LOG\n",
                1,
            )
            old = (
                "    if (written) {\n"
                "      std::error_code ec;\n"
                "      std::filesystem::rename(tmp_path, path, ec);\n"
                "    }\n"
            )
            if old not in text:
                raise SystemExit(f"patch anchor not found in {cpp}: thread dump rename")
            text = text.replace(
                old,
                "    if (written) {\n"
                "      std::error_code ec;\n"
                "      std::filesystem::rename(tmp_path, path, ec);\n"
                "      if (!ec) {\n"
                "        REXGPU_INFO(\n"
                "            \"NACHO_VK_PIPELINE_CACHE: thread dump {} bytes to {}\",\n"
                "            data.size(), rex::path_to_utf8(path));\n"
                "      }\n"
                "    }\n",
                1,
            )
            upgraded = True
        if "NACHO_VK_STORED_COUNT" not in text:
            old = "  if (!pipeline_creations.empty()) {\n"
            if old not in text:
                raise SystemExit(f"patch anchor not found in {cpp}: pipeline_creations")
            text = text.replace(
                old,
                "  REXGPU_INFO(  // NACHO_VK_STORED_COUNT\n"
                "      \"NACHO_VK_PIPELINE_CACHE: {} stored pipelines to precompile\",\n"
                "      pipeline_creations.size());\n" + old,
                1,
            )
            upgraded = True
        if upgraded:
            cpp.write_text(text)
            print(f"upgraded: {cpp}")
        else:
            print(f"already patched: {cpp}")
        return

    helpers = r'''
// NACHO_VK_PIPELINE_CACHE: see tools/patch_rexglue.py. One driver
// pipeline cache per creation thread, seeded from the blob saved by the
// previous launch, merged and written back on storage shutdown.
VkPipelineCache VulkanPipelineCache::NachoThreadPipelineCache(
    const ui::vulkan::VulkanDevice* vulkan_device) {
  thread_local VkPipelineCache cache = VK_NULL_HANDLE;
  thread_local const VulkanPipelineCache* owner = nullptr;
  thread_local uint32_t generation = 0;
  const uint32_t current_generation =
      nacho_vk_cache_generation_.load(std::memory_order_acquire);
  if (cache != VK_NULL_HANDLE && owner == this &&
      generation == current_generation) {
    return cache;
  }
  cache = VK_NULL_HANDLE;
  owner = this;
  generation = current_generation;
  if (!vulkan_device) {
    return VK_NULL_HANDLE;
  }
  const ui::vulkan::VulkanDevice::Functions& dfn = vulkan_device->functions();
  std::vector<uint8_t> seed;
  std::vector<std::vector<uint8_t>> extra_seeds;
  {
    std::lock_guard<std::mutex> lock(nacho_vk_cache_lock_);
    seed = nacho_vk_cache_seed_;
    extra_seeds = nacho_vk_cache_extra_seeds_;
  }
  VkPipelineCacheCreateInfo create_info{};
  create_info.sType = VK_STRUCTURE_TYPE_PIPELINE_CACHE_CREATE_INFO;
  create_info.initialDataSize = seed.size();
  create_info.pInitialData = seed.empty() ? nullptr : seed.data();
  if (dfn.vkCreatePipelineCache(vulkan_device->device(), &create_info,
                                nullptr, &cache) != VK_SUCCESS) {
    // Stale or incompatible blob (e.g. driver update): start empty.
    create_info.initialDataSize = 0;
    create_info.pInitialData = nullptr;
    cache = VK_NULL_HANDLE;
    if (dfn.vkCreatePipelineCache(vulkan_device->device(), &create_info,
                                  nullptr, &cache) != VK_SUCCESS) {
      return VK_NULL_HANDLE;
    }
  }
  // Merge the per-thread blobs dumped periodically by the previous
  // launch (the shutdown save often never runs: recents kill).
  for (const std::vector<uint8_t>& extra : extra_seeds) {
    if (extra.empty()) {
      continue;
    }
    VkPipelineCacheCreateInfo extra_info{};
    extra_info.sType = VK_STRUCTURE_TYPE_PIPELINE_CACHE_CREATE_INFO;
    extra_info.initialDataSize = extra.size();
    extra_info.pInitialData = extra.data();
    VkPipelineCache extra_cache = VK_NULL_HANDLE;
    if (dfn.vkCreatePipelineCache(vulkan_device->device(), &extra_info,
                                  nullptr, &extra_cache) == VK_SUCCESS &&
        extra_cache != VK_NULL_HANDLE) {
      dfn.vkMergePipelineCaches(vulkan_device->device(), cache, 1,
                                &extra_cache);
      dfn.vkDestroyPipelineCache(vulkan_device->device(), extra_cache,
                                 nullptr);
    }
  }
  {
    std::lock_guard<std::mutex> lock(nacho_vk_cache_lock_);
    nacho_vk_caches_.push_back(cache);
  }
  return cache;
}

// Periodic per-thread dump, called by the creation thread right after
// it creates a pipeline with its own cache (the only user of that
// cache, so vkGetPipelineCacheData needs no extra synchronization).
// Every 20 creations or 30 s, whichever first, so a recents kill loses
// at most a few seconds of compiled pipelines.
void VulkanPipelineCache::NachoMaybeSaveThreadCache(
    const ui::vulkan::VulkanDevice* vulkan_device, VkPipelineCache cache) {
  if (!vulkan_device || cache == VK_NULL_HANDLE) {
    return;
  }
  thread_local int creations_since_save = 0;
  thread_local std::chrono::steady_clock::time_point last_save =
      std::chrono::steady_clock::now();  // NACHO_VK_CACHE_DUMP_LOG
  ++creations_since_save;
  const auto now = std::chrono::steady_clock::now();
  if (creations_since_save < 20 &&
      now - last_save < std::chrono::seconds(30)) {
    return;
  }
  creations_since_save = 0;
  last_save = now;
  std::filesystem::path path;
  {
    std::lock_guard<std::mutex> lock(nacho_vk_cache_lock_);
    path = nacho_vk_cache_path_;
  }
  if (path.empty()) {
    return;
  }
  path += ".thread";
  path += std::to_string(
      std::hash<std::thread::id>{}(std::this_thread::get_id()) % 64);
  const ui::vulkan::VulkanDevice::Functions& dfn = vulkan_device->functions();
  const VkDevice device = vulkan_device->device();
  size_t data_size = 0;
  if (dfn.vkGetPipelineCacheData(device, cache, &data_size, nullptr) !=
          VK_SUCCESS ||
      data_size == 0 || data_size > 64 * 1024 * 1024) {
    return;
  }
  std::vector<uint8_t> data(data_size);
  if (dfn.vkGetPipelineCacheData(device, cache, &data_size, data.data()) !=
      VK_SUCCESS) {
    return;
  }
  data.resize(data_size);
  std::filesystem::path tmp_path = path;
  tmp_path += ".tmp";
  if (FILE* file = std::fopen(rex::path_to_utf8(tmp_path).c_str(), "wb")) {
    const bool written =
        std::fwrite(data.data(), 1, data.size(), file) == data.size();
    std::fclose(file);
    if (written) {
      std::error_code ec;
      std::filesystem::rename(tmp_path, path, ec);
      if (!ec) {
        REXGPU_INFO(
            "NACHO_VK_PIPELINE_CACHE: thread dump {} bytes to {}",
            data.size(), rex::path_to_utf8(path));
      }
    }
  }
}

void VulkanPipelineCache::NachoSaveAndDestroyPipelineCaches() {
  std::vector<VkPipelineCache> caches;
  std::filesystem::path path;
  {
    std::lock_guard<std::mutex> lock(nacho_vk_cache_lock_);
    caches.swap(nacho_vk_caches_);
    path = nacho_vk_cache_path_;
  }
  // Invalidate the thread_local handles before destroying them.
  nacho_vk_cache_generation_.fetch_add(1, std::memory_order_acq_rel);
  if (caches.empty()) {
    return;
  }
  const ui::vulkan::VulkanDevice* vulkan_device =
      command_processor_.GetVulkanDevice();
  if (!vulkan_device) {
    return;
  }
  const ui::vulkan::VulkanDevice::Functions& dfn = vulkan_device->functions();
  const VkDevice device = vulkan_device->device();
  if (caches.size() > 1) {
    dfn.vkMergePipelineCaches(device, caches[0],
                              uint32_t(caches.size() - 1), caches.data() + 1);
  }
  if (!path.empty()) {
    size_t data_size = 0;
    if (dfn.vkGetPipelineCacheData(device, caches[0], &data_size, nullptr) ==
            VK_SUCCESS &&
        data_size > 0) {
      std::vector<uint8_t> data(data_size);
      if (dfn.vkGetPipelineCacheData(device, caches[0], &data_size,
                                     data.data()) == VK_SUCCESS) {
        data.resize(data_size);
        std::filesystem::path tmp_path = path;
        tmp_path += ".tmp";
        if (FILE* file =
                std::fopen(rex::path_to_utf8(tmp_path).c_str(), "wb")) {
          const bool written =
              std::fwrite(data.data(), 1, data.size(), file) == data.size();
          std::fclose(file);
          if (written) {
            {
              std::lock_guard<std::mutex> lock(nacho_vk_cache_lock_);
              nacho_vk_cache_seed_ = data;
            }
            std::error_code ec;
            std::filesystem::rename(tmp_path, path, ec);
            if (!ec) {
              REXGPU_INFO(
                  "NACHO_VK_PIPELINE_CACHE: saved {} bytes to {}",
                  data.size(), rex::path_to_utf8(path));
            }
          }
        }
      }
    }
  }
  for (const VkPipelineCache cache : caches) {
    dfn.vkDestroyPipelineCache(device, cache, nullptr);
  }
}

'''
    anchor = "void VulkanPipelineCache::InitializeShaderStorage("
    if anchor not in text:
        raise SystemExit(f"patch anchor not found in {cpp}: InitializeShaderStorage")
    text = text.replace(anchor, helpers + anchor, 1)
    for include in ("<chrono>", "<thread>", "<functional>"):
        if f"#include {include}" not in text:
            text = text.replace("#include <atomic>\n",
                                f"#include <atomic>\n#include {include}\n", 1)

    anchor = '  auto shader_storage_root = cache_root / "shaders";\n'
    if anchor not in text:
        raise SystemExit(f"patch anchor not found in {cpp}: shader_storage_root")
    load_seed = r'''  {
    // NACHO_VK_PIPELINE_CACHE: load the driver blob from the last launch.
    const std::filesystem::path nacho_cache_path =
        cache_root / "vk_pipeline_cache.bin";
    std::vector<uint8_t> nacho_seed;
    if (FILE* nacho_file =
            std::fopen(rex::path_to_utf8(nacho_cache_path).c_str(), "rb")) {
      if (std::fseek(nacho_file, 0, SEEK_END) == 0) {
        const long nacho_size = std::ftell(nacho_file);
        if (nacho_size > 0 && nacho_size <= 64 * 1024 * 1024 &&
            std::fseek(nacho_file, 0, SEEK_SET) == 0) {
          nacho_seed.resize(size_t(nacho_size));
          if (std::fread(nacho_seed.data(), 1, nacho_seed.size(),
                         nacho_file) != nacho_seed.size()) {
            nacho_seed.clear();
          }
        }
      }
      std::fclose(nacho_file);
    }
    // Per-thread blobs dumped periodically by the previous launch
    // (vk_pipeline_cache.bin.thread<N>): merged into each new thread
    // cache, so a recents kill no longer loses the whole cache.
    std::vector<std::vector<uint8_t>> nacho_extra_seeds;
    size_t nacho_extra_bytes = 0;
    {
      std::error_code nacho_ec;
      for (const auto& nacho_entry :
           std::filesystem::directory_iterator(cache_root, nacho_ec)) {
        const std::string nacho_name =
            nacho_entry.path().filename().string();
        if (nacho_name.rfind("vk_pipeline_cache.bin.thread", 0) != 0 ||
            nacho_name.size() > 4 &&
                nacho_name.compare(nacho_name.size() - 4, 4, ".tmp") == 0) {
          continue;
        }
        if (FILE* nacho_file = std::fopen(
                rex::path_to_utf8(nacho_entry.path()).c_str(), "rb")) {
          if (std::fseek(nacho_file, 0, SEEK_END) == 0) {
            const long nacho_size = std::ftell(nacho_file);
            if (nacho_size > 0 && nacho_size <= 64 * 1024 * 1024 &&
                std::fseek(nacho_file, 0, SEEK_SET) == 0) {
              std::vector<uint8_t> nacho_blob(static_cast<size_t>(nacho_size));
              if (std::fread(nacho_blob.data(), 1, nacho_blob.size(),
                             nacho_file) == nacho_blob.size()) {
                nacho_extra_bytes += nacho_blob.size();
                nacho_extra_seeds.push_back(std::move(nacho_blob));
              }
            }
          }
          std::fclose(nacho_file);
        }
      }
    }
    {
      std::lock_guard<std::mutex> nacho_lock(nacho_vk_cache_lock_);
      nacho_vk_cache_path_ = nacho_cache_path;
      nacho_vk_cache_seed_ = std::move(nacho_seed);
      nacho_vk_cache_extra_seeds_ = std::move(nacho_extra_seeds);
    }
    // Always log: run #42 had no line at all, which was indistinguishable
    // from the patch not running (it was a first launch with no blob yet,
    // and the log was captured mid-session, before the shutdown save).
    REXGPU_INFO(
        "NACHO_VK_PIPELINE_CACHE: seed {} bytes + {} thread blobs "
        "({} bytes) from {}",
        nacho_vk_cache_seed_.size(), nacho_vk_cache_extra_seeds_.size(),
        nacho_extra_bytes, rex::path_to_utf8(nacho_cache_path));
  }
'''
    text = text.replace(anchor, anchor + load_seed, 1)

    anchor = "  shader_storage_cache_root_.clear();\n  shader_storage_title_id_ = 0;\n}\n"
    if anchor not in text:
        raise SystemExit(f"patch anchor not found in {cpp}: ShutdownShaderStorage tail")
    text = text.replace(
        anchor,
        "  NachoSaveAndDestroyPipelineCaches();  // NACHO_VK_PIPELINE_CACHE\n"
        + anchor,
        1,
    )

    anchor = (
        "  VkResult create_result = dfn.vkCreateGraphicsPipelines(device, VK_NULL_HANDLE, 1,\n"
        "                                                         &pipeline_create_info, nullptr, &pipeline);\n"
    )
    if anchor not in text:
        raise SystemExit(f"patch anchor not found in {cpp}: vkCreateGraphicsPipelines")
    text = text.replace(
        anchor,
        "  const VkPipelineCache nacho_thread_cache =\n"
        "      NachoThreadPipelineCache(vulkan_device);  // NACHO_VK_PIPELINE_CACHE\n"
        "  VkResult create_result = dfn.vkCreateGraphicsPipelines(\n"
        "      device, nacho_thread_cache, 1,\n"
        "      &pipeline_create_info, nullptr, &pipeline);\n"
        "  if (create_result == VK_SUCCESS) {\n"
        "    NachoMaybeSaveThreadCache(vulkan_device, nacho_thread_cache);\n"
        "  }\n",
        1,
    )

    # Precompile progress: stored pipelines are already created up front
    # in InitializeShaderStorage (blocking, on creation threads); log
    # progress so a slow first launch is visibly "preparing shaders"
    # in the log instead of a silent hang, and so we can measure how
    # long precompilation takes with/without the driver blob.
    anchor = (
        "        if (EnsurePipelineCreated(pipeline_creations[creation_index])) {\n"
        "          created_pipeline_count.fetch_add(1);\n"
        "        }\n"
    )
    if anchor not in text:
        raise SystemExit(f"patch anchor not found in {cpp}: creation_worker")
    text = text.replace(
        anchor,
        "        if (EnsurePipelineCreated(pipeline_creations[creation_index])) {\n"
        "          const size_t nacho_created =\n"
        "              created_pipeline_count.fetch_add(1) + 1;\n"
        "          if (nacho_created % 50 == 0 ||\n"
        "              nacho_created == pipeline_creations.size()) {\n"
        "            REXGPU_INFO(\n"
        "                \"NACHO_VK_PIPELINE_CACHE: precompiling shaders \"\n"
        "                \"{}/{} pipelines\",\n"
        "                nacho_created, pipeline_creations.size());\n"
        "          }\n"
        "        }\n",
        1,
    )

    anchor = "  if (!pipeline_creations.empty()) {\n"
    if anchor not in text:
        raise SystemExit(f"patch anchor not found in {cpp}: pipeline_creations")
    text = text.replace(
        anchor,
        "  REXGPU_INFO(  // NACHO_VK_STORED_COUNT\n"
        "      \"NACHO_VK_PIPELINE_CACHE: {} stored pipelines to precompile\",\n"
        "      pipeline_creations.size());\n" + anchor,
        1,
    )

    cpp.write_text(text)
    print(f"patched: {cpp}")


def patch_vulkan_custom_driver(sdk: pathlib.Path) -> None:
    """Custom Vulkan ICD (RADV Xclipse) instead of the system loader.

    The SDK loads libvulkan.so and takes vkGetInstanceProcAddr /
    vkDestroyInstance from it; everything else already goes through
    vkGetInstanceProcAddr. A Mesa Android ICD (vulkan.radeon.so from
    JimVulkan/radv-xclipse, verified: arm64, exports only
    vk_icdGetInstanceProcAddr / vk_icdNegotiateLoaderICDInterfaceVersion /
    vk_icdGetPhysicalDeviceProcAddr, and provides VK_KHR_android_surface
    itself) can therefore replace the loader wholesale: its
    vk_icdGetInstanceProcAddr becomes our vkGetInstanceProcAddr.

    main.cpp copies the driver from /sdcard/Revelations2/driver/ into the
    app's internal storage (dlopen from shared storage is blocked by
    W^X / linker namespaces) and writes the internal path into
    `nacho_vulkan_driver_path` via dlsym before graphics init. Empty
    path = system driver, the default.

    Fallback: the custom driver is probed first (dlopen, negotiate,
    create a throwaway instance, enumerate a physical device, log its
    name/driver version). Any failure logs NACHO_DRIVER and falls back
    to the system loader in the same launch.
    """
    cpp = sdk / "src/ui/vulkan/vulkan_instance.cpp"
    if not cpp.is_file():
        print(f"warning: {cpp} not found, custom driver skipped")
        return
    text = cpp.read_text()
    if "NACHO_DRIVER" in text:
        print(f"already patched: {cpp}")
        return

    anchor = '#include <rex/ui/vulkan/presenter.h>\n'
    if anchor not in text:
        print(f"warning: include anchor moved in {cpp}, custom driver skipped")
        return
    text = text.replace(
        anchor,
        anchor + "#ifndef _WIN32\n#include <dlfcn.h>  // NACHO_DRIVER\n#endif\n",
        1,
    )

    helper = r'''
// NACHO_DRIVER: custom Vulkan ICD (RADV Xclipse) support. main.cpp
// writes the internal-storage path of the driver .so here via dlsym
// before graphics init; empty means the system driver. See
// tools/patch_rexglue.py (patch_vulkan_custom_driver).
extern "C" char nacho_vulkan_driver_path[512] = {0};
namespace {
void* nacho_driver_handle = nullptr;
PFN_vkGetInstanceProcAddr nacho_icd_gipa = nullptr;
void NachoDestroyInstance(VkInstance instance,
                          const VkAllocationCallbacks* allocator) {
  if (nacho_icd_gipa) {
    const auto destroy = PFN_vkDestroyInstance(
        nacho_icd_gipa(instance, "vkDestroyInstance"));
    if (destroy) {
      destroy(instance, allocator);
    }
  }
}
// Probe the custom ICD and, on success, wire it into `ifn` in place of
// the system loader. Any failure logs NACHO_DRIVER and returns false so
// the caller falls back to libvulkan.so in the same launch.
bool NachoTryCustomDriver(VulkanInstance::Functions& ifn) {
#ifndef _WIN32
  if (!nacho_vulkan_driver_path[0]) {
    return false;
  }
  REXLOG_INFO("NACHO_DRIVER: trying custom Vulkan driver {}", nacho_vulkan_driver_path);
  void* handle = dlopen(nacho_vulkan_driver_path, RTLD_NOW | RTLD_LOCAL);
  if (!handle) {
    REXLOG_ERROR("NACHO_DRIVER: dlopen failed: {} - falling back to system driver",
                 dlerror() ? dlerror() : "unknown error");
    return false;
  }
  const auto gipa = PFN_vkGetInstanceProcAddr(
      dlsym(handle, "vk_icdGetInstanceProcAddr"));
  if (!gipa) {
    REXLOG_ERROR("NACHO_DRIVER: no vk_icdGetInstanceProcAddr - falling back to system driver");
    dlclose(handle);
    return false;
  }
  if (const auto negotiate =
          reinterpret_cast<VkResult (*)(uint32_t*)>(
              dlsym(handle, "vk_icdNegotiateLoaderICDInterfaceVersion"))) {
    uint32_t interface_version = 7;
    negotiate(&interface_version);
    REXLOG_INFO("NACHO_DRIVER: ICD interface version {}", interface_version);
  }
  nacho_icd_gipa = gipa;  // so NachoDestroyInstance works for the probe
  // Probe: a throwaway instance + one physical device. This catches a
  // driver for the wrong GPU before the real instance creation, while
  // falling back is still possible.
  const auto create_instance =
      PFN_vkCreateInstance(gipa(nullptr, "vkCreateInstance"));
  const auto enumerate_devices = PFN_vkEnumeratePhysicalDevices(
      gipa(nullptr, "vkEnumeratePhysicalDevices"));
  if (!create_instance || !enumerate_devices) {
    REXLOG_ERROR("NACHO_DRIVER: missing vkCreateInstance/vkEnumeratePhysicalDevices - falling back to system driver");
    dlclose(handle);
    return false;
  }
  VkApplicationInfo app_info{};
  app_info.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO;
  app_info.apiVersion = VK_MAKE_API_VERSION(0, 1, 1, 0);
  VkInstanceCreateInfo create_info{};
  create_info.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO;
  create_info.pApplicationInfo = &app_info;
  VkInstance probe_instance = VK_NULL_HANDLE;
  const VkResult probe_result =
      create_instance(&create_info, nullptr, &probe_instance);
  if (probe_result != VK_SUCCESS || !probe_instance) {
    REXLOG_ERROR("NACHO_DRIVER: probe vkCreateInstance failed ({}) - falling back to system driver",
                 int(probe_result));
    dlclose(handle);
    return false;
  }
  uint32_t device_count = 0;
  enumerate_devices(probe_instance, &device_count, nullptr);
  if (!device_count) {
    REXLOG_ERROR("NACHO_DRIVER: no physical device - falling back to system driver");
    NachoDestroyInstance(probe_instance, nullptr);
    dlclose(handle);
    return false;
  }
  VkPhysicalDevice probe_device = VK_NULL_HANDLE;
  uint32_t one = 1;
  enumerate_devices(probe_instance, &one, &probe_device);
  if (const auto get_properties = PFN_vkGetPhysicalDeviceProperties(
          gipa(probe_instance, "vkGetPhysicalDeviceProperties"))) {
    VkPhysicalDeviceProperties properties{};
    get_properties(probe_device, &properties);
    REXLOG_INFO("NACHO_DRIVER: custom driver OK - device '{}' driverVersion={:#x} apiVersion={}.{}.{}",
                properties.deviceName, properties.driverVersion,
                VK_API_VERSION_MAJOR(properties.apiVersion),
                VK_API_VERSION_MINOR(properties.apiVersion),
                VK_API_VERSION_PATCH(properties.apiVersion));
  }
  NachoDestroyInstance(probe_instance, nullptr);
  nacho_driver_handle = handle;  // kept open for the process lifetime
  ifn.vkGetInstanceProcAddr = gipa;
  ifn.vkDestroyInstance = &NachoDestroyInstance;
  return true;
#else
  (void)ifn;
  return false;
#endif
}
}  // namespace

'''
    anchor = "std::unique_ptr<VulkanInstance> VulkanInstance::Create("
    if anchor not in text:
        print(f"warning: Create anchor moved in {cpp}, custom driver skipped")
        return
    text = text.replace(anchor, helper.lstrip("\n") + anchor, 1)

    old = """#else
  loader_loaded = vulkan_instance->loader_.Load(platform::lib_names::kVulkanLoader);
  if (!loader_loaded) {
    REXLOG_ERROR("Failed to load {}", platform::lib_names::kVulkanLoader);
    return nullptr;
  }
#endif
"""
    new = """#else
  // NACHO_DRIVER: custom ICD first (probed, with fallback), system
  // loader otherwise.
  const bool nacho_custom_driver = NachoTryCustomDriver(ifn);
  if (nacho_custom_driver) {
    loader_loaded = true;
  } else {
    if (nacho_vulkan_driver_path[0]) {
      REXLOG_INFO("NACHO_DRIVER: using system driver (fallback)");
    } else {
      REXLOG_INFO("NACHO_DRIVER: using system driver");
    }
    loader_loaded = vulkan_instance->loader_.Load(platform::lib_names::kVulkanLoader);
    if (!loader_loaded) {
      REXLOG_ERROR("Failed to load {}", platform::lib_names::kVulkanLoader);
      return nullptr;
    }
  }
#endif
"""
    if old not in text:
        print(f"warning: loader anchor moved in {cpp}, custom driver skipped")
        return
    text = text.replace(old, new, 1)

    old = """#define XE_VULKAN_LOAD_LOADER_FUNCTION(name) \\
  functions_loaded &= (ifn.name = vulkan_instance->loader_.GetSymbol<PFN_##name>(#name)) != nullptr;
  XE_VULKAN_LOAD_LOADER_FUNCTION(vkGetInstanceProcAddr);
  XE_VULKAN_LOAD_LOADER_FUNCTION(vkDestroyInstance);
#undef XE_VULKAN_LOAD_LOADER_FUNCTION
"""
    new = """#if !REX_PLATFORM_MAC
  if (!nacho_custom_driver) {
#endif
#define XE_VULKAN_LOAD_LOADER_FUNCTION(name) \\
  functions_loaded &= (ifn.name = vulkan_instance->loader_.GetSymbol<PFN_##name>(#name)) != nullptr;
    XE_VULKAN_LOAD_LOADER_FUNCTION(vkGetInstanceProcAddr);
    XE_VULKAN_LOAD_LOADER_FUNCTION(vkDestroyInstance);
#undef XE_VULKAN_LOAD_LOADER_FUNCTION
#if !REX_PLATFORM_MAC
  }
#endif
"""
    if old not in text:
        print(f"warning: loader-function anchor moved in {cpp}, custom driver skipped")
        return
    text = text.replace(old, new, 1)

    cpp.write_text(text)
    print(f"patched: {cpp}")


def patch_fpscr_and_runtime_compat(sdk: pathlib.Path) -> None:
    """Fix two SDK compile breaks seen in CI run #47.

    1. fpscr.h (rex/platform/fpscr.h in the pinned SDK, rex/arch/fpscr.h
       in other layouts): the aarch64 setcsr passes a u32 to
       `msr fpcr, %0`. The instruction needs a 64-bit register; when the
       compiler allocates a w register the assembler rejects it
       ("invalid operand for instruction: msr fpcr, x8/w8"). Cast to
       u64 so the operand is always an x register. This is latent in
       the pinned SDK and only bites in TUs/register allocations that
       materialize the value in a w register, which is why earlier
       runs compiled.
    2. Some SDK trees in the CI cache reference `guest_memory_` on the
       Runtime class while the runtime header in the same tree only
       declares `memory_` ("no member named 'guest_memory_' in
       'rex::runtime::Runtime'"). On the pinned SDK there are no such
       references and this is a no-op; when they exist and the header
       does not declare the member, rewrite the references to the
       declared `memory_` member so the tree compiles as one version.
    """
    for rel in ("include/rex/platform/fpscr.h", "include/rex/arch/fpscr.h"):
        path = sdk / rel
        if not path.is_file():
            continue
        text = path.read_text()
        # Repair the first version of this patch (runs #48-#50): the
        # marker was a // comment placed before setcsr's closing
        # brace, commenting the brace out and leaving the function
        # unclosed -- the parse error then cascaded into whichever
        # headers came next (libc++ __iterator/pointer_traits, simde),
        # which looked like a poisoned CI cache but was ours.
        broken = '"r"(static_cast<u64>(csr)));  // NACHO_FPSCR_U64 }'
        if broken in text:
            text = text.replace(
                broken,
                '"r"(static_cast<u64>(csr))); } /* NACHO_FPSCR_U64 */',
                1)
            path.write_text(text)
            print(f"patched (fpscr brace repair): {path}")
            continue
        if "NACHO_FPSCR_U64" in text:
            print(f"already patched: {path}")
            continue
        old = '__asm__ __volatile__("msr fpcr, %0" : : "r"(csr));'
        if old not in text:
            print(f"warning: fpscr setcsr anchor moved in {path}, skipped")
            continue
        new = ('__asm__ __volatile__("msr fpcr, %0" : : '
               '"r"(static_cast<u64>(csr))); /* NACHO_FPSCR_U64 */')
        path.write_text(text.replace(old, new, 1))
        print(f"patched: {path}")

    # Repair a vexing-parse bug shipped in the periodic pipeline-cache
    # dump (run #47): `std::vector<uint8_t> nacho_blob(size_t(n));`
    # declares a function, not a vector. Fix it even when the cache
    # patch marker is already present in a cached SDK tree.
    cache_cpp = sdk / "src/graphics/vulkan/pipeline_cache.cpp"
    if cache_cpp.is_file():
        text = cache_cpp.read_text()
        broken = "std::vector<uint8_t> nacho_blob(size_t(nacho_size));"
        if broken in text:
            cache_cpp.write_text(text.replace(
                broken,
                "std::vector<uint8_t> nacho_blob("
                "static_cast<size_t>(nacho_size));",
                1))
            print(f"patched (vexing-parse repair): {cache_cpp}")

    runtime_headers = [
        p for p in (sdk / "include").rglob("runtime.h")
    ] + [
        p for p in (sdk / "include").rglob("title_runtime.h")
    ]
    declares_guest_memory = any(
        "guest_memory_" in p.read_text(errors="ignore")
        for p in runtime_headers
    )
    if declares_guest_memory:
        return
    # Strictly scoped fallback (only reached when self-heal could not
    # restore the pinned tree): SDK sources and rex headers only,
    # never symlinks, never vendored/third-party code, never anything
    # outside the SDK dir -- in particular this can never touch NDK
    # or libc++ headers. Member-access references only, plus bare
    # use inside Runtime member functions.
    sdk_resolved = sdk.resolve()
    for root in (sdk / "src", sdk / "include/rex"):
        if not root.is_dir():
            continue
        for path in root.rglob("*"):
            if path.suffix not in (".cpp", ".h", ".hpp", ".cc"):
                continue
            if path.is_symlink() or not path.is_file():
                continue
            if any(part in ("third_party", "extern", "vendor")
                   for part in path.parts):
                continue
            if sdk_resolved not in path.resolve().parents:
                continue
            text = path.read_text(errors="ignore")
            if "guest_memory_" not in text:
                continue
            new_text = text.replace(".guest_memory_", ".memory_")
            new_text = new_text.replace("->guest_memory_", "->memory_")
            if new_text == text and "Runtime::" in text:
                new_text = re.sub(r"\bguest_memory_\b", "memory_", text)
            if new_text != text:
                path.write_text(new_text)
                print(f"patched (guest_memory_ compat): {path}")


def clean_poisoned_workspace(sdk: pathlib.Path, from_cmake: bool) -> None:
    """Remove cache-restored debris that is not in the repository.

    In the sibling Doritos port a run once failed compiling
    app/src/main/cpp/native-lib.cpp ('jni.h' file not found) -- a file
    that does not exist in the repo (only CMakeLists.txt and main.cpp
    live there) and that
    our CMakeLists never references (explicit source list, no glob).
    It can only have come from the fixed-key CI cache restoring an
    old workspace snapshot over the checkout, together with a stale
    android/app/.cxx whose build.ninja still lists the template file
    and whose CMakeCache points at another runner's NDK sysroot --
    hence jni.h missing. The same frozen cache poisoned the SDK tree
    in runs #47/#48 (see ensure_pinned_sdk).

    Deleting the stray template source is always safe: nothing in the
    repo references its symbols. Deleting .cxx/build is only safe
    before Gradle starts, so it is skipped when CMake invokes us
    mid-configure (--from-cmake); in that path the REV2_CACHE_EPOCH
    cmake argument in build.gradle.kts is what forces AGP to wipe
    and reconfigure .cxx instead of trusting the restored metadata.
    """
    repo_root = sdk.resolve().parent
    cpp_dir = repo_root / "android/app/src/main/cpp"
    if not (cpp_dir / "CMakeLists.txt").is_file():
        return  # not the CI layout (e.g. local scan); touch nothing
    stray = cpp_dir / "native-lib.cpp"
    if stray.is_file():
        stray.unlink()
        print(f"removed cache-restored template file: {stray}")
    if from_cmake:
        return
    for stale in (repo_root / "android/app/.cxx",
                  repo_root / "android/app/build"):
        if stale.is_dir():
            shutil.rmtree(stale, ignore_errors=True)
            print(f"removed stale native build dir: {stale}")


def patch_brutal5(sdk: pathlib.Path) -> None:
    """Brutal optimization round (2026-12-16, debug5).

    Device facts: mission 44-56 fps, cpu 220-238%, menu 60; cap30 +
    frame_gen made real fps WORSE; RADV staged but never adopted;
    renderer counters always -1. Root causes found locally:

    1. rexui is an OBJECT library linked into BOTH libmain.so and
       librexruntime.so, so presenter/vulkan_instance (and every
       nacho_* global in them) exist twice. main.cpp wrote the RADV
       path into the copy dlsym(RTLD_DEFAULT) found first; the copy
       that creates the Vulkan instance read its own empty global.
       main.cpp now writes/reads ALL copies; here the renderer
       counters get default visibility (librexgpu-xenos hid them,
       hence -1) and stage timers are exported the same way.
    2. Spin/polling (CrownPark fork measurements on this SDK):
       WaitMultiple polled every 1 ms per waiter; the timer queue
       dispatch thread used disruptorplus spin_wait_strategy.
       Both become blocking waits.
    3. Guest/CP threads had no affinity: on Exynos 2400e the
       scheduler can park the guest main thread on an A520.
       Pin guest + GPU-command threads to the 6 fastest cores
       (cpu_capacity / max-freq detection, failure ignored --
       Android cpusets may refuse; never assert).
    4. Stage timers (IssueDraw / UpdateBindings / fence wait /
       present) so the next log separates guest vs renderer vs
       sync instead of guessing.
    """
    # --- 1. Export renderer counters + stage timers ---
    cp = sdk / "src/graphics/command_processor.cpp"
    for name in ("nacho_stat_reg_writes", "nacho_stat_draws",
                 "nacho_stat_const_written", "nacho_stat_const_skipped"):
        replace_once(
            cp,
            f'extern "C" std::atomic<unsigned long long> {name}{{0}};\n',
            f'extern "C" __attribute__((visibility("default"))) '
            f'std::atomic<unsigned long long> {name}{{0}};\n',
            f'visibility("default"))) std::atomic<unsigned long long> {name}',
        )
    replace_once(
        cp,
        'extern "C" __attribute__((visibility("default"))) '
        'std::atomic<unsigned long long> nacho_stat_const_skipped{0};\n',
        'extern "C" __attribute__((visibility("default"))) '
        'std::atomic<unsigned long long> nacho_stat_const_skipped{0};\n'
        '// NACHO_BRUTAL5 stage timers (ns totals, read by main.cpp).\n'
        'extern "C" __attribute__((visibility("default"))) '
        'std::atomic<unsigned long long> nacho_stage_draw_ns{0};\n'
        'extern "C" __attribute__((visibility("default"))) '
        'std::atomic<unsigned long long> nacho_stage_bind_ns{0};\n'
        'extern "C" __attribute__((visibility("default"))) '
        'std::atomic<unsigned long long> nacho_stage_fence_ns{0};\n'
        'extern "C" __attribute__((visibility("default"))) '
        'std::atomic<unsigned long long> nacho_stage_cp_ns{0};\n'
        'namespace {\n'
        'struct NachoStageTimer {\n'
        '  std::atomic<unsigned long long>* total;\n'
        '  std::chrono::steady_clock::time_point start;\n'
        '  explicit NachoStageTimer(std::atomic<unsigned long long>* t)\n'
        '      : total(t), start(std::chrono::steady_clock::now()) {}\n'
        '  ~NachoStageTimer() {\n'
        '    total->fetch_add(\n'
        '        std::chrono::duration_cast<std::chrono::nanoseconds>(\n'
        '            std::chrono::steady_clock::now() - start)\n'
        '            .count(),\n'
        '        std::memory_order_relaxed);\n'
        '  }\n'
        '};\n'
        '}  // namespace\n',
        "nacho_stage_draw_ns",
    )
    # CP worker: affinity + execute timer. The affinity helper lives
    # in librexruntime (xthread.cpp); librexgpu-xenos links it.
    replace_once(
        cp,
        "void CommandProcessor::WorkerThreadMain() {\n"
        "  if (!SetupContext()) {\n",
        'extern "C" void nacho_pin_current_thread_big_cores();\n'
        "void CommandProcessor::WorkerThreadMain() {\n"
        "  nacho_pin_current_thread_big_cores();  // NACHO_BRUTAL5\n"
        "  if (!SetupContext()) {\n",
        "nacho_pin_current_thread_big_cores();  // NACHO_BRUTAL5\n  if (!SetupContext())",
    )
    replace_once(
        cp,
        "    read_ptr_index_ = ExecutePrimaryBuffer(read_ptr_index_, write_ptr_index);\n",
        "    {\n"
        "      NachoStageTimer nacho_cp_timer(&nacho_stage_cp_ns);\n"
        "      read_ptr_index_ =\n"
        "          ExecutePrimaryBuffer(read_ptr_index_, write_ptr_index);\n"
        "    }\n",
        "nacho_cp_timer",
    )

    vcp = sdk / "src/graphics/vulkan/command_processor.cpp"
    replace_once(
        vcp,
        "// NACHO_RENDERER_CPU: counters defined in command_processor.cpp.\n",
        "// NACHO_RENDERER_CPU: counters defined in command_processor.cpp.\n"
        'extern "C" std::atomic<unsigned long long> nacho_stage_draw_ns;\n'
        'extern "C" std::atomic<unsigned long long> nacho_stage_bind_ns;\n'
        'extern "C" std::atomic<unsigned long long> nacho_stage_fence_ns;\n'
        "namespace {\n"
        "struct NachoStageTimerV {\n"
        "  std::atomic<unsigned long long>* total;\n"
        "  std::chrono::steady_clock::time_point start;\n"
        "  explicit NachoStageTimerV(std::atomic<unsigned long long>* t)\n"
        "      : total(t), start(std::chrono::steady_clock::now()) {}\n"
        "  ~NachoStageTimerV() {\n"
        "    total->fetch_add(\n"
        "        std::chrono::duration_cast<std::chrono::nanoseconds>(\n"
        "            std::chrono::steady_clock::now() - start)\n"
        "            .count(),\n"
        "        std::memory_order_relaxed);\n"
        "  }\n"
        "};\n"
        "}  // namespace\n",
        "nacho_stage_draw_ns;\n",
    )
    replace_once(
        vcp,
        "  nacho_stat_draws.fetch_add(1, std::memory_order_relaxed);  // NACHO_RENDERER_CPU\n",
        "  nacho_stat_draws.fetch_add(1, std::memory_order_relaxed);  // NACHO_RENDERER_CPU\n"
        "  NachoStageTimerV nacho_draw_timer(&nacho_stage_draw_ns);\n",
        "nacho_draw_timer",
    )
    replace_once(
        vcp,
        "bool VulkanCommandProcessor::UpdateBindings(const VulkanShader* vertex_shader,\n"
        "                                            const VulkanShader* pixel_shader) {\n",
        "bool VulkanCommandProcessor::UpdateBindings(const VulkanShader* vertex_shader,\n"
        "                                            const VulkanShader* pixel_shader) {\n"
        "  NachoStageTimerV nacho_bind_timer(&nacho_stage_bind_ns);\n",
        "nacho_bind_timer",
    )
    replace_once(
        vcp,
        "void VulkanCommandProcessor::CheckSubmissionFenceAndDeviceLoss(uint64_t await_submission) {\n",
        "void VulkanCommandProcessor::CheckSubmissionFenceAndDeviceLoss(uint64_t await_submission) {\n"
        "  NachoStageTimerV nacho_fence_timer(&nacho_stage_fence_ns);\n",
        "nacho_fence_timer",
    )

    # --- 2. Blocking WaitMultiple (was 1 ms polling per waiter) ---
    tp = sdk / "src/core/threading_posix.cpp"
    replace_once(
        tp,
        "class PosixConditionBase {\n",
        "// NACHO_BRUTAL5: global broadcast for WaitMultiple. Every Signal\n"
        "// notifies it; waiters re-check their handles. Replaces the\n"
        "// 1 ms sleep-poll loop (a quarter of all cycles in CrownPark's\n"
        "// Split/Second profile).\n"
        "inline std::mutex& NachoWaitMutex() {\n"
        "  static std::mutex m;\n"
        "  return m;\n"
        "}\n"
        "inline std::condition_variable& NachoWaitCond() {\n"
        "  static std::condition_variable c;\n"
        "  return c;\n"
        "}\n"
        "inline void NachoNotifyWaiters() {\n"
        "  std::lock_guard<std::mutex> lock(NachoWaitMutex());\n"
        "  NachoWaitCond().notify_all();\n"
        "}\n"
        "\n"
        "class PosixConditionBase {\n",
        "NachoNotifyWaiters",
    )
    # Notify on every cond_.notify_all() in the Signal/Release paths
    # of this file (Event/Semaphore/Mutant/Timer + thread state).
    text = tp.read_text()
    if "cond_.notify_all(); NachoNotifyWaiters();" not in text:
        text = text.replace("cond_.notify_all();",
                            "cond_.notify_all(); NachoNotifyWaiters();")
        text = text.replace("state_signal_.notify_all();",
                            "state_signal_.notify_all(); NachoNotifyWaiters();")
        tp.write_text(text)
        print(f"patched: {tp} (waiter notify)")
    replace_once(
        tp,
        "      if (timeout == std::chrono::milliseconds::max()) {\n"
        "        std::this_thread::sleep_for(std::chrono::milliseconds(1));\n"
        "      } else {\n"
        "        auto remaining = std::chrono::duration_cast<std::chrono::milliseconds>(end_time - now);\n"
        "        auto sleep_time = std::min(remaining, std::chrono::milliseconds(1));\n"
        "        std::this_thread::sleep_for(sleep_time);\n"
        "      }\n",
        "      // NACHO_BRUTAL5: block until any handle signals (global\n"
        "      // broadcast) or the deadline passes; 50 ms cap only as a\n"
        "      // missed-notify safety net, not a poll.\n"
        "      std::unique_lock<std::mutex> nacho_lock(NachoWaitMutex());\n"
        "      if (timeout == std::chrono::milliseconds::max()) {\n"
        "        NachoWaitCond().wait_for(nacho_lock,\n"
        "                                 std::chrono::milliseconds(50));\n"
        "      } else {\n"
        "        auto remaining =\n"
        "            std::chrono::duration_cast<std::chrono::milliseconds>(\n"
        "                end_time - now);\n"
        "        NachoWaitCond().wait_for(\n"
        "            nacho_lock,\n"
        "            std::min(remaining, std::chrono::milliseconds(50)));\n"
        "      }\n",
        "missed-notify safety net",
    )

    # --- 3. Timer queue: blocking wait strategy, not spin ---
    tq = sdk / "src/core/timer_queue.cpp"
    replace_once(
        tq,
        "#include <disruptorplus/spin_wait_strategy.hpp>\n",
        "#include <condition_variable>\n#include <mutex>\n",
        "condition_variable",
    )
    replace_once(
        tq,
        "namespace rex::thread {\n",
        "namespace rex::thread {\n" + '\n// NACHO_BRUTAL5: blocking wait strategy. The vendored\n// disruptorplus::blocking_wait_strategy passes condition_variable\n// arguments in the wrong order and has never compiled when\n// instantiated (CrownPark noted the same); the spin strategy it\n// replaces burned a core in the timer dispatch thread.\nclass NachoBlockingWaitStrategy {\n public:\n  dp::sequence_t wait_until_published(\n      dp::sequence_t sequence, size_t count,\n      const std::atomic<dp::sequence_t>* const sequences[]) {\n    std::unique_lock<std::mutex> lock(mutex_);\n    dp::sequence_t result = sequence - 1;\n    cond_.wait(lock, [&]() {\n      result = Minimum(sequence, count, sequences);\n      return result >= sequence;\n    });\n    return result;\n  }\n  template <typename Rep, typename Period>\n  dp::sequence_t wait_until_published(\n      dp::sequence_t sequence, size_t count,\n      const std::atomic<dp::sequence_t>* const sequences[],\n      const std::chrono::duration<Rep, Period>& timeout) {\n    std::unique_lock<std::mutex> lock(mutex_);\n    dp::sequence_t result = Minimum(sequence, count, sequences);\n    cond_.wait_for(lock, timeout, [&]() {\n      result = Minimum(sequence, count, sequences);\n      return result >= sequence;\n    });\n    return result;\n  }\n  template <typename Clock, typename Duration>\n  dp::sequence_t wait_until_published(\n      dp::sequence_t sequence, size_t count,\n      const std::atomic<dp::sequence_t>* const sequences[],\n      const std::chrono::time_point<Clock, Duration>& timeout_time) {\n    std::unique_lock<std::mutex> lock(mutex_);\n    dp::sequence_t result = Minimum(sequence, count, sequences);\n    cond_.wait_until(lock, timeout_time, [&]() {\n      result = Minimum(sequence, count, sequences);\n      return result >= sequence;\n    });\n    return result;\n  }\n  void signal_all_when_blocking() {\n    std::lock_guard<std::mutex> lock(mutex_);\n    cond_.notify_all();\n  }\n\n private:\n  static dp::sequence_t Minimum(\n      dp::sequence_t sequence, size_t count,\n      const std::atomic<dp::sequence_t>* const sequences[]) {\n    dp::sequence_t result = sequences[0]->load(std::memory_order_acquire);\n    for (size_t i = 1; i < count; ++i) {\n      result = std::min(\n          result, sequences[i]->load(std::memory_order_acquire));\n    }\n    (void)sequence;\n    return result;\n  }\n  std::mutex mutex_;\n  std::condition_variable cond_;\n};\n\n',
        "NachoBlockingWaitStrategy",
    )
    replace_once(
        tq,
        "  dp::spin_wait_strategy wait_strategy_;\n",
        "  dp::blocking_wait_strategy wait_strategy_;  // NACHO_BRUTAL5\n",
        "NachoBlockingWaitStrategy wait_strategy_",
    )
    replace_once(
        tq,
        "  dp::multi_threaded_claim_strategy<dp::spin_wait_strategy> claim_strategy_;\n"
        "  dp::sequence_barrier<dp::spin_wait_strategy> consumed_;\n",
        "  dp::multi_threaded_claim_strategy<NachoBlockingWaitStrategy> claim_strategy_;\n"
        "  dp::sequence_barrier<NachoBlockingWaitStrategy> consumed_;\n",
        "sequence_barrier<NachoBlockingWaitStrategy>",
    )

    # --- 4. Big-core affinity helper + guest thread pinning ---
    xt = sdk / "src/system/xthread.cpp"
    replace_once(
        xt,
        "namespace rex::system {\n",
        "// NACHO_BRUTAL5: big-core affinity. Exynos 2400e = 1x X4 +\n"
        "// 5x A720 + 4x A520; guest/CP threads parked on A520 by the\n"
        "// scheduler cost real frame time. Detect the 6 fastest cores\n"
        "// (cpu_capacity, else max freq), pin to that mask, ignore\n"
        "// refusal (Android cpusets). Toggle: nacho_affinity_enabled\n"
        "// (main.cpp writes it from rev2-options.txt).\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<int> nacho_affinity_enabled{1};\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_affinity_mask{0};\n"
        "namespace {\n"
        "unsigned long long NachoBigCoreMask() {\n"
        "  static std::atomic<unsigned long long> cached{0};\n"
        "  unsigned long long mask = cached.load();\n"
        "  if (mask) return mask;\n"
        "  struct Core { int cpu; long score; };\n"
        "  Core cores[16];\n"
        "  int count = 0;\n"
        "  for (int cpu = 0; cpu < 16; ++cpu) {\n"
        "    long score = -1;\n"
        "    char path[128];\n"
        "    std::snprintf(path, sizeof(path),\n"
        '                  "/sys/devices/system/cpu/cpu%d/cpu_capacity", cpu);\n'
        "    if (FILE* f = std::fopen(path, \"r\")) {\n"
        '      if (std::fscanf(f, "%ld", &score) != 1) score = -1;\n'
        "      std::fclose(f);\n"
        "    }\n"
        "    if (score < 0) {\n"
        "      std::snprintf(\n"
        "          path, sizeof(path),\n"
        '          "/sys/devices/system/cpu/cpu%d/cpufreq/cpuinfo_max_freq",\n'
        "          cpu);\n"
        "      if (FILE* f = std::fopen(path, \"r\")) {\n"
        '        if (std::fscanf(f, "%ld", &score) != 1) score = -1;\n'
        "        std::fclose(f);\n"
        "      }\n"
        "    }\n"
        "    if (score >= 0 && count < 16) cores[count++] = {cpu, score};\n"
        "  }\n"
        "  if (count <= 6) {\n"
        "    mask = count ? ((1ULL << count) - 1) : 0x3FFULL;\n"
        "  } else {\n"
        "    std::sort(cores, cores + count,\n"
        "              [](const Core& a, const Core& b) {\n"
        "                return a.score > b.score;\n"
        "              });\n"
        "    mask = 0;\n"
        "    for (int i = 0; i < 6; ++i) mask |= 1ULL << cores[i].cpu;\n"
        "  }\n"
        "  cached.store(mask);\n"
        "  nacho_affinity_mask.store(mask);\n"
        "  return mask;\n"
        "}\n"
        "}  // namespace\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "void nacho_pin_current_thread_big_cores() {\n"
        "  if (!nacho_affinity_enabled.load(std::memory_order_relaxed)) {\n"
        "    return;\n"
        "  }\n"
        "#if defined(__linux__) || defined(__ANDROID__)\n"
        "  const unsigned long long mask = NachoBigCoreMask();\n"
        "  cpu_set_t set;\n"
        "  CPU_ZERO(&set);\n"
        "  for (int cpu = 0; cpu < 64; ++cpu) {\n"
        "    if (mask & (1ULL << cpu)) CPU_SET(cpu, &set);\n"
        "  }\n"
        "  sched_setaffinity(0, sizeof(set), &set);  // refusal is fine\n"
        "#endif\n"
        "}\n"
        "\n"
        "namespace rex::system {\n",
        "nacho_pin_current_thread_big_cores() {",
    )
    # xthread needs sched.h + cstdio for the helper.
    text = xt.read_text()
    if "#include <sched.h>" not in text:
        text = text.replace("#include <cstring>\n",
                            "#include <cstdio>\n#include <cstring>\n"
                            "#include <sched.h>\n", 1)
        xt.write_text(text)
        print(f"patched: {xt} (includes)")
    replace_once(
        xt,
        "  if (rex::thread::logical_processor_count() >= 6) {\n"
        "    if (!REXCVAR_GET(ignore_thread_affinities)) {\n"
        "      thread_->set_affinity_mask(uint64_t(1) << cpu_index);\n"
        "    }\n"
        "  } else {\n",
        "  if (rex::thread::logical_processor_count() >= 6) {\n"
        "    if (!REXCVAR_GET(ignore_thread_affinities)) {\n"
        "      thread_->set_affinity_mask(uint64_t(1) << cpu_index);\n"
        "    } else if (nacho_affinity_enabled.load(\n"
        "                   std::memory_order_relaxed)) {\n"
        "      // NACHO_BRUTAL5: not the guest 1:1 pin (that lands on\n"
        "      // little cores), just keep guest threads off the A520s.\n"
        "      thread_->set_affinity_mask(NachoBigCoreMask());\n"
        "    }\n"
        "  } else {\n",
        "keep guest threads off the A520s",
    )
    # set_affinity_mask asserts on failure; Android cpusets can
    # refuse a mask outside the app cpuset. Never abort for affinity.
    tp_text = tp.read_text()
    if "NACHO_BRUTAL5 affinity refusal" not in tp_text:
        tp_text = tp_text.replace(
            "    if (sched_setaffinity(pthread_gettid_np(thread_), sizeof(cpu_set_t), &cpu_set) != 0) {\n"
            "      assert_always();\n"
            "    }\n",
            "    // NACHO_BRUTAL5 affinity refusal is not fatal (cpuset).\n"
            "    sched_setaffinity(pthread_gettid_np(thread_),\n"
            "                       sizeof(cpu_set_t), &cpu_set);\n",
        )
        tp.write_text(tp_text)
        print(f"patched: {tp} (affinity refusal)")

    # chrono for stage timers.
    for path in (cp, vcp):
        text = path.read_text()
        if "#include <chrono>" not in text:
            text = text.replace("#include <algorithm>\n",
                                "#include <algorithm>\n#include <chrono>\n", 1)
            path.write_text(text)
            print(f"patched: {path} (chrono)")

    # Frame gen only at cap>=60: at cap 30 it slept half an interval
    # on the guest present path and real fps fell 44-56 -> 22-29
    # (2026-12-16 log). Duplication is cadence smoothing, not speed.
    presenter = sdk / "src/ui/presenter.cpp"
    # debug3 supersedes this gate with async duplication (cap 30 ok);
    # on an already-debug3 tree the anchor is gone by design.
    if "NACHO_FRAMEGEN_ASYNC" in presenter.read_text():
        print(f"already patched (debug3): {presenter}")
        return
    replace_once(
        presenter,
        "    if (nacho_frame_gen.load(std::memory_order_relaxed) >= 2 && nacho_since_last_ns > 0 &&\n",
        "    if (nacho_frame_gen.load(std::memory_order_relaxed) >= 2 &&\n"
        "        nacho_fps_cap.load(std::memory_order_relaxed) >= 60 &&\n"
        "        nacho_since_last_ns > 0 &&\n",
        "nacho_fps_cap.load(std::memory_order_relaxed) >= 60",
    )

def patch_heat6(sdk: pathlib.Path) -> None:
    """Zandatsu cheap package + heat attack (2026-12-16, debug6).

    Device facts (debug5): mission locked 60 fps t=60-120 but cpu
    385-395% sustained = furnace; cp_ms_s=1000, draws_s~53k,
    regw_s~3.2M. RADV staged, probe died with "string pointer is
    null" at vulkan_instance.cpp:67 and fell back to system.

    1. RADV probe: dlerror() was called twice in one expression;
       the first call consumes the error, the second returns NULL,
       and fmt logged "string pointer is null" instead of the real
       dlopen failure. Store it once. Same for the dlsym failure.
    2. MMIO fast-path (Zandatsu 0007 concept): try the access-
       violation callback BEFORE QueryProtect, which parses all of
       /proc/self/maps (thousands of lines on Android) per watched
       fault. The maps check stays as the race fallback.
    3. Alloc commit fast-path (Zandatsu 0011 concept): on EEXIST
       (commit over a reservation) mprotect directly instead of
       IsRangeFullyMapped's full /proc/self/maps scan -- their
       profile: ~90% of 200-400 ms hitches.
    4. CP worker spin: 500 sched_yield iterations before sleeping
       on the write-ptr event that UpdateWritePointer already
       signals. 32 yields, then a 2 ms event wait (timeout only
       covers CallInThread, which does not signal the event).
    5. Presenter pacing yield-spin 1 ms -> 250 us per frame
       (~6% of a core at 60 fps down to ~1.5%).
    6. WaitMultiple broadcast: every Signal took the global mutex
       and notify_all even with zero WaitMultiple waiters. Gate on
       an atomic waiter count; the 50 ms cap remains the missed-
       notify safety net it already was.
    """
    # --- 1. RADV dlerror stored once ---
    vi = sdk / "src/ui/vulkan/vulkan_instance.cpp"
    replace_once(
        vi,
        '    REXLOG_ERROR("NACHO_DRIVER: dlopen failed: {} - falling back to system driver",\n'
        '                 dlerror() ? dlerror() : "unknown error");\n',
        '    // NACHO_HEAT6: dlerror() consumes the error; calling it twice\n'
        '    // made the second call return NULL ("string pointer is null"\n'
        '    // in the log instead of the real dlopen failure).\n'
        '    const char* nacho_dl_error = dlerror();\n'
        '    REXLOG_ERROR("NACHO_DRIVER: dlopen failed: {} - falling back to system driver",\n'
        '                 nacho_dl_error ? nacho_dl_error : "unknown error");\n',
        "nacho_dl_error",
    )
    replace_once(
        vi,
        '    REXLOG_ERROR("NACHO_DRIVER: no vk_icdGetInstanceProcAddr - falling back to system driver");\n',
        '    const char* nacho_dl_error = dlerror();\n'
        '    REXLOG_ERROR("NACHO_DRIVER: no vk_icdGetInstanceProcAddr ({}) - falling back to system driver",\n'
        '                 nacho_dl_error ? nacho_dl_error : "unknown error");\n',
        "no vk_icdGetInstanceProcAddr ({})",
    )

    # --- 2. MMIO callback before /proc/self/maps ---
    mmio = sdk / "src/system/mmio_handler.cpp"
    replace_once(
        mmio,
        "  if (!range) {\n"
        "    // Recheck if the pages are still protected (race condition - another thread\n"
        "    // clears the watch we just hit).\n"
        "    // Do this under the lock so we don't introduce another race condition.\n"
        "    auto lock = global_critical_region_.Acquire();\n"
        "    memory::PageAccess cur_access;\n"
        "    size_t page_length = memory::page_size();\n"
        "    memory::QueryProtect(fault_host_address, page_length, cur_access);\n"
        "    if (cur_access != memory::PageAccess::kNoAccess &&\n"
        "        (!is_write || cur_access != memory::PageAccess::kReadOnly)) {\n"
        "      // Another thread has cleared this watch. Abort.\n"
        "      return true;\n"
        "    }\n"
        "    // The address is not found within any range, so either a write watch or an\n"
        "    // actual access violation.\n"
        "    if (access_violation_callback_ &&\n"
        "        access_violation_callback_(std::move(lock), access_violation_callback_context_,\n"
        "                                   fault_host_address, is_write)) {\n"
        "      return true;\n"
        "    }\n",
        "  if (!range) {\n"
        "    auto lock = global_critical_region_.Acquire();\n"
        "    // NACHO_HEAT6 (Zandatsu 0007): try the callback first.\n"
        "    // QueryProtect parses all of /proc/self/maps; on Android that\n"
        "    // is thousands of lines per watched fault. The maps recheck\n"
        "    // below stays for the race where another thread cleared the\n"
        "    // watch and the callback declines.\n"
        "    if (access_violation_callback_ &&\n"
        "        access_violation_callback_(std::move(lock), access_violation_callback_context_,\n"
        "                                   fault_host_address, is_write)) {\n"
        "      return true;\n"
        "    }\n"
        "    memory::PageAccess cur_access;\n"
        "    size_t page_length = memory::page_size();\n"
        "    memory::QueryProtect(fault_host_address, page_length, cur_access);\n"
        "    if (cur_access != memory::PageAccess::kNoAccess &&\n"
        "        (!is_write || cur_access != memory::PageAccess::kReadOnly)) {\n"
        "      // Another thread has cleared this watch. Abort.\n"
        "      return true;\n"
        "    }\n",
        "NACHO_HEAT6 (Zandatsu 0007)",
    )

    # --- 3. Alloc commit without maps scan ---
    mem = sdk / "src/core/memory_posix.cpp"
    replace_once(
        mem,
        "    // Verify the entire range is mapped before using mprotect\n"
        "    if (IsRangeFullyMapped(base_address, length)) {\n"
        "      if (mprotect(base_address, length, static_cast<int>(prot_requested)) == 0) {\n"
        "        return base_address;\n"
        "      }\n"
        "    }\n",
        "    // NACHO_HEAT6 (Zandatsu 0011): mprotect directly. The old\n"
        "    // IsRangeFullyMapped check parsed all of /proc/self/maps on\n"
        "    // every commit-over-reservation; mprotect itself fails with\n"
        "    // ENOMEM if the range is not mapped.\n"
        "    if (mprotect(base_address, length, static_cast<int>(prot_requested)) == 0) {\n"
        "      return base_address;\n"
        "    }\n",
        "NACHO_HEAT6 (Zandatsu 0011)",
    )

    # --- 4. CP worker spin 500 yields -> 32 + event wait ---
    cp = sdk / "src/graphics/command_processor.cpp"
    replace_once(
        cp,
        "        if (loop_count > 500) {\n"
        "          const int wait_time_ms = 5;\n",
        "        // NACHO_HEAT6: UpdateWritePointer signals the event, so\n"
        "        // 500 sched_yield spins before sleeping was pure heat.\n"
        "        // Short spin for the common just-missed case, then block;\n"
        "        // the 2 ms timeout only covers CallInThread, which does\n"
        "        // not signal the event.\n"
        "        if (loop_count > 32) {\n"
        "          const int wait_time_ms = 2;\n",
        "NACHO_HEAT6: UpdateWritePointer signals",  # NACHO_ALFA9: stable marker (alfa8b changed 32->4)
    )

    # --- 5. Presenter pacing spin 1 ms -> 250 us ---
    presenter = sdk / "src/ui/presenter.cpp"
    replace_once(
        presenter,
        "    const auto spin_from =\n"
        "        nacho_next_deadline - std::chrono::milliseconds(1);\n",
        "    // NACHO_HEAT6: 250 us yield-spin, not 1 ms (~6% of a core\n"
        "    // at 60 fps was heat for cadence insurance we mostly do\n"
        "    // not need; sleep_until overshoot is sub-ms here).\n"
        "    const auto spin_from =\n"
        "        nacho_next_deadline - std::chrono::microseconds(250);\n",
        "microseconds(250)",
    )

    # --- 6. WaitMultiple broadcast only when someone waits ---
    tp = sdk / "src/core/threading_posix.cpp"
    replace_once(
        tp,
        "inline void NachoNotifyWaiters() {\n"
        "  std::lock_guard<std::mutex> lock(NachoWaitMutex());\n"
        "  NachoWaitCond().notify_all();\n"
        "}\n",
        "inline std::atomic<int>& NachoWaiterCount() {\n"
        "  static std::atomic<int> count{0};\n"
        "  return count;\n"
        "}\n"
        "inline void NachoNotifyWaiters() {\n"
        "  // NACHO_HEAT6: no WaitMultiple waiter, no global mutex +\n"
        "  // thundering-herd broadcast on every Signal.\n"
        "  if (NachoWaiterCount().load(std::memory_order_relaxed) == 0) {\n"
        "    return;\n"
        "  }\n"
        "  std::lock_guard<std::mutex> lock(NachoWaitMutex());\n"
        "  NachoWaitCond().notify_all();\n"
        "}\n",
        "NachoWaiterCount",
    )
    replace_once(
        tp,
        "      std::unique_lock<std::mutex> nacho_lock(NachoWaitMutex());\n"
        "      if (timeout == std::chrono::milliseconds::max()) {\n"
        "        NachoWaitCond().wait_for(nacho_lock,\n"
        "                                 std::chrono::milliseconds(50));\n"
        "      } else {\n"
        "        auto remaining =\n"
        "            std::chrono::duration_cast<std::chrono::milliseconds>(\n"
        "                end_time - now);\n"
        "        NachoWaitCond().wait_for(\n"
        "            nacho_lock,\n"
        "            std::min(remaining, std::chrono::milliseconds(50)));\n"
        "      }\n",
        "      NachoWaiterCount().fetch_add(1, std::memory_order_relaxed);\n"
        "      {\n"
        "        std::unique_lock<std::mutex> nacho_lock(NachoWaitMutex());\n"
        "        if (timeout == std::chrono::milliseconds::max()) {\n"
        "          NachoWaitCond().wait_for(nacho_lock,\n"
        "                                   std::chrono::milliseconds(50));\n"
        "        } else {\n"
        "          auto remaining =\n"
        "              std::chrono::duration_cast<std::chrono::milliseconds>(\n"
        "                  end_time - now);\n"
        "          NachoWaitCond().wait_for(\n"
        "              nacho_lock,\n"
        "              std::min(remaining, std::chrono::milliseconds(50)));\n"
        "        }\n"
        "      }\n"
        "      NachoWaiterCount().fetch_sub(1, std::memory_order_relaxed);\n",
        "NachoWaiterCount().fetch_add",
    )


def patch_heat6b(sdk: pathlib.Path) -> None:
    """Heat round part 2: descriptor reuse, counter batching, pace timer.

    Analysis of the debug5 log: ~883 draws/frame, ~53k single
    register writes/frame, CP at most 100 of the ~390 cpu points.
    UpdateBindings invalidated both texture/sampler descriptor sets
    on EVERY draw (upstream TODO), so up to 53k transient descriptor
    allocations + vkUpdateDescriptorSets + binds per second even
    when consecutive draws bind identical views/samplers.
    """
    vcp = sdk / "src/graphics/vulkan/command_processor.cpp"
    # Descriptor-reuse toggle global (main.cpp writes it).
    replace_once(
        vcp,
        'extern "C" std::atomic<unsigned long long> nacho_stat_const_skipped;\n',
        'extern "C" std::atomic<unsigned long long> nacho_stat_const_skipped;\n'
        'extern "C" __attribute__((visibility("default")))\n'
        'std::atomic<int> nacho_descriptor_reuse{1};\n',
        "nacho_descriptor_reuse",
    )
    # Capture previous descriptor bits before the unconditional
    # invalidation, and always resolve image infos so the signature
    # can be compared against the previous draw in this frame.
    replace_once(
        vcp,
        "  // TODO(Triang3l): Reuse texture and sampler bindings if not changed.\n"
        "  current_graphics_descriptor_set_values_up_to_date_ &=\n",
        "  // NACHO_HEAT6: descriptor-set reuse within the frame (the\n"
        "  // upstream TODO below). Signature = shaders + pipeline layout\n"
        "  // + resolved image views/samplers; identical signature means\n"
        "  // the previous draw's transient sets are still exactly right.\n"
        "  const uint32_t nacho_prev_desc_bits =\n"
        "      current_graphics_descriptor_set_values_up_to_date_;\n"
        "  current_graphics_descriptor_set_values_up_to_date_ &=\n",
        "nacho_prev_desc_bits",
    )
    replace_once(
        vcp,
        "  bool write_vertex_textures =\n"
        "      (texture_count_vertex || sampler_count_vertex) &&\n"
        "      !(current_graphics_descriptor_set_values_up_to_date_ &\n"
        "        (UINT32_C(1) << SpirvShaderTranslator::kDescriptorSetTexturesVertex));\n"
        "  bool write_pixel_textures =\n"
        "      (texture_count_pixel || sampler_count_pixel) &&\n"
        "      !(current_graphics_descriptor_set_values_up_to_date_ &\n"
        "        (UINT32_C(1) << SpirvShaderTranslator::kDescriptorSetTexturesPixel));\n",
        "  bool write_vertex_textures =\n"
        "      (texture_count_vertex || sampler_count_vertex);\n"
        "  bool write_pixel_textures =\n"
        "      (texture_count_pixel || sampler_count_pixel);\n",
        "bool write_vertex_textures =\n      (texture_count_vertex || sampler_count_vertex);\n",
    )
    replace_once(
        vcp,
        "  // Write the new descriptor sets.\n",
        "  // NACHO_HEAT6: signature compare against the previous draw.\n"
        "  struct NachoDescCache {\n"
        "    uint64_t frame = 0;\n"
        "    const void* vs = nullptr;\n"
        "    const void* ps = nullptr;\n"
        "    const void* layout = nullptr;\n"
        "    std::vector<VkDescriptorImageInfo> infos;\n"
        "    uint32_t bits = 0;\n"
        "  };\n"
        "  static thread_local NachoDescCache nacho_desc_cache;\n"
        "  const uint32_t nacho_desc_bits =\n"
        "      (write_vertex_textures\n"
        "           ? (UINT32_C(1) << SpirvShaderTranslator::kDescriptorSetTexturesVertex)\n"
        "           : 0) |\n"
        "      (write_pixel_textures\n"
        "           ? (UINT32_C(1) << SpirvShaderTranslator::kDescriptorSetTexturesPixel)\n"
        "           : 0);\n"
        "  bool nacho_desc_hit = false;\n"
        "  if (nacho_descriptor_reuse.load(std::memory_order_relaxed) &&\n"
        "      nacho_desc_bits && nacho_desc_cache.bits == nacho_desc_bits &&\n"
        "      (nacho_prev_desc_bits & nacho_desc_bits) == nacho_desc_bits &&\n"
        "      nacho_desc_cache.frame == frame_current_ &&\n"
        "      nacho_desc_cache.vs == vertex_shader &&\n"
        "      nacho_desc_cache.ps == pixel_shader &&\n"
        "      nacho_desc_cache.layout == current_guest_graphics_pipeline_layout_ &&\n"
        "      nacho_desc_cache.infos.size() == descriptor_write_image_info_.size()) {\n"
        "    nacho_desc_hit = true;\n"
        "    for (size_t i = 0; i < descriptor_write_image_info_.size(); ++i) {\n"
        "      const VkDescriptorImageInfo& a = nacho_desc_cache.infos[i];\n"
        "      const VkDescriptorImageInfo& b = descriptor_write_image_info_[i];\n"
        "      if (a.sampler != b.sampler || a.imageView != b.imageView ||\n"
        "          a.imageLayout != b.imageLayout) {\n"
        "        nacho_desc_hit = false;\n"
        "        break;\n"
        "      }\n"
        "    }\n"
        "  }\n"
        "  if (nacho_desc_hit) {\n"
        "    write_vertex_textures = false;\n"
        "    write_pixel_textures = false;\n"
        "    current_graphics_descriptor_set_values_up_to_date_ |= nacho_desc_bits;\n"
        "    current_graphics_descriptor_sets_bound_up_to_date_ |= nacho_desc_bits;\n"
        "  } else {\n"
        "    nacho_desc_cache.frame = frame_current_;\n"
        "    nacho_desc_cache.vs = vertex_shader;\n"
        "    nacho_desc_cache.ps = pixel_shader;\n"
        "    nacho_desc_cache.layout = current_guest_graphics_pipeline_layout_;\n"
        "    nacho_desc_cache.infos = descriptor_write_image_info_;\n"
        "    nacho_desc_cache.bits = 0;  // committed at successful return\n"
        "  }\n"
        "\n"
        "  // Write the new descriptor sets.\n",
        "NachoDescCache",
    )
    replace_once(
        vcp,
        "  current_graphics_descriptor_sets_bound_up_to_date_ |= descriptor_sets_needed;\n"
        "\n"
        "  return true;\n"
        "}\n",
        "  current_graphics_descriptor_sets_bound_up_to_date_ |= descriptor_sets_needed;\n"
        "  if (!nacho_desc_hit) {\n"
        "    nacho_desc_cache.bits = nacho_desc_bits;\n"
        "  }\n"
        "\n"
        "  return true;\n"
        "}\n",
        "nacho_desc_cache.bits = nacho_desc_bits",
    )
    # Skip the constant copy when bits are identical (compare-only).
    for anchor_old, anchor_new, marker in (
        (
            "    memory::copy_and_swap(register_file_->values + start_index, base, num_registers);\n"
            "    if (frame_open_ && !nacho_unchanged) {\n",
            "    if (!nacho_unchanged) {\n"
            "      memory::copy_and_swap(register_file_->values + start_index, base, num_registers);\n"
            "    }\n"
            "    if (frame_open_ && !nacho_unchanged) {\n",
            "if (!nacho_unchanged) {\n      memory::copy_and_swap(register_file_->values + start_index, base, num_registers);\n    }\n    if (frame_open_",
        ),
        (
            "    memory::copy_and_swap(register_file_->values + start_index, base, num_registers);\n"
            "    if (!nacho_unchanged) {\n"
            "      current_constant_buffers_up_to_date_ &=\n",
            "    if (!nacho_unchanged) {\n"
            "      memory::copy_and_swap(register_file_->values + start_index, base, num_registers);\n"
            "      current_constant_buffers_up_to_date_ &=\n",
            "memory::copy_and_swap(register_file_->values + start_index, base, num_registers);\n      current_constant_buffers_up_to_date_",
        ),
        (
            "    memory::copy_and_swap(register_file_->values + start_index, base, num_registers);\n"
            "    if (nacho_changed_dwords) {\n",
            "    if (nacho_changed_dwords) {\n"
            "      memory::copy_and_swap(register_file_->values + start_index, base, num_registers);\n",
            "if (nacho_changed_dwords) {\n      memory::copy_and_swap",
        ),
    ):
        replace_once(vcp, anchor_old, anchor_new, marker)
    # Batch the draw counter (atomic RMW per draw -> per 64 draws).
    replace_once(
        vcp,
        "  nacho_stat_draws.fetch_add(1, std::memory_order_relaxed);  // NACHO_RENDERER_CPU\n",
        "  {  // NACHO_HEAT6: batched counter, flushed every 64 draws.\n"
        "    static thread_local unsigned int nacho_draw_batch = 0;\n"
        "    if (++nacho_draw_batch >= 64) {\n"
        "      nacho_stat_draws.fetch_add(nacho_draw_batch,\n"
        "                                 std::memory_order_relaxed);\n"
        "      nacho_draw_batch = 0;\n"
        "    }\n"
        "  }\n",
        "nacho_draw_batch",
    )

    cp = sdk / "src/graphics/command_processor.cpp"
    # Batch reg-write counter + cache the debug-log gate (was a
    # GetLoggerRaw + should_log call on all ~3.2M writes/s).
    replace_once(
        cp,
        "  nacho_stat_reg_writes.fetch_add(1, std::memory_order_relaxed);\n"
        "  // NACHO_RENDERER_CPU: GetRegisterInfo walks a 3,443-case switch;\n"
        "  // only pay it when the debug line would actually print.\n"
        "  if (auto* nacho_logger = ::rex::GetLoggerRaw(::rex::log::gpu());\n"
        "      nacho_logger && nacho_logger->should_log(spdlog::level::debug) &&\n"
        "      !regs.GetRegisterInfo(index)) {\n",
        "  {  // NACHO_HEAT6: batched counter, flushed every 1024 writes.\n"
        "    static thread_local unsigned int nacho_reg_batch = 0;\n"
        "    if (++nacho_reg_batch >= 1024) {\n"
        "      nacho_stat_reg_writes.fetch_add(nacho_reg_batch,\n"
        "                                      std::memory_order_relaxed);\n"
        "      nacho_reg_batch = 0;\n"
        "    }\n"
        "  }\n"
        "  // NACHO_RENDERER_CPU: GetRegisterInfo walks a 3,443-case switch;\n"
        "  // only pay it when the debug line would actually print.\n"
        "  // NACHO_HEAT6: the gate itself is cached (log level is set at\n"
        "  // startup); GetLoggerRaw per write was its own hot spot.\n"
        "  static std::atomic<int> nacho_gpu_debug{-1};\n"
        "  int nacho_debug = nacho_gpu_debug.load(std::memory_order_relaxed);\n"
        "  if (nacho_debug < 0) {\n"
        "    auto* nacho_logger = ::rex::GetLoggerRaw(::rex::log::gpu());\n"
        "    nacho_debug = (nacho_logger &&\n"
        "                   nacho_logger->should_log(spdlog::level::debug))\n"
        "                      ? 1\n"
        "                      : 0;\n"
        "    nacho_gpu_debug.store(nacho_debug, std::memory_order_relaxed);\n"
        "  }\n"
        "  if (nacho_debug && !regs.GetRegisterInfo(index)) {\n",
        "nacho_gpu_debug",
    )

    # Pace timer: cp_ms_s includes the present pacing sleep, so it
    # read 1000 even if CP work was far less. Split it out.
    presenter = sdk / "src/ui/presenter.cpp"
    replace_once(
        presenter,
        'extern "C" std::atomic<unsigned long long> nacho_frame_max_ns{0};\n',
        'extern "C" std::atomic<unsigned long long> nacho_frame_max_ns{0};\n'
        'extern "C" __attribute__((visibility("default")))\n'
        'std::atomic<unsigned long long> nacho_stage_pace_ns{0};\n',
        "nacho_stage_pace_ns",
    )
    replace_once(
        presenter,
        "  if (nacho_next_deadline > now) {\n",
        "  if (nacho_next_deadline > now) {\n"
        "    const auto nacho_pace_start = std::chrono::steady_clock::now();\n",
        "nacho_pace_start",
    )
    replace_once(
        presenter,
        "    while (std::chrono::steady_clock::now() < nacho_next_deadline) {\n"
        "      std::this_thread::yield();\n"
        "    }\n"
        "  }\n",
        "    while (std::chrono::steady_clock::now() < nacho_next_deadline) {\n"
        "      std::this_thread::yield();\n"
        "    }\n"
        "    nacho_stage_pace_ns.fetch_add(\n"
        "        std::chrono::duration_cast<std::chrono::nanoseconds>(\n"
        "            std::chrono::steady_clock::now() - nacho_pace_start)\n"
        "            .count(),\n"
        "        std::memory_order_relaxed);\n"
        "  }\n",
        "nacho_stage_pace_ns.fetch_add",
    )


def patch_debug2(sdk: pathlib.Path) -> None:
    """First S24 FE test fixes (2026-12-16, debug2).

    1. RADV namespace dlopen: plain dlopen of vulkan.radeon.so fails
       with 'library "libhardware.so" not found in namespace clns-9'
       -- libhardware is a vendor lib the app namespace cannot see.
       Apps that load custom drivers (Eden/Winlator via
       adrenotools) create a linker namespace for the driver and
       link the vendor/system libs into it. The namespace APIs are
       not in the NDK stubs, so resolve them at runtime via dlsym
       and log every step; any failure keeps the clean fallback to
       the system driver.
    2. Boot instrumentation: log the first 200 NtCreateFile opens
       (path + status) at info level. The first test log had zero
       guest file opens visible, which hid where boot stopped.
    3. Clean exit after guest termination on Android: teardown
       aborted inside the Samsung Vulkan driver
       (VulkanImmediateDrawer dtor) after "Execution complete",
       producing a misleading crash file. Flush and hard-exit,
       same as OnClosing already does.
    """
    # --- 1. RADV namespace dlopen ---
    vi = sdk / "src/ui/vulkan/vulkan_instance.cpp"
    replace_once(
        vi,
        '#ifndef _WIN32\n#include <dlfcn.h>  // NACHO_DRIVER\n#endif\n',
        '#ifndef _WIN32\n#include <dlfcn.h>  // NACHO_DRIVER\n#endif\n'
        '#if defined(__ANDROID__)\n#include <android/dlext.h>  // NACHO_DRIVER_NS\n#endif\n',
        "NACHO_DRIVER_NS",
    )
    helper = r"""
// NACHO_DRIVER_NS: load the custom ICD, retrying inside a dedicated
// linker namespace when plain dlopen cannot see vendor libs
// (libhardware.so). Namespace APIs are resolved at runtime because
// they are not in the NDK stubs.
void* NachoDlopenDriver(const char* path) {
#if defined(__ANDROID__)
  if (void* handle = dlopen(path, RTLD_NOW | RTLD_LOCAL)) {
    return handle;
  }
  const char* plain_error = dlerror();
  REXLOG_INFO("NACHO_DRIVER: plain dlopen failed ({}), trying linker namespace",
              plain_error ? plain_error : "unknown error");
  struct NachoNamespace;
  using CreateNamespaceFn = NachoNamespace* (*)(const char*, const char*,
                                                const char*, uint64_t,
                                                const char*, NachoNamespace*);
  using LinkNamespacesFn = bool (*)(NachoNamespace*, NachoNamespace*,
                                    const char*);
  using GetExportedNamespaceFn = NachoNamespace* (*)(const char*);
  auto resolve = [](const char* name) -> void* {
    if (void* sym = dlsym(RTLD_DEFAULT, name)) {
      return sym;
    }
    for (const char* lib : {"libdl.so", "libdl_android.so"}) {
      if (void* handle = dlopen(lib, RTLD_NOW | RTLD_LOCAL)) {
        if (void* sym = dlsym(handle, name)) {
          return sym;
        }
      }
    }
    return nullptr;
  };
  const auto create_namespace = reinterpret_cast<CreateNamespaceFn>(
      resolve("android_create_namespace"));
  const auto link_namespaces = reinterpret_cast<LinkNamespacesFn>(
      resolve("android_link_namespaces"));
  const auto get_exported_namespace =
      reinterpret_cast<GetExportedNamespaceFn>(
          resolve("android_get_exported_namespace"));
  if (!create_namespace) {
    REXLOG_ERROR("NACHO_DRIVER: android_create_namespace unavailable");
    return nullptr;
  }
  std::string driver_dir = path;
  const size_t slash = driver_dir.rfind('/');
  if (slash != std::string::npos) {
    driver_dir.resize(slash);
  }
  // ANDROID_NAMESPACE_TYPE_SHARED = 2 (bionic dlext_namespaces.h).
  NachoNamespace* ns = create_namespace(
      "nacho_custom_driver", driver_dir.c_str(), driver_dir.c_str(), 2,
      "/system/lib64:/vendor/lib64:/odm/lib64:/system_ext/lib64", nullptr);
  if (!ns) {
    const char* error = dlerror();
    REXLOG_ERROR("NACHO_DRIVER: android_create_namespace failed ({})",
                 error ? error : "unknown error");
    return nullptr;
  }
  if (link_namespaces && get_exported_namespace) {
    const char* shared_libs =
        "libc.so:libm.so:libdl.so:liblog.so:libc++.so:libandroid.so:"
        "libnativewindow.so:libsync.so:libhardware.so:libhidlbase.so:"
        "libutils.so:libcutils.so:libbase.so:libvndksupport.so:"
        "libgralloc_extra.so:libion.so:libdmabufheap.so";
    for (const char* exported : {"sphal", "default", "vndk"}) {
      if (NachoNamespace* from = get_exported_namespace(exported)) {
        const bool linked = link_namespaces(ns, from, shared_libs);
        REXLOG_INFO("NACHO_DRIVER: link namespace from '{}': {}",
                    exported, linked ? "ok" : "failed");
      }
    }
  }
  android_dlextinfo info{};
  info.flags = ANDROID_DLEXT_USE_NAMESPACE;
  info.library_namespace = reinterpret_cast<android_namespace_t*>(ns);
  void* handle = android_dlopen_ext(path, RTLD_NOW | RTLD_LOCAL, &info);
  if (!handle) {
    const char* error = dlerror();
    REXLOG_ERROR("NACHO_DRIVER: namespace dlopen failed ({})",
                 error ? error : "unknown error");
  } else {
    REXLOG_INFO("NACHO_DRIVER: custom driver loaded via linker namespace");
  }
  return handle;
#else
  return dlopen(path, RTLD_NOW | RTLD_LOCAL);
#endif
}
"""
    replace_once(
        vi,
        "// Probe the custom ICD and, on success, wire it into `ifn` in place of\n",
        helper + "// Probe the custom ICD and, on success, wire it into `ifn` in place of\n",
        "NachoDlopenDriver",
    )
    replace_once(
        vi,
        "  void* handle = dlopen(nacho_vulkan_driver_path, RTLD_NOW | RTLD_LOCAL);\n",
        "  void* handle = NachoDlopenDriver(nacho_vulkan_driver_path);\n",
        "void* handle = NachoDlopenDriver",
    )

    # --- 2. NtCreateFile boot log (first 200 opens) ---
    io = sdk / "src/kernel/xboxkrnl/xboxkrnl_io.cpp"
    replace_once(
        io,
        "#include <rex/thread/mutex.h>\n",
        "#include <rex/thread/mutex.h>\n#include <atomic>  // NACHO_BOOT_LOG\n",
        "NACHO_BOOT_LOG",
    )
    replace_once(
        io,
        "  object_ref<XFile> file = nullptr;\n",
        "  {  // NACHO_BOOT_LOG: first 200 guest opens at info level.\n"
        "    static std::atomic<int> nacho_boot_opens{0};\n"
        "    if (nacho_boot_opens.fetch_add(1) < 200) {\n"
        "      REXLOG_INFO(\"NACHO_BOOT: NtCreateFile {} -> {:#x}\", target_path,\n"
        "                  uint32_t(result));\n"
        "    }\n"
        "  }\n"
        "  object_ref<XFile> file = nullptr;\n",
        "NACHO_BOOT: NtCreateFile",
    )

    # --- 3. Clean hard exit after guest termination (Android) ---
    app = sdk / "src/ui/rex_app.cpp"
    replace_once(
        app,
        '      REXLOG_INFO("Execution complete");\n',
        '      REXLOG_INFO("Execution complete");\n'
        "#if defined(__ANDROID__)\n"
        "      // NACHO_CLEAN_EXIT: teardown aborts inside the Samsung\n"
        "      // Vulkan driver (VulkanImmediateDrawer dtor); flush and\n"
        "      // hard-exit like OnClosing does. The OS reclaims the rest.\n"
        "      rex::FlushLogging();\n"
        "      std::_Exit(0);\n"
        "#endif\n",
        "NACHO_CLEAN_EXIT",
    )

def patch_debug3(sdk: pathlib.Path) -> None:
    """Second S24 FE test fixes (2026-12-16, debug3).

    Device facts (rev2-log_49): the game RAN, but entered the
    demo/trial flow (stage s0500, advanced spawn, no cell, no
    opening cutscene), menu locked 30 fps, gameplay fell to
    ~13 fps with fence_ms_s ~900 / cp_ms_s ~1000, and the log
    carried 1,368 'Recovered stale physical page protection'
    warnings written to /sdcard while playing.

    1. Trial flow: s0500 is the demo variant of Claire's prison
       (same map as s0100, cut script, EpisodeEndTrial.arc in the
       package). No save existed (first gameplay session, zero
       save/content opens in the boot log), so the game decided
       it was not owned. main.cpp already sets
       license_mask=4294967295, but that travels through the
       cvar registry, which lives in rexcore OBJECT code linked
       into more than one .so -- the same duplicate-copy class
       that ate the RADV driver path. Grant the full mask (and
       privileges) directly in the XAM entry points, where the
       guest actually reads them, and log license/enumerator/
       privilege decisions at info so the next log proves which
       branch the game took. This is the bring-your-own-copy
       full-game report the port already intended.
    2. Stale-protection flood: every recovered write-watch fault
       logged a warning line to storage. 1,368 lines in one
       session is pure IO/CPU/heat on the frame path. Count and
       rate-limit like the other spam patches; the recovery
       itself is unchanged.
    3. Frame generation at cap 30: duplication pacing was gated
       to cap>=60 because it slept half an interval ON the guest
       present thread, and at cap 30 that 16.7 ms sleep ate the
       frame budget (Trials: real fps fell to 22-29). Here the
       target IS 30, so 30->60 duplication is the use case.
       Move the duplicate to a detached thread that sleeps half
       an interval off the guest path, then presents under a
       paint mutex that also serializes the real present, and
       only if no newer real frame arrived meanwhile (sequence
       check) and no duplicate is already pending. Still
       duplication, NOT interpolation: no motion vectors and no
       previous-frame blend exist in this present path.
    """
    # --- 1. Full license mask + privileges, logged ---
    xc = sdk / "src/kernel/xam/xam_content.cpp"
    replace_once(
        xc,
        "  *mask_ptr = REXCVAR_GET(license_mask);\n",
        "  // NACHO_FULL_LICENSE: this title compares mask == 1 exactly\n"
        "  // (0x82A3E12C cmplwi 1; STFS license_bits=1). 0xFFFFFFFF\n"
        "  // failed and entered the demo flow (s0500) in alfa2/alfa3.\n"
        "  *mask_ptr = 1u;\n"
        "  REXKRNL_INFO(\"NACHO_LICENSE: XamContentGetLicenseMask -> \"\n"
        "               \"0x1 (cvar={:#x})\",\n"
        "               REXCVAR_GET(license_mask));\n",
        "NACHO_FULL_LICENSE",
    )
    replace_once(
        xc,
        '  REXKRNL_DEBUG("XamContentCreateEnumerator: added {} items to enumerator", e->item_count());\n',
        '  REXKRNL_INFO(\n'
        '      "NACHO_LICENSE: XamContentCreateEnumerator type={:#x} "\n'
        '      "flags={:#x} items={}",\n'
        "      content_type, content_flags, e->item_count());\n",
        "NACHO_LICENSE: XamContentCreateEnumerator",
    )
    xu = sdk / "src/kernel/xam/xam_user.cpp"
    replace_once(
        xu,
        "  // If we deny everything, games should hopefully not try to do stuff.\n"
        "  *out_value = 0;\n",
        "  // NACHO_FULL_LICENSE: second arg is a privilege ID (251/252),\n"
        "  // output compared == 1 by this title. Grant with 1.\n"
        "  *out_value = 1u;\n"
        "  REXKRNL_INFO(\"NACHO_LICENSE: XamUserCheckPrivilege user={} \"\n"
        "               \"privilege={} -> 1\",\n"
        "               user_index, mask);\n",
        "NACHO_FULL_LICENSE: second arg",
    )

    # --- 2. Stale-protection warning rate limit ---
    xm = sdk / "src/system/xmemory.cpp"
    replace_once(
        xm,
        '        REXSYS_WARN(\n'
        '            "Recovered stale physical page protection for guest {:08X} (host {:016X}, "\n'
        '            "guest_protect {:08X})",\n'
        "            virtual_address, static_cast<uint64_t>(page_base), guest_protect);\n",
        "        // NACHO_STALE_LOG_LIMIT: 1,368 of these in one session,\n"
        "        // each written to /sdcard while playing. Count instead.\n"
        "        static std::atomic<uint32_t> stale_logs{0};\n"
        "        const uint32_t stale_count = stale_logs.fetch_add(1) + 1;\n"
        "        if (stale_count <= 5 || stale_count % 1000 == 0) {\n"
        "          REXSYS_WARN(\n"
        '              "Recovered stale physical page protection for guest "\n'
        '              "{:08X} (host {:016X}, guest_protect {:08X}, count={})",\n'
        "              virtual_address, static_cast<uint64_t>(page_base),\n"
        "              guest_protect, stale_count);\n"
        "        }\n",
        "NACHO_STALE_LOG_LIMIT",
    )

    # --- 3. Async duplicate present (frame gen at cap 30) ---
    presenter = sdk / "src/ui/presenter.cpp"
    replace_once(
        presenter,
        "std::mutex nacho_pacing_mutex;\n",
        "std::mutex nacho_pacing_mutex;\n"
        "// NACHO_FRAMEGEN_ASYNC: serializes real vs duplicate presents;\n"
        "// sequence/pending guard against presenting a stale duplicate\n"
        "// after a newer real frame already landed.\n"
        "std::mutex nacho_paint_mutex;\n"
        "std::atomic<unsigned long long> nacho_frame_seq{0};\n"
        "std::atomic<bool> nacho_dup_pending{false};\n",
        "NACHO_FRAMEGEN_ASYNC: serializes",
    )
    old_block = (
        "  const auto nacho_interval = NachoPaceGuestFrame();  // NACHO_PACING\n"
        "  PaintResult result = PaintAndPresentImpl(execute_ui_drawers);\n"
        "  if (result == PaintResult::kPresented ||\n"
        "      result == PaintResult::kPresentedSuboptimal) {\n"
        "    nacho_present_count.fetch_add(1, std::memory_order_relaxed);\n"
        "    NachoRecordFrame();  // NACHO_FRAME_STATS\n"
        "    // NACHO_PACING frame generation 2x: duplicate present of the\n"
        "    // same guest output half an interval later. Duplication\n"
        "    // pacing only - no motion vectors, no blend (see patch).\n"
        "    static std::atomic<long long> nacho_last_present_ns{0};\n"
        "    const long long nacho_now_ns =\n"
        "        std::chrono::duration_cast<std::chrono::nanoseconds>(\n"
        "            std::chrono::steady_clock::now().time_since_epoch())\n"
        "            .count();\n"
        "    const long long nacho_since_last_ns = nacho_now_ns -\n"
        "        nacho_last_present_ns.exchange(nacho_now_ns);\n"
        "    if (nacho_frame_gen.load(std::memory_order_relaxed) >= 2 &&\n"
        "        nacho_fps_cap.load(std::memory_order_relaxed) >= 60 &&\n"
        "        nacho_since_last_ns > 0 &&\n"
        "        nacho_since_last_ns < std::chrono::duration_cast<\n"
        "            std::chrono::nanoseconds>(nacho_interval * 3 / 2)\n"
        "                .count() &&\n"
        "        nacho_interval.count() > 0) {\n"
        "      std::this_thread::sleep_for(nacho_interval / 2);\n"
        "      const PaintResult nacho_dup =\n"
        "          PaintAndPresentImpl(execute_ui_drawers);\n"
        "      if (nacho_dup == PaintResult::kPresented ||\n"
        "          nacho_dup == PaintResult::kPresentedSuboptimal) {\n"
        "        nacho_present_count.fetch_add(1, std::memory_order_relaxed);\n"
        "        nacho_generated_count.fetch_add(1, std::memory_order_relaxed);\n"
        "      }\n"
        "    }\n"
        "  }\n"
    )
    new_block = (
        "  const auto nacho_interval = NachoPaceGuestFrame();  // NACHO_PACING\n"
        "  PaintResult result;\n"
        "  {\n"
        "    // NACHO_FRAMEGEN_ASYNC: serialize against the duplicate\n"
        "    // thread below; PaintAndPresentImpl is not concurrent-safe.\n"
        "    std::lock_guard<std::mutex> nacho_paint_lock(nacho_paint_mutex);\n"
        "    result = PaintAndPresentImpl(execute_ui_drawers);\n"
        "  }\n"
        "  if (result == PaintResult::kPresented ||\n"
        "      result == PaintResult::kPresentedSuboptimal) {\n"
        "    nacho_present_count.fetch_add(1, std::memory_order_relaxed);\n"
        "    NachoRecordFrame();  // NACHO_FRAME_STATS\n"
        "    // NACHO_FRAMEGEN_ASYNC frame generation 2x: duplicate present\n"
        "    // of the same guest output half an interval later, from a\n"
        "    // detached thread so the guest present path never sleeps\n"
        "    // (at cap 30 the old in-path 16.7 ms sleep ate the frame\n"
        "    // budget). Duplication pacing only - no motion vectors, no\n"
        "    // blend, no interpolation (see patch). Works at cap 30\n"
        "    // (30->60 cadence), the Revelations 2 target.\n"
        "    static std::atomic<long long> nacho_last_present_ns{0};\n"
        "    const long long nacho_now_ns =\n"
        "        std::chrono::duration_cast<std::chrono::nanoseconds>(\n"
        "            std::chrono::steady_clock::now().time_since_epoch())\n"
        "            .count();\n"
        "    const long long nacho_since_last_ns = nacho_now_ns -\n"
        "        nacho_last_present_ns.exchange(nacho_now_ns);\n"
        "    const unsigned long long nacho_seq =\n"
        "        nacho_frame_seq.fetch_add(1, std::memory_order_relaxed) + 1;\n"
        "    bool nacho_dup_expected = false;\n"
        "    if (nacho_frame_gen.load(std::memory_order_relaxed) >= 2 &&\n"
        "        nacho_since_last_ns > 0 &&\n"
        "        nacho_since_last_ns < std::chrono::duration_cast<\n"
        "            std::chrono::nanoseconds>(nacho_interval * 3 / 2)\n"
        "                .count() &&\n"
        "        nacho_interval.count() > 0 &&\n"
        "        nacho_dup_pending.compare_exchange_strong(\n"
        "            nacho_dup_expected, true, std::memory_order_relaxed)) {\n"
        "      const auto nacho_half = nacho_interval / 2;\n"
        "      std::thread([this, nacho_half, nacho_seq]() {\n"
        "        std::this_thread::sleep_for(nacho_half);\n"
        "        if (nacho_frame_seq.load(std::memory_order_relaxed) ==\n"
        "            nacho_seq) {\n"
        "          std::lock_guard<std::mutex> nacho_dup_lock(\n"
        "              nacho_paint_mutex);\n"
        "          if (nacho_frame_seq.load(std::memory_order_relaxed) ==\n"
        "              nacho_seq) {\n"
        "            const PaintResult nacho_dup =\n"
        "                PaintAndPresentImpl(false);\n"
        "            if (nacho_dup == PaintResult::kPresented ||\n"
        "                nacho_dup == PaintResult::kPresentedSuboptimal) {\n"
        "              nacho_present_count.fetch_add(\n"
        "                  1, std::memory_order_relaxed);\n"
        "              nacho_generated_count.fetch_add(\n"
        "                  1, std::memory_order_relaxed);\n"
        "            }\n"
        "          }\n"
        "        }\n"
        "        nacho_dup_pending.store(false, std::memory_order_relaxed);\n"
        "      }).detach();\n"
        "    }\n"
        "  }\n"
    )
    replace_once(presenter, old_block, new_block,
                 "NACHO_FRAMEGEN_ASYNC frame generation 2x")



def patch_alfa4(sdk: pathlib.Path) -> None:
    """Alfa4 round (professor: no more 'debug', builds are ALFA).

    1. License: alfa3 delivered 0xFFFFFFFF and still loaded the
       s0500 trial stage. Disassembly proved the game compares
       mask == 1 exactly (STFS license_bits=1); patch_debug3 now
       returns 1, privilege out=1, content-open license=1. Sign-in
       stays 1 (also compared ==1). Log content/sign-in calls.
    2. Variable rate shading (VK_KHR_fragment_shading_rate): the
       honest 480p-class lever on this renderer. draw_resolution
       scale is integer-only by EDRAM tile design (fractional breaks
       coverage/resolve/UV math), and shrinking viewport+scissor
       breaks post passes that sample the full RT. VRS 2x1/2x2 cuts
       fragment shading cost to ~640x720/~640x360 while geometry,
       resolves and UVs stay 720p-correct. Pipeline-state only (no
       dynamic state), cvar-gated, off unless the launcher asks.
    3. Boot log: always log .wmv opens (title cutscene stall) and
       raise the cap, so the press-button transition is visible.
    """
    # --- 1. License ==1 is in patch_debug3; sign-in stays 1 (the
    # game compares signin == 1 too, 0x8379F720). Log the calls. ---
    # Log content/sign-in calls.
    xam_user = sdk / "src/kernel/xam/xam_user.cpp"
    replace_once(
        xam_user,
        "u32 XamUserGetSigninState_entry(u32 user_index) {\n"
        "  uint32_t signin_state = 0;",
        "u32 XamUserGetSigninState_entry(u32 user_index) {\n"
        "  uint32_t signin_state = 0;  // NACHO_ALFA4_LOG",
        "NACHO_ALFA4_LOG",
    )
    text = xam_user.read_text()
    if "NACHO_LICENSE: XamUserGetSigninState" not in text:
        text = text.replace(
            "  return signin_state;\n}\n\ntypedef struct {",
            "  REXLOG_INFO(\"NACHO_LICENSE: XamUserGetSigninState({}) -> {}\",\n"
            "              user_index, signin_state);\n"
            "  return signin_state;\n}\n\ntypedef struct {",
            1)
        xam_user.write_text(text)
        print(f"patched: {xam_user} (signin log)")
    xam_content = sdk / "src/kernel/xam/xam_content.cpp"
    text = xam_content.read_text()
    if "NACHO_LICENSE: XamContentCreateEx" not in text:
        text = text.replace(
            "u32 XamContentCreateEx_entry(u32 user_index, mapped_string root_name, "
            "mapped_void content_data_ptr,\n"
            "                             u32 flags, mapped_u32 disposition_ptr, "
            "mapped_u32 license_mask_ptr,\n"
            "                             u32 cache_size, u64 content_size, "
            "mapped_void overlapped_ptr) {\n"
            "  return xeXamContentCreate(",
            "u32 XamContentCreateEx_entry(u32 user_index, mapped_string root_name, "
            "mapped_void content_data_ptr,\n"
            "                             u32 flags, mapped_u32 disposition_ptr, "
            "mapped_u32 license_mask_ptr,\n"
            "                             u32 cache_size, u64 content_size, "
            "mapped_void overlapped_ptr) {\n"
            "  {  // NACHO_ALFA4_LOG\n"
            "    auto* nacho_data = content_data_ptr.as<XCONTENT_DATA*>();\n"
            "    REXLOG_INFO(\n"
            "        \"NACHO_LICENSE: XamContentCreateEx user={} root={} type={:#x} \"\n"
            "        \"file={} flags={:#x}\",\n"
            "        user_index, root_name.value(),\n"
            "        uint32_t(XContentType(nacho_data->content_type)),\n"
            "        nacho_data->file_name(), flags);\n"
            "  }\n"
            "  return xeXamContentCreate(",
            1)
        xam_content.write_text(text)
        print(f"patched: {xam_content} (content log)")

    # --- 2. VRS device extension + feature ---
    device_h = sdk / "include/rex/ui/vulkan/device.h"
    replace_once(
        device_h,
        "    bool nullDescriptor = false;\n  };",
        "    bool nullDescriptor = false;\n\n"
        "    // VK_KHR_fragment_shading_rate (NACHO_ALFA4 VRS)\n\n"
        "    bool pipelineFragmentShadingRate = false;\n  };",
        "pipelineFragmentShadingRate",
    )
    replace_once(
        device_h,
        "    bool ext_EXT_robustness2 = false;",
        "    bool ext_EXT_robustness2 = false;\n"
        "    bool ext_KHR_fragment_shading_rate = false;  // NACHO_ALFA4",
        "ext_KHR_fragment_shading_rate",
    )
    device_cpp = sdk / "src/ui/vulkan/vulkan_device.cpp"
    replace_once(
        device_cpp,
        "      XE_UI_VULKAN_STRUCT_EXTENSION(EXT_robustness2)",
        "      XE_UI_VULKAN_STRUCT_EXTENSION(EXT_robustness2)\n"
        "      XE_UI_VULKAN_STRUCT_EXTENSION(KHR_fragment_shading_rate)  // NACHO_ALFA4",
        "KHR_fragment_shading_rate)  // NACHO_ALFA4",
    )
    replace_once(
        device_cpp,
        "  VulkanFeatures<VkPhysicalDeviceRobustness2FeaturesEXT,\n"
        "                 VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_ROBUSTNESS_2_FEATURES_EXT>\n"
        "      features_EXT_robustness2;",
        "  VulkanFeatures<VkPhysicalDeviceRobustness2FeaturesEXT,\n"
        "                 VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_ROBUSTNESS_2_FEATURES_EXT>\n"
        "      features_EXT_robustness2;\n"
        "  VulkanFeatures<VkPhysicalDeviceFragmentShadingRateFeaturesKHR,\n"
        "                 VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FRAGMENT_SHADING_RATE_FEATURES_KHR>\n"
        "      features_KHR_fragment_shading_rate;  // NACHO_ALFA4",
        "features_KHR_fragment_shading_rate",
    )
    replace_once(
        device_cpp,
        "    if (device->extensions_.ext_EXT_robustness2) {\n"
        "      features_EXT_robustness2.Link(supported_features_2, device_create_info);\n"
        "    }",
        "    if (device->extensions_.ext_EXT_robustness2) {\n"
        "      features_EXT_robustness2.Link(supported_features_2, device_create_info);\n"
        "    }\n"
        "    if (device->extensions_.ext_KHR_fragment_shading_rate) {  // NACHO_ALFA4\n"
        "      features_KHR_fragment_shading_rate.Link(supported_features_2,\n"
        "                                              device_create_info);\n"
        "    }",
        "features_KHR_fragment_shading_rate.Link",
    )
    replace_once(
        device_cpp,
        "  if (device->extensions_.ext_EXT_robustness2) {\n"
        "    if (with_gpu_emulation) {\n"
        "      XE_UI_VULKAN_FEATURE_2(features_EXT_robustness2, nullDescriptor)\n"
        "    }\n"
        "  }",
        "  if (device->extensions_.ext_EXT_robustness2) {\n"
        "    if (with_gpu_emulation) {\n"
        "      XE_UI_VULKAN_FEATURE_2(features_EXT_robustness2, nullDescriptor)\n"
        "    }\n"
        "  }\n\n"
        "  if (device->extensions_.ext_KHR_fragment_shading_rate) {  // NACHO_ALFA4\n"
        "    if (with_gpu_emulation) {\n"
        "      XE_UI_VULKAN_FEATURE_2(features_KHR_fragment_shading_rate,\n"
        "                             pipelineFragmentShadingRate)\n"
        "    }\n"
        "  }",
        "pipelineFragmentShadingRate)",
    )

    # --- 2b. VRS pipeline state + cvar ---
    pipe = sdk / "src/graphics/vulkan/pipeline_cache.cpp"
    replace_once(
        pipe,
        "REXCVAR_DEFINE_BOOL(vulkan_tessellation_wireframe, false, \"GPU/Vulkan\",",
        "REXCVAR_DEFINE_INT32(  // NACHO_ALFA4 VRS\n"
        "    vulkan_fragment_shading_rate, 0, \"GPU/Vulkan\",\n"
        "    \"Variable rate shading: 0=off, 1=2x1, 2=2x2, 3=4x2 \"\n"
        "    \"(fragment cost cut, geometry/resolve stay native)\")\n"
        "    .range(0, 3)\n"
        "    .lifecycle(rex::cvar::Lifecycle::kRequiresRestart);\n"
        "REXCVAR_DEFINE_BOOL(vulkan_tessellation_wireframe, false, \"GPU/Vulkan\",",
        "vulkan_fragment_shading_rate",
    )
    replace_once(
        pipe,
        "  VkGraphicsPipelineCreateInfo pipeline_create_info;\n"
        "  pipeline_create_info.sType = VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO;\n"
        "  pipeline_create_info.pNext = use_dynamic_rendering ? &pipeline_rendering_create_info : nullptr;",
        "  // NACHO_ALFA4 VRS: static fragment shading rate in the pipeline.\n"
        "  VkPipelineFragmentShadingRateStateCreateInfoKHR nacho_vrs_state = {};\n"
        "  const int32_t nacho_vrs = REXCVAR_GET(vulkan_fragment_shading_rate);\n"
        "  const bool nacho_vrs_on =\n"
        "      nacho_vrs > 0 && vulkan_device->extensions().ext_KHR_fragment_shading_rate &&\n"
        "      vulkan_device->properties().pipelineFragmentShadingRate;\n"
        "  if (nacho_vrs_on) {\n"
        "    nacho_vrs_state.sType =\n"
        "        VK_STRUCTURE_TYPE_PIPELINE_FRAGMENT_SHADING_RATE_STATE_CREATE_INFO_KHR;\n"
        "    nacho_vrs_state.fragmentSize.width = nacho_vrs == 3 ? 4 : 2;\n"
        "    nacho_vrs_state.fragmentSize.height = nacho_vrs == 1 ? 1 : 2;\n"
        "    nacho_vrs_state.combinerOps[0] =\n"
        "        VK_FRAGMENT_SHADING_RATE_COMBINER_OP_REPLACE_KHR;\n"
        "    nacho_vrs_state.combinerOps[1] =\n"
        "        VK_FRAGMENT_SHADING_RATE_COMBINER_OP_KEEP_KHR;\n"
        "    nacho_vrs_state.pNext =\n"
        "        use_dynamic_rendering ? &pipeline_rendering_create_info : nullptr;\n"
        "  }\n"
        "  VkGraphicsPipelineCreateInfo pipeline_create_info;\n"
        "  pipeline_create_info.sType = VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO;\n"
        "  pipeline_create_info.pNext =\n"
        "      nacho_vrs_on ? static_cast<const void*>(&nacho_vrs_state)\n"
        "                   : (use_dynamic_rendering ? &pipeline_rendering_create_info\n"
        "                                            : nullptr);",
        "nacho_vrs_state",
    )

    # --- 3. Boot log: always .wmv, cap 600 ---
    io = sdk / "src/kernel/xboxkrnl/xboxkrnl_io.cpp"
    replace_once(
        io,
        "  {  // NACHO_BOOT_LOG: first 200 guest opens at info level.\n"
        "    static std::atomic<int> nacho_boot_opens{0};\n"
        "    if (nacho_boot_opens.fetch_add(1) < 200) {",
        "  {  // NACHO_BOOT_LOG: first 600 guest opens + every .wmv (alfa4).\n"
        "    static std::atomic<int> nacho_boot_opens{0};\n"
        "    const bool nacho_is_wmv =\n"
        "        target_path.size() >= 4 &&\n"
        "        target_path.compare(target_path.size() - 4, 4, \".wmv\") == 0;\n"
        "    if (nacho_boot_opens.fetch_add(1) < 600 || nacho_is_wmv) {",
        "nacho_is_wmv",
    )


    # --- 4. Audio Worker on big cores (73-82% in alfa3 log) ---
    audio = sdk / "src/audio/audio_system.cpp"
    replace_once(
        audio,
        "void AudioSystem::WorkerThreadMain() {\n  // Initialize driver and ringbuffer.",
        "extern \"C\" void nacho_pin_current_thread_big_cores();  // NACHO_ALFA4\n"
        "void AudioSystem::WorkerThreadMain() {\n"
        "  nacho_pin_current_thread_big_cores();  // NACHO_ALFA4\n"
        "  // Initialize driver and ringbuffer.",
        "nacho_pin_current_thread_big_cores();  // NACHO_ALFA4",
    )


    # --- 5. Content-open license == 1 (DLC episodes) ---
    xc = sdk / "src/kernel/xam/xam_content.cpp"
    replace_once(
        xc,
        "      *license_mask_ptr = content_license;\n",
        "      // NACHO_ALFA4: same ==1 comparison likely on DLC open.\n"
        "      *license_mask_ptr = 1u;\n"
        "      (void)content_license;\n",
        "NACHO_ALFA4: same ==1",
    )

    # --- 6. RADV loader route 2: __loader_* namespace escape ---
    vi = sdk / "src/ui/vulkan/vulkan_instance.cpp"
    text = vi.read_text()
    if "__loader_android_create_namespace" not in text:
        start = text.index("  struct NachoNamespace;")
        end = text.index("#else\n  return dlopen(path, RTLD_NOW | RTLD_LOCAL);")
        text = text[:start] + '  // Alfa4 route 2: private linker namespace via __loader_* symbols\n  // (libadrenotools/liblinkernsbypass mechanism). The unprefixed\n  // android_create_namespace lives in libdl_android.so, which apps\n  // cannot dlopen; the __loader_* implementation in ld-android.so is\n  // reachable through the libdl.so handle. caller_addr=&dlopen makes\n  // the new namespace a child of the system default namespace (the\n  // "escape"), not of the app classloader namespace that cannot see\n  // libhardware.so. Route 1 is the stub libhardware.so preload in\n  // main.cpp; this is the fallback if plain dlopen still fails.\n  struct NachoNamespace;\n  using CreateNamespaceFn = NachoNamespace* (*)(const char*, const char*,\n                                                const char*, uint64_t,\n                                                const char*, NachoNamespace*,\n                                                const void*);\n  using LinkNamespacesFn = bool (*)(NachoNamespace*, NachoNamespace*,\n                                    const char*);\n  using LinkAllFn = bool (*)(NachoNamespace*, NachoNamespace*);\n  using GetExportedNamespaceFn = NachoNamespace* (*)(const char*);\n  void* libdl = dlopen("libdl.so", RTLD_NOW | RTLD_LOCAL);\n  if (!libdl) {\n    const char* error = dlerror();\n    REXLOG_ERROR("NACHO_DRIVER: dlopen(libdl.so) failed ({})",\n                 error ? error : "unknown error");\n    return nullptr;\n  }\n  auto resolve_loader = [&](const char* name) -> void* {\n    dlerror();\n    void* sym = dlsym(libdl, name);\n    const char* error = sym ? nullptr : dlerror();\n    REXLOG_INFO("NACHO_DRIVER: dlsym {} -> {} ({})", name,\n                sym ? "ok" : "missing", error ? error : "-");\n    return sym;\n  };\n  const auto create_namespace = reinterpret_cast<CreateNamespaceFn>(\n      resolve_loader("__loader_android_create_namespace"));\n  const auto link_namespaces = reinterpret_cast<LinkNamespacesFn>(\n      resolve_loader("__loader_android_link_namespaces"));\n  const auto link_all = reinterpret_cast<LinkAllFn>(\n      resolve_loader("__loader_android_link_namespaces_all_libs"));\n  const auto get_exported_namespace =\n      reinterpret_cast<GetExportedNamespaceFn>(\n          resolve_loader("__loader_android_get_exported_namespace"));\n  if (!create_namespace) {\n    REXLOG_ERROR("NACHO_DRIVER: __loader_android_create_namespace unavailable");\n    return nullptr;\n  }\n  std::string driver_dir = path;\n  const size_t slash = driver_dir.rfind(\'/\');\n  if (slash != std::string::npos) {\n    driver_dir.resize(slash);\n  }\n  const void* caller = reinterpret_cast<const void*>(&dlopen);\n  static NachoNamespace* default_copy = create_namespace(\n      "nacho_default_copy", nullptr, nullptr, 2, nullptr, nullptr, caller);\n  REXLOG_INFO("NACHO_DRIVER: default namespace copy -> {}",\n              default_copy ? "ok" : "failed");\n  NachoNamespace* sphal =\n      get_exported_namespace ? get_exported_namespace("sphal") : nullptr;\n  NachoNamespace* vndk =\n      get_exported_namespace ? get_exported_namespace("vndk") : nullptr;\n  REXLOG_INFO("NACHO_DRIVER: exported sphal={} vndk={}",\n              sphal ? "ok" : "null", vndk ? "ok" : "null");\n  NachoNamespace* parent = sphal ? sphal : default_copy;\n  const std::string paths =\n      driver_dir + ":/system/lib64:/vendor/lib64:/odm/lib64:/system_ext/lib64";\n  static NachoNamespace* ns = create_namespace(\n      "nacho_custom_driver", driver_dir.c_str(), paths.c_str(), 2, nullptr,\n      parent, caller);\n  if (!ns) {\n    const char* error = dlerror();\n    REXLOG_ERROR("NACHO_DRIVER: create namespace failed ({})",\n                 error ? error : "unknown error");\n    return nullptr;\n  }\n  if (link_all) {\n    if (default_copy) {\n      REXLOG_INFO("NACHO_DRIVER: link_all default_copy -> {}",\n                  link_all(ns, default_copy) ? "ok" : "failed");\n    }\n    if (sphal) {\n      REXLOG_INFO("NACHO_DRIVER: link_all sphal -> {}",\n                  link_all(ns, sphal) ? "ok" : "failed");\n    }\n    if (vndk) {\n      REXLOG_INFO("NACHO_DRIVER: link_all vndk -> {}",\n                  link_all(ns, vndk) ? "ok" : "failed");\n    }\n  }\n  if (link_namespaces) {\n    REXLOG_INFO("NACHO_DRIVER: link default libandroid/libc++ -> {}",\n                link_namespaces(ns, nullptr, "libandroid.so:libc++.so")\n                    ? "ok"\n                    : "failed");\n  }\n  android_dlextinfo info{};\n  info.flags = ANDROID_DLEXT_USE_NAMESPACE;\n  info.library_namespace = reinterpret_cast<android_namespace_t*>(ns);\n  void* handle = android_dlopen_ext(path, RTLD_NOW | RTLD_LOCAL, &info);\n  if (!handle) {\n    const char* error = dlerror();\n    REXLOG_ERROR("NACHO_DRIVER: namespace dlopen failed ({})",\n                 error ? error : "unknown error");\n  } else {\n    REXLOG_INFO("NACHO_DRIVER: custom driver loaded via linker namespace");\n  }\n  return handle;\n' + text[end:]
        vi.write_text(text)
        print(f"patched: {vi} (loader namespace)")


def patch_alfa5(sdk: pathlib.Path) -> None:
    """Alfa5 round (professor: runtime sync layer, ms counter, the
    13k draws; RADV is a bonus, not the fix).

    1. RADV probe was wrong, not the driver: vkEnumeratePhysicalDevices
       is an instance function; asking a Mesa ICD for it with
       instance=NULL returns NULL by specification, so alfa4 rejected
       a working driver. Second fatal bug behind it:
       vkEnumerateInstanceLayerProperties is a loader concept an ICD
       never answers, and Create() treated NULL as fatal with no
       fallback. Fix: NachoGipa wrapper emulating the loader bits,
       probe creates the instance before enumerating devices, each
       symbol logged separately, surface extensions verified while
       fallback is still possible.
    2. VRS effective-rate log: alfa4 had no line proving whether VRS
       actually engaged (cvar/ext/feature), so "no difference" was
       undiagnosable. Log once at first pipeline creation.
    """
    vi = sdk / "src/ui/vulkan/vulkan_instance.cpp"
    replace_once(
        vi,
        "#include <sstream>\n",
        "#include <cstring>  // NACHO_ALFA5\n#include <sstream>\n",
        "NACHO_ALFA5",
    )
    replace_once(
        vi,
        "PFN_vkGetInstanceProcAddr nacho_icd_gipa = nullptr;\n",
        "PFN_vkGetInstanceProcAddr nacho_icd_gipa = nullptr;\n"
        "// NACHO_ALFA5: loader emulation for a raw ICD. With instance=NULL\n"
        "// an ICD only answers the global functions; layer enumeration is\n"
        "// a loader concept Mesa never answers, and Create() treats NULL\n"
        "// as fatal with no fallback. Physical-device functions may also\n"
        "// live behind vk_icdGetPhysicalDeviceProcAddr (interface >= 5).\n"
        "using NachoGdpaFn = PFN_vkVoidFunction (*)(VkInstance, const char*);\n"
        "NachoGdpaFn nacho_icd_gdpa = nullptr;\n"
        "VkResult NachoEnumerateInstanceLayerProperties(\n"
        "    uint32_t* property_count, VkLayerProperties*) {\n"
        "  *property_count = 0;\n"
        "  return VK_SUCCESS;\n"
        "}\n"
        "PFN_vkVoidFunction NachoGipa(VkInstance instance, const char* name) {\n"
        "  if (!instance &&\n"
        "      std::strcmp(name, \"vkEnumerateInstanceLayerProperties\") == 0) {\n"
        "    return PFN_vkVoidFunction(&NachoEnumerateInstanceLayerProperties);\n"
        "  }\n"
        "  if (nacho_icd_gipa) {\n"
        "    if (PFN_vkVoidFunction fn = nacho_icd_gipa(instance, name)) {\n"
        "      return fn;\n"
        "    }\n"
        "  }\n"
        "  if (instance && nacho_icd_gdpa) {\n"
        "    return nacho_icd_gdpa(instance, name);\n"
        "  }\n"
        "  return nullptr;\n"
        "}\n",
        "NachoGipa",
    )
    replace_once(
        vi,
        "  if (const auto negotiate =\n"
        "          reinterpret_cast<VkResult (*)(uint32_t*)>(\n"
        "              dlsym(handle, \"vk_icdNegotiateLoaderICDInterfaceVersion\"))) {\n"
        "    uint32_t interface_version = 7;\n"
        "    negotiate(&interface_version);\n"
        "    REXLOG_INFO(\"NACHO_DRIVER: ICD interface version {}\", interface_version);\n"
        "  }\n"
        "  nacho_icd_gipa = gipa;  // so NachoDestroyInstance works for the probe\n",
        "  if (const auto negotiate =\n"
        "          reinterpret_cast<VkResult (*)(uint32_t*)>(\n"
        "              dlsym(handle, \"vk_icdNegotiateLoaderICDInterfaceVersion\"))) {\n"
        "    uint32_t interface_version = 7;\n"
        "    const VkResult negotiate_result = negotiate(&interface_version);\n"
        "    REXLOG_INFO(\"NACHO_DRIVER: negotiate result={} ICD interface version {}\",\n"
        "                int(negotiate_result), interface_version);\n"
        "    if (negotiate_result != VK_SUCCESS) {\n"
        "      dlclose(handle);\n"
        "      return false;\n"
        "    }\n"
        "  }\n"
        "  nacho_icd_gipa = gipa;  // so NachoDestroyInstance works for the probe\n"
        "  nacho_icd_gdpa = reinterpret_cast<NachoGdpaFn>(\n"
        "      dlsym(handle, \"vk_icdGetPhysicalDeviceProcAddr\"));\n"
        "  REXLOG_INFO(\"NACHO_DRIVER: vk_icdGetPhysicalDeviceProcAddr -> {}\",\n"
        "              nacho_icd_gdpa ? \"ok\" : \"missing\");\n",
        "negotiate result=",
    )
    replace_once(
        vi,
        "  const auto create_instance =\n"
        "      PFN_vkCreateInstance(gipa(nullptr, \"vkCreateInstance\"));\n"
        "  const auto enumerate_devices = PFN_vkEnumeratePhysicalDevices(\n"
        "      gipa(nullptr, \"vkEnumeratePhysicalDevices\"));\n"
        "  if (!create_instance || !enumerate_devices) {\n"
        "    REXLOG_ERROR(\"NACHO_DRIVER: missing vkCreateInstance/vkEnumeratePhysicalDevices - falling back to system driver\");\n"
        "    dlclose(handle);\n"
        "    return false;\n"
        "  }\n",
        "  // NACHO_ALFA5: with instance=NULL only the global functions exist;\n"
        "  // vkEnumeratePhysicalDevices resolves only after an instance.\n"
        "  const auto create_instance =\n"
        "      PFN_vkCreateInstance(gipa(nullptr, \"vkCreateInstance\"));\n"
        "  REXLOG_INFO(\"NACHO_DRIVER: gipa(null, vkCreateInstance) -> {}\",\n"
        "              create_instance ? \"ok\" : \"null\");\n"
        "  if (!create_instance) {\n"
        "    REXLOG_ERROR(\"NACHO_DRIVER: no vkCreateInstance - falling back to system driver\");\n"
        "    nacho_icd_gipa = nullptr;\n"
        "    nacho_icd_gdpa = nullptr;\n"
        "    dlclose(handle);\n"
        "    return false;\n"
        "  }\n",
        "gipa(null, vkCreateInstance)",
    )
    replace_once(
        vi,
        "  if (probe_result != VK_SUCCESS || !probe_instance) {\n"
        "    REXLOG_ERROR(\"NACHO_DRIVER: probe vkCreateInstance failed ({}) - falling back to system driver\",\n"
        "                 int(probe_result));\n"
        "    dlclose(handle);\n"
        "    return false;\n"
        "  }\n"
        "  uint32_t device_count = 0;\n",
        "  if (probe_result != VK_SUCCESS || !probe_instance) {\n"
        "    REXLOG_ERROR(\"NACHO_DRIVER: probe vkCreateInstance failed ({}) - falling back to system driver\",\n"
        "                 int(probe_result));\n"
        "    nacho_icd_gipa = nullptr;\n"
        "    nacho_icd_gdpa = nullptr;\n"
        "    dlclose(handle);\n"
        "    return false;\n"
        "  }\n"
        "  const auto enumerate_devices = PFN_vkEnumeratePhysicalDevices(\n"
        "      NachoGipa(probe_instance, \"vkEnumeratePhysicalDevices\"));\n"
        "  REXLOG_INFO(\"NACHO_DRIVER: gipa(probe, vkEnumeratePhysicalDevices) -> {}\",\n"
        "              enumerate_devices ? \"ok\" : \"null\");\n"
        "  if (!enumerate_devices) {\n"
        "    REXLOG_ERROR(\"NACHO_DRIVER: no vkEnumeratePhysicalDevices - falling back to system driver\");\n"
        "    NachoDestroyInstance(probe_instance, nullptr);\n"
        "    nacho_icd_gipa = nullptr;\n"
        "    nacho_icd_gdpa = nullptr;\n"
        "    dlclose(handle);\n"
        "    return false;\n"
        "  }\n"
        "  uint32_t device_count = 0;\n",
        "gipa(probe, vkEnumeratePhysicalDevices)",
    )
    replace_once(
        vi,
        "  if (!device_count) {\n"
        "    REXLOG_ERROR(\"NACHO_DRIVER: no physical device - falling back to system driver\");\n"
        "    NachoDestroyInstance(probe_instance, nullptr);\n"
        "    dlclose(handle);\n"
        "    return false;\n"
        "  }\n"
        "  VkPhysicalDevice probe_device = VK_NULL_HANDLE;\n",
        "  if (!device_count) {\n"
        "    REXLOG_ERROR(\"NACHO_DRIVER: no physical device - falling back to system driver\");\n"
        "    NachoDestroyInstance(probe_instance, nullptr);\n"
        "    nacho_icd_gipa = nullptr;\n"
        "    nacho_icd_gdpa = nullptr;\n"
        "    dlclose(handle);\n"
        "    return false;\n"
        "  }\n"
        "  VkPhysicalDevice probe_device = VK_NULL_HANDLE;\n",
        "nacho_icd_gdpa = nullptr;\n    dlclose(handle);\n    return false;\n  }\n  VkPhysicalDevice probe_device",
    )
    replace_once(
        vi,
        "  NachoDestroyInstance(probe_instance, nullptr);\n"
        "  nacho_driver_handle = handle;  // kept open for the process lifetime\n"
        "  ifn.vkGetInstanceProcAddr = gipa;\n",
        "  NachoDestroyInstance(probe_instance, nullptr);\n"
        "  // NACHO_ALFA5: the real instance needs Android surface extensions;\n"
        "  // verify while fallback is still possible, not inside Create().\n"
        "  {\n"
        "    bool has_surface = false;\n"
        "    bool has_android_surface = false;\n"
        "    if (const auto enumerate_extensions =\n"
        "            PFN_vkEnumerateInstanceExtensionProperties(\n"
        "                gipa(nullptr, \"vkEnumerateInstanceExtensionProperties\"))) {\n"
        "      uint32_t extension_count = 0;\n"
        "      enumerate_extensions(nullptr, &extension_count, nullptr);\n"
        "      std::vector<VkExtensionProperties> extensions(extension_count);\n"
        "      if (extension_count) {\n"
        "        enumerate_extensions(nullptr, &extension_count, extensions.data());\n"
        "      }\n"
        "      for (const auto& extension : extensions) {\n"
        "        has_surface |= std::strcmp(extension.extensionName,\n"
        "                                   VK_KHR_SURFACE_EXTENSION_NAME) == 0;\n"
        "        has_android_surface |=\n"
        "            std::strcmp(extension.extensionName,\n"
        "                        VK_KHR_ANDROID_SURFACE_EXTENSION_NAME) == 0;\n"
        "      }\n"
        "    }\n"
        "    REXLOG_INFO(\"NACHO_DRIVER: instance extensions surface={} android_surface={}\",\n"
        "                has_surface ? \"ok\" : \"missing\",\n"
        "                has_android_surface ? \"ok\" : \"missing\");\n"
        "    if (!has_surface || !has_android_surface) {\n"
        "      REXLOG_ERROR(\"NACHO_DRIVER: no Android surface support - falling back to system driver\");\n"
        "      nacho_icd_gipa = nullptr;\n"
        "      nacho_icd_gdpa = nullptr;\n"
        "      dlclose(handle);\n"
        "      return false;\n"
        "    }\n"
        "  }\n"
        "  nacho_driver_handle = handle;  // kept open for the process lifetime\n"
        "  ifn.vkGetInstanceProcAddr = &NachoGipa;\n",
        "instance extensions surface=",
    )

    # --- 2. VRS effective-rate log (once) ---
    pipe = sdk / "src/graphics/vulkan/pipeline_cache.cpp"
    replace_once(
        pipe,
        "  const bool nacho_vrs_on =\n"
        "      nacho_vrs > 0 && vulkan_device->extensions().ext_KHR_fragment_shading_rate &&\n"
        "      vulkan_device->properties().pipelineFragmentShadingRate;\n",
        "  const bool nacho_vrs_on =\n"
        "      nacho_vrs > 0 && vulkan_device->extensions().ext_KHR_fragment_shading_rate &&\n"
        "      vulkan_device->properties().pipelineFragmentShadingRate;\n"
        "  {  // NACHO_ALFA5: prove whether VRS engaged, once.\n"
        "    static std::atomic<bool> nacho_vrs_logged{false};\n"
        "    if (!nacho_vrs_logged.exchange(true, std::memory_order_relaxed)) {\n"
        "      REXLOG_INFO(\n"
        "          \"NACHO_VRS: cvar={} ext={} feature={} -> {}\", nacho_vrs,\n"
        "          vulkan_device->extensions().ext_KHR_fragment_shading_rate\n"
        "              ? \"ok\"\n"
        "              : \"missing\",\n"
        "          vulkan_device->properties().pipelineFragmentShadingRate\n"
        "              ? \"ok\"\n"
        "              : \"missing\",\n"
        "          nacho_vrs_on ? (nacho_vrs == 1   ? \"2x1\"\n"
        "                          : nacho_vrs == 3 ? \"4x2\"\n"
        "                                           : \"2x2\")\n"
        "                       : \"off\");\n"
        "    }\n"
        "  }\n",
        "NACHO_VRS: cvar=",
    )

    # --- 3. Sync layer: wait only the latest fence, cheap poll ---
    # The SDK's own TODO: a fence signal's first synchronization scope
    # includes all earlier submissions, so waiting the last fence is
    # sufficient; waiting N fences with VK_TRUE makes the driver poll
    # each. Polling with vkWaitForFences(timeout=0) is likewise the
    # expensive way to ask; vkGetFenceStatus is the cheap query.
    cp = sdk / "src/graphics/vulkan/command_processor.cpp"
    replace_once(
        cp,
        "    // Await in a blocking way if requested.\n"
        "    // TODO(Triang3l): Await only one fence. \"Fence signal operations that are\n"
        "    // defined by vkQueueSubmit additionally include in the first\n"
        "    // synchronization scope all commands that occur earlier in submission\n"
        "    // order.\"\n"
        "    VkResult wait_result =\n"
        "        dfn.vkWaitForFences(device, uint32_t(await_submission - submission_completed_),\n"
        "                            submissions_in_flight_fences_.data(), VK_TRUE, UINT64_MAX);\n",
        "    // Await in a blocking way if requested.\n"
        "    // NACHO_ALFA5: await only the latest fence. \"Fence signal\n"
        "    // operations that are defined by vkQueueSubmit additionally\n"
        "    // include in the first synchronization scope all commands that\n"
        "    // occur earlier in submission order\" -- waiting every fence\n"
        "    // just makes the driver poll each one (fence_ms_s 600-850 in\n"
        "    // the alfa4 heavy-area log).\n"
        "    VkResult wait_result = dfn.vkWaitForFences(\n"
        "        device, 1,\n"
        "        &submissions_in_flight_fences_[await_submission -\n"
        "                                       submission_completed_ - 1],\n"
        "        VK_TRUE, UINT64_MAX);\n",
        "NACHO_ALFA5: await only the latest fence",
    )
    replace_once(
        cp,
        "    VkResult fence_status =\n"
        "        dfn.vkWaitForFences(device, 1, &submissions_in_flight_fences_[fences_awaited], VK_TRUE, 0);\n",
        "    // NACHO_ALFA5: cheap status query instead of a zero-timeout wait.\n"
        "    VkResult fence_status =\n"
        "        dfn.vkGetFenceStatus(device, submissions_in_flight_fences_[fences_awaited]);\n",
        "NACHO_ALFA5: cheap status query",
    )

    # --- 4. Submission/render-pass counters for the perf log ---
    # alfa4 could not separate "GPU afogando em desenho" from "render
    # pass quebrado a cada submit": EndSubmission always ends the
    # render pass, and submit-per-primary-buffer multiplies both.
    # Count both so the next log prices them (submits_s, rpass_s).
    replace_once(
        cp,
        "extern \"C\" std::atomic<unsigned long long> nacho_stat_draws;\n"
        "extern \"C\" std::atomic<unsigned long long> nacho_stat_const_written;\n",
        "extern \"C\" std::atomic<unsigned long long> nacho_stat_draws;\n"
        "extern \"C\" std::atomic<unsigned long long> nacho_stat_submissions{0};  // NACHO_ALFA5\n"
        "extern \"C\" std::atomic<unsigned long long> nacho_stat_render_passes{0};  // NACHO_ALFA5\n"
        "extern \"C\" std::atomic<unsigned long long> nacho_stat_const_written;\n",
        "nacho_stat_submissions",
    )
    replace_once(
        cp,
        "bool VulkanCommandProcessor::EndSubmission(bool is_swap) {\n",
        "bool VulkanCommandProcessor::EndSubmission(bool is_swap) {\n"
        "  nacho_stat_submissions.fetch_add(1, std::memory_order_relaxed);  // NACHO_ALFA5\n",
        "nacho_stat_submissions.fetch_add",
    )
    replace_once(
        cp,
        "void VulkanCommandProcessor::EndRenderPass() {\n"
        "  assert_true(submission_open_);\n"
        "  if (!in_render_pass_) {\n"
        "    return;\n"
        "  }\n",
        "void VulkanCommandProcessor::EndRenderPass() {\n"
        "  assert_true(submission_open_);\n"
        "  if (!in_render_pass_) {\n"
        "    return;\n"
        "  }\n"
        "  nacho_stat_render_passes.fetch_add(1, std::memory_order_relaxed);  // NACHO_ALFA5\n",
        "nacho_stat_render_passes.fetch_add",
    )

    # --- 5. Submit coalescing (middle ground, launcher A/B) ---
    # Grouped submit starved the GPU until swap (alfa2 fence ~900);
    # submit-per-buffer breaks the render pass at every primary
    # buffer end. Coalesced: submit at primary-buffer end only when
    # at least N ms passed since the last coalesced submit, so the
    # GPU gets fed early without a render-pass break per buffer.
    # cvar nacho_submit_coalesce_ms: 0 = off (per-buffer), >0 = window.
    replace_once(
        cp,
        "REXCVAR_DEFINE_BOOL(vulkan_submit_on_primary_buffer_end, true, \"GPU/Vulkan\",",
        "REXCVAR_DEFINE_INT32(  // NACHO_ALFA5\n"
        "    nacho_submit_coalesce_ms, 0, \"GPU/Vulkan\",\n"
        "    \"Coalesce primary-buffer submits into this ms window \"\n"
        "    \"(0 = submit every buffer)\")\n"
        "    .range(0, 33)\n"
        "    .lifecycle(rex::cvar::Lifecycle::kRequiresRestart);\n"
        "REXCVAR_DEFINE_BOOL(vulkan_submit_on_primary_buffer_end, true, \"GPU/Vulkan\",",
        "nacho_submit_coalesce_ms",
    )
    replace_once(
        cp,
        "void VulkanCommandProcessor::OnPrimaryBufferEnd() {\n"
        "  if (REXCVAR_GET(vulkan_submit_on_primary_buffer_end) && submission_open_ &&\n"
        "      CanEndSubmissionImmediately()) {\n"
        "    EndSubmission(false);\n"
        "  }\n"
        "}\n",
        "void VulkanCommandProcessor::OnPrimaryBufferEnd() {\n"
        "  if (!REXCVAR_GET(vulkan_submit_on_primary_buffer_end) || !submission_open_ ||\n"
        "      !CanEndSubmissionImmediately()) {\n"
        "    return;\n"
        "  }\n"
        "  // NACHO_ALFA5 coalescing window (see cvar above).\n"
        "  const int32_t nacho_coalesce_ms = REXCVAR_GET(nacho_submit_coalesce_ms);\n"
        "  if (nacho_coalesce_ms > 0) {\n"
        "    static std::chrono::steady_clock::time_point nacho_last_submit{};\n"
        "    const auto nacho_now = std::chrono::steady_clock::now();\n"
        "    if (nacho_now - nacho_last_submit <\n"
        "        std::chrono::milliseconds(nacho_coalesce_ms)) {\n"
        "      return;\n"
        "    }\n"
        "    nacho_last_submit = nacho_now;\n"
        "  }\n"
        "  EndSubmission(false);\n"
        "}\n",
        "NACHO_ALFA5 coalescing window",
    )


    # --- 6. NACHO_LICENSE log spam rate-limit ---
    # Audit of the alfa4 log: 38,918 of 39,158 lines were
    # NACHO_LICENSE, formatted+written on guest threads every call.
    # That is heat and frame time for a diagnostic that already
    # answered its question. First 20 of each, then silence.
    for fname, sites in (
        ("src/kernel/xam/xam_content.cpp", (
            ("  REXKRNL_INFO(\"NACHO_LICENSE: XamContentGetLicenseMask -> \"\n"
             "               \"0x1 (cvar={:#x})\",\n"
             "               REXCVAR_GET(license_mask));\n",
             "  {  // NACHO_ALFA5 rate-limit\n"
             "    static std::atomic<int> nacho_license_log{0};\n"
             "    if (nacho_license_log.fetch_add(1, std::memory_order_relaxed) < 20) {\n"
             "      REXKRNL_INFO(\"NACHO_LICENSE: XamContentGetLicenseMask -> \"\n"
             "                   \"0x1 (cvar={:#x})\",\n"
             "                   REXCVAR_GET(license_mask));\n"
             "    }\n"
             "  }\n"),
            ("  REXKRNL_INFO(\n"
             "      \"NACHO_LICENSE: XamContentCreateEnumerator type={:#x} \"\n"
             "      \"flags={:#x} items={}\",\n"
             "      content_type, content_flags, e->item_count());\n",
             "  {  // NACHO_ALFA5 rate-limit\n"
             "    static std::atomic<int> nacho_license_log{0};\n"
             "    if (nacho_license_log.fetch_add(1, std::memory_order_relaxed) < 20) {\n"
             "      REXKRNL_INFO(\n"
             "          \"NACHO_LICENSE: XamContentCreateEnumerator type={:#x} \"\n"
             "          \"flags={:#x} items={}\",\n"
             "          content_type, content_flags, e->item_count());\n"
             "    }\n"
             "  }\n"),
        )),
        ("src/kernel/xam/xam_user.cpp", (
            ("  REXLOG_INFO(\"NACHO_LICENSE: XamUserGetSigninState({}) -> {}\",\n"
             "              user_index, signin_state);\n",
             "  {  // NACHO_ALFA5 rate-limit\n"
             "    static std::atomic<int> nacho_license_log{0};\n"
             "    if (nacho_license_log.fetch_add(1, std::memory_order_relaxed) < 20) {\n"
             "      REXLOG_INFO(\"NACHO_LICENSE: XamUserGetSigninState({}) -> {}\",\n"
             "                  user_index, signin_state);\n"
             "    }\n"
             "  }\n"),
            ("  REXKRNL_INFO(\"NACHO_LICENSE: XamUserCheckPrivilege user={} \"\n"
             "               \"privilege={} -> 1\",\n"
             "               user_index, mask);\n",
             "  {  // NACHO_ALFA5 rate-limit\n"
             "    static std::atomic<int> nacho_license_log{0};\n"
             "    if (nacho_license_log.fetch_add(1, std::memory_order_relaxed) < 20) {\n"
             "      REXKRNL_INFO(\"NACHO_LICENSE: XamUserCheckPrivilege user={} \"\n"
             "                   \"privilege={} -> 1\",\n"
             "                   user_index, mask);\n"
             "    }\n"
             "  }\n"),
        )),
    ):
        path = sdk / fname
        replace_once(
            path,
            "#include <rex/cvar.h>\n",
            "#include <atomic>  // NACHO_ALFA5\n#include <rex/cvar.h>\n",
            "NACHO_ALFA5",
        )
        for old, new in sites:
            # Marker must be unique per site: use the log text itself
            # plus the rate-limit wrapper that only exists after.
            lines = new.splitlines(True)
            marker = lines[2] + lines[3]
            replace_once(path, old, new, marker)

    # --- 7. Barriers counter (audit: barriers break render passes) ---
    replace_once(
        cp,
        "extern \"C\" std::atomic<unsigned long long> nacho_stat_render_passes{0};  // NACHO_ALFA5\n",
        "extern \"C\" std::atomic<unsigned long long> nacho_stat_render_passes{0};  // NACHO_ALFA5\n"
        "extern \"C\" std::atomic<unsigned long long> nacho_stat_barriers{0};  // NACHO_ALFA5\n",
        "nacho_stat_barriers",
    )
    replace_once(
        cp,
        "bool VulkanCommandProcessor::SubmitBarriers(bool force_end_render_pass) {\n"
        "  assert_true(submission_open_);\n"
        "  SplitPendingBarrier();\n"
        "  if (pending_barriers_.empty()) {\n",
        "bool VulkanCommandProcessor::SubmitBarriers(bool force_end_render_pass) {\n"
        "  assert_true(submission_open_);\n"
        "  SplitPendingBarrier();\n"
        "  if (!pending_barriers_.empty()) {  // NACHO_ALFA5\n"
        "    nacho_stat_barriers.fetch_add(pending_barriers_.size(),\n"
        "                                  std::memory_order_relaxed);\n"
        "  }\n"
        "  if (pending_barriers_.empty()) {\n",
        "nacho_stat_barriers.fetch_add",
    )



def patch_alfa6(sdk: pathlib.Path) -> None:
    """Alfa6 round (professor: picos correndo, calor +2 graus ao
    entrar, cutscenes; launcher premium + icone sao Java/assets).

    Log alfa5 audit: heavy area 28-30 fps fence~0, but ft_max
    60-116 ms every window, over33 27-47% -- variance, not mean
    saturation. CPU 427-463% heavy, main thread 99% always, Audio
    Worker 78-85% in light areas. Cutscene/menu-movie themselves
    run at a locked 30 (decode is guest code; host only uploads
    YUV via compute); the perceived title stall is the 70 s shader
    precompile. RADV loads but announces no Android surface --
    suspect is our libhardware stub hiding the real gralloc.
    """
    # --- 1. Counter visibility (submits/rpass/barriers were -1) ---
    # Defined without visibility("default") in librexgpu-xenos, so
    # main.cpp's dlsym never found them. Same bug class as before.
    cp = sdk / "src/graphics/vulkan/command_processor.cpp"
    replace_once(
        cp,
        'extern "C" std::atomic<unsigned long long> nacho_stat_submissions{0};  // NACHO_ALFA5\n'
        'extern "C" std::atomic<unsigned long long> nacho_stat_render_passes{0};  // NACHO_ALFA5\n'
        'extern "C" std::atomic<unsigned long long> nacho_stat_barriers{0};  // NACHO_ALFA5\n',
        'extern "C" __attribute__((visibility("default")))\n'
        'std::atomic<unsigned long long> nacho_stat_submissions{0};  // NACHO_ALFA6\n'
        'extern "C" __attribute__((visibility("default")))\n'
        'std::atomic<unsigned long long> nacho_stat_render_passes{0};  // NACHO_ALFA6\n'
        'extern "C" __attribute__((visibility("default")))\n'
        'std::atomic<unsigned long long> nacho_stat_barriers{0};  // NACHO_ALFA6\n',
        "nacho_stat_submissions{0};  // NACHO_ALFA6",
    )
    # New counters, defined next to the working ones (visibility!).
    gcp = sdk / "src/graphics/command_processor.cpp"
    replace_once(
        gcp,
        'extern "C" __attribute__((visibility("default"))) std::atomic<unsigned long long> nacho_stage_cp_ns{0};\n',
        'extern "C" __attribute__((visibility("default"))) std::atomic<unsigned long long> nacho_stage_cp_ns{0};\n'
        '// NACHO_ALFA6 spike pricing: texture upload bytes, video (YUV)\n'
        '// uploads = cutscene frames, pipeline drain wait, stale faults.\n'
        'extern "C" __attribute__((visibility("default"))) std::atomic<unsigned long long> nacho_stat_upload_bytes{0};\n'
        'extern "C" __attribute__((visibility("default"))) std::atomic<unsigned long long> nacho_stat_video_uploads{0};\n'
        'extern "C" __attribute__((visibility("default"))) std::atomic<unsigned long long> nacho_stat_pipeline_wait_ns{0};\n',
        "nacho_stat_upload_bytes{0}",
    )
    # Upload bytes at the memcpy site (streaming spike suspect).
    sm = sdk / "src/graphics/vulkan/shared_memory.cpp"
    replace_once(
        sm,
        "#include <algorithm>\n",
        "#include <algorithm>\n#include <atomic>  // NACHO_ALFA6\n",
        "NACHO_ALFA6",
    )
    replace_once(
        sm,
        "namespace rex::graphics::vulkan {\n",
        'extern "C" std::atomic<unsigned long long> nacho_stat_upload_bytes;  // NACHO_ALFA6\n'
        "\nnamespace rex::graphics::vulkan {\n",
        "nacho_stat_upload_bytes;  // NACHO_ALFA6",
    )
    replace_once(
        sm,
        "      std::memcpy(upload_buffer_mapping,\n"
        "                  memory().TranslatePhysical(upload_range_start << page_size_log2()),\n"
        "                  upload_buffer_size);\n",
        "      std::memcpy(upload_buffer_mapping,\n"
        "                  memory().TranslatePhysical(upload_range_start << page_size_log2()),\n"
        "                  upload_buffer_size);\n"
        "      nacho_stat_upload_bytes.fetch_add(upload_buffer_size,  // NACHO_ALFA6\n"
        "                                        std::memory_order_relaxed);\n",
        "nacho_stat_upload_bytes.fetch_add",
    )
    # Video uploads: YUV texture loads are cutscene/menu-movie frames.
    tc = sdk / "src/graphics/vulkan/texture_cache.cpp"
    replace_once(
        tc,
        "bool VulkanTextureCache::LoadTextureDataFromResidentMemoryImpl(Texture& texture, bool load_base,\n"
        "                                                               bool load_mips) {\n"
        "  VulkanTexture& vulkan_texture = static_cast<VulkanTexture&>(texture);\n"
        "  TextureKey texture_key = vulkan_texture.key();\n",
        'extern "C" std::atomic<unsigned long long> nacho_stat_video_uploads;  // NACHO_ALFA6\n'
        "bool VulkanTextureCache::LoadTextureDataFromResidentMemoryImpl(Texture& texture, bool load_base,\n"
        "                                                               bool load_mips) {\n"
        "  VulkanTexture& vulkan_texture = static_cast<VulkanTexture&>(texture);\n"
        "  TextureKey texture_key = vulkan_texture.key();\n"
        "  if (texture_key.format == xenos::TextureFormat::k_Cr_Y1_Cb_Y0_REP ||  // NACHO_ALFA6\n"
        "      texture_key.format == xenos::TextureFormat::k_Y1_Cr_Y0_Cb_REP) {\n"
        "    nacho_stat_video_uploads.fetch_add(1, std::memory_order_relaxed);\n"
        "  }\n",
        "nacho_stat_video_uploads.fetch_add",
    )
    # Stale page faults exposed (40/s in alfa5 gameplay).
    xm = sdk / "src/system/xmemory.cpp"
    replace_once(
        xm,
        "#include <rex/system/xtypes.h>\n",
        "#include <rex/system/xtypes.h>\n\n"
        "// NACHO_ALFA6: defined here (librexruntime) -- the graphics\n"
        "// command_processor lives in another .so librexruntime cannot see.\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_stale_faults{0};\n",
        "nacho_stat_stale_faults{0}",
    )
    replace_once(
        xm,
        "        static std::atomic<uint32_t> stale_logs{0};\n"
        "        const uint32_t stale_count = stale_logs.fetch_add(1) + 1;\n",
        "        static std::atomic<uint32_t> stale_logs{0};\n"
        "        const uint32_t stale_count = stale_logs.fetch_add(1) + 1;\n"
        "        {  // NACHO_ALFA6: expose for the perf line\n"
        '          extern std::atomic<unsigned long long>\n'
        "              nacho_stat_stale_faults __asm__(\"nacho_stat_stale_faults\");\n"
        "          nacho_stat_stale_faults.fetch_add(1,\n"
        "                                            std::memory_order_relaxed);\n"
        "        }\n",
        "nacho_stat_stale_faults.fetch_add",
    )

    # --- 2. Pacing: no catch-up short frame after a spike ---
    # A 55 ms frame was followed by a ~13 ms frame (deadline kept),
    # which reads as judder at a healthy average fps. Drop the
    # missed slot: rebase to now, next frame gets a full interval.
    pres = sdk / "src/ui/presenter.cpp"
    replace_once(
        pres,
        "  if (nacho_next_deadline < now - interval) {\n"
        "    nacho_next_deadline = now;\n"
        "  }\n",
        "  // NACHO_ALFA6: any missed deadline rebases; keeping it made\n"
        "  // the frame after a spike come out short (catch-up judder).\n"
        "  if (nacho_next_deadline < now) {\n"
        "    nacho_next_deadline = now;\n"
        "  }\n",
        "NACHO_ALFA6: any missed deadline rebases",
    )

    # --- 3. Pipeline creation must not drain on the CP/swap ---
    # EndSubmission helped create queued pipelines on the processor
    # thread AND waited for the workers: a new effect mid-run was a
    # synchronous vkCreateGraphicsPipelines inside the frame. The
    # draw already records the placeholder handle and the real one
    # swaps in on a later draw, so notify-only is safe; startup
    # loading keeps its path. Wait time is counter-priced.
    pipe = sdk / "src/graphics/vulkan/pipeline_cache.cpp"
    replace_once(
        pipe,
        "    if (startup_loading) {\n"
        "      creation_request_cond_.notify_one();\n"
        "    } else {\n"
        "      // Help worker threads on the processor thread to reduce warm-up latency.\n"
        "      CreateQueuedPipelinesOnProcessorThread();\n"
        "      bool await_creation_completion_event;\n"
        "      {\n"
        "        std::lock_guard<std::mutex> lock(creation_request_lock_);\n"
        "        // The queue is empty because of CreateQueuedPipelinesOnProcessorThread,\n"
        "        // only check in-flight creation by worker threads.\n"
        "        await_creation_completion_event = creation_threads_busy_ != 0;\n"
        "        if (await_creation_completion_event) {\n"
        "          creation_completion_event_->Reset();\n"
        "          creation_completion_set_event_ = true;\n"
        "        }\n"
        "      }\n"
        "      if (await_creation_completion_event) {\n"
        "        creation_request_cond_.notify_one();\n"
        "        rex::thread::Wait(creation_completion_event_.get(), false);\n"
        "      }\n"
        "    }\n",
        "    if (startup_loading) {\n"
        "      creation_request_cond_.notify_one();\n"
        "    } else {\n"
        "      // NACHO_ALFA6: notify only. Helping + waiting here put\n"
        "      // synchronous pipeline creation inside EndSubmission\n"
        "      // (spike when a new effect appears while running); the\n"
        "      // placeholder pipeline covers the draw until the real\n"
        "      // one lands. Wait time kept as a counter (should stay ~0).\n"
        '      extern std::atomic<unsigned long long>\n'
        "          nacho_stat_pipeline_wait_ns __asm__(\"nacho_stat_pipeline_wait_ns\");\n"
        "      const auto nacho_wait_start = std::chrono::steady_clock::now();\n"
        "      creation_request_cond_.notify_all();\n"
        "      nacho_stat_pipeline_wait_ns.fetch_add(\n"
        "          std::chrono::duration_cast<std::chrono::nanoseconds>(\n"
        "              std::chrono::steady_clock::now() - nacho_wait_start)\n"
        "              .count(),\n"
        "          std::memory_order_relaxed);\n"
        "    }\n",
        "NACHO_ALFA6: notify only",
    )
    # Coalesced submit was also blocked while pipelines created.
    replace_once(
        cp,
        "bool VulkanCommandProcessor::CanEndSubmissionImmediately() const {\n"
        "  return !submission_open_ || (!scratch_buffer_used_ && !pipeline_cache_->IsCreatingPipelines());\n"
        "}\n",
        "bool VulkanCommandProcessor::CanEndSubmissionImmediately() const {\n"
        "  // NACHO_ALFA6: pipeline creation no longer blocks submission\n"
        "  // (placeholder covers the draw; see pipeline_cache notify).\n"
        "  return !submission_open_ || !scratch_buffer_used_;\n"
        "}\n",
        "NACHO_ALFA6: pipeline creation no longer blocks",
    )
    # --- 4. Pipeline cache dump: 20 creations/30 s wrote 11-17 MB
    # to /sdcard 29 times during precompile (heat + hitch), and
    # both threads hashed to the same .thread0 file. 200/60 s and
    # a unique index per creation thread.
    replace_once(
        pipe,
        "  if (creations_since_save < 20 &&\n"
        "      now - last_save < std::chrono::seconds(30)) {\n",
        "  if (creations_since_save < 200 &&  // NACHO_ALFA6\n"
        "      now - last_save < std::chrono::seconds(60)) {\n",
        "creations_since_save < 200",
    )
    replace_once(
        pipe,
        '  path += ".thread";\n'
        "  path += std::to_string(\n"
        "      std::hash<std::thread::id>{}(std::this_thread::get_id()) % 64);\n",
        '  path += ".thread";\n'
        "  {  // NACHO_ALFA6: unique slot per thread (hash collided)\n"
        "    static std::atomic<int> nacho_thread_slot_counter{0};\n"
        "    thread_local int nacho_thread_slot =\n"
        "        nacho_thread_slot_counter.fetch_add(1,\n"
        "                                            std::memory_order_relaxed);\n"
        "    path += std::to_string(nacho_thread_slot);\n"
        "  }\n",
        "nacho_thread_slot_counter",
    )

    # --- 5. Heat: audio worker alertable poll + big-core pin ---
    # Alertable WaitAny polls every 1 ms and every Signal() in the
    # process broadcasts to all waiters; the audio worker woke
    # constantly (50% before the game, 78-85% in light areas).
    # It is a host thread: no APCs to deliver. And mixing does not
    # need a big core.
    audio = sdk / "src/audio/audio_system.cpp"
    replace_once(
        audio,
        'extern "C" void nacho_pin_current_thread_big_cores();  // NACHO_ALFA4\n'
        "void AudioSystem::WorkerThreadMain() {\n"
        "  nacho_pin_current_thread_big_cores();  // NACHO_ALFA4\n",
        "void AudioSystem::WorkerThreadMain() {\n"
        "  // NACHO_ALFA6: no big-core pin (was: "
        "nacho_pin_current_thread_big_cores();  // NACHO_ALFA4)\n"
        "  // Mixing is light; the pin put it in the hot cluster.\n",
        "NACHO_ALFA6: no big-core pin",
    )
    replace_once(
        audio,
        "    auto result = rex::thread::WaitAny(wait_handles_, rex::countof(wait_handles_), true,\n"
        "                                       std::chrono::milliseconds(500));\n",
        "    // NACHO_ALFA6: not alertable -- alertable waits poll every\n"
        "    // 1 ms and wake on every Signal() broadcast in the process.\n"
        "    auto result = rex::thread::WaitAny(wait_handles_, rex::countof(wait_handles_), false,\n"
        "                                       std::chrono::milliseconds(500));\n",
        "NACHO_ALFA6: not alertable",
    )
    # --- 6. Heat: GPU VSync 1 ms poll -> sleep to next vblank ---
    gs = sdk / "src/graphics/graphics_system.cpp"
    replace_once(
        gs,
        "          rex::thread::Sleep(std::chrono::milliseconds(1));\n",
        "          // NACHO_ALFA6: sleep until the next vblank instead of\n"
        "          // waking 1000x/s (guest ticks are 50 MHz-class; convert\n"
        "          // the remaining ticks, clamped to [1, 20] ms).\n"
        "          {\n"
        "            const uint64_t nacho_remaining =\n"
        "                interval_ticks - (current_time - last_frame_time);\n"
        "            const double nacho_ms =\n"
        "                double(nacho_remaining) * 1000.0 /\n"
        "                double(guest_tick_frequency);\n"
        "            rex::thread::Sleep(std::chrono::milliseconds(\n"
        "                std::max(1, std::min(20, int(nacho_ms)))));\n"
        "          }\n",
        "NACHO_ALFA6: sleep until the next vblank",
    )
    # --- 7. Heat: SDL event pump throttle (guest polls GetState) ---
    inp = sdk / "src/input/sdl/sdl_input_driver.cpp"
    replace_once(
        inp,
        "void SDLInputDriver::QueueControllerUpdate() {\n"
        "  // Pump SDL events to ensure controller state is up to date.\n"
        "  bool is_queued = false;\n",
        "void SDLInputDriver::QueueControllerUpdate() {\n"
        "  // NACHO_ALFA6: throttle to ~125 Hz; the guest may poll\n"
        "  // GetState in a spin and each call queued UI-thread work.\n"
        "  {\n"
        "    static std::atomic<long long> nacho_last_pump_ns{0};\n"
        "    const long long nacho_now_ns =\n"
        "        std::chrono::duration_cast<std::chrono::nanoseconds>(\n"
        "            std::chrono::steady_clock::now().time_since_epoch())\n"
        "            .count();\n"
        "    long long nacho_prev =\n"
        "        nacho_last_pump_ns.load(std::memory_order_relaxed);\n"
        "    if (nacho_now_ns - nacho_prev < 8'000'000) {\n"
        "      return;\n"
        "    }\n"
        "    if (!nacho_last_pump_ns.compare_exchange_strong(\n"
        "            nacho_prev, nacho_now_ns, std::memory_order_relaxed)) {\n"
        "      return;\n"
        "    }\n"
        "  }\n"
        "  // Pump SDL events to ensure controller state is up to date.\n"
        "  bool is_queued = false;\n",
        "NACHO_ALFA6: throttle to ~125 Hz",
    )
    replace_once(
        inp,
        "#include <array>\n#include <filesystem>\n",
        "#include <array>\n#include <atomic>  // NACHO_ALFA6\n"
        "#include <chrono>  // NACHO_ALFA6\n#include <filesystem>\n",
        "NACHO_ALFA6",
    )
    replace_once(
        tc,
        "#include <algorithm>\n#include <array>\n",
        "#include <algorithm>\n#include <array>\n"
        "#include <atomic>  // NACHO_ALFA6\n",
        "NACHO_ALFA6",
    )

    # --- 8. RADV: namespace first (real gralloc), stub fallback ---
    # Alfa5: driver loads via our libhardware stub (hw_get_module
    # always -ENOENT) and announces no VK_KHR_android_surface.
    # The fork clearly ships Android WSI (vkCreateAndroidSurfaceKHR
    # + Samsung gralloc strings); Mesa may only announce it when a
    # gralloc hwmodule exists. So: try the linker-namespace route
    # first (real libhardware via sphal/vndk); only if that dlopen
    # fails, preload the stub (path handed over by main.cpp via
    # nacho_hardware_stub_path) and plain-dlopen. Extension
    # enumeration is no longer blind: count/result/names logged.
    vi = sdk / "src/ui/vulkan/vulkan_instance.cpp"
    replace_once(
        vi,
        'extern "C" char nacho_vulkan_driver_path[512] = {0};\n',
        'extern "C" char nacho_vulkan_driver_path[512] = {0};\n'
        '// NACHO_ALFA6: stub libhardware.so path (fallback route only;\n'
        '// namespace route with the real gralloc is tried first).\n'
        'extern "C" __attribute__((visibility("default")))\n'
        "char nacho_hardware_stub_path[512] = {0};\n",
        "nacho_hardware_stub_path[512]",
    )
    replace_once(
        vi,
        "#if defined(__ANDROID__)\n"
        "  if (void* handle = dlopen(path, RTLD_NOW | RTLD_LOCAL)) {\n"
        "    return handle;\n"
        "  }\n"
        "  const char* plain_error = dlerror();\n"
        '  REXLOG_INFO("NACHO_DRIVER: plain dlopen failed ({}), trying linker namespace",\n'
        '              plain_error ? plain_error : "unknown error");\n',
        "#if defined(__ANDROID__)\n"
        "  // NACHO_ALFA6: namespace route FIRST (real libhardware/\n"
        "  // gralloc). Plain dlopen only succeeds via our stub, and\n"
        "  // with the stub Mesa announced no Android surface in alfa5.\n"
        "  // The namespace attempt is the code below; plain+stub is\n"
        "  // the fallback after it (see end of function).\n",
        "NACHO_ALFA6: namespace route FIRST",
    )
    replace_once(
        vi,
        "  void* handle = android_dlopen_ext(path, RTLD_NOW | RTLD_LOCAL, &info);\n"
        "  if (!handle) {\n"
        "    const char* error = dlerror();\n"
        '    REXLOG_ERROR("NACHO_DRIVER: namespace dlopen failed ({})",\n'
        '                 error ? error : "unknown error");\n'
        "  } else {\n"
        '    REXLOG_INFO("NACHO_DRIVER: custom driver loaded via linker namespace");\n'
        "  }\n"
        "  return handle;\n",
        "  void* handle = android_dlopen_ext(path, RTLD_NOW | RTLD_LOCAL, &info);\n"
        "  if (handle) {\n"
        '    REXLOG_INFO("NACHO_DRIVER: custom driver loaded via linker namespace (real gralloc)");\n'
        "    return handle;\n"
        "  }\n"
        "  {\n"
        "    const char* error = dlerror();\n"
        '    REXLOG_ERROR("NACHO_DRIVER: namespace dlopen failed ({}), trying stub route",\n'
        '                 error ? error : "unknown error");\n'
        "  }\n"
        "  // NACHO_ALFA6 fallback: preload stub libhardware.so so the\n"
        "  // driver's DT_NEEDED resolves by SONAME, then plain dlopen\n"
        "  // (the alfa4/alfa5 route; loads, but no Android surface).\n"
        "  if (nacho_hardware_stub_path[0]) {\n"
        "    dlerror();\n"
        "    void* stub = dlopen(nacho_hardware_stub_path,\n"
        "                        RTLD_NOW | RTLD_GLOBAL);\n"
        '    REXLOG_INFO("NACHO_DRIVER: libhardware stub preload -> {}",\n'
        '                stub ? "ok" : "failed");\n'
        "  }\n"
        "  handle = dlopen(path, RTLD_NOW | RTLD_LOCAL);\n"
        "  if (handle) {\n"
        '    REXLOG_INFO("NACHO_DRIVER: custom driver loaded via stub route");\n'
        "  }\n"
        "  return handle;\n",
        "trying stub route",
    )
    # Early namespace failures must also reach the stub fallback:
    # they currently return nullptr. Convert to a goto-free flag:
    # simplest is to make the two hard returns try plain+stub via a
    # small lambda defined at function top... instead, patch each
    # return into the same fallback sequence.
    stub_fallback = (
        "  if (nacho_hardware_stub_path[0]) {  // NACHO_ALFA6 fallback\n"
        "    dlopen(nacho_hardware_stub_path, RTLD_NOW | RTLD_GLOBAL);\n"
        "  }\n"
        "  return dlopen(path, RTLD_NOW | RTLD_LOCAL);\n"
    )
    replace_once(
        vi,
        '    REXLOG_ERROR("NACHO_DRIVER: dlopen(libdl.so) failed ({})",\n'
        '                 error ? error : "unknown error");\n'
        "    return nullptr;\n",
        '    REXLOG_ERROR("NACHO_DRIVER: dlopen(libdl.so) failed ({})",\n'
        '                 error ? error : "unknown error");\n'
        + stub_fallback,
        "NACHO_ALFA6 fallback\n    dlopen(nacho_hardware_stub_path",
    )
    replace_once(
        vi,
        '    REXLOG_ERROR("NACHO_DRIVER: __loader_android_create_namespace unavailable");\n'
        "    return nullptr;\n",
        '    REXLOG_ERROR("NACHO_DRIVER: __loader_android_create_namespace unavailable");\n'
        + stub_fallback.replace("NACHO_ALFA6 fallback",
                                "NACHO_ALFA6 fallback 2"),
        "NACHO_ALFA6 fallback 2",
    )
    replace_once(
        vi,
        '    REXLOG_ERROR("NACHO_DRIVER: create namespace failed ({})",\n'
        '                 error ? error : "unknown error");\n'
        "    return nullptr;\n",
        '    REXLOG_ERROR("NACHO_DRIVER: create namespace failed ({})",\n'
        '                 error ? error : "unknown error");\n'
        + stub_fallback.replace("NACHO_ALFA6 fallback",
                                "NACHO_ALFA6 fallback 3"),
        "NACHO_ALFA6 fallback 3",
    )
    # Extension enumeration: log count/result/names (was blind).
    replace_once(
        vi,
        "    if (const auto enumerate_extensions =\n"
        "            PFN_vkEnumerateInstanceExtensionProperties(\n"
        '                gipa(nullptr, "vkEnumerateInstanceExtensionProperties"))) {\n'
        "      uint32_t extension_count = 0;\n"
        "      enumerate_extensions(nullptr, &extension_count, nullptr);\n"
        "      std::vector<VkExtensionProperties> extensions(extension_count);\n"
        "      if (extension_count) {\n"
        "        enumerate_extensions(nullptr, &extension_count, extensions.data());\n"
        "      }\n"
        "      for (const auto& extension : extensions) {\n",
        "    const auto enumerate_extensions =\n"
        "        PFN_vkEnumerateInstanceExtensionProperties(\n"
        '            gipa(nullptr, "vkEnumerateInstanceExtensionProperties"));\n'
        '    REXLOG_INFO("NACHO_DRIVER: vkEnumerateInstanceExtensionProperties -> {}",\n'
        '                enumerate_extensions ? "ok" : "null");  // NACHO_ALFA6\n'
        "    if (enumerate_extensions) {\n"
        "      uint32_t extension_count = 0;\n"
        "      VkResult enum_result =\n"
        "          enumerate_extensions(nullptr, &extension_count, nullptr);\n"
        "      std::vector<VkExtensionProperties> extensions(extension_count);\n"
        "      if (extension_count) {\n"
        "        enum_result = enumerate_extensions(nullptr, &extension_count,\n"
        "                                           extensions.data());\n"
        "      }\n"
        '      REXLOG_INFO("NACHO_DRIVER: instance extension count={} result={}",\n'
        "                  extension_count, int(enum_result));\n"
        "      for (const auto& extension : extensions) {\n"
        '        REXLOG_INFO("NACHO_DRIVER:   ext {}", extension.extensionName);\n',
        "instance extension count=",
    )


def patch_alfa7(sdk: pathlib.Path) -> None:
    """Alfa7 round (picos em area movimentada; log alfa6).

    Log alfa6 audit: heavy area ft_max 70-130 ms, over33 alto, fps
    29->13->5 no fim com fence_ms_s ate 740 e cp_ms_s 999 (CP
    saturado, GPU atras). Contadores: draws 10-14k/s (~400/frame),
    rpass_s 2700-4300, barriers_s 8000-12800 (~0.8 vkCmdPipelineBarrier
    por draw), submits_s 60-80, upload 15-21 MB/s.

    Causa no codigo (vulkan/command_processor.cpp): cada draw chama
    RequestTextures + RTC::Update + UpdateBindings + vertex
    RequestRange + shared_memory Use + EnterRenderPass. Qualquer
    barrier pendente no Enter fecha o render pass (EndRenderPass em
    SubmitBarriers) e o draw reabre com LOAD/STORE de todos os
    attachments (render_target_cache.cpp GetLastUpdateRendering-
    Attachments: LOAD/STORE sempre, renderArea = framebuffer
    inteiro). Upload de shared memory (shared_memory.cpp
    UploadRanges) e load de textura (texture_cache.cpp dispatch +
    copy) chamam SubmitBarriers(true), que fecha o pass mesmo sem
    barrier pendente. Ou seja: streaming (textura/vertex) intercalado
    com draw = fecha pass, barrier(s), copia/dispatch, barrier,
    reabre pass com load/store completo. Alem disso cada vfetch
    invalido fazia seu proprio RequestRange = seu proprio lote de
    upload (Use kTransferDestination + SubmitBarriers(true) +
    flip de volta), e a barrier de flip do shared memory era
    VK_WHOLE_SIZE (512 MB) nos dois sentidos.

    Reducoes seguras desta rodada (sem mudar semantica visual):
    1. Coalescing de grupos de barriers consecutivos com recursos
       disjuntos num unico vkCmdPipelineBarrier (stage masks em
       uniao = superconjunto). barriers_s passa a contar comandos
       emitidos, entao a reducao aparece na linha perf.
    2. Vertex buffers + memexport do draw pedidos num unico
       RequestRanges (um lote de upload por draw, nao um por
       vfetch/stream).
    3. Barrier de flip do shared memory escopada ao bounding range
       (range escrito anterior U range a escrever) em vez de
       VK_WHOLE_SIZE; fallback whole quando nenhum range conhecido.
    4. Scratch buffer: sem barrier de reuso quando a submission que
       o usou ja completou na GPU (fence ja ordena).
    5. Contadores por causa (pass begins/switch-ends, barrier
       items/merged/skipped-equal, upload batches, texture loads,
       scratch skipped, shared narrowed) para atribuir o proximo
       log. rpass_s antigo so contava EndRenderPass; troca de pass
       no Enter (switch) nao contava -- agora conta a parte.
    Cvars de A/B (hot reload, default ligado):
    nacho_alfa7_coalesce_barriers, nacho_alfa7_narrow_shared_barrier.
    """
    cp = sdk / "src/graphics/vulkan/command_processor.cpp"

    def replace_all_counted(path, old, new, marker, expected):
        text = path.read_text()
        if marker in text:
            print(f"already patched: {path}")
            return
        count = text.count(old)
        if count != expected:
            raise SystemExit(
                f"patch anchor count {count} != {expected} in {path}: {old[:120]!r}")
        path.write_text(text.replace(old, new))
        print(f"patched: {path}")

    # --- 0. Cvars de A/B ---
    replace_once(
        cp,
        'REXCVAR_DEFINE_BOOL(vulkan_dynamic_rendering, true, "GPU/Vulkan",\n'
        '                    "Use VK_KHR_dynamic_rendering for Vulkan GPU emulation when supported by the "\n'
        '                    "device (falls back to render passes otherwise)")\n'
        "    .lifecycle(rex::cvar::Lifecycle::kHotReload);\n",
        'REXCVAR_DEFINE_BOOL(vulkan_dynamic_rendering, true, "GPU/Vulkan",\n'
        '                    "Use VK_KHR_dynamic_rendering for Vulkan GPU emulation when supported by the "\n'
        '                    "device (falls back to render passes otherwise)")\n'
        "    .lifecycle(rex::cvar::Lifecycle::kHotReload);\n"
        "\n"
        "// NACHO_ALFA7: A/B toggles for the spike round (hot reload).\n"
        "REXCVAR_DEFINE_BOOL(nacho_alfa7_coalesce_barriers, true, \"GPU/Vulkan\",\n"
        '                    "Coalesce disjoint pending barrier groups into one "\n'
        '                    "vkCmdPipelineBarrier")\n'
        "    .lifecycle(rex::cvar::Lifecycle::kHotReload);\n"
        "REXCVAR_DEFINE_BOOL(nacho_alfa7_narrow_shared_barrier, true, \"GPU/Vulkan\",\n"
        '                    "Scope shared-memory usage-flip barriers to the "\n'
        '                    "written range instead of the whole buffer")\n'
        "    .lifecycle(rex::cvar::Lifecycle::kHotReload);\n",
        "nacho_alfa7_coalesce_barriers",
    )

    # --- 0b. Contadores por causa (visibility default p/ dlsym) ---
    replace_once(
        cp,
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_barriers{0};  // NACHO_ALFA6\n",
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_barriers{0};  // NACHO_ALFA6\n"
        "// NACHO_ALFA7 spike attribution: pass begins and pass ends by\n"
        "// RT switch inside Enter (the old rpass counter only saw\n"
        "// EndRenderPass), barrier items vs emitted commands, groups\n"
        "// merged by coalescing, barriers dropped as already-equal,\n"
        "// shared-memory upload batches, texture loads, scratch reuse\n"
        "// barriers skipped after fence completion, narrowed shared\n"
        "// barriers. main.cpp wires these into the perf line.\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_pass_begins{0};  // NACHO_ALFA7\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_pass_switch_ends{0};  // NACHO_ALFA7\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_barrier_items{0};  // NACHO_ALFA7\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_barrier_groups_merged{0};  // NACHO_ALFA7\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_barriers_skipped_equal{0};  // NACHO_ALFA7\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_upload_batches{0};  // NACHO_ALFA7\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_texture_loads{0};  // NACHO_ALFA7\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_scratch_barrier_skipped{0};  // NACHO_ALFA7\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_shared_barrier_narrowed{0};  // NACHO_ALFA7\n",
        "nacho_stat_pass_begins{0}",
    )

    # --- 1a. Contador de barriers descartadas como iguais ---
    replace_once(
        cp,
        "  if (skip_if_equal && src_stage_mask == dst_stage_mask && src_access_mask == dst_access_mask &&\n"
        "      src_queue_family_index == dst_queue_family_index) {\n"
        "    return false;\n"
        "  }\n",
        "  if (skip_if_equal && src_stage_mask == dst_stage_mask && src_access_mask == dst_access_mask &&\n"
        "      src_queue_family_index == dst_queue_family_index) {\n"
        "    nacho_stat_barriers_skipped_equal.fetch_add(1,  // NACHO_ALFA7\n"
        "                                                std::memory_order_relaxed);\n"
        "    return false;\n"
        "  }\n",
        "nacho_stat_barriers_skipped_equal.fetch_add(1,  // NACHO_ALFA7\n"
        "                                                std::memory_order_relaxed);\n"
        "    return false;\n"
        "  }\n"
        "\n"
        "  // Separate different barriers for overlapping buffer ranges",
    )
    replace_once(
        cp,
        "  if (skip_if_equal && src_stage_mask == dst_stage_mask && src_access_mask == dst_access_mask &&\n"
        "      old_layout == new_layout && src_queue_family_index == dst_queue_family_index) {\n"
        "    return false;\n"
        "  }\n",
        "  if (skip_if_equal && src_stage_mask == dst_stage_mask && src_access_mask == dst_access_mask &&\n"
        "      old_layout == new_layout && src_queue_family_index == dst_queue_family_index) {\n"
        "    nacho_stat_barriers_skipped_equal.fetch_add(1,  // NACHO_ALFA7\n"
        "                                                std::memory_order_relaxed);\n"
        "    return false;\n"
        "  }\n",
        "nacho_stat_barriers_skipped_equal.fetch_add(1,  // NACHO_ALFA7\n"
        "                                                std::memory_order_relaxed);\n"
        "    return false;\n"
        "  }\n"
        "\n"
        "  // Separate different barriers for overlapping image subresource",
    )

    # --- 1b. Coalescing de grupos de barriers em SubmitBarriers ---
    replace_once(
        cp,
        "bool VulkanCommandProcessor::SubmitBarriers(bool force_end_render_pass) {\n"
        "  assert_true(submission_open_);\n"
        "  SplitPendingBarrier();\n"
        "  if (!pending_barriers_.empty()) {  // NACHO_ALFA5\n"
        "    nacho_stat_barriers.fetch_add(pending_barriers_.size(),\n"
        "                                  std::memory_order_relaxed);\n"
        "  }\n"
        "  if (pending_barriers_.empty()) {\n"
        "    if (force_end_render_pass) {\n"
        "      EndRenderPass();\n"
        "    }\n"
        "    return false;\n"
        "  }\n"
        "  EndRenderPass();\n"
        "  for (auto it = pending_barriers_.cbegin(); it != pending_barriers_.cend(); ++it) {\n"
        "    auto it_next = std::next(it);\n"
        "    bool is_last = it_next == pending_barriers_.cend();\n"
        "    // .data() + offset, not &[offset], for buffer and image barriers, because\n"
        "    // if there are no buffer or image memory barriers in the last pipeline\n"
        "    // barriers, the offsets may be equal to the sizes of the vectors.\n"
        "    deferred_command_buffer_.CmdVkPipelineBarrier(\n"
        "        it->src_stage_mask ? it->src_stage_mask : VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT,\n"
        "        it->dst_stage_mask ? it->dst_stage_mask : VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT, 0, 0,\n"
        "        nullptr,\n"
        "        uint32_t((is_last ? pending_barriers_buffer_memory_barriers_.size()\n"
        "                          : it_next->buffer_memory_barriers_offset) -\n"
        "                 it->buffer_memory_barriers_offset),\n"
        "        pending_barriers_buffer_memory_barriers_.data() + it->buffer_memory_barriers_offset,\n"
        "        uint32_t((is_last ? pending_barriers_image_memory_barriers_.size()\n"
        "                          : it_next->image_memory_barriers_offset) -\n"
        "                 it->image_memory_barriers_offset),\n"
        "        pending_barriers_image_memory_barriers_.data() + it->image_memory_barriers_offset);\n"
        "  }\n"
        "  pending_barriers_.clear();\n"
        "  pending_barriers_buffer_memory_barriers_.clear();\n"
        "  pending_barriers_image_memory_barriers_.clear();\n"
        "  current_pending_barrier_.buffer_memory_barriers_offset = 0;\n"
        "  current_pending_barrier_.image_memory_barriers_offset = 0;\n"
        "  return true;\n"
        "}\n",
        "// NACHO_ALFA7: true if any barrier in the group range touches a\n"
        "// resource also touched by the accumulated range. Conservative:\n"
        "// same handle counts as sharing, regardless of range/aspect.\n"
        "bool NachoBarrierRangesShareResource(\n"
        "    const std::vector<VkBufferMemoryBarrier>& buffer_barriers, size_t acc_buffer_begin,\n"
        "    size_t acc_buffer_end, size_t group_buffer_begin, size_t group_buffer_end,\n"
        "    const std::vector<VkImageMemoryBarrier>& image_barriers, size_t acc_image_begin,\n"
        "    size_t acc_image_end, size_t group_image_begin, size_t group_image_end) {\n"
        "  for (size_t i = group_buffer_begin; i < group_buffer_end; ++i) {\n"
        "    for (size_t j = acc_buffer_begin; j < acc_buffer_end; ++j) {\n"
        "      if (buffer_barriers[i].buffer == buffer_barriers[j].buffer) {\n"
        "        return true;\n"
        "      }\n"
        "    }\n"
        "  }\n"
        "  for (size_t i = group_image_begin; i < group_image_end; ++i) {\n"
        "    for (size_t j = acc_image_begin; j < acc_image_end; ++j) {\n"
        "      if (image_barriers[i].image == image_barriers[j].image) {\n"
        "        return true;\n"
        "      }\n"
        "    }\n"
        "  }\n"
        "  return false;\n"
        "}\n"
        "\n"
        "bool VulkanCommandProcessor::SubmitBarriers(bool force_end_render_pass) {\n"
        "  assert_true(submission_open_);\n"
        "  SplitPendingBarrier();\n"
        "  if (pending_barriers_.empty()) {\n"
        "    if (force_end_render_pass) {\n"
        "      EndRenderPass();\n"
        "    }\n"
        "    return false;\n"
        "  }\n"
        "  EndRenderPass();\n"
        "  // NACHO_ALFA7: coalesce consecutive barrier groups that touch\n"
        "  // disjoint resources into one vkCmdPipelineBarrier with unioned\n"
        "  // stage masks. Groups were split at push time only because a new\n"
        "  // barrier overlapped some pending one; groups sharing no resource\n"
        "  // with the accumulated set need no ordering between themselves,\n"
        "  // and the unioned execution dependency is a superset of each\n"
        "  // group's. nacho_stat_barriers counts emitted commands, so the\n"
        "  // reduction is visible as barriers_s in the perf line.\n"
        "  const bool nacho_coalesce = REXCVAR_GET(nacho_alfa7_coalesce_barriers);\n"
        "  size_t nacho_emitted = 0;\n"
        "  for (size_t group_index = 0; group_index < pending_barriers_.size();) {\n"
        "    const PendingBarrier& group_first = pending_barriers_[group_index];\n"
        "    VkPipelineStageFlags src_stage_mask = group_first.src_stage_mask;\n"
        "    VkPipelineStageFlags dst_stage_mask = group_first.dst_stage_mask;\n"
        "    size_t merged_end = group_index + 1;\n"
        "    if (nacho_coalesce) {\n"
        "      while (merged_end < pending_barriers_.size()) {\n"
        "        const PendingBarrier& group_next = pending_barriers_[merged_end];\n"
        "        size_t group_buffer_end =\n"
        "            merged_end + 1 < pending_barriers_.size()\n"
        "                ? pending_barriers_[merged_end + 1].buffer_memory_barriers_offset\n"
        "                : pending_barriers_buffer_memory_barriers_.size();\n"
        "        size_t group_image_end =\n"
        "            merged_end + 1 < pending_barriers_.size()\n"
        "                ? pending_barriers_[merged_end + 1].image_memory_barriers_offset\n"
        "                : pending_barriers_image_memory_barriers_.size();\n"
        "        if (NachoBarrierRangesShareResource(\n"
        "                pending_barriers_buffer_memory_barriers_,\n"
        "                group_first.buffer_memory_barriers_offset,\n"
        "                group_next.buffer_memory_barriers_offset,\n"
        "                group_next.buffer_memory_barriers_offset, group_buffer_end,\n"
        "                pending_barriers_image_memory_barriers_,\n"
        "                group_first.image_memory_barriers_offset,\n"
        "                group_next.image_memory_barriers_offset,\n"
        "                group_next.image_memory_barriers_offset, group_image_end)) {\n"
        "          break;\n"
        "        }\n"
        "        src_stage_mask |= group_next.src_stage_mask;\n"
        "        dst_stage_mask |= group_next.dst_stage_mask;\n"
        "        ++merged_end;\n"
        "      }\n"
        "    }\n"
        "    size_t buffer_end = merged_end < pending_barriers_.size()\n"
        "                            ? pending_barriers_[merged_end].buffer_memory_barriers_offset\n"
        "                            : pending_barriers_buffer_memory_barriers_.size();\n"
        "    size_t image_end = merged_end < pending_barriers_.size()\n"
        "                           ? pending_barriers_[merged_end].image_memory_barriers_offset\n"
        "                           : pending_barriers_image_memory_barriers_.size();\n"
        "    // .data() + offset, not &[offset]: offsets may equal vector sizes.\n"
        "    deferred_command_buffer_.CmdVkPipelineBarrier(\n"
        "        src_stage_mask ? src_stage_mask : VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT,\n"
        "        dst_stage_mask ? dst_stage_mask : VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT, 0, 0,\n"
        "        nullptr, uint32_t(buffer_end - group_first.buffer_memory_barriers_offset),\n"
        "        pending_barriers_buffer_memory_barriers_.data() +\n"
        "            group_first.buffer_memory_barriers_offset,\n"
        "        uint32_t(image_end - group_first.image_memory_barriers_offset),\n"
        "        pending_barriers_image_memory_barriers_.data() +\n"
        "            group_first.image_memory_barriers_offset);\n"
        "    ++nacho_emitted;\n"
        "    group_index = merged_end;\n"
        "  }\n"
        "  nacho_stat_barriers.fetch_add(nacho_emitted, std::memory_order_relaxed);\n"
        "  nacho_stat_barrier_items.fetch_add(  // NACHO_ALFA7\n"
        "      pending_barriers_buffer_memory_barriers_.size() +\n"
        "          pending_barriers_image_memory_barriers_.size(),\n"
        "      std::memory_order_relaxed);\n"
        "  nacho_stat_barrier_groups_merged.fetch_add(  // NACHO_ALFA7\n"
        "      pending_barriers_.size() - nacho_emitted, std::memory_order_relaxed);\n"
        "  pending_barriers_.clear();\n"
        "  pending_barriers_buffer_memory_barriers_.clear();\n"
        "  pending_barriers_image_memory_barriers_.clear();\n"
        "  current_pending_barrier_.buffer_memory_barriers_offset = 0;\n"
        "  current_pending_barrier_.image_memory_barriers_offset = 0;\n"
        "  return true;\n"
        "}\n",
        "NachoBarrierRangesShareResource",
    )

    # --- 1c. Contadores de pass begin / switch-end (2 overloads) ---
    replace_all_counted(
        cp,
        "  if (in_render_pass_) {\n"
        "    if (use_dynamic_rendering) {\n"
        "      deferred_command_buffer_.CmdVkEndRendering();\n"
        "    } else {\n"
        "      deferred_command_buffer_.CmdVkEndRenderPass();\n"
        "    }\n"
        "    in_render_pass_ = false;\n"
        "  }\n",
        "  if (in_render_pass_) {\n"
        "    // NACHO_ALFA7: RT-switch pass end (invisible to rpass_s before)\n"
        "    nacho_stat_pass_switch_ends.fetch_add(1, std::memory_order_relaxed);\n"
        "    if (use_dynamic_rendering) {\n"
        "      deferred_command_buffer_.CmdVkEndRendering();\n"
        "    } else {\n"
        "      deferred_command_buffer_.CmdVkEndRenderPass();\n"
        "    }\n"
        "    in_render_pass_ = false;\n"
        "  }\n",
        "nacho_stat_pass_switch_ends.fetch_add",
        2,
    )
    replace_all_counted(
        cp,
        "  in_render_pass_ = true;\n",
        "  in_render_pass_ = true;\n"
        "  nacho_stat_pass_begins.fetch_add(1, std::memory_order_relaxed);  // NACHO_ALFA7\n",
        "nacho_stat_pass_begins.fetch_add",
        2,
    )

    # --- 2. Batch de vertex buffers do draw num RequestRanges ---
    replace_once(
        cp,
        "  // Ensure vertex buffers are resident.\n"
        "  const Shader::ConstantRegisterMap& constant_map_vertex = vertex_shader->constant_register_map();\n",
        "  // Ensure vertex buffers are resident.\n"
        "  // NACHO_ALFA7: collect every non-resident vertex buffer first and\n"
        "  // request them in one batch below. Per-vfetch RequestRange meant\n"
        "  // one shared-memory upload batch (usage flip + SubmitBarriers(true)\n"
        "  // closing the render pass + flip back) per streaming buffer.\n"
        "  std::array<std::pair<uint32_t, uint32_t>, 96> nacho_vfetch_ranges;\n"
        "  std::array<std::array<uint32_t, 3>, 96> nacho_vfetch_pending;\n"
        "  size_t nacho_vfetch_range_count = 0;\n"
        "  const Shader::ConstantRegisterMap& constant_map_vertex = vertex_shader->constant_register_map();\n",
        "nacho_vfetch_ranges",
    )
    replace_once(
        cp,
        "      if (!shared_memory_->RequestRange(vfetch_constant.address << 2, vfetch_constant.size << 2)) {\n"
        "        REXGPU_ERROR(\n"
        "            \"Failed to request vertex buffer at 0x{:08X} (size {}) in the shared \"\n"
        "            \"memory\",\n"
        "            vfetch_constant.address << 2, vfetch_constant.size << 2);\n"
        "        return false;\n"
        "      }\n"
        "      state.address = vfetch_constant.address;\n"
        "      state.size = vfetch_constant.size;\n"
        "      vertex_buffers_in_sync_[vfetch_index >> 6] |= vfetch_bit;\n",
        "      // NACHO_ALFA7: queue for the single batched request below;\n"
        "      // state/sync bits are only committed after it succeeds.\n"
        "      nacho_vfetch_ranges[nacho_vfetch_range_count] = {vfetch_constant.address << 2,\n"
        "                                                      vfetch_constant.size << 2};\n"
        "      nacho_vfetch_pending[nacho_vfetch_range_count] = {\n"
        "          vfetch_index, vfetch_constant.address, vfetch_constant.size};\n"
        "      ++nacho_vfetch_range_count;\n"
        "      (void)state;\n",
        "nacho_vfetch_pending[nacho_vfetch_range_count]",
    )
    replace_once(
        cp,
        "  // Synchronize the memory pages backing memory scatter export streams, and\n",
        "  if (nacho_vfetch_range_count) {  // NACHO_ALFA7: one upload batch\n"
        "    if (!shared_memory_->RequestRanges(nacho_vfetch_ranges.data(),\n"
        "                                       nacho_vfetch_range_count)) {\n"
        "      REXGPU_ERROR(\n"
        "          \"Failed to request vertex buffers (first at 0x{:08X} size {}) in \"\n"
        "          \"the shared memory\",\n"
        "          nacho_vfetch_ranges[0].first, nacho_vfetch_ranges[0].second);\n"
        "      return false;\n"
        "    }\n"
        "    for (size_t nacho_i = 0; nacho_i < nacho_vfetch_range_count; ++nacho_i) {\n"
        "      uint32_t nacho_vfetch_index = nacho_vfetch_pending[nacho_i][0];\n"
        "      VertexBufferState& nacho_state = vertex_buffer_states_[nacho_vfetch_index];\n"
        "      nacho_state.address = nacho_vfetch_pending[nacho_i][1];\n"
        "      nacho_state.size = nacho_vfetch_pending[nacho_i][2];\n"
        "      vertex_buffers_in_sync_[nacho_vfetch_index >> 6] |= uint64_t(1) << (nacho_vfetch_index & 63);\n"
        "    }\n"
        "  }\n"
        "\n"
        "  // Synchronize the memory pages backing memory scatter export streams, and\n",
        "NACHO_ALFA7: one upload batch",
    )

    # --- 2b. Batch de ranges de memexport do draw ---
    replace_once(
        cp,
        "  uint32_t memexport_extent_start = UINT32_MAX, memexport_extent_end = 0;\n"
        "  for (const draw_util::MemExportRange& memexport_range : memexport_ranges_) {\n"
        "    uint32_t memexport_range_base_bytes = memexport_range.base_address_dwords << 2;\n"
        "    if (!shared_memory_->RequestRange(memexport_range_base_bytes, memexport_range.size_bytes)) {\n"
        "      REXGPU_ERROR(\n"
        "          \"Failed to request memexport stream at 0x{:08X} (size {}) in the \"\n"
        "          \"shared memory\",\n"
        "          memexport_range_base_bytes, memexport_range.size_bytes);\n"
        "      return false;\n"
        "    }\n"
        "    memexport_extent_start = std::min(memexport_extent_start, memexport_range_base_bytes);\n"
        "    memexport_extent_end =\n"
        "        std::max(memexport_extent_end, memexport_range_base_bytes + memexport_range.size_bytes);\n"
        "  }\n",
        "  uint32_t memexport_extent_start = UINT32_MAX, memexport_extent_end = 0;\n"
        "  {  // NACHO_ALFA7: one batched request for all memexport streams\n"
        "    std::array<std::pair<uint32_t, uint32_t>, 64> nacho_memexport_ranges;\n"
        "    size_t nacho_memexport_range_count = 0;\n"
        "    auto nacho_flush_memexport_ranges = [&]() -> bool {\n"
        "      if (!nacho_memexport_range_count) {\n"
        "        return true;\n"
        "      }\n"
        "      bool nacho_ok = shared_memory_->RequestRanges(nacho_memexport_ranges.data(),\n"
        "                                                    nacho_memexport_range_count);\n"
        "      nacho_memexport_range_count = 0;\n"
        "      return nacho_ok;\n"
        "    };\n"
        "    for (const draw_util::MemExportRange& memexport_range : memexport_ranges_) {\n"
        "      uint32_t memexport_range_base_bytes = memexport_range.base_address_dwords << 2;\n"
        "      nacho_memexport_ranges[nacho_memexport_range_count++] = {memexport_range_base_bytes,\n"
        "                                                               memexport_range.size_bytes};\n"
        "      if (nacho_memexport_range_count == nacho_memexport_ranges.size() &&\n"
        "          !nacho_flush_memexport_ranges()) {\n"
        "        REXGPU_ERROR(\"Failed to request memexport streams in the shared memory\");\n"
        "        return false;\n"
        "      }\n"
        "      memexport_extent_start = std::min(memexport_extent_start, memexport_range_base_bytes);\n"
        "      memexport_extent_end =\n"
        "          std::max(memexport_extent_end, memexport_range_base_bytes + memexport_range.size_bytes);\n"
        "    }\n"
        "    if (!nacho_flush_memexport_ranges()) {\n"
        "      REXGPU_ERROR(\"Failed to request memexport streams in the shared memory\");\n"
        "      return false;\n"
        "    }\n"
        "  }\n",
        "nacho_flush_memexport_ranges",
    )

    # --- 3. Scratch: sem barrier se a submission anterior completou ---
    replace_once(
        cp,
        "  if (scratch_buffer_ != VK_NULL_HANDLE && size <= scratch_buffer_size_) {\n"
        "    // Already used previously - transition.\n"
        "    PushBufferMemoryBarrier(scratch_buffer_, 0, VK_WHOLE_SIZE, scratch_buffer_last_stage_mask_,\n"
        "                            initial_stage_mask, scratch_buffer_last_access_mask_,\n"
        "                            initial_access_mask);\n",
        "  if (scratch_buffer_ != VK_NULL_HANDLE && size <= scratch_buffer_size_) {\n"
        "    // Already used previously - transition, unless the submission\n"
        "    // that last used it already completed on the GPU: the fence\n"
        "    // then orders execution and memory, so the reuse barrier (one\n"
        "    // per texture load) is redundant. NACHO_ALFA7\n"
        "    if (submission_completed_ >= scratch_buffer_last_usage_submission_) {\n"
        "      nacho_stat_scratch_barrier_skipped.fetch_add(1, std::memory_order_relaxed);\n"
        "    } else {\n"
        "      PushBufferMemoryBarrier(scratch_buffer_, 0, VK_WHOLE_SIZE,\n"
        "                              scratch_buffer_last_stage_mask_, initial_stage_mask,\n"
        "                              scratch_buffer_last_access_mask_, initial_access_mask);\n"
        "    }\n",
        "nacho_stat_scratch_barrier_skipped.fetch_add",
    )

    # --- 4. Shared memory: barrier de flip escopada + contador ---
    sm = sdk / "src/graphics/vulkan/shared_memory.cpp"
    replace_once(
        sm,
        'extern "C" std::atomic<unsigned long long> nacho_stat_upload_bytes;  // NACHO_ALFA6\n',
        'extern "C" std::atomic<unsigned long long> nacho_stat_upload_bytes;  // NACHO_ALFA6\n'
        'extern "C" std::atomic<unsigned long long> nacho_stat_upload_batches;  // NACHO_ALFA7\n'
        'extern "C" std::atomic<unsigned long long> nacho_stat_shared_barrier_narrowed;  // NACHO_ALFA7\n'
        "REXCVAR_DECLARE(bool, nacho_alfa7_narrow_shared_barrier);  // NACHO_ALFA7\n",
        "nacho_stat_upload_batches;  // NACHO_ALFA7",
    )
    replace_once(
        sm,
        "    } else {\n"
        "      // Changing the stage and access mask - all preceding writes must be\n"
        "      // available not only to the source stage, but to the destination as well.\n"
        "      offset = 0;\n"
        "      size = VK_WHOLE_SIZE;\n"
        "      last_usage_ = usage;\n"
        "    }\n",
        "    } else {\n"
        "      // Changing the stage and access mask - all preceding writes must be\n"
        "      // available not only to the source stage, but to the destination as well.\n"
        "      // NACHO_ALFA7: scope the barrier to the bounding range of the\n"
        "      // previously written range and the range about to be written.\n"
        "      // Every written range is included both when flipping to write\n"
        "      // it and when flipping away afterwards, so visibility chains\n"
        "      // are preserved; a VK_WHOLE_SIZE barrier made the driver\n"
        "      // flush/invalidate caches for the whole 512 MB shared memory\n"
        "      // on every upload<->draw flip. Falls back to whole size when\n"
        "      // neither range is known (pure usage flip).\n"
        "      uint32_t nacho_range_start = UINT32_MAX;\n"
        "      uint32_t nacho_range_end = 0;\n"
        "      if (last_written_range_.second) {\n"
        "        nacho_range_start = std::min(nacho_range_start, last_written_range_.first);\n"
        "        nacho_range_end = std::max(\n"
        "            nacho_range_end, last_written_range_.first + last_written_range_.second);\n"
        "      }\n"
        "      if (written_range.second) {\n"
        "        nacho_range_start = std::min(nacho_range_start, written_range.first);\n"
        "        nacho_range_end =\n"
        "            std::max(nacho_range_end, written_range.first + written_range.second);\n"
        "      }\n"
        "      if (REXCVAR_GET(nacho_alfa7_narrow_shared_barrier) &&\n"
        "          nacho_range_start < nacho_range_end) {\n"
        "        offset = VkDeviceSize(nacho_range_start);\n"
        "        size = VkDeviceSize(nacho_range_end - nacho_range_start);\n"
        "        nacho_stat_shared_barrier_narrowed.fetch_add(1, std::memory_order_relaxed);\n"
        "      } else {\n"
        "        offset = 0;\n"
        "        size = VK_WHOLE_SIZE;\n"
        "      }\n"
        "      last_usage_ = usage;\n"
        "    }\n",
        "nacho_stat_shared_barrier_narrowed.fetch_add",
    )
    replace_once(
        sm,
        "  if (upload_page_ranges.empty()) {\n"
        "    return true;\n"
        "  }\n",
        "  if (upload_page_ranges.empty()) {\n"
        "    return true;\n"
        "  }\n"
        "  nacho_stat_upload_batches.fetch_add(1, std::memory_order_relaxed);  // NACHO_ALFA7\n",
        "nacho_stat_upload_batches.fetch_add",
    )

    # --- 5. Contador de loads de textura ---
    tc = sdk / "src/graphics/vulkan/texture_cache.cpp"
    replace_once(
        tc,
        'extern "C" std::atomic<unsigned long long> nacho_stat_video_uploads;  // NACHO_ALFA6\n'
        "bool VulkanTextureCache::LoadTextureDataFromResidentMemoryImpl(Texture& texture, bool load_base,\n"
        "                                                               bool load_mips) {\n",
        'extern "C" std::atomic<unsigned long long> nacho_stat_video_uploads;  // NACHO_ALFA6\n'
        'extern "C" std::atomic<unsigned long long> nacho_stat_texture_loads;  // NACHO_ALFA7\n'
        "bool VulkanTextureCache::LoadTextureDataFromResidentMemoryImpl(Texture& texture, bool load_base,\n"
        "                                                               bool load_mips) {\n"
        "  nacho_stat_texture_loads.fetch_add(1, std::memory_order_relaxed);  // NACHO_ALFA7\n",
        "nacho_stat_texture_loads.fetch_add",
    )


def patch_alfa8(sdk: pathlib.Path) -> None:
    """Alfa8 round (calor 36->41C, fps despencando correndo e na
    abertura do olho; log alfa7 t=90-110 area pesada: fps 26-29,
    cpu 426-453%, draws ~15k/s, passbegins ~4.400/s, rpass ~3.900,
    passswitch ~530, barriers ~11.500 cmds/s, barrieritems ~22.400,
    barriermerged=0, barrierskip ~24.600, texloads ~1.150/s,
    uploadbatches ~410, narrow ~5.240, upload ~22 MB/s).

    Pesquisa antes de implementar (sem clonar repo alheio): guia
    DBZ3-Android (dfdx047) de ports 360->Android -- ports lisos usam
    render nativo nivel D3D (Unleashed/Skate3/Zandatsu Renut); no
    caminho emulado Xenia/ReXGlue a ordem de ganho medido e RT
    direto, resolve direto pra textura, shader especializado,
    clear direto, uploads antes do pass + transicao antecipada
    (fins de passe 73->33/frame no Mali), restauros inuteis fora.
    Auditoria local (2 frentes somente leitura) provou:
    - barriermerged=0 e estrutural: grupo novo so nasce quando a
      barrier nova sobrepoe alguma pendente, e o Push varre TODOS
      os grupos, inclusive fechados. Overlap so com grupo antigo
      forca split desnecessario: grupos sao emitidos em ordem no
      mesmo ponto, sem comandos entre eles, entao anexar ao grupo
      corrente (disjunto dele) preserva ordenacao. Correcao no
      Push, nao no coalescer (aposentado na pratica).
    - passbegins ~= rpass + passswitch: 88% dos fins vem de
      SubmitBarriers/EndRenderPass. Ordem do draw era textura ->
      RTC -> vertex upload, gerando flips transfer->read->
      transfer->read do shared memory por draw sujo. Vfetch vem
      de registradores, conhecido antes: pedir vertex ANTES de
      RequestTextures junta o episodio de transfer com o upload
      de textura (mesmo uso, sem flip) e o load ja deixa em read
      pro draw. Menos flips, menos quebra de pass.
    - Suspend/resume NAO serve pra intercalar upload (spec exige
      nada entre suspend e resume); local_read inelegivel pras
      nossas barriers (src transfer/compute). Nao implementar.
    - LOAD/STORE->DONT_CARE guest nao e seguro (conteudo pode ser
      lido por resolve/transfer/reuso acumulado). Seguro: render
      Area do pass de transfer/clear = bbox dos retangulos (load/
      store fora da area preserva conteudo; quads/clear clipados
      aos retangulos).
    - Flip-back do shared com dst largo (vertex+guest+compute+
      transfer) faz vertex esperar transfer/compute a toa no
      draw. Novo Usage::kReadDraw (vertex+guest) pro draw, com
      compatibilidade read-family sem barrier extra.

    Mudancas (A/B hot reload, default ligado):
    1. Push so splita por overlap com o grupo corrente
       (nacho_alfa8_push_current_group); contador splits_avoided.
    2. Vertex buffers pedidos antes de RequestTextures
       (nacho_alfa8_vertex_first); contador draws_vertex_upload.
       O bloco antigo vira no-op (in_sync) quando o early rodou.
    3. renderArea de transfer/clear = bbox
       (nacho_alfa8_transfer_bbox); se pass ja aberto com area
       menor que nao contem o bbox, fecha e reabre. Contadores
       transfer_area_px/transfer_full_px.
    4. Usage::kReadDraw no draw (sem A/B: superset mantido quando
       vindo de kRead; flip so estreita dst/src).
    5. Contadores guest_begins/transfer_begins pra atribuir os
       ~4.400 begins (guest vs transfer/clear).
    """
    cp = sdk / "src/graphics/vulkan/command_processor.cpp"
    cp_h = sdk / "include/rex/graphics/vulkan/command_processor.h"
    rtc = sdk / "src/graphics/vulkan/render_target_cache.cpp"
    sm = sdk / "src/graphics/vulkan/shared_memory.cpp"
    sm_h = sdk / "include/rex/graphics/vulkan/shared_memory.h"

    # --- 0. Cvars de A/B ---
    replace_once(
        cp,
        'REXCVAR_DEFINE_BOOL(nacho_alfa7_narrow_shared_barrier, true, "GPU/Vulkan",\n'
        '                    "Scope shared-memory usage-flip barriers to the "\n'
        '                    "written range instead of the whole buffer")\n'
        "    .lifecycle(rex::cvar::Lifecycle::kHotReload);\n",
        'REXCVAR_DEFINE_BOOL(nacho_alfa7_narrow_shared_barrier, true, "GPU/Vulkan",\n'
        '                    "Scope shared-memory usage-flip barriers to the "\n'
        '                    "written range instead of the whole buffer")\n'
        "    .lifecycle(rex::cvar::Lifecycle::kHotReload);\n"
        "\n"
        "// NACHO_ALFA8: A/B toggles for the heat/pass-break round.\n"
        'REXCVAR_DEFINE_BOOL(nacho_alfa8_push_current_group, true, "GPU/Vulkan",\n'
        '                    "Split pending barrier groups only on overlap "\n'
        '                    "with the current group, not closed groups")\n'
        "    .lifecycle(rex::cvar::Lifecycle::kHotReload);\n"
        'REXCVAR_DEFINE_BOOL(nacho_alfa8_vertex_first, true, "GPU/Vulkan",\n'
        '                    "Request vertex buffers before textures so the "\n'
        '                    "shared-memory transfer episode is shared")\n'
        "    .lifecycle(rex::cvar::Lifecycle::kHotReload);\n"
        'REXCVAR_DEFINE_BOOL(nacho_alfa8_transfer_bbox, true, "GPU/Vulkan",\n'
        '                    "Bound transfer/clear render area to the "\n'
        '                    "rectangle bounding box")\n'
        "    .lifecycle(rex::cvar::Lifecycle::kHotReload);\n",
        "nacho_alfa8_push_current_group",
    )

    # --- 0b. Contadores ---
    replace_once(
        cp,
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_shared_barrier_narrowed{0};  // NACHO_ALFA7\n",
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_shared_barrier_narrowed{0};  // NACHO_ALFA7\n"
        "// NACHO_ALFA8 attribution: barrier-group splits avoided by\n"
        "// current-group-only overlap, guest vs transfer pass begins,\n"
        "// draws that uploaded vertex buffers, transfer render-area\n"
        "// pixels vs full-framebuffer pixels.\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_splits_avoided{0};  // NACHO_ALFA8\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_guest_begins{0};  // NACHO_ALFA8\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_transfer_begins{0};  // NACHO_ALFA8\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_draws_vertex_upload{0};  // NACHO_ALFA8\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_transfer_area_px{0};  // NACHO_ALFA8\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_transfer_full_px{0};  // NACHO_ALFA8\n",
        "nacho_stat_splits_avoided{0}",
    )

    # --- 1a. Push buffer: split so por overlap com grupo corrente ---
    replace_once(
        cp,
        "  // Separate different barriers for overlapping buffer ranges into different\n"
        "  // pipeline barrier commands.\n"
        "  for (const VkBufferMemoryBarrier& other_buffer_memory_barrier :\n"
        "       pending_barriers_buffer_memory_barriers_) {\n",
        "  // Separate different barriers for overlapping buffer ranges into different\n"
        "  // pipeline barrier commands.\n"
        "  // NACHO_ALFA8: groups are emitted in order at one point with no\n"
        "  // commands between them, so overlap with a CLOSED group needs no\n"
        "  // split -- appending to the current group (disjoint from it)\n"
        "  // keeps ordering vs earlier groups. Only current-group overlap\n"
        "  // splits. This is why alfa7 coalescing merged 0: every new\n"
        "  // group overlapped some pending barrier by construction.\n"
        "  const bool nacho_current_only = REXCVAR_GET(nacho_alfa8_push_current_group);\n"
        "  bool nacho_overlap_old_only = false;\n"
        "  for (size_t nacho_i = 0; nacho_i < pending_barriers_buffer_memory_barriers_.size();\n"
        "       ++nacho_i) {\n"
        "    const VkBufferMemoryBarrier& other_buffer_memory_barrier =\n"
        "        pending_barriers_buffer_memory_barriers_[nacho_i];\n"
        "    const bool nacho_in_current =\n"
        "        nacho_i >= current_pending_barrier_.buffer_memory_barriers_offset;\n",
        "nacho_current_only = REXCVAR_GET(nacho_alfa8_push_current_group);\n"
        "  bool nacho_overlap_old_only = false;\n"
        "  for (size_t nacho_i = 0; nacho_i < pending_barriers_buffer_memory_barriers_.size();",
    )
    replace_once(
        cp,
        "      // The barrier is already pending.\n"
        "      current_pending_barrier_.src_stage_mask |= src_stage_mask;\n"
        "      current_pending_barrier_.dst_stage_mask |= dst_stage_mask;\n"
        "      return true;\n"
        "    }\n"
        "    SplitPendingBarrier();\n"
        "    break;\n"
        "  }\n"
        "\n"
        "  current_pending_barrier_.src_stage_mask |= src_stage_mask;\n"
        "  current_pending_barrier_.dst_stage_mask |= dst_stage_mask;\n"
        "  VkBufferMemoryBarrier& buffer_memory_barrier =\n",
        "      if (nacho_current_only && !nacho_in_current) {\n"
        "        // NACHO_ALFA8: identical barrier in a closed group; a\n"
        "        // duplicate in the current group is harmless and ordered.\n"
        "        nacho_overlap_old_only = true;\n"
        "        continue;\n"
        "      }\n"
        "      // The barrier is already pending.\n"
        "      current_pending_barrier_.src_stage_mask |= src_stage_mask;\n"
        "      current_pending_barrier_.dst_stage_mask |= dst_stage_mask;\n"
        "      return true;\n"
        "    }\n"
        "    if (nacho_current_only && !nacho_in_current) {\n"
        "      nacho_overlap_old_only = true;  // NACHO_ALFA8\n"
        "      continue;\n"
        "    }\n"
        "    SplitPendingBarrier();\n"
        "    break;\n"
        "  }\n"
        "  if (nacho_overlap_old_only) {  // NACHO_ALFA8\n"
        "    nacho_stat_splits_avoided.fetch_add(1, std::memory_order_relaxed);\n"
        "  }\n"
        "\n"
        "  current_pending_barrier_.src_stage_mask |= src_stage_mask;\n"
        "  current_pending_barrier_.dst_stage_mask |= dst_stage_mask;\n"
        "  VkBufferMemoryBarrier& buffer_memory_barrier =\n",
        "nacho_overlap_old_only = true;\n"
        "        continue;\n"
        "      }\n"
        "      // The barrier is already pending.",
    )

    # --- 1b. Push image: idem ---
    replace_once(
        cp,
        "  // Separate different barriers for overlapping image subresource ranges into\n"
        "  // different pipeline barrier commands.\n"
        "  for (const VkImageMemoryBarrier& other_image_memory_barrier :\n"
        "       pending_barriers_image_memory_barriers_) {\n",
        "  // Separate different barriers for overlapping image subresource ranges into\n"
        "  // different pipeline barrier commands.\n"
        "  // NACHO_ALFA8: current-group-only split, see buffer push above.\n"
        "  const bool nacho_current_only = REXCVAR_GET(nacho_alfa8_push_current_group);\n"
        "  bool nacho_overlap_old_only = false;\n"
        "  for (size_t nacho_i = 0; nacho_i < pending_barriers_image_memory_barriers_.size();\n"
        "       ++nacho_i) {\n"
        "    const VkImageMemoryBarrier& other_image_memory_barrier =\n"
        "        pending_barriers_image_memory_barriers_[nacho_i];\n"
        "    const bool nacho_in_current =\n"
        "        nacho_i >= current_pending_barrier_.image_memory_barriers_offset;\n",
        "NACHO_ALFA8: current-group-only split, see buffer push above.",
    )
    replace_once(
        cp,
        "      // The barrier is already pending.\n"
        "      current_pending_barrier_.src_stage_mask |= src_stage_mask;\n"
        "      current_pending_barrier_.dst_stage_mask |= dst_stage_mask;\n"
        "      return true;\n"
        "    }\n"
        "    SplitPendingBarrier();\n"
        "    break;\n"
        "  }\n"
        "\n"
        "  current_pending_barrier_.src_stage_mask |= src_stage_mask;\n"
        "  current_pending_barrier_.dst_stage_mask |= dst_stage_mask;\n"
        "  VkImageMemoryBarrier& image_memory_barrier =\n",
        "      if (nacho_current_only && !nacho_in_current) {\n"
        "        nacho_overlap_old_only = true;  // NACHO_ALFA8\n"
        "        continue;\n"
        "      }\n"
        "      // The barrier is already pending.\n"
        "      current_pending_barrier_.src_stage_mask |= src_stage_mask;\n"
        "      current_pending_barrier_.dst_stage_mask |= dst_stage_mask;\n"
        "      return true;\n"
        "    }\n"
        "    if (nacho_current_only && !nacho_in_current) {\n"
        "      nacho_overlap_old_only = true;  // NACHO_ALFA8\n"
        "      continue;\n"
        "    }\n"
        "    SplitPendingBarrier();\n"
        "    break;\n"
        "  }\n"
        "  if (nacho_overlap_old_only) {  // NACHO_ALFA8\n"
        "    nacho_stat_splits_avoided.fetch_add(1, std::memory_order_relaxed);\n"
        "  }\n"
        "\n"
        "  current_pending_barrier_.src_stage_mask |= src_stage_mask;\n"
        "  current_pending_barrier_.dst_stage_mask |= dst_stage_mask;\n"
        "  VkImageMemoryBarrier& image_memory_barrier =\n",
        "nacho_overlap_old_only = true;  // NACHO_ALFA8\n"
        "        continue;\n"
        "      }\n"
        "      // The barrier is already pending.",
    )

    # --- 2. Vertex buffers antes de RequestTextures ---
    replace_once(
        cp,
        "  uint32_t used_texture_mask =\n"
        "      vertex_shader->GetUsedTextureMaskAfterTranslation() |\n"
        "      (pixel_shader != nullptr ? pixel_shader->GetUsedTextureMaskAfterTranslation() : 0);\n"
        "  texture_cache_->RequestTextures(used_texture_mask);\n",
        "  uint32_t used_texture_mask =\n"
        "      vertex_shader->GetUsedTextureMaskAfterTranslation() |\n"
        "      (pixel_shader != nullptr ? pixel_shader->GetUsedTextureMaskAfterTranslation() : 0);\n"
        "  // NACHO_ALFA8: request vertex buffers BEFORE textures. The old\n"
        "  // order (textures -> RTC -> vertex) flipped shared memory\n"
        "  // transfer->read (texture load) ->transfer (vertex upload)\n"
        "  // ->read (draw) on every dirty draw, each flip pending at the\n"
        "  // Enter and closing the render pass. Vertex-first shares the\n"
        "  // transfer episode with the texture upload (same usage, no\n"
        "  // flip) and the texture load leaves usage at read for the\n"
        "  // draw. State/sync bits commit here; the later alfa7 block\n"
        "  // then finds everything in sync and does nothing.\n"
        "  if (REXCVAR_GET(nacho_alfa8_vertex_first)) {\n"
        "    std::array<std::pair<uint32_t, uint32_t>, 96> nacho_early_ranges;\n"
        "    std::array<std::array<uint32_t, 3>, 96> nacho_early_pending;\n"
        "    size_t nacho_early_count = 0;\n"
        "    const Shader::ConstantRegisterMap& nacho_early_map =\n"
        "        vertex_shader->constant_register_map();\n"
        "    for (uint32_t i = 0; i < rex::countof(nacho_early_map.vertex_fetch_bitmap); ++i) {\n"
        "      uint32_t nacho_bits = nacho_early_map.vertex_fetch_bitmap[i];\n"
        "      uint32_t j;\n"
        "      while (rex::bit_scan_forward(nacho_bits, &j)) {\n"
        "        nacho_bits &= ~(uint32_t(1) << j);\n"
        "        uint32_t nacho_vfetch_index = i * 32 + j;\n"
        "        uint64_t nacho_bit = uint64_t(1) << (nacho_vfetch_index & 63);\n"
        "        if (vertex_buffers_in_sync_[nacho_vfetch_index >> 6] & nacho_bit) {\n"
        "          continue;\n"
        "        }\n"
        "        xenos::xe_gpu_vertex_fetch_t nacho_vfetch =\n"
        "            regs.GetVertexFetch(nacho_vfetch_index);\n"
        "        if (nacho_vfetch.type != xenos::FetchConstantType::kVertex &&\n"
        "            !(nacho_vfetch.type == xenos::FetchConstantType::kInvalidVertex &&\n"
        "              REXCVAR_GET(gpu_allow_invalid_fetch_constants))) {\n"
        "          continue;  // Later block reports/fails as before.\n"
        "        }\n"
        "        VertexBufferState& nacho_state = vertex_buffer_states_[nacho_vfetch_index];\n"
        "        if (nacho_state.address == nacho_vfetch.address &&\n"
        "            nacho_state.size == nacho_vfetch.size) {\n"
        "          vertex_buffers_in_sync_[nacho_vfetch_index >> 6] |= nacho_bit;\n"
        "          continue;\n"
        "        }\n"
        "        nacho_early_ranges[nacho_early_count] = {nacho_vfetch.address << 2,\n"
        "                                                 nacho_vfetch.size << 2};\n"
        "        nacho_early_pending[nacho_early_count] = {nacho_vfetch_index,\n"
        "                                                  nacho_vfetch.address,\n"
        "                                                  nacho_vfetch.size};\n"
        "        ++nacho_early_count;\n"
        "      }\n"
        "    }\n"
        "    if (nacho_early_count) {\n"
        "      nacho_stat_draws_vertex_upload.fetch_add(1,  // NACHO_ALFA8\n"
        "                                               std::memory_order_relaxed);\n"
        "      if (!shared_memory_->RequestRanges(nacho_early_ranges.data(),\n"
        "                                         nacho_early_count)) {\n"
        "        REXGPU_ERROR(\"Failed to request vertex buffers early in shared memory\");\n"
        "        return false;\n"
        "      }\n"
        "      for (size_t nacho_i = 0; nacho_i < nacho_early_count; ++nacho_i) {\n"
        "        uint32_t nacho_vfetch_index = nacho_early_pending[nacho_i][0];\n"
        "        VertexBufferState& nacho_state = vertex_buffer_states_[nacho_vfetch_index];\n"
        "        nacho_state.address = nacho_early_pending[nacho_i][1];\n"
        "        nacho_state.size = nacho_early_pending[nacho_i][2];\n"
        "        vertex_buffers_in_sync_[nacho_vfetch_index >> 6] |=\n"
        "            uint64_t(1) << (nacho_vfetch_index & 63);\n"
        "      }\n"
        "    }\n"
        "  }\n"
        "  texture_cache_->RequestTextures(used_texture_mask);\n",
        "NACHO_ALFA8: request vertex buffers BEFORE textures.",
    )

    # --- 3a. Header: bbox no Enter de transfer + area corrente ---
    replace_once(
        cp_h,
        "  // Overload for transfer operations with dynamic rendering.\n"
        "  void SubmitBarriersAndEnterRenderTargetCacheRenderPass(\n"
        "      VkRenderPass render_pass, const VulkanRenderTargetCache::Framebuffer* framebuffer,\n"
        "      VkImageView transfer_dest_view, bool transfer_dest_is_depth);\n",
        "  // Overload for transfer operations with dynamic rendering.\n"
        "  // NACHO_ALFA8: optional bounding box (host pixels) of the\n"
        "  // transfer/clear rectangles; empty extent = full framebuffer.\n"
        "  void SubmitBarriersAndEnterRenderTargetCacheRenderPass(\n"
        "      VkRenderPass render_pass, const VulkanRenderTargetCache::Framebuffer* framebuffer,\n"
        "      VkImageView transfer_dest_view, bool transfer_dest_is_depth,\n"
        "      VkRect2D nacho_transfer_bbox = {{0, 0}, {0, 0}});\n",
        "nacho_transfer_bbox",
    )

    # --- 3b. Enter guest: contador ---
    replace_once(
        cp,
        "  in_render_pass_ = true;\n"
        "  nacho_stat_pass_begins.fetch_add(1, std::memory_order_relaxed);  // NACHO_ALFA7\n"
        "}\n"
        "\n"
        "void VulkanCommandProcessor::SubmitBarriersAndEnterRenderTargetCacheRenderPass(\n"
        "    VkRenderPass render_pass, const VulkanRenderTargetCache::Framebuffer* framebuffer,\n"
        "    VkImageView transfer_dest_view, bool transfer_dest_is_depth) {\n",
        "  in_render_pass_ = true;\n"
        "  nacho_stat_pass_begins.fetch_add(1, std::memory_order_relaxed);  // NACHO_ALFA7\n"
        "  nacho_stat_guest_begins.fetch_add(1, std::memory_order_relaxed);  // NACHO_ALFA8\n"
        "}\n"
        "\n"
        "void VulkanCommandProcessor::SubmitBarriersAndEnterRenderTargetCacheRenderPass(\n"
        "    VkRenderPass render_pass, const VulkanRenderTargetCache::Framebuffer* framebuffer,\n"
        "    VkImageView transfer_dest_view, bool transfer_dest_is_depth,\n"
        "    VkRect2D nacho_transfer_bbox) {  // NACHO_ALFA8\n",
        "nacho_stat_guest_begins.fetch_add",
    )

    # --- 3c. Enter transfer: bbox + contador ---
    # Early-return so vale se a area aberta contem o bbox; senao fecha
    # e reabre (clear/quad fora da renderArea seria clipado/invalido).
    replace_once(
        cp,
        "    VkImageView transfer_dest_view, bool transfer_dest_is_depth,\n"
        "    VkRect2D nacho_transfer_bbox) {  // NACHO_ALFA8\n"
        "  SubmitBarriers(false);\n",
        "    VkImageView transfer_dest_view, bool transfer_dest_is_depth,\n"
        "    VkRect2D nacho_transfer_bbox) {  // NACHO_ALFA8\n"
        "  // NACHO_ALFA8: clamp bbox to the framebuffer; empty = full.\n"
        "  const bool nacho_use_bbox =\n"
        "      REXCVAR_GET(nacho_alfa8_transfer_bbox) && nacho_transfer_bbox.extent.width &&\n"
        "      nacho_transfer_bbox.extent.height;\n"
        "  VkRect2D nacho_area = {{0, 0}, framebuffer->host_extent};\n"
        "  if (nacho_use_bbox) {\n"
        "    int32_t nacho_x0 = std::max(nacho_transfer_bbox.offset.x, 0);\n"
        "    int32_t nacho_y0 = std::max(nacho_transfer_bbox.offset.y, 0);\n"
        "    int32_t nacho_x1 = std::min(\n"
        "        nacho_transfer_bbox.offset.x + int32_t(nacho_transfer_bbox.extent.width),\n"
        "        int32_t(framebuffer->host_extent.width));\n"
        "    int32_t nacho_y1 = std::min(\n"
        "        nacho_transfer_bbox.offset.y + int32_t(nacho_transfer_bbox.extent.height),\n"
        "        int32_t(framebuffer->host_extent.height));\n"
        "    if (nacho_x1 > nacho_x0 && nacho_y1 > nacho_y0) {\n"
        "      nacho_area = {{nacho_x0, nacho_y0},\n"
        "                    {uint32_t(nacho_x1 - nacho_x0), uint32_t(nacho_y1 - nacho_y0)}};\n"
        "    }\n"
        "  }\n"
        "  SubmitBarriers(false);\n",
        "nacho_use_bbox",
    )
    # Track current area: reuse member via static thread_local is wrong
    # across submissions; store in a file-scope keyed by this pointer
    # is overkill -- instead, when a pass is already open on the same
    # framebuffer and bbox is smaller than full, we cannot prove the
    # open area contains it, so only take the early return when the
    # requested area is full or the pass was opened by this overload
    # with a containing area recorded below.
    replace_once(
        cp,
        "void VulkanCommandProcessor::SubmitBarriersAndEnterRenderTargetCacheRenderPass(\n"
        "    VkRenderPass render_pass, const VulkanRenderTargetCache::Framebuffer* framebuffer,\n"
        "    VkImageView transfer_dest_view, bool transfer_dest_is_depth,\n"
        "    VkRect2D nacho_transfer_bbox) {  // NACHO_ALFA8\n",
        "// NACHO_ALFA8: render area of the currently open pass (guest\n"
        "// passes open full-framebuffer; transfer passes may open a\n"
        "// bbox). Single command processor thread writes this.\n"
        "static VkRect2D nacho_current_render_area = {{0, 0}, {0, 0}};\n"
        "static const void* nacho_current_render_area_fb = nullptr;\n"
        "\n"
        "void VulkanCommandProcessor::SubmitBarriersAndEnterRenderTargetCacheRenderPass(\n"
        "    VkRenderPass render_pass, const VulkanRenderTargetCache::Framebuffer* framebuffer,\n"
        "    VkImageView transfer_dest_view, bool transfer_dest_is_depth,\n"
        "    VkRect2D nacho_transfer_bbox) {  // NACHO_ALFA8\n",
        "nacho_current_render_area",
    )
    # Early return do overload transfer: exige contencao.
    replace_once(
        cp,
        "  if (use_dynamic_rendering) {\n"
        "    if (in_render_pass_ && current_framebuffer_ == framebuffer &&\n"
        "        current_render_pass_ == VK_NULL_HANDLE) {\n"
        "      return;\n"
        "    }\n"
        "  } else {\n"
        "    if (current_render_pass_ == render_pass && current_framebuffer_ == framebuffer) {\n"
        "      return;\n"
        "    }\n"
        "  }\n"
        "\n"
        "  if (in_render_pass_) {\n"
        "    // NACHO_ALFA7: RT-switch pass end (invisible to rpass_s before)\n"
        "    nacho_stat_pass_switch_ends.fetch_add(1, std::memory_order_relaxed);\n"
        "    if (use_dynamic_rendering) {\n"
        "      deferred_command_buffer_.CmdVkEndRendering();\n"
        "    } else {\n"
        "      deferred_command_buffer_.CmdVkEndRenderPass();\n"
        "    }\n"
        "    in_render_pass_ = false;\n"
        "  }\n"
        "\n"
        "  current_render_pass_ = use_dynamic_rendering ? VK_NULL_HANDLE : render_pass;\n"
        "  current_framebuffer_ = framebuffer;\n"
        "\n"
        "  if (use_dynamic_rendering) {\n"
        "    VkRenderingAttachmentInfo color_attachment = {};\n",
        "  // NACHO_ALFA8: reuse the open pass only if its recorded area\n"
        "  // contains the requested bbox (guest passes record full).\n"
        "  const bool nacho_area_contains =\n"
        "      nacho_current_render_area_fb == framebuffer &&\n"
        "      nacho_current_render_area.offset.x <= nacho_area.offset.x &&\n"
        "      nacho_current_render_area.offset.y <= nacho_area.offset.y &&\n"
        "      nacho_current_render_area.offset.x +\n"
        "              int32_t(nacho_current_render_area.extent.width) >=\n"
        "          nacho_area.offset.x + int32_t(nacho_area.extent.width) &&\n"
        "      nacho_current_render_area.offset.y +\n"
        "              int32_t(nacho_current_render_area.extent.height) >=\n"
        "          nacho_area.offset.y + int32_t(nacho_area.extent.height);\n"
        "  if (nacho_area_contains) {\n"
        "    if (use_dynamic_rendering) {\n"
        "      if (in_render_pass_ && current_framebuffer_ == framebuffer &&\n"
        "          current_render_pass_ == VK_NULL_HANDLE) {\n"
        "        return;\n"
        "      }\n"
        "    } else {\n"
        "      if (current_render_pass_ == render_pass && current_framebuffer_ == framebuffer) {\n"
        "        return;\n"
        "      }\n"
        "    }\n"
        "  }\n"
        "\n"
        "  if (in_render_pass_) {\n"
        "    // NACHO_ALFA7: RT-switch pass end (invisible to rpass_s before)\n"
        "    nacho_stat_pass_switch_ends.fetch_add(1, std::memory_order_relaxed);\n"
        "    if (use_dynamic_rendering) {\n"
        "      deferred_command_buffer_.CmdVkEndRendering();\n"
        "    } else {\n"
        "      deferred_command_buffer_.CmdVkEndRenderPass();\n"
        "    }\n"
        "    in_render_pass_ = false;\n"
        "  }\n"
        "\n"
        "  current_render_pass_ = use_dynamic_rendering ? VK_NULL_HANDLE : render_pass;\n"
        "  current_framebuffer_ = framebuffer;\n"
        "  nacho_current_render_area = nacho_area;  // NACHO_ALFA8\n"
        "  nacho_current_render_area_fb = framebuffer;\n"
        "  nacho_stat_transfer_area_px.fetch_add(  // NACHO_ALFA8\n"
        "      uint64_t(nacho_area.extent.width) * nacho_area.extent.height,\n"
        "      std::memory_order_relaxed);\n"
        "  nacho_stat_transfer_full_px.fetch_add(  // NACHO_ALFA8\n"
        "      uint64_t(framebuffer->host_extent.width) * framebuffer->host_extent.height,\n"
        "      std::memory_order_relaxed);\n"
        "\n"
        "  if (use_dynamic_rendering) {\n"
        "    VkRenderingAttachmentInfo color_attachment = {};\n",
        "nacho_area_contains",
    )
    # renderArea do overload transfer (dynamic + classico): os dois
    # usos restantes de host_extent apos o guest overload. Trocar
    # apenas os do bloco transfer via ancora com color_attachment.
    text = cp.read_text()
    if "rendering_info.renderArea = nacho_area" not in text:
        # Dynamic rendering do transfer: ultima ocorrencia do padrao.
        old_dyn = (
            "    rendering_info.renderArea.offset.x = 0;\n"
            "    rendering_info.renderArea.offset.y = 0;\n"
            "    rendering_info.renderArea.extent = framebuffer->host_extent;\n"
            "    rendering_info.layerCount = 1;\n"
            "    rendering_info.viewMask = 0;\n"
            "    rendering_info.colorAttachmentCount = transfer_dest_is_depth ? 0 : 1;\n"
        )
        assert text.count(old_dyn) == 1, text.count(old_dyn)
        text = text.replace(
            old_dyn,
            "    rendering_info.renderArea = nacho_area;  // NACHO_ALFA8\n"
            "    rendering_info.layerCount = 1;\n"
            "    rendering_info.viewMask = 0;\n"
            "    rendering_info.colorAttachmentCount = transfer_dest_is_depth ? 0 : 1;\n",
        )
        # Classico do transfer: ocorre apos o guest; trocar a ultima.
        old_cls = (
            "    render_pass_begin_info.renderArea.offset.x = 0;\n"
            "    render_pass_begin_info.renderArea.offset.y = 0;\n"
            "    render_pass_begin_info.renderArea.extent = framebuffer->host_extent;\n"
        )
        idx = text.rfind(old_cls)
        assert idx >= 0
        text = (
            text[:idx]
            + "    render_pass_begin_info.renderArea = nacho_area;  // NACHO_ALFA8\n"
            + text[idx + len(old_cls):]
        )
        cp.write_text(text)
        print(f"patched: {cp} (transfer renderArea)")
    # Contador transfer_begins no fim do overload (segundo pass_begins).
    text = cp.read_text()
    if "nacho_stat_transfer_begins.fetch_add" not in text:
        needle = (
            "  in_render_pass_ = true;\n"
            "  nacho_stat_pass_begins.fetch_add(1, std::memory_order_relaxed);  // NACHO_ALFA7\n"
            "}\n"
        )
        idx = text.rfind(needle)
        assert idx >= 0
        text = (
            text[:idx]
            + "  in_render_pass_ = true;\n"
            + "  nacho_stat_pass_begins.fetch_add(1, std::memory_order_relaxed);  // NACHO_ALFA7\n"
            + "  nacho_stat_transfer_begins.fetch_add(1, std::memory_order_relaxed);  // NACHO_ALFA8\n"
            + "}\n"
            + text[idx + len(needle):]
        )
        cp.write_text(text)
        print(f"patched: {cp} (transfer_begins)")
    # Guest overload registra area full.
    replace_once(
        cp,
        "  current_render_pass_ = use_dynamic_rendering ? VK_NULL_HANDLE : render_pass;\n"
        "  current_framebuffer_ = framebuffer;\n"
        "\n"
        "  if (use_dynamic_rendering) {\n"
        "    VkRenderingAttachmentInfo color_attachments[xenos::kMaxColorRenderTargets];\n",
        "  current_render_pass_ = use_dynamic_rendering ? VK_NULL_HANDLE : render_pass;\n"
        "  current_framebuffer_ = framebuffer;\n"
        "  // NACHO_ALFA8: guest passes always open full-framebuffer.\n"
        "  nacho_current_render_area = {{0, 0}, framebuffer->host_extent};\n"
        "  nacho_current_render_area_fb = framebuffer;\n"
        "\n"
        "  if (use_dynamic_rendering) {\n"
        "    VkRenderingAttachmentInfo color_attachments[xenos::kMaxColorRenderTargets];\n",
        "guest passes always open full-framebuffer",
    )
    # Mover o static pra antes do guest overload (uso acima da definicao
    # no transfer): o guest vem antes no arquivo, entao declarar no
    # topo, junto dos contadores, e remover a definicao duplicada.
    text = cp.read_text()
    decl = (
        "// NACHO_ALFA8: render area of the currently open pass (guest\n"
        "// passes open full-framebuffer; transfer passes may open a\n"
        "// bbox). Single command processor thread writes this.\n"
        "static VkRect2D nacho_current_render_area = {{0, 0}, {0, 0}};\n"
        "static const void* nacho_current_render_area_fb = nullptr;\n"
        "\n"
    )
    anchor = (
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_transfer_full_px{0};  // NACHO_ALFA8\n"
    )
    # NACHO_BETA1: decl already in place (beta1 state follows it,
    # so the exact decl text no longer matches verbatim) -- moving
    # again would duplicate the definition.
    if text.count("static VkRect2D nacho_current_render_area") == 1 \
            and anchor + decl not in text \
            and "nacho_fuse_last_begin" not in text:
        text = text.replace(decl, "", 1)
        assert anchor in text
        text = text.replace(anchor, anchor + decl, 1)
        cp.write_text(text)
        print(f"patched: {cp} (render area decl moved)")


    # --- 3e. Guest Enter nao reusa pass de transfer com bbox ---
    # Guest desenha tela cheia; reusar area bbox cliparia o draw.
    # So early-return se a area aberta contem o framebuffer inteiro.
    replace_once(
        cp,
        "void VulkanCommandProcessor::SubmitBarriersAndEnterRenderTargetCacheRenderPass(\n"
        "    VkRenderPass render_pass, const VulkanRenderTargetCache::Framebuffer* framebuffer) {\n"
        "  SubmitBarriers(false);\n",
        "void VulkanCommandProcessor::SubmitBarriersAndEnterRenderTargetCacheRenderPass(\n"
        "    VkRenderPass render_pass, const VulkanRenderTargetCache::Framebuffer* framebuffer) {\n"
        "  SubmitBarriers(false);\n"
        "  // NACHO_ALFA8: a transfer pass may be open with a bbox area on\n"
        "  // this framebuffer; guest draws need the full area, so close\n"
        "  // a non-containing pass instead of reusing it clipped.\n"
        "  if (in_render_pass_ && current_framebuffer_ == framebuffer &&\n"
        "      nacho_current_render_area_fb == framebuffer &&\n"
        "      (nacho_current_render_area.offset.x > 0 ||\n"
        "       nacho_current_render_area.offset.y > 0 ||\n"
        "       nacho_current_render_area.extent.width < framebuffer->host_extent.width ||\n"
        "       nacho_current_render_area.extent.height < framebuffer->host_extent.height)) {\n"
        "    EndRenderPass();\n"
        "  }\n",
        "a transfer pass may be open with a bbox area",
    )

    # --- 3d. RTC: bbox nos dois Enter de transfer/clear ---
    replace_once(
        rtc,
        "      // Perform the transfers for the render target.\n"
        "\n"
        "      command_processor_.SubmitBarriersAndEnterRenderTargetCacheRenderPass(\n"
        "          transfer_render_pass, transfer_framebuffer, transfer_dest_view, dest_rt_key.is_depth);\n",
        "      // Perform the transfers for the render target.\n"
        "\n"
        "      // NACHO_ALFA8: bounding box of every transfer rectangle\n"
        "      // (plus the resolve clear rect when it shares this pass),\n"
        "      // in host pixels, so load/store only touches that area.\n"
        "      VkRect2D nacho_bbox = {{0, 0}, {0, 0}};\n"
        "      {\n"
        "        int32_t nacho_x0 = INT32_MAX, nacho_y0 = INT32_MAX;\n"
        "        int32_t nacho_x1 = 0, nacho_y1 = 0;\n"
        "        auto nacho_grow = [&](int32_t x, int32_t y, uint32_t w, uint32_t h) {\n"
        "          nacho_x0 = std::min(nacho_x0, x);\n"
        "          nacho_y0 = std::min(nacho_y0, y);\n"
        "          nacho_x1 = std::max(nacho_x1, x + int32_t(w));\n"
        "          nacho_y1 = std::max(nacho_y1, y + int32_t(h));\n"
        "        };\n"
        "        for (const Transfer& nacho_transfer : current_transfers) {\n"
        "          Transfer::Rectangle nacho_rects[Transfer::kMaxRectanglesWithCutout];\n"
        "          uint32_t nacho_rect_count = nacho_transfer.GetRectangles(\n"
        "              dest_rt_key.base_tiles, dest_pitch_tiles, dest_rt_key.msaa_samples,\n"
        "              dest_is_64bpp, nacho_rects, resolve_clear_rectangle);\n"
        "          for (uint32_t nacho_j = 0; nacho_j < nacho_rect_count; ++nacho_j) {\n"
        "            nacho_grow(int32_t(nacho_rects[nacho_j].x_pixels *\n"
        "                               draw_resolution_scale_x()),\n"
        "                       int32_t(nacho_rects[nacho_j].y_pixels *\n"
        "                               draw_resolution_scale_y()),\n"
        "                       nacho_rects[nacho_j].width_pixels * draw_resolution_scale_x(),\n"
        "                       nacho_rects[nacho_j].height_pixels * draw_resolution_scale_y());\n"
        "          }\n"
        "        }\n"
        "        if (resolve_clear_needed) {\n"
        "          nacho_grow(resolve_clear_rect.rect.offset.x, resolve_clear_rect.rect.offset.y,\n"
        "                     resolve_clear_rect.rect.extent.width,\n"
        "                     resolve_clear_rect.rect.extent.height);\n"
        "        }\n"
        "        if (nacho_x1 > nacho_x0 && nacho_y1 > nacho_y0 && nacho_x0 != INT32_MAX) {\n"
        "          nacho_bbox = {{nacho_x0, nacho_y0},\n"
        "                        {uint32_t(nacho_x1 - nacho_x0), uint32_t(nacho_y1 - nacho_y0)}};\n"
        "        }\n"
        "      }\n"
        "      command_processor_.SubmitBarriersAndEnterRenderTargetCacheRenderPass(\n"
        "          transfer_render_pass, transfer_framebuffer, transfer_dest_view, dest_rt_key.is_depth,\n"
        "          nacho_bbox);\n",
        "NACHO_ALFA8: bounding box of every transfer rectangle",
    )
    replace_once(
        rtc,
        "    // Perform the clear.\n"
        "    if (resolve_clear_needed) {\n"
        "      command_processor_.SubmitBarriersAndEnterRenderTargetCacheRenderPass(\n"
        "          transfer_render_pass, transfer_framebuffer, transfer_dest_view, dest_rt_key.is_depth);\n",
        "    // Perform the clear.\n"
        "    if (resolve_clear_needed) {\n"
        "      // NACHO_ALFA8: clear-only pass bounded to the clear rect.\n"
        "      command_processor_.SubmitBarriersAndEnterRenderTargetCacheRenderPass(\n"
        "          transfer_render_pass, transfer_framebuffer, transfer_dest_view, dest_rt_key.is_depth,\n"
        "          resolve_clear_rect.rect);\n",
        "clear-only pass bounded to the clear rect",
    )

    # --- 4. Usage::kReadDraw ---
    replace_once(
        sm_h,
        "  enum class Usage {\n"
        "    // Index buffer, vfetch, compute read, transfer source.\n"
        "    kRead,\n",
        "  enum class Usage {\n"
        "    // Index buffer, vfetch, compute read, transfer source.\n"
        "    kRead,\n"
        "    // NACHO_ALFA8: index buffer + vfetch only (guest draw read,\n"
        "    // no compute/transfer dst stages on the flip barrier).\n"
        "    kReadDraw,\n",
        "kReadDraw",
    )
    replace_once(
        sm,
        "void VulkanSharedMemory::Use(Usage usage, std::pair<uint32_t, uint32_t> written_range) {\n"
        "  written_range.first = std::min(written_range.first, kBufferSize);\n"
        "  written_range.second = std::min(written_range.second, kBufferSize - written_range.first);\n"
        "  assert_true(usage != Usage::kRead || !written_range.second);\n",
        "void VulkanSharedMemory::Use(Usage usage, std::pair<uint32_t, uint32_t> written_range) {\n"
        "  written_range.first = std::min(written_range.first, kBufferSize);\n"
        "  written_range.second = std::min(written_range.second, kBufferSize - written_range.first);\n"
        "  assert_true((usage != Usage::kRead && usage != Usage::kReadDraw) ||\n"
        "              !written_range.second);\n"
        "  // NACHO_ALFA8: kRead is a superset of kReadDraw; downgrading\n"
        "  // needs no barrier and keeps the superset recorded, so the\n"
        "  // next draw/load does not flip again.\n"
        "  if (usage == Usage::kReadDraw && last_usage_ == Usage::kRead &&\n"
        "      !last_written_range_.second) {\n"
        "    last_written_range_ = written_range;\n"
        "    return;\n"
        "  }\n",
        "kRead is a superset of kReadDraw",
    )
    replace_once(
        sm,
        "  stage_mask = VK_PIPELINE_STAGE_VERTEX_INPUT_BIT | guest_shader_pipeline_stages_;\n"
        "  access_mask = VK_ACCESS_INDEX_READ_BIT | VK_ACCESS_SHADER_READ_BIT;\n"
        "  switch (usage) {\n"
        "    case Usage::kRead:\n",
        "  stage_mask = VK_PIPELINE_STAGE_VERTEX_INPUT_BIT | guest_shader_pipeline_stages_;\n"
        "  access_mask = VK_ACCESS_INDEX_READ_BIT | VK_ACCESS_SHADER_READ_BIT;\n"
        "  switch (usage) {\n"
        "    case Usage::kReadDraw:  // NACHO_ALFA8: no compute/transfer dst\n"
        "      break;\n"
        "    case Usage::kRead:\n",
        "case Usage::kReadDraw:",
    )
    # Draw usa kReadDraw (site do else final do IssueDraw).
    replace_once(
        cp,
        "  } else {\n"
        "    shared_memory_->Use(VulkanSharedMemory::Usage::kRead);\n"
        "  }\n"
        "\n"
        "  // After all commands that may dispatch, copy or insert barriers, submit\n",
        "  } else {\n"
        "    // NACHO_ALFA8: draw read only; narrower flip dst stages.\n"
        "    shared_memory_->Use(VulkanSharedMemory::Usage::kReadDraw);\n"
        "  }\n"
        "\n"
        "  // After all commands that may dispatch, copy or insert barriers, submit\n",
        "draw read only; narrower flip dst stages",
    )



def patch_alfa8b(sdk: pathlib.Path) -> None:
    """Alfa8b: achados da frente calor/texturas (relatorio chegou
    apos a build alfa8; incorporado antes da entrega).

    - Thread principal a 99% desde antes do guest (menu cpu ~210%):
      maior premio de calor, nao provado. Contador: tid no hot do
      main.cpp pra identificar (main Java vs SDLThread).
    - texloads: todo load e textura nova ou range invalidado por
      watch; suspeito principal resolve-to-texture (direct resolve
      so evita dump pro edram_buffer; copia resolve->shared +
      untile continuam). Contadores watch cpu vs gpu (flag
      invalidated_by_gpu existia e era ignorado) + miss de cache.
      Eviction praticamente descartada (soft 768MB+lifetime 120s,
      RSS ~650MB).
    - WriteRegister igual pagava virtual+store+atomic+gate debug
      por escrita (~67 regw/draw). Early-out total exceto regs com
      efeito colateral (scratch/COHER/DC_LUT), constskip em lote.
    - Spin do worker CP 32 yields -> 4 (evento sinalizado por
      UpdateWritePointer; timeout 2ms cobre CallInThread).
    """
    cp = sdk / "src/graphics/vulkan/command_processor.cpp"
    base_cp = sdk / "src/graphics/command_processor.cpp"
    tc = sdk / "src/graphics/pipeline/texture/cache.cpp"

    replace_once(
        cp,
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_transfer_full_px{0};  // NACHO_ALFA8\n",
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_transfer_full_px{0};  // NACHO_ALFA8\n"
        "// NACHO_ALFA8B: texture invalidation origin + cache misses.\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_tex_watch_cpu{0};  // NACHO_ALFA8B\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_tex_watch_gpu{0};  // NACHO_ALFA8B\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_tex_miss{0};  // NACHO_ALFA8B\n",
        "nacho_stat_tex_watch_cpu{0}",
    )
    replace_once(
        tc,
        "void TextureCache::WatchCallback(const std::unique_lock<std::recursive_mutex>& global_lock,\n"
        "                                 void* context, void* data, uint64_t argument,\n"
        "                                 bool invalidated_by_gpu) {\n",
        "extern \"C\" std::atomic<unsigned long long> nacho_stat_tex_watch_cpu;  // NACHO_ALFA8B\n"
        "extern \"C\" std::atomic<unsigned long long> nacho_stat_tex_watch_gpu;  // NACHO_ALFA8B\n"
        "extern \"C\" std::atomic<unsigned long long> nacho_stat_tex_miss;  // NACHO_ALFA8B\n"
        "void TextureCache::WatchCallback(const std::unique_lock<std::recursive_mutex>& global_lock,\n"
        "                                 void* context, void* data, uint64_t argument,\n"
        "                                 bool invalidated_by_gpu) {\n"
        "  // NACHO_ALFA8B: gpu = resolve/memexport round-trip suspect.\n"
        "  (invalidated_by_gpu ? nacho_stat_tex_watch_gpu : nacho_stat_tex_watch_cpu)\n"
        "      .fetch_add(1, std::memory_order_relaxed);\n",
        "nacho_stat_tex_watch_gpu : nacho_stat_tex_watch_cpu",
    )
    replace_once(
        tc,
        "  auto found_texture_it = textures_.find(key);\n"
        "  if (found_texture_it != textures_.end()) {\n"
        "    return found_texture_it->second.get();\n"
        "  }\n",
        "  auto found_texture_it = textures_.find(key);\n"
        "  if (found_texture_it != textures_.end()) {\n"
        "    return found_texture_it->second.get();\n"
        "  }\n"
        "  nacho_stat_tex_miss.fetch_add(1, std::memory_order_relaxed);  // NACHO_ALFA8B\n",
        "nacho_stat_tex_miss.fetch_add",
    )
    # WriteRegister igual: early-out exceto efeito colateral.
    replace_once(
        cp,
        "void VulkanCommandProcessor::WriteRegister(uint32_t index, uint32_t value) {\n"
        "  const bool nacho_unchanged =\n"
        "      index < RegisterFile::kRegisterCount &&\n"
        "      register_file_->values[index] == value;\n"
        "  CommandProcessor::WriteRegister(index, value);\n"
        "  if (nacho_unchanged) {\n"
        "    nacho_stat_const_skipped.fetch_add(1, std::memory_order_relaxed);\n",
        "void VulkanCommandProcessor::WriteRegister(uint32_t index, uint32_t value) {\n"
        "  const bool nacho_unchanged =\n"
        "      index < RegisterFile::kRegisterCount &&\n"
        "      register_file_->values[index] == value;\n"
        "  // NACHO_ALFA8B: identical write to a register without side\n"
        "  // effects (all but scratch/COHER/DC_LUT in the base switch)\n"
        "  // changes nothing: skip virtual call, volatile store, debug\n"
        "  // gate and per-write atomic. ~67 regw/draw in heavy area.\n"
        "  if (nacho_unchanged &&\n"
        "      !(index >= XE_GPU_REG_SCRATCH_REG0 && index <= XE_GPU_REG_SCRATCH_REG7) &&\n"
        "      index != XE_GPU_REG_COHER_STATUS_HOST &&\n"
        "      index != XE_GPU_REG_DC_LUT_RW_INDEX &&\n"
        "      index != XE_GPU_REG_DC_LUT_SEQ_COLOR) {\n"
        "    static thread_local unsigned int nacho_skip_batch = 0;\n"
        "    if (++nacho_skip_batch >= 1024) {\n"
        "      nacho_stat_const_skipped.fetch_add(nacho_skip_batch,\n"
        "                                         std::memory_order_relaxed);\n"
        "      nacho_skip_batch = 0;\n"
        "    }\n"
        "    return;\n"
        "  }\n"
        "  CommandProcessor::WriteRegister(index, value);\n"
        "  if (nacho_unchanged) {\n"
        "    nacho_stat_const_skipped.fetch_add(1, std::memory_order_relaxed);\n",
        "identical write to a register without side",
    )
    replace_once(
        base_cp,
        "        if (loop_count > 32) {\n",
        "        if (loop_count > 4) {  // NACHO_ALFA8B: was 32 yields\n",
        "NACHO_ALFA8B: was 32 yields",
    )


def patch_alfa9(sdk: pathlib.Path) -> None:
    """Alfa9: spin da TimerQueue (calor) + direct resolve RT->textura.

    FRENTE 1 (calor): thread ho.revelations2 a 99-100% desde antes do
    guest (log alfa8 t=10 cpu=214% sem draws) e a dispatch thread da
    rex::thread::TimerQueue. Fila vazia -> wait ate time_point::max()
    via NachoBlockingWaitStrategy; com minSdk=29 o libc++ nao usa
    pthread_cond_clockwait e o wait_for de ~292 anos retorna na hora:
    busy-loop de um core inteiro. Correcao: clamp do timeout pra
    now+1s no overload time_point (publish() acorda na hora via
    signal_all_when_blocking; vencimento finito continua exato, so
    acorda 1x/s a toa quando ocioso). Junto: truncar nome de thread
    em 15 chars (bionic rejeita >15 com ERANGE e a thread herdava o
    nome do pacote -- por isso "ho.revelations2"). Contador
    nacho_timer_wait_iters -> timer_iters_s na linha perf.
    Aceite: ho.revelations2 some do hot=, cpu menu ~210% -> ~110%.

    FRENTE 2 (engasgo): round-trip resolve->shared->untile->re-upload
    (~74 ciclos/frame na abertura do olho, texwatch_gpu 966/973 em
    t=50). Fase 1 segura, atras de nacho_alfa9_direct_tex_resolve
    (hot reload, ligado): copia direta RT->VkImage da textura com
    vkCmdCopyImage (identidade 1x: RT k_8_8_8_8 = R8G8B8A8_UNORM =
    textura host; formato host igual exigido em runtime, entao so
    casos bitwise de verdade entram -- sem shader novo, sem STORAGE
    na textura, que ja e TRANSFER_DST; RT ganha TRANSFER_SRC so se o
    formato suportar). Subconjunto estreito: cor, escala 1, MSAA 1x,
    exp_bias 0, sem swap, sem array/slice, formato bitwise-equivalente
    e igual ao da textura, pitch igual, destino tiled 2D unico,
    textura existente up-to-date ou cobertura total do nivel 0,
    casamento unico por base_page (indice reverso novo), RT unico
    dono de todo o retangulo com base/pitch/formato da superficie.
    Fora disso: fallback pro caminho atual intacto, com um contador
    por motivo. Coerencia: dump+dispatch pra shared memory CONTINUAM
    (espelho pra outras views/eviction/vertex fetch) e o clear
    pos-resolve tambem; so a textura casada e isentada da invalidacao
    do watch (token de geracao; re-arme do watch sob o mesmo lock
    global que serializa a invalidacao CPU -- re-armar dentro do
    callback inseriria nodes nos buckets durante a iteracao do
    FireWatches). MSAA fica no fallback nesta fase; o histograma
    (res_msaa2/4_s, fb_msaa_s) diz quanto custa.
    """
    tq = sdk / "src/core/timer_queue.cpp"
    tp = sdk / "src/core/threading_posix.cpp"
    draw_h = sdk / "include/rex/graphics/util/draw.h"
    draw_cpp = sdk / "src/graphics/util/draw.cpp"
    tc_h = sdk / "include/rex/graphics/pipeline/texture/cache.h"
    tc_cpp = sdk / "src/graphics/pipeline/texture/cache.cpp"
    vtc_h = sdk / "include/rex/graphics/vulkan/texture_cache.h"
    vtc_cpp = sdk / "src/graphics/vulkan/texture_cache.cpp"
    dcb_h = sdk / "include/rex/graphics/vulkan/deferred_command_buffer.h"
    dcb_cpp = sdk / "src/graphics/vulkan/deferred_command_buffer.cpp"
    rtc_h = sdk / "include/rex/graphics/vulkan/render_target_cache.h"
    rtc_cpp = sdk / "src/graphics/vulkan/render_target_cache.cpp"
    cp_cpp = sdk / "src/graphics/vulkan/command_processor.cpp"

    # ================= FRENTE 1: spin da TimerQueue =================
    replace_once(
        tq,
        "#include <condition_variable>\n",
        "#include <atomic>  // NACHO_ALFA9\n#include <condition_variable>\n",
        "#include <atomic>  // NACHO_ALFA9",
    )
    replace_once(
        tq,
        "namespace rex::thread {\n",
        "// NACHO_ALFA9: wait_until_published entries of the timer dispatch\n"
        "// thread. Idle must be ~1/s after the timeout clamp below; a\n"
        "// busy-loop shows up here as millions/s.\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_timer_wait_iters{0};  // NACHO_ALFA9\n"
        "\n"
        "namespace rex::thread {\n",
        "nacho_timer_wait_iters{0}",
    )
    replace_once(
        tq,
        "      const std::chrono::time_point<Clock, Duration>& timeout_time) {\n"
        "    std::unique_lock<std::mutex> lock(mutex_);\n"
        "    dp::sequence_t result = Minimum(sequence, count, sequences);\n"
        "    cond_.wait_until(lock, timeout_time, [&]() {\n"
        "      result = Minimum(sequence, count, sequences);\n"
        "      return result >= sequence;\n"
        "    });\n"
        "    return result;\n"
        "  }\n",
        "      const std::chrono::time_point<Clock, Duration>& timeout_time) {\n"
        "    std::unique_lock<std::mutex> lock(mutex_);\n"
        "    nacho_timer_wait_iters.fetch_add(1, std::memory_order_relaxed);  // NACHO_ALFA9\n"
        "    dp::sequence_t result = Minimum(sequence, count, sequences);\n"
        "    // NACHO_ALFA9: clamp the wait to at most 1 s. With an empty\n"
        "    // timer queue the dispatch thread waits until\n"
        "    // time_point::max(); on Android (minSdk 29) libc++ has no\n"
        "    // pthread_cond_clockwait, so the ~292-year wait_for returns\n"
        "    // immediately and the thread busy-loops a whole core (the\n"
        "    // 99-100% \"ho.revelations2\" thread, cpu ~210% in the menu\n"
        "    // before the guest even starts). publish() still wakes the\n"
        "    // wait instantly via signal_all_when_blocking, and a finite\n"
        "    // due time below the clamp stays exact; idle cost is one\n"
        "    // wakeup per second.\n"
        "    const auto nacho_clamped_timeout = Clock::now() + std::chrono::seconds(1);\n"
        "    const auto nacho_predicate = [&]() {\n"
        "      result = Minimum(sequence, count, sequences);\n"
        "      return result >= sequence;\n"
        "    };\n"
        "    if (nacho_clamped_timeout < timeout_time) {\n"
        "      cond_.wait_until(lock, nacho_clamped_timeout, nacho_predicate);\n"
        "    } else {\n"
        "      cond_.wait_until(lock, timeout_time, nacho_predicate);\n"
        "    }\n"
        "    return result;\n"
        "  }\n",
        "nacho_clamped_timeout",
    )
    replace_once(
        tp,
        "void set_current_thread_name(const std::string_view name) {\n"
        "#if defined(__APPLE__)\n"
        "  pthread_setname_np(std::string(name).c_str());\n"
        "#else\n"
        "  pthread_setname_np(pthread_self(), std::string(name).c_str());\n"
        "#endif\n",
        "void set_current_thread_name(const std::string_view name) {\n"
        "  // NACHO_ALFA9: bionic rejects names over 15 chars with ERANGE\n"
        "  // and keeps the inherited package name (\"rex::thread::TimerQueue\"\n"
        "  // showed up as \"ho.revelations2\" in perf logs). Truncate.\n"
        "  const std::string nacho_truncated_name(name.substr(0, 15));\n"
        "#if defined(__APPLE__)\n"
        "  pthread_setname_np(nacho_truncated_name.c_str());\n"
        "#else\n"
        "  pthread_setname_np(pthread_self(), nacho_truncated_name.c_str());\n"
        "#endif\n",
        "nacho_truncated_name",
    )

    # ================= Contadores (definicoes) =================
    alfa9_counters = [
        "nacho_stat_resolves", "nacho_stat_res_color", "nacho_stat_res_depth",
        "nacho_stat_res_msaa2", "nacho_stat_res_msaa4", "nacho_stat_res_expbias",
        "nacho_stat_res_swap", "nacho_stat_res_array", "nacho_stat_res_partial",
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
    ]
    counter_defs = "".join(
        'extern "C" __attribute__((visibility("default")))\n'
        f"std::atomic<unsigned long long> {name}{{0}};  // NACHO_ALFA9\n"
        for name in alfa9_counters
    )
    replace_once(
        cp_cpp,
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_tex_miss{0};  // NACHO_ALFA8B\n",
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_tex_miss{0};  // NACHO_ALFA8B\n"
        "// NACHO_ALFA9: resolve histogram + direct RT->texture resolve\n"
        "// hits/fallback reasons (see patch_alfa9 in patch_rexglue.py).\n"
        + counter_defs,
        "nacho_stat_resolves{0}",
    )

    # ================= ResolveInfo: origem do retangulo =================
    replace_once(
        draw_h,
        "  uint32_t rb_depth_clear;\n"
        "  uint32_t rb_color_clear;\n"
        "  uint32_t rb_color_clear_lo;\n",
        "  uint32_t rb_depth_clear;\n"
        "  uint32_t rb_color_clear;\n"
        "  uint32_t rb_color_clear_lo;\n"
        "\n"
        "  // NACHO_ALFA9: top-left of the resolve rectangle in surface\n"
        "  // (= destination texture) coordinates. The packed coordinate\n"
        "  // info only carries modular offsets, which is not enough to\n"
        "  // place a direct RT->texture copy.\n"
        "  uint32_t nacho_rect_x0 = 0;\n"
        "  uint32_t nacho_rect_y0 = 0;\n",
        "nacho_rect_x0",
    )
    replace_once(
        draw_cpp,
        "  info_out.coordinate_info.width_div_8 = uint32_t(x1 - x0) >> xenos::kResolveAlignmentPixelsLog2;\n",
        "  info_out.nacho_rect_x0 = uint32_t(x0);  // NACHO_ALFA9\n"
        "  info_out.nacho_rect_y0 = uint32_t(y0);  // NACHO_ALFA9\n"
        "  info_out.coordinate_info.width_div_8 = uint32_t(x1 - x0) >> xenos::kResolveAlignmentPixelsLog2;\n",
        "info_out.nacho_rect_x0",
    )

    # ================= TextureCache: indice reverso + isencao =================
    # Repair: the first alfa9 cut declared the exempt method in the
    # public section, before the nested Texture class exists. Remove
    # that misplaced declaration; it is re-inserted in the protected
    # section below (after Texture is defined).
    _tc_h_text = tc_h.read_text()
    _misplaced = (
        "  void MarkRangeAsResolved(uint32_t start_unscaled, uint32_t length_unscaled);\n"
        "  // NACHO_ALFA9: MarkRangeAsResolved, but the given texture (whose\n"
        "  // base level was just written directly by a resolve copy and\n"
        "  // whose generation token matches) is exempted from the watch\n"
        "  // invalidation: its base watch is re-armed and it stays\n"
        "  // up-to-date, all under the global lock that serializes CPU\n"
        "  // invalidation. Other textures/views are invalidated as usual.\n"
        "  // Returns whether the exemption was applied.\n"
        "  bool MarkRangeAsResolvedNachoExempt(uint32_t start_unscaled, uint32_t length_unscaled,\n"
        "                                      Texture* exempt_texture, uint64_t generation);\n"
    )
    if _misplaced in _tc_h_text:
        tc_h.write_text(_tc_h_text.replace(
            _misplaced,
            "  void MarkRangeAsResolved(uint32_t start_unscaled, uint32_t length_unscaled);\n",
            1))
    # Repair: a marker change mid-alfa9 inserted the reverse-index
    # declaration twice. Drop duplicates, keep one.
    _tc_h_text = tc_h.read_text()
    _find_decl = (
        "\n"
        "  // NACHO_ALFA9: textures whose base level starts at the given\n"
        "  // physical 4 KB page (reverse index over textures_, maintained\n"
        "  // on create/evict/clear). Used to match a resolve destination\n"
        "  // to an existing texture without scanning the whole cache.\n"
        "  void NachoFindTexturesByBasePage(uint32_t base_page,\n"
        "                                   std::vector<Texture*>& textures_out) const;\n"
    )
    while _tc_h_text.count(_find_decl) > 1:
        _last = _tc_h_text.rfind(_find_decl)
        _tc_h_text = _tc_h_text[:_last] + _tc_h_text[_last + len(_find_decl):]
        tc_h.write_text(_tc_h_text)
    replace_once(
        tc_h,
        "    void WatchCallback(const std::unique_lock<std::recursive_mutex>& global_lock, bool is_mip);\n",
        "    void WatchCallback(const std::unique_lock<std::recursive_mutex>& global_lock, bool is_mip);\n"
        "\n"
        "    // NACHO_ALFA9: direct-resolve generation token + base watch\n"
        "    // re-arm for the watch exemption (see\n"
        "    // MarkRangeAsResolvedNachoExempt).\n"
        "    uint64_t nacho_direct_resolve_generation() const {\n"
        "      return nacho_direct_resolve_generation_;\n"
        "    }\n"
        "    uint64_t NachoBumpDirectResolveGeneration() {\n"
        "      return ++nacho_direct_resolve_generation_;\n"
        "    }\n"
        "    bool NachoRearmBaseWatchIfOutdated(\n"
        "        const std::unique_lock<std::recursive_mutex>& global_lock);\n",
        "NachoRearmBaseWatchIfOutdated",
    )
    replace_once(
        tc_h,
        "    bool base_outdated_ = false;\n",
        "    bool base_outdated_ = false;\n"
        "    uint64_t nacho_direct_resolve_generation_ = 0;  // NACHO_ALFA9\n",
        "nacho_direct_resolve_generation_ = 0",
    )
    replace_once(
        tc_h,
        "  Texture* FindOrCreateTexture(TextureKey key);\n",
        "  Texture* FindOrCreateTexture(TextureKey key);\n"
        "\n"
        "  // NACHO_ALFA9: textures whose base level starts at the given\n"
        "  // physical 4 KB page (reverse index over textures_, maintained\n"
        "  // on create/evict/clear). Used to match a resolve destination\n"
        "  // to an existing texture without scanning the whole cache.\n"
        "  void NachoFindTexturesByBasePage(uint32_t base_page,\n"
        "                                   std::vector<Texture*>& textures_out) const;\n"
        "\n"
        "  // NACHO_ALFA9: MarkRangeAsResolved, but the given texture (whose\n"
        "  // base level was just written directly by a resolve copy and\n"
        "  // whose generation token matches) is exempted from the watch\n"
        "  // invalidation: its base watch is re-armed and it stays\n"
        "  // up-to-date, all under the global lock that serializes CPU\n"
        "  // invalidation. Other textures/views are invalidated as usual.\n"
        "  // Returns whether the exemption was applied.\n"
        "  bool MarkRangeAsResolvedNachoExempt(uint32_t start_unscaled, uint32_t length_unscaled,\n"
        "                                      Texture* exempt_texture, uint64_t generation);\n",
        "bool MarkRangeAsResolvedNachoExempt(uint32_t start_unscaled",
    )
    replace_once(
        tc_h,
        "  std::unordered_map<TextureKey, std::unique_ptr<Texture>, TextureKey::Hasher> textures_;\n",
        "  std::unordered_map<TextureKey, std::unique_ptr<Texture>, TextureKey::Hasher> textures_;\n"
        "  // NACHO_ALFA9: base_page -> textures (reverse index).\n"
        "  std::unordered_map<uint32_t, std::vector<Texture*>> nacho_textures_by_base_page_;\n",
        "nacho_textures_by_base_page_",
    )
    # Indice: criacao.
    replace_once(
        tc_cpp,
        "    texture = textures_.emplace(key, std::move(new_texture)).first->second.get();\n"
        "  }\n",
        "    texture = textures_.emplace(key, std::move(new_texture)).first->second.get();\n"
        "    // NACHO_ALFA9: reverse index by base page.\n"
        "    if (key.base_page) {\n"
        "      nacho_textures_by_base_page_[key.base_page].push_back(texture);\n"
        "    }\n"
        "  }\n",
        "nacho_textures_by_base_page_[key.base_page]",
    )
    # Indice: eviction.
    replace_once(
        tc_cpp,
        "    if (found_texture_it != textures_.end()) {\n"
        "      assert_true(found_texture_it->second.get() == texture);\n"
        "      textures_.erase(found_texture_it);\n",
        "    if (found_texture_it != textures_.end()) {\n"
        "      assert_true(found_texture_it->second.get() == texture);\n"
        "      // NACHO_ALFA9: drop from the reverse index before destroying.\n"
        "      if (texture->key().base_page) {\n"
        "        auto nacho_index_it = nacho_textures_by_base_page_.find(texture->key().base_page);\n"
        "        if (nacho_index_it != nacho_textures_by_base_page_.end()) {\n"
        "          auto& nacho_index_list = nacho_index_it->second;\n"
        "          nacho_index_list.erase(\n"
        "              std::remove(nacho_index_list.begin(), nacho_index_list.end(), texture),\n"
        "              nacho_index_list.end());\n"
        "          if (nacho_index_list.empty()) {\n"
        "            nacho_textures_by_base_page_.erase(nacho_index_it);\n"
        "          }\n"
        "        }\n"
        "      }\n"
        "      textures_.erase(found_texture_it);\n",
        "drop from the reverse index",
    )
    # Indice: clear total.
    replace_once(
        tc_cpp,
        "void TextureCache::DestroyAllTextures(bool from_destructor) {\n"
        "  ResetTextureBindings(from_destructor);\n"
        "  textures_.clear();\n",
        "void TextureCache::DestroyAllTextures(bool from_destructor) {\n"
        "  ResetTextureBindings(from_destructor);\n"
        "  nacho_textures_by_base_page_.clear();  // NACHO_ALFA9\n"
        "  textures_.clear();\n",
        "nacho_textures_by_base_page_.clear()",
    )
    # Implementacoes: find + rearm + exempt (apos MarkRangeAsResolved).
    replace_once(
        tc_cpp,
        "  // Invalidate textures. Toggling individual textures between scaled and\n"
        "  // unscaled also relies on invalidation through shared memory.\n"
        "  shared_memory().RangeWrittenByGpu(start_unscaled, length_unscaled);\n"
        "}\n",
        "  // Invalidate textures. Toggling individual textures between scaled and\n"
        "  // unscaled also relies on invalidation through shared memory.\n"
        "  shared_memory().RangeWrittenByGpu(start_unscaled, length_unscaled);\n"
        "}\n"
        "\n"
        "// NACHO_ALFA9: reverse-index lookup for resolve destination matching.\n"
        "void TextureCache::NachoFindTexturesByBasePage(\n"
        "    uint32_t base_page, std::vector<Texture*>& textures_out) const {\n"
        "  textures_out.clear();\n"
        "  auto it = nacho_textures_by_base_page_.find(base_page);\n"
        "  if (it != nacho_textures_by_base_page_.end()) {\n"
        "    textures_out = it->second;\n"
        "  }\n"
        "}\n"
        "\n"
        "// NACHO_ALFA9: undo a base-level watch invalidation for a texture\n"
        "// whose base level was just written by a direct resolve copy. The\n"
        "// watch already fired and unlinked itself; re-arm it and mark the\n"
        "// base up-to-date. Caller must hold the global lock (the same lock\n"
        "// CPU invalidation takes), so no CPU write can slip between the\n"
        "// invalidation and the re-arm. Mips are untouched.\n"
        "bool TextureCache::Texture::NachoRearmBaseWatchIfOutdated(\n"
        "    const std::unique_lock<std::recursive_mutex>& global_lock) {\n"
        "  (void)global_lock;\n"
        "  if (!base_outdated_) {\n"
        "    return false;\n"
        "  }\n"
        "  assert_not_zero(GetGuestBaseSize());\n"
        "  base_outdated_ = false;\n"
        "  base_watch_handle_ = texture_cache().shared_memory().WatchMemoryRange(\n"
        "      key().base_page << 12, GetGuestBaseSize(), TextureCache::WatchCallback, this, nullptr, 0);\n"
        "  outdated_mask_.fetch_and(~kOutdatedBitBase, std::memory_order_release);\n"
        "  return true;\n"
        "}\n"
        "\n"
        "// NACHO_ALFA9: see declaration. Holding the global lock across\n"
        "// MarkRangeAsResolved is consistent with existing locking:\n"
        "// FireWatches, MakeRangeValid and EnableAccessCallbacks all take\n"
        "// the same recursive mutex.\n"
        "bool TextureCache::MarkRangeAsResolvedNachoExempt(uint32_t start_unscaled,\n"
        "                                                  uint32_t length_unscaled,\n"
        "                                                  Texture* exempt_texture,\n"
        "                                                  uint64_t generation) {\n"
        "  auto global_lock = global_critical_region_.Acquire();\n"
        "  MarkRangeAsResolved(start_unscaled, length_unscaled);\n"
        "  if (!exempt_texture ||\n"
        "      exempt_texture->nacho_direct_resolve_generation() != generation) {\n"
        "    return false;\n"
        "  }\n"
        "  return exempt_texture->NachoRearmBaseWatchIfOutdated(global_lock);\n"
        "}\n",
        "MarkRangeAsResolvedNachoExempt",
    )

    # ================= VulkanTextureCache: candidatos + prepare =================
    replace_once(
        vtc_h,
        " protected:\n"
        "  bool IsSignedVersionSeparateForFormat(TextureKey key) const override;\n",
        "  // NACHO_ALFA9: direct RT->texture resolve support. Candidate is a\n"
        "  // plain-data snapshot of a texture whose base level starts at a\n"
        "  // given physical page; texture is an opaque handle back into\n"
        "  // this cache (Texture/TextureKey are protected in the base).\n"
        "  struct NachoDirectResolveCandidate {\n"
        "    void* texture = nullptr;\n"
        "    uint32_t base_page = 0;\n"
        "    uint32_t mip_page = 0;\n"
        "    uint32_t width = 0;\n"
        "    uint32_t height = 0;\n"
        "    uint32_t pitch_texels = 0;\n"
        "    uint32_t format = 0;\n"
        "    uint32_t endianness = 0;\n"
        "    uint32_t dimension = 0;\n"
        "    uint32_t depth_or_array_size = 0;\n"
        "    uint32_t mip_max_level = 0;\n"
        "    bool tiled = false;\n"
        "    bool packed_mips = false;\n"
        "    bool signed_separate = false;\n"
        "    bool scaled_resolve = false;\n"
        "    bool base_outdated = false;\n"
        "    VkFormat host_format = VK_FORMAT_UNDEFINED;\n"
        "  };\n"
        "  uint32_t NachoCollectDirectResolveCandidates(\n"
        "      uint32_t base_page, NachoDirectResolveCandidate* candidates_out,\n"
        "      uint32_t max_candidates);\n"
        "  // Transitions the texture image to transfer-destination usage\n"
        "  // (pushing the barrier), marks it used, returns the image. The\n"
        "  // texture already has TRANSFER_DST usage from creation.\n"
        "  VkImage NachoPrepareDirectResolveCopy(void* texture);\n"
        "  uint64_t NachoBumpDirectResolveGeneration(void* texture);\n"
        "  bool NachoMarkRangeAsResolvedExempt(uint32_t start, uint32_t length, void* texture,\n"
        "                                      uint64_t generation);\n"
        "\n"
        " protected:\n"
        "  bool IsSignedVersionSeparateForFormat(TextureKey key) const override;\n",
        "NachoDirectResolveCandidate",
    )
    replace_once(
        vtc_cpp,
        "bool VulkanTextureCache::EnsureScaledResolveMemoryCommitted(uint32_t start_unscaled,\n",
        "// NACHO_ALFA9: direct RT->texture resolve support (see header).\n"
        "uint32_t VulkanTextureCache::NachoCollectDirectResolveCandidates(\n"
        "    uint32_t base_page, NachoDirectResolveCandidate* candidates_out,\n"
        "    uint32_t max_candidates) {\n"
        "  std::vector<Texture*> textures;\n"
        "  NachoFindTexturesByBasePage(base_page, textures);\n"
        "  uint32_t count = 0;\n"
        "  for (Texture* texture : textures) {\n"
        "    if (count >= max_candidates) {\n"
        "      break;\n"
        "    }\n"
        "    const TextureKey& key = texture->key();\n"
        "    NachoDirectResolveCandidate& candidate = candidates_out[count++];\n"
        "    candidate.texture = texture;\n"
        "    candidate.base_page = key.base_page;\n"
        "    candidate.mip_page = key.mip_page;\n"
        "    candidate.width = key.GetWidth();\n"
        "    candidate.height = key.GetHeight();\n"
        "    candidate.pitch_texels = key.pitch << 5;\n"
        "    candidate.format = uint32_t(key.format);\n"
        "    candidate.endianness = uint32_t(key.endianness);\n"
        "    candidate.dimension = uint32_t(key.dimension);\n"
        "    candidate.depth_or_array_size = key.GetDepthOrArraySize();\n"
        "    candidate.mip_max_level = key.mip_max_level;\n"
        "    candidate.tiled = key.tiled != 0;\n"
        "    candidate.packed_mips = key.packed_mips != 0;\n"
        "    candidate.signed_separate = key.signed_separate != 0;\n"
        "    candidate.scaled_resolve = key.scaled_resolve != 0;\n"
        "    candidate.base_outdated =\n"
        "        (texture->outdated_mask() & Texture::kOutdatedBitBase) != 0;\n"
        "    // Host format exactly as CreateTexture picks it.\n"
        "    const HostFormatPair& host_format = GetHostFormatPair(key);\n"
        "    if (host_format.format_signed.format == VK_FORMAT_UNDEFINED) {\n"
        "      candidate.host_format = host_format.format_unsigned.format;\n"
        "    } else if (host_format.format_unsigned.format == VK_FORMAT_UNDEFINED) {\n"
        "      candidate.host_format = host_format.format_signed.format;\n"
        "    } else if (IsSignedVersionSeparateForFormat(key)) {\n"
        "      candidate.host_format = key.signed_separate ? host_format.format_signed.format\n"
        "                                                  : host_format.format_unsigned.format;\n"
        "    } else {\n"
        "      candidate.host_format = host_format.format_unsigned.format;\n"
        "    }\n"
        "  }\n"
        "  return count;\n"
        "}\n"
        "\n"
        "VkImage VulkanTextureCache::NachoPrepareDirectResolveCopy(void* texture) {\n"
        "  VulkanTexture* vulkan_texture =\n"
        "      static_cast<VulkanTexture*>(static_cast<Texture*>(texture));\n"
        "  vulkan_texture->MarkAsUsed();\n"
        "  VulkanTexture::Usage old_usage =\n"
        "      vulkan_texture->SetUsage(VulkanTexture::Usage::kTransferDestination);\n"
        "  if (old_usage != VulkanTexture::Usage::kTransferDestination) {\n"
        "    VkPipelineStageFlags src_stage_mask, dst_stage_mask;\n"
        "    VkAccessFlags src_access_mask, dst_access_mask;\n"
        "    VkImageLayout old_layout, new_layout;\n"
        "    GetTextureUsageMasks(old_usage, src_stage_mask, src_access_mask, old_layout);\n"
        "    GetTextureUsageMasks(VulkanTexture::Usage::kTransferDestination, dst_stage_mask,\n"
        "                         dst_access_mask, new_layout);\n"
        "    command_processor_.PushImageMemoryBarrier(\n"
        "        vulkan_texture->image(), ui::vulkan::util::InitializeSubresourceRange(),\n"
        "        src_stage_mask, dst_stage_mask, src_access_mask, dst_access_mask, old_layout,\n"
        "        new_layout);\n"
        "  }\n"
        "  return vulkan_texture->image();\n"
        "}\n"
        "\n"
        "uint64_t VulkanTextureCache::NachoBumpDirectResolveGeneration(void* texture) {\n"
        "  return static_cast<Texture*>(texture)->NachoBumpDirectResolveGeneration();\n"
        "}\n"
        "\n"
        "bool VulkanTextureCache::NachoMarkRangeAsResolvedExempt(uint32_t start, uint32_t length,\n"
        "                                                        void* texture,\n"
        "                                                        uint64_t generation) {\n"
        "  return MarkRangeAsResolvedNachoExempt(start, length, static_cast<Texture*>(texture),\n"
        "                                        generation);\n"
        "}\n"
        "\n"
        "bool VulkanTextureCache::EnsureScaledResolveMemoryCommitted(uint32_t start_unscaled,\n",
        "NachoCollectDirectResolveCandidates",
    )

    # ================= DeferredCommandBuffer: CmdVkCopyImage =================
    replace_once(
        dcb_h,
        "    kVkCopyBuffer,\n"
        "    kVkCopyBufferToImage,\n",
        "    kVkCopyBuffer,\n"
        "    kVkCopyBufferToImage,\n"
        "    kVkCopyImage,  // NACHO_ALFA9\n",
        "kVkCopyImage",
    )
    replace_once(
        dcb_h,
        "  struct ArgsVkCopyBufferToImage {\n"
        "    VkBuffer src_buffer;\n"
        "    VkImage dst_image;\n"
        "    VkImageLayout dst_image_layout;\n"
        "    uint32_t region_count;\n"
        "    // Followed by aligned VkBufferImageCopy[].\n"
        "    static_assert(alignof(VkBufferImageCopy) <= alignof(uintmax_t));\n"
        "  };\n",
        "  struct ArgsVkCopyBufferToImage {\n"
        "    VkBuffer src_buffer;\n"
        "    VkImage dst_image;\n"
        "    VkImageLayout dst_image_layout;\n"
        "    uint32_t region_count;\n"
        "    // Followed by aligned VkBufferImageCopy[].\n"
        "    static_assert(alignof(VkBufferImageCopy) <= alignof(uintmax_t));\n"
        "  };\n"
        "\n"
        "  // NACHO_ALFA9: direct RT->texture resolve copy.\n"
        "  struct ArgsVkCopyImage {\n"
        "    VkImage src_image;\n"
        "    VkImageLayout src_image_layout;\n"
        "    VkImage dst_image;\n"
        "    VkImageLayout dst_image_layout;\n"
        "    uint32_t region_count;\n"
        "    // Followed by aligned VkImageCopy[].\n"
        "    static_assert(alignof(VkImageCopy) <= alignof(uintmax_t));\n"
        "  };\n",
        "ArgsVkCopyImage",
    )
    replace_once(
        dcb_h,
        "  void CmdVkCopyQueryPoolResults(VkQueryPool query_pool, uint32_t first_query, uint32_t query_count,\n",
        "  // NACHO_ALFA9: direct RT->texture resolve copy.\n"
        "  void CmdVkCopyImage(VkImage src_image, VkImageLayout src_image_layout, VkImage dst_image,\n"
        "                      VkImageLayout dst_image_layout, uint32_t region_count,\n"
        "                      const VkImageCopy* regions) {\n"
        "    const size_t header_size = rex::align(sizeof(ArgsVkCopyImage), alignof(VkImageCopy));\n"
        "    uint8_t* args_ptr = reinterpret_cast<uint8_t*>(\n"
        "        WriteCommand(Command::kVkCopyImage, header_size + sizeof(VkImageCopy) * region_count));\n"
        "    auto& args = *reinterpret_cast<ArgsVkCopyImage*>(args_ptr);\n"
        "    args.src_image = src_image;\n"
        "    args.src_image_layout = src_image_layout;\n"
        "    args.dst_image = dst_image;\n"
        "    args.dst_image_layout = dst_image_layout;\n"
        "    args.region_count = region_count;\n"
        "    std::memcpy(args_ptr + header_size, regions, sizeof(VkImageCopy) * region_count);\n"
        "  }\n"
        "\n"
        "  void CmdVkCopyQueryPoolResults(VkQueryPool query_pool, uint32_t first_query, uint32_t query_count,\n",
        "CmdVkCopyImage(VkImage src_image",
    )
    replace_once(
        dcb_cpp,
        "      case Command::kVkCopyQueryPoolResults: {\n",
        "      case Command::kVkCopyImage: {  // NACHO_ALFA9\n"
        "        auto& args = *reinterpret_cast<const ArgsVkCopyImage*>(stream);\n"
        "        dfn.vkCmdCopyImage(\n"
        "            command_buffer, args.src_image, args.src_image_layout, args.dst_image,\n"
        "            args.dst_image_layout, args.region_count,\n"
        "            reinterpret_cast<const VkImageCopy*>(\n"
        "                reinterpret_cast<const uint8_t*>(stream) +\n"
        "                rex::align(sizeof(ArgsVkCopyImage), alignof(VkImageCopy))));\n"
        "      } break;\n"
        "\n"
        "      case Command::kVkCopyQueryPoolResults: {\n",
        "Command::kVkCopyImage",
    )

    # vkCmdCopyImage nao estava na tabela curada de funcoes do device.
    replace_once(
        sdk / "include/rex/ui/vulkan/functions/device_1_0.inc",
        "XE_UI_VULKAN_FUNCTION(vkCmdCopyBufferToImage)\n",
        "XE_UI_VULKAN_FUNCTION(vkCmdCopyBufferToImage)\n"
        "XE_UI_VULKAN_FUNCTION(vkCmdCopyImage)  // NACHO_ALFA9\n",
        "XE_UI_VULKAN_FUNCTION(vkCmdCopyImage)",
    )

    # ================= RenderTarget: TRANSFER_SRC opcional =================
    replace_once(
        rtc_h,
        "    uint32_t temporary_sort_index() const { return temporary_sort_index_; }\n"
        "    void SetTemporarySortIndex(uint32_t index) { temporary_sort_index_ = index; }\n",
        "    uint32_t temporary_sort_index() const { return temporary_sort_index_; }\n"
        "    void SetTemporarySortIndex(uint32_t index) { temporary_sort_index_ = index; }\n"
        "\n"
        "    // NACHO_ALFA9: image was created with TRANSFER_SRC usage (only\n"
        "    // when the format supports it), so a direct resolve copy can\n"
        "    // read it with vkCmdCopyImage.\n"
        "    bool nacho_transfer_src_supported() const { return nacho_transfer_src_supported_; }\n"
        "    void SetNachoTransferSrcSupported(bool supported) {\n"
        "      nacho_transfer_src_supported_ = supported;\n"
        "    }\n",
        "nacho_transfer_src_supported",
    )
    replace_once(
        rtc_h,
        "    // Temporary storage for indices in operations like transfers and dumps.\n"
        "    uint32_t temporary_sort_index_ = 0;\n",
        "    // Temporary storage for indices in operations like transfers and dumps.\n"
        "    uint32_t temporary_sort_index_ = 0;\n"
        "    bool nacho_transfer_src_supported_ = false;  // NACHO_ALFA9\n",
        "nacho_transfer_src_supported_ = false",
    )
    replace_once(
        rtc_cpp,
        "  if (image_create_info.format == VK_FORMAT_UNDEFINED) {\n"
        "    REXGPU_ERROR(\"VulkanRenderTargetCache: Unknown {} render target format {}\",\n"
        "                 key.is_depth ? \"depth\" : \"color\", static_cast<uint32_t>(key.resource_format));\n"
        "    return nullptr;\n"
        "  }\n",
        "  if (image_create_info.format == VK_FORMAT_UNDEFINED) {\n"
        "    REXGPU_ERROR(\"VulkanRenderTargetCache: Unknown {} render target format {}\",\n"
        "                 key.is_depth ? \"depth\" : \"color\", static_cast<uint32_t>(key.resource_format));\n"
        "    return nullptr;\n"
        "  }\n"
        "  // NACHO_ALFA9: TRANSFER_SRC for the direct RT->texture resolve\n"
        "  // copy, only when the format actually supports it (never risk\n"
        "  // render target creation for an optimization).\n"
        "  bool nacho_transfer_src_supported = false;\n"
        "  if (!key.is_depth) {\n"
        "    VkFormatProperties nacho_format_properties;\n"
        "    vulkan_device->vulkan_instance()->functions().vkGetPhysicalDeviceFormatProperties(\n"
        "        vulkan_device->physical_device(), image_create_info.format,\n"
        "        &nacho_format_properties);\n"
        "    nacho_transfer_src_supported =\n"
        "        (nacho_format_properties.optimalTilingFeatures &\n"
        "         VK_FORMAT_FEATURE_TRANSFER_SRC_BIT) != 0;\n"
        "    if (nacho_transfer_src_supported) {\n"
        "      image_create_info.usage |= VK_IMAGE_USAGE_TRANSFER_SRC_BIT;\n"
        "    }\n"
        "  }\n",
        "nacho_transfer_src_supported = false",
    )
    replace_once(
        rtc_cpp,
        "  return new VulkanRenderTarget(key, *this, image, memory, view_depth_color, view_depth_stencil,\n"
        "                                view_stencil, view_srgb, view_color_transfer_separate,\n"
        "                                descriptor_set_index_transfer_source);\n",
        "  VulkanRenderTarget* nacho_render_target = new VulkanRenderTarget(\n"
        "      key, *this, image, memory, view_depth_color, view_depth_stencil, view_stencil, view_srgb,\n"
        "      view_color_transfer_separate, descriptor_set_index_transfer_source);\n"
        "  nacho_render_target->SetNachoTransferSrcSupported(nacho_transfer_src_supported);  // NACHO_ALFA9\n"
        "  return nacho_render_target;\n",
        "SetNachoTransferSrcSupported",
    )

    # ================= RTC: cvar + externs + Resolve =================
    replace_once(
        rtc_cpp,
        'REXCVAR_DEFINE_STRING(render_target_path_vulkan, "", "GPU/Vulkan",\n'
        '                      "Vulkan render target implementation path")\n'
        "    .lifecycle(rex::cvar::Lifecycle::kInitOnly);\n",
        'REXCVAR_DEFINE_STRING(render_target_path_vulkan, "", "GPU/Vulkan",\n'
        '                      "Vulkan render target implementation path")\n'
        "    .lifecycle(rex::cvar::Lifecycle::kInitOnly);\n"
        "\n"
        "// NACHO_ALFA9: A/B toggle for the direct RT->texture resolve copy\n"
        "// (hot reload, default on). Off = exact alfa8 resolve path, the\n"
        "// histogram counters keep running either way.\n"
        'REXCVAR_DEFINE_BOOL(nacho_alfa9_direct_tex_resolve, true, "GPU/Vulkan",\n'
        '                    "Copy resolve results directly from the host render "\n'
        '                    "target into the destination texture image when the "\n'
        '                    "narrow identity subset matches, exempting that "\n'
        '                    "texture from watch invalidation")\n'
        "    .lifecycle(rex::cvar::Lifecycle::kHotReload);\n",
        "nacho_alfa9_direct_tex_resolve",
    )
    counter_externs = "".join(
        f"extern \"C\" std::atomic<unsigned long long> {name};  // NACHO_ALFA9\n"
        for name in alfa9_counters
    )
    replace_once(
        rtc_cpp,
        "const VulkanRenderTargetCache::ResolveCopyShaderCode\n",
        "// NACHO_ALFA9: resolve histogram + direct-resolve counters\n"
        "// (defined in command_processor.cpp, read by the perf line).\n"
        + counter_externs + "\n"
        "const VulkanRenderTargetCache::ResolveCopyShaderCode\n",
        "nacho_stat_dtex_fb_host_fmt;",
    )
    # Contadores do direct_host_resolve existente (stub) expostos.
    replace_once(
        rtc_cpp,
        "          if (direct_resolved) {\n"
        "            ++direct_resolve_success_count_;\n"
        "          } else {\n"
        "            ++direct_resolve_fallback_count_;\n"
        "          }\n",
        "          if (direct_resolved) {\n"
        "            ++direct_resolve_success_count_;\n"
        "            nacho_stat_direct_success.fetch_add(1, std::memory_order_relaxed);  // NACHO_ALFA9\n"
        "          } else {\n"
        "            ++direct_resolve_fallback_count_;\n"
        "            nacho_stat_direct_fallback.fetch_add(1, std::memory_order_relaxed);  // NACHO_ALFA9\n"
        "          }\n",
        "nacho_stat_direct_success.fetch_add",
    )
    replace_once(
        rtc_cpp,
        "  ++direct_resolve_attempt_count_;\n",
        "  ++direct_resolve_attempt_count_;\n"
        "  nacho_stat_direct_attempt.fetch_add(1, std::memory_order_relaxed);  // NACHO_ALFA9\n",
        "nacho_stat_direct_attempt.fetch_add",
    )

    # Histograma + casamento, logo apos o copy shader ser conhecido.
    replace_once(
        rtc_cpp,
        "      const draw_util::ResolveCopyShaderInfo& copy_shader_info =\n"
        "          draw_util::resolve_copy_shader_info[size_t(copy_shader)];\n"
        "      bool direct_resolved = false;\n",
        "      const draw_util::ResolveCopyShaderInfo& copy_shader_info =\n"
        "          draw_util::resolve_copy_shader_info[size_t(copy_shader)];\n"
        "      // NACHO_ALFA9: resolve histogram (always on, cheap) + direct\n"
        "      // RT->texture match (toggle). The match is pure CPU here;\n"
        "      // the copy itself is emitted after the existing dump +\n"
        "      // shared-memory dispatch below, which stay as the mirror\n"
        "      // for other views/eviction/vertex fetch.\n"
        "      VulkanTextureCache::NachoDirectResolveCandidate nacho_dtex_candidate{};\n"
        "      VulkanRenderTarget* nacho_dtex_source_rt = nullptr;\n"
        "      uint32_t nacho_dtex_copy_width = 0;\n"
        "      uint32_t nacho_dtex_copy_height = 0;\n"
        "      bool nacho_dtex_ok = false;\n"
        "      {\n"
        "        const bool nacho_is_depth = resolve_info.IsCopyingDepth();\n"
        "        const draw_util::ResolveEdramInfo& nacho_edram_info =\n"
        "            nacho_is_depth ? resolve_info.depth_edram_info : resolve_info.color_edram_info;\n"
        "        const uint32_t nacho_rect_width =\n"
        "            resolve_info.coordinate_info.width_div_8 << xenos::kResolveAlignmentPixelsLog2;\n"
        "        const uint32_t nacho_rect_height =\n"
        "            resolve_info.height_div_8 << xenos::kResolveAlignmentPixelsLog2;\n"
        "        const auto nacho_dest_pitch = register_file().Get<reg::RB_COPY_DEST_PITCH>();\n"
        "        const uint32_t nacho_dest_base_phys =\n"
        "            register_file()[XE_GPU_REG_RB_COPY_DEST_BASE] & 0x1FFFFFFF;\n"
        "        const uint32_t nacho_dest_format =\n"
        "            uint32_t(resolve_info.copy_dest_info.copy_dest_format);\n"
        "        auto nacho_bump = [](std::atomic<unsigned long long>& counter) {\n"
        "          counter.fetch_add(1, std::memory_order_relaxed);\n"
        "        };\n"
        "        nacho_bump(nacho_stat_resolves);\n"
        "        nacho_bump(nacho_is_depth ? nacho_stat_res_depth : nacho_stat_res_color);\n"
        "        if (nacho_edram_info.msaa_samples == xenos::MsaaSamples::k2X) {\n"
        "          nacho_bump(nacho_stat_res_msaa2);\n"
        "        } else if (nacho_edram_info.msaa_samples >= xenos::MsaaSamples::k4X) {\n"
        "          nacho_bump(nacho_stat_res_msaa4);\n"
        "        }\n"
        "        if (resolve_info.copy_dest_info.copy_dest_exp_bias != 0) {\n"
        "          nacho_bump(nacho_stat_res_expbias);\n"
        "        }\n"
        "        if (resolve_info.copy_dest_info.copy_dest_swap) {\n"
        "          nacho_bump(nacho_stat_res_swap);\n"
        "        }\n"
        "        if (resolve_info.copy_dest_info.copy_dest_array ||\n"
        "            resolve_info.copy_dest_info.copy_dest_slice) {\n"
        "          nacho_bump(nacho_stat_res_array);\n"
        "        }\n"
        "        const bool nacho_total =\n"
        "            resolve_info.nacho_rect_x0 == 0 && resolve_info.nacho_rect_y0 == 0 &&\n"
        "            nacho_rect_width >= nacho_dest_pitch.copy_dest_pitch &&\n"
        "            nacho_rect_height >= nacho_dest_pitch.copy_dest_height;\n"
        "        if (!nacho_total) {\n"
        "          nacho_bump(nacho_stat_res_partial);\n"
        "        }\n"
        "        const bool nacho_dest_is_float =\n"
        "            nacho_dest_format == uint32_t(xenos::TextureFormat::k_16_16_FLOAT) ||\n"
        "            nacho_dest_format == uint32_t(xenos::TextureFormat::k_16_16_16_16_FLOAT) ||\n"
        "            nacho_dest_format == uint32_t(xenos::TextureFormat::k_32_FLOAT) ||\n"
        "            nacho_dest_format == uint32_t(xenos::TextureFormat::k_32_32_FLOAT) ||\n"
        "            nacho_dest_format == uint32_t(xenos::TextureFormat::k_32_32_32_32_FLOAT);\n"
        "        if (nacho_dest_format == uint32_t(xenos::TextureFormat::k_8_8_8_8)) {\n"
        "          nacho_bump(nacho_stat_res_dest_8888);\n"
        "        } else if (nacho_dest_is_float) {\n"
        "          nacho_bump(nacho_stat_res_dest_float);\n"
        "        } else {\n"
        "          nacho_bump(nacho_stat_res_dest_other);\n"
        "        }\n"
        "        if (REXCVAR_GET(nacho_alfa9_direct_tex_resolve) &&\n"
        "            GetPath() == Path::kHostRenderTargets) {\n"
        "          // Ordered pre-filters; exactly one fallback counter (or\n"
        "          // the hit) is bumped per resolve while the toggle is on.\n"
        "          if (nacho_is_depth) {\n"
        "            nacho_bump(nacho_stat_dtex_fb_depth);\n"
        "          } else if (draw_resolution_scaled) {\n"
        "            nacho_bump(nacho_stat_dtex_fb_scaled);\n"
        "          } else if (nacho_edram_info.msaa_samples != xenos::MsaaSamples::k1X) {\n"
        "            nacho_bump(nacho_stat_dtex_fb_msaa);\n"
        "          } else if (resolve_info.copy_dest_info.copy_dest_exp_bias != 0) {\n"
        "            nacho_bump(nacho_stat_dtex_fb_expbias);\n"
        "          } else if (resolve_info.copy_dest_info.copy_dest_swap) {\n"
        "            nacho_bump(nacho_stat_dtex_fb_swap);\n"
        "          } else if (resolve_info.copy_dest_info.copy_dest_array ||\n"
        "                     resolve_info.copy_dest_info.copy_dest_slice) {\n"
        "            nacho_bump(nacho_stat_dtex_fb_array);\n"
        "          } else if (!xenos::IsColorResolveFormatBitwiseEquivalent(\n"
        "                         xenos::ColorRenderTargetFormat(\n"
        "                             resolve_info.color_edram_info.format),\n"
        "                         resolve_info.copy_dest_info.copy_dest_format)) {\n"
        "            nacho_bump(nacho_stat_dtex_fb_format);\n"
        "          } else if (nacho_dest_is_float\n"
        "                         ? resolve_info.copy_dest_info.copy_dest_number !=\n"
        "                               xenos::SurfaceNumberFormat::kFloat\n"
        "                         : resolve_info.copy_dest_info.copy_dest_number !=\n"
        "                               xenos::SurfaceNumberFormat::kUnsignedRepeatingFraction) {\n"
        "            nacho_bump(nacho_stat_dtex_fb_number);\n"
        "          } else {\n"
        "            // Destination texture must start exactly at the resolve\n"
        "            // destination base (dest texel == surface pixel), be\n"
        "            // the only match, and satisfy the narrow subset.\n"
        "            VulkanTextureCache::NachoDirectResolveCandidate nacho_candidates[8];\n"
        "            uint32_t nacho_candidate_count = 0;\n"
        "            if (!(nacho_dest_base_phys & 0xFFF)) {\n"
        "              nacho_candidate_count = texture_cache.NachoCollectDirectResolveCandidates(\n"
        "                  nacho_dest_base_phys >> 12, nacho_candidates, 8);\n"
        "            }\n"
        "            if (!nacho_candidate_count) {\n"
        "              nacho_bump(nacho_stat_dtex_fb_no_tex);\n"
        "            } else {\n"
        "              uint32_t nacho_pass_count = 0;\n"
        "              std::atomic<unsigned long long>* nacho_first_fb = nullptr;\n"
        "              for (uint32_t i = 0; i < nacho_candidate_count; ++i) {\n"
        "                const auto& candidate = nacho_candidates[i];\n"
        "                std::atomic<unsigned long long>* fb = nullptr;\n"
        "                if (candidate.dimension != uint32_t(xenos::DataDimension::k2DOrStacked) ||\n"
        "                    candidate.depth_or_array_size != 1 || !candidate.tiled ||\n"
        "                    candidate.packed_mips || candidate.signed_separate ||\n"
        "                    candidate.scaled_resolve ||\n"
        "                    (candidate.mip_max_level && candidate.mip_page == candidate.base_page) ||\n"
        "                    candidate.pitch_texels != nacho_dest_pitch.copy_dest_pitch ||\n"
        "                    resolve_info.nacho_rect_x0 >= candidate.width ||\n"
        "                    resolve_info.nacho_rect_y0 >= candidate.height) {\n"
        "                  fb = &nacho_stat_dtex_fb_tex_key;\n"
        "                } else if (candidate.format != nacho_dest_format) {\n"
        "                  fb = &nacho_stat_dtex_fb_format;\n"
        "                } else if (candidate.endianness !=\n"
        "                           uint32_t(resolve_info.copy_dest_info.copy_dest_endian)) {\n"
        "                  // Resolve write swap and texture load swap must\n"
        "                  // cancel exactly for an identity copy.\n"
        "                  fb = &nacho_stat_dtex_fb_endian;\n"
        "                } else if (candidate.base_outdated &&\n"
        "                           !(resolve_info.nacho_rect_x0 == 0 &&\n"
        "                             resolve_info.nacho_rect_y0 == 0 &&\n"
        "                             nacho_rect_width >= candidate.width &&\n"
        "                             nacho_rect_height >= candidate.height)) {\n"
        "                  fb = &nacho_stat_dtex_fb_outdated;\n"
        "                }\n"
        "                if (fb) {\n"
        "                  if (!nacho_first_fb) {\n"
        "                    nacho_first_fb = fb;\n"
        "                  }\n"
        "                } else {\n"
        "                  ++nacho_pass_count;\n"
        "                  nacho_dtex_candidate = candidate;\n"
        "                }\n"
        "              }\n"
        "              if (nacho_pass_count > 1) {\n"
        "                nacho_bump(nacho_stat_dtex_fb_ambiguous);\n"
        "              } else if (!nacho_pass_count) {\n"
        "                nacho_bump(*nacho_first_fb);\n"
        "              } else {\n"
        "                nacho_dtex_copy_width =\n"
        "                    std::min(nacho_rect_width,\n"
        "                             nacho_dtex_candidate.width - resolve_info.nacho_rect_x0);\n"
        "                nacho_dtex_copy_height =\n"
        "                    std::min(nacho_rect_height,\n"
        "                             nacho_dtex_candidate.height - resolve_info.nacho_rect_y0);\n"
        "                // Source: a single render target owning the whole\n"
        "                // resolve tile span, with the surface base/pitch/\n"
        "                // format, so surface pixel (x, y) is RT texel (x, y).\n"
        "                uint32_t nacho_dump_base, nacho_dump_row_length, nacho_dump_rows,\n"
        "                    nacho_dump_pitch;\n"
        "                resolve_info.GetCopyEdramTileSpan(nacho_dump_base, nacho_dump_row_length,\n"
        "                                                  nacho_dump_rows, nacho_dump_pitch);\n"
        "                std::vector<ResolveCopyDumpRectangle> nacho_dump_rectangles;\n"
        "                GetResolveCopyRectanglesToDump(nacho_dump_base, nacho_dump_row_length,\n"
        "                                               nacho_dump_rows, nacho_dump_pitch,\n"
        "                                               nacho_dump_rectangles);\n"
        "                VulkanRenderTarget* nacho_rt = nullptr;\n"
        "                if (nacho_dump_rectangles.size() == 1 &&\n"
        "                    nacho_dump_rectangles[0].row_first == 0 &&\n"
        "                    nacho_dump_rectangles[0].rows == nacho_dump_rows &&\n"
        "                    nacho_dump_rectangles[0].row_first_start == 0 &&\n"
        "                    nacho_dump_rectangles[0].row_last_end == nacho_dump_row_length) {\n"
        "                  nacho_rt = static_cast<VulkanRenderTarget*>(\n"
        "                      nacho_dump_rectangles[0].render_target);\n"
        "                }\n"
        "                if (!nacho_rt || nacho_rt->key().is_depth ||\n"
        "                    nacho_rt->key().msaa_samples != xenos::MsaaSamples::k1X ||\n"
        "                    nacho_rt->key().resource_format != resolve_info.color_edram_info.format ||\n"
        "                    nacho_rt->key().base_tiles != resolve_info.color_original_base ||\n"
        "                    nacho_rt->key().GetPitchTiles() !=\n"
        "                        resolve_info.color_edram_info.pitch_tiles ||\n"
        "                    !nacho_rt->nacho_transfer_src_supported() ||\n"
        "                    resolve_info.nacho_rect_x0 + nacho_dtex_copy_width >\n"
        "                        nacho_rt->key().GetWidth() ||\n"
        "                    resolve_info.nacho_rect_y0 + nacho_dtex_copy_height >\n"
        "                        GetRenderTargetHeight(nacho_rt->key().pitch_tiles_at_32bpp,\n"
        "                                              nacho_rt->key().msaa_samples)) {\n"
        "                  nacho_bump(nacho_stat_dtex_fb_rt);\n"
        "                } else if (GetColorVulkanFormat(xenos::ColorRenderTargetFormat(\n"
        "                               resolve_info.color_edram_info.format)) !=\n"
        "                           nacho_dtex_candidate.host_format) {\n"
        "                  // Host representations differ (e.g. gamma as\n"
        "                  // unorm16, 2_10_10_10 as A8B8G8R8): not identity.\n"
        "                  nacho_bump(nacho_stat_dtex_fb_host_fmt);\n"
        "                } else {\n"
        "                  nacho_dtex_source_rt = nacho_rt;\n"
        "                  nacho_dtex_ok = true;\n"
        "                }\n"
        "              }\n"
        "            }\n"
        "          }\n"
        "        }\n"
        "      }\n"
        "      bool direct_resolved = false;\n",
        "nacho_dtex_ok = false",
    )
    # Emissao da copia + isencao, substituindo o MarkRangeAsResolved.
    replace_once(
        rtc_cpp,
        "          command_processor_.SubmitBarriers(true);\n"
        "          command_buffer.CmdVkDispatch(copy_group_count_x, copy_group_count_y, 1);\n"
        "\n"
        "          // Invalidate textures and mark the range as scaled if needed.\n"
        "          texture_cache.MarkRangeAsResolved(resolve_info.copy_dest_extent_start,\n"
        "                                            resolve_info.copy_dest_extent_length);\n",
        "          command_processor_.SubmitBarriers(true);\n"
        "          command_buffer.CmdVkDispatch(copy_group_count_x, copy_group_count_y, 1);\n"
        "\n"
        "          // NACHO_ALFA9: direct RT->texture copy (identity subset\n"
        "          // matched above). The dump + shared-memory dispatch above\n"
        "          // stay as the mirror; this only saves the untile +\n"
        "          // re-upload on the next draw sampling this texture.\n"
        "          uint64_t nacho_dtex_generation = 0;\n"
        "          if (nacho_dtex_ok) {\n"
        "            VkImage nacho_texture_image =\n"
        "                texture_cache.NachoPrepareDirectResolveCopy(nacho_dtex_candidate.texture);\n"
        "            command_processor_.PushImageMemoryBarrier(\n"
        "                nacho_dtex_source_rt->image(),\n"
        "                ui::vulkan::util::InitializeSubresourceRange(VK_IMAGE_ASPECT_COLOR_BIT),\n"
        "                nacho_dtex_source_rt->current_stage_mask(), VK_PIPELINE_STAGE_TRANSFER_BIT,\n"
        "                nacho_dtex_source_rt->current_access_mask(), VK_ACCESS_TRANSFER_READ_BIT,\n"
        "                nacho_dtex_source_rt->current_layout(),\n"
        "                VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL);\n"
        "            nacho_dtex_source_rt->SetUsage(VK_PIPELINE_STAGE_TRANSFER_BIT,\n"
        "                                           VK_ACCESS_TRANSFER_READ_BIT,\n"
        "                                           VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL);\n"
        "            command_processor_.SubmitBarriers(true);\n"
        "            VkImageCopy nacho_copy_region{};\n"
        "            nacho_copy_region.srcSubresource.aspectMask = VK_IMAGE_ASPECT_COLOR_BIT;\n"
        "            nacho_copy_region.srcSubresource.mipLevel = 0;\n"
        "            nacho_copy_region.srcSubresource.baseArrayLayer = 0;\n"
        "            nacho_copy_region.srcSubresource.layerCount = 1;\n"
        "            nacho_copy_region.srcOffset = {int32_t(resolve_info.nacho_rect_x0),\n"
        "                                           int32_t(resolve_info.nacho_rect_y0), 0};\n"
        "            nacho_copy_region.dstSubresource = nacho_copy_region.srcSubresource;\n"
        "            nacho_copy_region.dstOffset = nacho_copy_region.srcOffset;\n"
        "            nacho_copy_region.extent = {nacho_dtex_copy_width, nacho_dtex_copy_height, 1};\n"
        "            command_buffer.CmdVkCopyImage(\n"
        "                nacho_dtex_source_rt->image(), VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL,\n"
        "                nacho_texture_image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1,\n"
        "                &nacho_copy_region);\n"
        "            nacho_stat_direct_tex_hit.fetch_add(1, std::memory_order_relaxed);\n"
        "            nacho_stat_direct_tex_px.fetch_add(\n"
        "                uint64_t(nacho_dtex_copy_width) * nacho_dtex_copy_height,\n"
        "                std::memory_order_relaxed);\n"
        "            nacho_dtex_generation =\n"
        "                texture_cache.NachoBumpDirectResolveGeneration(nacho_dtex_candidate.texture);\n"
        "          }\n"
        "\n"
        "          // Invalidate textures and mark the range as scaled if needed.\n"
        "          // NACHO_ALFA9: exempt only the directly-copied texture.\n"
        "          if (nacho_dtex_ok) {\n"
        "            if (texture_cache.NachoMarkRangeAsResolvedExempt(\n"
        "                    resolve_info.copy_dest_extent_start,\n"
        "                    resolve_info.copy_dest_extent_length, nacho_dtex_candidate.texture,\n"
        "                    nacho_dtex_generation)) {\n"
        "              nacho_stat_direct_tex_exempt.fetch_add(1, std::memory_order_relaxed);\n"
        "            }\n"
        "          } else {\n"
        "            texture_cache.MarkRangeAsResolved(resolve_info.copy_dest_extent_start,\n"
        "                                              resolve_info.copy_dest_extent_length);\n"
        "          }\n",
        "nacho_dtex_generation = 0",
    )


def patch_alfa10(sdk: pathlib.Path) -> None:
    """Alfa10: spin de timer de verdade + direct resolve fase 2.

    FRENTE 1 (calor): a alfa9 clampou o timeout mas o spin continuou
    (timer_iters_s 5-7,6 milhoes/s, rex::thread::Ti a 99-100%).
    Causa real, provada por teste local: sequence_t e uint64 e o
    slot nao publicado vale sequence-512 (numero gigante). O
    predicado da NachoBlockingWaitStrategy era `result >= sequence`
    com Minimum() unsigned -- sempre verdadeiro pra slot nao
    publicado, entao o wait retornava na hora e o clamp nunca
    entrava em cena. O blocking_wait_strategy vendored usa
    minimum_sequence_after + difference(result, sequence) >= 0
    (comparacao modular). Correcao: usar exatamente isso nos tres
    overloads. Aceite: timer_iters_s ~1-10/s, thread some do hot=,
    cpu do menu ~210% -> ~110%.
    """
    tq = sdk / "src/core/timer_queue.cpp"

    # Minimum unsigned -> minimum_sequence_after (modular).
    replace_once(
        tq,
        "  static dp::sequence_t Minimum(\n"
        "      dp::sequence_t sequence, size_t count,\n"
        "      const std::atomic<dp::sequence_t>* const sequences[]) {\n"
        "    dp::sequence_t result = sequences[0]->load(std::memory_order_acquire);\n"
        "    for (size_t i = 1; i < count; ++i) {\n"
        "      result = std::min(\n"
        "          result, sequences[i]->load(std::memory_order_acquire));\n"
        "    }\n"
        "    (void)sequence;\n"
        "    return result;\n"
        "  }\n",
        "  static dp::sequence_t Minimum(\n"
        "      dp::sequence_t sequence, size_t count,\n"
        "      const std::atomic<dp::sequence_t>* const sequences[]) {\n"
        "    // NACHO_ALFA10: sequence_t is uint64 and an unpublished slot\n"
        "    // holds sequence-512 (a huge number). The old unsigned\n"
        "    // std::min + `result >= sequence` predicate was therefore\n"
        "    // always true for unpublished slots: the wait returned\n"
        "    // instantly and the dispatch thread busy-looped a core\n"
        "    // (timer_iters_s in the millions, alfa9 clamp never got a\n"
        "    // chance). Use the vendored modular comparison, exactly\n"
        "    // like disruptorplus::blocking_wait_strategy.\n"
        "    return dp::minimum_sequence_after(sequence, count, sequences);\n"
        "  }\n",
        "dp::minimum_sequence_after(sequence, count, sequences)",
    )
    # Predicados dos tres overloads: comparacao modular.
    _tq_text = tq.read_text()
    _old_pred = "return result >= sequence;"
    if _old_pred in _tq_text:
        tq.write_text(_tq_text.replace(
            _old_pred,
            "return dp::difference(result, sequence) >= 0;  // NACHO_ALFA10"))
    assert "return result >= sequence;" not in tq.read_text(), \
        "alfa10: timer predicate nao corrigido em todos os overloads"
    assert tq.read_text().count(
        "dp::difference(result, sequence) >= 0") == 3, \
        "alfa10: esperado 3 predicados modulares no timer_queue.cpp"

    # FRENTE 2 (engasgo): direct resolve fase 2. O histograma da
    # alfa9 (t50, abertura do olho) particionou 875 resolves/s em
    # fb_swap 375 + fb_host_fmt 375 + fb_depth 75 + fb_no_tex 50,
    # direct_tex_hit 0. Cruzando IsColorResolveFormatBitwiseEquivalent
    # x GetColorVulkanFormat x kBestHostFormats, fb_host_fmt so pode
    # ser gamma (RT linear em R16G16B16A16_UNORM -> textura rgba8)
    # ou 2_10_10_10 (RT A8B8G8R8 -> textura A2B10G10R10). Um compute
    # shader unico cobre swap (flag .bgra) + gamma PWL (flag, mesma
    # formula do dump) + conversao de formato (imageStore rgba8 /
    # rgb10_a2). Blit nao swizzla e quantizaria o gamma linear
    # errado; component mapping nao afeta escrita. Depth continua
    # fora (fb_depth): destino R32_SFLOAT exigiria view depth-aspect
    # e semantica de stencil nao provada -- 75/s nao paga o risco.
    # Float swap tambem fora: descriptor de transfer source de RT
    # float aponta pra view UINT (ownership), leitura nao e float.
    # Aceite: direct_tex_hit alto (~750/s no olho), texloads e
    # texwatch_gpu caindo na proporcao, fb_swap/fb_host_fmt ~0.
    cp_h = sdk / "include/rex/graphics/vulkan/command_processor.h"
    cp = sdk / "src/graphics/vulkan/command_processor.cpp"
    tc_h = sdk / "include/rex/graphics/vulkan/texture_cache.h"
    tc = sdk / "src/graphics/vulkan/texture_cache.cpp"
    rtc_h = sdk / "include/rex/graphics/vulkan/render_target_cache.h"
    rtc = sdk / "src/graphics/vulkan/render_target_cache.cpp"

    # Contadores novos: definicao (command_processor.cpp) + extern
    # (render_target_cache.cpp), ancorados nos da alfa9.
    _alfa10_counters = [
        "nacho_stat_dtex_compute_hit",
        "nacho_stat_dtex_fb_storage",
        "nacho_stat_dtex_pair_gamma",
        "nacho_stat_dtex_pair_2101010",
        "nacho_stat_dtex_pair_8888",
        "nacho_stat_dtex_pair_float",
        "nacho_stat_dtex_pair_other",
    ]
    replace_once(
        cp,
        "std::atomic<unsigned long long> nacho_stat_dtex_fb_host_fmt{0};"
        "  // NACHO_ALFA9\n",
        "std::atomic<unsigned long long> nacho_stat_dtex_fb_host_fmt{0};"
        "  // NACHO_ALFA9\n"
        + "".join(
            'extern "C" __attribute__((visibility("default")))\n'
            f"std::atomic<unsigned long long> {name}{{0}};"
            "  // NACHO_ALFA10\n" for name in _alfa10_counters),
        "nacho_stat_dtex_compute_hit{0}",
    )
    replace_once(
        rtc,
        'extern "C" std::atomic<unsigned long long>'
        " nacho_stat_dtex_fb_host_fmt;  // NACHO_ALFA9\n",
        'extern "C" std::atomic<unsigned long long>'
        " nacho_stat_dtex_fb_host_fmt;  // NACHO_ALFA9\n"
        + "".join(
            'extern "C" std::atomic<unsigned long long> '
            f"{name};  // NACHO_ALFA10\n" for name in _alfa10_counters),
        "nacho_stat_dtex_compute_hit;  // NACHO_ALFA10",
    )

    # Descriptor transient de storage image (compute), espelhando o
    # de storage buffer: enum, allocator, layout, alocacao, reset.
    replace_once(
        cp_h,
        "  enum class SingleTransientDescriptorLayout {\n"
        "    kStorageBufferCompute,\n"
        "    kStorageBufferPairCompute,\n"
        "    kCount,\n"
        "  };\n",
        "  enum class SingleTransientDescriptorLayout {\n"
        "    kStorageBufferCompute,\n"
        "    kStorageBufferPairCompute,\n"
        "    kStorageImageCompute,  // NACHO_ALFA10\n"
        "    kCount,\n"
        "  };\n",
        "kStorageImageCompute,  // NACHO_ALFA10",
    )
    replace_once(
        cp_h,
        "  static const VkDescriptorPoolSize kDescriptorPoolSizeStorageBuffer;\n",
        "  static const VkDescriptorPoolSize kDescriptorPoolSizeStorageBuffer;\n"
        "  static const VkDescriptorPoolSize"
        " kDescriptorPoolSizeStorageImage;  // NACHO_ALFA10\n",
        "kDescriptorPoolSizeStorageImage;  // NACHO_ALFA10",
    )
    replace_once(
        cp_h,
        "  ui::vulkan::LinkedTypeDescriptorSetAllocator"
        " transient_descriptor_allocator_storage_buffer_;\n",
        "  ui::vulkan::LinkedTypeDescriptorSetAllocator"
        " transient_descriptor_allocator_storage_buffer_;\n"
        "  ui::vulkan::LinkedTypeDescriptorSetAllocator"
        " transient_descriptor_allocator_storage_image_;  // NACHO_ALFA10\n",
        "transient_descriptor_allocator_storage_image_",
    )
    replace_once(
        cp,
        "const VkDescriptorPoolSize"
        " VulkanCommandProcessor::kDescriptorPoolSizeStorageBuffer = {\n"
        "    VK_DESCRIPTOR_TYPE_STORAGE_BUFFER,"
        " 2 * kLinkedTypeDescriptorPoolSetCount};\n",
        "const VkDescriptorPoolSize"
        " VulkanCommandProcessor::kDescriptorPoolSizeStorageBuffer = {\n"
        "    VK_DESCRIPTOR_TYPE_STORAGE_BUFFER,"
        " 2 * kLinkedTypeDescriptorPoolSetCount};\n"
        "\n"
        "// NACHO_ALFA10: direct-resolve compute destination.\n"
        "const VkDescriptorPoolSize"
        " VulkanCommandProcessor::kDescriptorPoolSizeStorageImage = {\n"
        "    VK_DESCRIPTOR_TYPE_STORAGE_IMAGE, kLinkedTypeDescriptorPoolSetCount};\n",
        "kDescriptorPoolSizeStorageImage = {",
    )
    replace_once(
        cp,
        "      transient_descriptor_allocator_storage_buffer_(\n"
        "          static_cast<const ui::vulkan::VulkanProvider*>"
        "(graphics_system->provider())\n"
        "              ->vulkan_device(),\n"
        "          &kDescriptorPoolSizeStorageBuffer, 1,"
        " kLinkedTypeDescriptorPoolSetCount),\n",
        "      transient_descriptor_allocator_storage_buffer_(\n"
        "          static_cast<const ui::vulkan::VulkanProvider*>"
        "(graphics_system->provider())\n"
        "              ->vulkan_device(),\n"
        "          &kDescriptorPoolSizeStorageBuffer, 1,"
        " kLinkedTypeDescriptorPoolSetCount),\n"
        "      transient_descriptor_allocator_storage_image_(\n"
        "          static_cast<const ui::vulkan::VulkanProvider*>"
        "(graphics_system->provider())\n"
        "              ->vulkan_device(),\n"
        "          &kDescriptorPoolSizeStorageImage, 1,"
        " kLinkedTypeDescriptorPoolSetCount),\n",
        "&kDescriptorPoolSizeStorageImage, 1,",
    )
    replace_once(
        cp,
        "  if (dfn.vkCreateDescriptorSetLayout(\n"
        "          device, &descriptor_set_layout_create_info, nullptr,\n"
        "          &descriptor_set_layouts_single_transient_[size_t(\n"
        "              SingleTransientDescriptorLayout::kStorageBufferPairCompute)])"
        " != VK_SUCCESS) {\n"
        "    REXGPU_ERROR(\n"
        "        \"Failed to create a Vulkan descriptor set layout for two storage \"\n"
        "        \"buffers bound to the compute shader\");\n"
        "    return false;\n"
        "  }\n",
        "  if (dfn.vkCreateDescriptorSetLayout(\n"
        "          device, &descriptor_set_layout_create_info, nullptr,\n"
        "          &descriptor_set_layouts_single_transient_[size_t(\n"
        "              SingleTransientDescriptorLayout::kStorageBufferPairCompute)])"
        " != VK_SUCCESS) {\n"
        "    REXGPU_ERROR(\n"
        "        \"Failed to create a Vulkan descriptor set layout for two storage \"\n"
        "        \"buffers bound to the compute shader\");\n"
        "    return false;\n"
        "  }\n"
        "  // NACHO_ALFA10: transient storage image for the direct-resolve\n"
        "  // compute copy destination.\n"
        "  descriptor_set_layout_binding_transient.descriptorType =\n"
        "      VK_DESCRIPTOR_TYPE_STORAGE_IMAGE;\n"
        "  descriptor_set_layout_create_info.bindingCount = 1;\n"
        "  descriptor_set_layout_create_info.pBindings =\n"
        "      &descriptor_set_layout_binding_transient;\n"
        "  if (dfn.vkCreateDescriptorSetLayout(\n"
        "          device, &descriptor_set_layout_create_info, nullptr,\n"
        "          &descriptor_set_layouts_single_transient_[size_t(\n"
        "              SingleTransientDescriptorLayout::kStorageImageCompute)])"
        " != VK_SUCCESS) {\n"
        "    REXGPU_ERROR(\n"
        "        \"Failed to create a Vulkan descriptor set layout for a storage \"\n"
        "        \"image bound to the compute shader\");\n"
        "    return false;\n"
        "  }\n",
        "SingleTransientDescriptorLayout::kStorageImageCompute)])",
    )
    replace_once(
        cp,
        "    bool is_storage_buffer =\n"
        "        transient_descriptor_layout =="
        " SingleTransientDescriptorLayout::kStorageBufferCompute ||\n"
        "        transient_descriptor_layout =="
        " SingleTransientDescriptorLayout::kStorageBufferPairCompute;\n"
        "    ui::vulkan::LinkedTypeDescriptorSetAllocator&"
        " transient_descriptor_allocator =\n"
        "        is_storage_buffer ? transient_descriptor_allocator_storage_buffer_\n"
        "                          : transient_descriptor_allocator_uniform_buffer_;\n"
        "    VkDescriptorPoolSize descriptor_count;\n"
        "    descriptor_count.type =\n"
        "        is_storage_buffer ? VK_DESCRIPTOR_TYPE_STORAGE_BUFFER"
        " : VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER;\n",
        "    bool is_storage_buffer =\n"
        "        transient_descriptor_layout =="
        " SingleTransientDescriptorLayout::kStorageBufferCompute ||\n"
        "        transient_descriptor_layout =="
        " SingleTransientDescriptorLayout::kStorageBufferPairCompute;\n"
        "    // NACHO_ALFA10\n"
        "    bool is_storage_image =\n"
        "        transient_descriptor_layout ==\n"
        "        SingleTransientDescriptorLayout::kStorageImageCompute;\n"
        "    ui::vulkan::LinkedTypeDescriptorSetAllocator&"
        " transient_descriptor_allocator =\n"
        "        is_storage_image ? transient_descriptor_allocator_storage_image_\n"
        "        : is_storage_buffer ? transient_descriptor_allocator_storage_buffer_\n"
        "                            : transient_descriptor_allocator_uniform_buffer_;\n"
        "    VkDescriptorPoolSize descriptor_count;\n"
        "    descriptor_count.type =\n"
        "        is_storage_image ? VK_DESCRIPTOR_TYPE_STORAGE_IMAGE\n"
        "        : is_storage_buffer ? VK_DESCRIPTOR_TYPE_STORAGE_BUFFER\n"
        "                            : VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER;\n",
        "is_storage_image ? transient_descriptor_allocator_storage_image_",
    )
    replace_once(
        cp,
        "  transient_descriptor_allocator_storage_buffer_.Reset();\n"
        "  transient_descriptor_allocator_uniform_buffer_.Reset();\n",
        "  transient_descriptor_allocator_storage_buffer_.Reset();\n"
        "  transient_descriptor_allocator_uniform_buffer_.Reset();\n"
        "  transient_descriptor_allocator_storage_image_.Reset();"
        "  // NACHO_ALFA10\n",
        "transient_descriptor_allocator_storage_image_.Reset()",
    )
    # Textura destino: STORAGE usage so nos formatos-alvo
    # (R8G8B8A8_UNORM, A2B10G10R10_UNORM) e so com STORAGE_IMAGE_BIT
    # no optimal tiling (rgb10_a2 depende de extended formats).
    # Sem bit = fallback alfa9, nunca arriscar criacao da textura.
    replace_once(
        tc_h,
        "    bool base_outdated = false;\n"
        "    VkFormat host_format = VK_FORMAT_UNDEFINED;\n"
        "  };\n",
        "    bool base_outdated = false;\n"
        "    VkFormat host_format = VK_FORMAT_UNDEFINED;\n"
        "    bool storage_supported = false;  // NACHO_ALFA10\n"
        "  };\n",
        "bool storage_supported = false;  // NACHO_ALFA10",
    )
    replace_once(
        tc_h,
        "  VkImage NachoPrepareDirectResolveCopy(void* texture);\n",
        "  VkImage NachoPrepareDirectResolveCopy(void* texture);\n"
        "  // NACHO_ALFA10: transition to compute storage-write usage and\n"
        "  // return the base-level storage view (VK_NULL_HANDLE if the\n"
        "  // texture has no storage support). Pushes the barrier.\n"
        "  VkImageView NachoPrepareDirectResolveCompute(void* texture,\n"
        "                                               VkFormat host_format);\n",
        "NachoPrepareDirectResolveCompute(void* texture,",
    )
    replace_once(
        tc_h,
        "    enum class Usage {\n"
        "      kUndefined,\n"
        "      kTransferDestination,\n"
        "      kGuestShaderSampled,\n"
        "      kSwapSampled,\n"
        "    };\n",
        "    enum class Usage {\n"
        "      kUndefined,\n"
        "      kTransferDestination,\n"
        "      kGuestShaderSampled,\n"
        "      kSwapSampled,\n"
        "      kNachoStorageWrite,  // NACHO_ALFA10\n"
        "    };\n",
        "kNachoStorageWrite,  // NACHO_ALFA10",
    )
    replace_once(
        tc_h,
        "    VkImageView GetView(bool is_signed, uint32_t host_swizzle,"
        " bool is_array = true);\n",
        "    VkImageView GetView(bool is_signed, uint32_t host_swizzle,"
        " bool is_array = true);\n"
        "    // NACHO_ALFA10\n"
        "    void SetNachoStorageSupported(bool supported) {\n"
        "      nacho_storage_supported_ = supported;\n"
        "    }\n"
        "    bool nacho_storage_supported() const {\n"
        "      return nacho_storage_supported_;\n"
        "    }\n"
        "    VkImageView GetNachoStorageView(VkFormat host_format);\n",
        "GetNachoStorageView(VkFormat host_format)",
    )
    replace_once(
        tc_h,
        "    VkImageView image_view_3d_as_2d_unsigned_ = VK_NULL_HANDLE;\n"
        "    VkImageView image_view_3d_as_2d_signed_ = VK_NULL_HANDLE;\n",
        "    VkImageView image_view_3d_as_2d_unsigned_ = VK_NULL_HANDLE;\n"
        "    VkImageView image_view_3d_as_2d_signed_ = VK_NULL_HANDLE;\n"
        "    bool nacho_storage_supported_ = false;  // NACHO_ALFA10\n"
        "    VkImageView nacho_storage_view_ = VK_NULL_HANDLE;  // NACHO_ALFA10\n",
        "nacho_storage_view_ = VK_NULL_HANDLE",
    )
    # CreateTexture: usage STORAGE gateado + flag na textura.
    replace_once(
        tc,
        "  image_create_info.usage = VK_IMAGE_USAGE_TRANSFER_DST_BIT"
        " | VK_IMAGE_USAGE_SAMPLED_BIT;\n"
        "  image_create_info.sharingMode = VK_SHARING_MODE_EXCLUSIVE;\n",
        "  image_create_info.usage = VK_IMAGE_USAGE_TRANSFER_DST_BIT"
        " | VK_IMAGE_USAGE_SAMPLED_BIT;\n"
        "  // NACHO_ALFA10: storage usage only for direct-resolve target\n"
        "  // formats and only when the device supports storage images\n"
        "  // in optimal tiling for the format (rgb10_a2 needs extended\n"
        "  // formats). No bit = alfa9 fallback, creation never at risk.\n"
        "  bool nacho_storage_supported = false;\n"
        "  if (formats[0] == VK_FORMAT_R8G8B8A8_UNORM ||\n"
        "      formats[0] == VK_FORMAT_A2B10G10R10_UNORM_PACK32) {\n"
        "    VkFormatProperties nacho_format_properties;\n"
        "    vulkan_device->vulkan_instance()->functions()\n"
        "        .vkGetPhysicalDeviceFormatProperties(\n"
        "            vulkan_device->physical_device(), formats[0],\n"
        "            &nacho_format_properties);\n"
        "    nacho_storage_supported =\n"
        "        (nacho_format_properties.optimalTilingFeatures &\n"
        "         VK_FORMAT_FEATURE_STORAGE_IMAGE_BIT) != 0;\n"
        "    if (nacho_storage_supported) {\n"
        "      image_create_info.usage |= VK_IMAGE_USAGE_STORAGE_BIT;\n"
        "    }\n"
        "  }\n"
        "  image_create_info.sharingMode = VK_SHARING_MODE_EXCLUSIVE;\n",
        "bool nacho_storage_supported = false;",
    )
    replace_once(
        tc,
        "  return std::unique_ptr<Texture>(new VulkanTexture(*this, key,"
        " image, allocation));\n"
        "}\n",
        "  std::unique_ptr<VulkanTexture> nacho_texture(\n"
        "      new VulkanTexture(*this, key, image, allocation));\n"
        "  nacho_texture->SetNachoStorageSupported(nacho_storage_supported);\n"
        "  return nacho_texture;\n"
        "}\n",
        "SetNachoStorageSupported(nacho_storage_supported)",
    )
    # Candidato carrega storage_supported.
    replace_once(
        tc,
        "    } else {\n"
        "      candidate.host_format = host_format.format_unsigned.format;\n"
        "    }\n"
        "  }\n"
        "  return count;\n"
        "}\n",
        "    } else {\n"
        "      candidate.host_format = host_format.format_unsigned.format;\n"
        "    }\n"
        "    candidate.storage_supported =  // NACHO_ALFA10\n"
        "        static_cast<VulkanTexture*>(texture)->nacho_storage_supported();\n"
        "  }\n"
        "  return count;\n"
        "}\n",
        "candidate.storage_supported =  // NACHO_ALFA10",
    )
    # Prepare compute + storage view + usage masks + destrutor.
    replace_once(
        tc,
        "uint64_t VulkanTextureCache::NachoBumpDirectResolveGeneration"
        "(void* texture) {\n",
        r'''// NACHO_ALFA10: see header.
VkImageView VulkanTextureCache::NachoPrepareDirectResolveCompute(
    void* texture, VkFormat host_format) {
  VulkanTexture* vulkan_texture =
      static_cast<VulkanTexture*>(static_cast<Texture*>(texture));
  if (!vulkan_texture->nacho_storage_supported()) {
    return VK_NULL_HANDLE;
  }
  VkImageView storage_view = vulkan_texture->GetNachoStorageView(host_format);
  if (storage_view == VK_NULL_HANDLE) {
    return VK_NULL_HANDLE;
  }
  vulkan_texture->MarkAsUsed();
  VulkanTexture::Usage old_usage =
      vulkan_texture->SetUsage(VulkanTexture::Usage::kNachoStorageWrite);
  if (old_usage != VulkanTexture::Usage::kNachoStorageWrite) {
    VkPipelineStageFlags src_stage_mask, dst_stage_mask;
    VkAccessFlags src_access_mask, dst_access_mask;
    VkImageLayout old_layout, new_layout;
    GetTextureUsageMasks(old_usage, src_stage_mask, src_access_mask,
                         old_layout);
    GetTextureUsageMasks(VulkanTexture::Usage::kNachoStorageWrite,
                         dst_stage_mask, dst_access_mask, new_layout);
    command_processor_.PushImageMemoryBarrier(
        vulkan_texture->image(), ui::vulkan::util::InitializeSubresourceRange(),
        src_stage_mask, dst_stage_mask, src_access_mask, dst_access_mask,
        old_layout, new_layout);
  }
  return storage_view;
}

uint64_t VulkanTextureCache::NachoBumpDirectResolveGeneration(void* texture) {
''',
        "NachoPrepareDirectResolveCompute(\n    void* texture",
    )
    replace_once(
        tc,
        "  if (image_view_3d_as_2d_signed_ != VK_NULL_HANDLE) {\n"
        "    dfn.vkDestroyImageView(device, image_view_3d_as_2d_signed_,"
        " nullptr);\n"
        "  }\n",
        "  if (image_view_3d_as_2d_signed_ != VK_NULL_HANDLE) {\n"
        "    dfn.vkDestroyImageView(device, image_view_3d_as_2d_signed_,"
        " nullptr);\n"
        "  }\n"
        "  if (nacho_storage_view_ != VK_NULL_HANDLE) {  // NACHO_ALFA10\n"
        "    dfn.vkDestroyImageView(device, nacho_storage_view_, nullptr);\n"
        "  }\n",
        "nacho_storage_view_, nullptr)",
    )
    replace_once(
        tc,
        "VkImageView VulkanTextureCache::VulkanTexture::GetView"
        "(bool is_signed, uint32_t host_swizzle,\n",
        r'''// NACHO_ALFA10: base level/layer storage view for the
// direct-resolve compute copy. Identity mapping (storage writes
// never swizzle); the swap happens in the shader.
VkImageView VulkanTextureCache::VulkanTexture::GetNachoStorageView(
    VkFormat host_format) {
  if (nacho_storage_view_ != VK_NULL_HANDLE) {
    return nacho_storage_view_;
  }
  const VulkanTextureCache& vulkan_texture_cache =
      static_cast<const VulkanTextureCache&>(texture_cache());
  const ui::vulkan::VulkanDevice* const vulkan_device =
      vulkan_texture_cache.command_processor_.GetVulkanDevice();
  const ui::vulkan::VulkanDevice::Functions& dfn = vulkan_device->functions();
  VkImageViewCreateInfo view_create_info;
  view_create_info.sType = VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO;
  view_create_info.pNext = nullptr;
  view_create_info.flags = 0;
  view_create_info.image = image_;
  view_create_info.viewType = VK_IMAGE_VIEW_TYPE_2D;
  view_create_info.format = host_format;
  view_create_info.components.r = VK_COMPONENT_SWIZZLE_IDENTITY;
  view_create_info.components.g = VK_COMPONENT_SWIZZLE_IDENTITY;
  view_create_info.components.b = VK_COMPONENT_SWIZZLE_IDENTITY;
  view_create_info.components.a = VK_COMPONENT_SWIZZLE_IDENTITY;
  view_create_info.subresourceRange =
      ui::vulkan::util::InitializeSubresourceRange();
  view_create_info.subresourceRange.levelCount = 1;
  view_create_info.subresourceRange.layerCount = 1;
  if (dfn.vkCreateImageView(vulkan_device->device(), &view_create_info,
                            nullptr, &nacho_storage_view_) != VK_SUCCESS) {
    nacho_storage_view_ = VK_NULL_HANDLE;
  }
  return nacho_storage_view_;
}

VkImageView VulkanTextureCache::VulkanTexture::GetView(bool is_signed, uint32_t host_swizzle,
''',
        "GetNachoStorageView(\n    VkFormat host_format) {",
    )
    replace_once(
        tc,
        "    case VulkanTexture::Usage::kSwapSampled:\n",
        "    case VulkanTexture::Usage::kNachoStorageWrite:  // NACHO_ALFA10\n"
        "      stage_mask = VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT;\n"
        "      access_mask = VK_ACCESS_SHADER_WRITE_BIT;\n"
        "      layout = VK_IMAGE_LAYOUT_GENERAL;\n"
        "      break;\n"
        "    case VulkanTexture::Usage::kSwapSampled:\n",
        "kNachoStorageWrite:  // NACHO_ALFA10",
    )
    # RTC: pipeline layout + 2 variantes do compute copy
    # (rgba8, rgb10_a2), GLSL compilado em runtime via
    # CompileGlslToSpirv (mesmo caminho FXAA/RB-swap). Falha de
    # compilacao = pipeline nulo = fallback, nunca erro fatal.
    replace_once(
        rtc_h,
        "  std::unordered_map<DirectResolvePipelineKey, VkPipeline,"
        " DirectResolvePipelineKey::Hasher>\n"
        "      direct_resolve_pipelines_;\n",
        "  std::unordered_map<DirectResolvePipelineKey, VkPipeline,"
        " DirectResolvePipelineKey::Hasher>\n"
        "      direct_resolve_pipelines_;\n"
        "  // NACHO_ALFA10: direct RT->texture compute copy (swap/gamma/\n"
        "  // format conversion). Index 0 = rgba8 dest, 1 = rgb10_a2.\n"
        "  VkPipelineLayout nacho_dtex_pipeline_layout_ = VK_NULL_HANDLE;\n"
        "  std::array<VkPipeline, 2> nacho_dtex_pipelines_ = {\n"
        "      VK_NULL_HANDLE, VK_NULL_HANDLE};\n",
        "nacho_dtex_pipeline_layout_ = VK_NULL_HANDLE",
    )
    replace_once(
        rtc,
        "  create_direct_resolve_pipeline_layout"
        "(descriptor_set_layout_sampled_image_x2_,\n"
        "                                        &direct_resolve_pipeline_layout_depth_);\n",
        r'''  create_direct_resolve_pipeline_layout(descriptor_set_layout_sampled_image_x2_,
                                        &direct_resolve_pipeline_layout_depth_);

  // NACHO_ALFA10: direct RT->texture compute copy pipelines.
  // Set 0 = RT sampled image (existing transfer-source descriptor),
  // set 1 = destination storage image (transient). Push constants:
  // rect x/y/w/h + flags (bit0 swap R/B, bit1 gamma PWL encode).
  {
    VkDescriptorSetLayout nacho_dtex_set_layouts[] = {
        descriptor_set_layout_sampled_image_,
        command_processor_.GetSingleTransientDescriptorLayout(
            VulkanCommandProcessor::SingleTransientDescriptorLayout::
                kStorageImageCompute),
    };
    VkPushConstantRange nacho_dtex_push_range;
    nacho_dtex_push_range.stageFlags = VK_SHADER_STAGE_COMPUTE_BIT;
    nacho_dtex_push_range.offset = 0;
    nacho_dtex_push_range.size = 32;
    VkPipelineLayoutCreateInfo nacho_dtex_layout_info;
    nacho_dtex_layout_info.sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO;
    nacho_dtex_layout_info.pNext = nullptr;
    nacho_dtex_layout_info.flags = 0;
    nacho_dtex_layout_info.setLayoutCount =
        uint32_t(rex::countof(nacho_dtex_set_layouts));
    nacho_dtex_layout_info.pSetLayouts = nacho_dtex_set_layouts;
    nacho_dtex_layout_info.pushConstantRangeCount = 1;
    nacho_dtex_layout_info.pPushConstantRanges = &nacho_dtex_push_range;
    if (dfn.vkCreatePipelineLayout(device, &nacho_dtex_layout_info, nullptr,
                                   &nacho_dtex_pipeline_layout_) ==
        VK_SUCCESS) {
      const char* nacho_dtex_formats[2] = {"rgba8", "rgb10_a2"};
      for (uint32_t i = 0; i < 2; ++i) {
        std::string nacho_dtex_source =
            "#version 450\n"
            "#extension GL_EXT_samplerless_texture_functions : enable\n"
            "layout(local_size_x = 8, local_size_y = 8) in;\n"
            "layout(set = 0, binding = 0) uniform texture2D src_image;\n"
            "layout(set = 1, binding = 0, ";
        nacho_dtex_source += nacho_dtex_formats[i];
        nacho_dtex_source +=
            ") uniform writeonly image2D dst_image;\n"
            "layout(push_constant) uniform PushConstants {\n"
            "  uvec4 rect;\n"
            "  uint flags;\n"
            "} pc;\n"
            "float linear_to_pwl_gamma(float linear_value) {\n"
            "  float v = clamp(linear_value, 0.0, 1.0);\n"
            "  float scale;\n"
            "  float offset;\n"
            "  if (v >= 128.0 / 1023.0) {\n"
            "    if (v >= 512.0 / 1023.0) {\n"
            "      scale = 1023.0 / 8.0;\n"
            "      offset = 128.0 / 255.0;\n"
            "    } else {\n"
            "      scale = 1023.0 / 4.0;\n"
            "      offset = 64.0 / 255.0;\n"
            "    }\n"
            "  } else {\n"
            "    if (v >= 64.0 / 1023.0) {\n"
            "      scale = 1023.0 / 2.0;\n"
            "      offset = 32.0 / 255.0;\n"
            "    } else {\n"
            "      scale = 1023.0;\n"
            "      offset = 0.0;\n"
            "    }\n"
            "  }\n"
            "  return trunc(v * scale) * (1.0 / 255.0) + offset;\n"
            "}\n"
            "void main() {\n"
            "  uvec2 pos = gl_GlobalInvocationID.xy;\n"
            "  if (pos.x >= pc.rect.z || pos.y >= pc.rect.w) return;\n"
            "  ivec2 coord = ivec2(pc.rect.xy + pos);\n"
            "  vec4 color = texelFetch(src_image, coord, 0);\n"
            "  if ((pc.flags & 2u) != 0u) {\n"
            "    color.rgb = vec3(linear_to_pwl_gamma(color.r),\n"
            "                     linear_to_pwl_gamma(color.g),\n"
            "                     linear_to_pwl_gamma(color.b));\n"
            "  }\n"
            "  if ((pc.flags & 1u) != 0u) color = color.bgra;\n"
            "  imageStore(dst_image, coord, color);\n"
            "}\n";
        std::vector<uint32_t> nacho_dtex_spirv;
        std::string nacho_dtex_error;
        if (!command_processor_.CompileGlslToSpirv(
                VK_SHADER_STAGE_COMPUTE_BIT, nacho_dtex_source,
                nacho_dtex_spirv, nacho_dtex_error)) {
          REXGPU_WARN(
              "NACHO_ALFA10: failed to compile direct-resolve compute "
              "shader {}: {}",
              nacho_dtex_formats[i], nacho_dtex_error);
        } else {
          nacho_dtex_pipelines_[i] = ui::vulkan::util::CreateComputePipeline(
              vulkan_device, nacho_dtex_pipeline_layout_,
              nacho_dtex_spirv.data(),
              sizeof(uint32_t) * nacho_dtex_spirv.size());
          if (nacho_dtex_pipelines_[i] == VK_NULL_HANDLE) {
            REXGPU_WARN(
                "NACHO_ALFA10: failed to create direct-resolve compute "
                "pipeline {}",
                nacho_dtex_formats[i]);
          }
        }
      }
    } else {
      nacho_dtex_pipeline_layout_ = VK_NULL_HANDLE;
      REXGPU_WARN(
          "NACHO_ALFA10: failed to create direct-resolve compute "
          "pipeline layout");
    }
  }
''',
        "nacho_dtex_pipeline_layout_",
    )
    replace_once(
        rtc,
        "  ui::vulkan::util::DestroyAndNullHandle"
        "(dfn.vkDestroyPipelineLayout, device,\n"
        "                                         direct_resolve_pipeline_layout_color_);\n",
        "  ui::vulkan::util::DestroyAndNullHandle"
        "(dfn.vkDestroyPipelineLayout, device,\n"
        "                                         direct_resolve_pipeline_layout_color_);\n"
        "  // NACHO_ALFA10\n"
        "  for (VkPipeline& nacho_dtex_pipeline : nacho_dtex_pipelines_) {\n"
        "    ui::vulkan::util::DestroyAndNullHandle(dfn.vkDestroyPipeline, device,\n"
        "                                           nacho_dtex_pipeline);\n"
        "  }\n"
        "  ui::vulkan::util::DestroyAndNullHandle(dfn.vkDestroyPipelineLayout,"
        " device,\n"
        "                                         nacho_dtex_pipeline_layout_);\n",
        "nacho_dtex_pipelines_) {",
    )
    replace_once(
        rtc,
        "#include <memory>\n",
        "#include <memory>\n#include <string>  // NACHO_ALFA10\n",
        "#include <string>  // NACHO_ALFA10",
    )
    # Decisao: variaveis compute/flags + contadores de par.
    replace_once(
        rtc,
        "      bool nacho_dtex_ok = false;\n",
        "      bool nacho_dtex_ok = false;\n"
        "      bool nacho_dtex_compute = false;  // NACHO_ALFA10\n"
        "      uint32_t nacho_dtex_flags = 0;  // NACHO_ALFA10\n",
        "bool nacho_dtex_compute = false;",
    )
    replace_once(
        rtc,
        "        if (nacho_dest_format =="
        " uint32_t(xenos::TextureFormat::k_8_8_8_8)) {\n"
        "          nacho_bump(nacho_stat_res_dest_8888);\n"
        "        } else if (nacho_dest_is_float) {\n"
        "          nacho_bump(nacho_stat_res_dest_float);\n"
        "        } else {\n"
        "          nacho_bump(nacho_stat_res_dest_other);\n"
        "        }\n",
        "        if (nacho_dest_format =="
        " uint32_t(xenos::TextureFormat::k_8_8_8_8)) {\n"
        "          nacho_bump(nacho_stat_res_dest_8888);\n"
        "        } else if (nacho_dest_is_float) {\n"
        "          nacho_bump(nacho_stat_res_dest_float);\n"
        "        } else {\n"
        "          nacho_bump(nacho_stat_res_dest_other);\n"
        "        }\n"
        "        // NACHO_ALFA10: RT format pair histogram (color only),\n"
        "        // so the next log proves which pair dominates instead\n"
        "        // of us guessing from fb_* alone.\n"
        "        if (!nacho_is_depth) {\n"
        "          switch (xenos::ColorRenderTargetFormat(\n"
        "              resolve_info.color_edram_info.format)) {\n"
        "            case xenos::ColorRenderTargetFormat::k_8_8_8_8_GAMMA:\n"
        "              nacho_bump(nacho_stat_dtex_pair_gamma);\n"
        "              break;\n"
        "            case xenos::ColorRenderTargetFormat::k_2_10_10_10:\n"
        "            case xenos::ColorRenderTargetFormat::\n"
        "                k_2_10_10_10_AS_10_10_10_10:\n"
        "              nacho_bump(nacho_stat_dtex_pair_2101010);\n"
        "              break;\n"
        "            case xenos::ColorRenderTargetFormat::k_8_8_8_8:\n"
        "              nacho_bump(nacho_stat_dtex_pair_8888);\n"
        "              break;\n"
        "            case xenos::ColorRenderTargetFormat::k_16_16_FLOAT:\n"
        "            case xenos::ColorRenderTargetFormat::k_16_16_16_16_FLOAT:\n"
        "            case xenos::ColorRenderTargetFormat::k_32_FLOAT:\n"
        "            case xenos::ColorRenderTargetFormat::k_32_32_FLOAT:\n"
        "              nacho_bump(nacho_stat_dtex_pair_float);\n"
        "              break;\n"
        "            default:\n"
        "              nacho_bump(nacho_stat_dtex_pair_other);\n"
        "              break;\n"
        "          }\n"
        "        }\n",
        "RT format pair histogram",
    )
    # Remove o pre-filtro de swap (agora e modo do compute).
    replace_once(
        rtc,
        "          } else if (resolve_info.copy_dest_info.copy_dest_swap) {\n"
        "            nacho_bump(nacho_stat_dtex_fb_swap);\n"
        "          } else if (resolve_info.copy_dest_info.copy_dest_array ||\n",
        "          } else if (resolve_info.copy_dest_info.copy_dest_array ||\n",
        "nacho_dtex_compute = true;",
    )
    # Branch final: identity (copy image alfa9) vs compute vs fb.
    replace_once(
        rtc,
        r'''                if (!nacho_rt || nacho_rt->key().is_depth ||
                    nacho_rt->key().msaa_samples != xenos::MsaaSamples::k1X ||
                    nacho_rt->key().resource_format != resolve_info.color_edram_info.format ||
                    nacho_rt->key().base_tiles != resolve_info.color_original_base ||
                    nacho_rt->key().GetPitchTiles() !=
                        resolve_info.color_edram_info.pitch_tiles ||
                    !nacho_rt->nacho_transfer_src_supported() ||
                    resolve_info.nacho_rect_x0 + nacho_dtex_copy_width >
                        nacho_rt->key().GetWidth() ||
                    resolve_info.nacho_rect_y0 + nacho_dtex_copy_height >
                        GetRenderTargetHeight(nacho_rt->key().pitch_tiles_at_32bpp,
                                              nacho_rt->key().msaa_samples)) {
                  nacho_bump(nacho_stat_dtex_fb_rt);
                } else if (GetColorVulkanFormat(xenos::ColorRenderTargetFormat(
                               resolve_info.color_edram_info.format)) !=
                           nacho_dtex_candidate.host_format) {
                  // Host representations differ (e.g. gamma as
                  // unorm16, 2_10_10_10 as A8B8G8R8): not identity.
                  nacho_bump(nacho_stat_dtex_fb_host_fmt);
                } else {
                  nacho_dtex_source_rt = nacho_rt;
                  nacho_dtex_ok = true;
                }
''',
        r'''                if (!nacho_rt || nacho_rt->key().is_depth ||
                    nacho_rt->key().msaa_samples != xenos::MsaaSamples::k1X ||
                    nacho_rt->key().resource_format != resolve_info.color_edram_info.format ||
                    nacho_rt->key().base_tiles != resolve_info.color_original_base ||
                    nacho_rt->key().GetPitchTiles() !=
                        resolve_info.color_edram_info.pitch_tiles ||
                    resolve_info.nacho_rect_x0 + nacho_dtex_copy_width >
                        nacho_rt->key().GetWidth() ||
                    resolve_info.nacho_rect_y0 + nacho_dtex_copy_height >
                        GetRenderTargetHeight(nacho_rt->key().pitch_tiles_at_32bpp,
                                              nacho_rt->key().msaa_samples)) {
                  nacho_bump(nacho_stat_dtex_fb_rt);
                } else {
                  // NACHO_ALFA10: identity keeps the alfa9 copy-image
                  // path; swap and/or host-format conversion go
                  // through the compute copy. Gamma RTs stored as
                  // unorm16 hold linear values, so the shader must
                  // re-encode PWL gamma exactly like the dump does.
                  const xenos::ColorRenderTargetFormat nacho_rt_format =
                      xenos::ColorRenderTargetFormat(
                          resolve_info.color_edram_info.format);
                  const VkFormat nacho_rt_host_format =
                      GetColorVulkanFormat(nacho_rt_format);
                  const bool nacho_swap =
                      resolve_info.copy_dest_info.copy_dest_swap;
                  const bool nacho_identity =
                      !nacho_swap &&
                      nacho_rt_host_format ==
                          nacho_dtex_candidate.host_format;
                  const bool nacho_gamma_linear =
                      nacho_rt_format ==
                          xenos::ColorRenderTargetFormat::k_8_8_8_8_GAMMA &&
                      nacho_rt_host_format ==
                          VK_FORMAT_R16G16B16A16_UNORM;
                  const bool nacho_rt_compute_format =
                      nacho_rt_format ==
                          xenos::ColorRenderTargetFormat::k_8_8_8_8 ||
                      nacho_rt_format ==
                          xenos::ColorRenderTargetFormat::k_8_8_8_8_GAMMA ||
                      nacho_rt_format ==
                          xenos::ColorRenderTargetFormat::k_2_10_10_10 ||
                      nacho_rt_format == xenos::ColorRenderTargetFormat::
                                             k_2_10_10_10_AS_10_10_10_10;
                  const uint32_t nacho_pipeline_index =
                      nacho_dtex_candidate.host_format ==
                              VK_FORMAT_A2B10G10R10_UNORM_PACK32
                          ? 1
                          : 0;
                  const bool nacho_dest_compute_format =
                      nacho_dtex_candidate.host_format ==
                          VK_FORMAT_R8G8B8A8_UNORM ||
                      nacho_dtex_candidate.host_format ==
                          VK_FORMAT_A2B10G10R10_UNORM_PACK32;
                  if (nacho_identity &&
                      nacho_rt->nacho_transfer_src_supported()) {
                    nacho_dtex_source_rt = nacho_rt;
                    nacho_dtex_ok = true;
                  } else if (!nacho_identity && nacho_rt_compute_format &&
                             nacho_dest_compute_format &&
                             nacho_dtex_candidate.storage_supported &&
                             nacho_dtex_pipeline_layout_ != VK_NULL_HANDLE &&
                             nacho_dtex_pipelines_[nacho_pipeline_index] !=
                                 VK_NULL_HANDLE &&
                             nacho_rt->GetDescriptorSetTransferSource() !=
                                 VK_NULL_HANDLE) {
                    nacho_dtex_source_rt = nacho_rt;
                    nacho_dtex_ok = true;
                    nacho_dtex_compute = true;
                    nacho_dtex_flags = (nacho_swap ? 1u : 0u) |
                                       (nacho_gamma_linear ? 2u : 0u);
                  } else if (!nacho_identity && nacho_rt_compute_format &&
                             nacho_dest_compute_format) {
                    // Right pair, but storage/pipeline unavailable.
                    nacho_bump(nacho_stat_dtex_fb_storage);
                  } else if (nacho_swap) {
                    nacho_bump(nacho_stat_dtex_fb_swap);
                  } else if (nacho_identity) {
                    nacho_bump(nacho_stat_dtex_fb_rt);
                  } else {
                    nacho_bump(nacho_stat_dtex_fb_host_fmt);
                  }
                }
''',
        "nacho_dtex_compute = true;",
    )
    # Emissao: compute vs copy image; isencao do watch so se a
    # copia foi realmente emitida (descriptor/view podem falhar).
    replace_once(
        rtc,
        r'''          uint64_t nacho_dtex_generation = 0;
          if (nacho_dtex_ok) {
            VkImage nacho_texture_image =
                texture_cache.NachoPrepareDirectResolveCopy(nacho_dtex_candidate.texture);
''',
        r'''          uint64_t nacho_dtex_generation = 0;
          bool nacho_dtex_emitted = false;  // NACHO_ALFA10
          if (nacho_dtex_ok && nacho_dtex_compute) {
            // NACHO_ALFA10: compute copy with swap/gamma/format
            // conversion. The RT is already in shader-read layout
            // after the dump; barrier from its current usage anyway.
            VkImageView nacho_storage_view =
                texture_cache.NachoPrepareDirectResolveCompute(
                    nacho_dtex_candidate.texture,
                    nacho_dtex_candidate.host_format);
            VkDescriptorSet nacho_dest_descriptor =
                nacho_storage_view != VK_NULL_HANDLE
                    ? command_processor_.AllocateSingleTransientDescriptor(
                          VulkanCommandProcessor::
                              SingleTransientDescriptorLayout::
                                  kStorageImageCompute)
                    : VK_NULL_HANDLE;
            if (nacho_dest_descriptor != VK_NULL_HANDLE) {
              VkDescriptorImageInfo nacho_dest_image_info;
              nacho_dest_image_info.sampler = VK_NULL_HANDLE;
              nacho_dest_image_info.imageView = nacho_storage_view;
              nacho_dest_image_info.imageLayout = VK_IMAGE_LAYOUT_GENERAL;
              VkWriteDescriptorSet nacho_write_dest;
              nacho_write_dest.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET;
              nacho_write_dest.pNext = nullptr;
              nacho_write_dest.dstSet = nacho_dest_descriptor;
              nacho_write_dest.dstBinding = 0;
              nacho_write_dest.dstArrayElement = 0;
              nacho_write_dest.descriptorCount = 1;
              nacho_write_dest.descriptorType =
                  VK_DESCRIPTOR_TYPE_STORAGE_IMAGE;
              nacho_write_dest.pImageInfo = &nacho_dest_image_info;
              nacho_write_dest.pBufferInfo = nullptr;
              nacho_write_dest.pTexelBufferView = nullptr;
              dfn.vkUpdateDescriptorSets(device, 1, &nacho_write_dest, 0,
                                         nullptr);
              command_processor_.PushImageMemoryBarrier(
                  nacho_dtex_source_rt->image(),
                  ui::vulkan::util::InitializeSubresourceRange(
                      VK_IMAGE_ASPECT_COLOR_BIT),
                  nacho_dtex_source_rt->current_stage_mask(),
                  VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT,
                  nacho_dtex_source_rt->current_access_mask(),
                  VK_ACCESS_SHADER_READ_BIT,
                  nacho_dtex_source_rt->current_layout(),
                  VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL);
              nacho_dtex_source_rt->SetUsage(
                  VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT,
                  VK_ACCESS_SHADER_READ_BIT,
                  VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL);
              const uint32_t nacho_pipeline_index =
                  nacho_dtex_candidate.host_format ==
                          VK_FORMAT_A2B10G10R10_UNORM_PACK32
                      ? 1
                      : 0;
              command_processor_.BindExternalComputePipeline(
                  nacho_dtex_pipelines_[nacho_pipeline_index]);
              VkDescriptorSet nacho_descriptor_sets[2] = {
                  nacho_dtex_source_rt->GetDescriptorSetTransferSource(),
                  nacho_dest_descriptor};
              command_buffer.CmdVkBindDescriptorSets(
                  VK_PIPELINE_BIND_POINT_COMPUTE, nacho_dtex_pipeline_layout_,
                  0, 2, nacho_descriptor_sets, 0, nullptr);
              uint32_t nacho_push_constants[8] = {
                  resolve_info.nacho_rect_x0, resolve_info.nacho_rect_y0,
                  nacho_dtex_copy_width, nacho_dtex_copy_height,
                  nacho_dtex_flags, 0, 0, 0};
              command_buffer.CmdVkPushConstants(
                  nacho_dtex_pipeline_layout_, VK_SHADER_STAGE_COMPUTE_BIT, 0,
                  sizeof(nacho_push_constants), nacho_push_constants);
              command_processor_.SubmitBarriers(true);
              command_buffer.CmdVkDispatch(
                  (nacho_dtex_copy_width + 7) / 8,
                  (nacho_dtex_copy_height + 7) / 8, 1);
              nacho_stat_direct_tex_hit.fetch_add(
                  1, std::memory_order_relaxed);
              nacho_stat_dtex_compute_hit.fetch_add(
                  1, std::memory_order_relaxed);
              nacho_stat_direct_tex_px.fetch_add(
                  uint64_t(nacho_dtex_copy_width) * nacho_dtex_copy_height,
                  std::memory_order_relaxed);
              nacho_dtex_generation =
                  texture_cache.NachoBumpDirectResolveGeneration(
                      nacho_dtex_candidate.texture);
              nacho_dtex_emitted = true;
            }
          } else if (nacho_dtex_ok) {
            VkImage nacho_texture_image =
                texture_cache.NachoPrepareDirectResolveCopy(nacho_dtex_candidate.texture);
''',
        "bool nacho_dtex_emitted = false;",
    )
    replace_once(
        rtc,
        r'''            nacho_dtex_generation =
                texture_cache.NachoBumpDirectResolveGeneration(nacho_dtex_candidate.texture);
          }

          // Invalidate textures and mark the range as scaled if needed.
          // NACHO_ALFA9: exempt only the directly-copied texture.
          if (nacho_dtex_ok) {
''',
        r'''            nacho_dtex_generation =
                texture_cache.NachoBumpDirectResolveGeneration(nacho_dtex_candidate.texture);
            nacho_dtex_emitted = true;  // NACHO_ALFA10
          }

          // Invalidate textures and mark the range as scaled if needed.
          // NACHO_ALFA9: exempt only the directly-copied texture.
          // NACHO_ALFA10: and only if the copy was actually emitted.
          if (nacho_dtex_emitted) {
''',
        "if (nacho_dtex_emitted) {",
    )


def patch_alfa11(sdk: pathlib.Path) -> None:
    """Alfa11: HUD touch intuitivo (icones por acao, editavel).

    O professor esta sem o controle fisico e pediu HUD touch sem
    botao de Xbox: mirar/atirar/correr/esquiva/etc. com icone e
    rotulo, multitouch, layout arrastavel e salvo. O lado Java
    (TouchHudView) desenha e manda o estado completo por JNI pra
    atomics aqui; o driver sintetico (mnk) passa a enumerar o
    device quando o HUD esta ligado e mescla o estado touch no
    guest user 0 -- mesmo caminho do teclado/mouse, soma com um
    controle fisico se houver (state_merge do InputSystem).
    Keystrokes sintetizados na transicao pros menus responderem.
    Aceite: sem controle, abertura/menu/jogo respondem ao HUD;
    log "touch HUD enabled=1".
    """
    mnk = sdk / "src/input/mnk/mnk_input_driver.cpp"

    # Atomics do estado touch (escritos via JNI em main.cpp).
    replace_once(
        mnk,
        "#include <string_view>\n",
        "#include <string_view>\n"
        "\n"
        "#include <atomic>\n"
        "\n"
        "// NACHO_ALFA11: touch HUD state, written from Java via JNI\n"
        "// (GameActivity.nativeTouchState in main.cpp, resolved by\n"
        "// dlsym). Buttons use X_INPUT_GAMEPAD bits; triggers 0-255;\n"
        "// sticks -32767..32767 with +Y up, like XInput.\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<uint32_t> nacho_touch_enabled{0};\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<uint32_t> nacho_touch_buttons{0};\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<uint32_t> nacho_touch_lt{0};\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<uint32_t> nacho_touch_rt{0};\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<int32_t> nacho_touch_lx{0};\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<int32_t> nacho_touch_ly{0};\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<int32_t> nacho_touch_rx{0};\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<int32_t> nacho_touch_ry{0};\n",
        "nacho_touch_enabled{0}",
    )

    # Device sintetico existe com o HUD ligado, mesmo sem mnk_mode.
    replace_once(
        mnk,
        "bool MnkInputDriver::IsEnabled() const {\n"
        "  return REXCVAR_GET(mnk_mode);\n"
        "}\n",
        "bool MnkInputDriver::IsEnabled() const {\n"
        "  // NACHO_ALFA11: touch HUD also enables the synthetic device.\n"
        "  return REXCVAR_GET(mnk_mode) ||\n"
        "         nacho_touch_enabled.load(std::memory_order_relaxed) != 0;\n"
        "}\n",
        "touch HUD also enables the synthetic device",
    )
    replace_once(
        mnk,
        '  info.name = "Keyboard and Mouse";\n',
        '  info.name = nacho_touch_enabled.load(std::memory_order_relaxed) != 0\n'
        '                  ? "Touch HUD"\n'
        '                  : "Keyboard and Mouse";  // NACHO_ALFA11\n',
        '"Touch HUD"',
    )

    # Mescla o estado touch + keystrokes, antes do packet_number.
    replace_once(
        mnk,
        "  packet_number_++;\n",
        "  // NACHO_ALFA11: merge the touch HUD state. Buttons OR,\n"
        "  // triggers max, sticks take the larger magnitude (same\n"
        "  // rule as state_merge). Keystrokes are synthesized on\n"
        "  // transitions so menus that poll GetKeystroke respond.\n"
        "  if (nacho_touch_enabled.load(std::memory_order_relaxed) != 0) {\n"
        "    const uint16_t touch_buttons = static_cast<uint16_t>(\n"
        "        nacho_touch_buttons.load(std::memory_order_relaxed));\n"
        "    const uint32_t touch_lt =\n"
        "        nacho_touch_lt.load(std::memory_order_relaxed);\n"
        "    const uint32_t touch_rt =\n"
        "        nacho_touch_rt.load(std::memory_order_relaxed);\n"
        "    buttons |= touch_buttons;\n"
        "    lt = std::max(lt, static_cast<uint8_t>(\n"
        "                          std::min<uint32_t>(touch_lt, 255u)));\n"
        "    rt = std::max(rt, static_cast<uint8_t>(\n"
        "                          std::min<uint32_t>(touch_rt, 255u)));\n"
        "    auto merge_axis = [](int32_t cur, int32_t touch) {\n"
        "      return std::abs(touch) > std::abs(cur) ? touch : cur;\n"
        "    };\n"
        "    lx = merge_axis(lx, nacho_touch_lx.load(\n"
        "                            std::memory_order_relaxed));\n"
        "    ly = merge_axis(ly, nacho_touch_ly.load(\n"
        "                            std::memory_order_relaxed));\n"
        "    rx = merge_axis(rx, nacho_touch_rx.load(\n"
        "                            std::memory_order_relaxed));\n"
        "    ry = merge_axis(ry, nacho_touch_ry.load(\n"
        "                            std::memory_order_relaxed));\n"
        "    static uint16_t nacho_last_touch_buttons = 0;\n"
        "    static bool nacho_last_touch_lt = false;\n"
        "    static bool nacho_last_touch_rt = false;\n"
        "    static constexpr struct {\n"
        "      uint16_t button;\n"
        "      rex::ui::VirtualKey vk;\n"
        "    } kTouchVk[] = {\n"
        "        {X_INPUT_GAMEPAD_A, rex::ui::VirtualKey::kXInputPadA},\n"
        "        {X_INPUT_GAMEPAD_B, rex::ui::VirtualKey::kXInputPadB},\n"
        "        {X_INPUT_GAMEPAD_X, rex::ui::VirtualKey::kXInputPadX},\n"
        "        {X_INPUT_GAMEPAD_Y, rex::ui::VirtualKey::kXInputPadY},\n"
        "        {X_INPUT_GAMEPAD_LEFT_SHOULDER,\n"
        "         rex::ui::VirtualKey::kXInputPadLShoulder},\n"
        "        {X_INPUT_GAMEPAD_RIGHT_SHOULDER,\n"
        "         rex::ui::VirtualKey::kXInputPadRShoulder},\n"
        "        {X_INPUT_GAMEPAD_LEFT_THUMB,\n"
        "         rex::ui::VirtualKey::kXInputPadLThumbPress},\n"
        "        {X_INPUT_GAMEPAD_RIGHT_THUMB,\n"
        "         rex::ui::VirtualKey::kXInputPadRThumbPress},\n"
        "        {X_INPUT_GAMEPAD_DPAD_UP,\n"
        "         rex::ui::VirtualKey::kXInputPadDpadUp},\n"
        "        {X_INPUT_GAMEPAD_DPAD_DOWN,\n"
        "         rex::ui::VirtualKey::kXInputPadDpadDown},\n"
        "        {X_INPUT_GAMEPAD_DPAD_LEFT,\n"
        "         rex::ui::VirtualKey::kXInputPadDpadLeft},\n"
        "        {X_INPUT_GAMEPAD_DPAD_RIGHT,\n"
        "         rex::ui::VirtualKey::kXInputPadDpadRight},\n"
        "        {X_INPUT_GAMEPAD_START,\n"
        "         rex::ui::VirtualKey::kXInputPadStart},\n"
        "        {X_INPUT_GAMEPAD_BACK,\n"
        "         rex::ui::VirtualKey::kXInputPadBack},\n"
        "    };\n"
        "    const uint16_t changed =\n"
        "        touch_buttons ^ nacho_last_touch_buttons;\n"
        "    for (const auto& entry : kTouchVk) {\n"
        "      if (changed & entry.button) {\n"
        "        EnqueueKeystroke(static_cast<uint16_t>(entry.vk),\n"
        "                         (touch_buttons & entry.button) != 0);\n"
        "      }\n"
        "    }\n"
        "    nacho_last_touch_buttons = touch_buttons;\n"
        "    const bool lt_down = touch_lt > 30;\n"
        "    if (lt_down != nacho_last_touch_lt) {\n"
        "      EnqueueKeystroke(\n"
        "          static_cast<uint16_t>(\n"
        "              rex::ui::VirtualKey::kXInputPadLTrigger),\n"
        "          lt_down);\n"
        "      nacho_last_touch_lt = lt_down;\n"
        "    }\n"
        "    const bool rt_down = touch_rt > 30;\n"
        "    if (rt_down != nacho_last_touch_rt) {\n"
        "      EnqueueKeystroke(\n"
        "          static_cast<uint16_t>(\n"
        "              rex::ui::VirtualKey::kXInputPadRTrigger),\n"
        "          rt_down);\n"
        "      nacho_last_touch_rt = rt_down;\n"
        "    }\n"
        "  }\n"
        "\n"
        "  packet_number_++;\n",
        "merge the touch HUD state",
    )


def patch_alfa12(sdk: pathlib.Path) -> None:
    """Alfa12: lentidao sentida a 30 cravado = jitter de present.

    Log alfa11: fps 30,0-30,2, fence ~1, mas over33 19-39/s,
    ft_p95 <=50ms. Producao do frame oscila +-ms e o mailbox
    quantiza isso em cadencia irregular na tela (frame segurado
    5 refreshes, proximo 3). O default de apresentacao vira FIFO
    (lado Java/main.cpp): a fila do compositor absorve o jitter
    de producao e cada frame fica exatamente o mesmo numero de
    refreshes. Mailbox continua como A/B no launcher.

    Aqui no SDK:
    - contadores pace_miss (deadline perdido = frame nao estava
      pronto) pra separar jitter de producao de jitter de present;
    - fusao do flush do direct resolve com o do espelho: o setup
      do copy direto (barriers empurradas, binds) entra antes do
      SubmitBarriers do espelho, os dois dispatches saem depois
      de um unico flush. -1 barrier cmd + -1 flush por hit
      (823/s na area pesada), semantica igual: direto le RT e
      escreve textura, espelho le edram e escreve shared, sem
      dependencia entre eles; dump ja foi emitido antes.
    - fb_no_tex dividido: nao-alinhado a pagina vs sem textura,
      e pixels do destino sem textura (kpx), pra decidir a
      proxima rodada sem chute.
    """
    pres = sdk / "src/ui/presenter.cpp"
    replace_once(
        pres,
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stage_pace_ns{0};\n",
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stage_pace_ns{0};\n"
        "// NACHO_ALFA12: pacing deadline missed (frame not ready).\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_pace_miss{0};\n",
        "nacho_stat_pace_miss{0}",
    )
    replace_once(
        pres,
        "  // NACHO_ALFA6: any missed deadline rebases; keeping it made\n"
        "  // the frame after a spike come out short (catch-up judder).\n"
        "  if (nacho_next_deadline < now) {\n"
        "    nacho_next_deadline = now;\n"
        "  }\n",
        "  // NACHO_ALFA6: any missed deadline rebases; keeping it made\n"
        "  // the frame after a spike come out short (catch-up judder).\n"
        "  if (nacho_next_deadline < now) {\n"
        "    // NACHO_ALFA12: count real misses (not the first frame,\n"
        "    // whose deadline is the epoch, and not pauses > 2 s).\n"
        "    if (nacho_next_deadline.time_since_epoch().count() != 0 &&\n"
        "        now - nacho_next_deadline < std::chrono::seconds(2)) {\n"
        "      nacho_stat_pace_miss.fetch_add(1, std::memory_order_relaxed);\n"
        "    }\n"
        "    nacho_next_deadline = now;\n"
        "  }\n",
        "NACHO_ALFA12: count real misses",
    )

    cp = sdk / "src/graphics/vulkan/command_processor.cpp"
    replace_once(
        cp,
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_dtex_pair_other{0};  // NACHO_ALFA10\n",
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_dtex_pair_other{0};  // NACHO_ALFA10\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_dtex_fb_notex_unaligned{0};  // NACHO_ALFA12\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_dtex_fb_notex_px{0};  // NACHO_ALFA12\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_flush_fused{0};  // NACHO_ALFA12\n",
        "nacho_stat_flush_fused{0}",
    )

    rtc = sdk / "src/graphics/vulkan/render_target_cache.cpp"
    replace_once(
        rtc,
        'extern "C" std::atomic<unsigned long long> nacho_stat_dtex_pair_other;  // NACHO_ALFA10\n',
        'extern "C" std::atomic<unsigned long long> nacho_stat_dtex_pair_other;  // NACHO_ALFA10\n'
        'extern "C" std::atomic<unsigned long long> nacho_stat_dtex_fb_notex_unaligned;  // NACHO_ALFA12\n'
        'extern "C" std::atomic<unsigned long long> nacho_stat_dtex_fb_notex_px;  // NACHO_ALFA12\n'
        'extern "C" std::atomic<unsigned long long> nacho_stat_flush_fused;  // NACHO_ALFA12\n',
        "nacho_stat_flush_fused;  // NACHO_ALFA12",
    )
    replace_once(
        rtc,
        "            if (!nacho_candidate_count) {\n"
        "              nacho_bump(nacho_stat_dtex_fb_no_tex);\n",
        "            if (!nacho_candidate_count) {\n"
        "              nacho_bump(nacho_stat_dtex_fb_no_tex);\n"
        "              // NACHO_ALFA12: split unaligned vs no texture,\n"
        "              // and size the dead destination in pixels.\n"
        "              if (nacho_dest_base_phys & 0xFFF) {\n"
        "                nacho_bump(nacho_stat_dtex_fb_notex_unaligned);\n"
        "              }\n"
        "              nacho_stat_dtex_fb_notex_px.fetch_add(\n"
        "                  uint64_t(nacho_rect_width) * nacho_rect_height,\n"
        "                  std::memory_order_relaxed);\n",
        "NACHO_ALFA12: split unaligned",
    )

    # Vblank guest: sleep truncado pra ms inteiro acordava ate
    # 1 ms tarde do vblank (terceiro relogio livre, fase derivando
    # contra o pacing). Dorme em microssegundos, mirando um pouco
    # antes; o loop confere e marca na hora certa.
    gfx = sdk / "src/graphics/graphics_system.cpp"
    replace_once(
        gfx,
        "          // NACHO_ALFA6: sleep until the next vblank instead of\n"
        "          // waking 1000x/s (guest ticks are 50 MHz-class; convert\n"
        "          // the remaining ticks, clamped to [1, 20] ms).\n"
        "          {\n"
        "            const uint64_t nacho_remaining =\n"
        "                interval_ticks - (current_time - last_frame_time);\n"
        "            const double nacho_ms =\n"
        "                double(nacho_remaining) * 1000.0 /\n"
        "                double(guest_tick_frequency);\n"
        "            rex::thread::Sleep(std::chrono::milliseconds(\n"
        "                std::max(1, std::min(20, int(nacho_ms)))));\n"
        "          }\n",
        "          // NACHO_ALFA6: sleep until the next vblank;\n"
        "          // NACHO_ALFA12 vblank: microsecond sleep (was whole\n"
        "          // ms truncated, waking up to 1 ms past the vblank).\n"
        "          {\n"
        "            const uint64_t nacho_remaining =\n"
        "                interval_ticks - (current_time - last_frame_time);\n"
        "            const double nacho_us =\n"
        "                double(nacho_remaining) * 1000000.0 /\n"
        "                double(guest_tick_frequency);\n"
        "            rex::thread::Sleep(std::chrono::microseconds(\n"
        "                std::max(100, std::min(20000, int(nacho_us) - 200))));\n"
        "          }\n",
        "NACHO_ALFA12 vblank",
    )

    # --- Fusao de flush: setup do direto antes do SubmitBarriers
    # do espelho, dispatches depois de um flush so. ---
    text = rtc.read_text()
    if "NACHO_ALFA12_FLUSH_FUSED" not in text:
        mirror_submit = (
            "          command_processor_.SubmitBarriers(true);\n"
            "          command_buffer.CmdVkDispatch(copy_group_count_x, copy_group_count_y, 1);\n"
        )
        direct_start = "          // NACHO_ALFA9: direct RT->texture copy"
        direct_end = (
            "          // Invalidate textures and mark the range as scaled if needed.\n"
        )
        for anchor in (mirror_submit, direct_start, direct_end):
            if anchor not in text:
                raise SystemExit(f"alfa12 anchor not found in {rtc}: {anchor[:80]!r}")
        i_submit = text.index(mirror_submit)
        i_direct = text.index(direct_start)
        i_end = text.index(direct_end)
        assert i_submit < i_direct < i_end
        direct = text[i_direct:i_end]
        # Remove o flush proprio do direto (2 branches) e troca os
        # dispatches por registro de intencao; quem emite e o bloco
        # depois do SubmitBarriers do espelho.
        assert direct.count("command_processor_.SubmitBarriers(true);") == 2
        direct = direct.replace(
            "              command_processor_.SubmitBarriers(true);\n", "")
        compute_dispatch = (
            "              command_buffer.CmdVkDispatch(\n"
            "                  (nacho_dtex_copy_width + 7) / 8,\n"
            "                  (nacho_dtex_copy_height + 7) / 8, 1);\n"
        )
        assert compute_dispatch in direct
        direct = direct.replace(
            compute_dispatch,
            "              nacho_dtex_kind = 1;  // NACHO_ALFA12_FLUSH_FUSED\n"
            "              nacho_dtex_groups_x = (nacho_dtex_copy_width + 7) / 8;\n"
            "              nacho_dtex_groups_y = (nacho_dtex_copy_height + 7) / 8;\n",
        )
        copy_image = (
            "            command_buffer.CmdVkCopyImage(\n"
            "                nacho_dtex_source_rt->image(), VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL,\n"
            "                nacho_texture_image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1,\n"
            "                &nacho_copy_region);\n"
        )
        assert copy_image in direct
        direct = direct.replace(
            copy_image,
            "            nacho_dtex_kind = 2;  // NACHO_ALFA12_FLUSH_FUSED\n"
            "            nacho_dtex_region = nacho_copy_region;\n"
            "            nacho_dtex_dst_image = nacho_texture_image;\n",
        )
        header = (
            "          // NACHO_ALFA12_FLUSH_FUSED: direct-copy setup\n"
            "          // (barriers pushed, pipeline/descriptors bound)\n"
            "          // runs before the mirror SubmitBarriers below;\n"
            "          // both dispatches are emitted after that single\n"
            "          // flush. Direct reads RT/writes texture, mirror\n"
            "          // reads edram/writes shared: no dependency.\n"
            "          uint32_t nacho_dtex_kind = 0;\n"
            "          uint32_t nacho_dtex_groups_x = 0;\n"
            "          uint32_t nacho_dtex_groups_y = 0;\n"
            "          VkImageCopy nacho_dtex_region{};\n"
            "          VkImage nacho_dtex_dst_image = VK_NULL_HANDLE;\n"
        )
        emit = (
            "          command_processor_.SubmitBarriers(true);\n"
            "          if (nacho_dtex_kind == 1) {\n"
            "            command_buffer.CmdVkDispatch(nacho_dtex_groups_x,\n"
            "                                         nacho_dtex_groups_y, 1);\n"
            "          } else if (nacho_dtex_kind == 2) {\n"
            "            command_buffer.CmdVkCopyImage(\n"
            "                nacho_dtex_source_rt->image(),\n"
            "                VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL,\n"
            "                nacho_dtex_dst_image,\n"
            "                VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1,\n"
            "                &nacho_dtex_region);\n"
            "          }\n"
            "          if (nacho_dtex_kind != 0) {\n"
            "            nacho_stat_flush_fused.fetch_add(\n"
            "                1, std::memory_order_relaxed);\n"
            "            // Direct setup rebound compute state; restore\n"
            "            // the mirror pipeline/descriptors/constants.\n"
            "            command_processor_.BindExternalComputePipeline(\n"
            "                resolve_copy_pipelines_[size_t(copy_shader)]);\n"
            "            command_buffer.CmdVkBindDescriptorSets(\n"
            "                VK_PIPELINE_BIND_POINT_COMPUTE,\n"
            "                resolve_copy_pipeline_layout_, 0,\n"
            "                uint32_t(rex::countof(descriptor_sets)),\n"
            "                descriptor_sets, 0, nullptr);\n"
            "            if (draw_resolution_scaled) {\n"
            "              command_buffer.CmdVkPushConstants(\n"
            "                  resolve_copy_pipeline_layout_,\n"
            "                  VK_SHADER_STAGE_COMPUTE_BIT, 0,\n"
            "                  sizeof(copy_shader_constants.dest_relative),\n"
            "                  &copy_shader_constants.dest_relative);\n"
            "            } else {\n"
            "              command_buffer.CmdVkPushConstants(\n"
            "                  resolve_copy_pipeline_layout_,\n"
            "                  VK_SHADER_STAGE_COMPUTE_BIT, 0,\n"
            "                  sizeof(copy_shader_constants),\n"
            "                  &copy_shader_constants);\n"
            "            }\n"
            "          }\n"
            "          command_buffer.CmdVkDispatch(copy_group_count_x, copy_group_count_y, 1);\n"
        )
        text = (text[:i_submit] + header + direct + emit + text[i_end:])
        rtc.write_text(text)
        print(f"patched: {rtc} (alfa12 flush fused)")
    else:
        print(f"already patched: {rtc} (alfa12 flush fused)")



def patch_alfa13(sdk: pathlib.Path) -> None:
    """Alfa13: cutscene pesada do save cai pra 18 fps.

    Log alfa12 t100: fps 18, draws 17446/s, resolves 2424/s
    (direct_tex_hit 807, fb_no_tex 1421), passbegins 4568,
    barriers 10233, cp 437, fence 65. Producao estoura, GPU nao
    espera: cada resolve paga dump RT->edram + dispatch espelho
    pra shared memory, mesmo quando a textura casada ja recebeu
    copia direta (807/s, 182 Mpx/s) ou quando nenhuma textura
    comeca no destino (1421/s, so 3,2 Mpx/s -- overhead puro).

    Pular o espelho puro nao e seguro (outras views/mips/atlas/
    vfetch/leitura futura leriam shared velho marcado valid).
    Subconjunto estreito + poison:
    - direct: candidate_count==1, extent dentro da base da
      textura, e o unico range de textura (base ou mips) que
      intersecta o extent e a base da propria isenta;
    - fb_no_tex: zero ranges de textura intersectando o extent
      e destino ja visto antes (1a vez espelha);
    - readback de resolve desligado, sem scaled resolve;
    - invalidação (MarkRangeAsResolved[Exempt]) continua, so
      dump+dispatch+descriptor+Use do espelho somem;
      written_length_out=0 pro readback nunca copiar lixo;
    - poison: paginas puladas marcadas; leitura posterior via
      load de textura ou vfetch conta poison_read_* e limpa.
      Aceite: poison_read == 0 no mesmo trecho com fps maior.
    Toggles hot-reload nacho_alfa13_skip_mirror_direct/notex.
    """
    # --- contadores (definidos no command_processor) ---
    cp = sdk / "src/graphics/vulkan/command_processor.cpp"
    replace_once(
        cp,
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_flush_fused{0};  // NACHO_ALFA12\n",
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_flush_fused{0};  // NACHO_ALFA12\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_skip_mirror_direct{0};  // NACHO_ALFA13\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_skip_mirror_notex{0};  // NACHO_ALFA13\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_skip_mirror_reject{0};  // NACHO_ALFA13\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_poison_read_tex{0};  // NACHO_ALFA13\n"
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_poison_read_vfetch{0};  // NACHO_ALFA13\n",
        "nacho_stat_poison_read_vfetch{0}",
    )
    # poison check nos vfetch (early + late)
    replace_once(
        cp,
        "      if (!shared_memory_->RequestRanges(nacho_early_ranges.data(),\n"
        "                                         nacho_early_count)) {\n",
        "      for (size_t nacho_pi = 0; nacho_pi < nacho_early_count; ++nacho_pi) {  // NACHO_ALFA13\n"
        "        texture_cache_->NachoPoisonCheckRange(\n"
        "            nacho_early_ranges[nacho_pi].first,\n"
        "            nacho_early_ranges[nacho_pi].second, 1);\n"
        "      }\n"
        "      if (!shared_memory_->RequestRanges(nacho_early_ranges.data(),\n"
        "                                         nacho_early_count)) {\n",
        "NACHO_ALFA13\n        texture_cache_->NachoPoisonCheckRange(\n            nacho_early_ranges",
    )
    replace_once(
        cp,
        "  if (nacho_vfetch_range_count) {  // NACHO_ALFA7: one upload batch\n"
        "    if (!shared_memory_->RequestRanges(nacho_vfetch_ranges.data(),\n",
        "  if (nacho_vfetch_range_count) {  // NACHO_ALFA7: one upload batch\n"
        "    for (size_t nacho_pi = 0; nacho_pi < nacho_vfetch_range_count; ++nacho_pi) {  // NACHO_ALFA13\n"
        "      texture_cache_->NachoPoisonCheckRange(\n"
        "          nacho_vfetch_ranges[nacho_pi].first,\n"
        "          nacho_vfetch_ranges[nacho_pi].second, 1);\n"
        "    }\n"
        "    if (!shared_memory_->RequestRanges(nacho_vfetch_ranges.data(),\n",
        "nacho_vfetch_ranges[nacho_pi].first",
    )

    # --- TextureCache base: overlap + poison ---
    cache_h = sdk / "include/rex/graphics/pipeline/texture/cache.h"
    replace_once(
        cache_h,
        "  bool MarkRangeAsResolvedNachoExempt(uint32_t start_unscaled, uint32_t length_unscaled,\n"
        "                                      Texture* exempt_texture, uint64_t generation);\n",
        "  bool MarkRangeAsResolvedNachoExempt(uint32_t start_unscaled, uint32_t length_unscaled,\n"
        "                                      Texture* exempt_texture, uint64_t generation);\n"
        "\n"
        "  // NACHO_ALFA13: count texture base/mip ranges intersecting\n"
        "  // [start, start+length); exempt_base_only_out is true iff\n"
        "  // the single intersecting range is exempt's base level.\n"
        "  uint32_t NachoCountTextureRangeOverlaps(uint32_t start, uint32_t length,\n"
        "                                          Texture* exempt,\n"
        "                                          bool* exempt_base_only_out);\n"
        "  // NACHO_ALFA13: poison bitmap of pages whose resolve mirror\n"
        "  // was skipped (shared memory stale there). Mark on skip;\n"
        "  // check (and clear) on later GPU reads: kind 0 = texture\n"
        "  // load, 1 = vertex fetch. Counts poison_read_*.\n"
        "  void NachoPoisonMarkRange(uint32_t start, uint32_t length);\n"
        "  void NachoPoisonCheckRange(uint32_t start, uint32_t length, uint32_t kind);\n",
        "NachoPoisonCheckRange(uint32_t start, uint32_t length, uint32_t kind);",
    )
    cache_cpp = sdk / "src/graphics/pipeline/texture/cache.cpp"
    replace_once(
        cache_cpp,
        "bool TextureCache::MarkRangeAsResolvedNachoExempt(uint32_t start_unscaled,\n",
        "// NACHO_ALFA13: overlap query + poison bitmap (see header).\n"
        'extern "C" std::atomic<unsigned long long> nacho_stat_poison_read_tex;  // NACHO_ALFA13\n'
        'extern "C" std::atomic<unsigned long long> nacho_stat_poison_read_vfetch;  // NACHO_ALFA13\n'
        "namespace {\n"
        "// 512 MB of guest memory at 4 KB pages, 1 bit per page.\n"
        "uint8_t nacho_poison_pages[131072 / 8] = {};  // NACHO_ALFA13\n"
        "}  // namespace\n"
        "\n"
        "uint32_t TextureCache::NachoCountTextureRangeOverlaps(\n"
        "    uint32_t start, uint32_t length, Texture* exempt,\n"
        "    bool* exempt_base_only_out) {\n"
        "  if (exempt_base_only_out) {\n"
        "    *exempt_base_only_out = false;\n"
        "  }\n"
        "  const uint64_t range_start = start & 0x1FFFFFFF;\n"
        "  const uint64_t range_end = range_start + length;\n"
        "  uint32_t count = 0;\n"
        "  bool only_exempt_base = false;\n"
        "  for (auto& nacho_pair : textures_) {\n"
        "    Texture* texture = nacho_pair.second.get();\n"
        "    const TextureKey& key = texture->key();\n"
        "    const uint64_t bases[2] = {uint64_t(key.base_page) << 12,\n"
        "                               uint64_t(key.mip_page) << 12};\n"
        "    const uint32_t sizes[2] = {texture->GetGuestBaseSize(),\n"
        "                               texture->GetGuestMipsSize()};\n"
        "    for (int i = 0; i < 2; ++i) {\n"
        "      if (!sizes[i] || !bases[i]) {\n"
        "        continue;\n"
        "      }\n"
        "      if (bases[i] < range_end && range_start < bases[i] + sizes[i]) {\n"
        "        ++count;\n"
        "        only_exempt_base = (texture == exempt && i == 0);\n"
        "      }\n"
        "    }\n"
        "  }\n"
        "  if (exempt_base_only_out) {\n"
        "    *exempt_base_only_out = (count == 1 && only_exempt_base);\n"
        "  }\n"
        "  return count;\n"
        "}\n"
        "\n"
        "void TextureCache::NachoPoisonMarkRange(uint32_t start, uint32_t length) {\n"
        "  if (!length) {\n"
        "    return;\n"
        "  }\n"
        "  uint32_t page_first = (start & 0x1FFFFFFF) >> 12;\n"
        "  uint32_t page_last = ((start & 0x1FFFFFFF) + length - 1) >> 12;\n"
        "  for (uint32_t page = page_first; page <= page_last && page < 131072; ++page) {\n"
        "    nacho_poison_pages[page >> 3] |= uint8_t(1) << (page & 7);\n"
        "  }\n"
        "}\n"
        "\n"
        "void TextureCache::NachoPoisonCheckRange(uint32_t start, uint32_t length,\n"
        "                                         uint32_t kind) {\n"
        "  if (!length) {\n"
        "    return;\n"
        "  }\n"
        "  uint32_t page_first = (start & 0x1FFFFFFF) >> 12;\n"
        "  uint32_t page_last = ((start & 0x1FFFFFFF) + length - 1) >> 12;\n"
        "  bool hit = false;\n"
        "  for (uint32_t page = page_first; page <= page_last && page < 131072; ++page) {\n"
        "    uint8_t mask = uint8_t(1) << (page & 7);\n"
        "    if (nacho_poison_pages[page >> 3] & mask) {\n"
        "      hit = true;\n"
        "      nacho_poison_pages[page >> 3] &= uint8_t(~mask);\n"
        "    }\n"
        "  }\n"
        "  if (hit) {\n"
        "    (kind ? nacho_stat_poison_read_vfetch : nacho_stat_poison_read_tex)\n"
        "        .fetch_add(1, std::memory_order_relaxed);\n"
        "  }\n"
        "}\n"
        "\n"
        "bool TextureCache::MarkRangeAsResolvedNachoExempt(uint32_t start_unscaled,\n",
        "nacho_poison_pages[131072 / 8]",
    )
    # poison check no load de textura
    replace_once(
        cache_cpp,
        "    pending_ranges_out[pending_range_count_out++] = pending_range;\n"
        "  }\n"
        "\n"
        "  return true;\n"
        "}\n"
        "\n"
        "bool TextureCache::CommitPreparedTextureLoad",
        "    pending_ranges_out[pending_range_count_out++] = pending_range;\n"
        "  }\n"
        "  // NACHO_ALFA13: reading a range whose resolve mirror was\n"
        "  // skipped means shared memory is stale there; count it.\n"
        "  for (size_t nacho_pi = 0; nacho_pi < pending_range_count_out; ++nacho_pi) {\n"
        "    NachoPoisonCheckRange(pending_ranges_out[nacho_pi].start,\n"
        "                          pending_ranges_out[nacho_pi].length, 0);\n"
        "  }\n"
        "\n"
        "  return true;\n"
        "}\n"
        "\n"
        "bool TextureCache::CommitPreparedTextureLoad",
        "pending_ranges_out[nacho_pi].start",
    )

    # --- VulkanTextureCache: candidate size + wrappers ---
    vtc_h = sdk / "include/rex/graphics/vulkan/texture_cache.h"
    replace_once(
        vtc_h,
        "    bool storage_supported = false;  // NACHO_ALFA10\n"
        "  };\n",
        "    bool storage_supported = false;  // NACHO_ALFA10\n"
        "    uint32_t guest_base_size = 0;  // NACHO_ALFA13\n"
        "  };\n",
        "guest_base_size = 0;  // NACHO_ALFA13",
    )
    replace_once(
        vtc_h,
        "  bool NachoMarkRangeAsResolvedExempt(uint32_t start, uint32_t length, void* texture,\n"
        "                                      uint64_t generation);\n",
        "  bool NachoMarkRangeAsResolvedExempt(uint32_t start, uint32_t length, void* texture,\n"
        "                                      uint64_t generation);\n"
        "  // NACHO_ALFA13: overlap + poison wrappers (see base).\n"
        "  uint32_t NachoResolveOverlapRanges(uint32_t start, uint32_t length,\n"
        "                                     void* exempt,\n"
        "                                     bool* exempt_base_only_out);\n"
        "  void NachoPoisonMarkRange(uint32_t start, uint32_t length);\n"
        "  void NachoPoisonCheckRange(uint32_t start, uint32_t length, uint32_t kind);\n",
        "NachoResolveOverlapRanges",
    )
    vtc_cpp = sdk / "src/graphics/vulkan/texture_cache.cpp"
    replace_once(
        vtc_cpp,
        "    candidate.storage_supported =  // NACHO_ALFA10\n"
        "        static_cast<VulkanTexture*>(texture)->nacho_storage_supported();\n",
        "    candidate.storage_supported =  // NACHO_ALFA10\n"
        "        static_cast<VulkanTexture*>(texture)->nacho_storage_supported();\n"
        "    candidate.guest_base_size = texture->GetGuestBaseSize();  // NACHO_ALFA13\n",
        "candidate.guest_base_size = texture->GetGuestBaseSize();",
    )
    replace_once(
        vtc_cpp,
        "bool VulkanTextureCache::NachoMarkRangeAsResolvedExempt(uint32_t start, uint32_t length,\n"
        "                                                        void* texture,\n"
        "                                                        uint64_t generation) {\n"
        "  return MarkRangeAsResolvedNachoExempt(start, length, static_cast<Texture*>(texture),\n"
        "                                        generation);\n"
        "}\n",
        "bool VulkanTextureCache::NachoMarkRangeAsResolvedExempt(uint32_t start, uint32_t length,\n"
        "                                                        void* texture,\n"
        "                                                        uint64_t generation) {\n"
        "  return MarkRangeAsResolvedNachoExempt(start, length, static_cast<Texture*>(texture),\n"
        "                                        generation);\n"
        "}\n"
        "\n"
        "// NACHO_ALFA13: overlap + poison wrappers (see base header).\n"
        "uint32_t VulkanTextureCache::NachoResolveOverlapRanges(\n"
        "    uint32_t start, uint32_t length, void* exempt,\n"
        "    bool* exempt_base_only_out) {\n"
        "  return NachoCountTextureRangeOverlaps(\n"
        "      start, length, static_cast<Texture*>(exempt), exempt_base_only_out);\n"
        "}\n"
        "\n"
        "void VulkanTextureCache::NachoPoisonMarkRange(uint32_t start, uint32_t length) {\n"
        "  TextureCache::NachoPoisonMarkRange(start, length);\n"
        "}\n"
        "\n"
        "void VulkanTextureCache::NachoPoisonCheckRange(uint32_t start, uint32_t length,\n"
        "                                               uint32_t kind) {\n"
        "  TextureCache::NachoPoisonCheckRange(start, length, kind);\n"
        "}\n",
        "VulkanTextureCache::NachoResolveOverlapRanges",
    )

    # --- Resolve: toggles, decisao e guardas do espelho ---
    rtc = sdk / "src/graphics/vulkan/render_target_cache.cpp"
    replace_once(
        rtc,
        "#include <string>  // NACHO_ALFA10\n",
        "#include <string>  // NACHO_ALFA10\n"
        "#include <unordered_set>  // NACHO_ALFA13\n",
        "#include <unordered_set>  // NACHO_ALFA13",
    )
    replace_once(
        rtc,
        'extern "C" std::atomic<unsigned long long> nacho_stat_flush_fused;  // NACHO_ALFA12\n',
        'extern "C" std::atomic<unsigned long long> nacho_stat_flush_fused;  // NACHO_ALFA12\n'
        'extern "C" std::atomic<unsigned long long> nacho_stat_skip_mirror_direct;  // NACHO_ALFA13\n'
        'extern "C" std::atomic<unsigned long long> nacho_stat_skip_mirror_notex;  // NACHO_ALFA13\n'
        'extern "C" std::atomic<unsigned long long> nacho_stat_skip_mirror_reject;  // NACHO_ALFA13\n',
        "nacho_stat_skip_mirror_reject;  // NACHO_ALFA13",
    )
    # toggles depois do cvar alfa9
    text_rtc = rtc.read_text()
    if "nacho_alfa13_skip_mirror_direct" not in text_rtc:
        anchor = "    .lifecycle(rex::cvar::Lifecycle::kHotReload);\n"
        idx = text_rtc.index(anchor) + len(anchor)
        toggles = (
            "\n"
            "// NACHO_ALFA13: skip the resolve mirror (dump + shared-\n"
            "// memory dispatch) in the narrow proven subset; poison\n"
            "// counters detect any later reader of the stale range.\n"
            "REXCVAR_DEFINE_BOOL(nacho_alfa13_skip_mirror_direct, true, \"GPU/Vulkan\",\n"
            "                    \"Skip resolve mirror when the direct copy is the \"\n"
            "                    \"only texture range overlapping the destination\")\n"
            "    .lifecycle(rex::cvar::Lifecycle::kHotReload);\n"
            "REXCVAR_DEFINE_BOOL(nacho_alfa13_skip_mirror_notex, true, \"GPU/Vulkan\",\n"
            "                    \"Skip resolve mirror for seen destinations no \"\n"
            "                    \"texture range overlaps\")\n"
            "    .lifecycle(rex::cvar::Lifecycle::kHotReload);\n"
        )
        rtc.write_text(text_rtc[:idx] + toggles + text_rtc[idx:])
        print(f"patched: {rtc} (alfa13 toggles)")
    else:
        print(f"already patched: {rtc} (alfa13 toggles)")
    # variaveis externas ao bloco de match
    replace_once(
        rtc,
        "      bool nacho_dtex_ok = false;\n"
        "      bool nacho_dtex_compute = false;  // NACHO_ALFA10\n"
        "      uint32_t nacho_dtex_flags = 0;  // NACHO_ALFA10\n",
        "      bool nacho_dtex_ok = false;\n"
        "      bool nacho_dtex_compute = false;  // NACHO_ALFA10\n"
        "      uint32_t nacho_dtex_flags = 0;  // NACHO_ALFA10\n"
        "      uint32_t nacho_dtex_candidate_count = 0;  // NACHO_ALFA13\n"
        "      bool nacho_fb_no_tex = false;  // NACHO_ALFA13\n"
        "      uint64_t nacho_notex_key = 0;  // NACHO_ALFA13\n",
        "nacho_notex_key = 0;  // NACHO_ALFA13",
    )
    replace_once(
        rtc,
        "            if (!(nacho_dest_base_phys & 0xFFF)) {\n"
        "              nacho_candidate_count = texture_cache.NachoCollectDirectResolveCandidates(\n"
        "                  nacho_dest_base_phys >> 12, nacho_candidates, 8);\n"
        "            }\n",
        "            if (!(nacho_dest_base_phys & 0xFFF)) {\n"
        "              nacho_candidate_count = texture_cache.NachoCollectDirectResolveCandidates(\n"
        "                  nacho_dest_base_phys >> 12, nacho_candidates, 8);\n"
        "            }\n"
        "            // NACHO_ALFA13: remember match outcome for the\n"
        "            // mirror-skip decision below.\n"
        "            nacho_dtex_candidate_count = nacho_candidate_count;\n"
        "            nacho_fb_no_tex = !nacho_candidate_count;\n"
        "            nacho_notex_key =\n"
        "                (uint64_t(nacho_dest_base_phys) << 32) |\n"
        "                (uint64_t(nacho_dest_pitch.copy_dest_pitch) << 16) |\n"
        "                (uint64_t(nacho_rect_width) << 8) | nacho_rect_height;\n",
        "nacho_dtex_candidate_count = nacho_candidate_count;",
    )
    # decisao de skip antes do dump
    replace_once(
        rtc,
        "      bool direct_resolved = false;\n"
        "      if (GetPath() == Path::kHostRenderTargets) {\n",
        "      // NACHO_ALFA13: mirror-skip decision (see patch doc).\n"
        "      bool nacho_skip_mirror = false;\n"
        "      if (GetPath() == Path::kHostRenderTargets && !draw_resolution_scaled &&\n"
        "          !REXCVAR_QUERY(bool, vulkan_readback_resolve) &&\n"
        "          (nacho_dtex_ok || nacho_fb_no_tex)) {\n"
        "        const uint32_t nacho_extent_start =\n"
        "            resolve_info.copy_dest_extent_start & 0x1FFFFFFF;\n"
        "        const uint32_t nacho_extent_length =\n"
        "            resolve_info.copy_dest_extent_length;\n"
        "        if (nacho_dtex_ok &&\n"
        "            REXCVAR_GET(nacho_alfa13_skip_mirror_direct)) {\n"
        "          const uint64_t nacho_base_start =\n"
        "              uint64_t(nacho_dtex_candidate.base_page) << 12;\n"
        "          bool nacho_exempt_base_only = false;\n"
        "          const uint32_t nacho_overlaps =\n"
        "              texture_cache.NachoResolveOverlapRanges(\n"
        "                  nacho_extent_start, nacho_extent_length,\n"
        "                  nacho_dtex_candidate.texture, &nacho_exempt_base_only);\n"
        "          if (nacho_dtex_candidate_count == 1 && nacho_exempt_base_only &&\n"
        "              nacho_overlaps == 1 &&\n"
        "              nacho_extent_start >= nacho_base_start &&\n"
        "              uint64_t(nacho_extent_start) + nacho_extent_length <=\n"
        "                  nacho_base_start + nacho_dtex_candidate.guest_base_size) {\n"
        "            nacho_skip_mirror = true;\n"
        "            nacho_stat_skip_mirror_direct.fetch_add(\n"
        "                1, std::memory_order_relaxed);\n"
        "          } else {\n"
        "            nacho_stat_skip_mirror_reject.fetch_add(\n"
        "                1, std::memory_order_relaxed);\n"
        "          }\n"
        "        } else if (nacho_fb_no_tex &&\n"
        "                   REXCVAR_GET(nacho_alfa13_skip_mirror_notex)) {\n"
        "          const uint32_t nacho_overlaps =\n"
        "              texture_cache.NachoResolveOverlapRanges(\n"
        "                  nacho_extent_start, nacho_extent_length, nullptr, nullptr);\n"
        "          static std::unordered_set<uint64_t> nacho_notex_seen;\n"
        "          if (nacho_overlaps == 0 &&\n"
        "              nacho_notex_seen.count(nacho_notex_key)) {\n"
        "            nacho_skip_mirror = true;\n"
        "            nacho_stat_skip_mirror_notex.fetch_add(\n"
        "                1, std::memory_order_relaxed);\n"
        "          } else {\n"
        "            if (nacho_overlaps == 0 && nacho_notex_seen.size() < 4096) {\n"
        "              nacho_notex_seen.insert(nacho_notex_key);\n"
        "            }\n"
        "            nacho_stat_skip_mirror_reject.fetch_add(\n"
        "                1, std::memory_order_relaxed);\n"
        "          }\n"
        "        }\n"
        "      }\n"
        "      bool direct_resolved = false;\n"
        "      if (GetPath() == Path::kHostRenderTargets) {\n",
        "nacho_skip_mirror = false;",
    )
    # dump guard
    replace_once(
        rtc,
        "        if (!direct_resolved) {\n"
        "          // Dump the current contents of the render targets owning the affected\n",
        "        if (!direct_resolved && !nacho_skip_mirror) {  // NACHO_ALFA13\n"
        "          // Dump the current contents of the render targets owning the affected\n",
        "!direct_resolved && !nacho_skip_mirror",
    )
    # descriptor do espelho: nao alocar quando skip; bloco continua
    # pro setup da copia direta
    replace_once(
        rtc,
        "        VkDescriptorSet descriptor_set_dest = command_processor_.AllocateSingleTransientDescriptor(\n"
        "            VulkanCommandProcessor::SingleTransientDescriptorLayout ::kStorageBufferCompute);\n"
        "        if (descriptor_set_dest != VK_NULL_HANDLE) {\n",
        "        VkDescriptorSet descriptor_set_dest =\n"
        "            nacho_skip_mirror  // NACHO_ALFA13\n"
        "                ? VK_NULL_HANDLE\n"
        "                : command_processor_.AllocateSingleTransientDescriptor(\n"
        "                      VulkanCommandProcessor::SingleTransientDescriptorLayout ::kStorageBufferCompute);\n"
        "        if (descriptor_set_dest != VK_NULL_HANDLE || nacho_skip_mirror) {\n",
        "descriptor_set_dest != VK_NULL_HANDLE || nacho_skip_mirror",
    )
    replace_once(
        rtc,
        "          dfn.vkUpdateDescriptorSets(device, 1, &write_descriptor_set_dest, 0, nullptr);\n",
        "          if (!nacho_skip_mirror) {  // NACHO_ALFA13\n"
        "            dfn.vkUpdateDescriptorSets(device, 1, &write_descriptor_set_dest, 0, nullptr);\n"
        "          }\n",
        "if (!nacho_skip_mirror) {  // NACHO_ALFA13\n            dfn.vkUpdateDescriptorSets",
    )
    # Use(kComputeWrite) do espelho: flip de usage + barrier
    replace_once(
        rtc,
        "          if (draw_resolution_scaled) {\n"
        "            texture_cache.UseScaledResolveBufferForWrite(copy_dest_use_start, copy_dest_use_length);\n"
        "          } else {\n"
        "            shared_memory.Use(VulkanSharedMemory::Usage::kComputeWrite,\n"
        "                              std::pair<uint32_t, uint32_t>(uint32_t(copy_dest_use_start),\n"
        "                                                            uint32_t(copy_dest_use_length)));\n"
        "          }\n"
        "          UseEdramBuffer(EdramBufferUsage::kComputeRead);\n",
        "          if (!nacho_skip_mirror) {  // NACHO_ALFA13\n"
        "            if (draw_resolution_scaled) {\n"
        "              texture_cache.UseScaledResolveBufferForWrite(copy_dest_use_start, copy_dest_use_length);\n"
        "            } else {\n"
        "              shared_memory.Use(VulkanSharedMemory::Usage::kComputeWrite,\n"
        "                                std::pair<uint32_t, uint32_t>(uint32_t(copy_dest_use_start),\n"
        "                                                              uint32_t(copy_dest_use_length)));\n"
        "            }\n"
        "            UseEdramBuffer(EdramBufferUsage::kComputeRead);\n"
        "          }\n",
        "if (!nacho_skip_mirror) {  // NACHO_ALFA13\n            if (draw_resolution_scaled)",
    )
    # bind dos descriptors do espelho (dest pode ser null no skip)
    replace_once(
        rtc,
        "          command_buffer.CmdVkBindDescriptorSets(\n"
        "              VK_PIPELINE_BIND_POINT_COMPUTE, resolve_copy_pipeline_layout_, 0,\n"
        "              uint32_t(rex::countof(descriptor_sets)), descriptor_sets, 0, nullptr);\n"
        "          if (draw_resolution_scaled) {\n"
        "            command_buffer.CmdVkPushConstants(\n"
        "                resolve_copy_pipeline_layout_, VK_SHADER_STAGE_COMPUTE_BIT, 0,\n"
        "                sizeof(copy_shader_constants.dest_relative), &copy_shader_constants.dest_relative);\n",
        "          if (!nacho_skip_mirror) {  // NACHO_ALFA13\n"
        "            command_buffer.CmdVkBindDescriptorSets(\n"
        "                VK_PIPELINE_BIND_POINT_COMPUTE, resolve_copy_pipeline_layout_, 0,\n"
        "                uint32_t(rex::countof(descriptor_sets)), descriptor_sets, 0, nullptr);\n"
        "          }\n"
        "          if (draw_resolution_scaled) {\n"
        "            command_buffer.CmdVkPushConstants(\n"
        "                resolve_copy_pipeline_layout_, VK_SHADER_STAGE_COMPUTE_BIT, 0,\n"
        "                sizeof(copy_shader_constants.dest_relative), &copy_shader_constants.dest_relative);\n",
        "if (!nacho_skip_mirror) {  // NACHO_ALFA13\n            command_buffer.CmdVkBindDescriptorSets(",
    )
    # restore + dispatch do espelho
    replace_once(
        rtc,
        "          if (nacho_dtex_kind != 0) {\n"
        "            nacho_stat_flush_fused.fetch_add(\n",
        "          if (nacho_dtex_kind != 0 && !nacho_skip_mirror) {  // NACHO_ALFA13\n"
        "            nacho_stat_flush_fused.fetch_add(\n",
        "nacho_dtex_kind != 0 && !nacho_skip_mirror",
    )
    replace_once(
        rtc,
        "          command_buffer.CmdVkDispatch(copy_group_count_x, copy_group_count_y, 1);\n"
        "          // Invalidate textures and mark the range as scaled if needed.\n",
        "          if (!nacho_skip_mirror) {  // NACHO_ALFA13\n"
        "            command_buffer.CmdVkDispatch(copy_group_count_x, copy_group_count_y, 1);\n"
        "          }\n"
        "          // Invalidate textures and mark the range as scaled if needed.\n",
        "if (!nacho_skip_mirror) {  // NACHO_ALFA13\n            command_buffer.CmdVkDispatch(copy_group_count_x",
    )
    # poison + written_length
    replace_once(
        rtc,
        "          written_address_out = resolve_info.copy_dest_extent_start;\n"
        "          written_length_out = resolve_info.copy_dest_extent_length;\n"
        "          copied = true;\n",
        "          if (nacho_skip_mirror) {  // NACHO_ALFA13\n"
        "            texture_cache.NachoPoisonMarkRange(\n"
        "                resolve_info.copy_dest_extent_start,\n"
        "                resolve_info.copy_dest_extent_length);\n"
        "          }\n"
        "          written_address_out = resolve_info.copy_dest_extent_start;\n"
        "          // NACHO_ALFA13: skipped mirror = shared is stale;\n"
        "          // readback must not copy it over guest RAM.\n"
        "          written_length_out =\n"
        "              nacho_skip_mirror ? 0 : resolve_info.copy_dest_extent_length;\n"
        "          copied = true;\n",
        "nacho_skip_mirror ? 0 : resolve_info.copy_dest_extent_length",
    )


    # --- Alfa13b (2a investigacao): flush duplicado do identity
    # + scan late de vfetch redundante ---
    # O caminho vkCmdCopyImage ainda flushava antes de registrar
    # a copia e de novo no emit; o segundo flush cobre todas as
    # barriers pendentes (espelho + RT + textura), ordem igual.
    replace_once(
        rtc,
        "            nacho_dtex_source_rt->SetUsage(VK_PIPELINE_STAGE_TRANSFER_BIT,\n"
        "                                           VK_ACCESS_TRANSFER_READ_BIT,\n"
        "                                           VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL);\n"
        "            command_processor_.SubmitBarriers(true);\n"
        "            VkImageCopy nacho_copy_region{};\n",
        "            nacho_dtex_source_rt->SetUsage(VK_PIPELINE_STAGE_TRANSFER_BIT,\n"
        "                                           VK_ACCESS_TRANSFER_READ_BIT,\n"
        "                                           VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL);\n"
        "            // NACHO_ALFA13 identity_fuse: no flush here; the\n"
        "            // emit SubmitBarriers below covers every pending\n"
        "            // barrier before the copy is recorded.\n"
        "            VkImageCopy nacho_copy_region{};\n",
        "NACHO_ALFA13 identity_fuse",
    )
    # Scan late de vfetch: se o early (alfa8) rodou e nao viu
    # fetch invalido, o late so redescobre tudo em sync. Pular
    # o scan inteiro; fetch invalido continua reportado pelo
    # caminho late (early marca sujo e nao pula).
    replace_once(
        cp,
        "  if (REXCVAR_GET(nacho_alfa8_vertex_first)) {\n"
        "    std::array<std::pair<uint32_t, uint32_t>, 96> nacho_early_ranges;\n",
        "  bool nacho_early_vfetch_clean = false;  // NACHO_ALFA13\n"
        "  if (REXCVAR_GET(nacho_alfa8_vertex_first)) {\n"
        "    nacho_early_vfetch_clean = true;  // NACHO_ALFA13\n"
        "    std::array<std::pair<uint32_t, uint32_t>, 96> nacho_early_ranges;\n",
        "nacho_early_vfetch_clean = false;",
    )
    replace_once(
        cp,
        "          continue;  // Later block reports/fails as before.\n",
        "          nacho_early_vfetch_clean = false;  // NACHO_ALFA13\n"
        "          continue;  // Later block reports/fails as before.\n",
        "nacho_early_vfetch_clean = false;  // NACHO_ALFA13\n          continue;",
    )
    replace_once(
        cp,
        "  std::array<std::pair<uint32_t, uint32_t>, 96> nacho_vfetch_ranges;\n"
        "  std::array<std::array<uint32_t, 3>, 96> nacho_vfetch_pending;\n"
        "  size_t nacho_vfetch_range_count = 0;\n"
        "  const Shader::ConstantRegisterMap& constant_map_vertex = vertex_shader->constant_register_map();\n"
        "  for (uint32_t i = 0; i < rex::countof(constant_map_vertex.vertex_fetch_bitmap); ++i) {\n",
        "  std::array<std::pair<uint32_t, uint32_t>, 96> nacho_vfetch_ranges;\n"
        "  std::array<std::array<uint32_t, 3>, 96> nacho_vfetch_pending;\n"
        "  size_t nacho_vfetch_range_count = 0;\n"
        "  const Shader::ConstantRegisterMap& constant_map_vertex = vertex_shader->constant_register_map();\n"
        "  // NACHO_ALFA13: early scan already synced every fetch and\n"
        "  // saw no invalid constant; the late scan is a no-op.\n"
        "  for (uint32_t i = 0;\n"
        "       !nacho_early_vfetch_clean &&\n"
        "       i < rex::countof(constant_map_vertex.vertex_fetch_bitmap); ++i) {\n",
        "!nacho_early_vfetch_clean &&",
    )



def patch_beta1(sdk: pathlib.Path) -> None:
    """Beta1 GPU/instrumentacao (sobre a alfa13 provada).

    P1: resolve com espelho pulado e sem copia direta (fb_no_tex)
    ainda bindava o pipeline do espelho, empurrava constantes e
    chamava SubmitBarriers(true), fechando o pass a toa
    (~1.421/s na cutscene). Agora bind/push somem sempre que o
    espelho e pulado, e o flush so acontece se houver barrier
    pendente ou copia direta pra emitir. Contadores
    resolve_skip_noflush/resolve_pass_was_open provam no log.
    P2: skip de espelho generalizado pra depth/demais fb_* com
    overlap zero e destino ja visto (mesmas garantias/poison da
    alfa13; scaled/readback continuam fora), toggle
    nacho_beta1_skip_mirror_general. Varredura O(N) de overlap
    trocada por indice de paginas 4 KB mantido em
    create/evict/clear (toggle nacho_beta1_overlap_page_index
    volta pra varredura). Chave de destino visto vira hash com
    formato/depth (a antiga colidia entre variantes).
    P3: RequestRanges com array na stack (heap so acima de 128
    ranges), sem sort quando 1 range ou ja ordenado, early-out
    "tudo valido" sob o mesmo global lock (EnsureHostGpuMemory
    continua antes, semantica igual), toggle
    nacho_beta1_reqranges_fast.
    Instrumentacao: sub-timers de CPU reqranges/overlap/
    transfer/texload/resolve (stage_*_ms_s; resolve contem
    overlap, reqranges conta onde for chamado) e elegibilidade
    da fusao transfer->pass guest (fuse_eligible/already/
    block_fb/block_pass/block_barrier; so mede, fusao nao
    implementada). guest_begins/transfer_begins ja existiam
    (alfa8) e ficam.
    Audio/ADPF fora deste arquivo: ADPF vive no GameActivity
    (Java) e o callback SDL em src/audio/sdl do SDK, sem patch
    nosso -- nao mexidos aqui.
    """
    cp = sdk / "src/graphics/vulkan/command_processor.cpp"
    cp_h = sdk / "include/rex/graphics/vulkan/command_processor.h"
    rtc = sdk / "src/graphics/vulkan/render_target_cache.cpp"
    cache_h = sdk / "include/rex/graphics/pipeline/texture/cache.h"
    cache_cpp = sdk / "src/graphics/pipeline/texture/cache.cpp"
    shared_cpp = sdk / "src/graphics/shared_memory.cpp"

    # --- contadores beta1 (definidos no command_processor) ---
    beta1_counters = [
        "nacho_stat_resolve_skip_noflush",
        "nacho_stat_resolve_pass_was_open",
        "nacho_stat_skip_mirror_general",
        "nacho_stat_overlap_queries",
        "nacho_stat_overlap_rebuilds",
        "nacho_stat_reqranges_fast_hit",
        "nacho_stat_reqranges_fast_miss",
        "nacho_stage_reqranges_ns",
        "nacho_stage_overlap_ns",
        "nacho_stage_transfer_ns",
        "nacho_stage_texload_ns",
        "nacho_stage_resolve_ns",
        "nacho_stat_fuse_eligible",
        "nacho_stat_fuse_already",
        "nacho_stat_fuse_block_fb",
        "nacho_stat_fuse_block_pass",
        "nacho_stat_fuse_block_barrier",
    ]
    replace_once(
        cp,
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_poison_read_vfetch{0};  // NACHO_ALFA13\n",
        'extern "C" __attribute__((visibility("default")))\n'
        "std::atomic<unsigned long long> nacho_stat_poison_read_vfetch{0};  // NACHO_ALFA13\n"
        "// NACHO_BETA1: P1 no-flush, P2 general skip + overlap\n"
        "// index, P3 RequestRanges fast-path, stage sub-timers and\n"
        "// transfer->guest pass fusion eligibility (measure only).\n"
        + "".join(
            'extern "C" __attribute__((visibility("default")))\n'
            f"std::atomic<unsigned long long> {name}{{0}};  // NACHO_BETA1\n"
            for name in beta1_counters
        ),
        "nacho_stat_fuse_block_barrier{0}",
    )

    # --- estado de elegibilidade da fusao transfer->guest ---
    # Repair a tree where the alfa8 decl move duplicated the
    # render-area definition (beta1 state after it broke the
    # verbatim decl match before the guard above existed).
    _cp_text = cp.read_text()
    _decl = (
        "// NACHO_ALFA8: render area of the currently open pass (guest\n"
        "// passes open full-framebuffer; transfer passes may open a\n"
        "// bbox). Single command processor thread writes this.\n"
        "static VkRect2D nacho_current_render_area = {{0, 0}, {0, 0}};\n"
        "static const void* nacho_current_render_area_fb = nullptr;\n"
        "\n"
    )
    while _cp_text.count("static VkRect2D nacho_current_render_area") > 1:
        _cp_text = _cp_text.replace(_decl, "", 1)
        cp.write_text(_cp_text)
        print(f"patched: {cp} (beta1 render area dedupe)")
    replace_once(
        cp,
        "static VkRect2D nacho_current_render_area = {{0, 0}, {0, 0}};\n"
        "static const void* nacho_current_render_area_fb = nullptr;\n",
        "static VkRect2D nacho_current_render_area = {{0, 0}, {0, 0}};\n"
        "static const void* nacho_current_render_area_fb = nullptr;\n"
        "// NACHO_BETA1: last actual pass begin (1 = transfer,\n"
        "// 2 = guest) and what happened since a transfer begin, to\n"
        "// classify whether the next guest pass could have fused\n"
        "// with the transfer pass. Measurement only.\n"
        "static int nacho_fuse_last_begin = 0;\n"
        "static const void* nacho_fuse_transfer_fb = nullptr;\n"
        "static VkRenderPass nacho_fuse_transfer_pass = VK_NULL_HANDLE;\n"
        "static bool nacho_fuse_barrier_since = false;\n"
        "static bool nacho_fuse_ended_since = false;\n",
        "nacho_fuse_ended_since = false;",
    )
    # barrier emitida depois do transfer begin = bloqueador
    replace_once(
        cp,
        "  EndRenderPass();\n"
        "  // NACHO_ALFA7: coalesce consecutive barrier groups that touch\n",
        "  EndRenderPass();\n"
        "  // NACHO_BETA1: barriers flushed after a transfer begin\n"
        "  // would have forced the pass break anyway.\n"
        "  if (nacho_fuse_last_begin == 1) {\n"
        "    nacho_fuse_barrier_since = true;\n"
        "  }\n"
        "  // NACHO_ALFA7: coalesce consecutive barrier groups that touch\n",
        "nacho_fuse_barrier_since = true;",
    )
    # EndRenderPass entre transfer e guest = bloqueador
    replace_once(
        cp,
        "void VulkanCommandProcessor::EndRenderPass() {\n"
        "  assert_true(submission_open_);\n"
        "  if (!in_render_pass_) {\n"
        "    return;\n"
        "  }\n",
        "void VulkanCommandProcessor::EndRenderPass() {\n"
        "  assert_true(submission_open_);\n"
        "  if (!in_render_pass_) {\n"
        "    return;\n"
        "  }\n"
        "  // NACHO_BETA1: pass closed between transfer and guest.\n"
        "  if (nacho_fuse_last_begin == 1) {\n"
        "    nacho_fuse_ended_since = true;\n"
        "  }\n",
        "nacho_fuse_ended_since = true;",
    )
    # guest enter: classifica o par transfer->guest na entrada
    replace_once(
        cp,
        "void VulkanCommandProcessor::SubmitBarriersAndEnterRenderTargetCacheRenderPass(\n"
        "    VkRenderPass render_pass, const VulkanRenderTargetCache::Framebuffer* framebuffer) {\n"
        "  SubmitBarriers(false);\n",
        "void VulkanCommandProcessor::SubmitBarriersAndEnterRenderTargetCacheRenderPass(\n"
        "    VkRenderPass render_pass, const VulkanRenderTargetCache::Framebuffer* framebuffer) {\n"
        "  // NACHO_BETA1: classify transfer->guest fusion eligibility\n"
        "  // before SubmitBarriers can end the transfer pass.\n"
        "  if (nacho_fuse_last_begin == 1) {\n"
        "    const bool nacho_fuse_dynamic =\n"
        "        REXCVAR_GET(vulkan_dynamic_rendering) &&\n"
        "        GetVulkanDevice()->properties().dynamicRendering;\n"
        "    const bool nacho_fuse_reuse =\n"
        "        in_render_pass_ && current_framebuffer_ == framebuffer &&\n"
        "        (nacho_fuse_dynamic ? current_render_pass_ == VK_NULL_HANDLE\n"
        "                            : current_render_pass_ == render_pass) &&\n"
        "        nacho_current_render_area_fb == framebuffer &&\n"
        "        nacho_current_render_area.offset.x == 0 &&\n"
        "        nacho_current_render_area.offset.y == 0 &&\n"
        "        nacho_current_render_area.extent.width ==\n"
        "            framebuffer->host_extent.width &&\n"
        "        nacho_current_render_area.extent.height ==\n"
        "            framebuffer->host_extent.height;\n"
        "    std::atomic<unsigned long long>* nacho_fuse_counter = nullptr;\n"
        "    if (nacho_fuse_reuse) {\n"
        "      nacho_fuse_counter = &nacho_stat_fuse_already;\n"
        "    } else if (nacho_fuse_transfer_fb != framebuffer) {\n"
        "      nacho_fuse_counter = &nacho_stat_fuse_block_fb;\n"
        "    } else if (nacho_fuse_barrier_since || nacho_fuse_ended_since ||\n"
        "               NachoHasPendingBarriers()) {\n"
        "      nacho_fuse_counter = &nacho_stat_fuse_block_barrier;\n"
        "    } else if (!nacho_fuse_dynamic &&\n"
        "               nacho_fuse_transfer_pass != render_pass) {\n"
        "      nacho_fuse_counter = &nacho_stat_fuse_block_pass;\n"
        "    } else {\n"
        "      nacho_fuse_counter = &nacho_stat_fuse_eligible;\n"
        "    }\n"
        "    nacho_fuse_counter->fetch_add(1, std::memory_order_relaxed);\n"
        "    nacho_fuse_last_begin = 0;\n"
        "  }\n"
        "  SubmitBarriers(false);\n",
        "nacho_fuse_counter = &nacho_stat_fuse_eligible;",
    )
    replace_once(
        cp,
        "  nacho_stat_guest_begins.fetch_add(1, std::memory_order_relaxed);  // NACHO_ALFA8\n",
        "  nacho_stat_guest_begins.fetch_add(1, std::memory_order_relaxed);  // NACHO_ALFA8\n"
        "  nacho_fuse_last_begin = 2;  // NACHO_BETA1\n",
        "nacho_fuse_last_begin = 2;",
    )
    # transfer enter reusing the guest pass = ja fundido
    replace_once(
        cp,
        "  if (nacho_area_contains) {\n"
        "    if (use_dynamic_rendering) {\n"
        "      if (in_render_pass_ && current_framebuffer_ == framebuffer &&\n"
        "          current_render_pass_ == VK_NULL_HANDLE) {\n"
        "        return;\n"
        "      }\n"
        "    } else {\n"
        "      if (current_render_pass_ == render_pass && current_framebuffer_ == framebuffer) {\n"
        "        return;\n"
        "      }\n"
        "    }\n"
        "  }\n",
        "  if (nacho_area_contains) {\n"
        "    const bool nacho_transfer_reuse =\n"
        "        in_render_pass_ && current_framebuffer_ == framebuffer &&\n"
        "        (use_dynamic_rendering\n"
        "             ? current_render_pass_ == VK_NULL_HANDLE\n"
        "             : current_render_pass_ == render_pass);\n"
        "    if (nacho_transfer_reuse) {\n"
        "      // NACHO_BETA1: transfer draws already run inside the\n"
        "      // open pass; count once per guest->transfer pair.\n"
        "      if (nacho_fuse_last_begin == 2) {\n"
        "        nacho_stat_fuse_already.fetch_add(1, std::memory_order_relaxed);\n"
        "        nacho_fuse_last_begin = 0;\n"
        "      }\n"
        "      return;\n"
        "    }\n"
        "  }\n",
        "nacho_transfer_reuse =",
    )
    replace_once(
        cp,
        "  nacho_stat_transfer_begins.fetch_add(1, std::memory_order_relaxed);  // NACHO_ALFA8\n",
        "  nacho_stat_transfer_begins.fetch_add(1, std::memory_order_relaxed);  // NACHO_ALFA8\n"
        "  // NACHO_BETA1: remember the transfer pass for the next\n"
        "  // guest enter classification.\n"
        "  nacho_fuse_last_begin = 1;\n"
        "  nacho_fuse_transfer_fb = framebuffer;\n"
        "  nacho_fuse_transfer_pass = render_pass;\n"
        "  nacho_fuse_barrier_since = false;\n"
        "  nacho_fuse_ended_since = false;\n",
        "nacho_fuse_transfer_fb = framebuffer;",
    )
    # accessors pro P1
    replace_once(
        cp_h,
        "  void BindExternalComputePipeline(VkPipeline pipeline);\n",
        "  void BindExternalComputePipeline(VkPipeline pipeline);\n"
        "  // NACHO_BETA1: inputs for the resolve mirror-skip no-flush\n"
        "  // decision (skip the pass-closing SubmitBarriers(true)\n"
        "  // only when nothing is queued to flush).\n"
        "  bool NachoInRenderPass() const { return in_render_pass_; }\n"
        "  bool NachoHasPendingBarriers() const {\n"
        "    return !pending_barriers_buffer_memory_barriers_.empty() ||\n"
        "           !pending_barriers_image_memory_barriers_.empty();\n"
        "  }\n",
        "NachoHasPendingBarriers() const",
    )

    # --- RTC: includes, toggles, externs, timer ---
    replace_once(
        rtc,
        "#include <algorithm>\n#include <array>\n",
        "#include <algorithm>\n#include <array>\n"
        "#include <atomic>  // NACHO_BETA1\n"
        "#include <chrono>  // NACHO_BETA1\n",
        "#include <chrono>  // NACHO_BETA1",
    )
    replace_once(
        rtc,
        "REXCVAR_DEFINE_BOOL(nacho_alfa13_skip_mirror_notex, true, \"GPU/Vulkan\",\n"
        "                    \"Skip resolve mirror for seen destinations no \"\n"
        "                    \"texture range overlaps\")\n"
        "    .lifecycle(rex::cvar::Lifecycle::kHotReload);\n",
        "REXCVAR_DEFINE_BOOL(nacho_alfa13_skip_mirror_notex, true, \"GPU/Vulkan\",\n"
        "                    \"Skip resolve mirror for seen destinations no \"\n"
        "                    \"texture range overlaps\")\n"
        "    .lifecycle(rex::cvar::Lifecycle::kHotReload);\n"
        "// NACHO_BETA1: P1 no-flush + P2 generalized mirror skip.\n"
        "REXCVAR_DEFINE_BOOL(nacho_beta1_skip_noflush, true, \"GPU/Vulkan\",\n"
        "                    \"Do not close the render pass for a resolve \"\n"
        "                    \"whose mirror was skipped and which emitted \"\n"
        "                    \"no direct copy or pending barrier\")\n"
        "    .lifecycle(rex::cvar::Lifecycle::kHotReload);\n"
        "REXCVAR_DEFINE_BOOL(nacho_beta1_skip_mirror_general, true, \"GPU/Vulkan\",\n"
        "                    \"Skip resolve mirror for any seen destination \"\n"
        "                    \"(depth and other fallback classes) that no \"\n"
        "                    \"texture range overlaps\")\n"
        "    .lifecycle(rex::cvar::Lifecycle::kHotReload);\n",
        "nacho_beta1_skip_mirror_general, true",
    )
    replace_once(
        rtc,
        'extern "C" std::atomic<unsigned long long> nacho_stat_skip_mirror_reject;  // NACHO_ALFA13\n',
        'extern "C" std::atomic<unsigned long long> nacho_stat_skip_mirror_reject;  // NACHO_ALFA13\n'
        'extern "C" std::atomic<unsigned long long> nacho_stat_resolve_skip_noflush;  // NACHO_BETA1\n'
        'extern "C" std::atomic<unsigned long long> nacho_stat_resolve_pass_was_open;  // NACHO_BETA1\n'
        'extern "C" std::atomic<unsigned long long> nacho_stat_skip_mirror_general;  // NACHO_BETA1\n'
        'extern "C" std::atomic<unsigned long long> nacho_stage_transfer_ns;  // NACHO_BETA1\n'
        'extern "C" std::atomic<unsigned long long> nacho_stage_resolve_ns;  // NACHO_BETA1\n'
        "namespace {\n"
        "// NACHO_BETA1: CPU sub-timer for one pipeline stage.\n"
        "struct NachoBeta1StageTimer {\n"
        "  std::atomic<unsigned long long>* total;\n"
        "  std::chrono::steady_clock::time_point start;\n"
        "  explicit NachoBeta1StageTimer(std::atomic<unsigned long long>* t)\n"
        "      : total(t), start(std::chrono::steady_clock::now()) {}\n"
        "  ~NachoBeta1StageTimer() {\n"
        "    total->fetch_add(\n"
        "        uint64_t(std::chrono::duration_cast<std::chrono::nanoseconds>(\n"
        "                     std::chrono::steady_clock::now() - start)\n"
        "                     .count()),\n"
        "        std::memory_order_relaxed);\n"
        "  }\n"
        "};\n"
        "}  // namespace\n",
        "struct NachoBeta1StageTimer {",
    )
    # timers de resolve/transfer
    replace_once(
        rtc,
        "                                      uint32_t& written_address_out, uint32_t& written_length_out) {\n"
        "  written_address_out = 0;\n"
        "  written_length_out = 0;\n",
        "                                      uint32_t& written_address_out, uint32_t& written_length_out) {\n"
        "  NachoBeta1StageTimer nacho_resolve_timer(&nacho_stage_resolve_ns);\n"
        "  written_address_out = 0;\n"
        "  written_length_out = 0;\n",
        "nacho_resolve_timer(&nacho_stage_resolve_ns)",
    )
    replace_once(
        rtc,
        "    const Transfer::Rectangle* resolve_clear_rectangle) {\n"
        "  assert_true(GetPath() == Path::kHostRenderTargets);\n",
        "    const Transfer::Rectangle* resolve_clear_rectangle) {\n"
        "  NachoBeta1StageTimer nacho_transfer_timer(&nacho_stage_transfer_ns);\n"
        "  assert_true(GetPath() == Path::kHostRenderTargets);\n",
        "nacho_transfer_timer(&nacho_stage_transfer_ns)",
    )
    # chave de destino visto pra todo resolve (hash c/ formato/depth)
    replace_once(
        rtc,
        "        const uint32_t nacho_dest_format =\n"
        "            uint32_t(resolve_info.copy_dest_info.copy_dest_format);\n",
        "        const uint32_t nacho_dest_format =\n"
        "            uint32_t(resolve_info.copy_dest_info.copy_dest_format);\n"
        "        // NACHO_BETA1: seen-destination key for every resolve\n"
        "        // class (depth/fallbacks included), hashed with format\n"
        "        // and depth so variants sharing base/pitch/rect do not\n"
        "        // inherit each other's first-mirror pass.\n"
        "        {\n"
        "          uint64_t nacho_key = uint64_t(nacho_dest_base_phys) +\n"
        "                               0x9E3779B97F4A7C15ull;\n"
        "          auto nacho_key_mix = [&nacho_key](uint64_t value) {\n"
        "            nacho_key ^= value + 0x9E3779B97F4A7C15ull +\n"
        "                         (nacho_key << 6) + (nacho_key >> 2);\n"
        "          };\n"
        "          nacho_key_mix(nacho_dest_pitch.copy_dest_pitch);\n"
        "          nacho_key_mix(nacho_dest_pitch.copy_dest_height);\n"
        "          nacho_key_mix(nacho_rect_width);\n"
        "          nacho_key_mix(nacho_rect_height);\n"
        "          nacho_key_mix(nacho_dest_format);\n"
        "          nacho_key_mix(nacho_is_depth ? 1 : 0);\n"
        "          nacho_notex_key = nacho_key;\n"
        "        }\n",
        "nacho_key_mix(nacho_is_depth ? 1 : 0);",
    )
    replace_once(
        rtc,
        "            nacho_notex_key =\n"
        "                (uint64_t(nacho_dest_base_phys) << 32) |\n"
        "                (uint64_t(nacho_dest_pitch.copy_dest_pitch) << 16) |\n"
        "                (uint64_t(nacho_rect_width) << 8) | nacho_rect_height;\n",
        "            // NACHO_BETA1: nacho_notex_key already hashed above\n"
        "            // for every resolve class.\n",
        "nacho_notex_key already hashed above",
    )
    # P2: decisao generalizada (gate sem dtex_ok/fb_no_tex)
    replace_once(
        rtc,
        "      if (GetPath() == Path::kHostRenderTargets && !draw_resolution_scaled &&\n"
        "          !REXCVAR_QUERY(bool, vulkan_readback_resolve) &&\n"
        "          (nacho_dtex_ok || nacho_fb_no_tex)) {\n",
        "      // NACHO_BETA1: generalized to depth and every fallback\n"
        "      // class; the overlap==0 + seen-destination + poison\n"
        "      // guarantees below are the alfa13 ones. Scaled resolve\n"
        "      // and resolve readback stay excluded.\n"
        "      if (GetPath() == Path::kHostRenderTargets && !draw_resolution_scaled &&\n"
        "          !REXCVAR_QUERY(bool, vulkan_readback_resolve)) {\n",
        "generalized to depth and every fallback",
    )
    replace_once(
        rtc,
        "        } else if (nacho_fb_no_tex &&\n"
        "                   REXCVAR_GET(nacho_alfa13_skip_mirror_notex)) {\n"
        "          const uint32_t nacho_overlaps =\n"
        "              texture_cache.NachoResolveOverlapRanges(\n"
        "                  nacho_extent_start, nacho_extent_length, nullptr, nullptr);\n"
        "          static std::unordered_set<uint64_t> nacho_notex_seen;\n"
        "          if (nacho_overlaps == 0 &&\n"
        "              nacho_notex_seen.count(nacho_notex_key)) {\n"
        "            nacho_skip_mirror = true;\n"
        "            nacho_stat_skip_mirror_notex.fetch_add(\n"
        "                1, std::memory_order_relaxed);\n"
        "          } else {\n",
        "        } else if (nacho_fb_no_tex\n"
        "                       ? REXCVAR_GET(nacho_alfa13_skip_mirror_notex)\n"
        "                       : REXCVAR_GET(nacho_beta1_skip_mirror_general)) {\n"
        "          const uint32_t nacho_overlaps =\n"
        "              texture_cache.NachoResolveOverlapRanges(\n"
        "                  nacho_extent_start, nacho_extent_length, nullptr, nullptr);\n"
        "          static std::unordered_set<uint64_t> nacho_notex_seen;\n"
        "          if (nacho_overlaps == 0 &&\n"
        "              nacho_notex_seen.count(nacho_notex_key)) {\n"
        "            nacho_skip_mirror = true;\n"
        "            (nacho_fb_no_tex ? nacho_stat_skip_mirror_notex\n"
        "                             : nacho_stat_skip_mirror_general)\n"
        "                .fetch_add(1, std::memory_order_relaxed);\n"
        "          } else {\n",
        "nacho_stat_skip_mirror_general)\n                .fetch_add",
    )
    # P1: bind/push do espelho somem quando skip
    replace_once(
        rtc,
        "          command_processor_.BindExternalComputePipeline(\n"
        "              resolve_copy_pipelines_[size_t(copy_shader)]);\n"
        "          VkDescriptorSet descriptor_sets[kResolveCopyDescriptorSetCount] = {};\n"
        "          descriptor_sets[kResolveCopyDescriptorSetEdram] = edram_storage_buffer_descriptor_set_;\n"
        "          descriptor_sets[kResolveCopyDescriptorSetDest] = descriptor_set_dest;\n"
        "          if (!nacho_skip_mirror) {  // NACHO_ALFA13\n"
        "            command_buffer.CmdVkBindDescriptorSets(\n"
        "                VK_PIPELINE_BIND_POINT_COMPUTE, resolve_copy_pipeline_layout_, 0,\n"
        "                uint32_t(rex::countof(descriptor_sets)), descriptor_sets, 0, nullptr);\n"
        "          }\n"
        "          if (draw_resolution_scaled) {\n"
        "            command_buffer.CmdVkPushConstants(\n"
        "                resolve_copy_pipeline_layout_, VK_SHADER_STAGE_COMPUTE_BIT, 0,\n"
        "                sizeof(copy_shader_constants.dest_relative), &copy_shader_constants.dest_relative);\n"
        "          } else {\n"
        "            // TODO(Triang3l): Proper dest_base in case of one 512 MB shared\n"
        "            // memory binding, or multiple shared memory bindings in case of\n"
        "            // splitting due to maxStorageBufferRange overflow.\n"
        "            copy_shader_constants.dest_base -=\n"
        "                uint32_t(write_descriptor_set_dest_buffer_info.offset);\n"
        "            command_buffer.CmdVkPushConstants(\n"
        "                resolve_copy_pipeline_layout_, VK_SHADER_STAGE_COMPUTE_BIT, 0,\n"
        "                sizeof(copy_shader_constants), &copy_shader_constants);\n"
        "          }\n",
        "          // NACHO_BETA1 P1: a skipped mirror binds nothing and\n"
        "          // pushes no constants; the direct copy (if any) binds\n"
        "          // its own state below.\n"
        "          if (!nacho_skip_mirror) {\n"
        "            command_processor_.BindExternalComputePipeline(\n"
        "                resolve_copy_pipelines_[size_t(copy_shader)]);\n"
        "          }\n"
        "          VkDescriptorSet descriptor_sets[kResolveCopyDescriptorSetCount] = {};\n"
        "          descriptor_sets[kResolveCopyDescriptorSetEdram] = edram_storage_buffer_descriptor_set_;\n"
        "          descriptor_sets[kResolveCopyDescriptorSetDest] = descriptor_set_dest;\n"
        "          if (!nacho_skip_mirror) {  // NACHO_ALFA13\n"
        "            command_buffer.CmdVkBindDescriptorSets(\n"
        "                VK_PIPELINE_BIND_POINT_COMPUTE, resolve_copy_pipeline_layout_, 0,\n"
        "                uint32_t(rex::countof(descriptor_sets)), descriptor_sets, 0, nullptr);\n"
        "            if (draw_resolution_scaled) {\n"
        "              command_buffer.CmdVkPushConstants(\n"
        "                  resolve_copy_pipeline_layout_, VK_SHADER_STAGE_COMPUTE_BIT, 0,\n"
        "                  sizeof(copy_shader_constants.dest_relative), &copy_shader_constants.dest_relative);\n"
        "            } else {\n"
        "              // TODO(Triang3l): Proper dest_base in case of one 512 MB shared\n"
        "              // memory binding, or multiple shared memory bindings in case of\n"
        "              // splitting due to maxStorageBufferRange overflow.\n"
        "              copy_shader_constants.dest_base -=\n"
        "                  uint32_t(write_descriptor_set_dest_buffer_info.offset);\n"
        "              command_buffer.CmdVkPushConstants(\n"
        "                  resolve_copy_pipeline_layout_, VK_SHADER_STAGE_COMPUTE_BIT, 0,\n"
        "                  sizeof(copy_shader_constants), &copy_shader_constants);\n"
        "            }\n"
        "          }\n",
        "NACHO_BETA1 P1: a skipped mirror binds nothing",
    )
    # P1: flush so quando ha o que emitir
    replace_once(
        rtc,
        "          command_processor_.SubmitBarriers(true);\n"
        "          if (nacho_dtex_kind == 1) {\n",
        "          // NACHO_BETA1 P1: skipped mirror + no direct copy +\n"
        "          // no pending barrier = nothing to flush; closing the\n"
        "          // pass here only forced an EndRenderPass/re-begin.\n"
        "          if (nacho_skip_mirror && nacho_dtex_kind == 0 &&\n"
        "              command_processor_.NachoInRenderPass()) {\n"
        "            nacho_stat_resolve_pass_was_open.fetch_add(\n"
        "                1, std::memory_order_relaxed);\n"
        "          }\n"
        "          const bool nacho_skip_noflush =\n"
        "              nacho_skip_mirror && nacho_dtex_kind == 0 &&\n"
        "              REXCVAR_GET(nacho_beta1_skip_noflush) &&\n"
        "              !command_processor_.NachoHasPendingBarriers();\n"
        "          if (nacho_skip_noflush) {\n"
        "            nacho_stat_resolve_skip_noflush.fetch_add(\n"
        "                1, std::memory_order_relaxed);\n"
        "          } else {\n"
        "            command_processor_.SubmitBarriers(true);\n"
        "          }\n"
        "          if (nacho_dtex_kind == 1) {\n",
        "nacho_skip_noflush =",
    )

    # --- TextureCache: indice de paginas do overlap ---
    replace_once(
        cache_h,
        "  std::unordered_map<uint32_t, std::vector<Texture*>> nacho_textures_by_base_page_;\n",
        "  std::unordered_map<uint32_t, std::vector<Texture*>> nacho_textures_by_base_page_;\n"
        "  // NACHO_BETA1: page index over texture base/mip guest\n"
        "  // ranges for the resolve mirror-skip overlap query\n"
        "  // (was an O(N) scan of textures_ per resolve). Entries\n"
        "  // are inserted on create, marked dead on evict (never\n"
        "  // dereferenced after that; the pointer is only compared\n"
        "  // against the exempt texture) and compacted by a rebuild\n"
        "  // from textures_ when dead entries dominate.\n"
        "  struct NachoOverlapEntry {\n"
        "    Texture* texture = nullptr;\n"
        "    uint64_t base = 0;\n"
        "    uint32_t size = 0;\n"
        "    uint32_t stamp = 0;\n"
        "    uint8_t level = 0;\n"
        "    bool dead = false;\n"
        "  };\n"
        "  std::vector<std::vector<NachoOverlapEntry*>> nacho_overlap_pages_;\n"
        "  std::vector<std::unique_ptr<NachoOverlapEntry>> nacho_overlap_entries_;\n"
        "  std::unordered_map<Texture*, std::vector<NachoOverlapEntry*>>\n"
        "      nacho_overlap_by_texture_;\n"
        "  uint32_t nacho_overlap_stamp_ = 0;\n"
        "  uint32_t nacho_overlap_dead_ = 0;\n"
        "  void NachoOverlapIndexInsert(Texture* texture);\n"
        "  void NachoOverlapIndexRemove(Texture* texture);\n"
        "  void NachoOverlapIndexClear();\n"
        "  void NachoOverlapIndexRebuild();\n",
        "struct NachoOverlapEntry {",
    )
    replace_once(
        cache_cpp,
        "#include <algorithm>\n#include <cstdint>\n#include <utility>\n",
        "#include <algorithm>\n#include <atomic>  // NACHO_BETA1\n"
        "#include <chrono>  // NACHO_BETA1\n#include <cstdint>\n#include <utility>\n",
        "#include <chrono>  // NACHO_BETA1",
    )
    replace_once(
        cache_cpp,
        "REXCVAR_DEFINE_BOOL(gpu_3d_to_2d_texture, true, \"GPU\",\n"
        "                    \"Sample problematic 3D textures through 2D-compatible wrappers\")\n"
        "    .lifecycle(rex::cvar::Lifecycle::kHotReload);\n",
        "REXCVAR_DEFINE_BOOL(gpu_3d_to_2d_texture, true, \"GPU\",\n"
        "                    \"Sample problematic 3D textures through 2D-compatible wrappers\")\n"
        "    .lifecycle(rex::cvar::Lifecycle::kHotReload);\n"
        "// NACHO_BETA1: page index for the mirror-skip overlap query\n"
        "// (off = alfa13 O(N) scan, same answers).\n"
        "REXCVAR_DEFINE_BOOL(nacho_beta1_overlap_page_index, true, \"GPU/Vulkan\",\n"
        "                    \"Answer resolve overlap queries from a 4 KB \"\n"
        "                    \"page index instead of scanning all textures\")\n"
        "    .lifecycle(rex::cvar::Lifecycle::kHotReload);\n",
        "nacho_beta1_overlap_page_index, true",
    )
    # externs + timer + indice (substitui a varredura alfa13)
    replace_once(
        cache_cpp,
        'extern "C" std::atomic<unsigned long long> nacho_stat_poison_read_tex;  // NACHO_ALFA13\n'
        'extern "C" std::atomic<unsigned long long> nacho_stat_poison_read_vfetch;  // NACHO_ALFA13\n',
        'extern "C" std::atomic<unsigned long long> nacho_stat_poison_read_tex;  // NACHO_ALFA13\n'
        'extern "C" std::atomic<unsigned long long> nacho_stat_poison_read_vfetch;  // NACHO_ALFA13\n'
        'extern "C" std::atomic<unsigned long long> nacho_stat_overlap_queries;  // NACHO_BETA1\n'
        'extern "C" std::atomic<unsigned long long> nacho_stat_overlap_rebuilds;  // NACHO_BETA1\n'
        'extern "C" std::atomic<unsigned long long> nacho_stage_overlap_ns;  // NACHO_BETA1\n'
        'extern "C" std::atomic<unsigned long long> nacho_stage_texload_ns;  // NACHO_BETA1\n'
        "namespace {\n"
        "// NACHO_BETA1: CPU sub-timer for one pipeline stage.\n"
        "struct NachoBeta1StageTimer {\n"
        "  std::atomic<unsigned long long>* total;\n"
        "  std::chrono::steady_clock::time_point start;\n"
        "  explicit NachoBeta1StageTimer(std::atomic<unsigned long long>* t)\n"
        "      : total(t), start(std::chrono::steady_clock::now()) {}\n"
        "  ~NachoBeta1StageTimer() {\n"
        "    total->fetch_add(\n"
        "        uint64_t(std::chrono::duration_cast<std::chrono::nanoseconds>(\n"
        "                     std::chrono::steady_clock::now() - start)\n"
        "                     .count()),\n"
        "        std::memory_order_relaxed);\n"
        "  }\n"
        "};\n"
        "}  // namespace\n",
        "nacho_stage_texload_ns;  // NACHO_BETA1",
    )
    old_overlap = (
        "uint32_t TextureCache::NachoCountTextureRangeOverlaps(\n"
        "    uint32_t start, uint32_t length, Texture* exempt,\n"
        "    bool* exempt_base_only_out) {\n"
        "  if (exempt_base_only_out) {\n"
        "    *exempt_base_only_out = false;\n"
        "  }\n"
        "  const uint64_t range_start = start & 0x1FFFFFFF;\n"
        "  const uint64_t range_end = range_start + length;\n"
        "  uint32_t count = 0;\n"
        "  bool only_exempt_base = false;\n"
        "  for (auto& nacho_pair : textures_) {\n"
        "    Texture* texture = nacho_pair.second.get();\n"
        "    const TextureKey& key = texture->key();\n"
        "    const uint64_t bases[2] = {uint64_t(key.base_page) << 12,\n"
        "                               uint64_t(key.mip_page) << 12};\n"
        "    const uint32_t sizes[2] = {texture->GetGuestBaseSize(),\n"
        "                               texture->GetGuestMipsSize()};\n"
        "    for (int i = 0; i < 2; ++i) {\n"
        "      if (!sizes[i] || !bases[i]) {\n"
        "        continue;\n"
        "      }\n"
        "      if (bases[i] < range_end && range_start < bases[i] + sizes[i]) {\n"
        "        ++count;\n"
        "        only_exempt_base = (texture == exempt && i == 0);\n"
        "      }\n"
        "    }\n"
        "  }\n"
        "  if (exempt_base_only_out) {\n"
        "    *exempt_base_only_out = (count == 1 && only_exempt_base);\n"
        "  }\n"
        "  return count;\n"
        "}\n"
    )
    new_overlap = r'''// NACHO_BETA1: overlap page index maintenance. Same range
// semantics as the alfa13 scan: base and mips counted
// separately, zero base/size ranges ignored.
void TextureCache::NachoOverlapIndexInsert(Texture* texture) {
  if (nacho_overlap_pages_.empty()) {
    nacho_overlap_pages_.resize(131072);
  }
  const TextureKey& key = texture->key();
  const uint64_t bases[2] = {uint64_t(key.base_page) << 12,
                             uint64_t(key.mip_page) << 12};
  const uint32_t sizes[2] = {texture->GetGuestBaseSize(),
                             texture->GetGuestMipsSize()};
  for (int i = 0; i < 2; ++i) {
    if (!sizes[i] || !bases[i]) {
      continue;
    }
    auto entry = std::make_unique<NachoOverlapEntry>();
    entry->texture = texture;
    entry->base = bases[i];
    entry->size = sizes[i];
    entry->level = uint8_t(i);
    NachoOverlapEntry* entry_ptr = entry.get();
    nacho_overlap_entries_.push_back(std::move(entry));
    nacho_overlap_by_texture_[texture].push_back(entry_ptr);
    const uint64_t page_first = bases[i] >> 12;
    uint64_t page_last = (bases[i] + sizes[i] - 1) >> 12;
    if (page_last >= 131072) {
      page_last = 131071;
    }
    for (uint64_t page = page_first; page <= page_last; ++page) {
      nacho_overlap_pages_[size_t(page)].push_back(entry_ptr);
    }
  }
}

void TextureCache::NachoOverlapIndexRemove(Texture* texture) {
  auto it = nacho_overlap_by_texture_.find(texture);
  if (it == nacho_overlap_by_texture_.end()) {
    return;
  }
  for (NachoOverlapEntry* entry : it->second) {
    entry->dead = true;
    ++nacho_overlap_dead_;
  }
  nacho_overlap_by_texture_.erase(it);
}

void TextureCache::NachoOverlapIndexClear() {
  nacho_overlap_pages_.clear();
  nacho_overlap_entries_.clear();
  nacho_overlap_by_texture_.clear();
  nacho_overlap_stamp_ = 0;
  nacho_overlap_dead_ = 0;
}

void TextureCache::NachoOverlapIndexRebuild() {
  NachoOverlapIndexClear();
  for (auto& nacho_pair : textures_) {
    NachoOverlapIndexInsert(nacho_pair.second.get());
  }
  nacho_stat_overlap_rebuilds.fetch_add(1, std::memory_order_relaxed);
}

uint32_t TextureCache::NachoCountTextureRangeOverlaps(
    uint32_t start, uint32_t length, Texture* exempt,
    bool* exempt_base_only_out) {
  NachoBeta1StageTimer nacho_overlap_timer(&nacho_stage_overlap_ns);
  nacho_stat_overlap_queries.fetch_add(1, std::memory_order_relaxed);
  if (exempt_base_only_out) {
    *exempt_base_only_out = false;
  }
  const uint64_t range_start = start & 0x1FFFFFFF;
  const uint64_t range_end = range_start + length;
  uint32_t count = 0;
  bool only_exempt_base = false;
  if (REXCVAR_GET(nacho_beta1_overlap_page_index)) {
    // Self-heal: textures exist but the index was never built
    // (or dead entries dominate after heavy eviction).
    if ((nacho_overlap_pages_.empty() && !textures_.empty()) ||
        (nacho_overlap_dead_ > 512 &&
         nacho_overlap_dead_ * 2 > nacho_overlap_entries_.size())) {
      NachoOverlapIndexRebuild();
    }
    if (!nacho_overlap_pages_.empty() && length) {
      uint32_t stamp = ++nacho_overlap_stamp_;
      if (!stamp) {
        for (auto& entry : nacho_overlap_entries_) {
          entry->stamp = 0;
        }
        stamp = ++nacho_overlap_stamp_;
      }
      uint64_t page_last = (range_end - 1) >> 12;
      if (page_last >= 131072) {
        page_last = 131071;
      }
      for (uint64_t page = range_start >> 12; page <= page_last; ++page) {
        for (NachoOverlapEntry* entry : nacho_overlap_pages_[size_t(page)]) {
          if (entry->dead || entry->stamp == stamp) {
            continue;
          }
          entry->stamp = stamp;
          if (entry->base < range_end &&
              range_start < entry->base + entry->size) {
            ++count;
            only_exempt_base =
                (entry->texture == exempt && entry->level == 0);
          }
        }
      }
      if (exempt_base_only_out) {
        *exempt_base_only_out = (count == 1 && only_exempt_base);
      }
      return count;
    }
    // length == 0 falls through to the scan, whose point-range
    // semantics the page index does not reproduce.
  }
  // Alfa13 scan (toggle off, or index unavailable).
  for (auto& nacho_pair : textures_) {
    Texture* texture = nacho_pair.second.get();
    const TextureKey& key = texture->key();
    const uint64_t bases[2] = {uint64_t(key.base_page) << 12,
                               uint64_t(key.mip_page) << 12};
    const uint32_t sizes[2] = {texture->GetGuestBaseSize(),
                               texture->GetGuestMipsSize()};
    for (int i = 0; i < 2; ++i) {
      if (!sizes[i] || !bases[i]) {
        continue;
      }
      if (bases[i] < range_end && range_start < bases[i] + sizes[i]) {
        ++count;
        only_exempt_base = (texture == exempt && i == 0);
      }
    }
  }
  if (exempt_base_only_out) {
    *exempt_base_only_out = (count == 1 && only_exempt_base);
  }
  return count;
}
'''
    replace_once(cache_cpp, old_overlap, new_overlap,
                 "NachoOverlapIndexRebuild() {")
    # hooks create/evict/clear
    replace_once(
        cache_cpp,
        "    // NACHO_ALFA9: reverse index by base page.\n"
        "    if (key.base_page) {\n"
        "      nacho_textures_by_base_page_[key.base_page].push_back(texture);\n"
        "    }\n",
        "    // NACHO_ALFA9: reverse index by base page.\n"
        "    if (key.base_page) {\n"
        "      nacho_textures_by_base_page_[key.base_page].push_back(texture);\n"
        "    }\n"
        "    NachoOverlapIndexInsert(texture);  // NACHO_BETA1\n",
        "NachoOverlapIndexInsert(texture);  // NACHO_BETA1",
    )
    replace_once(
        cache_cpp,
        "      textures_.erase(found_texture_it);\n"
        "      // `texture` is invalid now.\n",
        "      NachoOverlapIndexRemove(texture);  // NACHO_BETA1\n"
        "      textures_.erase(found_texture_it);\n"
        "      // `texture` is invalid now.\n",
        "NachoOverlapIndexRemove(texture);  // NACHO_BETA1",
    )
    replace_once(
        cache_cpp,
        "  nacho_textures_by_base_page_.clear();  // NACHO_ALFA9\n"
        "  textures_.clear();\n",
        "  nacho_textures_by_base_page_.clear();  // NACHO_ALFA9\n"
        "  NachoOverlapIndexClear();  // NACHO_BETA1\n"
        "  textures_.clear();\n",
        "NachoOverlapIndexClear();  // NACHO_BETA1",
    )
    # texload timer
    replace_once(
        cache_cpp,
        "bool TextureCache::CommitPreparedTextureLoad(const PendingTextureLoad& pending_load) {\n"
        "  if (!pending_load.texture || (!pending_load.load_base && !pending_load.load_mips)) {\n"
        "    return true;\n"
        "  }\n",
        "bool TextureCache::CommitPreparedTextureLoad(const PendingTextureLoad& pending_load) {\n"
        "  if (!pending_load.texture || (!pending_load.load_base && !pending_load.load_mips)) {\n"
        "    return true;\n"
        "  }\n"
        "  NachoBeta1StageTimer nacho_texload_timer(&nacho_stage_texload_ns);\n",
        "nacho_texload_timer(&nacho_stage_texload_ns)",
    )

    # --- P3: RequestRanges fast-path ---
    replace_once(
        shared_cpp,
        "#include <algorithm>\n#include <cstring>\n#include <utility>\n",
        "#include <algorithm>\n#include <atomic>  // NACHO_BETA1\n"
        "#include <chrono>  // NACHO_BETA1\n#include <cstring>\n#include <utility>\n",
        "#include <chrono>  // NACHO_BETA1",
    )
    replace_once(
        shared_cpp,
        "#include <rex/assert.h>\n#include <rex/bit.h>\n",
        "#include <rex/assert.h>\n#include <rex/bit.h>\n"
        "#include <rex/cvar.h>  // NACHO_BETA1\n",
        "#include <rex/cvar.h>  // NACHO_BETA1",
    )
    replace_once(
        shared_cpp,
        "#include <rex/memory.h>\n\nnamespace rex::graphics {\n",
        "#include <rex/memory.h>\n\n"
        "// NACHO_BETA1: RequestRanges fast-path (stack ranges, no\n"
        "// sort when already ordered, all-valid early-out under the\n"
        "// same global lock). Off = alfa13 behavior.\n"
        "REXCVAR_DEFINE_BOOL(nacho_beta1_reqranges_fast, true, \"GPU/Vulkan\",\n"
        "                    \"Fast-path shared-memory RequestRanges\")\n"
        "    .lifecycle(rex::cvar::Lifecycle::kHotReload);\n\n"
        "namespace rex::graphics {\n\n"
        'extern "C" std::atomic<unsigned long long> nacho_stat_reqranges_fast_hit;  // NACHO_BETA1\n'
        'extern "C" std::atomic<unsigned long long> nacho_stat_reqranges_fast_miss;  // NACHO_BETA1\n'
        'extern "C" std::atomic<unsigned long long> nacho_stage_reqranges_ns;  // NACHO_BETA1\n'
        "namespace {\n"
        "// NACHO_BETA1: CPU sub-timer for one pipeline stage.\n"
        "struct NachoBeta1StageTimer {\n"
        "  std::atomic<unsigned long long>* total;\n"
        "  std::chrono::steady_clock::time_point start;\n"
        "  explicit NachoBeta1StageTimer(std::atomic<unsigned long long>* t)\n"
        "      : total(t), start(std::chrono::steady_clock::now()) {}\n"
        "  ~NachoBeta1StageTimer() {\n"
        "    total->fetch_add(\n"
        "        uint64_t(std::chrono::duration_cast<std::chrono::nanoseconds>(\n"
        "                     std::chrono::steady_clock::now() - start)\n"
        "                     .count()),\n"
        "        std::memory_order_relaxed);\n"
        "  }\n"
        "};\n"
        "}  // namespace\n",
        "nacho_beta1_reqranges_fast, true",
    )
    old_head = r'''bool SharedMemory::RequestRanges(const std::pair<uint32_t, uint32_t>* ranges, size_t count) {
  if (ranges == nullptr || !count) {
    return true;
  }

  // Some texture or buffer is empty, for example - safe to draw in this case.
  std::vector<std::pair<uint32_t, uint32_t>> merged_ranges;
  merged_ranges.reserve(count);
  for (size_t i = 0; i < count; ++i) {
    uint32_t start = ranges[i].first;
    uint32_t length = ranges[i].second;
    if (!length) {
      continue;
    }
    if (start > kBufferSize || (kBufferSize - start) < length) {
      return false;
    }
    merged_ranges.emplace_back(start, length);
  }
  if (merged_ranges.empty()) {
    return true;
  }

  SCOPE_profile_cpu_f("gpu");

  std::sort(merged_ranges.begin(), merged_ranges.end(),
            [](const std::pair<uint32_t, uint32_t>& a, const std::pair<uint32_t, uint32_t>& b) {
              return a.first < b.first;
            });
  size_t merged_write = 0;
  for (size_t i = 1; i < merged_ranges.size(); ++i) {
    std::pair<uint32_t, uint32_t>& range_previous = merged_ranges[merged_write];
    const std::pair<uint32_t, uint32_t>& range_current = merged_ranges[i];
    uint64_t previous_end = uint64_t(range_previous.first) + uint64_t(range_previous.second);
    uint64_t current_start = uint64_t(range_current.first);
    if (current_start <= previous_end) {
      uint64_t current_end = current_start + uint64_t(range_current.second);
      if (current_end > previous_end) {
        range_previous.second = uint32_t(current_end - uint64_t(range_previous.first));
      }
    } else {
      merged_ranges[++merged_write] = range_current;
    }
  }
  merged_ranges.resize(merged_write + 1);

  for (const std::pair<uint32_t, uint32_t>& range : merged_ranges) {
    if (!EnsureHostGpuMemoryAllocated(range.first, range.second)) {
      return false;
    }
  }
'''
    new_head = r'''bool SharedMemory::RequestRanges(const std::pair<uint32_t, uint32_t>* ranges, size_t count) {
  NachoBeta1StageTimer nacho_reqranges_timer(&nacho_stage_reqranges_ns);
  if (ranges == nullptr || !count) {
    return true;
  }

  // NACHO_BETA1 P3: merged ranges on the stack (heap only for
  // batches above 128, which the draw/texture paths do not
  // produce); ~20k calls/s no longer allocate a vector each.
  std::pair<uint32_t, uint32_t> nacho_stack_ranges[128];
  std::vector<std::pair<uint32_t, uint32_t>> nacho_heap_ranges;
  std::pair<uint32_t, uint32_t>* merged_ranges = nacho_stack_ranges;
  if (count > 128) {
    nacho_heap_ranges.resize(count);
    merged_ranges = nacho_heap_ranges.data();
  }
  size_t merged_count = 0;
  bool nacho_sorted = true;
  // Some texture or buffer is empty, for example - safe to draw in this case.
  for (size_t i = 0; i < count; ++i) {
    uint32_t start = ranges[i].first;
    uint32_t length = ranges[i].second;
    if (!length) {
      continue;
    }
    if (start > kBufferSize || (kBufferSize - start) < length) {
      return false;
    }
    if (merged_count && start < merged_ranges[merged_count - 1].first) {
      nacho_sorted = false;
    }
    merged_ranges[merged_count++] = std::make_pair(start, length);
  }
  if (!merged_count) {
    return true;
  }

  SCOPE_profile_cpu_f("gpu");

  const bool nacho_fast = REXCVAR_GET(nacho_beta1_reqranges_fast);
  if (merged_count > 1 && !(nacho_fast && nacho_sorted)) {
    std::sort(merged_ranges, merged_ranges + merged_count,
              [](const std::pair<uint32_t, uint32_t>& a,
                 const std::pair<uint32_t, uint32_t>& b) {
                return a.first < b.first;
              });
  }
  size_t merged_write = 0;
  for (size_t i = 1; i < merged_count; ++i) {
    std::pair<uint32_t, uint32_t>& range_previous = merged_ranges[merged_write];
    const std::pair<uint32_t, uint32_t>& range_current = merged_ranges[i];
    uint64_t previous_end = uint64_t(range_previous.first) + uint64_t(range_previous.second);
    uint64_t current_start = uint64_t(range_current.first);
    if (current_start <= previous_end) {
      uint64_t current_end = current_start + uint64_t(range_current.second);
      if (current_end > previous_end) {
        range_previous.second = uint32_t(current_end - uint64_t(range_previous.first));
      }
    } else {
      merged_ranges[++merged_write] = range_current;
    }
  }
  merged_count = merged_write + 1;

  for (size_t i = 0; i < merged_count; ++i) {
    if (!EnsureHostGpuMemoryAllocated(merged_ranges[i].first,
                                      merged_ranges[i].second)) {
      return false;
    }
  }
'''
    replace_once(shared_cpp, old_head, new_head,
                 "nacho_stack_ranges[128]")
    # early-out tudo valido sob o mesmo lock + loop indexado
    replace_once(
        shared_cpp,
        "  {\n"
        "    auto global_lock = global_critical_region_.Acquire();\n"
        "    for (const std::pair<uint32_t, uint32_t>& range : merged_ranges) {\n",
        "  {\n"
        "    auto global_lock = global_critical_region_.Acquire();\n"
        "    // NACHO_BETA1 P3: all pages already valid = no upload\n"
        "    // ranges to build. Same lock and same valid-bit masking\n"
        "    // as the scan below; EnsureHostGpuMemoryAllocated above\n"
        "    // already ran, so residency semantics are unchanged.\n"
        "    if (nacho_fast) {\n"
        "      bool nacho_all_valid = true;\n"
        "      for (size_t nacho_i = 0; nacho_i < merged_count && nacho_all_valid;\n"
        "           ++nacho_i) {\n"
        "        const std::pair<uint32_t, uint32_t>& range = merged_ranges[nacho_i];\n"
        "        const uint32_t page_first = range.first >> page_size_log2_;\n"
        "        const uint32_t page_last =\n"
        "            (range.first + range.second - 1) >> page_size_log2_;\n"
        "        for (uint32_t block = page_first >> 6; block <= (page_last >> 6);\n"
        "             ++block) {\n"
        "          uint64_t block_valid = system_page_flags_valid_[block];\n"
        "          if (block == (page_first >> 6)) {\n"
        "            block_valid |= (uint64_t(1) << (page_first & 63)) - 1;\n"
        "          }\n"
        "          if (block == (page_last >> 6) && (page_last & 63) != 63) {\n"
        "            block_valid |= ~((uint64_t(1) << ((page_last & 63) + 1)) - 1);\n"
        "          }\n"
        "          if (~block_valid) {\n"
        "            nacho_all_valid = false;\n"
        "            break;\n"
        "          }\n"
        "        }\n"
        "      }\n"
        "      if (nacho_all_valid) {\n"
        "        nacho_stat_reqranges_fast_hit.fetch_add(\n"
        "            1, std::memory_order_relaxed);\n"
        "        COUNT_profile_set(\"gpu/shared_memory/request_ranges_count\",\n"
        "                          uint32_t(count));\n"
        "        COUNT_profile_set(\n"
        "            \"gpu/shared_memory/request_ranges_merged_count\",\n"
        "            uint32_t(merged_count));\n"
        "        COUNT_profile_set(\n"
        "            \"gpu/shared_memory/request_ranges_upload_count\", 0);\n"
        "        return true;\n"
        "      }\n"
        "      nacho_stat_reqranges_fast_miss.fetch_add(1,\n"
        "                                              std::memory_order_relaxed);\n"
        "    }\n"
        "    for (size_t nacho_i = 0; nacho_i < merged_count; ++nacho_i) {\n"
        "      const std::pair<uint32_t, uint32_t>& range = merged_ranges[nacho_i];\n",
        "nacho_all_valid = true;",
    )
    replace_once(
        shared_cpp,
        "  COUNT_profile_set(\"gpu/shared_memory/request_ranges_merged_count\",\n"
        "                    uint32_t(merged_ranges.size()));\n",
        "  COUNT_profile_set(\"gpu/shared_memory/request_ranges_merged_count\",\n"
        "                    uint32_t(merged_count));  // NACHO_BETA1\n",
        "uint32_t(merged_count));  // NACHO_BETA1",
    )
    # Revisoes beta1b (arvores ja patcheadas pela beta1 inicial;
    # numa arvore limpa o texto novo ja nasce assim e isto pula).
    replace_once(
        cp,
        "    } else if (nacho_fuse_barrier_since || nacho_fuse_ended_since) {\n",
        "    } else if (nacho_fuse_barrier_since || nacho_fuse_ended_since ||\n"
        "               NachoHasPendingBarriers()) {\n",
        "NachoHasPendingBarriers()) {",
    )
    replace_once(
        cache_cpp,
        "    if (!length) {\n"
        "      return 0;\n"
        "    }\n"
        "  }\n",
        "    // length == 0 falls through to the scan, whose point-range\n"
        "    // semantics the page index does not reproduce.\n"
        "  }\n",
        "point-range",
    )

    # Audio: callback SDL converte/put fora do frames_mutex_
    # (SubmitFrame nao espera conversao). Beta1.
    replace_once(
        sdk / "src/audio/sdl/sdl_audio_driver.cpp",
        '  while (additional_amount > 0) {\n    static uint32_t sdl_callback_count = 0;\n    std::unique_lock<std::mutex> guard(driver->frames_mutex_);\n    if (driver->frames_queued_.empty()) {\n      if (sdl_callback_count < 10) {\n        REXAPU_DEBUG("SDLCallback: no frames queued (silence)");\n        sdl_callback_count++;\n      }\n      std::memset(data, 0, len);\n      if (!SDL_PutAudioStreamData(stream, data, len)) {\n        REXAPU_ERROR("SDL_PutAudioStreamData() failed while filling silence: {}", SDL_GetError());\n        break;\n      }\n      additional_amount -= len;\n    } else {\n      auto buffer = driver->frames_queued_.front();\n      driver->frames_queued_.pop();\n      if (REXCVAR_GET(audio_mute)) {\n        std::memset(data, 0, len);\n      } else {\n        switch (driver->sdl_device_channels_) {\n          case 2:\n            conversion::sequential_6_BE_to_interleaved_2_LE(data, buffer, channel_samples_, fold,\n                                                            gain);\n            break;\n          case 6:\n            conversion::sequential_6_BE_to_interleaved_6_LE(data, buffer, channel_samples_, mix,\n                                                            gain);\n            break;\n          default:\n            assert_unhandled_case(driver->sdl_device_channels_);\n            break;\n        }\n      }\n      if (!SDL_PutAudioStreamData(stream, data, len)) {\n        REXAPU_ERROR("SDL_PutAudioStreamData() failed: {}", SDL_GetError());\n        driver->frames_unused_.push(buffer);\n        break;\n      }\n      driver->frames_unused_.push(buffer);\n\n      auto ret = driver->semaphore_->Release(1, nullptr);\n      assert_true(ret);\n      additional_amount -= len;\n    }\n  }\n',
        '  while (additional_amount > 0) {\n    static uint32_t sdl_callback_count = 0;\n    // NACHO_BETA1_AUDIO: pop under the lock, convert and put\n    // outside it, so SubmitFrame never waits on conversion.\n    float* buffer = nullptr;\n    {\n      std::unique_lock<std::mutex> guard(driver->frames_mutex_);\n      if (!driver->frames_queued_.empty()) {\n        buffer = driver->frames_queued_.front();\n        driver->frames_queued_.pop();\n      }\n    }\n    if (!buffer) {\n      if (sdl_callback_count < 10) {\n        REXAPU_DEBUG("SDLCallback: no frames queued (silence)");\n        sdl_callback_count++;\n      }\n      std::memset(data, 0, len);\n      if (!SDL_PutAudioStreamData(stream, data, len)) {\n        REXAPU_ERROR("SDL_PutAudioStreamData() failed while filling silence: {}", SDL_GetError());\n        break;\n      }\n      additional_amount -= len;\n    } else {\n      if (REXCVAR_GET(audio_mute)) {\n        std::memset(data, 0, len);\n      } else {\n        switch (driver->sdl_device_channels_) {\n          case 2:\n            conversion::sequential_6_BE_to_interleaved_2_LE(data, buffer, channel_samples_, fold,\n                                                            gain);\n            break;\n          case 6:\n            conversion::sequential_6_BE_to_interleaved_6_LE(data, buffer, channel_samples_, mix,\n                                                            gain);\n            break;\n          default:\n            assert_unhandled_case(driver->sdl_device_channels_);\n            break;\n        }\n      }\n      const bool put_ok = SDL_PutAudioStreamData(stream, data, len);\n      {\n        std::unique_lock<std::mutex> guard(driver->frames_mutex_);\n        driver->frames_unused_.push(buffer);\n      }\n      if (!put_ok) {\n        REXAPU_ERROR("SDL_PutAudioStreamData() failed: {}", SDL_GetError());\n        break;\n      }\n      auto ret = driver->semaphore_->Release(1, nullptr);\n      assert_true(ret);\n      additional_amount -= len;\n    }\n  }\n',
        "NACHO_BETA1_AUDIO",
    )


def main() -> int:
    args = [a for a in sys.argv[1:] if a != "--from-cmake"]
    from_cmake = "--from-cmake" in sys.argv[1:]
    if len(args) != 1:
        print(f"usage: {sys.argv[0]} <rexglue-sdk-dir> [--from-cmake]",
              file=sys.stderr)
        return 2
    sdk = pathlib.Path(args[0])
    clean_poisoned_workspace(sdk, from_cmake)
    if not (sdk / "src/system/mmio_handler.cpp").is_file():
        print(f"not a ReXGlue SDK checkout: {sdk}", file=sys.stderr)
        return 2
    ensure_pinned_sdk(sdk)
    patch_function_dispatcher(sdk)
    patch_mmio_handler(sdk)
    patch_xmemory(sdk)
    patch_xma(sdk)
    patch_log_spam(sdk)
    patch_renderer_cpu(sdk)
    patch_exception_handler(sdk)
    patch_host_stack(sdk)
    patch_present_pacing(sdk)
    patch_vulkan_pipeline_cache(sdk)
    patch_vulkan_custom_driver(sdk)
    patch_input_driver_precompile(sdk)
    patch_fpscr_and_runtime_compat(sdk)
    patch_brutal5(sdk)
    patch_heat6(sdk)
    patch_heat6b(sdk)
    patch_debug2(sdk)
    patch_debug3(sdk)
    patch_alfa4(sdk)
    patch_alfa5(sdk)
    patch_alfa6(sdk)
    patch_alfa7(sdk)
    patch_alfa8(sdk)
    patch_alfa8b(sdk)
    patch_alfa9(sdk)
    patch_alfa10(sdk)
    patch_alfa11(sdk)
    patch_alfa12(sdk)
    patch_alfa13(sdk)
    patch_beta1(sdk)
    # Generated code lives in <repo>/generated/default. CMake runs this
    # script with the repo root as cwd; when run by hand from elsewhere,
    # fall back to the SDK's parent (rexglue-sdk/ sits in the repo root).
    root = pathlib.Path.cwd()
    if not (root / "generated/default").is_dir() \
            and (sdk.parent / "generated/default").is_dir():
        root = sdk.parent
    fix_generated_gotos(root)
    print("Revelations 2 ReXGlue patches applied")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
