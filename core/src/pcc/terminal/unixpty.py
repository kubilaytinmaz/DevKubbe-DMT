# SPDX-License-Identifier: MIT
# Copyright (c) 2025-2026 DMT (Dijitalde Müslümanlar Topluluğu) and DevKubbe contributors

from __future__ import annotations

import errno
import fcntl
import os
import re
import secrets
import selectors
import shutil
import signal
import struct
import subprocess
import sys
import termios
import threading
import time
from contextlib import suppress
from typing import NamedTuple

from pcc.terminal.conpty import ConPtyError

_HANGUP_SECONDS = 0.5
_STAT = re.compile(r"(\d+) \((?:[^\n]|\n(?!\d+ \()){0,64}?\) ([A-Za-z]) (-?\d+) -?\d+ (-?\d+) ")
_MARKER = "DEVKUBBE_TERMINAL"


class _Process(NamedTuple):
    parent: int
    session: int
    marker: str | None


def _linux_processes() -> dict[int, _Process]:
    script = f"cat /proc/[0-9]*/stat; echo; grep -aoE '{_MARKER}=[0-9a-f]+' /proc/[0-9]*/environ"
    out = subprocess.run(["/bin/sh", "-c", script], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, timeout=5, check=False).stdout.decode("utf-8", "replace")
    stats, _, marked = out.rpartition("\n\n")
    markers = {int(pid): marker for pid, marker in re.findall(r"^/proc/(\d+)/environ:(.+)$", marked, re.M)}
    return {int(pid): _Process(int(parent), int(session), markers.get(int(pid)))
            for pid, state, parent, session in _STAT.findall(stats) if state not in "ZX"}


def _other_processes() -> dict[int, _Process]:
    out = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,stat="], stdin=subprocess.DEVNULL, capture_output=True,
                         text=True, timeout=5, check=False).stdout
    table = {}
    for line in out.splitlines():
        pid, parent, state = line.split()[:3]
        if not state.startswith("Z"):
            with suppress(OSError):
                table[int(pid)] = _Process(int(parent), os.getsid(int(pid)), None)
    return table


class _ProcessTable:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._started = 0.0
        self._processes: dict[int, _Process] = {}

    def current(self) -> dict[int, _Process]:
        asked = time.monotonic()
        with self._lock:
            if self._started <= asked:
                started = time.monotonic()
                self._processes = _linux_processes() if sys.platform == "linux" else _other_processes()
                self._started = started
            return self._processes


_table = _ProcessTable()


def _set_size(fd: int, cols: int, rows: int) -> None:
    size = struct.pack("HHHH", max(1, min(rows, 1000)), max(1, min(cols, 1000)), 0, 0)
    fcntl.ioctl(fd, termios.TIOCSWINSZ, size)


def _check_command(argv: list[str], cwd: str | None, env: dict[str, str]) -> None:
    if cwd is not None and not os.path.isdir(cwd):
        raise NotADirectoryError(errno.ENOTDIR, os.strerror(errno.ENOTDIR), cwd)
    if shutil.which(argv[0], path=env.get("PATH")) is None:
        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), argv[0])


class UnixPty:
    def __init__(self, argv: list[str], *, cwd: str | None, env: dict[str, str], cols: int, rows: int) -> None:
        if not argv:
            raise ConPtyError("Çalıştırılacak komut boş")
        self._lock = threading.Lock()
        self._end_lock = threading.Lock()
        self._read_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._closed = False
        self._ended = threading.Event()
        self._exit_code: int | None = None
        self.cols, self.rows = cols, rows
        self._marker = f"{_MARKER}={secrets.token_hex(16)}"
        fds: list[int] = []
        try:
            fds += os.openpty()
            fds += os.pipe()
        except OSError as exc:
            for fd in fds:
                os.close(fd)
            raise ConPtyError(f"Sahte terminal açılamadı ({exc.strerror})") from exc
        self._master, slave, self._wake_read, self._wake_write = fds
        try:
            mode = termios.tcgetattr(slave)
            mode[0] |= termios.IUTF8
            termios.tcsetattr(slave, termios.TCSANOW, mode)
            _set_size(slave, cols, rows)
            os.set_blocking(self._master, False)
            _check_command(argv, cwd, env)
            self._process = subprocess.Popen(
                ["/bin/sh", "-c", 'exec "$@" <>"$0" >&0 2>&1', os.ttyname(slave), *argv],
                stdin=slave, stdout=slave, stderr=slave, cwd=cwd, start_new_session=True,
                env=env | dict([self._marker.split("=")]))
        except (OSError, ValueError, subprocess.SubprocessError, termios.error) as exc:
            for fd in (self._master, self._wake_read, self._wake_write):
                os.close(fd)
            reason = getattr(exc, "strerror", None) or str(exc)
            raise ConPtyError(f"Komut başlatılamadı: {argv[0]} ({reason})") from exc
        finally:
            os.close(slave)
        self.pid = self._process.pid

    def _ready(self, event: int) -> bool:
        with selectors.DefaultSelector() as selector:
            selector.register(self._master, event)
            if not self._ended.is_set():
                selector.register(self._wake_read, selectors.EVENT_READ)
            timeout = 0 if self._ended.is_set() else None
            return any(key.fd == self._master for key, _ in selector.select(timeout))

    def read(self, size: int = 65536) -> bytes:
        with self._read_lock:
            while not self._closed:
                ended = self._ended.is_set()
                if self._ready(selectors.EVENT_READ):
                    try:
                        return os.read(self._master, size)
                    except BlockingIOError:
                        continue
                    except OSError:
                        return b""
                if ended:
                    return b""
        return b""

    def write(self, data: bytes) -> None:
        view = memoryview(data)
        with self._write_lock:
            while view and not self._ended.is_set():
                try:
                    view = view[os.write(self._master, view[:16384]):]
                except BlockingIOError:
                    self._ready(selectors.EVENT_WRITE)
                    time.sleep(0.005)
                except OSError:
                    return

    def resize(self, cols: int, rows: int) -> None:
        with self._lock:
            if self._closed:
                return
            with suppress(OSError):
                _set_size(self._master, cols, rows)
                self.cols, self.rows = cols, rows

    def _poll(self, options: int) -> bool:
        with self._lock:
            if self._exit_code is not None:
                return True
        try:
            result = os.waitid(os.P_PID, self.pid, os.WEXITED | os.WNOWAIT | options)
        except ChildProcessError:
            return True
        if result is None:
            return False
        with self._lock:
            self._exit_code = result.si_status if result.si_code == os.CLD_EXITED else -result.si_status
        return True

    def wait(self, timeout_ms: int | None = None) -> bool:
        if timeout_ms is None:
            return self._poll(0)
        deadline = time.monotonic() + timeout_ms / 1000
        while not self._poll(os.WNOHANG):
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.01)
        return True

    def alive(self) -> bool:
        return not self.wait(0)

    def exit_code(self) -> int | None:
        self.wait(0)
        return self._exit_code

    def _members(self) -> set[int]:
        table = _table.current()
        if self.pid not in table and self.alive():
            raise OSError(errno.ESRCH, os.strerror(errno.ESRCH))
        members = {pid for pid, process in table.items()
                   if process.marker == self._marker or process.session == self.pid}
        grown = True
        while grown:
            children = {pid for pid, process in table.items() if process.parent in members} - members
            members |= children
            grown = bool(children)
        return members

    def _signal_all(self, *signals: int) -> set[int]:
        frozen: set[int] = set()
        refused: set[int] = set()
        for _ in range(10):
            try:
                members = self._members()
            except (OSError, ValueError, subprocess.SubprocessError):
                members = frozen | {self.pid}
            found = members - frozen - refused
            if not found:
                break
            for pid in sorted(found, key=lambda pid: pid != self.pid):
                try:
                    os.kill(pid, signal.SIGSTOP)
                    frozen.add(pid)
                except OSError:
                    refused.add(pid)
        for number in signals:
            for pid in frozen:
                with suppress(OSError):
                    os.kill(pid, number if pid in members else signal.SIGCONT)
        return frozen & members

    def terminate(self) -> None:
        with self._end_lock:
            if self._closed:
                return
            waiting = self._signal_all(signal.SIGHUP, signal.SIGCONT)
            deadline = time.monotonic() + _HANGUP_SECONDS
            with suppress(OSError, ValueError, subprocess.SubprocessError):
                while waiting and time.monotonic() < deadline:
                    time.sleep(0.05)
                    waiting &= self._members()
            self._signal_all(signal.SIGKILL)

    def close_console(self) -> None:
        self.terminate()
        with self._lock:
            if not self._ended.is_set():
                self._ended.set()
                os.write(self._wake_write, b"x")

    def close(self) -> None:
        self.close_console()
        with self._lock:
            if self._closed:
                return
            self._closed = True
        with self._read_lock, self._write_lock:
            for fd in (self._master, self._wake_read, self._wake_write):
                os.close(fd)
        self._process.wait()
