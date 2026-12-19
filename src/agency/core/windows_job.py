"""Windows child process lifetime management."""

from __future__ import annotations

import subprocess
import sys
from typing import Any


class WindowsJob:
    """Job Object with KILL_ON_JOB_CLOSE so children never outlive us."""

    def __init__(self) -> None:
        self._handle: int | None = None
        if sys.platform == "win32":
            self._handle = self._create()

    @staticmethod
    def _create() -> int | None:
        if sys.platform != "win32":  # Windows-only API; keeps mypy's Linux target clean
            return None
        try:
            import ctypes

            class _BasicLimitInformation(ctypes.Structure):
                _fields_ = [
                    ("per_process_user_time_limit", ctypes.c_int64),
                    ("per_job_user_time_limit", ctypes.c_int64),
                    ("limit_flags", ctypes.c_uint32),
                    ("minimum_working_set_size", ctypes.c_size_t),
                    ("maximum_working_set_size", ctypes.c_size_t),
                    ("active_process_limit", ctypes.c_uint32),
                    ("affinity", ctypes.c_size_t),
                    ("priority_class", ctypes.c_uint32),
                    ("scheduling_class", ctypes.c_uint32),
                ]

            class _IoCounters(ctypes.Structure):
                _fields_ = [(f"field_{index}", ctypes.c_uint64) for index in range(6)]

            class _ExtendedLimitInformation(ctypes.Structure):
                _fields_ = [
                    ("basic_limit_information", _BasicLimitInformation),
                    ("io_info", _IoCounters),
                    ("process_memory_limit", ctypes.c_size_t),
                    ("job_memory_limit", ctypes.c_size_t),
                    ("peak_process_memory_used", ctypes.c_size_t),
                    ("peak_job_memory_used", ctypes.c_size_t),
                ]

            kernel32 = ctypes.windll.kernel32
            kernel32.CreateJobObjectW.restype = ctypes.c_void_p
            handle = kernel32.CreateJobObjectW(None, None)
            if not handle:
                return None
            info = _ExtendedLimitInformation()
            info.basic_limit_information.limit_flags = 0x00002000  # KILL_ON_JOB_CLOSE
            ok = kernel32.SetInformationJobObject(
                handle, 9, ctypes.byref(info), ctypes.sizeof(info)
            )
            if not ok:
                kernel32.CloseHandle(handle)
                return None
            return int(handle)
        except (OSError, AttributeError, ValueError):
            return None

    def assign(self, proc: subprocess.Popen[Any]) -> bool:
        """Assign one spawned child to the job (children are assigned, not us:

        a supervisor already inside a job -- e.g. launched by a harness --
        cannot re-assign itself, but child assignment works everywhere.
        """
        if self._handle is None:
            return False
        handle = getattr(proc, "_handle", None)
        if not isinstance(handle, int):
            return False
        if sys.platform != "win32":  # Windows-only API; keeps mypy's Linux target clean
            return False
        try:
            import ctypes

            return bool(ctypes.windll.kernel32.AssignProcessToJobObject(self._handle, handle))
        except (OSError, AttributeError):
            return False

    def close(self) -> None:
        if self._handle is None or sys.platform != "win32":  # Windows-only API
            return
        try:
            import ctypes

            ctypes.windll.kernel32.CloseHandle(self._handle)
        except (OSError, AttributeError):
            pass
        self._handle = None
