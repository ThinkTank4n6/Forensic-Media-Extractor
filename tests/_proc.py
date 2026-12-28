"""Stop, continue and kill another process, on Linux, macOS and Windows.

The carve tests stand a stuck or dead worker in for the real thing. They
used signal.SIGSTOP and SIGKILL, which Windows does not have, so on the
system the program is used on those tests died at their first line and
checked nothing (first full run of the suite on Windows, v2026.12.353).
"""
import os
import signal


def _windows(pid: int, call: str) -> None:
    import ctypes
    access = 0x0800 | 0x0001                 # PROCESS_SUSPEND_RESUME | PROCESS_TERMINATE
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = kernel.OpenProcess(access, False, pid)
    if not handle:
        raise OSError(ctypes.get_last_error(), f"cannot open process {pid}")
    try:
        if call == "kill":
            kernel.TerminateProcess(ctypes.c_void_p(handle), 1)
        else:                                # NtSuspendProcess / NtResumeProcess
            getattr(ctypes.WinDLL("ntdll"), call)(ctypes.c_void_p(handle))
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))


def stop(pid: int) -> None:
    """Freeze the process where it is, as a hung read would."""
    if os.name == "nt":
        _windows(pid, "NtSuspendProcess")
    else:
        os.kill(pid, signal.SIGSTOP)


def cont(pid: int) -> None:
    if os.name == "nt":
        _windows(pid, "NtResumeProcess")
    else:
        os.kill(pid, signal.SIGCONT)


def kill(pid: int) -> None:
    """End it at once, with no chance to clean up."""
    if os.name == "nt":
        _windows(pid, "kill")
    else:
        os.kill(pid, signal.SIGKILL)
