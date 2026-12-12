"""Logical CPU count available to the application process."""

import os


def available_cpu_count() -> int:
    if process_cpu_count := getattr(os, "process_cpu_count", None):
        return process_cpu_count() or 1
    if affinity := getattr(os, "sched_getaffinity", None):
        try:
            return len(affinity(0)) or 1
        except OSError:
            pass

    total = os.cpu_count() or 1
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        # A single affinity mask cannot describe a multi-group machine.
        if total <= ctypes.sizeof(ctypes.c_size_t) * 8:
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            current_process = kernel.GetCurrentProcess
            current_process.restype = wintypes.HANDLE
            get_affinity = kernel.GetProcessAffinityMask
            mask_pointer = ctypes.POINTER(ctypes.c_size_t)
            get_affinity.argtypes = (wintypes.HANDLE, mask_pointer, mask_pointer)
            get_affinity.restype = wintypes.BOOL
            process_mask = ctypes.c_size_t()
            system_mask = ctypes.c_size_t()
            if get_affinity(current_process(), ctypes.byref(process_mask), ctypes.byref(system_mask)):
                return process_mask.value.bit_count() or total
    return total
